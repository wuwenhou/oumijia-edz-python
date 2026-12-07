"""RC19 scratch fairness: use temporary files only; no production access."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from edzbot.scratch_cleanup import ScratchCleaner, ScratchCursor


class ScratchSliceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.conn=sqlite3.connect(":memory:")
        self.conn.row_factory=sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE jobs(id INTEGER,stage TEXT,state TEXT);
            CREATE TABLE process_members(job_id INTEGER,ordinal INTEGER,state TEXT);
            CREATE TABLE outputs(id INTEGER,path TEXT,sha256 TEXT);
            CREATE TABLE member_parts(job_id INTEGER,ordinal INTEGER,output_id INTEGER);
            CREATE TABLE cleanup_journal(path TEXT,state TEXT,sha256 TEXT);
            INSERT INTO jobs VALUES(1,'process','done');
            INSERT INTO process_members VALUES(1,0,'done');
            INSERT INTO member_parts VALUES(1,0,1);
        """)
        self.path=self.root/"tracked.edz"
        self.path.write_bytes(b"tracked")
        self.conn.execute("INSERT INTO outputs VALUES(1,?,?)",(str(self.path),"a"*64))
        self.cleaner=ScratchCleaner(SimpleNamespace(conn=self.conn),self.root,
                                    enabled=True,cleaned_only=True)
        self.cursor=ScratchCursor()
        self.addCleanup(self.cursor.close)

    def test_uncleaned_output_defers_without_hash(self):
        with patch("edzbot.scratch_cleanup.sha256_file") as digest:
            self.assertFalse(self.cleaner._member_safe(1,0))
            digest.assert_not_called()
        self.assertTrue(self.path.exists())

    def test_cleaned_journal_must_match_and_path_must_be_absent(self):
        self.conn.execute("INSERT INTO cleanup_journal VALUES(?,'cleaned',?)",
                          (str(self.path),"a"*64))
        with patch("edzbot.scratch_cleanup.sha256_file") as digest:
            self.assertFalse(self.cleaner._member_safe(1,0))
            self.path.unlink()
            self.assertTrue(self.cleaner._member_safe(1,0))
            self.conn.execute("UPDATE cleanup_journal SET sha256=?",("b"*64,))
            self.assertFalse(self.cleaner._member_safe(1,0))
            digest.assert_not_called()

    def test_directory_cursor_bounds_raw_entries_and_resumes(self):
        for n in range(1,41):
            (self.root/str(n)).mkdir()
        with patch.object(self.cleaner,"_sweep_volumes",return_value=0) as sweep:
            for _ in range(5):
                before=sweep.call_count
                self.cleaner.sweep_slice(self.cursor,scan_limit=10,seconds=100)
                self.assertLessEqual(sweep.call_count-before,10)
            self.assertEqual(sweep.call_count,40)

    def test_soft_deadline_and_safe_mode(self):
        (self.root/"1").mkdir()
        (self.root/"2").mkdir()
        # Root also contains one irrelevant file; use a controlled cursor.
        items=iter([(self.root/"1",None),(self.root/"2",None),None])
        now=[0.0]
        def slow(*args):
            now[0]+=3
            return 0
        with patch.object(self.cursor,"take",side_effect=lambda root:next(items)), \
             patch.object(self.cleaner,"_sweep_volumes",side_effect=slow) as sweep:
            self.cleaner.sweep_slice(self.cursor,seconds=2,monotonic=lambda:now[0])
            self.assertEqual(sweep.call_count,1)
            self.cleaner.sweep_slice(self.cursor,seconds=2,monotonic=lambda:now[0])
            self.assertEqual(sweep.call_count,2)
        self.cleaner.cleaned_only=False
        with self.assertRaises(ValueError):
            self.cleaner.sweep_slice(self.cursor)
