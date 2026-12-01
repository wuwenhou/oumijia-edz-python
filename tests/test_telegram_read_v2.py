import asyncio
from types import SimpleNamespace as NS

import pytest

from edzbot.telegram_read_v2 import ReadTransport, DownloadHeld
from edzbot.state_v2 import StateError

CHAT=-100123
DEST=-100456


class Client:
    def __init__(self):
        self.account=NS(id=42,bot=False)
        self.peer=NS(id=CHAT,noforwards=False,left=False)
        self.msg=NS(id=7,chat_id=CHAT,noforwards=False,
                    document=NS(id=99,size=6),file=NS(name="a.edz"))
        self.offset=None
        self.calls=0

    async def is_user_authorized(self):
        return True

    async def get_me(self):
        return self.account

    async def get_entity(self,chat):
        self.calls+=1
        return self.peer

    async def get_messages(self,entity,*,limit=None,ids=None):
        return self.msg if ids is not None else [self.msg]

    async def iter_messages(self,entity,**kwargs):
        yield self.msg

    async def iter_download(self,document,*,offset,**kwargs):
        self.offset=offset
        yield b"abcdef"[offset:]


@pytest.fixture
def pair(monkeypatch):
    monkeypatch.setattr("edzbot.telegram_read_v2.utils.get_peer_id",lambda e:e.id)
    c=Client()
    return c,ReadTransport(c,[CHAT,DEST])


def test_reader_account_identity(pair):
    c,t=pair
    assert asyncio.run(t.check_account(42))==42
    with pytest.raises(StateError):
        asyncio.run(t.check_account(43))
    c.account.bot=True
    with pytest.raises(StateError):
        asyncio.run(t.check_account(42))


def test_allowlist_and_peer_identity(pair):
    c,t=pair
    with pytest.raises(StateError):
        asyncio.run(t.entity(-100999))
    assert c.calls==0
    with pytest.raises(StateError):
        asyncio.run(t.entity(DEST))
    assert asyncio.run(t.entity(CHAT)) is c.peer


def test_protected_channel_and_message(pair):
    c,t=pair
    c.peer.noforwards=True
    with pytest.raises(StateError):
        asyncio.run(t.get_messages(CHAT,limit=1))
    c.peer.noforwards=False
    c.msg.noforwards=True
    with pytest.raises(StateError):
        asyncio.run(t.get_messages(CHAT,ids=7))


def test_wrong_message_identity(pair):
    c,t=pair
    c.msg.chat_id=DEST
    with pytest.raises(StateError):
        asyncio.run(t.get_messages(CHAT,ids=7))
    c.msg.chat_id=CHAT
    with pytest.raises(StateError):
        asyncio.run(t.get_messages(CHAT,ids=8))


def test_bounded_iterator(pair):
    c,t=pair
    async def read(max_id):
        return [m.id async for m in t.iter_messages(CHAT,min_id=0,max_id=max_id,reverse=True)]
    assert asyncio.run(read(8))==[7]
    with pytest.raises(StateError):
        asyncio.run(read(7))


def test_document_and_exact_offset(pair):
    c,t=pair
    doc=asyncio.run(t.inspect(CHAT,7))
    assert (doc.document_id,doc.name,doc.size_bytes)==(99,"a.edz",6)
    async def collect(identity):
        return b"".join([b async for b in t.chunks(CHAT,7,identity,2)])
    assert asyncio.run(collect(99))==b"cdef"
    assert c.offset==2
    with pytest.raises(DownloadHeld):
        asyncio.run(collect(100))


def test_truncated_download(pair):
    c,t=pair
    async def truncated(*args,**kwargs):
        yield b"x"
    c.iter_download=truncated
    async def collect():
        return [b async for b in t.chunks(CHAT,7,99,2)]
    with pytest.raises(OSError):
        asyncio.run(collect())
