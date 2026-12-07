import hashlib
import os
from pathlib import Path

import pytest

from edzbot.cleanup_v2 import Cleanup, CleanupHeld
from edzbot.supervisor_v2 import InstanceLock, Supervisor
from edzbot.state_v2 import StateV2, StateError

DEST=-2001
CHAT=-101


@pytest.fixture
def system(tmp_path):
    db=StateV2(tmp_path/"state.sqlite3")
    db.add_source(CHAT)
    db.bind_destination(DEST)
    db.conn.execute("INSERT INTO inventory_progress(chat_id,cursor,snapshot,exhausted) VALUES(?,100,100,1)",(DEST,))
    db.complete_inventory(DEST,100,full_scan_verified=True)
    incoming=tmp_path/"incoming"
    work=tmp_path/"work"
    incoming.mkdir()
    work.mkdir()
    cleanup=Cleanup(db,incoming,work,DEST,enabled=True,manifest_reader=lambda p:tuple(p.read_text().split(",")))
    yield db,cleanup,tmp_path
    db.close()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(system,keys=("P1","P2"),direct=False):
    db,c,_=system
    parent=c.incoming/"source.edz"
    parent.write_text(",".join(keys))
    db.scan_batch(CHAT,[(1,parent.name,"edz",parent.stat().st_size)],1)
    j=db.claim_job("download")
    db.finish_job(j["id"],j["token"],str(parent))
    db.conn.execute("INSERT INTO download_state(job_id,durable_bytes,final_sha) VALUES(?,?,?)",(j["id"],parent.stat().st_size,sha(parent)))
    db.queue_process(CHAT,1)
    j=db.claim_job("process")
    records=[]
    paths=[]
    for key in keys:
        path=parent if direct else c.work/(key+".edz")
        if not direct:
            path.write_text(key)
        records.append((key,str(path),sha(path)))
        paths.append(path)
    db.finish_processing(j["id"],j["token"],records)
    db.conn.execute("INSERT INTO process_plan VALUES(?,?,1)",(j["id"],sha(parent)))
    db.conn.execute("INSERT INTO process_members(job_id,ordinal,name,size_bytes,state) VALUES(?,0,'@direct',?,'done')",(j["id"],parent.stat().st_size))
    for o in db.conn.execute("SELECT * FROM outputs"):
        db.conn.execute("INSERT INTO member_parts VALUES(?,0,?,?)",(j["id"],o["part_key"],o["id"]))
    return parent,paths


def inventory_receipt(db,key,mid):
    db.conn.execute("INSERT INTO receipts VALUES(?,?,?,'inventory')",(DEST,mid,key))


def test_disabled_default(system):
    db,c,_=system
    parent,paths=build(system)
    inventory_receipt(db,"P1",1)
    c.enabled=False
    assert c.run_once()=={} and all(p.exists() for p in paths)
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])


def test_incremental_output_keeps_parent(system):
    db,c,_=system
    parent,paths=build(system)
    inventory_receipt(db,"P1",1)
    assert c.clean(paths[0])=="cleaned"
    assert not paths[0].exists() and parent.exists() and paths[1].exists()
    with pytest.raises(CleanupHeld):
        c.clean(parent)


def test_all_parts_complete_parent_cleanup(system):
    db,c,_=system
    parent,paths=build(system)
    inventory_receipt(db,"P1",1)
    inventory_receipt(db,"P2",2)
    assert c.clean(paths[0])=="cleaned"
    # Regression: an existing journal record must not hide other candidates.
    results=c.run_once()
    assert str(parent) in results and str(paths[1]) in results
    assert not any(p.exists() for p in [parent,*paths])
    assert db.conn.execute("SELECT count(*) FROM cleanup_journal WHERE state='cleaned'").fetchone()[0]==3


def test_direct_parent_path_requires_complete_processing(system):
    db,c,_=system
    parent,_=build(system,("P1",),direct=True)
    inventory_receipt(db,"P1",1)
    db.conn.execute("UPDATE jobs SET state='held' WHERE stage='process'")
    with pytest.raises(CleanupHeld):
        c.clean(parent)
    assert parent.exists()
    db.conn.execute("UPDATE jobs SET state='done' WHERE stage='process'")
    assert c.clean(parent)=="cleaned"


