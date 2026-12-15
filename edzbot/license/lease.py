"""Offline License Lease and download credits (Ed25519-signed grants).

Implements the AGENT-02 side of the M3 policy in Issue #7:

- FREE: 30 successfully completed downloads per 30-day entitlement period.
- VIP: quota read from server-side plan configuration (default DENY when absent).
- Periods are 30-day windows anchored at license creation and rolled lazily.
- A lease is valid for at most 72 hours and never beyond the period end
  (``exp = min(iat + 72h, period_end)``). A 12-hour sync cadence is a client
  behavior documented in the DTO, not enforced here.
- Credits granted to devices never overlap: outstanding ACTIVE grants are
  subtracted before a new grant is issued under ``BEGIN IMMEDIATE``.
- One credit per unique ``download_id``; retry/resume of the same download is
  idempotent and never charges twice.
- The private Ed25519 key never leaves the License Server boundary; Windows
  and the Worker receive public verification keys only.

This module is a local prototype: no production service, no real keys and no
customer data. It is independent of the Telegram runtime.
"""
from __future__ import annotations

import base64
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager

LEASE_PREFIX = "oumj-lease1"
LEASE_AUDIENCE = "oumijia-catalog"
LEASE_ISSUER = "oumijia-license-server"
LEASE_VERSION = 1
LEASE_MAX_HOURS = 72
SYNC_INTERVAL_HOURS = 12
FREE_PLAN = "FREE"
FREE_QUOTA = 30
FREE_PERIOD_SECONDS = 30 * 86400
MAX_CREDITS_PER_GRANT = 10000

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS plan_config(
        plan TEXT PRIMARY KEY,
        quota_limit INTEGER NOT NULL CHECK(quota_limit>=0),
        period_seconds INTEGER NOT NULL CHECK(period_seconds>0),
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS license_periods(
        license_id TEXT NOT NULL,
        period_index INTEGER NOT NULL CHECK(period_index>=0),
        period_start TEXT NOT NULL,
        period_end TEXT NOT NULL,
        PRIMARY KEY(license_id, period_index))""",
    """CREATE TABLE IF NOT EXISTS license_grants(
        grant_id TEXT PRIMARY KEY,
        license_id TEXT NOT NULL,
        device_hash TEXT NOT NULL,
        lease_id TEXT NOT NULL UNIQUE,
        period_index INTEGER NOT NULL,
        credits_granted INTEGER NOT NULL CHECK(credits_granted>=0),
        credits_used INTEGER NOT NULL DEFAULT 0 CHECK(credits_used>=0 AND credits_used<=credits_granted),
        state TEXT NOT NULL CHECK(state IN ('ACTIVE','RECONCILED','EXPIRED','REVOKED')),
        issued_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        reconciled_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS download_credits(
        download_id TEXT PRIMARY KEY,
        license_id TEXT NOT NULL,
        device_hash TEXT NOT NULL,
        grant_id TEXT REFERENCES license_grants(grant_id),
        sha256 TEXT NOT NULL CHECK(length(sha256)=64),
        size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
        charged_at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_grants_license ON license_grants(license_id, period_index, state)",
)


class LeaseError(Exception):
    def __init__(self, code, detail=None):
        self.code = code
        self.detail = detail
        super().__init__(code)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    except ImportError:
        raise LeaseError("ED25519_UNAVAILABLE", "install requirements-license.txt (cryptography)") from None
    return Ed25519PrivateKey, Ed25519PublicKey


def _iso(stamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def _epoch(text: str) -> int:
    import calendar
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


class LeaseAuthority:
    def __init__(self, path, *, kid, private_seed_hex=None, clock=time.time):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.kid = kid
        self.clock = clock
        Ed25519PrivateKey, _ = _ed25519()
        if private_seed_hex is None:
            raise LeaseError("MISSING_SIGNING_KEY", "private seed required on the License Server only")
        seed = bytes.fromhex(private_seed_hex)
        if len(seed) != 32:
            raise LeaseError("INVALID_SIGNING_KEY")
        self._private = Ed25519PrivateKey.from_private_bytes(seed)
        with self.tx():
            for statement in SCHEMA:
                self.db.execute(statement)

    @contextmanager
    def tx(self):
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

    def public_key_hex(self) -> str:
        from cryptography.hazmat.primitives import serialization
        return self._private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()

    # ------------------------------------------------------------- policy
    def configure_plan(self, plan, quota_limit, period_seconds, *, now=None):
        """Owner-authored plan configuration (VIP included). Never hard-coded here."""
        now = self.clock() if now is None else now
        with self.tx() as db:
            db.execute("INSERT INTO plan_config VALUES(?,?,?,?) ON CONFLICT(plan) DO UPDATE SET quota_limit=excluded.quota_limit, period_seconds=excluded.period_seconds, updated_at=excluded.updated_at",
                       (plan, quota_limit, period_seconds, _iso(now)))

    def plan_policy(self, plan):
        if plan == FREE_PLAN:
            return FREE_QUOTA, FREE_PERIOD_SECONDS
        row = self.db.execute("SELECT * FROM plan_config WHERE plan=?", (plan,)).fetchone()
        if row is None:
            raise LeaseError("PLAN_NOT_CONFIGURED", plan)
        return row["quota_limit"], row["period_seconds"]

    def period(self, license_id):
        row = self.db.execute("SELECT created_at, plan FROM licenses WHERE license_id=?", (license_id,)).fetchone()
        if row is None:
            raise LeaseError("UNKNOWN_LICENSE")
        quota, seconds = self.plan_policy(row["plan"])
        anchor = _epoch(row["created_at"])
        now = self.clock()
        index = max(0, int((now - anchor) // seconds))
        start = anchor + index * seconds
        end = start + seconds
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO license_periods VALUES(?,?,?,?)",
                       (license_id, index, _iso(start), _iso(end)))
        return index, start, end, quota

    def _expire_grants(self, license_id, now):
        self.db.execute("""UPDATE license_grants SET state='EXPIRED'
            WHERE license_id=? AND state='ACTIVE' AND expires_at<=?""", (license_id, _iso(now)))

    def credits_status(self, license_id):
        index, start, end, quota = self.period(license_id)
        now = self.clock()
        with self.tx():
            self._expire_grants(license_id, now)
        used = self.db.execute("""SELECT count(*) FROM download_credits d
            WHERE d.license_id=? AND d.charged_at>=? AND d.charged_at<?""",
            (license_id, _iso(start), _iso(end))).fetchone()[0]
        outstanding = self.db.execute("""SELECT COALESCE(SUM(credits_granted-credits_used),0) FROM license_grants
            WHERE license_id=? AND period_index=? AND state='ACTIVE'""", (license_id, index)).fetchone()[0]
        return {"period_index": index, "period_start": _iso(start), "period_end": _iso(end),
                "quota": quota, "used": used, "outstanding_granted": outstanding,
                "available": max(0, quota - used - outstanding)}

    # ------------------------------------------------------------- issue
    def issue(self, license_id, device_hash, *, ttl_hours=LEASE_MAX_HOURS):
        if not 1 <= ttl_hours <= LEASE_MAX_HOURS:
            raise LeaseError("INVALID_TTL")
        now = self.clock()
        index, start, end, quota = self.period(license_id)
        iat = int(now)
        exp = min(iat + ttl_hours * 3600, int(end))
        if exp <= iat:
            raise LeaseError("PERIOD_ENDED")
        license_row = self.db.execute("SELECT plan, state FROM licenses WHERE license_id=?", (license_id,)).fetchone()
        if license_row["state"] != "ACTIVE":
            raise LeaseError("LICENSE_NOT_ACTIVE")
        if self.db.execute("SELECT 1 FROM devices WHERE license_id=? AND device_hash=?",
                           (license_id, device_hash)).fetchone() is None:
            raise LeaseError("DEVICE_MISMATCH")
        with self.tx() as db:
            self._expire_grants(license_id, now)
            used = db.execute("""SELECT count(*) FROM download_credits WHERE license_id=?
                AND charged_at>=? AND charged_at<?""", (license_id, _iso(start), _iso(end))).fetchone()[0]
            outstanding = db.execute("""SELECT COALESCE(SUM(credits_granted-credits_used),0) FROM license_grants
                WHERE license_id=? AND period_index=? AND state='ACTIVE'""", (license_id, index)).fetchone()[0]
            available = quota - used - outstanding
            if available <= 0:
                raise LeaseError("QUOTA_EXHAUSTED", {"used": used, "outstanding": outstanding, "quota": quota})
            granted = min(available, MAX_CREDITS_PER_GRANT)
            grant_id = "gr_" + uuid.uuid4().hex
            lease_id = "le_" + uuid.uuid4().hex
            db.execute("""INSERT INTO license_grants(grant_id,license_id,device_hash,lease_id,period_index,
                credits_granted,credits_used,state,issued_at,expires_at) VALUES(?,?,?,?,?,?,0,'ACTIVE',?,?)""",
                (grant_id, license_id, device_hash, lease_id, index, granted, _iso(iat), _iso(exp)))
            payload = {"v": LEASE_VERSION, "typ": "offline-lease", "iss": LEASE_ISSUER, "aud": LEASE_AUDIENCE,
                       "kid": self.kid, "sub": license_id, "dev": device_hash, "plan": license_row["plan"],
                       "period_start": int(start), "period_end": int(end), "period_index": index,
                       "grant_id": grant_id, "lease_id": lease_id,
                       "credits_granted": granted, "credits_remaining": granted,
                       "iat": iat, "exp": exp}
            token = self.sign(payload)
        return {"lease_token": token, "payload": payload}

    def sign(self, payload: dict) -> str:
        body = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        signature = _b64url(self._private.sign(f"{LEASE_PREFIX}.{body}".encode("ascii")))
        return f"{LEASE_PREFIX}.{body}.{signature}"

    # ------------------------------------------------------------- verify
    @staticmethod
    def verify(token, public_keys_by_kid, *, device_hash=None, audience=LEASE_AUDIENCE, now=None):
        """Verify an offline lease. Stable error codes; fails closed."""
        _, Ed25519PublicKey = _ed25519()
        now = time.time() if now is None else now
        if not isinstance(token, str) or len(token) > 8192:
            raise LeaseError("LEASE_INVALID")
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != LEASE_PREFIX:
            raise LeaseError("LEASE_INVALID")
        try:
            payload_bytes = _unb64url(parts[1])
            if _b64url(payload_bytes) != parts[1]:
                raise LeaseError("LEASE_INVALID")
            payload = json.loads(payload_bytes)
        except (ValueError, json.JSONDecodeError):
            raise LeaseError("LEASE_INVALID") from None
        if not isinstance(payload, dict) or not all(k in payload for k in
                ("v","typ","iss","aud","kid","sub","dev","plan","period_start","period_end","period_index",
                 "grant_id","lease_id","credits_granted","credits_remaining","iat","exp")):
            raise LeaseError("LEASE_CLAIMS")
        kid = payload["kid"]
        public_key = public_keys_by_kid.get(kid)
        if public_key is None:
            raise LeaseError("LEASE_UNKNOWN_KID")
        try:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key))
            signature = _unb64url(parts[2])
            if _b64url(signature) != parts[2]:
                raise LeaseError("LEASE_INVALID")
            key.verify(signature, f"{LEASE_PREFIX}.{parts[1]}".encode("ascii"))
        except LeaseError:
            raise
        except Exception:
            raise LeaseError("LEASE_INVALID_SIGNATURE") from None
        if payload["typ"] != "offline-lease" or payload["iss"] != LEASE_ISSUER or payload["v"] != LEASE_VERSION:
            raise LeaseError("LEASE_CLAIMS")
        if payload["aud"] != audience:
            raise LeaseError("LEASE_AUDIENCE")
        for name in ("sub", "dev", "plan", "grant_id", "lease_id"):
            if not isinstance(payload[name], str) or not payload[name]:
                raise LeaseError("LEASE_CLAIMS")
        for name in ("period_start", "period_end", "period_index", "credits_granted", "credits_remaining", "iat", "exp"):
            if type(payload[name]) is not int:
                raise LeaseError("LEASE_CLAIMS")
        if not (payload["period_start"] < payload["period_end"]):
            raise LeaseError("LEASE_PERIOD")
        if not (payload["iat"] < payload["exp"] <= payload["period_end"]):
            raise LeaseError("LEASE_PERIOD")
        if payload["exp"] - payload["iat"] > LEASE_MAX_HOURS * 3600:
            raise LeaseError("LEASE_TTL")
        if not (0 <= payload["credits_remaining"] <= payload["credits_granted"]):
            raise LeaseError("LEASE_CLAIMS")
        if device_hash is not None and payload["dev"] != device_hash:
            raise LeaseError("LEASE_DEVICE_MISMATCH")
        if payload["exp"] <= now:
            raise LeaseError("LEASE_EXPIRED")
        if payload["iat"] > now + 300:
            raise LeaseError("LEASE_IAT_FUTURE")
        return payload

    # ------------------------------------------------------------- reconcile
    def reconcile(self, lease_id, downloads):
        """Charge credits for completed downloads; idempotent per download_id.

        ``downloads``: iterable of dicts with download_id, sha256, size_bytes.
        Only call for downloads that completed with verified integrity.
        """
        now = self.clock()
        charged = []
        with self.tx() as db:
            grant = db.execute("SELECT * FROM license_grants WHERE lease_id=?", (lease_id,)).fetchone()
            if grant is None:
                raise LeaseError("UNKNOWN_LEASE")
            if grant["state"] == "REVOKED":
                raise LeaseError("LEASE_REVOKED")
            used = grant["credits_used"]
            for item in downloads:
                download_id = item["download_id"]
                sha = item["sha256"]
                size = int(item["size_bytes"])
                if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha) or size <= 0:
                    raise LeaseError("INVALID_DOWNLOAD_EVIDENCE")
                existing = db.execute("SELECT grant_id FROM download_credits WHERE download_id=?", (download_id,)).fetchone()
                if existing is not None:
                    if existing["grant_id"] != grant["grant_id"]:
                        raise LeaseError("DOWNLOAD_ID_CONFLICT")
                    continue  # idempotent replay
                if used >= grant["credits_granted"]:
                    raise LeaseError("CREDIT_EXHAUSTED", download_id)
                db.execute("""INSERT INTO download_credits(download_id,license_id,device_hash,grant_id,sha256,size_bytes,charged_at)
                    VALUES(?,?,?,?,?,?,?)""",
                    (download_id, grant["license_id"], grant["device_hash"], grant["grant_id"], sha, size, _iso(now)))
                used += 1
                charged.append(download_id)
            state = "RECONCILED" if used >= grant["credits_granted"] else grant["state"]
            db.execute("UPDATE license_grants SET credits_used=?, state=?, reconciled_at=? WHERE grant_id=?",
                       (used, state, _iso(now), grant["grant_id"]))
        return {"charged": charged, "charged_count": len(charged), "credits_used": used}

    def revoke_lease(self, lease_id, reason):
        with self.tx() as db:
            changed = db.execute("UPDATE license_grants SET state='REVOKED' WHERE lease_id=? AND state IN ('ACTIVE','RECONCILED')",
                                 (lease_id,)).rowcount
        return changed == 1
