import hashlib
from pathlib import Path

import pytest

from edzbot.download_manager import DownloadManager, GIB
from edzbot.processor_v2 import Processor, ProcessingHeld
from edzbot.state_v2 import StateV2


class Backend:
    def __init__(self):
        self.extracted=[]
        self.splits=[]
        self.bad=None
        self.integrity_ok=True
        self.archive_members=[]
        self.crash=None

    def members(self,path):
        return self.archive_members

    def integrity(self,path):
        if not self.integrity_ok:
            raise ProcessingHeld("Incomplete group")

    def extract(self,path,name,size,target):
        self.extracted.append(name)
        target.write_bytes(name.removesuffix(".edz").encode())
        assert target.stat().st_size==size

    def keys(self,path):
        return tuple(path.read_text().split(","))

    def verify(self,path):
        if path.read_text()==self.bad:
            raise ProcessingHeld("Invalid output")

    def split_one(self,path,key,target):
        if key==self.crash:
            raise KeyboardInterrupt()
        self.splits.append(key)
        target.mkdir()
        out=target/"part.edz"
        out.write_text(key)
        return out


@pytest.fixture
def setup(tmp_path):
    db=StateV2(tmp_path/"state.sqlite3")
    # The fixture models a running supervisor after explicit operator resume.
    db.conn.execute("UPDATE runtime_control SET paused=0 WHERE id=1")
    db.add_source(-101)
    incoming=tmp_path/"incoming"
    incoming.mkdir()
    backend=Backend()
    proc=Processor(db,incoming,tmp_path/"work",backend=backend,free_bytes=lambda:100*GIB)
    yield db,incoming,backend,proc
    db.close()


def add_input(setup,mid,name,kind,data):
    db,incoming,_,_=setup
    db.scan_batch(-101,[(mid,name,kind,len(data))],mid)
    job=db.conn.execute("SELECT id FROM jobs WHERE message_id=? AND stage='download'",(mid,)).fetchone()[0]
    path=incoming/str(job)
    path.mkdir()
    path=path/name
    path.write_bytes(data)
    sha=hashlib.sha256(data).hexdigest()
    db.conn.execute("INSERT INTO download_state(job_id,durable_bytes,final_sha) VALUES(?,?,?)",(job,len(data),sha))
    db.conn.execute("UPDATE jobs SET state='done',path=? WHERE id=?",(str(path),job))
    if kind!="volume":
        db.queue_process(-101,mid)
    return path


def outputs(db):
    return {r["part_key"]:dict(r) for r in db.conn.execute("SELECT * FROM outputs")}


def test_single_part_original_bytes(setup):
    db,_,b,p=setup
    source=add_input(setup,1,"a.edz","edz",b"SIE.P1")
    assert p.run_once()=="done"
    out=outputs(db)["SIE.P1"]
    assert Path(out["path"])==source and Path(out["path"]).read_bytes()==b"SIE.P1"
    assert not b.splits


def test_multiple_parts_split_independently(setup):
    db,_,b,p=setup
    add_input(setup,1,"a.edz","edz",b"P1,P2")
    assert p.run_once()=="done"
    assert b.splits==["P1","P2"]
    assert set(outputs(db))=={"P1","P2"}
    assert db.conn.execute("SELECT count(*) FROM member_parts").fetchone()[0]==2


def test_batch_twenty_and_publishable_outputs(setup):
    db,_,b,p=setup
    add_input(setup,1,"a.7z","7z",b"archive")
    b.archive_members=[(f"P{i:02d}.edz",3) for i in range(23)]
    assert p.run_once()=="queued"
    assert len(b.extracted)==20 and len(outputs(db))==20
    assert p.run_once()=="done"
    assert len(b.extracted)==23 and len(outputs(db))==23


def test_failed_part_preserves_valid_output_and_parent(setup):
    db,_,b,p=setup
    source=add_input(setup,1,"a.edz","edz",b"P1,P2")
    b.bad="P2"
    assert p.run_once()=="held"
    assert set(outputs(db))=={"P1"} and source.exists()
    assert db.conn.execute("SELECT state FROM process_members").fetchone()[0]=="held"


def test_crash_resumes_without_resplitting_committed_part(setup):
    db,_,b,p=setup
    add_input(setup,1,"a.edz","edz",b"P1,P2")
    b.crash="P2"
    with pytest.raises(KeyboardInterrupt):
        p.run_once()
    assert set(outputs(db))=={"P1"}
    db.recover_exclusive()
    b.crash=None
    assert p.run_once()=="done"
    assert b.splits==["P1","P2"]


