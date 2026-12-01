import asyncio
import shutil
from pathlib import Path
from types import SimpleNamespace as NS
from zipfile import ZipFile
from io import BytesIO

import pytest

from edzbot.inventory_verifier_v2 import InventoryVerifier
from edzbot.download_manager import RemoteDocument
from edzbot.destination_inventory import DestinationInventory
from edzbot.state_v2 import StateV2, StateError

DEST=-100456


class Remote:
    def __init__(self,data=b"abc"):
        self.data=data
        self.msg=NS(id=1,chat_id=DEST,document=NS(id=7,size=len(data)),file=NS(name="wrong.edz"))
        self.calls=0
        self.change=False
        self.truncated=False
        self.offsets=[]

    async def inspect(self,chat,mid):
        assert (chat,mid)==(DEST,1)
        self.calls+=1
        return RemoteDocument(8 if self.change and self.calls>1 else 7,"wrong.edz",len(self.data))

    async def chunks(self,chat,mid,doc_id,offset):
        assert (chat,mid,doc_id)==(DEST,1,7)
        self.offsets.append(offset)
        yield self.data[:-1] if self.truncated else self.data

    async def get_messages(self,chat,*,limit=None,ids=None):
        assert chat==DEST
        return self.msg if ids else [self.msg]

    async def iter_messages(self,chat,*,min_id,max_id,reverse):
        assert chat==DEST
        if min_id<1<max_id:
            yield self.msg


def setup(tmp_path,remote,**kwargs):
    return InventoryVerifier(remote,DEST,tmp_path/"scratch",
        free_bytes=lambda:1000,reserve=100,reader=lambda p:("REAL.P1",),**kwargs)


def test_verification_uses_actual_bytes_and_cleans_temp(tmp_path):
    r=Remote()
    v=setup(tmp_path,r)
    def reader(path):
        assert path.read_bytes()==r.data
        assert path.name=="document.edz"
        return ("REAL.P1",)
    v.reader=reader
    assert asyncio.run(v(r.msg))==("REAL.P1",)
    assert r.offsets==[0]
    assert not list(v.scratch.iterdir())


def test_no_space_does_not_download(tmp_path):
    r=Remote()
    v=setup(tmp_path,r)
    v.free_bytes=lambda:102
    with pytest.raises(OSError):
        asyncio.run(v(r.msg))
    assert r.calls==0 and not r.offsets


def test_oversize_is_rejected(tmp_path):
    r=Remote()
    v=setup(tmp_path,r,max_bytes=2)
    with pytest.raises(ValueError):
        asyncio.run(v(r.msg))
    assert r.calls==0


def test_truncated_stream_preserves_no_receipt(tmp_path):
    r=Remote()
    r.truncated=True
    v=setup(tmp_path,r)
    with pytest.raises(OSError):
        asyncio.run(v(r.msg))
    assert not list(v.scratch.iterdir())


def test_changed_document_not_verified(tmp_path):
    r=Remote()
    r.change=True
    v=setup(tmp_path,r)
    with pytest.raises(StateError):
        asyncio.run(v(r.msg))
    assert not list(v.scratch.iterdir())


def test_inventory_records_verified_keys_not_filename(tmp_path):
    r=Remote()
    v=setup(tmp_path,r)
    db=StateV2(tmp_path/"state.sqlite3")
    try:
        db.bind_destination(DEST)
        result=asyncio.run(DestinationInventory(db,r,v).scan(DEST))
        assert result.complete
        assert db.conn.execute("SELECT part_key FROM receipts").fetchone()[0]=="REAL.P1"
        assert db.conn.execute("SELECT enabled FROM publish_policy").fetchone()[0]==0
    finally:
        db.close()


@pytest.mark.skipif(shutil.which("7z") is None,reason="Real 7z integration requires installed 7z")
def test_real_7z_manifest_from_downloaded_edz(tmp_path):
    b=BytesIO()
    with ZipFile(b,"w") as z:
        z.writestr("manifest.xml",'<manifest><package type="part" key="SIE.TEST"/></manifest>')
    r=Remote(b.getvalue())
    v=InventoryVerifier(r,DEST,tmp_path/"scratch",reserve=0)
    assert asyncio.run(v(r.msg))==("SIE.TEST",)
    assert not list(v.scratch.iterdir())
