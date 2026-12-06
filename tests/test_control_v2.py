import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from edzbot.cleanup_v2 import Cleanup, CleanupHeld
from edzbot.control_v2 import Control, FileLink, parse_link
from edzbot.publisher_v2 import Publisher, RemoteReceipt, set_publish_enabled
from edzbot.source_scanner import SourceScanner
from edzbot.state_v2 import StateV2, StateError
from edzbot.update_publisher import UpdatePublisher

CONTROL=-100999
DEST=-100888
SOURCE=-1001234567890
LINK="https://t.me/c/1234567890/7"
ADMIN=123


class Remote:
    def __init__(self):
        self.calls=0
        self.records={}
        self.tokens={}
        self.fail=False

    async def send(self,dest,path,token):
        self.calls+=1
        mid=1000+self.calls
        data=path.read_bytes()
        self.records[mid]=RemoteReceipt(dest,mid,data.decode().split(":")[0],
                                        hashlib.sha256(data).hexdigest(),len(data))
        self.tokens[token]=mid
        if self.fail:
            raise ConnectionError("ACK lost")
        return mid

    async def verify(self,dest,mid):
        return self.records[mid]

    async def find(self,dest,token):
        return self.tokens.get(token)


@pytest.fixture
def system(tmp_path):
    db=StateV2(tmp_path/"state.sqlite3")
    # The fixture models a running supervisor after explicit operator resume.
    db.conn.execute("UPDATE runtime_control SET paused=0 WHERE id=1")
    db.bind_destination(DEST)
    db.conn.execute("INSERT INTO inventory_progress(chat_id,cursor,snapshot,exhausted) VALUES(?,10,10,1)",(DEST,))
    db.inventory_record(DEST,10,["P1"])
    db.complete_inventory(DEST,10,full_scan_verified=True)
    incoming=tmp_path/"incoming"; incoming.mkdir()
    work=tmp_path/"work"; work.mkdir()
    data=b"P1:new"
    msg=SimpleNamespace(id=7,document=SimpleNamespace(size=len(data)),
                        file=SimpleNamespace(name="update.edz"),noforwards=False)
    calls=[]
    async def resolve(link):
        calls.append(link)
        return SOURCE,msg
    async def check(chat):
        return chat==SOURCE
    control=Control(db,chat_id=CONTROL,admins=[ADMIN,124],destination_id=DEST,
                    resolver=resolve,check_source=check)
    remote=Remote()
    def pub(slot):
        return Publisher(db,remote,slot=slot,account_id=100+slot,destination_id=DEST,
                         roots=[incoming,work],max_upload_bytes=100,
                         manifest_reader=lambda p:(p.read_text().split(":")[0],))
    a,b=pub(1),pub(2)
    pub(3)
    pub(4)
    set_publish_enabled(db,DEST,True)
    yield db,control,remote,a,b,incoming,work,msg,calls,data
    db.close()


def cmd(s,mid,text,sender=ADMIN,chat=CONTROL):
    return asyncio.run(s[1].handle(chat,sender,mid,text))


def process(s,key="P1"):
    db,_,_,_,_,incoming,_,_,_,data=s
    path=incoming/"update.edz"
    path.write_bytes(data if key=="P1" else key.encode())
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    job=db.claim_job("download")
    db.finish_job(job["id"],job["token"],str(path))
    db.conn.execute("INSERT INTO download_state(job_id,durable_bytes,final_sha) VALUES(?,?,?)",(job["id"],path.stat().st_size,sha))
    db.queue_process(SOURCE,7)
    job=db.claim_job("process")
    db.finish_processing(job["id"],job["token"],[(key,str(path),sha)])
    oid=db.conn.execute("SELECT id FROM outputs").fetchone()[0]
    db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,sha))
    db.conn.execute("INSERT INTO process_plan VALUES(?,?,1)",(job["id"],sha))
    db.conn.execute("INSERT INTO process_members(job_id,ordinal,name,size_bytes,state) VALUES(?,0,'@direct',?,'done')",(job["id"],path.stat().st_size))
    db.conn.execute("INSERT INTO member_parts VALUES(?,0,?,?)",(job["id"],key,oid))
    return sha,path


def request(s):
    assert cmd(s,1,"/updatefile "+LINK+" P1").startswith("UPDATE_REQUESTED 1")
    return process(s)


def authorize(s):
    sha,path=request(s)
    assert cmd(s,2,"/confirmupdate 1 "+sha)=="UPDATE_AUTHORIZED 1"
    return sha,path


def test_link_parser():
    assert parse_link(LINK)==FileLink(SOURCE,7)
    assert parse_link("https://t.me/examplechan/3")==FileLink("examplechan",3)
    for url in ("https://evil.test/c/123/7","https://t.me/+invite","https://t.me/c/123/7?x=1","https://t.me@evil.test/c/123/7","http://t.me/examplechan/3"):
        with pytest.raises(ValueError):
            parse_link(url)


def test_unauthorized_no_side_effect(system):
    db,_,_,_,_,_,_,_,calls,_=system
    assert cmd(system,1,"/addfile "+LINK,sender=999) is None
    assert cmd(system,2,"/pause",chat=-100777) is None
    assert not calls
    assert db.conn.execute("SELECT count(*) FROM control_events").fetchone()[0]==0


