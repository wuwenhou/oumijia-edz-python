"""Reservation accounting invariants (SQLite prototype, no production)."""
import pathlib
import tempfile
import threading
import unittest

from edzbot.stability import reservation as rs


def member(mid, size, durable=0, state="queued"):
    return {"member_id": mid, "size_bytes": size, "durable_bytes": durable, "job_state": state}


class Invariants(unittest.TestCase):
    def test_held_member_does_not_deadlock_other_groups(self):
        deadlocked = [member("a1", 10 * 1000, 5 * 1000, "held"), member("a2", 10 * 1000, 10 * 1000, "done")]
        runnable = [member("b1", 50 * 1000)]
        # Held member reserves nothing more; only its physical bytes count.
        self.assertEqual(rs.group_reservation(deadlocked), 0)
        self.assertEqual(rs.physical_used(deadlocked), 15 * 1000)
        self.assertEqual(rs.accounted(deadlocked), 15 * 1000)
        admitted, _ = rs.plan_admission({"deadlocked": deadlocked, "runnable": runnable}, 100 * 1000, 20 * 1000)
        self.assertIn("runnable", admitted)

    def test_active_partial_counted_once(self):
        members = [member("m", 1000, 400, "active")]
        self.assertEqual(rs.physical_used(members), 400)
        self.assertEqual(rs.group_reservation(members), 600)
        self.assertEqual(rs.accounted(members), 1000)

    def test_multipart_keeps_required_capacity(self):
        members = [member("v1", 1000, 1000, "done"), member("v2", 1000, 0, "queued")]
        self.assertEqual(rs.group_reservation(members), 1000)

    def test_completed_group_releases(self):
        members = [member("m1", 1000, 1000, "done"), member("m2", 500, 500, "done")]
        self.assertEqual(rs.group_reservation(members), 0)
        self.assertEqual(rs.evaluate_state(members, "ADMITTED"), rs.COMPLETED)

    def test_negative_available_is_safe(self):
        groups = [[member("m", 1000)]]
        self.assertLess(rs.available(10, 5000, groups), 0)
        admitted, skipped = rs.plan_admission({"g1": groups[0]}, 10, 5000)
        self.assertEqual(admitted, [])
        self.assertEqual(skipped, ["g1"])

    def test_state_machine(self):
        held_only = [member("m", 10, 5, "held")]
        self.assertEqual(rs.evaluate_state(held_only, "ADMITTED"), rs.HELD)
        mixed = [member("m1", 10, 0, "held"), member("m2", 10, 0, "queued")]
        self.assertEqual(rs.evaluate_state(mixed, "ADMITTED"), rs.PARTIALLY_HELD)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "reservation.db"
        self.now = [1_900_000_000.0]
        self.clock = lambda: self.now[0]
        self.ledger = rs.ReservationLedger(self.path, floor_bytes=20_000, clock=self.clock)

    def tearDown(self):
        self.ledger.close()
        self._tmp.cleanup()

    def test_five_deadlocked_groups_unadmitted(self):
        for i in range(5):
            self.ledger.add_group(f"g{i}", [member(f"m{i}", 10_000, 5_000, "held")])
        self.ledger.recover(1_000_000)
        states = [g["state"] for g in self.ledger.groups().values()]
        self.assertTrue(all(s in (rs.UNADMITTED, rs.HELD, rs.RELEASED) for s in states), states)
        self.assertEqual(self.ledger.reserved_total(), 0)

    def test_readmission_checks_capacity(self):
        self.ledger.add_group("g1", [member("m1", 50_000)])
        self.ledger.recover(30_000)  # 30k - 20k floor = 10k < 50k
        self.assertNotEqual(self.ledger.groups()["g1"]["state"], rs.ADMITTED)
        self.ledger.recover(100_000)  # 80k available
        self.assertEqual(self.ledger.groups()["g1"]["state"], rs.ADMITTED)
        self.assertEqual(self.ledger.reserved_total(), 50_000)

    def test_state_survives_restart(self):
        self.ledger.add_group("g1", [member("m1", 50_000)])
        self.ledger.recover(100_000)
        self.ledger.close()
        self.ledger = rs.ReservationLedger(self.path, floor_bytes=20_000, clock=self.clock)
        self.assertEqual(self.ledger.groups()["g1"]["state"], rs.ADMITTED)

    def test_repeated_recovery_idempotent(self):
        self.ledger.add_group("g1", [member("m1", 50_000)])
        self.ledger.recover(100_000)
        before = self.ledger.groups()
        second = self.ledger.recover(100_000)
        self.assertEqual(second["admitted"], [])
        self.assertEqual(second["states"], {})
        self.assertEqual(self.ledger.groups(), before)

    def test_concurrent_workers_do_not_oversubscribe(self):
        for i in range(6):
            self.ledger.add_group(f"g{i}", [member(f"m{i}", 20_000)])
        barrier = threading.Barrier(4)
        errors, admitted_counts = [], []

        def worker():
            try:
                ledger = rs.ReservationLedger(self.path, floor_bytes=20_000, clock=self.clock)
                try:
                    barrier.wait()
                    ledger.recover(80_000)  # 60k usable -> at most 3 groups of 20k
                finally:
                    ledger.close()
            except Exception as exc:  # every exception is a test failure
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(self.ledger.reserved_total(), 60_000)

    def test_mixed_group_is_admitted(self):
        self.ledger.add_group("mixed", [member("h", 10_000, 5_000, "held"), member("q", 10_000, 0, "queued")])
        self.ledger.recover(1_000_000)
        self.assertEqual(self.ledger.groups()["mixed"]["state"], rs.ADMITTED)
        self.assertEqual(self.ledger.reserved_total(), 10_000)

    def test_journal_records_changes(self):
        self.ledger.add_group("g1", [member("m1", 50_000)])
        self.ledger.recover(100_000)
        actions = {row["action"] for row in self.ledger.audit()}
        self.assertIn("ADMIT", actions)


if __name__ == "__main__":
    unittest.main()
