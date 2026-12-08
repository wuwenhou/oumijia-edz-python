import sqlite3
import unittest
from contextlib import contextmanager
from unittest.mock import AsyncMock
from edzbot.control_report_v26 import PeriodicControlReport, INTERVAL_SECONDS, KEY

class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE scanner_control(key TEXT PRIMARY KEY,value REAL)")
    @contextmanager
    def tx(self):
        with self.conn: yield

class TestReportV26(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db=DB()
        self.addCleanup(self.db.conn.close)
        self.now=1000
        self.blocked=False
        self.show=AsyncMock()
    def report(self):
        return PeriodicControlReport(self.db,self.show,lambda:self.blocked,clock=lambda:self.now)
    async def test_first_after_five_hours_and_repeat(self):
        report=self.report()
        self.assertIsNone(await report.run_once())
        self.now+=INTERVAL_SECONDS-1
        self.assertIsNone(await report.run_once())
        self.now+=1
        self.assertEqual(await report.run_once(),"sent")
        self.assertIsNone(await report.run_once())
        self.show.assert_awaited_once_with("home")
        self.now+=INTERVAL_SECONDS
        await report.run_once()
        self.assertEqual(self.show.await_count,2)
    async def test_restart_preserves_due_and_manual_is_independent(self):
        self.report()
        self.now+=1000
        await self.show("home")
        report=self.report()
        self.now+=INTERVAL_SECONDS-1000
        await report.run_once()
        self.assertEqual(self.show.await_count,2)
    async def test_flood_defers_and_no_catchup_burst(self):
        report=self.report()
        self.now+=3*INTERVAL_SECONDS
        self.blocked=True
        self.assertIsNone(await report.run_once())
        self.show.assert_not_awaited()
        self.blocked=False
        await report.run_once()
        await report.run_once()
        self.show.assert_awaited_once_with("home")
    async def test_uncertain_send_does_not_retry_spam(self):
        report=self.report()
        self.now+=INTERVAL_SECONDS
        self.show.side_effect=RuntimeError("uncertain")
        with self.assertRaises(RuntimeError): await report.run_once()
        self.show.side_effect=None
        self.assertIsNone(await self.report().run_once())
        self.show.assert_awaited_once()
