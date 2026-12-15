"""Offline acceptance tests for queue isolation + reconciliation.

SQLite prototype only. No production, no Telegram, no runtime restart.
"""
import pathlib
import tempfile
import unittest

from edzbot.stability.queues import QueueError, QueueStore, Reconciler


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "queue.db"
        self.now = [1_900_000_000.0]
        self.clock = lambda: self.now[0]
        self.store = QueueStore(self.path, clock=self.clock)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def add(self, n, *, prefix="pub"):
        for i in range(n):
            self.store.enqueue(f"{prefix}-{i:05d}", f"SIE.{i}", f"@edz-file:sie.{i}.edz", f"src-{i}")

    def make_ambiguous(self, n):
        """Claim and mark n publications ambiguous (uncertain send)."""
        made = 0
        while made < n:
            row = self.store.claim("worker-a", lease_seconds=300)
            if row is None:
                break
            self.store.finish(row["publication_id"], "worker-a", "ambiguous", failure_class="TimeoutError")
            made += 1
        return made


class Isolation(Base):
    def test_more_than_256_ambiguous_do_not_consume_ready(self):
        self.add(300)
        self.assertEqual(self.make_ambiguous(300), 300)
        self.add(10, prefix="fresh")
        self.assertEqual(self.store.counts().get("AMBIGUOUS"), 300)
        # READY capacity is still the 10 fresh rows, AMBIGUOUS contributes zero.
        self.assertEqual(self.store.ready_capacity(), 10)
        claimed = self.store.claim("worker-b")
        self.assertTrue(claimed["publication_id"].startswith("fresh-"))

    def test_ready_keeps_processing(self):
        self.add(5)
        self.make_ambiguous(3)
        for _ in range(2):
            row = self.store.claim("worker-a")
            self.store.finish(row["publication_id"], "worker-a", "posted", evidence_ref="receipt:1")
        self.assertEqual(self.store.counts(), {"AMBIGUOUS": 3, "POSTED": 2})

    def test_duplicate_claim_prevented(self):
        self.add(1)
        first = self.store.claim("worker-a")
        second = self.store.claim("worker-b")
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.store.finish(first["publication_id"], "worker-a", "posted", evidence_ref="receipt:1")
        self.assertEqual(self.store.claim("worker-b"), None)  # nothing READY left


class CrashRecovery(Base):
    def test_crash_during_publication_becomes_ambiguous(self):
        self.add(1)
        row = self.store.claim("worker-a", lease_seconds=60)
        self.now[0] += 61  # worker crashed, no heartbeat
        recovered = self.store.recover_expired()
        self.assertEqual(recovered, [row["publication_id"]])
        record = self.store.get(row["publication_id"])
        self.assertEqual(record["state"], "AMBIGUOUS")
        self.assertEqual(self.store.ready_capacity(), 0)

    def test_reconciliation_after_restart(self):
        self.add(3)
        ids = []
        for _ in range(3):
            row = self.store.claim("worker-a")
            self.store.finish(row["publication_id"], "worker-a", "ambiguous")
            ids.append(row["publication_id"])
        # Reopen the store: state survives.
        self.store.close()
        self.store = QueueStore(self.path, clock=self.clock)
        self.assertEqual(self.store.counts(), {"AMBIGUOUS": 3})
        verdicts = {ids[0]: ("CONFIRMED", "msg:1"), ids[1]: ("NOT_SENT", None), ids[2]: ("UNKNOWN", None)}
        worker = Reconciler(self.store, lambda record: verdicts[record["publication_id"]],
                            base_backoff=300, batch=10)
        self.now[0] += 700  # beyond the ambiguous backoff (600 s)
        summary = worker.run_once()
        self.assertEqual(summary, {"CONFIRMED": 1, "NOT_SENT": 1, "UNKNOWN": 1, "checked": 3})
        self.assertEqual(self.store.get(ids[0])["state"], "POSTED")
        self.assertEqual(self.store.get(ids[1])["state"], "RETRY")
        self.assertEqual(self.store.get(ids[2])["state"], "AMBIGUOUS")
        # UNKNOWN is deferred with backoff, not resent.
        self.assertEqual(self.store.claim("worker-b")["publication_id"], ids[1])

    def test_confirmed_requires_evidence(self):
        self.add(1)
        row = self.store.claim("worker-a")
        with self.assertRaises(QueueError) as ctx:
            self.store.finish(row["publication_id"], "worker-a", "posted")
        self.assertEqual(ctx.exception.code, "EVIDENCE_REQUIRED")


class Compatibility(Base):
    def test_legacy_rows_and_additive_schema(self):
        # An old runtime inserts only the legacy columns; new defaults apply.
        self.store.db.execute("""INSERT INTO publications(publication_id,part_key,name_key,source_ref,created_at,updated_at)
            VALUES('legacy-1','SIE.1','@edz-file:sie.1.edz','src',1.0,1.0)""")
        record = self.store.get("legacy-1")
        self.assertEqual(record["state"], "READY")
        self.assertEqual(record["version"], 1)
        # An old reader that selects its known columns still works after new writes.
        row = self.store.db.execute("SELECT publication_id,state FROM publications WHERE publication_id='legacy-1'").fetchone()
        self.assertEqual(tuple(row), ("legacy-1", "READY"))

    def test_rolling_replacement_claim_ownership(self):
        self.add(1)
        old = self.store.claim("publisher-old")
        self.assertIsNone(self.store.claim("publisher-new"))
        # Graceful handover: the old owner releases by finishing ambiguous first.
        self.store.finish(old["publication_id"], "publisher-old", "ambiguous")
        self.now[0] += 700
        reconciler = Reconciler(self.store, lambda record: ("NOT_SENT", None), base_backoff=60)
        reconciler.run_once()
        new = self.store.claim("publisher-new")
        self.assertEqual(new["publication_id"], old["publication_id"])

    def test_rollback_reads_new_rows(self):
        self.add(1)
        row = self.store.claim("publisher-new")
        self.store.finish(row["publication_id"], "publisher-new", "ambiguous")
        # Rolled-back old code reads the same row through its legacy projection.
        legacy = self.store.db.execute("""SELECT publication_id, part_key, name_key, source_ref,
            created_at, updated_at FROM publications WHERE publication_id=?""",
            (row["publication_id"],)).fetchone()
        self.assertEqual(legacy["publication_id"], row["publication_id"])
        self.assertEqual(legacy["part_key"], "SIE.0")


if __name__ == "__main__":
    unittest.main()
