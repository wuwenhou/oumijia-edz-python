"""Offline License Lease and download credits (Ed25519-signed grants).

Implements the AGENT-02 side of the M3 policy in Issue #7, with the v1 owner
decisions and the Phase-2 coordinator corrections:

- Entitlement periods are plan-configured 30-day windows anchored at the FIRST
  SUCCESSFUL ACTIVATION (``licenses.activated_at``).
- One quota source: the ``plans`` table (shared with LicenseService). No second
  plan configuration exists. VIP with no configured plan is DENIED.
- A grant keeps its credits reserved after wall-clock expiry
  (``AWAITING_RECONCILIATION``) until the Worker closes it with authenticated
  evidence (``close_grant``) proving no outstanding D1 reservations.
- Usage rows are attributed to the grant's original ``period_index``;
  reconciliation arrival time is audit metadata only.
- ``download_id`` replay is idempotent only when the whole evidence tuple
  (SHA-256, size, license, device, period) matches; otherwise it is a stable
  conflict with an audit record.
- One active device per license in v1; rebinding is online-only, bounded, keeps
  old grant credits reserved, and revokes old sessions.
- The lease payload carries no mutable remaining counter; consumption lives in
  Worker/D1. ``dev`` is not proof-of-possession: a device keypair proof is
  verified separately.

Prototype only: no production service, no real keys, no customer data. It is
independent of the Telegram runtime.
"""
from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager

from . import policy

LEASE_PREFIX = "oumj-lease1"
LEASE_AUDIENCE = "oumijia-catalog"
LEASE_ISSUER = "oumijia-license-server"
LEASE_VERSION = 2
LEASE_MAX_HOURS = 72
SYNC_INTERVAL_HOURS = 12
DEVICE_PROOF_PREFIX = "oumj-device-proof1"

