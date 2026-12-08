"""RC27: independent publisher slots without a shared artificial send timer."""
import asyncio
import sqlite3
import threading
import time
import unittest
from contextlib import contextmanager
from types import SimpleNamespace

from edzbot.rate_v4 import SlotGap
from edzbot.source_scanner import ScanCooldown
from edzbot.telegram_publish_transport_v2 import SendPacer
from edzbot.upload_timing_v24 import AckRatePolicy, PersonalGap


class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE scanner_control(key TEXT PRIMARY KEY,value REAL)")
        self.conn.executemany("INSERT INTO scanner_control VALUES(?,?)",[
            ("flood_until",0.0),("v5_proof_until",0.0)
        ])

    @contextmanager
    def tx(self):
        with self.conn:
            yield


class FakeClock:
    def __init__(self):
        self.now=0.0

    def monotonic(self):
        return self.now

    async def sleep(self,seconds):
        self.now+=seconds
        await asyncio.sleep(0)


class IndependentPublisherTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db=DB()
        self.addCleanup(self.db.conn.close)

    async def test_four_slots_pass_admission_concurrently_without_global_lock(self):
        pacer=SendPacer(self.db,3,destination=None,buffered=True,independent_slots=True)
        # A stale RC26 global deadline may remain in the live SQLite database;
        # ACK mode must ignore it and must not rewrite it.
        legacy_deadline=time.time()+3600
        self.db.conn.execute("INSERT INTO scanner_control VALUES('next_send',?)",(legacy_deadline,))
        barrier=threading.Barrier(4)

        def validate():
            barrier.wait(timeout=3)

        await asyncio.wait_for(
            asyncio.gather(*(pacer.wait(validate=validate) for _ in range(4))),
            timeout=5,
        )
        self.assertIsNone(pacer.lock)
        retained=self.db.conn.execute(
            "SELECT value FROM scanner_control WHERE key='next_send'"
        ).fetchone()[0]
        self.assertEqual(retained,legacy_deadline)

    async def test_per_slot_gap_does_not_delay_another_bot(self):
        clock=FakeClock()
        gap=PersonalGap(self.db,0.5,clock=clock.monotonic,sleep=clock.sleep)
        events=[]

        async def send(slot):
            events.append((slot,clock.now))
            return "posted_ack"

        await gap.run(1,lambda:send(1))
        await gap.run(2,lambda:send(2))
        await gap.run(1,lambda:send(1))

        self.assertEqual(events,[(1,0.0),(2,0.0),(1,0.5)])

    async def test_real_flood_wait_is_still_enforced(self):
        with self.db.tx():
            self.db.conn.execute(
                "UPDATE scanner_control SET value=? WHERE key='flood_until'",
                (time.time()+60,),
            )
        pacer=SendPacer(self.db,3,destination=None,buffered=True,independent_slots=True)
        with self.assertRaises(ScanCooldown):
            await pacer.wait()

    async def test_local_proof_hold_is_still_enforced(self):
        with self.db.tx():
            self.db.conn.execute(
                "UPDATE scanner_control SET value=? WHERE key='v5_proof_until'",
                (time.time()+60,),
            )
        pacer=SendPacer(self.db,3,destination=None,buffered=False,independent_slots=True)
        with self.assertRaises(ScanCooldown):
            await pacer.wait()

    async def test_shared_interval_status_and_limit_command_are_disabled_in_ack_mode(self):
        gap=SimpleNamespace(interval=0.5)
        policy=AckRatePolicy(self.db,default=12,minimum=3,clock=lambda:1000,slot_gap=gap)
        self.assertIn("Khoảng gửi chung: TẮT",policy.status())
        self.assertIn("nghỉ riêng mỗi bot: 0.5s",policy.status())
        self.assertEqual(policy.command([]),policy.status())
        with self.assertRaisesRegex(ValueError,"/botdelay"):
            policy.command(["3"])
        self.assertIsNone(policy.tick(None))

    async def test_non_ack_legacy_mode_keeps_existing_shared_gate(self):
        pacer=SendPacer(self.db,3,destination=None,buffered=True)
        await pacer.wait()
        value=self.db.conn.execute(
            "SELECT value FROM scanner_control WHERE key='next_send'"
        ).fetchone()[0]
        self.assertGreaterEqual(value,time.time()+2.9)


if __name__=="__main__":
    unittest.main()
