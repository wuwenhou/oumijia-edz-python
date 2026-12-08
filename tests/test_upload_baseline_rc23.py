import importlib.util
from pathlib import Path
import sqlite3
import unittest

spec = importlib.util.spec_from_file_location("baseline",Path(__file__).resolve().parents[1]/"scripts"/"upload_baseline_rc23.py")
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)

class UploadBaseline(unittest.TestCase):
    def test_read_only_counts_and_no_double_count(self):
        db = sqlite3.connect(":memory:")
        db.executescript("""
            CREATE TABLE scanner_control(key TEXT PRIMARY KEY,value REAL);
            CREATE TABLE publish_attempts(token TEXT PRIMARY KEY,slot INTEGER);
            CREATE TABLE publisher_v4_queue(token TEXT PRIMARY KEY,size_bytes INTEGER,ack_at REAL);
            CREATE TABLE publisher_v4_confirmed(token TEXT PRIMARY KEY,size_bytes INTEGER,ack_at REAL,verified_at REAL);
            INSERT INTO scanner_control VALUES('v4_interval',12),('flood_until',1010),('next_send',1001);
            INSERT INTO publish_attempts VALUES('a',1),('b',2),('c',3),('d',4);
            INSERT INTO publisher_v4_queue VALUES('a',1024,990),('b',1024,NULL);
            INSERT INTO publisher_v4_confirmed VALUES('a',1024,990,995),('c',1024,980,989),('d',1024,1001,1002);
        """)
        db.execute("PRAGMA query_only=ON")
        r=baseline.report(db,1000)
        self.assertEqual(r["nominal_send_ceiling_per_h"],300)
        self.assertEqual(r["flood_wait_s"],10)
        self.assertEqual(r["queue"]["reserved"],2)
        self.assertEqual(r["windows"]["5"]["ack_count"],2)
        self.assertEqual(r["windows"]["5"]["verified_count"],2)
        self.assertEqual(r["windows"]["5"]["ack_gap_s"]["p50"],10)
        self.assertEqual(r["windows"]["5"]["ack_to_verified_s"]["p95"],9)
        self.assertEqual(r["windows"]["5"]["by_slot"]["1"],{"ack":1,"verified":1})
        db.close()

    def test_empty_percentiles(self):
        self.assertIsNone(baseline.quantiles([]))
        self.assertEqual(baseline.quantiles([3]),{"p50":3,"p95":3,"max":3})
