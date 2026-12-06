import asyncio
import hashlib
from pathlib import Path

import pytest

from edzbot.publisher_v2 import (
    Publisher, RemoteReceipt, bind_publisher, approve_generated, set_publish_enabled,
)
from edzbot.state_v2 import StateV2, StateError

DEST=-2001


class Remote:
    def __init__(self):
        self.messages={}
        self.tokens={}
        self.calls=0
        self.fail_after=False
        self.fail_before=False
        self.bad_receipt=False

    async def send(self,dest,path,token):
        self.calls+=1
        mid=self.calls+100
        await asyncio.sleep(0)
        if self.fail_before:
            raise ConnectionError("offline")
        data=path.read_bytes()
        self.messages[mid]=RemoteReceipt(dest,mid,data.decode(),hashlib.sha256(data).hexdigest(),len(data))
        self.tokens[token]=mid
        if self.fail_after:
            raise ConnectionError("ack lost")
        return mid

    async def verify(self,dest,mid):
        r=self.messages[mid]
        if self.bad_receipt:
            return RemoteReceipt(dest,mid,"WRONG",r.sha256,r.size_bytes)
        return r

    async def find(self,dest,token):
        return self.tokens.get(token)


@pytest.fixture
def system(tmp_path):
    db=StateV2(tmp_path/"state.sqlite3")
    db.add_source(-101)
    db.bind_destination(DEST)
    # Simulate a completed bounded destination inventory.
    db.conn.execute("INSERT INTO inventory_progress(chat_id,cursor,snapshot,exhausted) VALUES(?,0,0,1)",(DEST,))
    db.complete_inventory(DEST,0,full_scan_verified=True)
    # Schema 14–16 migrations intentionally pause new runtime admission.
    # This is a synthetic, explicitly resumed fixture, not a production bypass.
    db.conn.execute("UPDATE runtime_control SET paused=0 WHERE id=1")
    remote=Remote()
    def publisher(slot,**kwargs):
        return Publisher(db,remote,slot=slot,account_id=100+slot,destination_id=DEST,
                         roots=[tmp_path],max_upload_bytes=100,
                         manifest_reader=lambda p:(p.read_text(),),**kwargs)
    a,b=publisher(1),publisher(2)
    publisher(3)
    publisher(4)
    yield db,remote,a,b,tmp_path
    db.close()


def add(system,mid,key,generated=False):
    db,_,_,_,root=system
    data=key.encode()
    path=root/f"{mid}.edz"
    path.write_bytes(data)
    db.scan_batch(-101,[(mid,path.name,"edz",len(data))],mid)
    j=db.claim_job("download")
    db.finish_job(j["id"],j["token"],str(path))
    db.queue_process(-101,mid)
    j=db.claim_job("process")
    sha=hashlib.sha256(data).hexdigest()
    db.finish_processing(j["id"],j["token"],[(key,str(path),sha)])
    out=db.conn.execute(
        "SELECT id FROM outputs WHERE chat_id=-101 AND message_id=? AND part_key=?",(mid,key)).fetchone()
    db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,?)",(out[0],sha,int(generated)))
    return out[0],sha,path


def enable(system):
    set_publish_enabled(system[0],DEST,True)


def test_disabled_and_inventory_gate(system):
    db,_,a,_,_=system
    add(system,1,"P1")
    assert a.claim() is None
    db.conn.execute("UPDATE inventory_progress SET exhausted=0")
    with pytest.raises(StateError):
        enable(system)
    db.conn.execute("UPDATE inventory_progress SET exhausted=1")
    enable(system)
    assert a.claim()


def test_runtime_pause_is_independent_of_publish_enable(system):
    db,r,a,_,_=system
    add(system,1,"P1")
    enable(system)
    db.conn.execute("UPDATE runtime_control SET paused=1 WHERE id=1")
    assert a.claim() is None and r.calls==0
    db.conn.execute("UPDATE runtime_control SET paused=0 WHERE id=1")
    assert a.claim() is not None


def test_two_accounts_and_one_slot_claim(system):
    db,_,a,b,_=system
    with pytest.raises(StateError):
        bind_publisher(db,2,101)
    add(system,1,"P1")
    add(system,2,"P2")
    enable(system)
    first=a.claim()
    assert a.claim() is None
    second=b.claim()
    assert first["part_key"]!=second["part_key"]


def test_duplicate_part_only_one_send(system):
    db,r,a,b,_=system
    add(system,1,"P1")
    add(system,2,"P1")
    enable(system)
    async def run():
        return await asyncio.gather(a.run_once(),b.run_once())
    assert sorted(str(x) for x in asyncio.run(run()))==["None","posted"]
    assert r.calls==1
    assert db.conn.execute("SELECT count(*) FROM receipts").fetchone()[0]==1


def test_two_distinct_parts_posted(system):
    db,r,a,b,_=system
    add(system,1,"P1")
    add(system,2,"P2")
    enable(system)
    async def run():
        return await asyncio.gather(a.run_once(),b.run_once())
    assert asyncio.run(run())==["posted","posted"]
    assert r.calls==2
    assert db.conn.execute("SELECT count(*) FROM publish WHERE state='posted'").fetchone()[0]==2


def test_existing_part_excluded(system):
    db,r,a,b,_=system
    add(system,1,"P1")
    db.conn.execute("INSERT INTO receipts VALUES(?,?,?,'inventory')",(DEST,50,"P1"))
    enable(system)
    assert a.claim() is None and b.claim() is None and r.calls==0


