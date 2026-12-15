"""Device-key outbox and HMAC sender from the License Server to the Worker.

The License Server is the source of truth for device public keys. It pushes
ENROLL/REVOKE events to the Worker through a durable outbox with HMAC-signed
requests, retry/backoff, ACK handling and a contiguous-acknowledged checkpoint.

Prototype only (SQLite + mock Worker). It does not call a real Worker and is not
wired into the production runtime.

HMAC canonical input (same convention as the Worker -> License Server channel):
    UPPERCASE_METHOD + "\\n" + raw path + query + "\\n" + decimal timestamp +
    "\\n" + nonce + "\\n" + lowercase hex SHA-256(body)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS device_key_outbox(
        seq INTEGER PRIMARY KEY,
        event_id TEXT NOT NULL UNIQUE,
        license_id TEXT NOT NULL,
        device_hash TEXT NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('ENROLL','REVOKE')),
        public_key_hex TEXT,
        revision INTEGER NOT NULL CHECK(revision>0),
        state TEXT NOT NULL DEFAULT 'PENDING' CHECK(state IN ('PENDING','ACKED','FAILED')),
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL NOT NULL DEFAULT 0,
        worker_key_id TEXT,
        last_error TEXT,
        created_at REAL NOT NULL,
        UNIQUE(device_hash, revision))""",
    """CREATE TABLE IF NOT EXISTS device_key_sync(
        device_hash TEXT PRIMARY KEY,
        worker_key_id TEXT NOT NULL,
        synced_revision INTEGER NOT NULL,
        synced_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS device_key_outbox_state(
        id INTEGER PRIMARY KEY CHECK(id=1),
        checkpoint_seq INTEGER NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL)""",
    "INSERT OR IGNORE INTO device_key_outbox_state(id,checkpoint_seq,updated_at) VALUES(1,0,0)",
)

DEVICE_EVENT_PATH = "/internal/v1/device-keys/events"


class OutboxError(Exception):
    def __init__(self, code, detail=None):
        self.code = code
        self.detail = detail
        super().__init__(code)


class TransientError(Exception):
    """Retryable Worker/network failure."""


class PermanentError(Exception):
    """Non-retryable Worker rejection."""


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def hmac_canonical_input(method, path, timestamp, nonce, body: bytes) -> bytes:
    return "\n".join((method.upper(), path, str(int(timestamp)), nonce,
                      hashlib.sha256(body).hexdigest())).encode("utf-8")


class DeviceKeyEvent:
    def __init__(self, license_id, device_hash, action, public_key_hex, revision):
        if not isinstance(license_id, str) or not license_id:
            raise OutboxError("INVALID_LICENSE_ID")
        if action not in ("ENROLL", "REVOKE"):
            raise OutboxError("INVALID_ACTION")
        if action == "REVOKE" and public_key_hex is not None:
            raise OutboxError("REVOKE_KEY_MUST_BE_NULL")
        if action == "ENROLL" and (not isinstance(public_key_hex, str) or len(public_key_hex) != 64):
            raise OutboxError("INVALID_DEVICE_KEY")
        self.license_id = license_id
        self.device_hash = device_hash
        self.action = action
        self.public_key_hex = public_key_hex
        self.revision = int(revision)
        identity = canonical_json({"license_id": license_id, "device_hash": device_hash, "action": action,
                                   "public_key_hex": public_key_hex, "revision": self.revision})
        self.event_id = "dk_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]

    def as_dict(self):
        return {"event_id": self.event_id, "license_id": self.license_id, "device_hash": self.device_hash,
                "action": self.action, "public_key_hex": self.public_key_hex, "revision": self.revision}


def enqueue_from_session(outbox, session_claims, action, public_key_hex, revision):
    """Bind a device key only through an authenticated online session.

    ``license_id`` and ``device_hash`` come exclusively from the verified
    session claims, never from customer request fields.
    """
    license_id = session_claims.get("sub")
    device_hash = session_claims.get("dev")
    if not license_id or not device_hash:
        raise OutboxError("SESSION_BINDING_REQUIRED")
    return outbox.enqueue(DeviceKeyEvent(license_id, device_hash, action, public_key_hex, revision))


class WorkerHMACSigner:
    """Signs Backend -> Worker requests; supports kid rotation (active + previous)."""

    def __init__(self, secrets_by_kid: dict, active_kid: str, *, clock=time.time):
        if active_kid not in secrets_by_kid:
            raise OutboxError("UNKNOWN_KID")
        self.secrets = {kid: (s if isinstance(s, bytes) else s.encode()) for kid, s in secrets_by_kid.items()}
        self.active_kid = active_kid
        self.clock = clock

    def sign(self, method, path, body: bytes, *, nonce=None, timestamp=None):
        kid = self.active_kid
        timestamp = int(self.clock()) if timestamp is None else int(timestamp)
        nonce = nonce or hashlib.sha256(f"{timestamp}:{time.monotonic_ns()}".encode()).hexdigest()[:24]
        signature = hmac.new(self.secrets[kid], hmac_canonical_input(method, path, timestamp, nonce, body),
                             hashlib.sha256).hexdigest()
        return {"X-OUMIJIA-Kid": kid, "X-OUMIJIA-Timestamp": str(timestamp),
                "X-OUMIJIA-Nonce": nonce, "X-OUMIJIA-Signature": signature, "Content-Type": "application/json"}