def test_hash_tampered_and_missing_without_intent(system):
    db,c,_=system
    _,paths=build(system)
    inventory_receipt(db,"P1",1)
    paths[0].write_text("P2")
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])
    paths[0].unlink()
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])
    assert db.conn.execute("SELECT count(*) FROM cleanup_journal").fetchone()[0]==0


def test_crash_after_unlink_before_commit(system,monkeypatch):
    db,c,_=system
    _,paths=build(system)
    inventory_receipt(db,"P1",1)
    import edzbot.cleanup_v2 as module
    original=module._fsync_dir
    def crash(path):
        raise KeyboardInterrupt()
    monkeypatch.setattr(module,"_fsync_dir",crash)
    with pytest.raises(KeyboardInterrupt):
        c.clean(paths[0])
    assert not paths[0].exists()
    assert db.conn.execute("SELECT state FROM cleanup_journal").fetchone()[0]=="pending"
    monkeypatch.setattr(module,"_fsync_dir",original)
    assert c.recover_pending()=={str(paths[0]):"cleaned"}


def test_replaced_inode_after_intent(system,monkeypatch):
    db,c,_=system
    _,paths=build(system)
    inventory_receipt(db,"P1",1)
    original=c._finish_pending
    def crash(path,**kwargs):
        # Simulate a crash before pending cleanup with either implementation.
        raise KeyboardInterrupt()
    monkeypatch.setattr(c,"_finish_pending",crash)
    with pytest.raises(KeyboardInterrupt):
        c.clean(paths[0])
    # Retain the old inode so filesystem cannot reuse it.
    paths[0].rename(paths[0].with_suffix(".old"))
    paths[0].write_text("P1")
    monkeypatch.setattr(c,"_finish_pending",original)
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])
    assert paths[0].exists()


def test_symlink_and_hardlink_refused(system):
    db,c,root=system
    _,paths=build(system)
    inventory_receipt(db,"P1",1)
    outside=root/"outside"
    outside.write_text("P1")
    paths[0].unlink()
    paths[0].symlink_to(outside)
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])
    assert outside.exists()
    paths[0].unlink()
    os.link(outside,paths[0])
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])
    assert outside.exists() and paths[0].exists()


def test_unsettled_send_blocks_cleanup(system):
    db,c,_=system
    _,paths=build(system)
    inventory_receipt(db,"P1",1)
    oid=db.conn.execute("SELECT id FROM outputs WHERE part_key='P1'").fetchone()[0]
    db.conn.execute("INSERT INTO publish VALUES(?,?,?,'ambiguous','token',0)",("P1",DEST,oid))
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])
    assert paths[0].exists()


def test_upload_receipt_requires_durable_proof(system):
    db,c,_=system
    _,paths=build(system)
    oid=db.conn.execute("SELECT id FROM outputs WHERE part_key='P1'").fetchone()[0]
    db.conn.execute("INSERT INTO publisher_accounts VALUES(1,101)")
    db.conn.execute("INSERT INTO publish VALUES(?,?,?,'posted','token',0)",("P1",DEST,oid))
    db.conn.execute("INSERT INTO publish_attempts(token,slot,stage,candidate_message_id,started_at) VALUES('token',1,'posted',101,0)")
    db.conn.execute("INSERT INTO receipts VALUES(?,?,?,'upload')",(DEST,101,"P1"))
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])
    db.conn.execute("INSERT INTO upload_proofs VALUES(?,?,?,?,?)",(DEST,101,"P1",sha(paths[0]),paths[0].stat().st_size))
    assert c.clean(paths[0])=="cleaned"


def test_active_processor_and_inventory_gate(system):
    db,c,_=system
    _,paths=build(system)
    inventory_receipt(db,"P1",1)
    db.conn.execute("UPDATE jobs SET state='active',token='process' WHERE stage='process'")
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])
    db.conn.execute("UPDATE jobs SET state='done',token=NULL WHERE stage='process'")
    db.conn.execute("UPDATE destination SET complete=0")
    with pytest.raises(CleanupHeld):
        c.clean(paths[0])


