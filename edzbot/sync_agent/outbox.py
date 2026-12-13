"""Telegram Sync Agent outbox prototype.

Durable, idempotent metadata-event outbox between the private Telegram agent
and the Cloudflare internal ingestion API (mocked here). No Telegram session,
no Cloudflare call and no R2 mutation is performed by this module.

Guarantees
- enqueue is idempotent on (entity_type, entity_id, entity_revision); the same
  tuple with a different operation/payload is a CONFLICT, never a silent merge;
- dispatch retries only with the same event identity (server-side dedupe);
- transient failures use bounded exponential backoff, permanent failures stop;
- a 503 SNAPSHOT_BUILD_IN_PROGRESS keeps the event PENDING, does not advance
  the contiguous SENT checkpoint, honors Retry-After and retries the same
  event_id with identical payload bytes;
- the checkpoint advances only over a contiguous SENT prefix;
- an ambiguous send is retried with the same event_id, never with a new one.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS outbox_events(
        seq INTEGER PRIMARY KEY,
        event_id TEXT NOT NULL UNIQUE,
        entity_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        entity_revision INTEGER NOT NULL CHECK(entity_revision>0),
        operation TEXT NOT NULL CHECK(operation IN ('UPSERT','TOMBSTONE')),
        payload_json TEXT NOT NULL CHECK(length(payload_json)<=65536),
        state TEXT NOT NULL DEFAULT 'PENDING' CHECK(state IN ('PENDING','SENT','FAILED')),
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL NOT NULL DEFAULT 0,
        last_error TEXT,
        created_at REAL NOT NULL,
        sent_at REAL,
        UNIQUE(entity_type, entity_id, entity_revision))""",
    """CREATE TABLE IF NOT EXISTS outbox_state(
        id INTEGER PRIMARY KEY CHECK(id=1),
        checkpoint_seq INTEGER NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL)""",
    "INSERT OR IGNORE INTO outbox_state(id,checkpoint_seq,updated_at) VALUES(1,0,0)",
)

EVENT_IDENTITY_VERSION = "oumj-event-v2"
MAX_PAYLOAD_BYTES = 65536
MAX_BATCH_EVENTS = 500
MAX_SAFE_JSON_INTEGER = 9_007_199_254_740_991


class TransientError(Exception):
    """Retryable transport failure (network, 5xx, rate limit, timeout)."""


class PermanentError(Exception):
    """Non-retryable transport failure (4xx contract violation)."""


class SnapshotBuildInProgress(TransientError):
    """HTTP 503 SNAPSHOT_BUILD_IN_PROGRESS with Retry-After."""

    def __init__(self, retry_after):
        self.retry_after = max(1.0, float(retry_after))
        super().__init__("SNAPSHOT_BUILD_IN_PROGRESS")


class EventConflict(Exception):
    """Same (entity_type, entity_id, entity_revision) with different identity."""


class SourceUnavailable(Exception):
    """Private source could not be read; do not fabricate or blindly retry."""


