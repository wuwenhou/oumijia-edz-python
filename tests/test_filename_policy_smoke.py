import asyncio,tempfile,unittest
from pathlib import Path
from edzbot.state_v2 import StateV2
from edzbot.filename_inventory_v2 import file_key,reuse_part_inventory,name_ready,record_name
from edzbot.publisher_v2 import Publisher,set_publish_enabled

class Smoke(unittest.TestCase):
    def test_reuse_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=StateV2(root/"state.sqlite")
            dest=-2001
            db.bind_destination(dest)
            db.add_source(-101)
            db.conn.execute("INSERT INTO inventory_progress(chat_id,cursor,snapshot,exhausted) VALUES(?,10,10,1)",(dest,))
            for mid,key in ((1,"SIE.A"),(2,"SIE.B")):
                db._part(key)
                db.conn.execute("INSERT INTO receipts VALUES(?,?,?,'inventory')",(dest,mid,key))
            record_name(db,dest,2,"actual-name.edz")
            db.conn.execute("INSERT INTO inventory_unresolved VALUES(?,?,?)",(dest,3,"Missing"))
            assert reuse_part_inventory(db,dest)=={"reused":1,"boundary":10}
            assert reuse_part_inventory(db,dest)["reused"]==0
            assert db.conn.execute("SELECT 1 FROM receipts WHERE destination_id=? AND part_key=?",(dest,file_key("SIE.A.edz"))).fetchone()
            assert not db.conn.execute("SELECT 1 FROM receipts WHERE destination_id=? AND part_key=?",(dest,file_key("SIE.B.edz"))).fetchone()
            assert db.conn.execute("SELECT count(*) FROM caption_fill_queue").fetchone()[0]==1
            db.conn.execute("UPDATE filename_inventory SET cursor=10,complete=1")
            pubs=[Publisher(db,None,slot=i,account_id=100+i,destination_id=dest,roots=[root],max_upload_bytes=100,
                    preserve_archive=True,filename_only=True) for i in range(1,5)]
            db.conn.execute("UPDATE runtime_control SET paused=0")
            for mid,key,name in ((1,"SIE.A","a.edz"),(2,"SIE.C","c.edz"),(3,file_key("SIE.C.edz"),"SIE.C.edz")):
                db.scan_batch(-101,[(mid,name,"edz" if mid<3 else "7z",10)],mid)
                db._part(key)
                db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES(?,?,?,?,?)",(key,-101,mid,str(root/name),"a"*64))
                oid=db.conn.execute("SELECT id FROM outputs WHERE message_id=?",(mid,)).fetchone()[0]
                db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,"a"*64))
            set_publish_enabled(db,dest,True)
            assert pubs[0].claim()["part_key"]=="SIE.C"
            assert pubs[1].claim() is None
            assert db.conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
            db.close()

    def test_maintenance_does_not_hold_writer(self):
        from edzbot.held_export import HeldExporter
        from edzbot.scratch_cleanup import ScratchCleaner
        import time
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=StateV2(root/"state.sqlite")
            second=StateV2(root/"state.sqlite")
            incoming,work,held=(root/n for n in ("incoming","work","held"))
            for p in (incoming,work,held): p.mkdir()
            db.conn.execute("UPDATE runtime_control SET paused=1")
            e=HeldExporter(db,incoming,work,held)
            e._cases=lambda:[(-101,1)]
            def case(*args):
                with second.tx():
                    second.conn.execute("INSERT INTO scanner_control VALUES('maintenance_test',1)")
                return {"ok":True}
            e._case=case
            assert e.run_once()==[{"ok":True}]
            folder=work/"1"
            folder.mkdir()
            attempt=folder/("member-0-"+"a"*32)
            attempt.mkdir()
            s=ScratchCleaner(db,work,enabled=True)
            def forbidden(*args): raise AssertionError("Fresh attempt must not be hashed")
            s._member_safe=forbidden
            assert s._sweep_attempt(folder,attempt,0,time.time()-72*3600)==0
            second.close()
            db.close()

    def test_uncertain_name_does_not_block_catchup_or_other_names(self):
        from edzbot.publisher_v2 import publication_in_flight, RemoteReceipt, PublishHeld
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=StateV2(root/"state.sqlite")
            dest=-2001
            db.bind_destination(dest)
            db.add_source(-101)
            db.conn.execute("INSERT INTO filename_inventory VALUES(?,10,1)",(dest,))
            pubs=[Publisher(db,None,slot=i,account_id=100+i,destination_id=dest,roots=[root],max_upload_bytes=100,
                    preserve_archive=True,filename_only=True) for i in range(1,5)]
            db.conn.execute("UPDATE runtime_control SET paused=0")
            for mid,key,name in ((1,"SIE.A","a.edz"),(2,file_key("SIE.A.edz"),"SIE.A.edz"),(3,"SIE.B","b.edz")):
                path=root/name
                path.write_bytes(b"test")
                sha=hashlib.sha256(path.read_bytes()).hexdigest()
                db.scan_batch(-101,[(mid,name,"edz",4)],mid)
                db._part(key)
                db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES(?,?,?,?,?)",(key,-101,mid,str(path),sha))
                oid=db.conn.execute("SELECT id FROM outputs WHERE message_id=?",(mid,)).fetchone()[0]
                db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,sha))
            set_publish_enabled(db,dest,True)
            claim=pubs[0].claim()
            token=claim["token"]
            assert publication_in_flight(db)
            db.conn.execute("UPDATE publish_attempts SET stage='ambiguous',candidate_message_id=11 WHERE token=?",(token,))
            db.conn.execute("UPDATE publish SET state='ambiguous' WHERE token=?",(token,))
            assert not publication_in_flight(db)
            record_name(db,dest,11,"SIE.A.edz")
            # Catch-up indexed the uncertain send. Another name can still run.
            assert pubs[1].claim()["part_key"]=="SIE.B"
            assert pubs[2].claim() is None
            wrong=RemoteReceipt(dest,11,"SIE.A",sha,4,"SIE.A.edz","wrong")
            with self.assertRaises(PublishHeld):
                pubs[0]._confirm(token,wrong,4)
            assert db.conn.execute("SELECT state FROM publish WHERE token=?",(token,)).fetchone()[0]=="ambiguous"
            good=RemoteReceipt(dest,11,"SIE.A",sha,4,"SIE.A.edz",token)
            pubs[0]._confirm(token,good,4)
            assert db.conn.execute("SELECT state FROM publish WHERE token=?",(token,)).fetchone()[0]=="posted"
            assert db.conn.execute("SELECT count(*) FROM upload_proofs WHERE message_id=11").fetchone()[0]==1
            assert db.conn.execute("PRAGMA foreign_key_check").fetchone() is None
            db.close()

    def test_proven_unsent_flood_releases_claim_but_uncertain_post_does_not(self):
        from edzbot.publisher_v2 import NoSendRetry
        import hashlib,time
        class FloodPremiumWaitError(Exception):
            seconds=60
        class Adapter:
            async def send(self,*args):
                if self.unsent:
                    raise NoSendRetry(FloodPremiumWaitError())
                raise FloodPremiumWaitError()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=StateV2(root/"state.sqlite")
            dest=-2001
            db.bind_destination(dest)
            db.add_source(-101)
            db.conn.execute("INSERT INTO filename_inventory VALUES(?,10,1)",(dest,))
            adapter=Adapter()
            pubs=[Publisher(db,adapter,slot=i,account_id=100+i,destination_id=dest,roots=[root],max_upload_bytes=100,
                    manifest_reader=lambda p:("SIE.A",),filename_only=True) for i in range(1,5)]
            db.conn.execute("UPDATE runtime_control SET paused=0")
            path=root/"a.edz"
            path.write_bytes(b"test")
            sha=hashlib.sha256(path.read_bytes()).hexdigest()
            db.scan_batch(-101,[(1,"a.edz","edz",4)],1)
            db._part("SIE.A")
            db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES(?,?,?,?,?)",("SIE.A",-101,1,str(path),sha))
            oid=db.conn.execute("SELECT id FROM outputs").fetchone()[0]
            db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,sha))
            set_publish_enabled(db,dest,True)
            adapter.unsent=True
            assert asyncio.run(pubs[0].run_once())=="deferred_before_send"
            assert db.conn.execute("SELECT count(*) FROM publish").fetchone()[0]==0
            assert db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()[0]>time.time()
            assert pubs[1].claim() is None
            # Only the synthetic test clock's expired cooldown is simulated.
            db.conn.execute("UPDATE scanner_control SET value=0 WHERE key='flood_until'")
            adapter.unsent=False
            assert asyncio.run(pubs[0].run_once())=="ambiguous"
            assert db.conn.execute("SELECT state FROM publish").fetchone()[0]=="ambiguous"
            db.close()
