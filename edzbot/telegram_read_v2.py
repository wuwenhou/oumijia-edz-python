"""Phase 9A read-only Telethon transport.

Only explicitly allowed chat IDs, an authenticated user identity, and already
accessible channels. No joining, sending, editing, deleting or forwarding.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from telethon import utils

from .download_manager import RemoteDocument, DownloadHeld
from .source_scanner import SourceScanner
from .state_v2 import StateError


@dataclass(frozen=True)
class SkippedProtectedMessage:
    id: int
    chat_id: int
    noforwards: bool = True


class ReadTransport:
    def __init__(self, client, chats, *, timeout=90, source_chats=()):
        self.client=client
        self.chats=frozenset(chats)
        if not self.chats or any(type(c) is not int or c>=0 for c in self.chats):
            raise ValueError("Explicit numeric chat IDs required")
        if timeout<=0:
            raise ValueError("Positive timeout required")
        self.source_chats=frozenset(source_chats)
        if not self.source_chats.issubset(self.chats):
            raise ValueError("Source chats must be explicitly allowed")
        self.timeout=timeout
        self.entities={}

    async def _wait(self, operation):
        return await asyncio.wait_for(operation,self.timeout)

    async def check_account(self, expected_id):
        if type(expected_id) is not int or expected_id<=0:
            raise StateError("Expected reader user ID required")
        if not await self._wait(self.client.is_user_authorized()):
            raise StateError("Reader login required")
        account=await self._wait(self.client.get_me())
        if account is None or getattr(account,"bot",False) or account.id!=expected_id:
            raise StateError("Reader identity mismatch")
        return account.id

    async def _resolve(self, chat, *, refresh=False):
        if chat not in self.chats:
            raise StateError("Chat not allowed")
        if refresh or chat not in self.entities:
            e=await self._wait(self.client.get_entity(chat))
            if utils.get_peer_id(e)!=chat:
                raise StateError("Resolved chat identity mismatch")
            self.entities[chat]=e
        e=self.entities[chat]
        if getattr(e,"left",False) or getattr(e,"kicked",False):
            raise StateError("Channel membership required")
        return e

    async def source_access(self, chat):
        # Report the channel flag independently of membership. The legacy
        # source path still checks each message and uses normal Telegram APIs.
        e=await self._resolve(chat,refresh=True)
        return not bool(getattr(e,"noforwards",False))

    async def entity(self, chat, *, refresh=False):
        e=await self._resolve(chat,refresh=refresh)
        # Legacy compatibility applies only to configured source chats.
        # Destination and other peers retain the strict channel gate.
        if getattr(e,"noforwards",False) and chat not in self.source_chats:
            raise StateError("Protected channel is not eligible")
        return e

    @staticmethod
    def _source_message(chat,msg):
        if msg is None or getattr(msg,"chat_id",None)!=chat:
            raise StateError("Message chat identity mismatch")
        if getattr(msg,"noforwards",False):
            return SkippedProtectedMessage(msg.id,chat)
        return msg

    async def source_latest(self,chat):
        entity=await self.entity(chat,refresh=True)
        rows=await self._wait(self.client.get_messages(entity,limit=1))
        return [self._source_message(chat,m) for m in rows]

    @staticmethod
    def _message(chat,msg):
        if msg is None:
            return None
        if getattr(msg,"chat_id",None)!=chat:
            raise StateError("Message chat identity mismatch")
        if getattr(msg,"noforwards",False):
            raise StateError("Protected message")
        return msg

    async def get_messages(self,chat,*,limit=None,ids=None):
        entity=await self.entity(chat,refresh=ids is not None)
        if ids is not None:
            if type(ids) is not int or ids<=0 or limit is not None:
                raise ValueError("Invalid message lookup")
            msg=await self._wait(self.client.get_messages(entity,ids=ids))
            msg=self._message(chat,msg)
            if msg is not None and msg.id!=ids:
                raise StateError("Message ID mismatch")
            return msg
        if limit!=1:
            raise ValueError("Only latest-message probe allowed")
        rows=await self._wait(self.client.get_messages(entity,limit=1))
        return [self._message(chat,m) for m in rows]

    async def iter_source_messages(self,chat,*,min_id,max_id,reverse):
        async for msg in self._iter(chat,min_id=min_id,max_id=max_id,reverse=reverse,source=True):
            yield msg

    async def iter_messages(self,chat,*,min_id,max_id,reverse):
        async for msg in self._iter(chat,min_id=min_id,max_id=max_id,reverse=reverse,source=False):
            yield msg

    async def _iter(self,chat,*,min_id,max_id,reverse,source):
        if not reverse or not 0<=min_id<max_id:
            raise ValueError("Invalid scan bounds")
        entity=await self.entity(chat,refresh=True)
        iterator=self.client.iter_messages(entity,min_id=min_id,max_id=max_id,reverse=True).__aiter__()
        last=min_id
        while True:
            try:
                msg=await self._wait(anext(iterator))
            except StopAsyncIteration:
                break
            msg=self._source_message(chat,msg) if source else self._message(chat,msg)
            if msg is None or not last<msg.id<max_id:
                raise StateError("History out of bounds or order")
            last=msg.id
            yield msg

    async def inspect(self,chat_id,message_id):
        msg=await self.get_messages(chat_id,ids=message_id)
        item=SourceScanner._file(msg) if msg is not None else None
        if item is None:
            raise DownloadHeld("Remote file unavailable")
        return RemoteDocument(msg.document.id,item[1],item[3])

    async def chunks(self,chat_id,message_id,document_id,offset):
        msg=await self.get_messages(chat_id,ids=message_id)
        item=SourceScanner._file(msg) if msg is not None else None
        if item is None or msg.document.id!=document_id or not 0<=offset<=item[3]:
            raise DownloadHeld("Remote document identity or offset changed")
        async for chunk in self._document_chunks(msg.document,item[3],offset):
            yield chunk

    async def _document_chunks(self,document,size,offset):
        if offset==size:
            return
        iterator=self.client.iter_download(document,offset=offset,
            request_size=512*1024,chunk_size=512*1024,file_size=size).__aiter__()
        remaining=size-offset
        try:
            while remaining:
                try:
                    chunk=bytes(await self._wait(anext(iterator)))
                except StopAsyncIteration:
                    raise OSError("Remote stream truncated") from None
                if not chunk or len(chunk)>remaining or len(chunk)>512*1024:
                    raise DownloadHeld("Unexpected stream length")
                remaining-=len(chunk)
                yield chunk
        finally:
            close=getattr(iterator,"close",None)
            if close is not None:
                await self._wait(close())

    async def proof_tail(self,chat_id,message_id,document_id,offset):
        # Align the request to a 512 KiB boundary so Telegram's getFile
        # alignment/limit constraints are satisfied. Discard only the already
        # hash-verified prefix of this last block; compare every missing byte.
        if type(offset) is not int or offset<=0:
            raise DownloadHeld("Invalid proof tail offset")
        aligned=offset-offset%(512*1024)
        async for chunk in self._skip_prefix(self.chunks(chat_id,message_id,document_id,aligned),offset-aligned):
            yield chunk

    async def proof_tail_from_message(self,chat_id,message_id,msg,offset):
        """Only for a destination snapshot freshly validated by verify_local.
        Its caller MUST re-fetch and compare identity/caption after proof.
        No extra metadata fetch in the middle; use the same document reference.
        """
        if chat_id in self.source_chats:
            raise DownloadHeld("Snapshot proof cannot read a source")
        await self.entity(chat_id)  # cached, still enforces allowed peer/protection
        msg=self._message(chat_id,msg)
        item=SourceScanner._file(msg) if msg is not None else None
        if item is None or msg.id!=message_id or type(offset) is not int or not 0<offset<=item[3]:
            raise DownloadHeld("Invalid snapshot proof identity or offset")
        aligned=offset-offset%(512*1024)
        async for chunk in self._skip_prefix(self._document_chunks(msg.document,item[3],aligned),offset-aligned):
            yield chunk

    async def _skip_prefix(self,stream,skip):
        stream=stream.__aiter__()
        try:
            async for chunk in stream:
                if skip:
                    n=min(skip,len(chunk))
                    skip-=n
                    chunk=chunk[n:]
                if chunk:
                    yield chunk
            if skip:
                raise DownloadHeld("Remote proof prefix truncated")
        finally:
            if hasattr(stream,"aclose"):
                await stream.aclose()
