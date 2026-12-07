import asyncio
import hashlib
import tempfile
import time
import unittest
from pathlib import Path

from edzbot.publisher_v2 import Publisher, RemoteReceipt, NoSendRetry, publication_in_flight, set_publish_enabled
from edzbot.publisher_v4 import AckQueue, VerificationWorker, PublisherLane, RecoveryWorker
from edzbot.state_v2 import StateV2
from edzbot.filename_inventory_v2 import record_name
from edzbot.telegram_publish_transport_v2 import SendPacer

DEST=-2001
class Fake:
    def __init__(self):
        self.sent={}
        self.calls=0
        self.fail=False
        self.bad=False
        self.unsent=False
        self.verify_flood=False
        self.verify_calls=0
    async def send(self,dest,path,token):
        if self.unsent:
            class FloodWaitError(Exception):
                seconds=60
            raise NoSendRetry(FloodWaitError())
        self.calls+=1
        mid=100+self.calls
        b=path.read_bytes()
        key=b.decode()
        self.sent[mid]=RemoteReceipt(dest,mid,key,hashlib.sha256(b).hexdigest(),len(b),key+".edz",token)
        if self.fail:
            raise ConnectionError("lost ACK")
        return mid
    async def verify(self,dest,mid):
        self.verify_calls+=1
        if self.verify_flood:
            class FloodPremiumWaitError(Exception):
                seconds=15
            raise FloodPremiumWaitError()
        x=self.sent[mid]
        if self.bad:
            return RemoteReceipt(dest,mid,x.part_key,"0"*64,x.size_bytes,x.filename,x.request_token)
        return x
    async def find(self,dest,token):
        return next((mid for mid,r in self.sent.items() if r.request_token==token),None)