def test_tampered_download_is_held(setup):
    db,_,b,p=setup
    source=add_input(setup,1,"a.edz","edz",b"P1")
    source.write_bytes(b"P2")
    assert p.run_once()=="held"
    assert not outputs(db)


def test_duplicate_members_block_plan(setup):
    db,_,b,p=setup
    add_input(setup,1,"a.7z","7z",b"archive")
    b.archive_members=[("a.edz",1),("A.edz",1)]
    assert p.run_once()=="held"
    assert not b.extracted


def test_duplicate_part_across_members(setup):
    db,_,b,p=setup
    add_input(setup,1,"a.7z","7z",b"archive")
    b.archive_members=[("P1.edz",2),("P1,P2.edz",5)]
    assert p.run_once()=="done"
    assert set(outputs(db))=={"P1","P2"}
    assert db.conn.execute("SELECT count(*) FROM member_parts").fetchone()[0]==3


def test_processor_reservation_blocks_download(setup):
    db,incoming,b,p=setup
    add_input(setup,1,"a.edz","edz",b"P1")
    db.scan_batch(-101,[(2,"b.edz","edz",5*GIB)],2)
    p.free_bytes=lambda:30*GIB
    assert p.claim()
    m=DownloadManager(db,None,incoming,free_bytes=lambda:30*GIB)
    assert m.claim() is None


def test_multipart_requires_all_volumes_and_integrity(setup):
    db,incoming,b,p=setup
    add_input(setup,1,"a.7z.001","volume",b"first")
    db.scan_batch(-101,[(2,"a.7z.002","volume",4)],2)
    db.conn.execute("INSERT INTO source_scan_status(chat_id,initial_complete) VALUES(-101,1)")
    m=DownloadManager(db,None,incoming,free_bytes=lambda:100*GIB)
    m.plan_volumes(-101,"a.7z",2)
    db.conn.execute("UPDATE volume_plan SET admitted=1")
    assert p.run_once() is None
    add_input(setup,2,"a.7z.002","volume",b"last")
    b.integrity_ok=False
    assert p.run_once()=="held"
    assert not b.extracted and not outputs(db)


def test_complete_multipart_processed_once(setup):
    db,incoming,b,p=setup
    add_input(setup,1,"a.7z.001","volume",b"first")
    add_input(setup,2,"a.7z.002","volume",b"last")
    db.conn.execute("INSERT INTO source_scan_status(chat_id,initial_complete) VALUES(-101,1)")
    m=DownloadManager(db,None,incoming,free_bytes=lambda:100*GIB)
    m.plan_volumes(-101,"a.7z",2)
    db.conn.execute("UPDATE volume_plan SET admitted=1")
    b.archive_members=[("P1.edz",2)]
    assert p.run_once()=="done"
    assert p.run_once() is None
    assert set(outputs(db))=={"P1"}

def test_legacy_verify_keeps_errors_fatal(monkeypatch):
    from edzbot.processor_v2 import ArchiveBackend
    import subprocess
    calls=[]
    def fake_run(command,**kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command,0,stdout=b"warn: example")
    monkeypatch.setattr(subprocess,"run",fake_run)
    ArchiveBackend().verify(Path("/tmp/example.edz"))
    assert calls==[["edzsplit","verify","/tmp/example.edz"]]
    def failed(command,**kwargs):
        return subprocess.CompletedProcess(command,4,stdout=b"error: missing manifest")
    monkeypatch.setattr(subprocess,"run",failed)
    with pytest.raises(ProcessingHeld,match="missing manifest"):
        ArchiveBackend().verify(Path("/tmp/example.edz"))

def test_held_member_records_diagnostic(setup):
    db,_,backend,p=setup
    add_input(setup,1,"a.edz","edz",b"P1")
    backend.bad="P1"
    assert p.run_once()=="held"
    assert "Invalid output" in db.conn.execute("SELECT reason FROM process_members").fetchone()[0]

@pytest.mark.parametrize("data,expected",[(b"P1,P1",["P1"]),(b"P1,P2,P1",["P1","P2"])])
def test_duplicate_packages_split_into_unique_parts(setup,data,expected):
    db,_,b,p=setup
    source=add_input(setup,1,"a.edz","edz",data)
    assert p.run_once()=="done"
    assert b.splits==expected
    assert set(outputs(db))==set(expected)
    assert all(Path(out["path"])!=source for out in outputs(db).values())

