import asyncio
import hashlib
from pathlib import Path
import pytest

from edzbot.download_manager import DownloadManager, DownloadHeld, RemoteDocument, GIB
from edzbot.state_v2 import StateV2


class FakeRemote:
    def __init__(self, docs):
        self.docs=docs
        self.offsets=[]
        self.fail=False
        self.identity=1

    async def inspect(self, chat, mid):
        name,data=self.docs[mid]
        return RemoteDocument(self.identity,name,len(data))

    async def chunks(self, chat, mid, doc_id, offset):
        assert doc_id==self.identity
        self.offsets.append(offset)
        data=self.docs[mid][1]
        for i in range(offset,len(data),2):
            yield data[i:i+2]
            if self.fail:
                raise ConnectionError("offline")


@pytest.fixture
def db(tmp_path):
    s=StateV2(tmp_path/"state.sqlite3")
    # The fixture models a running supervisor after explicit operator resume.
    s.conn.execute("UPDATE runtime_control SET paused=0 WHERE id=1")
    s.add_source(-101)
    yield s
    s.close()


def catalog(db, files):
    db.scan_batch(-101,files,max(r[0] for r in files))


def manager(db,tmp_path,docs=None,free=100*GIB):
    return DownloadManager(db,FakeRemote(docs or {}),tmp_path/"incoming",
                           free_bytes=lambda:free)


def test_brand_priority_and_three_claims(db,tmp_path):
    catalog(db,[(1,"other.edz","edz",1),(2,"Festo.edz","edz",50),(3,"Siemens-big.edz","edz",100),(4,"SIE-small.edz","edz",10)])
    m=manager(db,tmp_path)
    assert [m.claim()["message_id"] for _ in range(3)]==[4,3,2]
    assert m.claim() is None


def test_disk_reservation(db,tmp_path):
    catalog(db,[(1,"a.edz","edz",6*GIB),(2,"b.edz","edz",6*GIB)])
    m=manager(db,tmp_path,free=38*GIB)
    assert m.claim()
    assert m.claim() is None


def test_file_download_and_processing_queue(db,tmp_path):
    data=b"abcdef"
    catalog(db,[(1,"a.edz","edz",len(data))])
    m=manager(db,tmp_path,{1:("a.edz",data)})
    assert asyncio.run(m.run_once()) is True
    row=db.conn.execute("SELECT * FROM jobs WHERE stage='download'").fetchone()
    assert row["state"]=="done" and Path(row["path"]).read_bytes()==data
    assert db.conn.execute("SELECT final_sha FROM download_state").fetchone()[0]==hashlib.sha256(data).hexdigest()
    assert db.conn.execute("SELECT state FROM jobs WHERE stage='process'").fetchone()[0]=="queued"


def test_resume_verified_partial(db,tmp_path):
    data=b"abcdef"
    catalog(db,[(1,"a.edz","edz",len(data))])
    m=manager(db,tmp_path,{1:("a.edz",data)})
    m.adapter.fail=True
    assert asyncio.run(m.run_once()) is False
    state=db.conn.execute("SELECT * FROM download_state").fetchone()
    assert state["durable_bytes"]==2
    db.conn.execute("UPDATE download_state SET retry_at=0")
    m.adapter.fail=False
    assert asyncio.run(m.run_once()) is True
    assert m.adapter.offsets==[0,2]


def test_changed_remote_is_held(db,tmp_path):
    catalog(db,[(1,"a.edz","edz",6)])
    m=manager(db,tmp_path,{1:("a.edz",b"abcdef")})
    m.adapter.fail=True
    assert asyncio.run(m.run_once()) is False
    db.conn.execute("UPDATE download_state SET retry_at=0")
    m.adapter.identity=2
    assert asyncio.run(m.run_once()) is False
    assert db.conn.execute("SELECT state FROM jobs").fetchone()[0]=="held"


def test_corrupt_partial_is_held(db,tmp_path):
    catalog(db,[(1,"a.edz","edz",6)])
    m=manager(db,tmp_path,{1:("a.edz",b"abcdef")})
    m.adapter.fail=True
    assert asyncio.run(m.run_once()) is False
    p=tmp_path/"incoming"/"1"/"download.partial"
    p.write_bytes(b"xx")
    db.conn.execute("UPDATE download_state SET retry_at=0")
    assert asyncio.run(m.run_once()) is False
    assert db.conn.execute("SELECT state FROM jobs").fetchone()[0]=="held"


