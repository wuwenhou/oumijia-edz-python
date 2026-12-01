"""Offline acceptance of the complete state hand-off, not a live Telegram test."""
import asyncio
import hashlib
from types import SimpleNamespace as NS

from edzbot.state_v2 import StateV2
from edzbot.source_scanner import SourceScanner
from edzbot.destination_inventory import DestinationInventory
from edzbot.download_manager import DownloadManager,RemoteDocument,GIB
from edzbot.processor_v2 import Processor
from edzbot.publisher_v2 import Publisher,RemoteReceipt,set_publish_enabled
from edzbot.cleanup_v2 import Cleanup
from edzbot.supervisor_v2 import Supervisor,InstanceLock
from edzbot.control_v2 import Control

SRC=-100111
DEST=-100222
CONTROL=-100333

class Remote:
    def __init__(self):
        self.source=NS(id=1,chat_id=SRC,document=NS(id=123,size=2),file=NS(name="Siemens.edz"))
        self.posted={}
        self.tokens={}
    async def get_messages(self,chat,*,limit=None,ids=None):
        if chat==SRC:
            return self.source if ids else [self.source]
        return []
    async def iter_messages(self,chat,*,min_id,max_id,reverse):
        if chat==SRC and min_id<1<max_id:
            yield self.source
    async def inspect(self,chat,mid):
        assert (chat,mid)==(SRC,1)
        return RemoteDocument(123,"Siemens.edz",2)
    async def chunks(self,chat,mid,doc,offset):
        assert (chat,mid,doc)==(SRC,1,123)
        yield b"P1"[offset:]
    async def send(self,dest,path,token):
        assert dest==DEST
        data=path.read_bytes()
        mid=len(self.posted)+1
        self.posted[mid]=RemoteReceipt(dest,mid,data.decode(),hashlib.sha256(data).hexdigest(),len(data))
        self.tokens[token]=mid
        return mid
    async def verify(self,dest,mid):
        return self.posted[mid]
    async def find(self,dest,token):
        return self.tokens.get(token)

class SinglePartBackend:
    def keys(self,path):
        return (path.read_text(),)
    def verify(self,path):
        assert path.read_bytes()==b"P1"

def test_integrated_offline_pipeline(tmp_path):
    incoming=tmp_path/"incoming"; incoming.mkdir()
    work=tmp_path/"work"; work.mkdir()
    db=StateV2(tmp_path/"state-v2.sqlite3")
    remote=Remote()
    async def no_document(message):
        raise AssertionError("Empty destination expected")
    async def run(supervisor):
        db.add_source(SRC)
        db.bind_destination(DEST)
        await SourceScanner(db,remote).scan(SRC)
        assert (await DestinationInventory(db,remote,no_document).scan(DEST)).complete
        control=Control(db,chat_id=CONTROL,admins=[99],destination_id=DEST,resolver=None,resume=supervisor.resume)
        a=Publisher(db,remote,slot=1,account_id=101,destination_id=DEST,roots=[incoming,work],
                    max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),))
        b=Publisher(db,remote,slot=2,account_id=102,destination_id=DEST,roots=[incoming,work],
                    max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),))
        cpub=Publisher(db,remote,slot=3,account_id=103,destination_id=DEST,roots=[incoming,work],
                    max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),))
        dpub=Publisher(db,remote,slot=4,account_id=104,destination_id=DEST,roots=[incoming,work],
                    max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),))
        set_publish_enabled(db,DEST,True)
        download=DownloadManager(db,remote,incoming,free_bytes=lambda:100*GIB)
        assert download.claim() is None
        assert await control.handle(CONTROL,99,1,"/resume")=="RESUMED (upload policy unchanged)"
        assert await download.run_once() is True
        proc=Processor(db,incoming,work,backend=SinglePartBackend(),free_bytes=lambda:100*GIB)
        assert proc.run_once()=="done"
        assert sorted(str(x) for x in await asyncio.gather(a.run_once(),b.run_once(),cpub.run_once(),dpub.run_once()))==["None","None","None","posted"]
        assert len(remote.posted)==1
        c=Cleanup(db,incoming,work,DEST,enabled=True,manifest_reader=lambda p:(p.read_text(),))
        assert len(c.run_once())==1
        assert db.conn.execute("SELECT count(*) FROM cleanup_journal WHERE state='cleaned'").fetchone()[0]==1
        assert db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0]==1
        assert await control.handle(CONTROL,99,2,"/pause_upload")=="UPLOAD_DISABLED"
    try:
        with InstanceLock(tmp_path/"runtime.lock") as lock:
            supervisor=Supervisor(db,lock)
            supervisor.startup()
            asyncio.run(run(supervisor))
    finally:
        db.close()