def test_archive_original_never_reads_manifest_and_skips_existing_name(setup,monkeypatch):
    from edzbot.filename_inventory_v2 import record_name,file_key
    from edzbot.cleanup_v2 import Cleanup
    db,incoming,b,p=setup
    db.bind_destination(-2001)
    db.conn.execute("INSERT INTO filename_inventory VALUES(-2001,10,1)")
    record_name(db,-2001,10,"P1.edz")
    p.preserve_archive=True
    p.destination_id=-2001
    add_input(setup,1,"a.7z","7z",b"archive")
    b.archive_members=[("P1.edz",2),("P2.edz",2)]
    def forbidden(*args): raise AssertionError("Do not inspect original EDZ")
    monkeypatch.setattr(b,"keys",forbidden)
    monkeypatch.setattr(b,"verify",forbidden)
    monkeypatch.setattr(b,"split_one",forbidden)
    assert p.run_once()=="done"
    assert b.extracted==["P2.edz"]
    assert set(outputs(db))=={file_key("P2.edz")}
    assert Path(outputs(db)[file_key("P2.edz")]["path"]).read_bytes()==b"P2"
    assert db.conn.execute("SELECT count(*) FROM archive_member_skips").fetchone()[0]==1
    record_name(db,-2001,11,"P2.edz")
    c=Cleanup(db,incoming,p.work,-2001,enabled=True,manifest_reader=forbidden)
    c.run_once()
    assert db.conn.execute("SELECT count(*) FROM cleanup_journal WHERE state='cleaned'").fetchone()[0]==2


def test_space_deferred_resumes_without_resplitting(setup,monkeypatch):
    db,_,b,p=setup
    add_input(setup,1,"a.edz","edz",b"P1,P2")
    real=b.split_one
    free=[100*GIB]
    p.free_bytes=lambda:free[0]
    def consume(path,key,target):
        out=real(path,key,target)
        if key=="P1":
            free[0]=p.reserve-1
        return out
    monkeypatch.setattr(b,"split_one",consume)
    assert p.run_once()=="queued"
    assert set(outputs(db))=={"P1"}
    assert db.conn.execute("SELECT state FROM process_members").fetchone()[0]=="queued"
    assert db.conn.execute("SELECT count(*) FROM process_reservation").fetchone()[0]==0
    assert p.run_once() is None
    free[0]=100*GIB
    assert p.run_once()=="done"
    assert b.splits==["P1","P2"]


def test_recover_exact_legacy_space_hold_only_after_admission(setup):
    db,_,b,p=setup
    add_input(setup,1,"a.edz","edz",b"P1,P2")
    b.bad="P2"
    assert p.run_once()=="held"
    db.conn.execute("UPDATE process_members SET reason='ProcessingHeld: Insufficient processing headroom'")
    b.bad=None
    p.free_bytes=lambda:p.reserve+p.budget-1
    assert p.run_once() is None
    assert db.conn.execute("SELECT state FROM jobs WHERE stage='process'").fetchone()[0]=="held"
    p.free_bytes=lambda:100*GIB
    assert p.run_once()=="done"
    assert b.splits.count("P1")==1
    assert set(outputs(db))=={"P1","P2"}


def test_real_error_hold_not_requeued(setup):
    db,_,b,p=setup
    add_input(setup,1,"a.edz","edz",b"P1")
    b.bad="P1"
    assert p.run_once()=="held"
    b.bad=None
    assert p.run_once() is None
    assert db.conn.execute("SELECT state FROM process_members").fetchone()[0]=="held"


def test_legacy_space_hold_with_other_member_error_remains_held(setup):
    db,_,b,p=setup
    add_input(setup,1,"a.7z","7z",b"archive")
    b.archive_members=[("P1.edz",2),("P2.edz",2)]
    job=p.claim()
    folder=p.work/str(job["id"])
    folder.mkdir()
    source,identity=p._input(job,folder)
    p._plan(job,source,identity)
    db.conn.execute("UPDATE process_members SET state='held',reason='ProcessingHeld: Insufficient processing headroom' WHERE ordinal=0")
    db.conn.execute("UPDATE process_members SET state='held',reason='ProcessingHeld: Invalid output' WHERE ordinal=1")
    p._release(job,"held")
    assert p.run_once() is None
    assert db.conn.execute("SELECT count(*) FROM process_members WHERE state='held'").fetchone()[0]==2


