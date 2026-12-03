"""Real MTProto publishing transport. Verify only newly uploaded files.
Historical inventory uses caption metadata; this adapter never saves remote files.
"""
from __future__ import annotations
import asyncio
import hashlib
import re
import time
from pathlib import Path
from telethon import utils
from telethon.tl.types import DocumentAttributeFilename
from .archive import sha256_file
from .destination_inventory import verified_manifest_keys
from .publisher_v2 import RemoteReceipt, PublishHeld, NoSendRetry
from .caption_inventory_v2 import CaptionInventoryVerifier
from .filename_inventory_v2 import file_key, publication_filename

def field(text,name):
    values=re.findall(r"^"+re.escape(name)+r":[ \t]*([^\r\n]+)$",text or "",re.M)
    if len(values)!=1:
        raise PublishHeld("Missing or ambiguous upload caption")
    return values[0].strip()

class SendPacer:
    def __init__(self,db,interval=6):
        self.db,self.interval=db,float(interval)
        self.lock=asyncio.Lock()
    def check(self):
        row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
        if row and row[0]>time.time():
            from .source_scanner import ScanCooldown
            raise ScanCooldown("Shared Telegram cooldown")
    async def wait(self):
        async with self.lock:
            self.check()
            row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='next_send'").fetchone()
            delay=max(0,(row[0] if row else 0)-time.time())
            if delay:
                await asyncio.sleep(delay)
            self.check()
            with self.db.tx():
                self.db.conn.execute("INSERT INTO scanner_control VALUES('next_send',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(time.time()+self.interval,))

class TelegramPublisherTransport:
    def __init__(self,bot,peer,reader,destination,pacer):
        self.bot,self.peer,self.reader,self.dest,self.pacer=bot,peer,reader,destination,pacer
    async def _prepare_upload(self,path):
        # upload_file transfers bytes to temporary Telegram storage, but
        # does not publish a channel message. No post RPC has been invoked.
        try:
            self.pacer.check()
            uploaded=await self.bot.upload_file(str(path))
            await self.pacer.wait()
            return uploaded
        except Exception as exc:
            if type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError","ScanCooldown"):
                raise NoSendRetry(exc) from exc
            raise

    async def send(self,destination,path,token):
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        keys=await asyncio.to_thread(verified_manifest_keys,path)
        if len(keys)!=1:
            raise PublishHeld("Expected one Part")
        key=keys[0]
        sha=await asyncio.to_thread(sha256_file,path)
        filename=publication_filename(key,path)
        if not filename or filename==".edz":
            raise PublishHeld("Invalid filename")
        caption=f"EPLAN EDZ\nPart: {key}\nFile: {filename}\nSHA-256: {sha}\nRequest: {token}"
        if len(caption)>1024:
            raise PublishHeld("Caption exceeds Telegram limit")
        uploaded=await self._prepare_upload(path)
        sent=await self.bot.send_file(self.peer,uploaded,caption=caption,parse_mode=None,
            force_document=True,attributes=[DocumentAttributeFilename(filename)])
        if not sent or sent.chat_id!=self.dest or not sent.document or sent.document.size!=path.stat().st_size:
            raise PublishHeld("Upload acknowledgement mismatch")
        return sent.id
    async def send_original(self,destination,path,token):
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        filename=path.name
        file_key(filename)
        sha=await asyncio.to_thread(sha256_file,path)
        caption=f"EPLAN EDZ\nMode: original-edz\nFile: {filename}\nSHA-256: {sha}\nRequest: {token}"
        if len(caption)>1024:
            raise PublishHeld("Caption exceeds Telegram limit")
        uploaded=await self._prepare_upload(path)
        sent=await self.bot.send_file(self.peer,uploaded,caption=caption,parse_mode=None,
            force_document=True,attributes=[DocumentAttributeFilename(filename)])
        if not sent or sent.chat_id!=self.dest or not sent.document or sent.document.size!=path.stat().st_size:
            raise PublishHeld("Upload acknowledgement mismatch")
        return sent.id

    async def verify(self,destination,message_id):
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        msg=await self.reader.get_messages(destination,ids=message_id)
        if msg is None or not getattr(msg,"document",None):
            raise PublishHeld("Remote document unavailable")
        key=(await CaptionInventoryVerifier(destination)(msg))[0]
        expected=field(msg.raw_text,"SHA-256")
        if not re.fullmatch(r"[0-9a-f]{64}",expected):
            raise PublishHeld("Invalid SHA caption")
        size=msg.document.size
        digest=hashlib.sha256()
        count=0
        async for chunk in self.reader.chunks(destination,message_id,msg.document.id,0):
            count+=len(chunk)
            digest.update(chunk)
        if count!=size or digest.hexdigest()!=expected:
            raise PublishHeld("Remote bytes do not match caption")
        token=field(msg.raw_text,"Request")
        if not re.fullmatch(r"[0-9a-f]{32}",token):
            raise PublishHeld("Invalid request identity")
        return RemoteReceipt(destination,message_id,key,expected,size,msg.file.name,token)
    async def find(self,destination,token):
        if destination!=self.dest or not re.fullmatch(r"[0-9a-f]{32}",token):
            raise PublishHeld("Invalid reconciliation identity")
        peer=await self.reader.entity(destination)
        matches=[]
        async for msg in self.reader.client.iter_messages(peer,search=token,limit=30):
            if msg.chat_id==destination and ("Request: "+token) in (msg.raw_text or "").splitlines():
                matches.append(msg.id)
        return matches[0] if len(matches)==1 else None
