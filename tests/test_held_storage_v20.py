import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock,patch

from edzbot.held_reclaim_v20 import run
from edzbot.held_policy_v20 import configuration,allocated_bytes,describe
from edzbot.held_export import HeldExporter,ExportDeferred


class HeldStorageV20(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base=Path(t.name).resolve()
        self.data=self.base/"data"
        self.case=self.base/"held"/"source_123_msg_539"
        self.case.mkdir(parents=True)
        for n in ("incoming","work"):
            (self.data/n).mkdir(parents=True)
        for n in ("edzbot.lock","runtime.lock"):
            (self.data/n).touch()
        self.db=sqlite3.connect(self.data/"state-v2.sqlite3")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE cleanup_journal(path TEXT);
            CREATE TABLE outputs(path TEXT,sha256 TEXT,chat_id INTEGER,message_id INTEGER);
            CREATE TABLE jobs(id INTEGER,stage TEXT,state TEXT,path TEXT,chat_id INTEGER,message_id INTEGER);
            CREATE TABLE download_state(job_id INTEGER,final_sha TEXT,durable_bytes INTEGER);
            CREATE TABLE source_files(chat_id INTEGER,message_id INTEGER,size_bytes INTEGER);
            CREATE TABLE publish_attempts(stage TEXT);
            CREATE TABLE update_requests(state TEXT);
            CREATE TABLE process_members(state TEXT);
            CREATE TABLE publish(state TEXT);
        """)

    def pair(self,name="x.edz",tracked=True,original=b"abc"):
        raw=b"abc"
        sha=hashlib.sha256(raw).hexdigest()
        p=self.case/"work"/"1"/sha/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(raw)
        o=self.data/"work"/"1"/name
        o.parent.mkdir(parents=True,exist_ok=True)
        if original is not None:
            o.write_bytes(original)
        if tracked:
            self.db.execute("INSERT INTO outputs VALUES(?,?,123,539)",("/data/work/1/"+name,sha))
            if not self.db.execute("SELECT 1 FROM jobs").fetchone():
                self.db.execute("INSERT INTO jobs VALUES(1,'process','done',NULL,123,539)")
            self.db.commit()
        return p,o

    def test_default_metadata_and_quota_validation(self):
        self.assertEqual(configuration({}),("metadata",5*1024**3))
        self.assertEqual(configuration({"EDZ_HELD_MODE_V20":"copy","EDZ_HELD_QUOTA_GIB":"8"}),("copy",8*1024**3))
        for bad in ("0","33","broken"):
            with self.assertRaises(ValueError):
                configuration({"EDZ_HELD_QUOTA_GIB":bad})

    def test_metadata_summary_only(self):
        self.db.execute("INSERT INTO jobs VALUES(1,'process','held',NULL,123,539)")
        self.db.execute("INSERT INTO publish VALUES('ambiguous')")
        self.db.commit()
        self.assertEqual(describe(Mock(conn=self.db)),{"held_jobs":1,"held_members":0,
            "ambiguous_publications":1,"held_or_ambiguous_updates":0})

    def test_quota_existing_over_limit(self):
        self.pair()
        used=allocated_bytes(self.base/"held")
        self.assertGreater(used,0)
        e=HeldExporter(Mock(),self.data/"incoming",self.data/"work",self.base/"held",
                       quota_bytes=used)
        with patch.object(e,"_quiescent"),patch.object(e,"_cases") as cases:
            with self.assertRaisesRegex(ExportDeferred,"quota"):
                e.run_once()
            cases.assert_not_called()

    def test_quota_rejects_new_copy(self):
        src=self.data/"work"/"one.edz"
        src.write_bytes(b"abc")
        e=HeldExporter(Mock(),self.data/"incoming",self.data/"work",self.base/"held",quota_bytes=1)
        with self.assertRaisesRegex(ExportDeferred,"quota"):
            e._copy(src,self.case,"work",1,self.data/"work")
        self.assertTrue(src.exists())
        self.assertEqual(list(self.case.rglob("one.edz")),[])

    def test_report_and_apply_only_held_copy(self):
        p,o=self.pair()
        d=run(self.base,self.case.name,6)
        self.assertEqual(d["counts"]["verified"],1)
        self.assertTrue(p.exists() and o.exists())
        self.assertIsNone(d["journal"])
        d=run(self.base,self.case.name,6,apply=True)
        self.assertEqual(d["counts"]["removed"],1)
        self.assertFalse(p.exists())
        self.assertEqual(o.read_bytes(),b"abc")
        rows=[json.loads(x) for x in Path(d["journal"]).read_text().splitlines()]
        self.assertEqual([r["state"] for r in rows],["started","intent","removed","finished"])

    def test_untracked_missing_and_mismatched_preserved(self):
        a,_=self.pair("untracked.edz",tracked=False)
        b,_=self.pair("missing.edz",original=None)
        c,_=self.pair("mismatch.edz",original=b"xyz")
        d=run(self.base,self.case.name,100,apply=True)
        self.assertEqual(d["counts"].get("removed",0),0)
        self.assertTrue(all(p.exists() for p in (a,b,c)))

    def test_cleanup_journal_and_active_job_block_reclaim(self):
        p,o=self.pair()
        self.db.execute("INSERT INTO cleanup_journal VALUES('/data/work/1/x.edz')")
        self.db.commit()
        d=run(self.base,self.case.name,6,apply=True)
        self.assertEqual(d["counts"].get("removed",0),0)
        self.db.execute("UPDATE jobs SET state='active'")
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError,"active"):
            run(self.base,self.case.name,6,apply=True)
        self.assertTrue(p.exists() and o.exists())

    def test_live_runtime_lock_refuses_operation(self):
        p,o=self.pair()
        with (self.data/"runtime.lock").open("r+") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                run(self.base,self.case.name,6,apply=True)
        self.assertTrue(p.exists() and o.exists())

    def test_interrupted_after_unlink_preserves_original_and_intent(self):
        p,o=self.pair()
        from edzbot import held_reclaim_v20 as mod
        real=mod.fsync_dir
        def fail(path):
            if path==p.parent:
                raise OSError("simulated crash")
            real(path)
        with patch.object(mod,"fsync_dir",side_effect=fail):
            with self.assertRaisesRegex(OSError,"simulated crash"):
                run(self.base,self.case.name,6,apply=True)
        self.assertFalse(p.exists())
        self.assertEqual(o.read_bytes(),b"abc")
        journal=next(self.data.glob("held-reclaim-v20-*.jsonl"))
        rows=[json.loads(x) for x in journal.read_text().splitlines()]
        self.assertEqual([r["state"] for r in rows],["started","intent"])
        # Rerun never replays an unlink from the old journal.
        d=run(self.base,self.case.name,6,apply=True)
        self.assertEqual(d["counts"].get("removed",0),0)
        self.assertTrue(o.exists())


    def test_download_original_requires_durable_final_hash(self):
        raw=b"abc"
        sha=hashlib.sha256(raw).hexdigest()
        p=self.case/"downloads"/"2"/sha/"x.7z"
        p.parent.mkdir(parents=True)
        p.write_bytes(raw)
        o=self.data/"incoming"/"2"/"x.7z"
        o.parent.mkdir()
        o.write_bytes(raw)
        self.db.execute("INSERT INTO jobs VALUES(2,'download','done','/data/incoming/2/x.7z',123,539)")
        self.db.execute("INSERT INTO source_files VALUES(123,539,3)")
        self.db.execute("INSERT INTO download_state VALUES(2,?,2)",(sha,))
        self.db.commit()
        d=run(self.base,self.case.name,6,apply=True)
        self.assertEqual(d["counts"].get("removed",0),0)
        self.db.execute("UPDATE download_state SET durable_bytes=3")
        self.db.commit()
        d=run(self.base,self.case.name,6,apply=True)
        self.assertEqual(d["counts"]["removed"],1)
        self.assertTrue(o.exists())
        self.assertFalse(p.exists())

    def test_real_schema_read_only_queries(self):
        from edzbot.state_v2 import StateV2
        from edzbot.held_reclaim_v20 import tracked,idle
        db=StateV2(self.data/"real.sqlite3")
        try:
            self.assertFalse(tracked(db.conn,"/data/work/x.edz","0"*64,3))
            idle(db.conn)
            self.assertEqual(describe(db),{"held_jobs":0,"held_members":0,
                "ambiguous_publications":0,"held_or_ambiguous_updates":0})
        finally:
            db.close()
