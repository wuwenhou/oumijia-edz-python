"""License Server prototype tests (SQLite only, no production, no Cloudflare)."""
import pathlib
import sqlite3
import tempfile
import threading
import unittest

from edzbot.license import keys
from edzbot.license.service import LicenseError, LicenseService

VER = "0.8.0.8"
KEY = "OUMJ-AAAA-BBBB-CCCC-DDDD"


class LicenseBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "license.db"
        self.now = [1_800_000_000.0]
        self.clock = lambda: self.now[0]
        self.pepper = b"p" * 32
        self.secret = b"s" * 32
        self.svc = LicenseService(self.path, pepper=self.pepper, token_secrets={"k1": self.secret}, clock=self.clock)
        self.svc.create_plan("basic", 3, 86400)
        self.license_id = self.svc.create_license(KEY)
        self.device = "dev-00000001"
        self.activation = self.svc.activate(KEY, self.device, VER)
        self.claims = self.svc.verify_session(self.activation["session_token"])

    def tearDown(self):
        self.svc.close()
        self._tmp.cleanup()


class Activation(LicenseBase):
    def test_valid_activation_and_session(self):
        self.assertEqual(self.claims["sub"], self.license_id)
        self.assertEqual(self.claims["aud"], "edz-catalog")
        self.assertEqual(self.activation["plan"], "basic")

    def test_invalid_key(self):
        with self.assertRaises(LicenseError) as ctx:
            self.svc.activate("OUMJ-ZZZZ-ZZZZ-ZZZZ-ZZZZ", self.device, VER)
        self.assertEqual(ctx.exception.code, "INVALID_LICENSE_KEY")
        with self.assertRaises(LicenseError) as ctx:
            self.svc.activate("not-a-key", self.device, VER)
        self.assertEqual(ctx.exception.code, "INVALID_LICENSE_KEY")

    def test_expired_license(self):
        self.svc.create_license("OUMJ-EEEE-EEEE-EEEE-EEEE", state="EXPIRED", license_id="lic-exp")
        with self.assertRaises(LicenseError) as ctx:
            self.svc.activate("OUMJ-EEEE-EEEE-EEEE-EEEE", "dev-00000002", VER)
        self.assertEqual(ctx.exception.code, "LICENSE_EXPIRED")

    def test_revoked_license(self):
        self.svc.create_license("OUMJ-RRRR-RRRR-RRRR-RRRR", state="REVOKED", license_id="lic-rev")
        with self.assertRaises(LicenseError) as ctx:
            self.svc.activate("OUMJ-RRRR-RRRR-RRRR-RRRR", "dev-00000002", VER)
        self.assertEqual(ctx.exception.code, "LICENSE_REVOKED")

    def test_device_mismatch(self):
        with self.assertRaises(LicenseError) as ctx:
            self.svc.activate(KEY, "dev-99999999", VER)
        self.assertEqual(ctx.exception.code, "DEVICE_MISMATCH")

    def test_same_device_reactivation(self):
        again = self.svc.activate(KEY, self.device, VER)
        self.assertEqual(again["license_ref"], self.license_id)
        self.assertEqual(self.svc.db.execute("SELECT count(*) FROM devices").fetchone()[0], 1)

    def test_invalid_client_version(self):
        with self.assertRaises(LicenseError) as ctx:
            self.svc.activate(KEY, self.device, "1.2.3")
        self.assertEqual(ctx.exception.code, "INVALID_CLIENT_VERSION")

    def test_session_revoked_and_tampered(self):
        claims = self.svc.verify_session(self.activation["session_token"])
        self.svc.revoke_session(claims["jti"])
        with self.assertRaises(LicenseError) as ctx:
            self.svc.verify_session(self.activation["session_token"])
        self.assertEqual(ctx.exception.code, "UNAUTHORIZED_REVOKED")
        with self.assertRaises(LicenseError):
            self.svc.verify_session(self.activation["session_token"][:-2] + "xx")

    def test_no_raw_key_or_device_stored(self):
        for suffix in ("", "-wal", "-shm"):
            path = pathlib.Path(str(self.path) + suffix)
            if path.exists():
                data = path.read_bytes()
                self.assertNotIn(KEY.encode(), data, suffix)
                self.assertNotIn(self.device.encode(), data, suffix)