def test_manual_queue_replay_and_checkpoint(system):
    db,_,_,_,_,_,_,_,calls,_=system
    assert cmd(system,1,LINK)=="QUEUED"
    assert cmd(system,1,LINK)=="QUEUED"
    assert len(calls)==1
    assert db.conn.execute("SELECT count(*) FROM jobs").fetchone()[0]==1
    assert db.conn.execute("SELECT checkpoint FROM sources").fetchone()[0]==0
    assert db.conn.execute("SELECT chat_id FROM manual_sources").fetchone()[0]==SOURCE
    scanner=SourceScanner(db,None)
    with pytest.raises(StateError):
        asyncio.run(scanner.scan(SOURCE))


def test_manual_source_promotion_and_disable(system):
    db,*_=system
    assert cmd(system,1,LINK)=="QUEUED"
    assert cmd(system,2,f"/addsource {SOURCE}")==f"SOURCE_ENABLED {SOURCE}"
    assert db.conn.execute("SELECT count(*) FROM manual_sources").fetchone()[0]==0
    assert cmd(system,3,f"/disablesource {SOURCE}")==f"SOURCE_DISABLED {SOURCE}"
    assert cmd(system,4,LINK).startswith("REJECTED")
    assert db.conn.execute("SELECT count(*) FROM jobs").fetchone()[0]==1


def test_protected_and_wrong_message_rejected(system):
    db,_,_,_,_,_,_,msg,_,_=system
    msg.noforwards=True
    assert cmd(system,1,LINK).startswith("REJECTED")
    msg.noforwards=False
    msg.id=8
    assert cmd(system,2,LINK).startswith("REJECTED")
    assert db.conn.execute("SELECT count(*) FROM jobs").fetchone()[0]==0


def test_pause_is_not_automatic_resume(system):
    db,*_=system
    assert cmd(system,1,"/pause").startswith("PAUSED")
    assert db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]==1
    assert cmd(system,2,"/resume").startswith("REJECTED")
    assert cmd(system,3,"/pause_upload")=="UPLOAD_DISABLED"
    assert db.conn.execute("SELECT enabled FROM publish_policy").fetchone()[0]==0


def test_interrupted_command_not_replayed(system):
    db,_,_,_,_,_,_,_,calls,_=system
    db.conn.execute("INSERT INTO control_events(chat_id,message_id,sender_id,state) VALUES(?,?,?,'running')",(CONTROL,1,ADMIN))
    assert cmd(system,1,LINK)=="COMMAND_PENDING_REVIEW"
    assert not calls


def test_update_needs_same_admin_and_exact_hash(system):
    db,_,_,a,b,*_=system
    sha,_=request(system)
    assert UpdatePublisher(a).claim() is None
    assert a.claim() is None
    assert cmd(system,2,"/confirmupdate 1 "+sha,sender=124).startswith("REJECTED")
    assert cmd(system,3,"/confirmupdate 1 "+"0"*64).startswith("REJECTED")
    assert cmd(system,4,"/confirmupdate 1 "+sha)=="UPDATE_AUTHORIZED 1"
    assert cmd(system,5,"/confirmupdate 1 "+sha).startswith("REJECTED")


def test_update_one_send_preserves_old_receipt(system):
    db,_,remote,a,b,*_=system
    authorize(system)
    x,y=UpdatePublisher(a),UpdatePublisher(b)
    token=x.claim()
    assert token and y.claim() is None
    assert asyncio.run(x.execute(token))=="posted"
    assert remote.calls==1
    assert db.conn.execute("SELECT count(*) FROM receipts WHERE part_key='P1'").fetchone()[0]==2
    assert x.claim() is None and y.claim() is None and a.claim() is None
    assert cmd(system,3,"/updatefile "+LINK+" P1").startswith("REJECTED")


def test_update_wrong_part_cannot_auto_publish(system):
    db,_,_,a,b,*_=system
    assert cmd(system,1,"/updatefile "+LINK+" P1").startswith("UPDATE_REQUESTED")
    sha,_=process(system,key="P2")
    assert cmd(system,2,"/confirmupdate 1 "+sha).startswith("REJECTED")
    assert a.claim() is None and b.claim() is None


def test_update_ack_lost_reconciliation(system):
    db,_,remote,a,b,*_=system
    authorize(system)
    remote.fail=True
    x=UpdatePublisher(a)
    token=x.claim()
    assert asyncio.run(x.execute(token))=="ambiguous"
    assert UpdatePublisher(b).claim() is None
    assert asyncio.run(x.reconcile(token))=="posted"
    assert remote.calls==1


def test_update_recovery_and_cleanup_interlock(system):
    db,_,remote,a,b,incoming,work,*_=system
    sha,path=authorize(system)
    cleanup=Cleanup(db,incoming,work,DEST,enabled=True,
                    manifest_reader=lambda p:(p.read_text().split(":")[0],))
    with pytest.raises(CleanupHeld):
        cleanup.clean(path)
    token=UpdatePublisher(a).claim()
    db.recover_exclusive()
    assert db.conn.execute("SELECT state FROM update_requests").fetchone()[0]=="ambiguous"
    assert UpdatePublisher(b).claim() is None
    assert asyncio.run(UpdatePublisher(a).reconcile(token))=="ambiguous"
    assert remote.calls==0 and path.exists()


def test_posted_update_allows_cleanup_with_proof(system):
    db,_,remote,a,b,incoming,work,*_=system
    _,path=authorize(system)
    assert asyncio.run(UpdatePublisher(a).run_once())=="posted"
    cleanup=Cleanup(db,incoming,work,DEST,enabled=True,
                    manifest_reader=lambda p:(p.read_text().split(":")[0],))
    assert cleanup.clean(path)=="cleaned"
    assert db.conn.execute("SELECT count(*) FROM receipts WHERE part_key='P1'").fetchone()[0]==2