def test_exclusive_lock(system):
    _,_,root=system
    path=root/"runtime.lock"
    with InstanceLock(path):
        with pytest.raises(BlockingIOError):
            with InstanceLock(path):
                pass
    with InstanceLock(path):
        assert path.exists()


def test_watchdog_pause_and_recovery(system):
    db,c,root=system
    parent,paths=build(system)
    db.conn.execute("UPDATE jobs SET state='active',token='process' WHERE stage='process'")
    oid=db.conn.execute("SELECT id FROM outputs WHERE part_key='P1'").fetchone()[0]
    db.conn.execute("INSERT INTO publish VALUES(?,?,?,'claimed','token',0)",("P1",DEST,oid))
    now=[100.]
    with InstanceLock(root/"runtime.lock") as lock:
        s=Supervisor(db,lock,clock=lambda:now[0])
        s.startup(c)
        assert db.conn.execute("SELECT state FROM publish").fetchone()[0]=="ambiguous"
        assert db.conn.execute("SELECT state FROM jobs WHERE stage='process'").fetchone()[0]=="queued"
        assert db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]==1
        s.expect("publisher1",10)
        s.resume()
        assert db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]==0
        now[0]=111.
        assert s.watchdog()==["publisher1"]
        assert s.watchdog()==["publisher1"]
        assert db.conn.execute("SELECT count(*) FROM incidents").fetchone()[0]==1
        assert db.conn.execute("SELECT paused FROM runtime_control").fetchone()[0]==1
        with pytest.raises(StateError):
            s.resume()


def test_startup_missing_tracked_file_blocks_resume(system):
    db,c,root=system
    _,paths=build(system)
    paths[0].unlink()
    with InstanceLock(root/"runtime.lock") as lock:
        s=Supervisor(db,lock)
        s.startup(c)
        assert db.conn.execute("SELECT count(*) FROM incidents WHERE worker='storage'").fetchone()[0]==1
        with pytest.raises(StateError):
            s.resume()


def test_v19_slice_preserves_receipts_and_parent_gate(system):
    from edzbot.cleanup_v2 import CleanupCursor
    db,c,_=system
    parent,paths=build(system)
    inventory_receipt(db,"P1",1)
    cursor=CleanupCursor()
    assert c.run_slice(cursor,scan_limit=1)=={str(paths[0]):"cleaned"}
    assert c.run_slice(cursor,scan_limit=1)=={}
    assert parent.exists() and paths[1].exists()
    assert c.run_slice(cursor,scan_limit=1)=={}
    inventory_receipt(db,"P2",2)
    for _ in range(12):
        c.run_slice(cursor,scan_limit=1)
    assert not any(p.exists() for p in [parent,*paths])


def test_v19_slice_bounds_blocked_candidates(system,monkeypatch):
    from edzbot.cleanup_v2 import CleanupCursor
    db,c,_=system
    _,paths=build(system,tuple("P%d"%i for i in range(1,101)))
    seen=[]
    def blocked(path):
        seen.append(path)
        raise CleanupHeld("No receipt")
    monkeypatch.setattr(c,"clean",blocked)
    cursor=CleanupCursor()
    assert c.run_slice(cursor,scan_limit=64)=={}
    assert len(seen)==64
    c.run_slice(cursor,scan_limit=64)
    assert len(seen)==65
    c.run_slice(cursor,scan_limit=64)
    assert len(seen)==101
    assert all(p.exists() for p in paths)


def test_v19_soft_deadline_revisits_unvisited_rows(system,monkeypatch):
    from edzbot.cleanup_v2 import CleanupCursor
    _,c,_=system
    _,paths=build(system)
    seen=[]
    now=[0.0]
    def blocked(path):
        seen.append(path)
        now[0]+=3.0
        raise CleanupHeld("No receipt")
    monkeypatch.setattr(c,"clean",blocked)
    cursor=CleanupCursor()
    c.run_slice(cursor,monotonic=lambda:now[0])
    assert seen==[str(paths[0])]
    c.run_slice(cursor,monotonic=lambda:now[0])
    c.run_slice(cursor,monotonic=lambda:now[0])
    assert seen[-1]==str(paths[1])
