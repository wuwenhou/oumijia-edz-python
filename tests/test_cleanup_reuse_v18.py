"""Offline tests for same-invocation cleanup proof reuse."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from edzbot import cleanup_v2 as module
from edzbot.cleanup_v2 import Cleanup, CleanupHeld
from edzbot.state_v2 import StateV2

DEST=-2001
CHAT=-101


class CleanupReuseV18(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        db=self.db=StateV2(root/"state.sqlite3")
        self.addCleanup(db.close)
        db.add_source(CHAT)
        db.bind_destination(DEST)
        db.conn.execute("INSERT INTO inventory_progress(chat_id,cursor,snapshot,exhausted) VALUES(?,100,100,1)",(DEST,))
        db.complete_inventory(DEST,100,full_scan_verified=True)
        incoming=root/"incoming"
        work=root/"work"
        incoming.mkdir()
        work.mkdir()
        self.c=Cleanup(db,incoming,work,DEST,enabled=True,manifest_reader=lambda p:(p.read_text(),))
        self.parent=incoming/"source.edz"
        self.parent.write_text("P1")
        self.path=work/"P1.edz"
        self.path.write_text("P1")
        sha=hashlib.sha256(b"P1").hexdigest()
        db.scan_batch(CHAT,[(1,self.parent.name,"edz",2)],1)
        job=db.claim_job("download")
        db.finish_job(job["id"],job["token"],str(self.parent))
        db.conn.execute("INSERT INTO download_state(job_id,durable_bytes,final_sha) VALUES(?,?,?)",(job["id"],2,sha))
        db.queue_process(CHAT,1)
        job=db.claim_job("process")
        db.finish_processing(job["id"],job["token"],[("P1",str(self.path),sha)])
        db.conn.execute("INSERT INTO process_plan VALUES(?,?,1)",(job["id"],sha))
        db.conn.execute("INSERT INTO process_members(job_id,ordinal,name,size_bytes,state) VALUES(?,0,'@direct',2,'done')",(job["id"],))
        oid=db.conn.execute("SELECT id FROM outputs WHERE part_key='P1'").fetchone()[0]
        db.conn.execute("INSERT INTO member_parts VALUES(?,0,?,?)",(job["id"],"P1",oid))
        db.conn.execute("INSERT INTO receipts VALUES(?,?,?,'inventory')",(DEST,1,"P1"))
        env=patch.dict(os.environ,{"EDZ_CLEANUP_REUSE_V18":"true"})
        env.start()
        self.addCleanup(env.stop)

    def journal(self):
        row=self.db.conn.execute("SELECT state FROM cleanup_journal WHERE path=?",(str(self.path),)).fetchone()
        return row[0] if row else None

    def test_fresh_intent_reads_once(self):
        with patch.object(module,"sha256_file",wraps=module.sha256_file) as hashed:
            self.assertEqual(self.c.clean(self.path),"cleaned")
            self.assertEqual(hashed.call_count,1)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.parent.exists())
        self.assertEqual(self.journal(),"cleaned")

    def test_disabled_reads_twice(self):
        with patch.dict(os.environ,{"EDZ_CLEANUP_REUSE_V18":"false"}), patch.object(module,"sha256_file",wraps=module.sha256_file) as hashed:
            self.assertEqual(self.c.clean(self.path),"cleaned")
            self.assertEqual(hashed.call_count,2)

    def test_pending_recovery_rehashes(self):
        with patch.object(self.c,"_finish_pending",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.c.clean(self.path)
        self.assertEqual(self.journal(),"pending")
        with patch.object(module,"sha256_file",wraps=module.sha256_file) as hashed:
            self.assertEqual(self.c.recover_pending(),{str(self.path):"cleaned"})
            self.assertEqual(hashed.call_count,1)

    def test_changed_file_after_intent_held(self):
        original=self.c._finish_pending
        def mutate(path,**kwargs):
            path.write_text("P2")
            return original(path,**kwargs)
        with patch.object(self.c,"_finish_pending",side_effect=mutate):
            with self.assertRaises(CleanupHeld):
                self.c.clean(self.path)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.journal(),"pending")
        self.assertEqual(self.c.recover_pending(),{str(self.path):"blocked"})

    def test_receipt_revoked_after_intent_held(self):
        original=self.c._finish_pending
        def revoke(path,**kwargs):
            self.db.conn.execute("DELETE FROM receipts WHERE destination_id=? AND part_key='P1'",(DEST,))
            return original(path,**kwargs)
        with patch.object(self.c,"_finish_pending",side_effect=revoke):
            with self.assertRaises(CleanupHeld):
                self.c.clean(self.path)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.journal(),"pending")

    def test_crash_after_unlink_recovers_durable_intent(self):
        with patch.object(module,"_fsync_dir",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.c.clean(self.path)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.journal(),"pending")
        self.assertEqual(self.c.recover_pending(),{str(self.path):"cleaned"})
        self.assertEqual(self.journal(),"cleaned")

    def test_replaced_inode_after_intent_held(self):
        original=self.c._finish_pending
        def replace(path,**kwargs):
            path.rename(path.with_suffix(".old"))
            path.write_text("P1")
            return original(path,**kwargs)
        with patch.object(self.c,"_finish_pending",side_effect=replace):
            with self.assertRaises(CleanupHeld):
                self.c.clean(self.path)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.journal(),"pending")
        self.assertEqual(self.c.recover_pending(),{str(self.path):"blocked"})
