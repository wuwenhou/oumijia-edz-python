"""Offline License Lease + download credits (Ed25519) prototype tests.

Requires ``cryptography`` (requirements-license.txt). Skipped when it is not
installed (e.g. the Telegram runtime image), so the container suite stays green;
run this file with a Python that has it for the real results.

SQLite/mock prototype only: no production service, no real keys, no customer data.
"""
import json
import pathlib
import sqlite3
import tempfile
import threading
import unittest

try:
    import cryptography  # noqa: F401
    HAVE_CRYPTO = True
except ImportError:
    HAVE_CRYPTO = False

from edzbot.license.service import LicenseError, LicenseService
from edzbot.license import lease as lease_mod

ROOT = pathlib.Path(__file__).resolve().parents[1]
GOLDEN = json.loads((ROOT / "contracts" / "offline_lease_v1_golden.json").read_text(encoding="utf-8"))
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
        self.svc.activate(KEY, "dev-00000001", VER)
        self.license_id = self.svc.db.execute("SELECT license_id FROM licenses").fetchone()[0]
        self.device_hash = self.svc.db.execute("SELECT device_hash FROM devices").fetchone()[0]
        self.authority = lease_mod.LeaseAuthority(self.path, kid="lease-test-kid-01", private_seed_hex=SEED, clock=self.clock)
        self.public = {self.authority.kid: self.authority.public_key_hex()}

    def tearDown(self):
        self.authority.close()
        self.svc.close()
        self._tmp.cleanup()

    def issue(self, *, device_hash=None, ttl_hours=72, authority=None):
        return (authority or self.authority).issue(self.license_id, device_hash or self.device_hash, ttl_hours=ttl_hours)

    def verify(self, token, *, public=None, device_hash=None, now=None):
        return lease_mod.LeaseAuthority.verify(token, public or self.public,
                                               device_hash=device_hash if device_hash is not None else self.device_hash,
                                               now=self.clock() if now is None else now)

    def download(self, n):
        return {"download_id": f"dl_{n:04d}", "sha256": f"{n:064x}"[-64:], "size_bytes": 1000 + n}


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
        self.verify(token, public={"lease-test-kid-01": GOLDEN["public_key_hex"]} if False else self.public)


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
        self.assertEqual(ctx.exception.code, "PLAN_NOT_CONFIGURED")
        self.authority.configure_plan("VIP", 500, 30 * DAY)
        issued = self.authority.issue("lic-vip", device)
        self.assertEqual(issued["payload"]["credits_granted"], 500)

    def test_outstanding_credits_do_not_overlap(self):
        first = self.issue()
        self.assertEqual(first["payload"]["credits_granted"], 30)
        self.authority.reconcile(first["payload"]["lease_id"], [self.download(0)])
        # 29 credits are still outstanding in the live grant: a second grant would overlap.
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.issue()
        self.assertEqual(ctx.exception.code, "QUOTA_EXHAUSTED")
        self.now[0] += 72 * 3600 + 1
        third = self.issue()  # expired grant returns its 29 unused credits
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


class Reconciliation(LeaseBase):
    def test_reconcile_idempotent(self):
        issued = self.issue()
        lease_id = issued["payload"]["lease_id"]
        first = self.authority.reconcile(lease_id, [self.download(1)])
        second = self.authority.reconcile(lease_id, [self.download(1)])
        self.assertEqual(first["charged"], ["dl_0001"])
        self.assertEqual(second["charged"], [])
        self.assertEqual(self.authority.db.execute("SELECT count(*) FROM download_credits").fetchone()[0], 1)

    def test_reconcile_over_grant(self):
        issued = self.issue()
        lease_id = issued["payload"]["lease_id"]
        self.authority.reconcile(lease_id, [self.download(i) for i in range(30)])
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.reconcile(lease_id, [self.download(30)])
        self.assertEqual(ctx.exception.code, "CREDIT_EXHAUSTED")

    def test_download_id_conflict_across_leases(self):
        first = self.issue()
        self.authority.reconcile(first["payload"]["lease_id"], [self.download(1)])
        self.authority.revoke_lease(first["payload"]["lease_id"], "test")
        second = self.issue()
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.reconcile(second["payload"]["lease_id"], [self.download(1)])
        self.assertEqual(ctx.exception.code, "DOWNLOAD_ID_CONFLICT")

    def test_revoked_lease(self):
        issued = self.issue()
        self.authority.revoke_lease(issued["payload"]["lease_id"], "owner request")
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.reconcile(issued["payload"]["lease_id"], [self.download(1)])
        self.assertEqual(ctx.exception.code, "LEASE_REVOKED")

    def test_invalid_download_evidence(self):
        issued = self.issue()
        with self.assertRaises(lease_mod.LeaseError) as ctx:
            self.authority.reconcile(issued["payload"]["lease_id"], [{"download_id": "dl_x", "sha256": "short", "size_bytes": 1}])
        self.assertEqual(ctx.exception.code, "INVALID_DOWNLOAD_EVIDENCE")


@unittest.skipUnless(HAVE_CRYPTO, "cryptography is not installed (requirements-license.txt)")
class GoldenVector(unittest.TestCase):
    def test_shared_vector_verifies(self):
        payload = lease_mod.LeaseAuthority.verify(
            GOLDEN["token"], {GOLDEN["kid"]: GOLDEN["public_key_hex"]},
            device_hash=GOLDEN["payload"]["dev"], now=1800000100)
        self.assertEqual(payload, GOLDEN["payload"])
        self.assertEqual(GOLDEN["public_key_hex"], "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")


if __name__ == "__main__":
    unittest.main()