class Reservations(LicenseBase):
    def reserve(self, key="idem-0001", *, version="ver-1", sha="a" * 64, size=1000):
        return self.svc.reserve(self.claims, version, key, sha, size)

    def test_reservation_sizes_require_positive_safe_integers(self):
        invalid_sizes = (0, -1, 1.5, True, 9_007_199_254_740_992)
        for size in invalid_sizes:
            with self.subTest(reserve_size=size):
                with self.assertRaises(LicenseError) as ctx:
                    self.reserve(key=f"bad-{len(str(size)):04d}", size=size)
                self.assertEqual(ctx.exception.code, "INVALID_SIZE")

        row = self.reserve(key="size-valid", version="size-valid")
        for size in invalid_sizes:
            with self.subTest(commit_size=size):
                with self.assertRaises(LicenseError) as ctx:
                    self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, size)
                self.assertEqual(ctx.exception.code, "INVALID_SIZE")

    def test_reserve_commit_release(self):
        row = self.reserve()
        self.assertEqual(row["state"], "RESERVED")
        committed = self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        self.assertEqual(committed["state"], "COMMITTED")
        self.assertEqual(self.svc.quota_usage(self.license_id)["committed"], 1)
        # Owner decision row 5: release after COMMITTED is an idempotent no-op
        # returning the same terminal COMMITTED DTO; no refund, no second charge.
        noop = self.svc.release(row["reservation_id"], self.claims["dev"], "user_cancel")
        self.assertEqual(noop["state"], "COMMITTED")
        self.assertEqual(noop["reservation_id"], committed["reservation_id"])
        self.assertIsNone(noop["released_at"])
        self.assertEqual(self.svc.db.execute(
            "SELECT count(*) FROM quota_events WHERE reservation_id=?", (row["reservation_id"],)
        ).fetchone()[0], 1)

    def test_idempotent_replay_and_conflict(self):
        first = self.reserve()
        again = self.reserve()
        self.assertEqual(first["reservation_id"], again["reservation_id"])
        with self.assertRaises(LicenseError) as ctx:
            self.reserve(version="ver-2")
        self.assertEqual(ctx.exception.code, "IDEMPOTENCY_CONFLICT")

    def test_hash_mismatch_does_not_charge(self):
        row = self.reserve()
        with self.assertRaises(LicenseError) as ctx:
            self.svc.commit(row["reservation_id"], self.claims["dev"], "b" * 64, 1000)
        self.assertEqual(ctx.exception.code, "HASH_MISMATCH")
        self.assertEqual(self.svc.quota_usage(self.license_id)["committed"], 0)
        self.assertEqual(self.svc.db.execute("SELECT state FROM reservations").fetchone()[0], "RESERVED")

    def test_commit_idempotent_and_conflict(self):
        row = self.reserve()
        a = self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        b = self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        self.assertEqual(a["state"], b["state"])
        with self.assertRaises(LicenseError) as ctx:
            self.svc.commit(row["reservation_id"], self.claims["dev"], "b" * 64, 1000)
        self.assertEqual(ctx.exception.code, "COMMIT_CONFLICT")

    def test_quota_exhausted(self):
        for i in range(3):
            self.reserve(key=f"idem-{i:04d}", version=f"ver-{i}")
        with self.assertRaises(LicenseError) as ctx:
            self.reserve(key="idem-0003", version="ver-3")
        self.assertEqual(ctx.exception.code, "LIMIT_REACHED")
        self.assertGreater(ctx.exception.detail["retry_after"], 0)
        self.assertIn("period_end", ctx.exception.detail)

    def test_release_frees_capacity(self):
        row = self.reserve()
        self.svc.release(row["reservation_id"], self.claims["dev"], "cancel")
        self.assertEqual(self.svc.db.execute("SELECT state FROM reservations").fetchone()[0], "RELEASED")
        self.reserve(key="idem-0002", version="ver-2")

    def test_expiry_and_stale_sweep(self):
        row = self.reserve()
        self.now[0] += 901
        with self.assertRaises(LicenseError) as ctx:
            self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        self.assertEqual(ctx.exception.code, "RESERVATION_EXPIRED")
        self.assertEqual(self.svc.db.execute("SELECT state FROM reservations").fetchone()[0], "EXPIRED")

    def test_reserve_replay_after_expiry_returns_terminal_expired(self):
        first = self.reserve()
        self.now[0] += 901
        replay = self.reserve()
        self.assertEqual(replay["reservation_id"], first["reservation_id"])
        self.assertEqual(replay["state"], "EXPIRED")
        next_reservation = self.reserve(key="idem-0002", version="ver-2")
        self.assertNotEqual(next_reservation["reservation_id"], first["reservation_id"])
        self.assertEqual(next_reservation["state"], "RESERVED")

    def test_commit_replay_after_reservation_was_already_marked_expired(self):
        first = self.reserve()
        self.now[0] += 901
        expired = self.reserve()
        self.assertEqual(expired["reservation_id"], first["reservation_id"])
        self.assertEqual(expired["state"], "EXPIRED")
        with self.assertRaises(LicenseError) as ctx:
            self.svc.commit(first["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        self.assertEqual(ctx.exception.code, "RESERVATION_EXPIRED")

    def test_release_after_expiry_does_not_change_to_released(self):
        row = self.reserve()
        self.now[0] += 901
        expired = self.svc.release(row["reservation_id"], self.claims["dev"], "late_cancel")
        self.assertEqual(expired["state"], "EXPIRED")
        replay = self.svc.release(row["reservation_id"], self.claims["dev"], "late_cancel")
        self.assertEqual(replay["state"], "EXPIRED")
        self.assertIsNone(replay["released_at"])

    def test_quota_window_rolls(self):
        for i in range(3):
            row = self.reserve(key=f"win-{i:04d}", version=f"wv-{i}")
            self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        with self.assertRaises(LicenseError):
            self.reserve(key="win-0003", version="wv-3")
        self.now[0] += 86401
        self.reserve(key="win-0004", version="wv-4")

    def test_device_mismatch_on_commit(self):
        row = self.reserve()
        with self.assertRaises(LicenseError) as ctx:
            self.svc.commit(row["reservation_id"], "other-device-hash", "a" * 64, 1000)
        self.assertEqual(ctx.exception.code, "DEVICE_MISMATCH")

    def test_concurrent_reserve_is_quota_safe(self):
        self.svc.create_plan("bulk", 10, 86400)
        self.svc.create_license("OUMJ-CCCC-CCCC-CCCC-CCCC", plan="bulk", license_id="lic-bulk")
        act = self.svc.activate("OUMJ-CCCC-CCCC-CCCC-CCCC", "dev-bulk-01", VER)
        claims = self.svc.verify_session(act["session_token"])
        services = [LicenseService(self.path, pepper=self.pepper, token_secrets={"k1": self.secret}, clock=self.clock)
                    for _ in range(6)]
        results = []
        barrier = threading.Barrier(len(services))

        def worker(index, svc):
            barrier.wait()
            for j in range(3):
                try:
                    svc.reserve(claims, f"cv-{index}-{j:02d}", f"conc-{index}-{j:02d}", "a" * 64, 1000)
                    results.append("ok")
                except LicenseError as exc:
                    results.append(exc.code)
        threads = [threading.Thread(target=worker, args=(i, s)) for i, s in enumerate(services)]
        for t in threads: t.start()
        for t in threads: t.join()
        for s in services: s.close()
        self.assertEqual(results.count("ok"), 10)
        self.assertEqual(results.count("LIMIT_REACHED"), 8)

    def test_audit_trail(self):
        row = self.reserve()
        self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        actions = {r[0] for r in self.svc.db.execute("SELECT action FROM audit_log")}
        for expected in ("LICENSE_CREATED", "DEVICE_BOUND", "SESSION_ISSUED", "RESERVED", "COMMITTED"):
            self.assertIn(expected, actions)


if __name__ == "__main__":
    unittest.main()


class ChargeIntegrity(LicenseBase):
    """The two-layer state machine must charge quota at most once."""

    def reserve(self, key="charge-0001", *, version="charge-v1"):
        return self.svc.reserve(self.claims, version, key, "a" * 64, 1000)

    def test_commit_is_charged_once(self):
        row = self.reserve()
        self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        self.assertEqual(self.svc.db.execute("SELECT count(*) FROM quota_events").fetchone()[0], 1)

    def test_expired_reservation_never_charges(self):
        row = self.reserve()
        self.now[0] += 901
        with self.assertRaises(LicenseError) as ctx:
            self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        self.assertEqual(ctx.exception.code, "RESERVATION_EXPIRED")
        self.assertEqual(self.svc.db.execute("SELECT count(*) FROM quota_events").fetchone()[0], 0)

    def test_hash_mismatch_keeps_reservation_for_retry(self):
        row = self.reserve()
        with self.assertRaises(LicenseError):
            self.svc.commit(row["reservation_id"], self.claims["dev"], "b" * 64, 1000)
        state = self.svc.db.execute("SELECT state FROM reservations WHERE reservation_id=?", (row["reservation_id"],)).fetchone()[0]
        self.assertEqual(state, "RESERVED")
        # same reservation, correct values, retried later
        self.svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000)
        self.assertEqual(self.svc.db.execute("SELECT count(*) FROM quota_events").fetchone()[0], 1)

class ReservationTerminalRace(LicenseBase):
    """Concurrent commit/release requests must resolve to one terminal state."""

    def test_commit_release_race_has_exactly_one_terminal_winner(self):
        row = self.svc.reserve(self.claims, "race-version", "race-idem-0001", "a" * 64, 1000)
        peers = [
            LicenseService(self.path, pepper=self.pepper, token_secrets={"k1": self.secret}, clock=self.clock)
            for _ in range(2)
        ]
        barrier = threading.Barrier(2)
        results = []
        results_lock = threading.Lock()

        def attempt(name, operation, service):
            barrier.wait()
            try:
                value = operation(service)
                result = (name, "WIN", value["state"], None)
            except LicenseError as exc:
                result = (name, "LOSE", None, exc.code)
            with results_lock:
                results.append(result)

        threads = [
            threading.Thread(
                target=attempt,
                args=("commit", lambda svc: svc.commit(row["reservation_id"], self.claims["dev"], "a" * 64, 1000), peers[0]),
            ),
            threading.Thread(
                target=attempt,
                args=("release", lambda svc: svc.release(row["reservation_id"], self.claims["dev"], "race_cancel"), peers[1]),
            ),
        ]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            for service in peers:
                service.close()

        self.assertEqual(len(results), 2)
        final = self.svc.db.execute(
            "SELECT state FROM reservations WHERE reservation_id=?", (row["reservation_id"],)
        ).fetchone()["state"]
        charges = self.svc.db.execute(
            "SELECT count(*) FROM quota_events WHERE reservation_id=?", (row["reservation_id"],)
        ).fetchone()[0]
        # Exactly one terminal winner, observed identically by both callers.
        if final == "COMMITTED":
            # Commit won: release returns the COMMITTED terminal DTO (no-op).
            self.assertEqual([r[2] for r in results], ["COMMITTED", "COMMITTED"])
            self.assertEqual(charges, 1)
        else:
            self.assertEqual(final, "RELEASED")
            # Release won: commit loses with RESERVATION_NOT_ACTIVE.
            self.assertEqual(len([r for r in results if r[2] == "RELEASED"]), 1)
            self.assertEqual([r[3] for r in results if r[1] == "LOSE"], ["RESERVATION_NOT_ACTIVE"])
            self.assertEqual(charges, 0)
