"""Offline deterministic tests for the RC23 opt-in adaptive controller."""
import sqlite3
import unittest
from contextlib import contextmanager
from edzbot.adaptive_rate_v23 import AdaptiveRatePolicy

class Database:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:")
        self.conn.executescript("""
            CREATE TABLE scanner_control(key TEXT PRIMARY KEY,value REAL);
            CREATE TABLE runtime_control(id INTEGER PRIMARY KEY,paused INTEGER);
            CREATE TABLE publish_policy(id INTEGER PRIMARY KEY,enabled INTEGER);
            CREATE TABLE publisher_v4_queue(token TEXT PRIMARY KEY,size_bytes INTEGER,ack_at REAL);
            CREATE TABLE publisher_v4_confirmed(token TEXT PRIMARY KEY,ack_at REAL,verified_at REAL);
            INSERT INTO runtime_control VALUES(1,0);
            INSERT INTO publish_policy VALUES(1,1);
        """)
    @contextmanager
    def tx(self):
        with self.conn:
            yield

class Queue:
    max_files=8
    max_bytes=2*1024**3
    def __init__(self,db): self.db=db
    def _usage(self):
        return self.db.conn.execute("SELECT count(*),COALESCE(sum(size_bytes),0) FROM publisher_v4_queue").fetchone()

class AdaptiveRateTests(unittest.TestCase):
    def setUp(self):
        self.db=Database()
        self.now=10000.
        self.p=AdaptiveRatePolicy(self.db,default=12,minimum=1.2,clock=lambda:self.now)
        self.q=Queue(self.db)
        self.p.command(["max"])
        self.now+=540
        with self.db.tx():
            self.p._set("next_send",self.now+11)
            self.db.conn.executemany("INSERT INTO publisher_v4_confirmed VALUES(?,?,?)",
                [(str(i),10010+i*12,10013+i*12) for i in range(30)])
    def tearDown(self):
        self.db.conn.close()
    def add(self,n,ack=None,size=100):
        with self.db.tx():
            self.db.conn.executemany("INSERT INTO publisher_v4_queue VALUES(?,?,?)",
                [(str(i),size,ack) for i in range(n)])
    def test_four_preparing_do_not_look_like_ack_backlog(self):
        self.add(4)
        deadline=self.p._get("next_send")
        self.assertEqual(self.p.tick(self.q),"rc23_adaptive_step")
        self.assertAlmostEqual(self.p.interval,9)
        self.assertEqual(self.p._get("next_send"),deadline)
        self.assertEqual(self.p._get("v4_target"),3)
    def test_total_pressure_blocks(self):
        self.add(6)
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.last_decision,"reservation_pressure")
    def test_byte_pressure_blocks(self):
        self.add(1,size=self.q.max_bytes)
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.last_decision,"reservation_pressure")
    def test_ack_pressure_blocks(self):
        self.add(2,ack=self.now-2)
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.last_decision,"proof_backlog")
    def test_old_ack_blocks(self):
        self.add(1,ack=self.now-31)
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.last_decision,"proof_backlog")
    def test_active_flood_preserved(self):
        with self.db.tx(): self.p._set("flood_until",self.now+7200)
        self.assertEqual(self.p.tick(self.q),"backoff")
        self.assertEqual(self.p._get("flood_until"),self.now+7200)
        self.assertGreaterEqual(self.p._get("next_send"),self.now+7200)
        self.assertGreater(self.p.interval,12)
    def test_proof_wait_preserved(self):
        with self.db.tx(): self.p._set("v5_proof_until",self.now+90)
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p._get("v5_proof_until"),self.now+90)
        self.assertEqual(self.p.interval,12)
    def test_flood_history_guard(self):
        with self.db.tx(): self.p._set("v8_last_flood_at",self.now-3599)
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.last_decision,"post_flood_guard")
    def test_minimum_clean_window(self):
        with self.db.tx(): self.p._set("v4_clean_since",self.now-539)
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.last_decision,"clean_window")
    def test_no_proofs_no_acceleration(self):
        with self.db.tx(): self.db.conn.execute("DELETE FROM publisher_v4_confirmed")
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.last_decision,"insufficient_verified_progress")
    def test_operator_pause(self):
        with self.db.tx(): self.db.conn.execute("UPDATE runtime_control SET paused=1")
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.last_decision,"operator_gate")
    def test_manual_slower_rate_remains(self):
        self.p.command(["20"])
        self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.p.interval,20)
    def test_never_below_trial_floor(self):
        with self.db.tx(): self.p._set("v4_interval",3.1)
        self.assertEqual(self.p.tick(self.q),"rc23_adaptive_step")
        self.assertEqual(self.p.interval,3)
        self.assertIsNone(self.p.tick(self.q))
    def test_five_steps_in_45_minutes(self):
        # Initial setUp supplies one full 540-second clean window.
        start=self.now-540
        expected=(9,6.75,5.0625,3.796875,3)
        for step,gap in enumerate(expected):
            if step:
                self.now+=540
                since=self.p._get("v4_clean_since")
                with self.db.tx():
                    self.db.conn.executemany("INSERT INTO publisher_v4_confirmed VALUES(?,?,?)",
                        [(f"step-{step}-{i}",since+2+i*12,since+5+i*12) for i in range(30)])
            self.assertEqual(self.p.tick(self.q),"rc23_adaptive_step")
            self.assertAlmostEqual(self.p.interval,gap)
            self.assertIsNone(self.p.tick(self.q))
        self.assertEqual(self.now-start,2700)
    def test_configured_stricter_floor(self):
        p=AdaptiveRatePolicy(self.db,default=12,minimum=6,clock=lambda:self.now)
        self.assertEqual(p.minimum,6)
        self.assertEqual(p._get("v4_target"),6)

if __name__=="__main__":
    unittest.main()