def test_direct_twenty_part_limit_releases_reservation(setup):
    db,_,b,p=setup
    keys=[f"P{i:02d}" for i in range(45)]
    source=add_input(setup,1,"many.edz","edz",",".join(keys).encode())
    assert p.run_once()=="queued"
    assert len(outputs(db))==20
    assert db.conn.execute("SELECT count(*) FROM process_reservation").fetchone()[0]==0
    assert source.exists()
    assert p.run_once()=="queued"
    assert len(outputs(db))==40
    assert p.run_once()=="done"
    assert b.splits==keys


def test_direct_drain_requires_real_cleanup_and_preserves_source(setup):
    from edzbot.cleanup_v2 import Cleanup, CleanupHeld
    db,incoming,b,p=setup
    dest=-2001
    db.bind_destination(dest)
    db.conn.execute("INSERT INTO inventory_progress(chat_id,cursor,snapshot,exhausted) VALUES(?,100,100,1)",(dest,))
    db.complete_inventory(dest,100,full_scan_verified=True)
    db.conn.execute("INSERT INTO publisher_accounts VALUES(1,101)")
    p.direct_drain=True
    p.destination_id=dest
    keys=[f"P{i:02d}" for i in range(21)]
    source=add_input(setup,1,"many.edz","edz",",".join(keys).encode())
    assert p.run_once()=="queued"
    assert p.run_once() is None
    rows=list(outputs(db).values())
    c=Cleanup(db,incoming,p.work,dest,enabled=True,
              manifest_reader=lambda path:tuple(path.read_text().split(",")))
    for i,row in enumerate(rows,1):
        token=f"token{i}"
        db.conn.execute("INSERT INTO publish VALUES(?,?,?,'posted',?,0)",
                        (row["part_key"],dest,row["id"],token))
        db.conn.execute("INSERT INTO publish_attempts(token,slot,stage,candidate_message_id,started_at) VALUES(?,1,'posted',?,0)",(token,i))
        db.conn.execute("INSERT INTO receipts VALUES(?,?,?,'upload')",(dest,i,row["part_key"]))
    # A posted flag/receipt without proof must not unlock cleanup or processing.
    with pytest.raises(CleanupHeld):
        c.clean(rows[0]["path"])
    assert p.run_once() is None
    for i,row in enumerate(rows,1):
        path=Path(row["path"])
        db.conn.execute("INSERT INTO upload_proofs VALUES(?,?,?,?,?)",
                        (dest,i,row["part_key"],row["sha256"],path.stat().st_size))
    assert p.run_once() is None
    for row in rows[:-1]:
        assert c.clean(row["path"])=="cleaned"
    assert p.run_once() is None
    assert c.clean(rows[-1]["path"])=="cleaned"
    assert source.exists()
    with pytest.raises(CleanupHeld):
        c.clean(source)
    assert p.run_once()=="done"
    assert b.splits==keys
    assert source.exists()


def test_direct_batch_soft_byte_limit(setup,monkeypatch):
    import edzbot.processor_v2 as mod
    db,_,b,p=setup
    monkeypatch.setattr(mod,"DIRECT_BATCH_BYTES",2)
    add_input(setup,1,"a.edz","edz",b"P1,P2,P3")
    assert p.run_once()=="queued"
    assert b.splits==["P1"]
    assert p.run_once()=="queued"
    assert p.run_once()=="done"
    assert b.splits==["P1","P2","P3"]


def test_direct_batch_soft_time_limit(setup,monkeypatch):
    import edzbot.processor_v2 as mod
    db,_,b,p=setup
    monkeypatch.setattr(mod,"DIRECT_BATCH_SECONDS",0)
    add_input(setup,1,"a.edz","edz",b"P1,P2")
    assert p.run_once()=="queued"
    assert p.run_once()=="done"
    assert b.splits==["P1","P2"]


def test_single_direct_recovery_does_not_wait_for_parent_cleanup(setup):
    db,_,b,p=setup
    p.direct_drain=True
    source=add_input(setup,1,"one.edz","edz",b"P1")
    assert p.run_once()=="done"
    # Simulate interruption after durable registration but before final member commit.
    db.conn.execute("UPDATE process_members SET state='queued'")
    db.conn.execute("UPDATE jobs SET state='queued' WHERE stage='process'")
    assert p.run_once()=="done"
    assert source.exists() and not b.splits


def test_direct_drain_does_not_change_archive_batch_limit(setup):
    db,_,b,p=setup
    p.direct_drain=True
    add_input(setup,1,"a.7z","7z",b"archive")
    b.archive_members=[(f"P{i:02d}.edz",3) for i in range(23)]
    assert p.run_once()=="queued"
    assert len(b.extracted)==20
    assert p.run_once()=="done"
    assert len(b.extracted)==23
