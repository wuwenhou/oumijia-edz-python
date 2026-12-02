import asyncio
from pathlib import Path
from types import SimpleNamespace
import pytest

from edzbot.destination_inventory import DestinationInventory, verified_manifest_keys
from edzbot.state_v2 import StateV2, StateError

CHAT = -2001


class Message:
    def __init__(self, mid, name=None):
        self.id = mid
        self.document = SimpleNamespace(size=100) if name else None
        self.file = SimpleNamespace(name=name)

    @property
    def text(self):
        raise AssertionError("No text or caption access")

    message = raw_text = caption = text


class FakeTelegram:
    def __init__(self, items):
        self.items = items
        self.fail = None
        self.append = None

    async def get_messages(self, chat, *, limit=None, ids=None):
        assert chat == CHAT
        if ids is not None:
            return next((m for m in self.items if m.id == ids),None)
        result = self.items[-limit:]
        if self.append:
            self.items.append(self.append)
            self.append = None
        return result

    async def iter_messages(self, chat, *, min_id, max_id, reverse):
        assert chat==CHAT and reverse
        for m in self.items:
            if min_id < m.id < max_id:
                if m.id==self.fail:
                    raise ConnectionError("offline")
                yield m


@pytest.fixture
def db(tmp_path):
    s=StateV2(tmp_path/"v2.sqlite3")
    s.bind_destination(CHAT)
    yield s
    s.close()


def gate(db):
    return db.conn.execute("SELECT complete FROM destination WHERE chat_id=?",(CHAT,)).fetchone()[0]


def keys(db):
    return {r[0] for r in db.conn.execute("SELECT part_key FROM receipts")}


def test_manifest_not_filename(db):
    async def verify(m):
        return ("REAL.PART",)
    inv=DestinationInventory(db,FakeTelegram([Message(1),Message(2,"wrong.edz"),Message(3,"other.pdf")]),verify)
    with pytest.raises(StateError):
        db.claim_publish(CHAT)
    result=asyncio.run(inv.scan(CHAT))
    assert result.complete and gate(db)==1
    assert result.cursor==3 and keys(db)=={"REAL.PART"}


def test_resume_after_network_loss(db):
    async def verify(m):
        return (f"P.{m.id}",)
    client=FakeTelegram([Message(i,"x.edz") for i in range(1,4)])
    client.fail=2
    with pytest.raises(ConnectionError):
        asyncio.run(DestinationInventory(db,client,verify).scan(CHAT))
    assert gate(db)==0 and keys(db)=={"P.1"}
    assert db.conn.execute("SELECT cursor FROM inventory_progress").fetchone()[0]==1
    client.fail=None
    assert asyncio.run(DestinationInventory(db,client,verify).scan(CHAT)).complete
    assert keys(db)=={"P.1","P.2","P.3"}


def test_unresolved_blocks_and_retry(db):
    good=[False]
    async def verify(m):
        if m.id==1 and not good[0]:
            raise ValueError("invalid manifest")
        return (f"P.{m.id}",)
    inv=DestinationInventory(db,FakeTelegram([Message(1,"a.edz"),Message(2,"b.edz")]),verify)
    result=asyncio.run(inv.scan(CHAT))
    assert not result.complete and result.unresolved==1 and keys(db)=={"P.2"}
    with pytest.raises(StateError):
        db.claim_publish(CHAT)
    good[0]=True
    assert asyncio.run(inv.retry_unresolved(CHAT,1))
    assert asyncio.run(inv.scan(CHAT)).complete
    assert keys(db)=={"P.1","P.2"}


def test_new_post_during_scan(db):
    async def verify(m):
        return (f"P.{m.id}",)
    client=FakeTelegram([Message(1,"a.edz")])
    client.append=Message(2,"b.edz")
    inv=DestinationInventory(db,client,verify)
    assert not asyncio.run(inv.scan(CHAT)).complete
    assert gate(db)==0
    assert asyncio.run(inv.scan(CHAT)).complete
    assert keys(db)=={"P.1","P.2"}


def test_unsupported_archive_is_held(db):
    async def verify(m):
        raise AssertionError("Not EDZ")
    inv=DestinationInventory(db,FakeTelegram([Message(1,"a.7z")]),verify)
    result=asyncio.run(inv.scan(CHAT))
    assert result.unresolved==1 and not result.complete


def test_duplicate_and_empty_part_rejected(db):
    async def verify(m):
        return ("",) if m.id==1 else ("P","P")
    result=asyncio.run(DestinationInventory(db,FakeTelegram([Message(1,"a.edz"),Message(2,"b.edz")]),verify).scan(CHAT))
    assert result.unresolved==2 and not result.complete and not keys(db)


def test_existing_part_blocks_auto_publish(db):
    async def verify(m):
        return ("P.1",)
    assert asyncio.run(DestinationInventory(db,FakeTelegram([Message(1,"a.edz")]),verify).scan(CHAT)).complete
    db.add_source(-1001)
    db.scan_batch(-1001,[(1,"another.edz","edz",100)],1)
    job=db.claim_job("download")
    db.finish_job(job["id"],job["token"],"/tmp/input")
    db.queue_process(-1001,1)
    job=db.claim_job("process")
    db.finish_processing(job["id"],job["token"],[("P.1","/tmp/output","a"*64)])
    assert db.claim_publish(CHAT) is None


def test_manifest_parser(monkeypatch):
    from edzbot.archive import Member,Inspection
    import edzbot.destination_inventory as inv
    m=Member("manifest.xml",100)
    monkeypatch.setattr(inv,"list_members",lambda *a,**kw: Inspection([m],100,[]))
    monkeypatch.setattr(inv,"read_member",lambda *a,**kw: b'<manifest><package type="part" key="SIE.P1"/><package type="manufacturer" key="X"/></manifest>')
    assert verified_manifest_keys(Path("wrong.edz"))==("SIE.P1",)
    monkeypatch.setattr(inv,"read_member",lambda *a,**kw: b'<manifest><package type="part" key=""/></manifest>')
    with pytest.raises(ValueError):
        verified_manifest_keys(Path("wrong.edz"))


def test_empty_history(db):
    async def verify(m):
        raise AssertionError("No file")
    result=asyncio.run(DestinationInventory(db,FakeTelegram([]),verify).scan(CHAT))
    assert result.complete and result.cursor==0

def test_source_manifest_duplicate_packages_preserved_for_planning(monkeypatch):
    from edzbot.archive import Member,Inspection
    import edzbot.destination_inventory as inv
    m=Member("manifest.xml",100)
    monkeypatch.setattr(inv,"list_members",lambda *a,**kw: Inspection([m],100,[]))
    monkeypatch.setattr(inv,"read_member",lambda *a,**kw: b'<manifest><package type="part" key="A"/><package type="part" key="A"/></manifest>')
    with pytest.raises(ValueError,match="Duplicate Part"):
        verified_manifest_keys(Path("a.edz"))
    assert verified_manifest_keys(Path("a.edz"),allow_duplicate_packages=True)==("A","A")
