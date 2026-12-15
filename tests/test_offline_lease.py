"""Offline License Lease + download credits (Ed25519) prototype tests.

Requires ``cryptography`` (requirements-license.txt); CI installs it. SQLite/mock
prototype only: no production service, no real keys, no customer data.
"""
import hashlib
import json
import pathlib
import tempfile
import threading
import unittest
import uuid

try:
    import cryptography  # noqa: F401
    HAVE_CRYPTO = True
except ImportError:
    HAVE_CRYPTO = False

from edzbot.license.service import LicenseService
from edzbot.license import lease as lease_mod
from edzbot.license import policy as policy_mod

ROOT = pathlib.Path(__file__).resolve().parents[1]
GOLDEN = json.loads((ROOT / "contracts" / "offline_lease_v2_golden.json").read_text(encoding="utf-8"))
VER = "0.8.0.8"
KEY = "OUMJ-AAAA-BBBB-CCCC-DDDD"
SEED = "42" * 32
DAY = 86400


@unittest.skipUnless(HAVE_CRYPTO, "cryptography is not installed (requirements-license.txt)")
class LeaseBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "license.db"
        self.now = [1_800_000_100.0]
        self.clock = lambda: self.now[0]
        self.svc = LicenseService(self.path, pepper=b"p" * 32, token_secrets={"k1": b"s" * 32}, clock=self.clock)
        self.svc.create_plan("FREE", 30, 30 * DAY)
        self.svc.create_plan("VIP", 0, 30 * DAY)
        self.svc.create_license(KEY, plan="FREE")
        self.activation = self.svc.activate(KEY, "dev-00000001", VER)
        self.license_id = self.svc.db.execute("SELECT license_id FROM licenses").fetchone()[0]
        self.device_hash = self.svc.db.execute("SELECT device_hash FROM devices").fetchone()[0]
        self.authority = lease_mod.LeaseAuthority(self.path, kid="lease-test-kid-01", private_seed_hex=SEED,
                                                  worker_secrets={"w1": b"w" * 32}, clock=self.clock)
        self.public = {self.authority.kid: self.authority.public_key_hex()}

    def close(self, lease_id, grant_id, downloads=(), *, ts=None, nonce=None, secret=b"w" * 32, summary=None):
        summary = summary if summary is not None else self.close_summary(grant_id, list(downloads))
        ts = int(self.clock()) if ts is None else int(ts)
        nonce = nonce or ("nonce-" + uuid.uuid4().hex)
        signature = lease_mod.LeaseAuthority.worker_close_signature(secret, lease_id, ts, nonce, summary)
        return self.authority.close_grant(lease_id, summary, timestamp=ts, nonce=nonce, signature=signature)

    def tearDown(self):
        self.authority.close()
        self.svc.close()
        self._tmp.cleanup()

    def issue(self, *, device_hash=None, ttl_hours=72, authority=None, license_id=None):
        return (authority or self.authority).issue(license_id or self.license_id,
                                                   device_hash or self.device_hash, ttl_hours=ttl_hours)

    def verify(self, token, *, public=None, device_hash=None, now=None):
        return lease_mod.LeaseAuthority.verify(token, public or self.public,
                                               device_hash=device_hash if device_hash is not None else self.device_hash,
                                               now=self.clock() if now is None else now)

    @staticmethod
    def download(n, sha=None, size=None):
        return {"download_id": f"dl_{n:04d}",
                "sha256": sha or (f"{n:064x}"[-64:]),
                "size_bytes": size if size is not None else 1000 + n}

    @staticmethod
    def close_summary(grant_id, downloads, *, outstanding=0, worker="worker-test-1"):
        canonical = lease_mod._canonical(
            [{"download_id": d["download_id"], "sha256": d["sha256"], "size_bytes": d["size_bytes"]} for d in downloads])
        return {"grant_id": grant_id, "worker_ref": worker, "outstanding_d1_reservations": outstanding,
                "downloads": downloads, "usage_summary_sha256": hashlib.sha256(canonical.encode()).hexdigest()}


