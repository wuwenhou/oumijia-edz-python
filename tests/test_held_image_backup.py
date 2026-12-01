import datetime as dt
import json

import pytest

from edzbot.held_export import HeldExporter, ExportDeferred
from edzbot.state_v2 import StateV2
from scripts.image_backup_host import cycle, ImageBackupError

GIB=1024**3
A="sha256:"+"a"*64
B="sha256:"+"b"*64
C="sha256:"+"c"*64
D="sha256:"+"d"*64
NOW=dt.datetime(2026,12,2,tzinfo=dt.timezone.utc)


@pytest.fixture
def held(tmp_path):
    db=StateV2(tmp_path/"state.sqlite3")
    db.add_source(-101)
    db.scan_batch(-101,[(1,"bad.edz","edz",6)],1)
    job=db.claim_job("download")
    db.hold_job(job["id"],job["token"])
    incoming=tmp_path/"incoming"; incoming.mkdir()
    work=tmp_path/"work"; work.mkdir()
    output=tmp_path/"held"; output.mkdir()
    folder=incoming/str(job["id"]); folder.mkdir()
    f=folder/"download.partial"; f.write_bytes(b"abc")
    db.conn.execute("UPDATE runtime_control SET paused=1")
    export=HeldExporter(db,incoming,work,output,free_bytes=lambda:100*GIB)
    yield db,export,f,output
    db.close()


def test_held_export_copy_and_manifest(held):
    db,export,src,root=held
    result=export.run_once()[0]
    case=root/"source_101_msg_1"
    copy=case/result["files"][0]["path"]
    assert copy.read_bytes()==src.read_bytes()==b"abc"
    assert json.loads((case/"manifest.json").read_text())["jobs"][0]["state"]=="held"
    assert export.run_once()[0]["files"]==result["files"]
    assert len(list(case.rglob("download.partial")))==1
    assert src.exists()


def test_low_disk_preserves_source_and_metadata(held):
    db,export,src,root=held
    export.free_bytes=lambda:20*GIB
    row=export.run_once()[0]
    assert not row["files"] and row["deferred"]
    assert src.read_bytes()==b"abc"
    assert (root/"source_101_msg_1"/"manifest.json").exists()


def test_requires_pause_and_drain(held):
    db,export,src,root=held
    db.conn.execute("UPDATE runtime_control SET paused=0")
    with pytest.raises(ExportDeferred):
        export.run_once()
    db.conn.execute("UPDATE runtime_control SET paused=1")
    db.conn.execute("UPDATE jobs SET state='active',token='busy'")
    with pytest.raises(ExportDeferred):
        export.run_once()
    assert not list(root.iterdir())


def test_never_follows_links(held,tmp_path):
    db,export,src,root=held
    other=tmp_path/"other"; other.write_bytes(b"private")
    (src.parent/"link").symlink_to(other)
    result=export.run_once()[0]
    assert len(result["files"])==1
    assert not list(root.rglob("link"))


def test_new_evidence_keeps_prior_snapshot(held):
    db,export,src,root=held
    first=export.run_once()[0]["files"][0]["path"]
    src.write_bytes(b"changed")
    second=export.run_once()[0]["files"][0]["path"]
    assert first!=second
    case=root/"source_101_msg_1"
    assert (case/first).read_bytes()==b"abc"
    assert (case/second).read_bytes()==b"changed"


class FakeDocker:
    def __init__(self):
        self.ids={"edz":A,"opencode":B}
        self.calls=[]
        self.fail=False

    def deployed(self,name):
        return self.ids[name]

    def platform(self,image):
        return "linux/amd64"

    def publish(self,image,ref):
        self.calls.append((image,ref))
        if self.fail and image==B:
            raise ImageBackupError("offline")
        return C if image==A else D


def test_monthly_two_images_and_idempotence(tmp_path):
    d=FakeDocker()
    result=cycle(d,d.ids,tmp_path,"wuwenhou",now=NOW)
    assert len(d.calls)==2
    assert result["images"]["edz"]["restore"].endswith("@"+C)
    assert "2026-12-" in d.calls[0][1]
    assert cycle(d,d.ids,tmp_path,"wuwenhou",now=NOW)==result
    assert len(d.calls)==2


def test_image_retry_keeps_completed_backup(tmp_path):
    d=FakeDocker(); d.fail=True
    with pytest.raises(ImageBackupError):
        cycle(d,d.ids,tmp_path,"wuwenhou",now=NOW)
    d.fail=False
    assert cycle(d,d.ids,tmp_path,"wuwenhou",now=NOW)["images"]["opencode"]["digest"]==D
    assert [x[0] for x in d.calls]==[A,B,B]


def test_unapproved_image_never_pushed(tmp_path):
    d=FakeDocker()
    with pytest.raises(ImageBackupError):
        cycle(d,{"edz":B,"opencode":B},tmp_path,"wuwenhou",now=NOW)
    assert not d.calls


def test_next_month_creates_new_tags(tmp_path):
    d=FakeDocker()
    cycle(d,d.ids,tmp_path,"wuwenhou",now=NOW)
    cycle(d,d.ids,tmp_path,"wuwenhou",now=dt.datetime(2027,1,2,tzinfo=dt.timezone.utc))
    assert len(d.calls)==4 and "2027-01-" in d.calls[-1][1]


def test_incomplete_month_refuses_changed_approval(tmp_path):
    d=FakeDocker(); d.fail=True
    with pytest.raises(ImageBackupError):
        cycle(d,d.ids,tmp_path,"wuwenhou",now=NOW)
    d.fail=False
    with pytest.raises(ImageBackupError):
        cycle(d,{"edz":A,"opencode":C},tmp_path,"wuwenhou",now=NOW)
    assert len(d.calls)==2