def test_generated_requires_eplan_evidence(system):
    db,r,a,_,_=system
    oid,sha,_=add(system,1,"P1",generated=True)
    enable(system)
    assert a.claim() is None
    with pytest.raises(StateError):
        approve_generated(db,oid,"0"*64,"EPLAN report")
    with pytest.raises(ValueError):
        approve_generated(db,oid,sha,"")
    approve_generated(db,oid,sha,"test evidence only")
    assert asyncio.run(a.run_once())=="posted"


def test_local_changed_held_before_send(system):
    db,r,a,_,_=system
    _,_,path=add(system,1,"P1")
    path.write_text("P2")
    enable(system)
    assert asyncio.run(a.run_once())=="held"
    assert r.calls==0 and a.claim() is None


def test_ack_lost_then_positive_reconciliation(system):
    db,r,a,b,_=system
    add(system,1,"P1")
    enable(system)
    r.fail_after=True
    claim=a.claim()
    assert asyncio.run(a.execute(claim))=="ambiguous"
    assert b.claim() is None
    assert asyncio.run(a.reconcile(claim["token"]))=="posted"
    assert r.calls==1


def test_negative_search_never_retries(system):
    db,r,a,b,_=system
    add(system,1,"P1")
    enable(system)
    r.fail_before=True
    claim=a.claim()
    assert asyncio.run(a.execute(claim))=="ambiguous"
    assert asyncio.run(a.reconcile(claim["token"]))=="ambiguous"
    assert a.claim() is None and b.claim() is None and r.calls==1


def test_wrong_remote_part_blocks_receipt(system):
    db,r,a,_,_=system
    add(system,1,"P1")
    enable(system)
    r.bad_receipt=True
    claim=a.claim()
    assert asyncio.run(a.execute(claim))=="ambiguous"
    assert db.conn.execute("SELECT count(*) FROM receipts").fetchone()[0]==0
    r.bad_receipt=False
    assert asyncio.run(a.reconcile(claim["token"]))=="posted"
    assert r.calls==1


def test_exclusive_recovery_does_not_resend(system):
    db,r,a,b,_=system
    add(system,1,"P1")
    enable(system)
    claim=a.claim()
    db.recover_exclusive()
    assert asyncio.run(a.reconcile(claim["token"]))=="ambiguous"
    assert a.claim() is None and b.claim() is None and r.calls==0


def test_floodwait_persists_and_blocks_both(system):
    db,r,a,b,_=system
    add(system,1,"P1")
    add(system,2,"P2")
    enable(system)
    class FloodWaitError(Exception):
        seconds=120
    async def fail(*args):
        raise FloodWaitError()
    r.send=fail
    assert asyncio.run(a.run_once())=="ambiguous"
    assert b.claim() is None
    assert db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()[0]>a.clock()


def test_four_slots_distinct_parts_and_gate(system):
    db,r,a,b,root=system
    db.conn.execute("DELETE FROM publisher_accounts WHERE slot=4")
    with pytest.raises(StateError):
        enable(system)
    c=Publisher(db,r,slot=3,account_id=103,destination_id=DEST,
                roots=[root],max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),))
    d=Publisher(db,r,slot=4,account_id=104,destination_id=DEST,
                roots=[root],max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),))
    for mid,key in enumerate(("P1","P2","P3","P4","P1"),1):
        add(system,mid,key)
    enable(system)
    async def run():
        return await asyncio.gather(a.run_once(),b.run_once(),c.run_once(),d.run_once())
    assert asyncio.run(run())==["posted","posted","posted","posted"]
    assert r.calls==4
    assert d.claim() is None
    assert db.conn.execute("SELECT count(*) FROM receipts").fetchone()[0]==4


def test_third_slot_obeys_shared_cooldown(system):
    db,r,a,b,root=system
    c=Publisher(db,r,slot=3,account_id=103,destination_id=DEST,
                roots=[root],max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),))
    add(system,1,"P1")
    enable(system)
    db.conn.execute("INSERT INTO scanner_control VALUES('flood_until',?)",(c.clock()+120,))
    assert all(p.claim() is None for p in (a,b,c))

def test_original_publisher_uses_name_gate_without_part_inventory(system):
    from edzbot.filename_inventory_v2 import file_key
    db,r,a,b,root=system
    a.preserve_archive=True
    db.conn.execute("UPDATE destination SET complete=0")
    db.conn.execute("INSERT INTO filename_inventory VALUES(?,?,1)",(DEST,0))
    key=file_key("original.edz")
    path=root/"original.edz"
    path.write_bytes(b"multi-part bytes")
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    db.scan_batch(-101,[(1,"bundle.7z","7z",10)],1)
    db._part(key)
    db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES(?,?,?,?,?)",(key,-101,1,str(path),sha))
    oid=db.conn.execute("SELECT id FROM outputs WHERE part_key=?",(key,)).fetchone()[0]
    db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,sha))
    async def original(dest,p,token):
        assert p.name=="original.edz"
        r.calls+=1
        r.messages[101]=RemoteReceipt(dest,101,key,sha,p.stat().st_size,p.name)
        return 101
    r.send_original=original
    a.reader=lambda p: (_ for _ in ()).throw(AssertionError("No manifest read"))
    set_publish_enabled(db,DEST,True)
    assert asyncio.run(a.run_once())=="posted"
    assert asyncio.run(a.run_once()) is None
