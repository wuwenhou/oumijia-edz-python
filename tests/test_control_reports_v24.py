"""Offline tests; no Telegram, files, or production database."""
import sqlite3
import unittest
from contextlib import contextmanager
from edzbot.control_report_v24 import ReportCadence, report_interval, REPORT_KEY
from edzbot.download_lists_v24 import download_page, overview_preview

class DB:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:")
        self.conn.executescript("""
          CREATE TABLE scanner_control(key TEXT PRIMARY KEY,value REAL);
          CREATE TABLE sources(chat_id INTEGER PRIMARY KEY,enabled INTEGER);
          CREATE TABLE source_files(chat_id INTEGER,message_id INTEGER,name TEXT,size_bytes INTEGER,PRIMARY KEY(chat_id,message_id));
          CREATE TABLE jobs(id INTEGER PRIMARY KEY,chat_id INTEGER,message_id INTEGER,stage TEXT,state TEXT,path TEXT);
          CREATE TABLE download_state(job_id INTEGER PRIMARY KEY,durable_bytes INTEGER);
          CREATE TABLE cleanup_journal(path TEXT PRIMARY KEY,state TEXT);
          INSERT INTO sources VALUES(-1,1),(-2,0);
        """)
    @contextmanager
    def tx(self):
        with self.conn:
            yield

class Tests(unittest.TestCase):
    def setUp(self):
        self.db=DB()
        self.now=100000
    def tearDown(self):
        self.db.conn.close()
    def add(self,i,state,size=1048576,durable=0,enabled=True,cleaned=False):
        chat=-1 if enabled else -2
        path=f"/data/incoming/{i}"
        with self.db.tx():
            self.db.conn.execute("INSERT INTO source_files VALUES(?,?,?,?)",(chat,i,f"EDZ-{i}.edz",size))
            self.db.conn.execute("INSERT INTO jobs VALUES(?,?,?,'download',?,?)",(i,chat,i,state,path))
            self.db.conn.execute("INSERT INTO download_state VALUES(?,?)",(i,durable))
            if cleaned:
                self.db.conn.execute("INSERT INTO cleanup_journal VALUES(?,'cleaned')",(path,))
    def test_default_and_five_hours(self):
        self.assertEqual(report_interval({}),7200)
        self.assertEqual(report_interval({"EDZ_CONTROL_REPORT_HOURS":"5"}),18000)
        for value in ("0","15","1","2.0"):
            with self.assertRaises(ValueError):
                report_interval({"EDZ_CONTROL_REPORT_HOURS":value})
    def test_report_waits_and_persists_across_restart(self):
        p=ReportCadence(self.db,interval=7200,clock=lambda:self.now)
        self.assertFalse(p.reserve())
        self.now+=7199
        self.assertFalse(p.reserve())
        self.now+=1
        self.assertTrue(p.reserve())
        self.assertFalse(p.reserve())
        restarted=ReportCadence(self.db,interval=7200,clock=lambda:self.now)
        self.assertFalse(restarted.reserve())
        self.now+=7200
        self.assertTrue(restarted.reserve())
    def test_five_hour_cadence(self):
        p=ReportCadence(self.db,interval=18000,clock=lambda:self.now)
        self.now+=7200
        self.assertFalse(p.reserve())
        self.now+=10800
        self.assertTrue(p.reserve())
    def test_queued_pagination_and_order(self):
        for i in range(1,13):
            self.add(i,"queued",size=(13-i)*1048576)
        text,page,pages=download_page(self.db.conn,"queued")
        self.assertEqual((page,pages),(1,2))
        self.assertLess(text.index("#12 "),text.index("#11 "))
        self.assertNotIn("#1 ",text)
        text,page,pages=download_page(self.db.conn,"queued",2)
        self.assertIn("#1 ",text)
        self.assertEqual((page,pages),(2,2))
    def test_active_progress_and_disabled_source(self):
        self.add(1,"active",size=1048576,durable=524288,enabled=False)
        text,*_=download_page(self.db.conn,"active")
        self.assertIn("50.0%",text)
        self.assertIn("Nguồn tắt",text)
    def test_done_differentiates_cleanup_not_physical_presence(self):
        self.add(1,"done",cleaned=True)
        self.add(2,"done")
        text,*_=download_page(self.db.conn,"done")
        self.assertIn("Đã dọn",text)
        self.assertIn("Chưa ghi dọn",text)
        self.assertIn("không đồng nghĩa file còn trên SSD",text)
    def test_preview_is_bounded_and_empty_safe(self):
        for i in range(1,15):
            self.add(i,"queued")
        text=overview_preview(self.db.conn)
        self.assertIn("Không có file.",text)
        self.assertIn("#3 ",text)
        self.assertNotIn("#4 ",text)
        self.assertLess(len(text),3900)
    def test_invalid_input(self):
        for state,page in (("wrong",1),("queued",0),("queued",True),("queued",1000001)):
            with self.assertRaises(ValueError):
                download_page(self.db.conn,state,page)

if __name__=="__main__":
    unittest.main()
