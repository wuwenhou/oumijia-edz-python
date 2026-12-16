"""License Server prototype: SQLite store and activation/reservation service.

Local prototype only (no production deployment). It is the Backend reference
for the Worker <-> License Server contract in M3_LICENSE_SERVER_PROTOCOL.md.

State machines
- device binding: one license -> exactly one device hash.
- reservation: RESERVED -> COMMITTED | RELEASED | EXPIRED (terminal).
- quota: charged only on COMMITTED, within the plan's rolling window.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from ..version_policy import ClientVersionError, parse_client_version
from . import keys, policy

AUDIENCE = "edz-catalog"
SESSION_TTL_SECONDS = 3600
RESERVATION_TTL_SECONDS = 900
MAX_SAFE_JSON_INTEGER = 9_007_199_254_740_991

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS plans(
        plan TEXT PRIMARY KEY,
        quota_limit INTEGER NOT NULL CHECK(quota_limit>=0),
        quota_window_seconds INTEGER NOT NULL CHECK(quota_window_seconds>0),
        max_devices INTEGER NOT NULL DEFAULT 1 CHECK(max_devices=1))""",
    """CREATE TABLE IF NOT EXISTS licenses(
        license_id TEXT PRIMARY KEY,
        key_hash TEXT NOT NULL UNIQUE,
        plan TEXT NOT NULL REFERENCES plans(plan),
        state TEXT NOT NULL CHECK(state IN ('ACTIVE','EXPIRED','REVOKED')),
        expires_at TEXT,
        created_at TEXT NOT NULL,
        activated_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS devices(
        device_hash TEXT PRIMARY KEY,
        license_id TEXT NOT NULL UNIQUE REFERENCES licenses(license_id),
        bound_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sessions(
        session_id TEXT PRIMARY KEY,
        license_id TEXT NOT NULL REFERENCES licenses(license_id),
        device_hash TEXT NOT NULL,
        issued_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS reservations(
        reservation_id TEXT PRIMARY KEY,
        license_id TEXT NOT NULL REFERENCES licenses(license_id),
        device_hash TEXT NOT NULL,
        version_id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        expected_sha256 TEXT NOT NULL CHECK(length(expected_sha256)=64),
        expected_size_bytes INTEGER NOT NULL CHECK(expected_size_bytes>0),
        state TEXT NOT NULL CHECK(state IN ('RESERVED','COMMITTED','RELEASED','EXPIRED')),
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        committed_at TEXT,
        released_at TEXT,
        release_reason TEXT,
        reported_sha256 TEXT,
        reported_size_bytes INTEGER,
        UNIQUE(license_id, idempotency_key))""",
    """CREATE TABLE IF NOT EXISTS quota_events(
        event_id INTEGER PRIMARY KEY,
        license_id TEXT NOT NULL REFERENCES licenses(license_id),
        reservation_id TEXT NOT NULL UNIQUE REFERENCES reservations(reservation_id),
        charged_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS audit_log(
        seq INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        license_id TEXT,
        device_hash TEXT,
        reservation_id TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}' CHECK(length(detail_json)<=4096))""",
    """CREATE TABLE IF NOT EXISTS request_nonces(
        nonce TEXT PRIMARY KEY,
        seen_at TEXT NOT NULL)""",
)


class LicenseError(Exception):
    def __init__(self, code: str, detail=None):
        self.code = code
        self.detail = detail
        super().__init__(code)