class MockWorker:
    """Mock of the Worker device-key ingestion endpoint with HMAC + replay checks."""

    def __init__(self, secrets_by_kid: dict, *, clock=time.time, window=300, conflict_events=()):
        self.secrets = {kid: (s if isinstance(s, bytes) else s.encode()) for kid, s in secrets_by_kid.items()}
        self.clock = clock
        self.window = window
        self.nonces = set()
        self.keys = {}
        self.seen_events = {}
        self.conflict_events = set(conflict_events)

    def handle(self, headers, path, body: bytes):
        timestamp = headers.get("X-OUMIJIA-Timestamp", "")
        nonce = headers.get("X-OUMIJIA-Nonce", "")
        kid = headers.get("X-OUMIJIA-Kid", "")
        signature = headers.get("X-OUMIJIA-Signature", "")
        if not timestamp.isdigit() or kid not in self.secrets:
            raise PermanentError("UNAUTHORIZED")
        if abs(self.clock() - int(timestamp)) > self.window:
            raise PermanentError("UNAUTHORIZED_STALE")
        expected = hmac.new(self.secrets[kid], hmac_canonical_input("POST", path, int(timestamp), nonce, body),
                            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature or ""):
            raise PermanentError("UNAUTHORIZED")
        if nonce in self.nonces:
            raise PermanentError("UNAUTHORIZED_REPLAY")
        self.nonces.add(nonce)
        payload = json.loads(body)
        acks = []
        for event in payload.get("events", []):
            identity = (event.get("license_id"), event.get("device_hash"))
            if not isinstance(identity[0], str) or not identity[0]:
                acks.append({"ack_event_id": event.get("event_id"), "status": "CONFLICT", "worker_key_id": None})
                continue
            if event["event_id"] in self.conflict_events:
                acks.append({"ack_event_id": event["event_id"], "status": "CONFLICT", "worker_key_id": None})
                continue
            if event["event_id"] in self.seen_events:
                acks.append({"ack_event_id": event["event_id"], "status": "DUPLICATE",
                             "worker_key_id": self.seen_events[event["event_id"]]})
                continue
            current = self.keys.get(identity)
            if current and event["revision"] <= current["revision"]:
                acks.append({"ack_event_id": event["event_id"], "status": "CONFLICT",
                             "worker_key_id": current["key_id"]})
                continue
            if event["action"] == "ENROLL":
                key_id = "wk_" + hashlib.sha256((str(identity) + event["public_key_hex"] + str(event["revision"])).encode()).hexdigest()[:16]
                self.keys[identity] = {"key_id": key_id, "public_key_hex": event["public_key_hex"],
                                       "revision": event["revision"], "state": "ACTIVE"}
                self.seen_events[event["event_id"]] = key_id
                acks.append({"ack_event_id": event["event_id"], "status": "APPLIED", "worker_key_id": key_id})
            else:
                key_id = current["key_id"] if current else None
                if current:
                    self.keys[identity] = dict(current, state="REVOKED", revision=event["revision"])
                self.seen_events[event["event_id"]] = key_id
                acks.append({"ack_event_id": event["event_id"], "status": "APPLIED", "worker_key_id": key_id})
        return {"data": {"acks": acks}}