class Issuance(LeaseBase):
    def test_issue_and_verify_valid(self):
        issued = self.issue()
        payload = self.verify(issued["lease_token"])
        self.assertEqual(payload["plan"], "FREE")
        self.assertEqual(payload["credits_granted"], 30)
        self.assertEqual(payload["dev"], self.device_hash)
        self.assertEqual(payload["sub"], self.license_id)
        self.assertLessEqual(payload["exp"], payload["period_end"])
        self.assertLessEqual(payload["exp"] - payload["iat"], 72 * 3600)
        self.assertNotIn("credits_remaining", payload)

    def test_period_anchor_is_first_activation(self):
        index, start, end, _ = self.authority.period(self.license_id)
        activated = self.svc.db.execute("SELECT activated_at FROM licenses").fetchone()[0]
        self.assertEqual(start, policy_mod.epoch(activated))
        self.assertEqual(index, 0)

    def test_unactivated_license_cannot_issue(self):
        self.svc.create_license("OUMJ-UUUU-UUUU-UUUU-UUUU", plan="FREE", license_id="lic-unact")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.issue("lic-unact", self.device_hash)
        self.assertEqual(ctx.exception.code, "NOT_ACTIVATED")

    def test_invalid_signature(self):
        token = self.issue()["lease_token"]
        tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.verify(tampered)
        self.assertIn(ctx.exception.code, ("LEASE_INVALID_SIGNATURE", "LEASE_INVALID"))

    def test_unknown_kid(self):
        token = self.issue()["lease_token"]
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.verify(token, public={"other-kid": GOLDEN["public_key_hex"]})
        self.assertEqual(ctx.exception.code, "LEASE_UNKNOWN_KID")

    def test_expired(self):
        issued = self.issue()
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.verify(issued["lease_token"], now=issued["payload"]["exp"] + 1)
        self.assertEqual(ctx.exception.code, "LEASE_EXPIRED")

    def test_device_mismatch(self):
        token = self.issue()["lease_token"]
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.verify(token, device_hash="other-device-hash")
        self.assertEqual(ctx.exception.code, "LEASE_DEVICE_MISMATCH")

    def test_ttl_bounded_by_period_end(self):
        _, _, end, _ = self.authority.period(self.license_id)
        self.now[0] = end - 3600
        issued = self.issue()
        self.assertEqual(issued["payload"]["exp"], int(end))
        self.verify(issued["lease_token"])

    def test_another_device_is_rejected(self):
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.issue(device_hash="dev-99999999")
        self.assertEqual(ctx.exception.code, "DEVICE_MISMATCH")

    def test_public_key_only_verification(self):
        token = self.issue()["lease_token"]
        self.verify(token, public={"lease-test-kid-01": self.authority.public_key_hex()})