class LicenseService:
    def __init__(self, path, *, pepper: bytes, token_secrets: dict, kid: str = "k1", clock=time.time):
        if len(pepper) < 32:
            raise ValueError("pepper must be at least 32 bytes")
        if kid not in token_secrets or len(token_secrets[kid]) < 32:
            raise ValueError("token secret for the active kid must be at least 32 bytes")
        self.pepper = pepper
        self.token_secrets = token_secrets
        self.kid = kid
        self.clock = clock
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        with self.tx():
            for statement in SCHEMA:
                self.db.execute(statement)
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(licenses)")}
            if "activated_at" not in columns:
                self.db.execute("ALTER TABLE licenses ADD COLUMN activated_at TEXT")

    @contextmanager
    def tx(self):
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            else:
                self.db.execute("COMMIT")

    def close(self):
        self.db.close()

    # ---------------------------------------------------------------- helpers
    def _now(self):
        return self.clock()

    def _iso(self, stamp):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))

    def _audit(self, action, *, license_id=None, device_hash=None, reservation_id=None, detail=None):
        self.db.execute("INSERT INTO audit_log(at,actor,action,license_id,device_hash,reservation_id,detail_json) VALUES(?,?,?,?,?,?,?)",
                        (self._iso(self._now()), "license-server", action, license_id, device_hash, reservation_id,
                         json.dumps(detail or {}, sort_keys=True)[:4096]))

    def _license(self, license_id):
        return self.db.execute("SELECT * FROM licenses WHERE license_id=?", (license_id,)).fetchone()

    def _active_license(self, row):
        if row is None:
            raise LicenseError("UNKNOWN_LICENSE")
        if row["state"] == "REVOKED":
            raise LicenseError("LICENSE_REVOKED")
        if row["state"] == "EXPIRED" or (row["expires_at"] and row["expires_at"] <= self._iso(self._now())):
            raise LicenseError("LICENSE_EXPIRED")
        return row

    # ------------------------------------------------------------- admin/test
    def create_plan(self, plan, quota_limit, quota_window_seconds):
        with self.tx():
            self.db.execute("INSERT INTO plans(plan,quota_limit,quota_window_seconds) VALUES(?,?,?)",
                            (plan, quota_limit, quota_window_seconds))

    def create_license(self, raw_key, *, plan="basic", state="ACTIVE", expires_at=None, license_id=None):
        key = keys.normalize_license_key(raw_key)
        license_id = license_id or keys.new_id("lic")
        with self.tx():
            self.db.execute("INSERT INTO licenses(license_id,key_hash,plan,state,expires_at,created_at) VALUES(?,?,?,?,?,?)",
                            (license_id, keys.keyed_hash(self.pepper, key, "license"), plan, state,
                             expires_at, self._iso(self._now())))
            self._audit("LICENSE_CREATED", license_id=license_id, detail={"plan": plan, "state": state})
        return license_id

    # ------------------------------------------------------------ activation
    def activate(self, raw_key, device_id, client_version):
        try:
            key = keys.normalize_license_key(raw_key)
        except keys.KeyError_ as exc:
            raise LicenseError(exc.code) from None
        if not isinstance(device_id, str) or not 8 <= len(device_id) <= 200:
            raise LicenseError("INVALID_DEVICE_ID")
        try:
            parse_client_version(client_version)
        except ClientVersionError as exc:
            raise LicenseError("INVALID_CLIENT_VERSION", exc.code) from None
        device_hash = keys.keyed_hash(self.pepper, device_id, "device")
        now = self._now()
        reason = None
        with self.tx():
            row = self.db.execute("SELECT * FROM licenses WHERE key_hash=?",
                                  (keys.keyed_hash(self.pepper, key, "license"),)).fetchone()
            if row is None:
                reason = "INVALID_LICENSE_KEY"
            else:
                try:
                    self._active_license(row)
                except LicenseError as exc:
                    reason = exc.code
            if reason is None:
                bound = self.db.execute("SELECT device_hash FROM devices WHERE license_id=?", (row["license_id"],)).fetchone()
                if bound is None:
                    self.db.execute("INSERT INTO devices VALUES(?,?,?)", (device_hash, row["license_id"], self._iso(now)))
                    self._audit("DEVICE_BOUND", license_id=row["license_id"], device_hash=device_hash)
                elif bound["device_hash"] != device_hash:
                    reason = "DEVICE_MISMATCH"
            if reason is None:
                # The 30-day entitlement period is anchored at the FIRST successful activation.
                self.db.execute("UPDATE licenses SET activated_at=COALESCE(activated_at, ?) WHERE license_id=?",
                                (self._iso(now), row["license_id"]))
                plan = self.db.execute("SELECT * FROM plans WHERE plan=?", (row["plan"],)).fetchone()
                if plan is None:
                    reason = "UNKNOWN_PLAN"
                else:
                    session_id = keys.new_id("ses")
                    expires = now + SESSION_TTL_SECONDS
                    self.db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,NULL)",
                                    (session_id, row["license_id"], device_hash, self._iso(now), self._iso(expires)))
                    self._audit("SESSION_ISSUED", license_id=row["license_id"], device_hash=device_hash)
                    claims = {"sub": row["license_id"], "dev": device_hash, "aud": AUDIENCE,
                              "iat": int(now), "exp": int(expires), "jti": session_id, "plan": row["plan"]}
                    token = keys.issue_session_token(self.token_secrets[self.kid], self.kid, claims)
        if reason is not None:
            with self.tx():
                self._audit("ACTIVATION_REJECTED", detail={"reason": reason})
            raise LicenseError(reason)
        # Public activation DTO only: internal plan quota fields are never
        # returned to a customer (they remain server-side policy).
        return {"license_ref": row["license_id"], "session_token": token,
                "expires_at": self._iso(expires), "plan": row["plan"]}

    def verify_session(self, token):
        try:
            claims = keys.verify_session_token(self.token_secrets, token, audience=AUDIENCE, now=self._now())
        except keys.KeyError_ as exc:
            raise LicenseError(exc.code) from None
        row = self.db.execute("SELECT * FROM sessions WHERE session_id=?", (claims["jti"],)).fetchone()
        if row is None:
            raise LicenseError("UNAUTHORIZED")
        if row["revoked_at"] is not None or row["expires_at"] <= self._iso(self._now()):
            raise LicenseError("UNAUTHORIZED_REVOKED")
        return claims

    def revoke_session(self, session_id):
        with self.tx():
            changed = self.db.execute("UPDATE sessions SET revoked_at=? WHERE session_id=? AND revoked_at IS NULL",
                                      (self._iso(self._now()), session_id)).rowcount
            self._audit("SESSION_REVOKED", detail={"session": session_id, "changed": changed})
        return changed == 1

    # ------------------------------------------------------------ reservations
    @staticmethod
    def _request_hash(version_id, sha256, size):
        canonical = json.dumps({"version_id": version_id, "sha256": sha256, "size_bytes": size}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def _check_identity(self, license_id, device_hash):
        if self.db.execute("SELECT 1 FROM devices WHERE license_id=? AND device_hash=?", (license_id, device_hash)).fetchone() is None:
            raise LicenseError("DEVICE_MISMATCH")

    @staticmethod
    def _validate_artifact(version_id, sha256, size):
        if not isinstance(version_id, str) or not 1 <= len(version_id) <= 128:
            raise LicenseError("INVALID_VERSION_ID")
        if not isinstance(sha256, str) or len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
            raise LicenseError("INVALID_SHA256")
        if type(size) is not int or not 1 <= size <= MAX_SAFE_JSON_INTEGER:
            raise LicenseError("INVALID_SIZE")

    def reserve(self, claims, version_id, idempotency_key, expected_sha256, expected_size_bytes):
        if not isinstance(idempotency_key, str) or not 8 <= len(idempotency_key) <= 128:
            raise LicenseError("INVALID_IDEMPOTENCY_KEY")
        self._validate_artifact(version_id, expected_sha256, expected_size_bytes)
        license_id, device_hash = claims["sub"], claims["dev"]
        request_hash = self._request_hash(version_id, expected_sha256, expected_size_bytes)
        now = self._now()
        with self.tx():
            self._active_license(self._license(license_id))
            self._check_identity(license_id, device_hash)
            stale_rows = self.db.execute(
                "SELECT reservation_id FROM reservations WHERE license_id=? AND state='RESERVED' AND expires_at<=?",
                (license_id, self._iso(now)),
            ).fetchall()
            for stale in stale_rows:
                self.db.execute("UPDATE reservations SET state='EXPIRED' WHERE reservation_id=?", (stale["reservation_id"],))
                self._audit("EXPIRED", license_id=license_id, reservation_id=stale["reservation_id"])
            existing = self.db.execute("SELECT * FROM reservations WHERE license_id=? AND idempotency_key=?",
                                       (license_id, idempotency_key)).fetchone()
            if existing is not None:
                if existing["request_hash"] != request_hash:
                    raise LicenseError("IDEMPOTENCY_CONFLICT")
                return dict(existing)
            plan = self.db.execute("SELECT p.* FROM plans p JOIN licenses l USING(plan) WHERE l.license_id=?",
                                   (license_id,)).fetchone()
            anchor = self.db.execute("SELECT activated_at FROM licenses WHERE license_id=?", (license_id,)).fetchone()[0]
            _, period_start, period_end = policy.period_bounds(anchor or self._iso(now), now, plan["quota_window_seconds"])
            committed = self.db.execute("SELECT count(*) FROM quota_events WHERE license_id=? AND charged_at>=? AND charged_at<?",
                                        (license_id, self._iso(period_start), self._iso(period_end))).fetchone()[0]
            live = self.db.execute("SELECT count(*) FROM reservations WHERE license_id=? AND state='RESERVED' AND expires_at>?",
                                   (license_id, self._iso(now))).fetchone()[0]
            quota_detail = None
            if committed + live >= plan["quota_limit"]:
                # Owner decision (Issue #5 comment 7770508507): quota exhaustion
                # is LIMIT_REACHED / HTTP 429 and retry_after counts down to the
                # END of the current entitlement period, not a fixed backoff.
                quota_detail = {"committed": committed, "live": live, "limit": plan["quota_limit"],
                                "period_end": self._iso(period_end),
                                "retry_after": max(0, int(period_end - now))}
            else:
                reservation_id = keys.new_id("res")
                expires = now + RESERVATION_TTL_SECONDS
                self.db.execute("""INSERT INTO reservations(reservation_id,license_id,device_hash,version_id,idempotency_key,
                    request_hash,expected_sha256,expected_size_bytes,state,created_at,expires_at)
                    VALUES(?,?,?,?,?,?,?,?,'RESERVED',?,?)""",
                    (reservation_id, license_id, device_hash, version_id, idempotency_key, request_hash,
                     expected_sha256, expected_size_bytes, self._iso(now), self._iso(expires)))
                self._audit("RESERVED", license_id=license_id, device_hash=device_hash, reservation_id=reservation_id,
                            detail={"version_id": version_id})
                return dict(self.db.execute("SELECT * FROM reservations WHERE reservation_id=?", (reservation_id,)).fetchone())
        with self.tx():
            self._audit("RESERVE_REJECTED", license_id=license_id, detail={"reason": "LIMIT_REACHED", **(quota_detail or {})})
        raise LicenseError("LIMIT_REACHED", quota_detail)

    def commit(self, reservation_id, device_hash, reported_sha256, reported_size_bytes):
        if type(reported_size_bytes) is not int or not 1 <= reported_size_bytes <= MAX_SAFE_JSON_INTEGER:
            raise LicenseError("INVALID_SIZE")
        if not isinstance(reported_sha256, str) or len(reported_sha256) != 64 or any(c not in "0123456789abcdef" for c in reported_sha256):
            raise LicenseError("INVALID_SHA256")
        now = self._now()
        error = None
        with self.tx():
            row = self.db.execute("SELECT * FROM reservations WHERE reservation_id=?", (reservation_id,)).fetchone()
            if row is None:
                error = ("UNKNOWN_RESERVATION", None)
            elif row["device_hash"] != device_hash:
                error = ("DEVICE_MISMATCH", None)
            elif row["state"] == "COMMITTED":
                if row["reported_sha256"] == reported_sha256 and row["reported_size_bytes"] == reported_size_bytes:
                    return dict(row)  # idempotent replay
                error = ("COMMIT_CONFLICT", None)
            elif row["state"] == "EXPIRED":
                error = ("RESERVATION_EXPIRED", None)
            elif row["state"] == "RELEASED":
                error = ("RESERVATION_NOT_ACTIVE", "RELEASED")
            elif row["expires_at"] <= self._iso(now):
                self.db.execute("UPDATE reservations SET state='EXPIRED' WHERE reservation_id=?", (reservation_id,))
                self._audit("EXPIRED", license_id=row["license_id"], reservation_id=reservation_id)
                error = ("RESERVATION_EXPIRED", None)
            elif reported_sha256 != row["expected_sha256"] or reported_size_bytes != row["expected_size_bytes"]:
                self._audit("COMMIT_REJECTED", license_id=row["license_id"], reservation_id=reservation_id,
                            detail={"reason": "HASH_OR_SIZE_MISMATCH"})
                error = ("HASH_MISMATCH", None)
            else:
                self.db.execute("""UPDATE reservations SET state='COMMITTED', committed_at=?, reported_sha256=?, reported_size_bytes=?
                    WHERE reservation_id=?""", (self._iso(now), reported_sha256, reported_size_bytes, reservation_id))
                self.db.execute("INSERT INTO quota_events(license_id,reservation_id,charged_at) VALUES(?,?,?)",
                                (row["license_id"], reservation_id, self._iso(now)))
                self._audit("COMMITTED", license_id=row["license_id"], reservation_id=reservation_id)
                return dict(self.db.execute("SELECT * FROM reservations WHERE reservation_id=?", (reservation_id,)).fetchone())
        raise LicenseError(*error)

    def release(self, reservation_id, device_hash, reason):
        if not isinstance(reason, str) or not 1 <= len(reason) <= 64:
            raise LicenseError("INVALID_REASON")
        with self.tx():
            row = self.db.execute("SELECT * FROM reservations WHERE reservation_id=?", (reservation_id,)).fetchone()
            if row is None:
                raise LicenseError("UNKNOWN_RESERVATION")
            if row["device_hash"] != device_hash:
                raise LicenseError("DEVICE_MISMATCH")
            if row["state"] == "COMMITTED":
                # Owner decision (row 5): a release for an already COMMITTED
                # reservation returns the persisted COMMITTED DTO with HTTP 200.
                # It is an idempotent no-op: no refund, no usage decrement, no
                # second quota event, no state change, COMMITTED stays terminal.
                self._audit("RELEASE_NOOP_COMMITTED", license_id=row["license_id"],
                            device_hash=device_hash, reservation_id=reservation_id)
                return dict(row)
            if row["state"] in ("RELEASED", "EXPIRED"):
                return dict(row)  # idempotent terminal replay
            now = self._now()
            if row["expires_at"] <= self._iso(now):
                self.db.execute("UPDATE reservations SET state='EXPIRED' WHERE reservation_id=?", (reservation_id,))
                self._audit("EXPIRED", license_id=row["license_id"], reservation_id=reservation_id)
                return dict(self.db.execute("SELECT * FROM reservations WHERE reservation_id=?",
                                             (reservation_id,)).fetchone())
            self.db.execute("UPDATE reservations SET state='RELEASED', released_at=?, release_reason=? WHERE reservation_id=?",
                            (self._iso(now), reason, reservation_id))
            self._audit("RELEASED", license_id=row["license_id"], reservation_id=reservation_id, detail={"reason": reason})
            return dict(self.db.execute("SELECT * FROM reservations WHERE reservation_id=?", (reservation_id,)).fetchone())

    def get_reservation(self, reservation_id, device_hash):
        """Read-only lookup for the deferred-URL poll (GET by download_id).

        Never mutates state: a stale RESERVED row is reported as RESERVED here;
        the reserve replay/commit paths perform the authoritative EXPIRED
        transition. No URL is stored or returned by the License Server.
        """
        row = self.db.execute("SELECT * FROM reservations WHERE reservation_id=?", (reservation_id,)).fetchone()
        if row is None:
            raise LicenseError("UNKNOWN_RESERVATION")
        if row["device_hash"] != device_hash:
            raise LicenseError("DEVICE_MISMATCH")
        return dict(row)

    def expire_stale(self):
        now = self._iso(self._now())
        with self.tx():
            stale = [r[0] for r in self.db.execute("SELECT reservation_id FROM reservations WHERE state='RESERVED' AND expires_at<=?", (now,))]
            for reservation_id in stale:
                self.db.execute("UPDATE reservations SET state='EXPIRED' WHERE reservation_id=?", (reservation_id,))
                self._audit("EXPIRED", reservation_id=reservation_id)
        return stale

    def quota_usage(self, license_id):
        plan = self.db.execute("SELECT p.* FROM plans p JOIN licenses l USING(plan) WHERE l.license_id=?", (license_id,)).fetchone()
        now = self._now()
        anchor = self.db.execute("SELECT activated_at FROM licenses WHERE license_id=?", (license_id,)).fetchone()[0]
        _, period_start, period_end = policy.period_bounds(anchor or self._iso(now), now, plan["quota_window_seconds"])
        committed = self.db.execute("SELECT count(*) FROM quota_events WHERE license_id=? AND charged_at>=? AND charged_at<?",
                                    (license_id, self._iso(period_start), self._iso(period_end))).fetchone()[0]
        live = self.db.execute("SELECT count(*) FROM reservations WHERE license_id=? AND state='RESERVED' AND expires_at>?",
                               (license_id, self._iso(now))).fetchone()[0]
        return {"committed": committed, "live": live, "limit": plan["quota_limit"],
                "window_seconds": plan["quota_window_seconds"],
                "period_start": self._iso(period_start), "period_end": self._iso(period_end)}
