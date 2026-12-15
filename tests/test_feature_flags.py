"""Hot-reload feature flag tests (SQLite prototype, no production)."""
import pathlib
import tempfile
import threading
import unittest

from edzbot.stability.feature_flags import (ClaimGate, DrainTracker, FeatureFlags, FlagError,
                                           FLAG_QUEUE_ISOLATION, FLAG_QUEUE_ISOLATION_MODE)
from edzbot.stability.queues import QueueStore


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "runtime.db"
        self.now = [1_900_000_000.0]
        self.clock = lambda: self.now[0]
        self.flags = FeatureFlags(self.path, poll_seconds=0, clock=self.clock)

    def tearDown(self):
        self.flags.close()
        self._tmp.cleanup()


class FlagTests(Base):
    def test_default_off(self):
        self.assertFalse(self.flags.enabled(FLAG_QUEUE_ISOLATION))
        self.assertEqual(self.flags.mode(), "off")

    def test_toggle_audit_and_persistence(self):
        self.assertEqual(self.flags.set(FLAG_QUEUE_ISOLATION, "1", actor="op", reason="enable lane 1"), 2)
        self.assertTrue(self.flags.enabled(FLAG_QUEUE_ISOLATION))
        self.flags.set(FLAG_QUEUE_ISOLATION, "0", actor="op", reason="rollback")
        self.assertFalse(self.flags.enabled(FLAG_QUEUE_ISOLATION))
        audit = self.flags.audit()
        self.assertEqual([(a["old_value"], a["new_value"]) for a in audit], [("1", "0"), ("0", "1")])
        self.flags.close()
        self.flags = FeatureFlags(self.path, poll_seconds=0, clock=self.clock)
        self.assertFalse(self.flags.enabled(FLAG_QUEUE_ISOLATION))

    def test_poll_detects_external_change(self):
        other = FeatureFlags(self.path, poll_seconds=0, clock=self.clock)
        self.assertEqual(self.flags.refresh(force=True), [])
        other.set(FLAG_QUEUE_ISOLATION, "1", actor="op")
        self.assertIn(FLAG_QUEUE_ISOLATION, self.flags.refresh(force=True))
        self.assertTrue(self.flags.enabled(FLAG_QUEUE_ISOLATION))
        other.close()

    def test_concurrent_updates_are_serialized(self):
        barrier = threading.Barrier(4)
        errors = []

        def worker():
            flags = FeatureFlags(self.path, poll_seconds=0, clock=self.clock)
            try:
                barrier.wait()
                for _ in range(5):
                    flags.set(FLAG_QUEUE_ISOLATION, "1", actor="op")
            except Exception as exc:
                errors.append(repr(exc))
            finally:
                flags.close()

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(errors, [])
        version = self.flags.db.execute("SELECT version FROM feature_flags WHERE name=?", (FLAG_QUEUE_ISOLATION,)).fetchone()[0]
        self.assertEqual(version, 1 + 20)
        self.assertEqual(self.flags.db.execute("SELECT count(*) FROM feature_flag_audit").fetchone()[0], 20)

    def test_validation(self):
        with self.assertRaises(FlagError) as ctx:
            self.flags.set(FLAG_QUEUE_ISOLATION, "yes", actor="op")
        self.assertEqual(ctx.exception.code, "INVALID_VALUE")
        with self.assertRaises(FlagError) as ctx:
            self.flags.set(FLAG_QUEUE_ISOLATION_MODE, "bogus", actor="op")
        self.assertEqual(ctx.exception.code, "INVALID_MODE")
        self.flags.set(FLAG_QUEUE_ISOLATION_MODE, "lanes", actor="op")
        self.assertEqual(self.flags.mode(), "lanes")
        with self.assertRaises(FlagError):
            self.flags.get("NO_SUCH_FLAG")


class GateTests(Base):
    def test_disable_stops_new_claims_only(self):
        gate = ClaimGate(self.flags)
        drain = DrainTracker()
        self.assertFalse(gate.allow_claim())
        self.flags.set(FLAG_QUEUE_ISOLATION, "1", actor="op")
        self.assertTrue(gate.allow_claim())
        drain.start("pub-1", "worker-a")
        self.flags.set(FLAG_QUEUE_ISOLATION, "0", actor="op")
        self.assertFalse(gate.allow_claim())          # no new claims
        self.assertEqual(drain.inflight(), {"pub-1": "worker-a"})  # in-flight kept
        drain.finish("pub-1")
        self.assertEqual(drain.inflight(), {})

    def test_disable_preserves_publication_state(self):
        queue = QueueStore(self.path, clock=self.clock)
        self.flags.set(FLAG_QUEUE_ISOLATION, "1", actor="op")
        gate = ClaimGate(self.flags)
        self.assertTrue(gate.allow_claim())
        queue.enqueue("pub-1", "SIE.1", "@edz-file:sie.1.edz", "src")
        claim = queue.claim("worker-a")
        self.flags.set(FLAG_QUEUE_ISOLATION, "0", actor="op")
        self.assertFalse(gate.allow_claim())
        # The in-flight publication completes normally; state is not destroyed.
        queue.finish(claim["publication_id"], "worker-a", "posted", evidence_ref="receipt:1")
        self.assertEqual(queue.get("pub-1")["state"], "POSTED")
        self.assertEqual(len(queue.events("pub-1")), 3)
        queue.close()


if __name__ == "__main__":
    unittest.main()