class Quota(LeaseBase):
    def test_free_quota_30_and_period_rollover(self):
        issued = self.issue()
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.issue()
        self.assertEqual(ctx.exception.code, "QUOTA_EXHAUSTED")
        self.authority.reconcile(issued["payload"]["lease_id"], [self.download(i) for i in range(30)])
        with self.assertRaises(lease_mod.LeaseError):
            self.issue()
        self.now[0] += 30 * DAY
        fresh = self.issue()
        self.assertEqual(fresh["payload"]["credits_granted"], 30)
        self.assertEqual(fresh["payload"]["period_index"], 1)

    def test_vip_default_deny_then_configured(self):
        self.svc.create_license("OUMJ-VVVV-VVVV-VVVV-VVVV", plan="VIP", license_id="lic-vip")
        self.svc.activate("OUMJ-VVVV-VVVV-VVVV-VVVV", "dev-vip-0001", VER)
        device = self.svc.db.execute("SELECT device_hash FROM devices WHERE license_id='lic-vip'").fetchone()[0]
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.issue("lic-vip", device)
        self.assertEqual(ctx.exception.code, "QUOTA_EXHAUSTED")  # configured quota 0 = DENY
        self.authority.configure_plan("VIP", 500, 30 * DAY)
        issued = self.authority.issue("lic-vip", device)
        self.assertEqual(issued["payload"]["credits_granted"], 500)

    def test_outstanding_credits_do_not_overlap(self):
        first = self.issue()
        self.authority.reconcile(first["payload"]["lease_id"], [self.download(0)])
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.issue()
        self.assertEqual(ctx.exception.code, "QUOTA_EXHAUSTED")
        self.now[0] += 72 * 3600 + 1
        with self.assertRaises(lease_mod.LeaseError):
            self.issue()  # expiry alone never returns credits
        self.close(first["payload"]["lease_id"], first["payload"]["grant_id"])
        third = self.issue()
        self.assertEqual(third["payload"]["credits_granted"], 29)

    def test_concurrent_issue_does_not_duplicate_credits(self):
        authorities = [lease_mod.LeaseAuthority(self.path, kid="lease-test-kid-01", private_seed_hex=SEED, clock=self.clock)
                       for _ in range(4)]
        results = []
        barrier = threading.Barrier(len(authorities))

        def worker(auth):
            barrier.wait()
            try:
                results.append(auth.issue(self.license_id, self.device_hash)["payload"]["credits_granted"])
            except lease_mod.LeaseError as exc:
                results.append(exc.code)
        threads = [threading.Thread(target=worker, args=(a,)) for a in authorities]
        for t in threads: t.start()
        for t in threads: t.join()
        for a in authorities: a.close()
        granted = sum(r for r in results if isinstance(r, int))
        self.assertLessEqual(granted, 30)
        self.assertEqual(results.count("QUOTA_EXHAUSTED") + len([r for r in results if isinstance(r, int)]), 4)


