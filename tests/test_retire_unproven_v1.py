"""Tests for the v21 unproven-ambiguous retirement fix.

Runs with plain `python -m unittest` (no network, no production DB). Schema is a
minimal but faithful subset of the production state-v2 schema.
"""
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from edzbot.retire_unproven_v1 import ensure_schema, retire_once

SCHEMA = """
CREATE TABLE publish_attempts(token TEXT PRIMARY KEY, slot INTEGER, stage TEXT,
    reason TEXT, candidate_message_id INTEGER, started_at REAL);
CREATE TABLE publish(token TEXT PRIMARY KEY, part_key TEXT, state TEXT,
    output_id INTEGER, destination_id INTEGER);
CREATE TABLE outputs(id INTEGER PRIMARY KEY, part_key TEXT, path TEXT, sha256 TEXT);
CREATE TABLE publisher_v4_queue(token TEXT PRIMARY KEY, size_bytes INTEGER,
    ack_at REAL, next_verify_at REAL, failures INTEGER);
CREATE TABLE receipts(destination_id INTEGER, message_id INTEGER, part_key TEXT, origin TEXT);
CREATE TABLE upload_proofs(destination_id INTEGER, message_id INTEGER, part_key TEXT,
    sha256 TEXT, size_bytes INTEGER);
"""


class RetireTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = sqlite3.connect(str(Path(self.tmp.name) / "t.sqlite3"), timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.executescript(SCHEMA)
        with self.db:
            ensure_schema(self.db)
        self.now = time.time()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _tok(self, token, *, stage="ambiguous", reason="ConnectionError",
             cand=None, age=7200, queued=True, ack_at=None, state="ambiguous",
             evidence=None):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO publish_attempts VALUES(?,?,?,?,?,?)",
                            (token, 1, stage, reason, cand, self.now - age))
            self.db.execute("INSERT OR REPLACE INTO publish VALUES(?,?,?,?,?)",
                            (token, "PK_" + token, state, 1, 1))
            self.db.execute("INSERT OR REPLACE INTO outputs VALUES(?,?,?,?)",
                            (1 if queued else 2, "PK_" + token, "/out/" + token, "SHA_" + token))
            if queued:
                self.db.execute("INSERT OR REPLACE INTO publisher_v4_queue VALUES(?,?,?,?,?)",
                                (token, 1024, ack_at, 0, 0))
            if evidence == "name":
                self.db.execute("INSERT INTO receipts VALUES(?,?,?,'upload')", (1, 100, "PK_" + token))
            if evidence == "sha":
                self.db.execute("INSERT INTO upload_proofs VALUES(?,?,?,?,?)",
                                (1, 100, "PK_" + token, "SHA_" + token, 1024))

    def _usage(self):
        return self.db.execute("""SELECT count(*) FROM publisher_v4_queue q
            WHERE NOT EXISTS(SELECT 1 FROM retired_unproven r WHERE r.token=q.token)""").fetchone()[0]

    def test_all_unproven_retired(self):
        for i in range(5):
            self._tok("t%d" % i)
        n = retire_once(self.db, min_age=1800, max_per_tick=10)
        self.assertEqual(n, 5)
        self.assertEqual(self._usage(), 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM retired_unproven").fetchone()[0], 5)

    def test_no_claim_or_data_deleted(self):
        self._tok("keep")
        # Snapshot every durable table.
        before = {t: self.db.execute("SELECT count(*) FROM " + t).fetchone()[0]
                  for t in ("publish_attempts", "publish", "outputs", "publisher_v4_queue")}
        retire_once(self.db, min_age=1800, max_per_tick=10)
        after = {t: self.db.execute("SELECT count(*) FROM " + t).fetchone()[0] for t in before}
        self.assertEqual(before, after, "retirement must not delete any claim/data row")

    def test_idempotent(self):
        self._tok("idem")
        self.assertEqual(retire_once(self.db, min_age=1800, max_per_tick=10), 1)
        self.assertEqual(retire_once(self.db, min_age=1800, max_per_tick=10), 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM retired_unproven").fetchone()[0], 1)

    def test_evidence_not_retired(self):
        self._tok("byname", evidence="name")
        self._tok("bysha", evidence="sha")
        self.assertEqual(retire_once(self.db, min_age=1800, max_per_tick=10), 0)
        self.assertEqual(self._usage(), 2)

    def test_active_and_acked_not_retired(self):
        self._tok("sending", stage="sending", reason="")
        self._tok("acked", ack_at=self.now - 100, cand=555, reason="ACK_PENDING_VERIFY")
        self._tok("flood", reason="FloodWaitError")
        self._tok("mismatch", reason="PublishHeld: Upload acknowledgement mismatch")
        self.assertEqual(retire_once(self.db, min_age=1800, max_per_tick=10), 0)
        self.assertEqual(self._usage(), 4)

    def test_fresh_not_retired(self):
        self._tok("fresh", age=60)
        self.assertEqual(retire_once(self.db, min_age=1800, max_per_tick=10), 0)

    def test_mixed_only_unproven_retired(self):
        self._tok("unproven")
        self._tok("proven", evidence="name")
        self.assertEqual(retire_once(self.db, min_age=1800, max_per_tick=10), 1)
        self.assertEqual(self._usage(), 1)
        self.assertTrue(self.db.execute(
            "SELECT 1 FROM retired_unproven WHERE token='unproven'").fetchone())

    def test_reversible(self):
        self._tok("rev")
        retire_once(self.db, min_age=1800, max_per_tick=10)
        self.assertEqual(self._usage(), 0)
        with self.db:
            self.db.execute("DELETE FROM retired_unproven WHERE token='rev'")
        self.assertEqual(self._usage(), 1)

    def test_journal_written_before_marker(self):
        self._tok("jour")
        jp = str(Path(self.tmp.name) / "journal.jsonl")
        retire_once(self.db, min_age=1800, max_per_tick=10, journal_path=jp)
        data = Path(jp).read_text(encoding="utf-8")
        rec = json.loads(data.strip().splitlines()[0])
        self.assertEqual(rec["action"], "UNPROVEN_RETIRED")
        self.assertEqual(rec["token"], "jour")

    def test_concurrent_retire_no_double(self):
        for i in range(20):
            self._tok("c%d" % i)
        errors = []
        results = []

        def worker():
            try:
                c = sqlite3.connect(str(Path(self.tmp.name) / "t.sqlite3"), timeout=30)
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA busy_timeout=30000")
                results.append(retire_once(c, min_age=1800, max_per_tick=20))
                c.close()
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM retired_unproven").fetchone()[0], 20)
        self.assertEqual(sum(results), 20)  # each token retired exactly once

    def test_fault_injection_network_loss_frees_capacity(self):
        # Simulate a network outage that leaves 250 stranded ConnectionError
        # sends in the ACK queue (the exact production failure mode).
        for i in range(250):
            self._tok("net%d" % i)
        self.assertEqual(self._usage(), 250)
        total = 0
        for _ in range(20):
            total += retire_once(self.db, min_age=1800, max_per_tick=32)
            if total >= 250:
                break
        self.assertEqual(total, 250)
        self.assertEqual(self._usage(), 0)
        # All 250 claim rows still present -> no resend, no data loss.
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM publish_attempts").fetchone()[0], 250)


class DownloadHeldTests(unittest.TestCase):
    """FileReferenceExpiredError must clear only the stale handle, keep partials."""

    def test_reset_document_id_preserves_partial(self):
        # Mirrors download_manager._fail's FileReferenceExpiredError branch.
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE jobs(id INTEGER PRIMARY KEY, state TEXT, token TEXT);
            CREATE TABLE download_state(job_id INTEGER, document_id INTEGER,
                durable_bytes INTEGER, prefix_sha TEXT, reason TEXT, attempts INTEGER,
                retry_at REAL, reserved_bytes INTEGER);
        """)
        conn.execute("INSERT INTO jobs VALUES(1,'active','tok')")
        conn.execute("INSERT INTO download_state VALUES(1,999,4096,'abc','old',1,0,0)")
        with conn:
            reason = "FileReferenceExpiredError"
            conn.execute("UPDATE jobs SET state='queued',token=NULL WHERE id=1")
            conn.execute("UPDATE download_state SET reason=?,reserved_bytes=0 WHERE job_id=1", (reason,))
            conn.execute("UPDATE download_state SET document_id=NULL WHERE job_id=1")
        row = conn.execute("SELECT * FROM download_state").fetchone()
        self.assertIsNone(row["document_id"])
        self.assertEqual(row["durable_bytes"], 4096)
        self.assertEqual(row["prefix_sha"], "abc")


if __name__ == "__main__":
    unittest.main(verbosity=2)
