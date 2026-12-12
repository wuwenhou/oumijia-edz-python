"""Telegram Sync Agent outbox prototype.

Durable, idempotent metadata-event outbox between the private Telegram agent
and the Cloudflare internal ingestion API (mocked here). No Telegram session,
no Cloudflare call and no R2 mutation is performed by this module.

Guarantees
- enqueue is idempotent on (entity_type, entity_id, entity_revision);
- dispatch retries only with the same event identity (server-side dedupe);
- transient failures use bounded exponential backoff, permanent failures stop;
- the checkpoint advances only over a contiguous SENT prefix;
- an ambiguous send is retried with the same event_id, never with a new one.
"""
from __future__ import annotations

import hashlib
import json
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


class TransientError(Exception):
    """Retryable transport failure (network, 5xx, rate limit, timeout)."""


class PermanentError(Exception):
    """Non-retryable transport failure (4xx contract violation)."""


class SourceUnavailable(Exception):
    """Private source could not be read; do not fabricate or blindly retry."""


def canonical_payload(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class CatalogEvent:
    def __init__(self, entity_type, entity_id, entity_revision, operation, payload):
        if operation not in ("UPSERT", "TOMBSTONE"):
            raise ValueError("invalid operation")
        self.entity_type = entity_type
        self.entity_id = entity_id
        self.entity_revision = int(entity_revision)
        self.operation = operation
        self.payload_json = canonical_payload(payload)
        digest = hashlib.sha256(f"{entity_type}:{entity_id}:{entity_revision}:{self.payload_json}".encode()).hexdigest()
        self.event_id = "ev_" + digest[:32]

    def as_dict(self):
        return {"event_id": self.event_id, "entity_type": self.entity_type, "entity_id": self.entity_id,
                "entity_revision": self.entity_revision, "operation": self.operation,
                "payload": json.loads(self.payload_json)}


class MockIngestionClient:
    """Mock of the Cloudflare internal ingestion API with idempotent dedupe."""

    def __init__(self, *, transient_failures=0, permanent=False, apply_then_raise=0):
        self.applied = {}
        self.duplicates = 0
        self.calls = 0
        self.transient_failures = transient_failures
        self.permanent = permanent
        self.apply_then_raise = apply_then_raise

    def send_events(self, events):
        self.calls += 1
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
            inserted = db.execute("""INSERT OR IGNORE INTO outbox_events(event_id,entity_type,entity_id,entity_revision,
                operation,payload_json,created_at) VALUES(?,?,?,?,?,?,?)""",
                (event.event_id, event.entity_type, event.entity_id, event.entity_revision,
                 event.operation, event.payload_json, self.clock())).rowcount
        return inserted == 1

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
        summary = {"sent": 0, "retry": 0, "failed": 0}
        for row in self.pending(limit):
            try:
                self.transport.send_events([self._event(row)])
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
    if not isinstance(sha, str) or len(sha) != 64 or size <= 0:
        raise SourceUnavailable("source identity not verified")
    return CatalogEvent("catalog_artifact", f"src:{chat_ref}:{message_ref}:{part_index}", 1, "UPSERT",
                        {"availability": "AVAILABLE", "sha256": sha, "size_bytes": size,
                         "part_key": item.get("part_key")})