class Corrections(LeaseBase):
    def test_expired_grant_keeps_credits_until_worker_close(self):
        issued = self.issue()
        lease_id, grant_id = issued["payload"]["lease_id"], issued["payload"]["grant_id"]
        self.now[0] += 73 * 3600
        status = self.authority.credits_status(self.license_id)
        self.assertEqual(status["outstanding_granted"], 30)  # not returned by wall clock
        with self.assertRaises(lease_mod.LeaseError):
            self.issue()
        self.authority.reconcile(lease_id, [self.download(1)])
        with self.assertRaises(lease_mod.LeaseError):
            self.issue()
        self.close(lease_id, grant_id)
        again = self.issue()
        self.assertEqual(again["payload"]["credits_granted"], 29)

    def test_late_sync_charges_original_period(self):
        issued = self.issue()
        grant_period = issued["payload"]["period_index"]
        self.now[0] += 30 * DAY + 3600
        self.authority.reconcile(issued["payload"]["lease_id"], [self.download(2), self.download(3)])
        rows = self.authority.db.execute("SELECT period_index FROM download_credits").fetchall()
        self.assertEqual({r[0] for r in rows}, {grant_period})
        self.assertEqual(self.authority.credits_status(self.license_id)["used"], 0)

    def test_revoked_grant_keeps_reserved_but_reconciles(self):
        issued = self.issue()
        lease_id, grant_id = issued["payload"]["lease_id"], issued["payload"]["grant_id"]
        self.authority.revoke_lease(lease_id, "owner request")
        self.authority.reconcile(lease_id, [self.download(4)])
        self.assertEqual(self.authority.credits_status(self.license_id)["outstanding_granted"], 29)
        self.close(lease_id, grant_id)
        self.assertEqual(self.authority.credits_status(self.license_id)["available"], 29)

    def test_duplicate_download_id_different_evidence_conflicts_and_audits(self):
        issued = self.issue()
        lease_id = issued["payload"]["lease_id"]
        self.authority.reconcile(lease_id, [self.download(5, sha="a" * 64)])
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.reconcile(lease_id, [self.download(5, sha="b" * 64)])
        self.assertEqual(ctx.exception.code, "DOWNLOAD_ID_CONFLICT")
        audit = self.authority.db.execute("SELECT count(*) FROM audit_log WHERE action='LEASE_USAGE_CONFLICT'").fetchone()[0]
        self.assertEqual(audit, 1)

    def test_close_requires_evidence(self):
        issued = self.issue()
        lease_id, grant_id = issued["payload"]["lease_id"], issued["payload"]["grant_id"]
        self.now[0] += 73 * 3600
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.close(lease_id, grant_id, summary=self.close_summary(grant_id, [], outstanding=1))
        self.assertEqual(ctx.exception.code, "OUTSTANDING_RESERVATIONS")
        bad = self.close_summary(grant_id, [])
        bad["usage_summary_sha256"] = "0" * 64
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.close(lease_id, grant_id, summary=bad)
        self.assertEqual(ctx.exception.code, "INVALID_CLOSE_EVIDENCE")
        self.close(lease_id, grant_id)

    def test_close_then_reissue_no_double_allocation(self):
        first = self.issue()
        self.authority.reconcile(first["payload"]["lease_id"], [self.download(6)])
        self.close(first["payload"]["lease_id"], first["payload"]["grant_id"])
        second = self.issue()
        self.assertEqual(second["payload"]["credits_granted"], 29)
        used = self.authority.db.execute("SELECT count(*) FROM download_credits").fetchone()[0]
        outstanding = self.authority.db.execute(
            "SELECT COALESCE(SUM(credits_granted-credits_used),0) FROM license_grants WHERE state IN ('ACTIVE','AWAITING_RECONCILIATION','REVOKED')").fetchone()[0]
        self.assertLessEqual(used + outstanding, 30)

    def test_rebind_keeps_old_grant_reserved(self):
        first = self.issue()
        # Register the second device's row through the rebind operation.
        result = self.authority.rebind_device(self.license_id, "device-hash-b")
        self.assertTrue(result["rebound"])
        with self.assertRaises(lease_mod.LeaseError):
            self.issue(device_hash="device-hash-b")  # old grant still reserves the credits
        self.close(first["payload"]["lease_id"], first["payload"]["grant_id"])
        second = self.issue(device_hash="device-hash-b")
        self.assertEqual(second["payload"]["credits_granted"], 30)
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.rebind_device(self.license_id, "device-hash-c")
        self.assertEqual(ctx.exception.code, "REBIND_LIMIT")

    def test_device_proof_end_to_end(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        import base64
        session_id = self.svc.verify_session(self.activation["session_token"])["jti"]
        device_key = Ed25519PrivateKey.generate()
        public = device_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.enroll_device_key(self.license_id, self.device_hash, public, session_id="bogus")
        self.assertEqual(ctx.exception.code, "UNAUTHORIZED_ENROLLMENT")
        self.authority.enroll_device_key(self.license_id, self.device_hash, public, session_id=session_id)
        grant_id = self.issue()["payload"]["grant_id"]
        ts = int(self.clock())
        nonce = "dev-nonce-0001"

        def proof(nonce_, ts_, message_grant=None, key=device_key):
            message = lease_mod.LeaseAuthority.device_proof_message(message_grant or grant_id, "dl_x", nonce_, ts_)
            return base64.urlsafe_b64encode(key.sign(message)).rstrip(b"=").decode()

        self.assertTrue(self.authority.check_device_proof(self.license_id, self.device_hash, grant_id, "dl_x", nonce, ts, proof(nonce, ts)))
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.check_device_proof(self.license_id, self.device_hash, grant_id, "dl_x", nonce, ts, proof(nonce, ts))
        self.assertEqual(ctx.exception.code, "DEVICE_PROOF_REPLAY")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.check_device_proof(self.license_id, self.device_hash, grant_id, "dl_x", "dev-nonce-0002", ts - 500, proof("dev-nonce-0002", ts - 500))
        self.assertEqual(ctx.exception.code, "DEVICE_PROOF_STALE")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.check_device_proof(self.license_id, self.device_hash, grant_id, "dl_x", "dev-nonce-0003", ts, proof("dev-nonce-0003", ts, message_grant="gr_other"))
        self.assertEqual(ctx.exception.code, "DEVICE_PROOF_INVALID")

    def test_close_requires_worker_authentication(self):
        issued = self.issue()
        lease_id, grant_id = issued["payload"]["lease_id"], issued["payload"]["grant_id"]
        self.now[0] += 73 * 3600
        summary = self.close_summary(grant_id, [])
        ts = int(self.clock())
        bad = lease_mod.LeaseAuthority.worker_close_signature(b"x" * 32, lease_id, ts, "nonce-auth-0001", summary)
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.close_grant(lease_id, summary, timestamp=ts, nonce="nonce-auth-0001", signature=bad)
        self.assertEqual(ctx.exception.code, "WORKER_AUTH_INVALID")
        self.assertEqual(self.authority.credits_status(self.license_id)["outstanding_granted"], 30)
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.close(lease_id, grant_id, ts=ts - 1000)
        self.assertEqual(ctx.exception.code, "WORKER_AUTH_STALE")

    def test_close_nonce_replay_rejected(self):
        issued = self.issue()
        lease_id, grant_id = issued["payload"]["lease_id"], issued["payload"]["grant_id"]
        self.now[0] += 73 * 3600
        summary = self.close_summary(grant_id, [])
        ts = int(self.clock())
        nonce = "nonce-replay-0001"
        signature = lease_mod.LeaseAuthority.worker_close_signature(b"w" * 32, lease_id, ts, nonce, summary)
        self.authority.close_grant(lease_id, summary, timestamp=ts, nonce=nonce, signature=signature)
        signature2 = lease_mod.LeaseAuthority.worker_close_signature(b"w" * 32, lease_id, ts, nonce, summary)
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.close_grant(lease_id, summary, timestamp=ts, nonce=nonce, signature=signature2)
        self.assertEqual(ctx.exception.code, "WORKER_AUTH_REPLAY")

    def test_rebind_revokes_old_key_and_grants(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        session_id = self.svc.verify_session(self.activation["session_token"])["jti"]
        public = Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        self.authority.enroll_device_key(self.license_id, self.device_hash, public, session_id=session_id)
        issued = self.issue()
        result = self.authority.rebind_device(self.license_id, "device-hash-b")
        self.assertEqual(result["revoked_grants"], 1)
        state = self.authority.db.execute("SELECT state FROM license_grants WHERE lease_id=?",
                                          (issued["payload"]["lease_id"],)).fetchone()[0]
        self.assertEqual(state, "REVOKED")
        revoked = self.authority.db.execute("SELECT revoked_at FROM device_keys WHERE device_hash=?",
                                            (self.device_hash,)).fetchone()[0]
        self.assertIsNotNone(revoked)
        self.assertEqual(self.authority.credits_status(self.license_id)["outstanding_granted"], 30)


class Hardening(LeaseBase):
    """Phase 4: grant-state proof rejection, concurrent close, nonce retention, revocation."""

    def _device_key(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        session = self.svc.verify_session(self.activation["session_token"])["jti"]
        self.authority.enroll_device_key(self.license_id, self.device_hash, public, session_id=session)
        return key, public

    @staticmethod
    def _proof(key, grant_id, download_id, nonce, ts):
        import base64
        message = lease_mod.LeaseAuthority.device_proof_message(grant_id, download_id, nonce, ts)
        return base64.urlsafe_b64encode(key.sign(message)).rstrip(b"=").decode()

    def _check(self, key, grant_id, nonce, ts=None):
        ts = int(self.clock()) if ts is None else ts
        return self.authority.check_device_proof(self.license_id, self.device_hash, grant_id, "dl_x",
                                                 nonce, ts, self._proof(key, grant_id, "dl_x", nonce, ts))

    def test_device_proof_rejects_revoked_grant(self):
        key, _ = self._device_key()
        issued = self.issue()
        self.authority.revoke_lease(issued["payload"]["lease_id"], "test")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self._check(key, issued["payload"]["grant_id"], "nonce-state-01")
        self.assertEqual(ctx.exception.code, "LEASE_REVOKED")

    def test_device_proof_rejects_closed_grant(self):
        key, _ = self._device_key()
        issued = self.issue()
        self.close(issued["payload"]["lease_id"], issued["payload"]["grant_id"])
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self._check(key, issued["payload"]["grant_id"], "nonce-state-02")
        self.assertEqual(ctx.exception.code, "LEASE_CLOSED")

    def test_device_proof_rejects_expired_grant(self):
        key, _ = self._device_key()
        issued = self.issue()
        self.now[0] += 73 * 3600
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self._check(key, issued["payload"]["grant_id"], "nonce-state-03")
        self.assertEqual(ctx.exception.code, "LEASE_EXPIRED")

    def test_device_proof_rejects_revoked_license(self):
        key, _ = self._device_key()
        issued = self.issue()
        self.svc.db.execute("UPDATE licenses SET state='REVOKED'")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self._check(key, issued["payload"]["grant_id"], "nonce-state-04")
        self.assertEqual(ctx.exception.code, "LICENSE_REVOKED")

    def test_device_proof_rejects_expired_license(self):
        key, _ = self._device_key()
        issued = self.issue()
        self.svc.db.execute("UPDATE licenses SET expires_at='2026-01-01T00:00:00Z'")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self._check(key, issued["payload"]["grant_id"], "nonce-state-06")
        self.assertEqual(ctx.exception.code, "LICENSE_EXPIRED")

    def test_device_proof_rejects_revoked_device_key(self):
        key, _ = self._device_key()
        issued = self.issue()
        self.authority.db.execute("UPDATE device_keys SET revoked_at='2026-01-01T00:00:00Z'")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self._check(key, issued["payload"]["grant_id"], "nonce-state-05")
        self.assertEqual(ctx.exception.code, "DEVICE_KEY_UNKNOWN")

    def test_concurrent_close_single_transition(self):
        issued = self.issue()
        lease_id, grant_id = issued["payload"]["lease_id"], issued["payload"]["grant_id"]
        self.now[0] += 73 * 3600
        summary = self.close_summary(grant_id, [])
        authorities = [lease_mod.LeaseAuthority(self.path, kid="lease-test-kid-01", private_seed_hex=SEED,
                                                worker_secrets={"w1": b"w" * 32}, clock=self.clock) for _ in range(2)]
        results = []
        barrier = threading.Barrier(2)

        def worker(auth, n):
            barrier.wait()
            ts = int(self.clock())
            nonce = f"nonce-conc-{n:04d}"
            signature = lease_mod.LeaseAuthority.worker_close_signature(b"w" * 32, lease_id, ts, nonce, summary)
            try:
                results.append(auth.close_grant(lease_id, summary, timestamp=ts, nonce=nonce, signature=signature))
            except lease_mod.LeaseError as exc:
                results.append(exc.code)
        threads = [threading.Thread(target=worker, args=(a, n)) for n, a in enumerate(authorities)]
        for t in threads: t.start()
        for t in threads: t.join()
        for a in authorities: a.close()
        fresh = [r for r in results if isinstance(r, dict) and not r["replayed"]]
        self.assertEqual(len(fresh), 1, results)
        self.assertEqual(self.authority.credits_status(self.license_id)["outstanding_granted"], 0)

    def test_nonce_cleanup_preserves_replay_protection(self):
        issued = self.issue()
        lease_id, grant_id = issued["payload"]["lease_id"], issued["payload"]["grant_id"]
        self.now[0] += 73 * 3600
        summary = self.close_summary(grant_id, [])
        ts = int(self.clock())
        nonce = "nonce-clean-0001"
        signature = lease_mod.LeaseAuthority.worker_close_signature(b"w" * 32, lease_id, ts, nonce, summary)
        self.authority.close_grant(lease_id, summary, timestamp=ts, nonce=nonce, signature=signature)
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.close_grant(lease_id, summary, timestamp=ts, nonce=nonce, signature=signature)
        self.assertEqual(ctx.exception.code, "WORKER_AUTH_REPLAY")
        self.now[0] += 2 * 86400
        removed = self.authority.cleanup_nonces()
        self.assertGreaterEqual(removed["worker_nonces_removed"], 1)
        # The old replay is now rejected by the timestamp window, never accepted.
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.close_grant(lease_id, summary, timestamp=ts, nonce=nonce, signature=signature)
        self.assertEqual(ctx.exception.code, "WORKER_AUTH_STALE")

    def test_rebind_revocation_event_propagation(self):
        import base64
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        issued = self.issue()
        self.authority.rebind_device(self.license_id, "device-hash-b")
        events = self.authority.revocation_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["grant_id"], issued["payload"]["grant_id"])
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(self.authority.public_key_hex()))
        blocked, last_sequence = {}, 0
        for event in events:
            # Worker reference verification: signature over canonical fields,
            # then event_id recomputed from those signed fields before dedupe.
            lease_mod.LeaseAuthority.verify_revocation_event(self.authority.public_key_hex(), event)
            if event["event_id"] in blocked:
                continue
            self.assertGreater(event["sequence"], last_sequence)
            last_sequence = event["sequence"]
            blocked[event["event_id"]] = event["grant_id"]
        self.assertIn(issued["payload"]["grant_id"], blocked.values())
        # Worker-side block: a revoked grant is denied before any proof check.
        self.assertIn(issued["payload"]["grant_id"], blocked.values())
        # Replaying the same events is idempotent.
        before = len(blocked)
        for event in events:
            blocked.setdefault(event["event_id"], event["grant_id"])
        self.assertEqual(len(blocked), before)


@unittest.skipUnless(HAVE_CRYPTO, "cryptography is not installed (requirements-license.txt)")
class RevocationGolden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads((ROOT / "contracts" / "revocation_event_v1_golden.json").read_text(encoding="utf-8"))
        cls.event = cls.doc["event"]
        cls.public = cls.doc["public_key_hex"]

    def test_golden_event_verifies(self):
        event = lease_mod.LeaseAuthority.verify_revocation_event(self.public, self.event)
        self.assertEqual(event["event_id"], lease_mod.LeaseAuthority.revocation_event_id(event))

    def test_tampered_event_id_cannot_be_a_new_event(self):
        tampered = dict(self.event, event_id="rev_" + "0" * 64)
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            lease_mod.LeaseAuthority.verify_revocation_event(self.public, tampered)
        self.assertEqual(ctx.exception.code, "REVOCATION_EVENT_ID_MISMATCH")

    def test_tampered_signed_field_rejected(self):
        tampered = dict(self.event, reason="forged reason")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            lease_mod.LeaseAuthority.verify_revocation_event(self.public, tampered)
        self.assertEqual(ctx.exception.code, "REVOCATION_EVENT_ID_MISMATCH")


@unittest.skipUnless(HAVE_CRYPTO, "cryptography is not installed (requirements-license.txt)")
class GoldenVector(unittest.TestCase):
    def test_shared_vector_verifies(self):
        payload = lease_mod.LeaseAuthority.verify(
            GOLDEN["token"], {GOLDEN["kid"]: GOLDEN["public_key_hex"]},
            device_hash=GOLDEN["payload"]["dev"], now=1800000100)
        self.assertEqual(payload, GOLDEN["payload"])
        self.assertEqual(GOLDEN["public_key_hex"], "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        self.assertNotIn("credits_remaining", GOLDEN["payload"])


if __name__ == "__main__":
    unittest.main()