SCHEMA = (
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
        state TEXT NOT NULL CHECK(state IN ('ACTIVE','AWAITING_RECONCILIATION','CLOSED','REVOKED')),
        issued_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        reconciled_at TEXT,
        closed_at TEXT,
        close_evidence TEXT)""",
    """CREATE TABLE IF NOT EXISTS download_credits(
        download_id TEXT PRIMARY KEY,
        license_id TEXT NOT NULL,
        device_hash TEXT NOT NULL,
        grant_id TEXT NOT NULL REFERENCES license_grants(grant_id),
        period_index INTEGER NOT NULL,
        sha256 TEXT NOT NULL CHECK(length(sha256)=64),
        size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
        charged_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS license_rebinds(
        rebind_id TEXT PRIMARY KEY,
        license_id TEXT NOT NULL,
        period_index INTEGER NOT NULL,
        old_device_hash TEXT,
        new_device_hash TEXT NOT NULL,
        support_override INTEGER NOT NULL CHECK(support_override IN (0,1)),
        at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS device_keys(
        device_hash TEXT PRIMARY KEY,
        public_key_hex TEXT NOT NULL CHECK(length(public_key_hex)=64),
        created_at TEXT NOT NULL,
        revoked_at TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_grants_license ON license_grants(license_id, period_index, state)",
    "CREATE INDEX IF NOT EXISTS idx_credits_license ON download_credits(license_id, period_index)",
)


class _Conflict(Exception):
    def __init__(self, download_id):
        self.download_id = download_id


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


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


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

    # ------------------------------------------------------------- helpers
    def _audit(self, action, *, license_id=None, device_hash=None, detail=None):
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_log'").fetchone() is None:
            return
        self.db.execute("INSERT INTO audit_log(at,actor,action,license_id,device_hash,detail_json) VALUES(?,?,?,?,?,?)",
                        (policy.iso(self.clock()), "license-server", action, license_id, device_hash,
                         json.dumps(detail or {}, sort_keys=True)[:4096]))

    def _license(self, license_id):
        row = self.db.execute("SELECT * FROM licenses WHERE license_id=?", (license_id,)).fetchone()
        if row is None:
            raise LeaseError("UNKNOWN_LICENSE")
        return row

    # ------------------------------------------------------------- policy
    def plan_policy(self, plan):
        """Single quota source: the shared plans table."""
        row = self.db.execute("SELECT * FROM plans WHERE plan=?", (plan,)).fetchone()
        if row is None:
            raise LeaseError("PLAN_NOT_CONFIGURED", plan)
        return row["quota_limit"], row["quota_window_seconds"]

    def configure_plan(self, plan, quota_limit, period_seconds):
        """Owner operation on the single plans table (VIP included); no second source."""
        with self.tx() as db:
            updated = db.execute("UPDATE plans SET quota_limit=?, quota_window_seconds=? WHERE plan=?",
                                 (quota_limit, period_seconds, plan)).rowcount
            if not updated:
                db.execute("INSERT INTO plans(plan,quota_limit,quota_window_seconds) VALUES(?,?,?)",
                           (plan, quota_limit, period_seconds))
            self._audit("PLAN_CONFIGURED", detail={"plan": plan, "quota": quota_limit, "period": period_seconds})

    def period(self, license_id):
        row = self._license(license_id)
        if not row["activated_at"]:
            raise LeaseError("NOT_ACTIVATED")
        quota, seconds = self.plan_policy(row["plan"])
        now = self.clock()
        index, start, end = policy.period_bounds(row["activated_at"], now, seconds)
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO license_periods VALUES(?,?,?,?)",
                       (license_id, index, policy.iso(start), policy.iso(end)))
        return index, start, end, quota

    # ------------------------------------------------------------- status
    def _mark_awaiting(self, now):
        """Wall-clock expiry reserves credits; it never returns them."""
        self.db.execute("""UPDATE license_grants SET state='AWAITING_RECONCILIATION'
            WHERE state='ACTIVE' AND expires_at<=?""", (policy.iso(now),))

    def credits_status(self, license_id):
        index, start, end, quota = self.period(license_id)
        now = self.clock()
        with self.tx():
            self._mark_awaiting(now)
        used = self.db.execute("SELECT count(*) FROM download_credits WHERE license_id=? AND period_index=?",
                               (license_id, index)).fetchone()[0]
        outstanding = self.db.execute("""SELECT COALESCE(SUM(credits_granted-credits_used),0) FROM license_grants
            WHERE license_id=? AND period_index=? AND state IN ('ACTIVE','AWAITING_RECONCILIATION','REVOKED')""",
            (license_id, index)).fetchone()[0]
        return {"period_index": index, "period_start": policy.iso(start), "period_end": policy.iso(end),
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
        row = self._license(license_id)
        if row["state"] != "ACTIVE":
            raise LeaseError("LICENSE_NOT_ACTIVE")
        if self.db.execute("SELECT 1 FROM devices WHERE license_id=? AND device_hash=?",
                           (license_id, device_hash)).fetchone() is None:
            raise LeaseError("DEVICE_MISMATCH")
        with self.tx() as db:
            self._mark_awaiting(now)
            used = db.execute("SELECT count(*) FROM download_credits WHERE license_id=? AND period_index=?",
                              (license_id, index)).fetchone()[0]
            outstanding = db.execute("""SELECT COALESCE(SUM(credits_granted-credits_used),0) FROM license_grants
                WHERE license_id=? AND period_index=? AND state IN ('ACTIVE','AWAITING_RECONCILIATION','REVOKED')""",
                (license_id, index)).fetchone()[0]
            available = quota - used - outstanding
            if available <= 0:
                raise LeaseError("QUOTA_EXHAUSTED", {"used": used, "outstanding": outstanding, "quota": quota})
            granted = available
            grant_id = "gr_" + uuid.uuid4().hex
            lease_id = "le_" + uuid.uuid4().hex
            db.execute("""INSERT INTO license_grants(grant_id,license_id,device_hash,lease_id,period_index,
                credits_granted,credits_used,state,issued_at,expires_at) VALUES(?,?,?,?,?,?,0,'ACTIVE',?,?)""",
                (grant_id, license_id, device_hash, lease_id, index, granted, policy.iso(iat), policy.iso(exp)))
            payload = {"v": LEASE_VERSION, "typ": "offline-lease", "iss": LEASE_ISSUER, "aud": LEASE_AUDIENCE,
                       "kid": self.kid, "sub": license_id, "dev": device_hash, "plan": row["plan"],
                       "period_start": int(start), "period_end": int(end), "period_index": index,
                       "grant_id": grant_id, "lease_id": lease_id,
                       "credits_granted": granted, "iat": iat, "exp": exp}
            token = self.sign(payload)
        return {"lease_token": token, "payload": payload}

    def sign(self, payload: dict) -> str:
        body = _b64url(_canonical(payload).encode("utf-8"))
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
        required = ("v", "typ", "iss", "aud", "kid", "sub", "dev", "plan", "period_start", "period_end",
                    "period_index", "grant_id", "lease_id", "credits_granted", "iat", "exp")
        if not isinstance(payload, dict) or not all(k in payload for k in required):
            raise LeaseError("LEASE_CLAIMS")
        public_key = public_keys_by_kid.get(payload["kid"])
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
        for name in ("period_start", "period_end", "period_index", "credits_granted", "iat", "exp"):
            if type(payload[name]) is not int:
                raise LeaseError("LEASE_CLAIMS")
        if not (payload["period_start"] < payload["period_end"]):
            raise LeaseError("LEASE_PERIOD")
        if not (payload["iat"] < payload["exp"] <= payload["period_end"]):
            raise LeaseError("LEASE_PERIOD")
        if payload["exp"] - payload["iat"] > LEASE_MAX_HOURS * 3600:
            raise LeaseError("LEASE_TTL")
        if payload["credits_granted"] < 0:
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
        """Charge credits for completed downloads; idempotent per exact evidence.

        ``downloads``: iterable of dicts with download_id, sha256, size_bytes.
        Only call for downloads that completed with verified integrity.
        """
        now = self.clock()
        charged = []
        try:
            with self.tx() as db:
                grant = db.execute("SELECT * FROM license_grants WHERE lease_id=?", (lease_id,)).fetchone()
                if grant is None:
                    raise LeaseError("UNKNOWN_LEASE")
                if grant["state"] == "CLOSED":
                    raise LeaseError("LEASE_CLOSED")
                used = grant["credits_used"]
                for item in downloads:
                    download_id = item["download_id"]
                    sha = item["sha256"]
                    size = int(item["size_bytes"])
                    if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha) or size <= 0:
                        raise LeaseError("INVALID_DOWNLOAD_EVIDENCE")
                    existing = db.execute("SELECT * FROM download_credits WHERE download_id=?", (download_id,)).fetchone()
                    if existing is not None:
                        same = (existing["grant_id"] == grant["grant_id"] and existing["sha256"] == sha
                                and existing["size_bytes"] == size and existing["license_id"] == grant["license_id"]
                                and existing["device_hash"] == grant["device_hash"]
                                and existing["period_index"] == grant["period_index"])
                        if not same:
                            raise _Conflict(download_id)
                        continue
                    if used >= grant["credits_granted"]:
                        raise LeaseError("CREDIT_EXHAUSTED", download_id)
                    db.execute("""INSERT INTO download_credits(download_id,license_id,device_hash,grant_id,period_index,
                        sha256,size_bytes,charged_at) VALUES(?,?,?,?,?,?,?,?)""",
                        (download_id, grant["license_id"], grant["device_hash"], grant["grant_id"],
                         grant["period_index"], sha, size, policy.iso(now)))
                    used += 1
                    charged.append(download_id)
                db.execute("UPDATE license_grants SET credits_used=?, reconciled_at=? WHERE grant_id=?",
                           (used, policy.iso(now), grant["grant_id"]))
        except _Conflict as conflict:
            with self.tx():
                self._audit("LEASE_USAGE_CONFLICT", detail={"download_id": conflict.download_id})
            raise LeaseError("DOWNLOAD_ID_CONFLICT", conflict.download_id) from None
        return {"charged": charged, "charged_count": len(charged), "credits_used": used,
                "period_index": grant["period_index"]}

    def close_grant(self, lease_id, summary):
        """Authenticated Worker final summary. Only this releases unused credits.

        ``summary`` = {grant_id, worker_ref, outstanding_d1_reservations,
                       downloads: [...], usage_summary_sha256}
        """
        if not isinstance(summary, dict):
            raise LeaseError("INVALID_CLOSE_EVIDENCE")
        downloads = summary.get("downloads") or []
        canonical = _canonical([{"download_id": d.get("download_id"), "sha256": d.get("sha256"),
                                 "size_bytes": d.get("size_bytes")} for d in downloads])
        expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if not isinstance(summary.get("worker_ref"), str) or not summary["worker_ref"]:
            raise LeaseError("INVALID_CLOSE_EVIDENCE")
        if summary.get("outstanding_d1_reservations") != 0:
            raise LeaseError("OUTSTANDING_RESERVATIONS")
        if summary.get("usage_summary_sha256") != expected:
            raise LeaseError("INVALID_CLOSE_EVIDENCE")
        grant = self.db.execute("SELECT * FROM license_grants WHERE lease_id=?", (lease_id,)).fetchone()
        if grant is None:
            raise LeaseError("UNKNOWN_LEASE")
        if summary.get("grant_id") != grant["grant_id"]:
            raise LeaseError("GRANT_MISMATCH")
        if grant["state"] == "CLOSED":
            return {"state": "CLOSED", "replayed": True}
        if downloads:
            self.reconcile(lease_id, downloads)
        evidence = {"worker_ref": summary["worker_ref"], "outstanding_d1_reservations": 0,
                    "usage_summary_sha256": expected, "closed_by": "worker"}
        with self.tx() as db:
            db.execute("""UPDATE license_grants SET state='CLOSED', closed_at=?, close_evidence=?
                WHERE grant_id=?""", (policy.iso(self.clock()), _canonical(evidence), grant["grant_id"]))
            self._audit("LEASE_CLOSED", license_id=grant["license_id"], device_hash=grant["device_hash"],
                        detail={"grant_id": grant["grant_id"], "worker_ref": summary["worker_ref"]})
        return {"state": "CLOSED", "replayed": False, "close_evidence": evidence}

    def revoke_lease(self, lease_id, reason):
        """Revocation blocks the lease; unreconciled usage stays reserved until close."""
        with self.tx() as db:
            grant = db.execute("SELECT * FROM license_grants WHERE lease_id=?", (lease_id,)).fetchone()
            if grant is None:
                raise LeaseError("UNKNOWN_LEASE")
            if grant["state"] == "CLOSED":
                raise LeaseError("LEASE_CLOSED")
            db.execute("UPDATE license_grants SET state='REVOKED' WHERE grant_id=?", (grant["grant_id"],))
            self._audit("LEASE_REVOKED", license_id=grant["license_id"], device_hash=grant["device_hash"],
                        detail={"grant_id": grant["grant_id"], "reason": reason[:200]})
        return True

    # ------------------------------------------------------------- rebind
    def rebind_device(self, license_id, new_device_hash, *, support_override=False):
        """Online-only device change. Old grants keep their credits reserved."""
        if not isinstance(new_device_hash, str) or not new_device_hash:
            raise LeaseError("INVALID_DEVICE")
        now = self.clock()
        index, _, _, _ = self.period(license_id)
        with self.tx() as db:
            rebinds = db.execute("SELECT count(*) FROM license_rebinds WHERE license_id=? AND period_index=?",
                                 (license_id, index)).fetchone()[0]
            if rebinds >= 1 and not support_override:
                raise LeaseError("REBIND_LIMIT", {"period_index": index, "rebinds": rebinds})
            old = db.execute("SELECT device_hash FROM devices WHERE license_id=?", (license_id,)).fetchone()
            old_hash = old["device_hash"] if old else None
            if old_hash == new_device_hash:
                return {"rebound": False, "device_hash": new_device_hash}
            if db.execute("SELECT 1 FROM devices WHERE device_hash=?", (new_device_hash,)).fetchone():
                raise LeaseError("DEVICE_ALREADY_BOUND")
            db.execute("DELETE FROM devices WHERE license_id=?", (license_id,))
            db.execute("INSERT INTO devices VALUES(?,?,?)", (new_device_hash, license_id, policy.iso(now)))
            db.execute("UPDATE sessions SET revoked_at=? WHERE license_id=? AND revoked_at IS NULL",
                       (policy.iso(now), license_id))
            db.execute("INSERT INTO license_rebinds VALUES(?,?,?,?,?,?,?)",
                       ("rb_" + uuid.uuid4().hex, license_id, index, old_hash, new_device_hash, int(support_override), policy.iso(now)))
            self._audit("DEVICE_REBOUND", license_id=license_id, device_hash=new_device_hash,
                        detail={"old_device_hash": old_hash, "period_index": index, "support_override": bool(support_override)})
        return {"rebound": True, "device_hash": new_device_hash, "old_device_hash": old_hash, "period_index": index}

    # ------------------------------------------------------------- device proof
    def register_device_key(self, device_hash, public_key_hex):
        if not isinstance(public_key_hex, str) or len(public_key_hex) != 64 or any(c not in "0123456789abcdef" for c in public_key_hex):
            raise LeaseError("INVALID_DEVICE_KEY")
        with self.tx() as db:
            db.execute("""INSERT INTO device_keys VALUES(?,?,?,NULL)
                ON CONFLICT(device_hash) DO UPDATE SET public_key_hex=excluded.public_key_hex, created_at=excluded.created_at""",
                (device_hash, public_key_hex, policy.iso(self.clock())))

    @staticmethod
    def device_proof_message(grant_id, download_id, nonce, timestamp):
        """Canonical proof bytes; the Worker verifies the same message."""
        return "\n".join((DEVICE_PROOF_PREFIX, grant_id, download_id, nonce, str(int(timestamp)))).encode("utf-8")

    @staticmethod
    def verify_device_proof(public_key_hex, message: bytes, signature_b64: str) -> bool:
        _, Ed25519PublicKey = _ed25519()
        try:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
            key.verify(_unb64url(signature_b64), message)
            return True
        except Exception:
            return False