class V4(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.db=StateV2(self.root/"db.sqlite")
        self.db.bind_destination(DEST)
        self.db.add_source(-101)
        self.db.conn.execute("INSERT INTO filename_inventory VALUES(?,0,1)",(DEST,))
        self.remote=Fake()
        self.now=[1000.0]
        self.q=AckQueue(self.db,max_files=2,max_bytes=20,clock=lambda:self.now[0])
        self.pubs=[Publisher(self.db,self.remote,slot=i,account_id=100+i,destination_id=DEST,
                   roots=[self.root],max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),),
                   filename_only=True,ack_queue=self.q,clock=lambda:self.now[0]) for i in range(1,5)]
        self.db.conn.execute("UPDATE runtime_control SET paused=0")
        set_publish_enabled(self.db,DEST,True)
        self.v=VerificationWorker(self.q,self.pubs)
    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()
    def add(self,mid,key):
        path=self.root/f"{mid}.edz"
        path.write_text(key)
        sha=hashlib.sha256(path.read_bytes()).hexdigest()
        self.db.scan_batch(-101,[(mid,path.name,"edz",path.stat().st_size)],mid)
        self.db._part(key)
        self.db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES(?,?,?,?,?)",(key,-101,mid,str(path),sha))
        oid=self.db.conn.execute("SELECT id FROM outputs WHERE message_id=?",(mid,)).fetchone()[0]
        self.db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,sha))
    def run_async(self,coro):
        return asyncio.run(coro)
    def test_ack_handoff_slot_released_bound_and_proof(self):
        for i,key in enumerate(("A","B","C"),1): self.add(i,key)
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"awaiting_verification")
        self.assertFalse(publication_in_flight(self.db))
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],0)
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"awaiting_verification")
        self.assertIsNone(self.pubs[1].claim())
        self.assertEqual(self.q.stats()["v4_ack_pending"],2)
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],1)
        self.assertEqual(self.run_async(self.pubs[1].run_once()),"awaiting_verification")
        self.assertEqual(self.remote.calls,3)
        self.assertIsNone(self.db.conn.execute("PRAGMA foreign_key_check").fetchone())
    def test_restart_and_inventory_observation_no_duplicate(self):
        self.add(1,"A")
        self.add(2,"a")
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"awaiting_verification")
        self.db.recover_exclusive()
        record_name(self.db,DEST,101,"A.edz")
        self.assertIsNone(self.pubs[1].claim())
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertEqual(self.remote.calls,1)
        self.assertEqual(self.q.stats()["v4_reserved"],0)
    def test_bad_proof_keeps_file_and_backoff(self):
        self.add(1,"A")
        self.run_async(self.pubs[0].run_once())
        self.remote.bad=True
        self.assertEqual(self.run_async(self.v.run_once()),"ambiguous")
        self.assertEqual(self.q.stats()["v4_reserved"],1)
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],0)
        self.assertIsNone(self.run_async(self.v.run_once()))
        self.now[0]+=61
        self.remote.bad=False
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertEqual(self.remote.calls,1)
    def test_lost_ack_reconcile_without_resend(self):
        self.add(1,"A")
        self.remote.fail=True
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"ambiguous")
        self.assertEqual(self.q.stats()["v4_reserved"],1)
        self.assertIsNone(self.q.due())
        token=self.db.conn.execute("SELECT token FROM publish").fetchone()[0]
        self.assertEqual(self.run_async(self.pubs[0].reconcile(token)),"posted")
        self.assertEqual(self.q.stats()["v4_reserved"],0)
        self.assertEqual(self.remote.calls,1)
    def test_proven_unsent_releases_reservation(self):
        self.add(1,"A")
        self.remote.unsent=True
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"deferred_before_send")
        self.assertEqual(self.q.stats()["v4_reserved"],0)
        self.assertIsNone(self.pubs[1].claim())
    def test_byte_capacity(self):
        self.add(1,"A"*15)
        self.add(2,"B"*15)
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"awaiting_verification")
        self.assertEqual(self.run_async(self.pubs[1].run_once()),"backpressure")
        self.assertEqual(self.remote.calls,1)
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertEqual(self.run_async(self.pubs[1].run_once()),"awaiting_verification")
    def test_proof_flood_blocks_other_tokens_and_survives_restart(self):
        self.add(1,"A")
        self.add(2,"B")
        self.add(3,"C")
        self.run_async(self.pubs[0].run_once())
        self.run_async(self.pubs[1].run_once())
        self.remote.verify_flood=True
        self.assertEqual(self.run_async(self.v.run_once()),"ambiguous")
        self.assertEqual(self.remote.verify_calls,1)
        self.assertEqual(self.q.proof_delay(),300)
        self.assertEqual(self.db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()[0],1015)
        self.now[0]+=16
        restarted=AckQueue(self.db,max_files=3,max_bytes=20,clock=lambda:self.now[0])
        self.assertFalse(restarted.can_claim())
        self.assertIsNone(self.run_async(self.v.run_once()))
        self.assertEqual(self.remote.verify_calls,1)
        self.assertEqual(self.q.stats()["v4_reserved"],2)
        self.now[0]+=285
        self.remote.verify_flood=False
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertEqual(self.remote.calls,2)
        self.assertEqual(self.q.stats()["v4_reserved"],0)
    def test_unknown_reservations_are_recovery_candidates(self):
        self.add(1,"A")
        self.remote.fail=True
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"ambiguous")
        row=self.q.due_unknown()
        self.assertIsNotNone(row)
        self.assertEqual(self.run_async(self.pubs[0].reconcile(row["token"])),"posted")
        self.assertEqual(self.remote.calls,1)
    def test_buffered_send_during_local_proof_hold_but_not_server_wait(self):
        self.add(1,"A")
        self.add(2,"B")
        self.add(3,"C")
        self.q.buffered=True
        self.run_async(self.pubs[0].run_once())
        self.remote.verify_flood=True
        self.assertEqual(self.run_async(self.v.run_once()),"ambiguous")
        self.assertIsNone(self.pubs[1].claim())
        self.now[0]+=16
        self.assertGreater(self.q.proof_delay(),0)
        self.assertEqual(self.run_async(self.pubs[1].run_once()),"awaiting_verification")
        self.assertIsNone(self.pubs[2].claim())
        self.assertEqual(self.remote.calls,2)
        self.assertEqual(self.q.stats()["v7_ack_last_hour"],2)
        self.assertEqual(self.q.stats()["v4_verified_last_hour"],0)
        self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],0)
        self.assertIsNone(self.run_async(self.v.run_once()))
        self.assertEqual(self.remote.verify_calls,1)
        self.now[0]+=285
        self.remote.verify_flood=False
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertEqual(self.q.stats()["v7_ack_last_hour"],2)
    def test_buffered_pacer_preserves_global_wait_and_operator_pause(self):
        from edzbot.source_scanner import ScanCooldown
        pacer=SendPacer(self.db,12,destination=DEST,buffered=True)
        self.db.conn.execute("INSERT INTO scanner_control VALUES('v5_proof_until',?)",(time.time()+3600,))
        pacer.check()
        self.db.conn.execute("INSERT INTO scanner_control VALUES('flood_until',?)",(time.time()+60,))
        with self.assertRaises(ScanCooldown): pacer.check()
        self.db.conn.execute("UPDATE scanner_control SET value=0 WHERE key='flood_until'")
        self.db.conn.execute("UPDATE runtime_control SET paused=1")
        with self.assertRaises(ScanCooldown): pacer.check()
    def test_shared_gate_respects_pause_and_deadline(self):
        from edzbot.source_scanner import ScanCooldown
        pacer=SendPacer(self.db,12,destination=DEST)
        self.db.conn.execute("UPDATE runtime_control SET paused=1")
        with self.assertRaises(ScanCooldown):
            self.run_async(pacer.wait())
        self.db.conn.execute("UPDATE runtime_control SET paused=0")
        self.db.conn.execute("INSERT INTO scanner_control VALUES('flood_until',?)",(time.time()+60,))
        with self.assertRaises(ScanCooldown):
            self.run_async(pacer.wait())
        with self.assertRaises(ValueError):
            SendPacer(self.db,0)

    def test_dispatcher_owns_distinct_durable_queues(self):
        from edzbot.publisher_v4 import Dispatcher
        self.q.dispatcher=True
        self.q.max_files=64
        self.q.max_bytes=1000
        for i,key in enumerate(("A","a","B","C","D","E","F","G","H"),1):
            self.add(i,key)
        dispatch=Dispatcher(self.q,self.pubs,depth=2)
        self.assertEqual(dispatch.fill(),8)
        self.assertEqual(self.q.stats()["v10_waiting_by_slot"],{"1":2,"2":2,"3":2,"4":2})
        self.assertEqual(dispatch.fill(),0)
        self.db.recover_exclusive()
        ids={r[0]:r[1] for r in self.db.conn.execute("SELECT output_id,slot FROM publisher_v10_dispatch")}
        for pub in self.pubs:
            row=pub.claim()
            self.assertEqual(ids[row["id"]],pub.slot)
            self.assertEqual(self.run_async(pub.execute(row)),"awaiting_verification")
        self.assertEqual(self.q.stats()["v10_waiting_by_slot"],{"1":1,"2":1,"3":1,"4":1})
        self.assertEqual(self.remote.calls,4)
        self.assertEqual(self.q.stats()["v4_ack_pending"],4)
        self.assertIsNone(self.db.conn.execute("PRAGMA foreign_key_check").fetchone())

    def test_dispatcher_revalidates_inventory_and_pause(self):
        from edzbot.publisher_v4 import Dispatcher
        self.q.dispatcher=True
        self.add(1,"A")
        self.add(2,"B")
        dispatch=Dispatcher(self.q,self.pubs,depth=1)
        self.assertEqual(dispatch.fill(),2)
        record_name(self.db,DEST,999,"A.edz")
        self.assertIsNone(self.pubs[0].claim())
        self.db.conn.execute("UPDATE runtime_control SET paused=1")
        self.assertEqual(dispatch.fill(),0)
        self.assertIsNone(self.pubs[1].claim())
        self.db.conn.execute("UPDATE runtime_control SET paused=0")
        dispatch.fill()
        self.assertEqual(self.q.stats()["v10_waiting_by_slot"]["1"],0)
        self.assertEqual(self.run_async(self.pubs[1].run_once()),"awaiting_verification")
        self.assertEqual(self.remote.calls,1)


    def test_lane_owns_only_its_slot_and_cleans_after_commit(self):
        self.add(1,"A")
        self.add(2,"B")
        cleaned=[]
        async def clean(slot,path):
            self.assertEqual(self.db.conn.execute("""SELECT count(*) FROM publish p
                JOIN publish_attempts a USING(token) JOIN outputs o ON o.id=p.output_id
                WHERE p.state='posted' AND a.stage='posted' AND a.slot=? AND o.path=?""",
                (slot,path)).fetchone()[0],1)
            cleaned.append((slot,Path(path).name))
        async def scenario():
            self.assertEqual(await self.pubs[0].run_once(),"awaiting_verification")
            self.assertEqual(await self.pubs[1].run_once(),"awaiting_verification")
            lock=asyncio.Lock()
            lane1=PublisherLane(self.q,self.pubs[0],lock,clean)
            lane2=PublisherLane(self.q,self.pubs[1],lock,clean)
            self.assertIsNone(await PublisherLane(self.q,self.pubs[2],lock,clean).run_once())
            self.assertEqual(await lane2.run_once(),"posted")
            self.assertEqual(self.q.due()["slot"],1)
            self.assertEqual(await lane1.run_once(),"posted")
            self.assertEqual(cleaned,[(2,"2.edz"),(1,"1.edz")])
            self.assertIsNone(await lane1.run_once())
        self.run_async(scenario())

    def test_lane_unknown_ack_recovery_never_resends_or_cleans_without_proof(self):
        self.add(1,"A")
        self.remote.fail=True
        cleaned=[]
        async def clean(slot,path):
            cleaned.append(slot)
        async def scenario():
            self.assertEqual(await self.pubs[0].run_once(),"ambiguous")
            lock=asyncio.Lock()
            lane=PublisherLane(self.q,self.pubs[0],lock,clean)
            self.assertIsNone(await PublisherLane(self.q,self.pubs[1],lock,clean).run_once())
            self.remote.bad=True
            self.assertEqual(await lane.run_once(),"ambiguous")
            self.assertEqual(cleaned,[])
            self.assertIsNone(await lane.run_once())
            self.now[0]+=61
            self.remote.bad=False
            self.assertEqual(await lane.run_once(),"posted")
            self.assertEqual(cleaned,[1])
            self.assertEqual(self.remote.calls,1)
        self.run_async(scenario())

    def test_lane_cleanup_does_not_hold_shared_reader_lock(self):
        self.add(1,"A")
        self.add(2,"B")
        async def scenario():
            await self.pubs[0].run_once()
            await self.pubs[1].run_once()
            lock=asyncio.Lock()
            entered,release=asyncio.Event(),asyncio.Event()
            async def slow_cleanup(slot,path):
                self.assertFalse(lock.locked())
                entered.set()
                await release.wait()
            async def fast_cleanup(slot,path):
                self.assertEqual(slot,2)
            task=asyncio.create_task(PublisherLane(self.q,self.pubs[0],lock,slow_cleanup).run_once())
            try:
                await asyncio.wait_for(entered.wait(),2)
                self.assertEqual(await asyncio.wait_for(PublisherLane(self.q,self.pubs[1],lock,fast_cleanup).run_once(),2),"posted")
            finally:
                release.set()
                await task
        self.run_async(scenario())

    def test_v14_batch_receipts_commit_before_cleanup_and_no_reverify(self):
        from edzbot.receipt_writer_v14 import ReceiptWriter
        self.add(1,"A")
        self.add(2,"B")
        cleaned=[]
        def notify(slot,path):
            self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],2)
            cleaned.append(slot)
        async def no_cleanup(slot,path):
            self.fail("lane must not clean buffered receipt")
        async def scenario():
            await self.pubs[0].run_once()
            await self.pubs[1].run_once()
            writer=ReceiptWriter(self.db,self.pubs,self.root/"spool",notify,flush_seconds=0)
            lock=asyncio.Lock()
            lanes=[PublisherLane(self.q,p,lock,no_cleanup,writer=writer) for p in self.pubs]
            self.assertEqual(await lanes[0].run_once(),"buffered")
            self.assertEqual(await lanes[1].run_once(),"buffered")
            self.assertIsNone(await lanes[0].run_once())
            self.assertEqual(self.remote.verify_calls,2)
            self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],0)
            self.assertEqual(cleaned,[])
            self.assertEqual(self.q.stats()["v4_reserved"],2)
            self.assertEqual(await writer.run_once(),2)
            self.assertEqual(cleaned,[1,2])
            self.assertEqual(self.q.stats()["v4_reserved"],0)
            self.assertEqual(list((self.root/"spool").glob("*.json")),[])
        self.run_async(scenario())

    def test_v14_durable_replay_and_crash_after_commit(self):
        from edzbot.receipt_writer_v14 import ReceiptWriter
        self.add(1,"A")
        notified=[]
        async def no_cleanup(slot,path): self.fail("premature cleanup")
        def notify(slot,path): notified.append(slot)
        async def scenario():
            await self.pubs[0].run_once()
            root=self.root/"spool"
            writer=ReceiptWriter(self.db,self.pubs,root,notify,flush_seconds=0)
            lane=PublisherLane(self.q,self.pubs[0],asyncio.Lock(),no_cleanup,writer=writer)
            self.assertEqual(await lane.run_once(),"buffered")
            # Simulated process restart before SQLite commit.
            replay=ReceiptWriter(self.db,self.pubs,root,notify,flush_seconds=0)
            self.assertEqual(len(replay.tokens()),1)
            self.assertEqual(len(replay.flush()),1)
            self.assertEqual(notified,[])
            # Simulated crash after COMMIT and before journal unlink.
            again=ReceiptWriter(self.db,self.pubs,root,notify,flush_seconds=0)
            self.assertEqual(await again.run_once(),1)
            self.assertEqual(notified,[1])
            self.assertEqual(self.remote.calls,1)
            self.assertEqual(self.remote.verify_calls,1)
            self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],1)
        self.run_async(scenario())

    def test_v14_batch_rollback_keeps_spool_and_blocks_cleanup(self):
        from unittest.mock import patch
        from edzbot.receipt_writer_v14 import ReceiptWriter
        import sqlite3
        self.add(1,"A")
        self.add(2,"B")
        notified=[]
        async def no_cleanup(slot,path): self.fail("premature cleanup")
        async def scenario():
            await self.pubs[0].run_once()
            await self.pubs[1].run_once()
            root=self.root/"spool"
            writer=ReceiptWriter(self.db,self.pubs,root,lambda slot,path:notified.append(slot),flush_seconds=0)
            lock=asyncio.Lock()
            for p in self.pubs[:2]:
                self.assertEqual(await PublisherLane(self.q,p,lock,no_cleanup,writer=writer).run_once(),"buffered")
            with patch.object(self.pubs[1],"_confirm_tx",side_effect=sqlite3.OperationalError("test commit failure")):
                with self.assertRaises(sqlite3.OperationalError):
                    await writer.run_once()
            self.assertEqual(notified,[])
            self.assertEqual(len(list(root.glob("*.json"))),2)
            self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],0)
            self.assertEqual(self.q.stats()["v4_reserved"],2)
            self.assertEqual(await writer.run_once(),2)
            self.assertEqual(notified,[1,2])
        self.run_async(scenario())

    def test_v15_fresh_ack_has_global_priority_and_recovery_preserves_capacity(self):
        self.q.recovery=True
        self.add(1,"A")
        self.add(2,"B")
        cleaned=[]
        async def clean(slot,path): cleaned.append(slot)
        async def scenario():
            self.remote.fail=True
            self.assertEqual(await self.pubs[0].run_once(),"ambiguous")
            self.remote.fail=False
            self.assertEqual(await self.pubs[1].run_once(),"awaiting_verification")
            lock=asyncio.Lock()
            lane=PublisherLane(self.q,self.pubs[0],lock,clean)
            recovery=RecoveryWorker(self.q,self.pubs,lock,clean)
            self.assertEqual(self.q.recovery_stats()["v15_recovery_reserved"],1)
            self.assertEqual(self.q.recovery_stats()["v15_normal_ack"],1)
            self.assertIsNone(self.pubs[2].claim())
            self.assertIsNone(await lane.run_once())
            self.assertIsNone(await recovery.run_once())
            self.assertEqual(await PublisherLane(self.q,self.pubs[1],lock,clean).run_once(),"posted")
            self.assertEqual(await recovery.run_once(),"posted")
            self.assertEqual(cleaned,[2,1])
            self.assertEqual(self.remote.calls,2)
        self.run_async(scenario())

    def test_v15_legacy_recovery_backoff_and_negative_lookup(self):
        from unittest.mock import AsyncMock
        self.q.recovery=True
        self.add(1,"A")
        self.add(2,"B")
        cleaned=[]
        async def clean(slot,path): cleaned.append(slot)
        async def scenario():
            self.remote.fail=True
            await self.pubs[0].run_once()
            # Synthetic legacy record, not a production removal.
            self.db.conn.execute("DELETE FROM publisher_v4_queue")
            await self.pubs[1].run_once()
            self.remote.find=AsyncMock(return_value=None)
            lock=asyncio.Lock()
            recovery=RecoveryWorker(self.q,self.pubs,lock,clean)
            self.assertEqual(self.q.recovery_stats()["v15_recovery_legacy"],1)
            self.assertEqual(await recovery.run_once(),"ambiguous")
            self.assertEqual(self.remote.find.await_count,1)
            self.assertEqual(cleaned,[])
            self.assertIsNone(await RecoveryWorker(self.q,self.pubs,lock,clean).run_once())
            self.now[0]+=301
            self.db.conn.execute("INSERT INTO scanner_control VALUES('flood_until',?)",(self.now[0]+30,))
            self.assertIsNone(await recovery.run_once())
            self.now[0]+=31
            self.assertEqual(await recovery.run_once(),"ambiguous")
            self.assertEqual(self.remote.find.await_count,2)
            self.assertEqual(self.remote.calls,2)
            self.assertEqual(self.q.recovery_stats()["v15_recovery_legacy"],1)
            self.assertEqual(self.q._usage()[0],1)
        self.run_async(scenario())

    def test_v15_failed_hash_never_cleans_and_respects_proof_delay(self):
        self.q.recovery=True
        self.add(1,"A")
        cleaned=[]
        async def clean(slot,path): cleaned.append(slot)
        async def scenario():
            await self.pubs[0].run_once()
            self.remote.bad=True
            lock=asyncio.Lock()
            lane=PublisherLane(self.q,self.pubs[0],lock,clean)
            recovery=RecoveryWorker(self.q,self.pubs,lock,clean)
            self.assertEqual(await lane.run_once(),"ambiguous")
            self.assertEqual(self.q.recovery_stats()["v15_normal_ack"],0)
            self.assertEqual(self.q.recovery_stats()["v15_recovery_reserved"],1)
            self.assertIsNone(await recovery.run_once())
            self.now[0]+=61
            self.db.conn.execute("INSERT INTO scanner_control VALUES('v5_proof_until',?)",(self.now[0]+10,))
            self.assertIsNone(await recovery.run_once())
            self.now[0]+=11
            self.assertEqual(await recovery.run_once(),"ambiguous")
            self.assertEqual(cleaned,[])
            self.assertEqual(self.q._usage()[0],1)
            self.assertEqual(self.db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0],0)
            self.assertEqual(self.remote.calls,1)
        self.run_async(scenario())

    def test_v16_proof_hold_stops_new_claims_without_changing_capacity(self):
        self.q.flow_control=True
        self.q.buffered=True
        self.add(1,"A")
        self.add(2,"B")
        self.db.conn.execute("INSERT INTO scanner_control VALUES('v5_proof_until',?)",(self.now[0]+30,))
        self.assertTrue(self.q.send_held())
        self.assertTrue(self.q.reader_held())
        self.assertIsNone(self.pubs[0].claim())
        self.assertEqual(self.q._usage(),(0,0))
        self.now[0]+=31
        self.assertFalse(self.q.send_held())
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"awaiting_verification")

    def test_v16_pressure_hysteresis_and_recovery_fairness(self):
        self.q.flow_control=True
        self.q.recovery=True
        self.q.max_files=4
        for i,key in enumerate(("A","B","C","D"),1): self.add(i,key)
        cleaned=[]
        async def clean(slot,path): cleaned.append(slot)
        async def scenario():
            self.remote.fail=True
            await self.pubs[0].run_once()
            self.remote.fail=False
            await self.pubs[1].run_once()
            await self.pubs[2].run_once()
            self.assertTrue(self.q.send_held())
            self.assertIsNone(self.pubs[3].claim())
            lock=asyncio.Lock()
            recovery=RecoveryWorker(self.q,self.pubs,lock,clean)
            self.assertEqual(await recovery.run_once(),"posted")
            self.assertEqual(cleaned,[1])
            self.assertIsNone(await recovery.run_once())
            self.assertFalse(self.q.send_held())
            self.assertEqual(await self.pubs[3].run_once(),"awaiting_verification")
            self.assertTrue(self.q.pressure())
            self.assertEqual(self.q.max_files,4)
            self.assertEqual(self.remote.calls,4)
        self.run_async(scenario())

    def test_v16_pressure_byte_limit_hysteresis(self):
        self.q.flow_control=True
        self.q.max_files=8
        self.q.max_bytes=20
        self.add(1,"A"*15)
        self.add(2,"B")
        self.assertEqual(self.run_async(self.pubs[0].run_once()),"awaiting_verification")
        self.assertTrue(self.q.reader_held())
        self.assertIsNone(self.pubs[1].claim())
        self.assertEqual(self.run_async(self.v.run_once()),"posted")
        self.assertFalse(self.q.reader_held())

    def test_v17_weighted_global_scheduler_and_large_turn(self):
        self.q.recovery=True
        self.q.sliced=True
        self.q.max_files=8
        for i,key in enumerate(("A","B","C","D"),1):
            self.add(i,key)
        async def scenario():
            for p in self.pubs:
                await p.run_once()
            sizes={1:11*1024**2,2:100,3:2*1024**2,4:200}
            for slot,size in sizes.items():
                self.db.conn.execute("""UPDATE publisher_v4_queue SET size_bytes=?
                    WHERE token IN (SELECT token FROM publish_attempts WHERE slot=?)""",(size,slot))
            chosen=[]
            consumed=[]
            for _ in range(4):
                row,next_turn=self.q.scheduled_due(consumed)
                chosen.append(row["slot"])
                consumed.append(row["token"])
                self.q.schedule_turn=next_turn
            self.assertEqual(set(chosen[:2]),{2,4})
            self.assertEqual(chosen[2:], [3,1])
            # Fresh small ACKs are not required for the large band to run.
            self.assertEqual(self.q.stats()["v17_ack_large"],1)
        self.run_async(scenario())

    def test_v17_partial_proof_keeps_claim_and_does_not_defer_as_failure(self):
        from edzbot.publisher_v2 import ProofSliceYield
        from unittest.mock import AsyncMock
        self.q.recovery=True
        self.q.sliced=True
        self.add(1,"A")
        cleaned=[]
        async def clean(slot,path): cleaned.append(slot)
        async def scenario():
            p=self.pubs[0]
            await p.run_once()
            # Exercise reconcile dispatch with the large-file path size.
            orig=p._local
            p._local=lambda row:(orig(row)[0],11*1024**2)
            self.remote.verify_local_slice=AsyncMock(side_effect=ProofSliceYield())
            token=self.db.conn.execute("SELECT token FROM publish").fetchone()[0]
            self.db.conn.execute("UPDATE publisher_v4_queue SET size_bytes=? WHERE token=?",(11*1024**2,token))
            lane=PublisherLane(self.q,p,asyncio.Lock(),clean)
            self.assertEqual(await lane.run_once(),"proof_yield")
            row=self.db.conn.execute("SELECT failures,next_verify_at FROM publisher_v4_queue").fetchone()
            self.assertEqual(row[0],0)
            self.assertGreater(row[1],self.now[0])
            self.assertEqual(p._get(token)["stage"],"ambiguous")
            self.assertEqual(self.q.proof_delay(),0)
            self.assertEqual(cleaned,[])
            self.assertEqual(self.remote.calls,1)
            self.assertIsNone(await lane.run_once())
            self.now[0]+=1
            self.assertEqual(await lane.run_once(),"proof_yield")
            self.assertEqual(self.remote.verify_local_slice.await_count,2)
        self.run_async(scenario())