def canonical_payload(payload: dict) -> str:
    """Canonical JSON: sorted keys, no whitespace, Unicode preserved (UTF-8 later)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _validate_json_value(value, path="payload"):
    """Accept only JSON values with integers exactly representable by JavaScript."""
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_JSON_INTEGER:
            raise ValueError(f"integer exceeds JavaScript safe-integer range at {path}")
        return
    if isinstance(value, float):
        raise ValueError(f"non-integer number at {path}: canonical events allow integers only")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key.isascii():
                raise ValueError(f"JSON object key must be an ASCII string at {path}")
            _validate_json_value(item, f"{path}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_json_value(item, f"{path}[{index}]")
        return
    raise ValueError(f"unsupported non-JSON value at {path}: {type(value).__name__}")


def _length_prefixed(fields):
    out = bytearray()
    for field in fields:
        raw = field.encode("utf-8") if isinstance(field, str) else field
        out += len(raw).to_bytes(4, "big") + raw
    return bytes(out)


class CatalogEvent:
    """Versioned event identity (v2).

    Canonical payload bytes = UTF-8 of ``canonical_payload`` (integers only).
    Identity = SHA-256 of the length-prefixed tuple
    ``(oumj-event-v2, entity_type, entity_id, revision, operation, payload_sha256)``.
    """

    def __init__(self, entity_type, entity_id, entity_revision, operation, payload):
        if operation not in ("UPSERT", "TOMBSTONE"):
            raise ValueError("invalid operation")
        if not isinstance(entity_type, str) or not entity_type:
            raise ValueError("invalid entity_type")
        if not isinstance(entity_id, str) or not entity_id:
            raise ValueError("invalid entity_id")
        if type(entity_revision) is not int or not 1 <= entity_revision <= MAX_SAFE_JSON_INTEGER:
            raise ValueError("entity_revision must be a positive JavaScript-safe integer")
        if not isinstance(payload, dict):
            raise ValueError("event payload must be a JSON object")
        _validate_json_value(payload)
        self.entity_type = entity_type
        self.entity_id = entity_id
        self.entity_revision = entity_revision
        self.operation = operation
        self.payload_json = canonical_payload(payload)
        self.payload_bytes = self.payload_json.encode("utf-8")
        if len(self.payload_bytes) > MAX_PAYLOAD_BYTES:
            raise ValueError("payload exceeds 64 KiB")
        payload_sha = hashlib.sha256(self.payload_bytes).hexdigest()
        identity = _length_prefixed([EVENT_IDENTITY_VERSION, entity_type, entity_id,
                                     str(self.entity_revision), operation, payload_sha])
        self.event_id = "ev2_" + hashlib.sha256(identity).hexdigest()

    def as_dict(self):
        return {"event_id": self.event_id, "entity_type": self.entity_type, "entity_id": self.entity_id,
                "entity_revision": self.entity_revision, "operation": self.operation,
                "payload": json.loads(self.payload_json)}


class MockIngestionClient:
    """Mock of the Cloudflare internal ingestion API with idempotent dedupe."""

    def __init__(self, *, transient_failures=0, permanent=False, apply_then_raise=0,
                 barrier_times=0, retry_after=30):
        self.applied = {}
        self.duplicates = 0
        self.calls = 0
        self.transient_failures = transient_failures
        self.permanent = permanent
        self.apply_then_raise = apply_then_raise
        self.barrier_times = barrier_times
        self.retry_after = retry_after

    def send_events(self, events):
        if len(events) > MAX_BATCH_EVENTS:
            raise PermanentError("batch too large")
        self.calls += 1
        if self.barrier_times:
            self.barrier_times -= 1
            raise SnapshotBuildInProgress(self.retry_after)
        if self.transient_failures:
            self.transient_failures -= 1
            raise TransientError("503 unavailable")
        if self.permanent:
            raise PermanentError("400 invalid payload")
        if self.apply_then_raise:
            self.apply_then_raise -= 1
            for event in events:
                self.applied.setdefault(event.event_id, event.entity_revision)
            raise TransientError("timeout after apply")
        for event in events:
            if event.event_id in self.applied:
                self.duplicates += 1
            else:
                self.applied[event.event_id] = event.entity_revision
        return {"accepted": len(events), "duplicates": self.duplicates}


class Outbox:
    def __init__(self, path, transport, *, max_attempts=8, base_delay=5.0, max_delay=3600.0, clock=time.time):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.transport = transport
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.clock = clock
        with self._tx() as db:
            for statement in SCHEMA:
                db.execute(statement)

    class _Tx:
        def __init__(self, db):
            self.db = db

        def __enter__(self):
            self.db.execute("BEGIN IMMEDIATE")
            return self.db

        def __exit__(self, exc_type, exc, tb):
            self.db.execute("ROLLBACK" if exc_type else "COMMIT")
            return False

    def _tx(self):
        return Outbox._Tx(self.db)

    def close(self):
        self.db.close()

    def enqueue(self, event: CatalogEvent) -> bool:
        with self._tx() as db:
            existing = db.execute("""SELECT event_id FROM outbox_events
                WHERE entity_type=? AND entity_id=? AND entity_revision=?""",
                (event.entity_type, event.entity_id, event.entity_revision)).fetchone()
            if existing is not None:
                if existing["event_id"] != event.event_id:
                    raise EventConflict("entity revision already recorded with a different operation/payload")
                return False
            db.execute("""INSERT INTO outbox_events(event_id,entity_type,entity_id,entity_revision,
                operation,payload_json,created_at) VALUES(?,?,?,?,?,?,?)""",
                (event.event_id, event.entity_type, event.entity_id, event.entity_revision,
                 event.operation, event.payload_json, self.clock()))
        return True

    def checkpoint(self):
        return self.db.execute("SELECT checkpoint_seq FROM outbox_state WHERE id=1").fetchone()[0]

    def counts(self):
        return {r[0]: r[1] for r in self.db.execute("SELECT state,count(*) FROM outbox_events GROUP BY state")}

    def pending(self, limit=50):
        return self.db.execute("""SELECT * FROM outbox_events WHERE state='PENDING' AND next_attempt_at<=?
            ORDER BY seq LIMIT ?""", (self.clock(), limit)).fetchall()

    def _event(self, row):
        return CatalogEvent(row["entity_type"], row["entity_id"], row["entity_revision"],
                            row["operation"], json.loads(row["payload_json"]))

    def dispatch_once(self, limit=50):
        summary = {"sent": 0, "retry": 0, "barrier": 0, "failed": 0}
        for row in self.pending(limit):
            try:
                self.transport.send_events([self._event(row)])
            except SnapshotBuildInProgress as exc:
                with self._tx() as db:
                    db.execute("""UPDATE outbox_events SET next_attempt_at=?, last_error='SNAPSHOT_BUILD_IN_PROGRESS'
                        WHERE seq=?""", (self.clock() + exc.retry_after, row["seq"]))
                summary["barrier"] += 1
            except TransientError as exc:
                with self._tx() as db:
                    attempts = row["attempts"] + 1
                    state = "FAILED" if attempts >= self.max_attempts else "PENDING"
                    delay = min(self.max_delay, self.base_delay * 2 ** min(attempts, 10))
                    db.execute("UPDATE outbox_events SET state=?,attempts=?,next_attempt_at=?,last_error=? WHERE seq=?",
                               (state, attempts, self.clock() + delay, type(exc).__name__, row["seq"]))
                summary["failed" if state == "FAILED" else "retry"] += 1
            except PermanentError as exc:
                with self._tx() as db:
                    db.execute("UPDATE outbox_events SET attempts=attempts+1,state='FAILED',last_error=? WHERE seq=?",
                               (type(exc).__name__, row["seq"]))
                summary["failed"] += 1
            else:
                with self._tx() as db:
                    db.execute("UPDATE outbox_events SET state='SENT',sent_at=? WHERE seq=?", (self.clock(), row["seq"]))
                    checkpoint = db.execute("SELECT checkpoint_seq FROM outbox_state WHERE id=1").fetchone()[0]
                    while db.execute("SELECT 1 FROM outbox_events WHERE seq=? AND state='SENT'", (checkpoint + 1,)).fetchone():
                        checkpoint += 1
                    db.execute("UPDATE outbox_state SET checkpoint_seq=?,updated_at=? WHERE id=1", (checkpoint, self.clock()))
                summary["sent"] += 1
        return summary


def reconcile_source(source_reader, chat_ref, message_ref, part_index):
    """Mock source reconciliation: returns a CatalogEvent or raises.

    - source inaccessible -> SourceUnavailable (no fabricated event, no blind retry);
    - file missing/unrecoverable -> UNAVAILABLE event without a blob claim;
    - present -> event with verified SHA-256 and size.
    """
    try:
        item = source_reader.fetch(chat_ref, message_ref, part_index)
    except OSError as exc:
        raise SourceUnavailable(str(exc)) from None
    if item is None:
        return CatalogEvent("catalog_artifact", f"src:{chat_ref}:{message_ref}:{part_index}", 1, "UPSERT",
                            {"availability": "UNAVAILABLE", "reason": "SOURCE_FILE_MISSING"})
    sha, size = item["sha256"], item["size"]
    if (
        not isinstance(sha, str)
        or not re.fullmatch(r"[0-9a-f]{64}", sha)
        or type(size) is not int
        or not 1 <= size <= MAX_SAFE_JSON_INTEGER
    ):
        raise SourceUnavailable("source identity not verified")
    return CatalogEvent("catalog_artifact", f"src:{chat_ref}:{message_ref}:{part_index}", 1, "UPSERT",
                        {"availability": "AVAILABLE", "sha256": sha, "size_bytes": size,
                         "part_key": item.get("part_key")})