def test_truncate_uncommitted_tail(db,tmp_path):
    catalog(db,[(1,"a.edz","edz",6)])
    m=manager(db,tmp_path,{1:("a.edz",b"abcdef")})
    m.adapter.fail=True
    assert asyncio.run(m.run_once()) is False
    p=tmp_path/"incoming"/"1"/"download.partial"
    with p.open("ab") as f: f.write(b"bad")
    db.conn.execute("UPDATE download_state SET retry_at=0")
    m.adapter.fail=False
    assert asyncio.run(m.run_once()) is True
    assert (p.parent/"a.edz").read_bytes()==b"abcdef"


def test_oversize_and_missing_volume_plan(db,tmp_path):
    catalog(db,[(1,"huge.7z","7z",151*GIB),(2,"a.7z.001","volume",1)])
    m=manager(db,tmp_path)
    assert m.claim() is None
    assert db.conn.execute("SELECT state FROM jobs WHERE message_id=1").fetchone()[0]=="held"


def test_group_cap_and_gaps(db,tmp_path):
    catalog(db,[(1,"a.7z.001","volume",76*GIB),(2,"a.7z.002","volume",75*GIB),(3,"b.7z.001","volume",1),(4,"b.7z.003","volume",1)])
    db.conn.execute("INSERT INTO source_scan_status(chat_id,initial_complete) VALUES(-101,1)")
    m=manager(db,tmp_path)
    with pytest.raises(DownloadHeld): m.plan_volumes(-101,"a.7z",2)
    with pytest.raises(DownloadHeld): m.plan_volumes(-101,"b.7z",3)
    assert m.claim() is None


def test_group_capacity_reservation(db,tmp_path):
    catalog(db,[(1,"SIE.7z.001","volume",6*GIB),(2,"SIE.7z.002","volume",6*GIB),(3,"z.edz","edz",1*GIB)])
    db.conn.execute("INSERT INTO source_scan_status(chat_id,initial_complete) VALUES(-101,1)")
    m=manager(db,tmp_path,free=39*GIB)
    m.plan_volumes(-101,"SIE.7z",2)
    assert m.claim()["message_id"]==3
    assert m.claim() is None
    m.free_bytes=lambda:41*GIB
    assert m.claim()["message_id"]==1
    assert m.claim()["message_id"]==2
    assert m.claim() is None


def test_rename_before_commit_recovery(db,tmp_path):
    catalog(db,[(1,"a.edz","edz",6)])
    m=manager(db,tmp_path,{1:("a.edz",b"abcdef")})
    job=m.claim()
    original=m._finish
    def crash(*args):
        raise KeyboardInterrupt()
    m._finish=crash
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(m.execute(job))
    assert (tmp_path/"incoming"/"1"/"a.edz").exists()
    db.recover_exclusive()
    m._finish=original
    assert asyncio.run(m.run_once()) is True
    assert m.adapter.offsets==[0]


def test_floodwait_blocks_new_claims(db,tmp_path):
    class FloodWaitError(Exception):
        seconds=120
    catalog(db,[(1,"a.edz","edz",6),(2,"b.edz","edz",6)])
    m=manager(db,tmp_path,{1:("a.edz",b"abcdef"),2:("b.edz",b"abcdef")})
    async def inspect(*args):
        raise FloodWaitError()
    m.adapter.inspect=inspect
    assert asyncio.run(m.run_once()) is False
    assert m.claim() is None
    assert db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()[0]>m.clock()


def test_150_gib_boundary_and_dynamic_admission(db,tmp_path):
    from edzbot.limits_v2 import MAX_GROUP, PROCESS_HEADROOM
    assert MAX_GROUP==150*GIB
    assert PROCESS_HEADROOM==8*GIB
    catalog(db,[(1,"Siemens-a.7z","7z",150*GIB),(2,"Siemens-b.7z","7z",150*GIB),
                (3,"other.7z","7z",151*GIB),(4,"Festo.7z","7z",27*GIB)])
    m=manager(db,tmp_path,free=205*GIB)
    assert m.claim()["message_id"]==1
    assert m.claim()["message_id"]==4
    assert m.claim() is None
    assert db.conn.execute("SELECT state FROM jobs WHERE message_id=2").fetchone()[0]=="queued"
    assert db.conn.execute("SELECT state FROM jobs WHERE message_id=3").fetchone()[0]=="held"


def test_multipart_exactly_150_gib_can_be_admitted(db,tmp_path):
    catalog(db,[(1,"a.7z.001","volume",75*GIB),(2,"a.7z.002","volume",75*GIB)])
    db.conn.execute("INSERT INTO source_scan_status(chat_id,initial_complete) VALUES(-101,1)")
    m=manager(db,tmp_path,free=178*GIB)
    m.plan_volumes(-101,"a.7z",2)
    assert m.claim()["message_id"]==1
    assert m.claim()["message_id"]==2
    assert m.claim() is None
