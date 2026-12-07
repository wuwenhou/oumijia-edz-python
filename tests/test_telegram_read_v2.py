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


def test_channel_access_separate_from_download_guard(pair):
    c,t=pair
    c.peer.noforwards=True
    assert asyncio.run(t.source_access(CHAT)) is False
    with pytest.raises(StateError,match="Protected channel"):
        asyncio.run(t.source_latest(CHAT))
    with pytest.raises(StateError,match="Protected channel"):
        asyncio.run(t.inspect(CHAT,7))
    assert c.offset is None


def test_protected_message_is_redacted_only_for_source_scan(pair):
    c,t=pair
    c.msg.noforwards=True
    latest=asyncio.run(t.source_latest(CHAT))[0]
    assert latest.id==7 and latest.noforwards
    assert not hasattr(latest,"document")
    async def collect():
        return [m async for m in t.iter_source_messages(CHAT,min_id=0,max_id=8,reverse=True)]
    assert asyncio.run(collect())==[latest]
    with pytest.raises(StateError,match="Protected message"):
        asyncio.run(t.inspect(CHAT,7))
    async def strict():
        return [m async for m in t.iter_messages(CHAT,min_id=0,max_id=8,reverse=True)]
    with pytest.raises(StateError,match="Protected message"):
        asyncio.run(strict())


def test_download_rechecks_channel_after_access(pair):
    c,t=pair
    assert asyncio.run(t.source_access(CHAT))
    c.peer=NS(id=CHAT,noforwards=True,left=False)
    with pytest.raises(StateError,match="Protected channel"):
        asyncio.run(t.inspect(CHAT,7))


def test_configured_source_uses_legacy_per_message_policy(pair):
    c,_=pair
    c.peer.noforwards=True
    t=ReadTransport(c,[CHAT,DEST],source_chats=[CHAT])
    assert asyncio.run(t.source_access(CHAT)) is False
    assert asyncio.run(t.source_latest(CHAT))[0].id==7
    c.msg.noforwards=True
    assert asyncio.run(t.source_latest(CHAT))[0].noforwards
    with pytest.raises(StateError,match="Protected message"):
        asyncio.run(t.inspect(CHAT,7))


def test_legacy_source_policy_does_not_apply_to_destination(pair):
    c,_=pair
    c.peer=NS(id=DEST,noforwards=True,left=False)
    t=ReadTransport(c,[CHAT,DEST],source_chats=[CHAT])
    with pytest.raises(StateError,match="Protected channel"):
        asyncio.run(t.get_messages(DEST,limit=1))


def test_source_policy_requires_allowed_chat(pair):
    c,_=pair
    with pytest.raises(ValueError,match="explicitly allowed"):
        ReadTransport(c,[CHAT,DEST],source_chats=[-100999])

def test_proof_tail_aligned_and_exact(pair):
    c,t=pair
    data=b"x"*(3801088)+b"y"*9148
    c.msg.document.size=len(data)
    offsets=[]
    async def chunks(chat,mid,doc,offset):
        offsets.append(offset)
        for i in range(offset,len(data),512*1024):
            yield data[i:i+512*1024]
    t.chunks=chunks
    async def collect():
        return b"".join([b async for b in t.proof_tail(CHAT,7,99,3801088)])
    assert asyncio.run(collect())==b"y"*9148
    assert offsets==[3670016]

def test_v16_snapshot_tail_no_extra_message_fetch_and_protected_gate(pair):
    c,t=pair
    async def collect():
        msg=await t.get_messages(CHAT,ids=7)
        async def unexpected(*args,**kwargs):
            raise AssertionError("unexpected metadata refresh")
        c.get_messages=unexpected
        return b"".join([x async for x in t.proof_tail_from_message(CHAT,7,msg,3)])
    assert asyncio.run(collect())==b"def"
    assert c.calls==1
    c.msg.noforwards=True
    async def protected():
        return [x async for x in t.proof_tail_from_message(CHAT,7,c.msg,3)]
    with pytest.raises(StateError):
        asyncio.run(protected())
