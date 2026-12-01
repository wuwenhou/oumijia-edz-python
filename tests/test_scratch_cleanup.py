import hashlib
import os
from pathlib import Path

import pytest

from edzbot.scratch_cleanup import ScratchCleaner, TTL_SECONDS
from edzbot.state_v2 import StateV2


NOW=2_000_000_000


@pytest.fixture
def system(tmp_path):
    db=StateV2(tmp_path/"state.sqlite3")
    db.add_source(-101)
    db.scan_batch(-101,[(1,"source.edz","edz",2)],1)
    dl=db.claim_job("download")
    source=tmp_path/"source.edz"
    source.write_bytes(b"P1")
    db.finish_job(dl["id"],dl["token"],str(source))
    db.queue_process(-101,1)
    job=db.claim_job("process")
    work=tmp_path/"work"
    attempt=work/str(job["id"])/("member-0-"+"a"*32)
    attempt.mkdir(parents=True)
    split=attempt/"split-0"
    split.mkdir()
    (split/"part.txt").write_text("P1")
    out=split/"out.edz"
    out.write_bytes(b"P1")
    sha=hashlib.sha256(b"P1").hexdigest()
    db.finish_processing(job["id"],job["token"],[("P1",str(out),sha)])
    db.conn.execute("INSERT INTO process_plan VALUES(?,?,1)",(job["id"],sha))
    db.conn.execute("INSERT INTO process_members(job_id,ordinal,name,size_bytes,state) VALUES(?,0,'@direct',2,'done')",(job["id"],))
    oid=db.conn.execute("SELECT id FROM outputs").fetchone()[0]
    db.conn.execute("INSERT INTO member_parts VALUES(?,0,'P1',?)",(job["id"],oid))
    yield db,work,attempt,out,job["id"],sha
    db.close()


def age(path,seconds):
    for p in [*path.rglob("*"),path]:
        if not p.is_symlink():
            os.utime(p,(NOW-seconds,NOW-seconds))


def sweep(system):
    db,work,*_=system
    return ScratchCleaner(db,work,enabled=True,clock=lambda:NOW).sweep()


def test_young_scratch_preserved(system):
    _,_,attempt,out,*_=system
    age(attempt,TTL_SECONDS-1)
    assert sweep(system)=={}
    assert (out.parent/"part.txt").exists()


def test_expired_scratch_preserves_registered_output(system):
    _,_,attempt,out,*_=system
    age(attempt,TTL_SECONDS+1)
    assert sweep(system)=={str(attempt):1}
    assert out.read_bytes()==b"P1"
    assert not (out.parent/"part.txt").exists()


def test_cleaned_output_allows_entire_attempt_removal(system):
    db,_,attempt,out,_,sha=system
    st=out.stat()
    out.unlink()
    db.conn.execute("INSERT INTO cleanup_journal VALUES(?,?,?,?,?,'cleaned',NULL,?)",
                    (str(out),sha,st.st_size,st.st_dev,st.st_ino,NOW))
    age(attempt,TTL_SECONDS+1)
    assert sweep(system)=={str(attempt):1}
    assert not attempt.exists()


def test_held_member_and_active_processor_are_protected(system):
    db,_,attempt,out,job,_=system
    age(attempt,TTL_SECONDS+1)
    db.conn.execute("UPDATE process_members SET state='held' WHERE job_id=?",(job,))
    assert sweep(system)=={}
    db.conn.execute("UPDATE process_members SET state='done' WHERE job_id=?",(job,))
    db.conn.execute("UPDATE jobs SET state='active',token='live' WHERE id=?",(job,))
    assert sweep(system)=={}
    assert (out.parent/"part.txt").exists()


def test_missing_or_changed_output_blocks_scratch_removal(system):
    _,_,attempt,out,*_=system
    out.write_bytes(b"XX")
    age(attempt,TTL_SECONDS+1)
    assert sweep(system)=={}
    out.unlink()
    age(attempt,TTL_SECONDS+1)
    assert sweep(system)=={}
    assert (out.parent/"part.txt").exists()


def test_links_and_unrecognized_directories_are_not_removed(system,tmp_path):
    _,work,attempt,out,*_=system
    outside=tmp_path/"outside"
    outside.write_bytes(b"keep")
    (attempt/"link").symlink_to(outside)
    unknown=work/"unknown"
    unknown.mkdir()
    (unknown/"scratch").write_bytes(b"keep")
    age(attempt,TTL_SECONDS+1)
    age(unknown,TTL_SECONDS+1)
    assert sweep(system)=={}
    assert outside.read_bytes()==b"keep" and (unknown/"scratch").exists()
    assert (out.parent/"part.txt").exists()
