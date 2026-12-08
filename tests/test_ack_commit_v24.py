"""RC24 tests with synthetic files, SQLite and fake network."""
import asyncio
import hashlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from edzbot.ack_commit_v24 import SendAck, initialize, has_ack_receipt
from edzbot.cleanup_v2 import Cleanup
from edzbot.filename_inventory_v2 import file_key
from edzbot.publisher_v2 import Publisher, set_publish_enabled
from edzbot.publisher_v4 import AckQueue
from edzbot.state_v2 import StateV2
from edzbot.upload_timing_v24 import PersonalGap, parse_gap, AckRatePolicy

DEST=-2001

class Transport:
    def __init__(self):
        self.calls=0
        self.change={}
        self.lost=False
    async def send_prepared(self,*args):
        raise AssertionError("legacy send used")
    async def verify(self,*args):
        raise AssertionError("normal ACK must not verify")
    async def send_ack_prepared(self,dest,prepared,token):
        self.calls+=1
        mid=100+self.calls
        await asyncio.sleep(0)
        if self.lost:
            raise ConnectionError("lost ACK")
        return replace(SendAck(dest,mid,prepared.filename,prepared.size,prepared.caption(token)),**self.change)

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.incoming=self.root/"incoming"
        self.work=self.root/"work"
        self.incoming.mkdir()
        self.work.mkdir()
        self.db=StateV2(self.root/"state.sqlite")
        self.db.bind_destination(DEST)
        self.db.add_source(-101)
        self.db.conn.execute("INSERT INTO filename_inventory VALUES(?,0,1)",(DEST,))
        initialize(self.db)
        self.queue=AckQueue(self.db,max_files=8,max_bytes=10000)
        self.remote=Transport()
        self.pubs=[Publisher(self.db,self.remote,slot=i,account_id=100+i,destination_id=DEST,
            roots=[self.work],max_upload_bytes=1000,manifest_reader=lambda p:(p.read_text(),),
            filename_only=True,ack_queue=self.queue,ack_commit=True) for i in range(1,5)]
        self.db.conn.execute("UPDATE runtime_control SET paused=0")
        set_publish_enabled(self.db,DEST,True)
    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()
    def add(self,mid,key):
        path=self.work/f"{mid}.edz"
        path.write_text(key)
        sha=hashlib.sha256(path.read_bytes()).hexdigest()
        self.db.scan_batch(-101,[(mid,path.name,"edz",path.stat().st_size)],mid)
        self.db._part(key)
        self.db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES(?,?,?,?,?)",(key,-101,mid,str(path),sha))
        oid=self.db.conn.execute("SELECT id FROM outputs WHERE message_id=?",(mid,)).fetchone()[0]
        self.db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,sha))
        return path
    def count(self,table):
        return self.db.conn.execute("SELECT count(*) FROM "+table).fetchone()[0]
    def clean(self,path):
        return Cleanup(self.db,self.incoming,self.work,DEST,enabled=True,
            manifest_reader=lambda p:(p.read_text(),),filename_only=True).clean(path)
    def test_four_parallel_ack_and_cleanup(self):
        paths=[self.add(i,k) for i,k in enumerate(("A","B","C","D"),1)]
        async def run():
            return await asyncio.gather(*(p.run_once() for p in self.pubs))
        self.assertEqual(asyncio.run(run()),["posted_ack"]*4)
        self.assertEqual(self.count("publish_ack_v24"),4)
        self.assertEqual(self.count("upload_proofs"),0)
        self.assertEqual(self.count("publisher_v4_confirmed"),0)
        self.assertEqual(self.count("publisher_v4_queue"),0)
        for path in paths:
            self.assertTrue(path.exists())
            self.assertEqual(self.clean(path),"cleaned")
            self.assertFalse(path.exists())
        self.assertIsNone(self.db.conn.execute("PRAGMA foreign_key_check").fetchone())
    def test_duplicate_name(self):
        self.add(1,"A")
        self.add(2,"a")
        self.assertEqual(asyncio.run(self.pubs[0].run_once()),"posted_ack")
        self.assertIsNone(asyncio.run(self.pubs[1].run_once()))
        self.assertEqual(self.remote.calls,1)
    def test_invalid_ack_retains_file(self):
        p=self.add(1,"A")
        self.remote.change={"caption":"wrong"}
        self.assertEqual(asyncio.run(self.pubs[0].run_once()),"ambiguous")
        self.assertEqual(self.count("publish_ack_v24"),0)
        self.assertEqual(self.remote.calls,1)
        self.assertFalse(has_ack_receipt(self.db,DEST,file_key("A.edz")))
        self.assertIsNone(asyncio.run(self.pubs[1].run_once()))
        self.assertTrue(p.exists())
    def test_lost_ack_does_not_resend(self):
        p=self.add(1,"A")
        self.remote.lost=True
        self.assertEqual(asyncio.run(self.pubs[0].run_once()),"ambiguous")
        self.db.recover_exclusive()
        self.assertIsNone(asyncio.run(self.pubs[1].run_once()))
        self.assertTrue(p.exists())
        self.assertEqual(self.remote.calls,1)
    def test_failed_commit_rollback(self):
        p=self.add(1,"A")
        self.db.conn.execute("""CREATE TRIGGER reject_ack BEFORE INSERT ON publish_ack_v24
            BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
        self.assertEqual(asyncio.run(self.pubs[0].run_once()),"ambiguous")
        self.assertEqual(self.count("publish_ack_v24"),0)
        self.assertEqual(self.count("receipts"),0)
        self.assertEqual(self.remote.calls,1)
        self.assertTrue(p.exists())
    def test_gap_zero_and_persistence(self):
        now=[10.0]
        waits=[]
        async def sleep(s):
            waits.append(s)
            now[0]+=s
        gap=PersonalGap(self.db,0.5,clock=lambda:now[0],sleep=sleep)
        async def work(): return "posted_ack"
        async def run():
            await gap.run(1,work)
            await gap.run(2,work)
            self.assertEqual(waits,[])
            await gap.run(1,work)
            self.assertAlmostEqual(sum(waits),0.5)
            gap.command(["0"])
            n=len(waits)
            await gap.run(1,work)
            self.assertEqual(len(waits),n)
        asyncio.run(run())
        self.assertEqual(PersonalGap(self.db,0.5).interval,0)
        for bad in ("nan","inf","-1","abc"):
            with self.assertRaises(ValueError):
                parse_gap(bad)
    def test_no_adaptive_ramp(self):
        rate=AckRatePolicy(self.db,default=12,minimum=3)
        with self.assertRaises(ValueError): rate.command(["max"])
        self.assertIsNone(rate.tick(self.queue))
        self.assertEqual(rate.interval,12)
