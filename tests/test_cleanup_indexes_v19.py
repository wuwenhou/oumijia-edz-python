"""Additive index tests on temporary SQLite, including failure rollback."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from edzbot.cleanup_indexes_v19 import INDEXES,install
from edzbot.state_v2 import StateV2
from edzbot.benchmark_cleanup_v19 import Fixture,measure


class CleanupIndexesV19(unittest.TestCase):
    def test_real_state_indexes_idempotent_schema_version_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=StateV2(Path(tmp)/"state.sqlite3")
            try:
                version=db.conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(install(db,tmp,reserve_bytes=0,free_bytes=1024**3),
                                 {"state":"ready","created":3})
                self.assertEqual(install(db,tmp,reserve_bytes=0,free_bytes=0),
                                 {"state":"ready","created":0})
                self.assertEqual(db.conn.execute("PRAGMA user_version").fetchone()[0],version)
                self.assertEqual(db.conn.execute("PRAGMA integrity_check").fetchone()[0],"ok")
                self.assertIsNone(db.conn.execute("PRAGMA foreign_key_check").fetchone())
            finally:
                db.close()
            db=StateV2(Path(tmp)/"state.sqlite3")
            db.close()

    def test_low_disk_defers_without_schema_change(self):
        db=Fixture(1000)
        try:
            self.assertEqual(install(db,".",reserve_bytes=20*1024**3,free_bytes=20*1024**3),
                             {"state":"deferred_low_disk","created":0})
            self.assertEqual(db.conn.execute(
                "SELECT count(*) FROM sqlite_master WHERE name LIKE 'cleanup_v19_%'").fetchone()[0],0)
        finally:
            db.conn.close()

    def test_index_transaction_failure_rolls_back(self):
        import sqlite3
        db=Fixture(1000)
        try:
            with patch("edzbot.cleanup_indexes_v19.INDEXES",
                       (INDEXES[0],("bad_index","CREATE INDEX bad_index ON missing_table(x)"))):
                with self.assertRaises(sqlite3.OperationalError):
                    install(db,".",reserve_bytes=0,free_bytes=1024**3)
            self.assertFalse(db.conn.in_transaction)
            self.assertIsNone(db.conn.execute(
                "SELECT name FROM sqlite_master WHERE name=?",(INDEXES[0][0],)).fetchone())
        finally:
            db.conn.close()

    def test_queries_preserve_results_and_use_indexes(self):
        db=Fixture(2000)
        try:
            before=measure(db,2000,repeats=20)
            install(db,".",reserve_bytes=0,free_bytes=1024**3)
            after=measure(db,2000,repeats=20)
            for name,index in zip(before,INDEXES):
                self.assertEqual(before[name][0],after[name][0])
                self.assertIn(index[0]," ".join(after[name][1]["plan"]))
        finally:
            db.conn.close()
