import asyncio
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from edzbot.state_v2 import StateV2
from edzbot.prepared_v4 import Prepared, SourceMedia, identity, source_media
from edzbot.rate_v4 import RatePolicy
from edzbot.telegram_publish_transport_v2 import TelegramPublisherTransport
from edzbot.publisher_v2 import PublishHeld

class Gate:
    def check(self): pass
    async def wait(self,validate=None):
        if validate is not None: await asyncio.to_thread(validate)

class Bot:
    def __init__(self):
        self.uploads=0
        self.posts=0
        self.protected=False
        self.fail=False
        self.access=True
        self.msg=NS(chat_id=-101,id=1,document=NS(id=123,size=1),file=NS(name="A.edz"),media=object(),noforwards=False)
    async def get_entity(self,chat):
        if not self.access: raise ValueError("not accessible")
        return NS(noforwards=self.protected)
    async def get_messages(self,entity,ids): return self.msg
    async def upload_file(self,path):
        self.uploads+=1
        return object()
    async def send_file(self,peer,media,**kwargs):
        self.posts+=1
        if self.fail: raise ConnectionError("ACK lost")
        return NS(id=100,chat_id=-2001,document=NS(size=1),file=NS(name="A.edz"))

class Features(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.path=self.root/"A.edz"
        self.path.write_bytes(b"A")
        self.sha=hashlib.sha256(b"A").hexdigest()
        self.prepared=Prepared(self.path,"A",self.sha,identity(self.path),SourceMedia(-101,1,123,"A.edz",1))
        self.bot=Bot()
        self.adapter=TelegramPublisherTransport(self.bot,None,None,-2001,Gate(),fast_path=True)
    def tearDown(self): self.tmp.cleanup()
    def send(self):
        with patch("edzbot.telegram_publish_transport_v2.utils.get_peer_id",return_value=-101):
            return asyncio.run(self.adapter.send_prepared(-2001,self.prepared,"a"*32))
    def test_reuse(self):
        self.assertEqual(self.send(),100)
        self.assertEqual((self.bot.uploads,self.bot.posts),(0,1))
    def test_no_bot_access_normal_upload(self):
        self.bot.access=False
        self.assertEqual(self.send(),100)
        self.assertEqual((self.bot.uploads,self.bot.posts),(1,1))
    def test_protected_never_upload(self):
        self.bot.protected=True
        with self.assertRaises(PublishHeld): self.send()
        self.assertEqual((self.bot.uploads,self.bot.posts),(0,0))
    def test_protected_message_never_upload(self):
        self.bot.msg.noforwards=True
        with self.assertRaises(PublishHeld): self.send()
        self.assertEqual((self.bot.uploads,self.bot.posts),(0,0))
    def test_changed_document_normal_upload(self):
        self.bot.msg.document.id=456
        self.assertEqual(self.send(),100)
        self.assertEqual((self.bot.uploads,self.bot.posts),(1,1))
    def test_lost_ack_does_not_fallback(self):
        self.bot.fail=True
        with self.assertRaises(ConnectionError): self.send()
        self.assertEqual((self.bot.uploads,self.bot.posts),(0,1))
    def test_prepared_changed_rejected(self):
        self.path.write_bytes(b"B")
        # Reproduce unchanged stat metadata regardless of filesystem clock.
        with patch("edzbot.prepared_v4.identity",return_value=self.prepared.fingerprint):
            with self.assertRaises(ValueError): self.send()
        self.assertEqual((self.bot.uploads,self.bot.posts),(0,0))
    def test_same_size_change_during_preupload_rejected(self):
        self.bot.access=False
        async def upload(path):
            self.bot.uploads+=1
            self.path.write_bytes(b"B")
            return object()
        self.bot.upload_file=upload
        with patch("edzbot.prepared_v4.identity",return_value=self.prepared.fingerprint):
            with self.assertRaises(ValueError): self.send()
        self.assertEqual((self.bot.uploads,self.bot.posts),(1,0))
    def test_bot_api_same_size_change_rejected(self):
        from edzbot.bot_api_runtime_v2 import BotAPIPublisher
        from unittest.mock import Mock
        api=Mock()
        adapter=BotAPIPublisher(api,None,-2001,Gate())
        self.path.write_bytes(b"B")
        with patch("edzbot.prepared_v4.identity",return_value=self.prepared.fingerprint):
            with self.assertRaises(ValueError):
                asyncio.run(adapter.send_prepared(-2001,self.prepared,"a"*32))
        api.document.assert_not_called()
    def test_source_evidence(self):
        db=StateV2(self.root/"state.sqlite")
        try:
            db.add_source(-101)
            db.scan_batch(-101,[(1,"A.edz","edz",1)],1)
            db._part("A")
            db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES('A',-101,1,?,?)",(str(self.path),self.sha))
            oid=db.conn.execute("SELECT id FROM outputs").fetchone()[0]
            db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,self.sha))
            jid=db.conn.execute("SELECT id FROM jobs").fetchone()[0]
            db.conn.execute("UPDATE jobs SET state='done',path=? WHERE id=?",(str(self.path),jid))
            db.conn.execute("INSERT INTO download_state(job_id,document_id,durable_bytes,final_sha) VALUES(?,123,1,?)",(jid,self.sha))
            row={"output_id":oid,"part_key":"A","sha256":self.sha}
            self.assertEqual(source_media(db,row,self.path,1),self.prepared.source)
            db.conn.execute("UPDATE output_validation SET generated=1")
            self.assertIsNone(source_media(db,row,self.path,1))
            db.conn.execute("UPDATE output_validation SET generated=0")
            db.conn.execute("UPDATE source_files SET kind='7z'")
            self.assertIsNone(source_media(db,row,self.path,1))
        finally: db.close()
    def test_plain_sqlite_backup_and_v2_rollback(self):
        import sqlite3
        from edzbot.publisher_v4 import AckQueue
        from edzbot.filename_inventory_v2 import publication_name_key
        path=self.root/"state.sqlite"
        db=StateV2(path)
        db.add_source(-101)
        db.scan_batch(-101,[(1,"A.edz","edz",1)],1)
        db._part("A")
        db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES('A',-101,1,?,?)",(str(self.path),self.sha))
        AckQueue(db)
        db.close()
        with sqlite3.connect(path) as raw,sqlite3.connect(self.root/"backup.sqlite") as backup:
            raw.backup(backup)
            self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertIsNone(backup.execute("PRAGMA foreign_key_check").fetchone())
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0],16)
        # V2's registered UDF and normal writes work with V4's additive index.
        db=StateV2(path)
        try:
            db._part("B")
            db.conn.execute("UPDATE outputs SET part_key='B'")
            self.assertEqual(db.conn.execute("SELECT name_key FROM publisher_v4_names").fetchone()[0],publication_name_key("B",self.path))
        finally: db.close()
    def test_rate_restart_and_cooldown(self):
        db=StateV2(self.root/"state.sqlite")
        try:
            now=[1000.]
            rate=RatePolicy(db,minimum=3,clock=lambda:now[0])
            rate.command(["6"])
            db.conn.execute("INSERT INTO scanner_control VALUES('flood_until',1100)")
            self.assertEqual(rate.tick(None),"backoff")
            self.assertGreaterEqual(rate.interval,12)
            rate.command(["reset"])
            self.assertEqual(db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()[0],1100)
            self.assertGreaterEqual(db.conn.execute("SELECT value FROM scanner_control WHERE key='next_send'").fetchone()[0],1100)
            with self.assertRaises(ValueError): rate.command(["0"])
            rate=RatePolicy(db,minimum=12,clock=lambda:now[0])
            with self.assertRaises(ValueError): rate.command(["6"])
        finally: db.close()

    def test_rc4_runaway_migration_preserves_deadlines_and_caps_backoff(self):
        db=StateV2(self.root/"state.sqlite")
        try:
            now=[1000.]
            for k,v in (("v4_interval",2335.434),("v4_target",12),("next_send",2000),("flood_until",1200),("v4_seen_flood",1200)):
                db.conn.execute("INSERT INTO scanner_control VALUES(?,?)",(k,v))
            rate=RatePolicy(db,clock=lambda:now[0])
            self.assertEqual(rate.interval,60)
            self.assertEqual(rate._get("next_send"),2000)
            self.assertEqual(rate._get("flood_until"),1200)
            for i in range(20):
                rate._set("flood_until",1300+i)
                self.assertEqual(rate.tick(None),"backoff")
                self.assertLessEqual(rate.interval,60)
            self.assertEqual(rate._get("next_send"),2000)
            self.assertEqual(rate._get("flood_until"),1319)
        finally: db.close()
    def test_proof_flood_does_not_multiply_send_interval(self):
        db=StateV2(self.root/"state.sqlite")
        try:
            from edzbot.publisher_v4 import AckQueue
            now=[1000.]
            rate=RatePolicy(db,clock=lambda:now[0])
            queue=AckQueue(db,clock=lambda:now[0])
            with db.tx():
                rate._set("flood_until",1200)
                queue.note_proof_flood(1200)
            self.assertEqual(rate.tick(queue),"proof_backoff")
            self.assertEqual(rate.interval,12)
            self.assertEqual(rate._get("flood_until"),1200)
            self.assertEqual(queue.proof_delay(),300)
            rate.command(["reset"])
            self.assertEqual(queue.proof_delay(),300)
        finally: db.close()

    def test_max_mode_requires_real_progress_and_preserves_deadlines(self):
        from edzbot.publisher_v4 import AckQueue
        from types import SimpleNamespace
        db=StateV2(self.root/"state.sqlite")
        try:
            now=[10000.]
            rate=RatePolicy(db,minimum=1.2,clock=lambda:now[0])
            queue=AckQueue(db,clock=lambda:now[0])
            rate.command(["max"])
            self.assertEqual(rate.interval,12)
            self.assertEqual(rate._get("v4_target"),1.2)
            db.conn.execute("UPDATE runtime_control SET paused=0")
            db.conn.execute("UPDATE publish_policy SET enabled=1")
            now[0]+=601
            self.assertIsNone(rate.tick(queue))
            # Insert 20 synthetic successful transport receipts into the
            # metric table with foreign keys temporarily off in this fixture.
            db.conn.execute("PRAGMA foreign_keys=OFF")
            for i in range(20):
                db.conn.execute("INSERT INTO publisher_v4_confirmed VALUES(?,?,?,?)",(f"test{i}",1,10001,10002))
            db.conn.execute("PRAGMA foreign_keys=ON")
            rate._set("next_send",now[0]+50)
            self.assertEqual(rate.tick(queue),"max_step")
            self.assertAlmostEqual(rate.interval,9.6)
            self.assertEqual(rate._get("next_send"),now[0]+50)
            rate._set("flood_until",now[0]+60)
            self.assertEqual(rate.tick(queue),"backoff")
            self.assertGreaterEqual(rate._get("next_send"),now[0]+60)
            now[0]+=61
            self.assertIsNone(rate.tick(queue))
            rate.command(["reset"])
            self.assertEqual(rate._get("v8_max_mode"),0)
        finally: db.close()

    def test_read_flood_preserves_shared_deadline_without_send_penalty(self):
        from edzbot.rate_v4 import record_read_flood
        from edzbot.publisher_v4 import AckQueue
        db=StateV2(self.root/"state.sqlite")
        try:
            now=[1000.]
            rate=RatePolicy(db,minimum=1.2,clock=lambda:now[0])
            queue=AckQueue(db,clock=lambda:now[0])
            with db.tx(): record_read_flood(db,1100.)
            self.assertEqual(rate.tick(queue),"read_backoff")
            self.assertEqual(rate.interval,12)
            self.assertEqual(rate._get("next_send"),1100.)
            with db.tx(): record_read_flood(db,1050.)
            self.assertEqual(rate._get("flood_until"),1100.)
            rate._set("flood_until",1200.)
            self.assertEqual(rate.tick(queue),"backoff")
            self.assertEqual(rate.interval,18)
        finally: db.close()

    def test_slot_gap_independent_minimum_after_outcome(self):
        from edzbot.rate_v4 import SlotGap
        now=[100.]
        waits=[]
        async def sleep(seconds):
            waits.append(seconds)
            now[0]+=seconds
        gap=SlotGap(.5,clock=lambda:now[0],sleep=sleep)
        seen=[]
        async def send(slot):
            seen.append((slot,now[0]))
            return "awaiting_verification"
        async def run():
            await gap.run(1,lambda:send(1))
            await gap.run(2,lambda:send(2))
            await gap.run(1,lambda:send(1))
            await gap.run(3,lambda:send(3))
            await gap.run(4,lambda:send(4))
        asyncio.run(run())
        self.assertEqual(waits,[.5])
        self.assertEqual(seen,[(1,100.),(2,100.),(1,100.5),(3,100.5),(4,100.5)])
    def test_slot_gap_rechecks_admission_after_delay(self):
        from edzbot.rate_v4 import SlotGap
        from edzbot.source_scanner import ScanCooldown
        now=[100.]
        db=StateV2(self.root/"state.sqlite")
        try:
            from edzbot.telegram_publish_transport_v2 import SendPacer
            pacer=SendPacer(db,2)
            async def sleep(seconds):
                now[0]+=seconds
                db.conn.execute("INSERT INTO scanner_control VALUES('flood_until',?)",(__import__('time').time()+60,))
            gap=SlotGap(.5,clock=lambda:now[0],sleep=sleep)
            async def operation():
                pacer.check()
                return "awaiting_verification"
            async def run():
                await gap.run(1,operation)
                with self.assertRaises(ScanCooldown):
                    await gap.run(1,operation)
            asyncio.run(run())
            self.assertEqual(gap.next_at[1],101.)
        finally: db.close()