class DeviceKeyOutbox:
    def __init__(self, path, transport, signer: WorkerHMACSigner, *, path_target=DEVICE_EVENT_PATH,
                 max_attempts=8, base_delay=5.0, clock=time.time):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.transport = transport  # callable(headers, path, body) -> {"acks": [...]}
        self.signer = signer
        self.path = path_target
        self.max_attempts = max_attempts
        self.base_delay = base_delay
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
        return DeviceKeyOutbox._Tx(self.db)

    def close(self):
        self.db.close()

    def enqueue(self, event: DeviceKeyEvent) -> bool:
        with self._tx() as db:
            existing = db.execute("SELECT event_id, action, public_key_hex FROM device_key_outbox WHERE device_hash=? AND revision=?",
                                  (event.device_hash, event.revision)).fetchone()
            if existing is not None:
                if existing["event_id"] != event.event_id:
                    raise OutboxError("REVISION_CONFLICT", existing["event_id"])
                return False
            db.execute("""INSERT INTO device_key_outbox(event_id,license_id,device_hash,action,public_key_hex,revision,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (event.event_id, event.license_id, event.device_hash, event.action, event.public_key_hex,
                 event.revision, self.clock()))
        return True

    def checkpoint(self):
        return self.db.execute("SELECT checkpoint_seq FROM device_key_outbox_state WHERE id=1").fetchone()[0]

    def counts(self):
        return {r[0]: r[1] for r in self.db.execute("SELECT state,count(*) FROM device_key_outbox GROUP BY state")}

    def synced_key(self, device_hash):
        row = self.db.execute("SELECT * FROM device_key_sync WHERE device_hash=?", (device_hash,)).fetchone()
        return dict(row) if row else None

    def dispatch_once(self, batch=50):
        rows = self.db.execute("SELECT * FROM device_key_outbox WHERE state='PENDING' AND next_attempt_at<=? ORDER BY seq LIMIT ?",
                               (self.clock(), batch)).fetchall()
        if not rows:
            return {"acked": 0, "duplicate": 0, "conflict": 0, "retry": 0}
        events = [{"event_id": r["event_id"], "license_id": r["license_id"], "device_hash": r["device_hash"],
                   "action": r["action"], "public_key_hex": r["public_key_hex"], "revision": r["revision"]} for r in rows]
        body = canonical_json({"schema_version": 1, "events": events}).encode("utf-8")
        headers = self.signer.sign("POST", self.path, body)
        summary = {"acked": 0, "duplicate": 0, "conflict": 0, "retry": 0}
        try:
            reply = self.transport(headers, self.path, body)
        except (TransientError, OSError) as exc:
            with self._tx() as db:
                for row in rows:
                    attempts = row["attempts"] + 1
                    state = "FAILED" if attempts >= self.max_attempts else "PENDING"
                    delay = min(3600, self.base_delay * 2 ** min(attempts, 10))
                    db.execute("UPDATE device_key_outbox SET state=?,attempts=?,next_attempt_at=?,last_error=? WHERE seq=?",
                               (state, attempts, self.clock() + delay, type(exc).__name__, row["seq"]))
            summary["retry"] = len(rows)
            return summary
        data = reply.get("data") if isinstance(reply, dict) else None
        raw_acks = data.get("acks") if isinstance(data, dict) else None
        acks = {}
        if isinstance(raw_acks, list):
            for ack in raw_acks:
                if isinstance(ack, dict) and isinstance(ack.get("ack_event_id"), str):
                    acks[ack["ack_event_id"]] = ack
        with self._tx() as db:
            for row in rows:
                ack = acks.get(row["event_id"])
                status = ack.get("status") if ack else None
                if status == "CONFLICT":
                    db.execute("UPDATE device_key_outbox SET state='FAILED',last_error='WORKER_CONFLICT',worker_key_id=? WHERE seq=?",
                               (ack.get("worker_key_id"), row["seq"]))
                    summary["conflict"] += 1
                    continue
                if status not in ("APPLIED", "DUPLICATE"):
                    # Unknown, malformed or missing ACK: keep the row pending with
                    # bounded backoff; the checkpoint never skips it.
                    attempts = row["attempts"] + 1
                    state = "FAILED" if attempts >= self.max_attempts else "PENDING"
                    delay = min(3600, self.base_delay * 2 ** min(attempts, 10))
                    db.execute("UPDATE device_key_outbox SET state=?,attempts=?,next_attempt_at=?,last_error=? WHERE seq=?",
                               (state, attempts, self.clock() + delay,
                                "MISSING_ACK" if ack is None else f"UNKNOWN_ACK_{status}", row["seq"]))
                    summary["retry"] += 1
                    continue
                db.execute("UPDATE device_key_outbox SET state='ACKED',worker_key_id=?,last_error=NULL WHERE seq=?",
                           (ack.get("worker_key_id"), row["seq"]))
                summary["acked" if status == "APPLIED" else "duplicate"] += 1
                if ack.get("worker_key_id"):
                    db.execute("""INSERT INTO device_key_sync VALUES(?,?,?,?)
                        ON CONFLICT(device_hash) DO UPDATE SET worker_key_id=excluded.worker_key_id,
                        synced_revision=MAX(device_key_sync.synced_revision,excluded.synced_revision),
                        synced_at=excluded.synced_at""",
                        (row["device_hash"], ack["worker_key_id"], row["revision"], self.clock()))
            checkpoint = db.execute("SELECT checkpoint_seq FROM device_key_outbox_state WHERE id=1").fetchone()[0]
            while db.execute("SELECT 1 FROM device_key_outbox WHERE seq=? AND state='ACKED'", (checkpoint + 1,)).fetchone():
                checkpoint += 1
            db.execute("UPDATE device_key_outbox_state SET checkpoint_seq=?,updated_at=? WHERE id=1",
                       (checkpoint, self.clock()))
        return summary
