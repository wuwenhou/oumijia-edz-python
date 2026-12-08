"""Real MTProto publishing transport. Verify only newly uploaded files.
Historical inventory uses caption metadata; this adapter never saves remote files.
"""
from __future__ import annotations
import asyncio
import hashlib
import logging
import os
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
    def __init__(self,db,interval=12,*,destination=None,policy=None,buffered=False,independent_slots=False):
        import math
        self.db,self.interval=db,float(interval)
        if not math.isfinite(self.interval) or not 1.2<=self.interval<=3600:
            raise ValueError("Shared send interval must be 1.2..3600 seconds")
        self.destination=destination
        self.policy=policy
        self.buffered=bool(buffered)
        # RC27 ACK mode: each publisher has its own PersonalGap worker.
        # Do not add another shared lock or a cross-bot next_send deadline.
        self.independent_slots=bool(independent_slots)
        self.lock=None if self.independent_slots else asyncio.Lock()
    def check_cooldown(self):
        row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
        if row and row[0]>time.time():
            from .source_scanner import ScanCooldown
            raise ScanCooldown("Shared Telegram cooldown")
    def check(self):
        self.check_cooldown()
        row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='v5_proof_until'").fetchone()
        if not self.buffered and row and row[0]>time.time():
            from .source_scanner import ScanCooldown
            raise ScanCooldown("Local proof retry hold")
        if self.destination is not None:
            from .filename_inventory_v2 import name_ready
            from .source_scanner import ScanCooldown
            if (self.db.conn.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()[0]
                or not self.db.conn.execute("SELECT enabled FROM publish_policy WHERE id=1").fetchone()[0]
                or not name_ready(self.db,self.destination)):
                raise ScanCooldown("Publication admission closed")
    async def wait(self,validate=None):
        if self.independent_slots:
            # Keep non-timing admission checks, but do not serialize publisher
            # slots or read/write the legacy shared next_send timestamp.
            self.check()
            if validate is not None:
                await asyncio.to_thread(validate)
            self.check()
            return
        async with self.lock:
            self.check()
            while True:
                row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='next_send'").fetchone()
                delay=max(0,(row[0] if row else 0)-time.time())
                if delay<=0:
                    break
                await asyncio.sleep(min(delay,1))
                self.check()
            if validate is not None:
                await asyncio.to_thread(validate)
            self.check()
            while True:
                row=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='next_send'").fetchone()
                delay=max(0,(row[0] if row else 0)-time.time())
                if delay<=0:
                    break
                await asyncio.sleep(min(delay,1))
                self.check()
                if validate is not None and delay<=1:
                    await asyncio.to_thread(validate)
                    self.check()
            interval=self.policy.interval if self.policy is not None else self.interval
            with self.db.tx():
                self.db.conn.execute("INSERT INTO scanner_control VALUES('next_send',?) ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)",(time.time()+interval,))

class TelegramPublisherTransport:
    def __init__(self,bot,peer,reader,destination,pacer,*,fast_path=False,hash_proof=False,proof_checkpoints=None,snapshot_tail=False):
        self.bot,self.peer,self.reader,self.dest,self.pacer=bot,peer,reader,destination,pacer
        self.fast_path=bool(fast_path)
        self.hash_proof=bool(hash_proof)
        self.proof_checkpoints=proof_checkpoints
        self.snapshot_tail=bool(snapshot_tail)
        self.unavailable_sources={}
    async def _prepare_upload(self,path):
        # upload_file transfers bytes to temporary Telegram storage, but
        # does not publish a channel message. No post RPC has been invoked.
        try:
            self.pacer.check()
            uploaded=await self.bot.upload_file(str(path))
            await self.pacer.wait()
            return uploaded
        except Exception as exc:
            if type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError","SlowModeWaitError","SlowModeWait","ScanCooldown"):
                raise NoSendRetry(exc) from exc
            raise

    async def _reuse_media(self,prepared):
        """Use only fresh references obtained by this very bot, never the Reader."""
        source=prepared.source
        if not self.fast_path or source is None:
            return None
        if self.unavailable_sources.get(source.chat_id,0)>time.monotonic():
            return None
        self.pacer.check()
        try:
            entity=await asyncio.wait_for(self.bot.get_entity(source.chat_id),30)
            if utils.get_peer_id(entity)!=source.chat_id:
                raise PublishHeld("Fast path source identity mismatch")
            if getattr(entity,"noforwards",False):
                raise PublishHeld("Protected source: no fast path or fallback")
            if getattr(entity,"left",False) or getattr(entity,"kicked",False):
                return None
            self.pacer.check()
            msg=await asyncio.wait_for(self.bot.get_messages(entity,ids=source.message_id),30)
        except (ValueError,TimeoutError):
            # Optional optimization unavailable before the post RPC.
            self.unavailable_sources[source.chat_id]=time.monotonic()+3600
            return None
        except Exception as exc:
            if type(exc).__name__ in ("ChannelPrivateError","ChatAdminRequiredError","ChannelInvalidError","PeerIdInvalidError","BotMethodInvalidError"):
                self.unavailable_sources[source.chat_id]=time.monotonic()+3600
                return None
            raise
        if msg is None:
            return None
        if getattr(msg,"noforwards",False):
            raise PublishHeld("Protected source message: no fast path or fallback")
        if (msg.chat_id!=source.chat_id or msg.id!=source.message_id or not msg.document
            or msg.document.id!=source.document_id or msg.document.size!=source.size
            or getattr(msg.file,"name",None)!=source.name or not msg.media):
            # A changed source cannot be treated as the original verified download.
            return None
        return msg.media

    async def _upload_ack_media_v25(self,prepared):
        """Official Telethon sequential upload; configurable standard part size."""
        value=os.getenv("EDZ_UPLOAD_PART_KIB_V25","auto").strip().lower()
        if value=="auto":
            return await self.bot.upload_file(str(prepared.path))
        if value not in ("128","256","512"):
            raise ValueError("EDZ_UPLOAD_PART_KIB_V25 must be auto, 128, 256 or 512")
        return await self.bot.upload_file(str(prepared.path),part_size_kb=int(value))

    async def send_ack_prepared(self,destination,prepared,token):
        return await self.send_prepared(destination,prepared,token,return_ack=True)

    async def send_prepared(self,destination,prepared,token,*,return_ack=False):
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        started=time.monotonic()
        await asyncio.to_thread(prepared.check)
        checked=time.monotonic()
        caption=prepared.caption(token)
        try:
            media=await self._reuse_media(prepared)
            reuse=media is not None
            lookup_done=time.monotonic()
            if not reuse:
                self.pacer.check()
                media=(await self._upload_ack_media_v25(prepared) if return_ack
                       else await self.bot.upload_file(str(prepared.path)))
            uploaded=time.monotonic()
            prepared.check_identity()
            await self.pacer.wait(validate=prepared.check)
            prepared.check_identity()
            admitted=time.monotonic()
        except Exception as exc:
            if type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError","SlowModeWaitError","SlowModeWait","ScanCooldown"):
                raise NoSendRetry(exc) from exc
            raise
        # No automatic fallback after invocation, even for expired references.
        kwargs=dict(caption=caption,parse_mode=None,force_document=True)
        if not reuse:
            kwargs["attributes"]=[DocumentAttributeFilename(prepared.filename)]
        sent=await self.bot.send_file(self.peer,media,**kwargs)
        if (not sent or sent.chat_id!=self.dest or not sent.document
            or sent.document.size!=prepared.size or getattr(sent.file,"name",None)!=prepared.filename):
            raise PublishHeld("Upload acknowledgement mismatch")
        if reuse:
            logging.getLogger(__name__).warning("FAST_PATH_ACK bytes_saved=%s",prepared.size)
        if return_ack:
            from .ack_commit_v24 import SendAck
            if os.getenv("EDZ_UPLOAD_METRICS_V25","false").lower()=="true":
                logging.getLogger(__name__).warning(
                    "UPLOAD_V25 transport=mtproto size_bytes=%d reused=%s part_kib=%s check_ms=%d lookup_ms=%d transfer_ms=%d gate_ms=%d send_rpc_ms=%d",
                    prepared.size,reuse,os.getenv("EDZ_UPLOAD_PART_KIB_V25","auto"),
                    (checked-started)*1000,(lookup_done-checked)*1000,
                    (uploaded-lookup_done)*1000,(admitted-uploaded)*1000,
                    (time.monotonic()-admitted)*1000)
            return SendAck(sent.chat_id,sent.id,getattr(sent.file,"name",None),
                           sent.document.size,getattr(sent,"raw_text",None))
        return sent.id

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

    async def verify_local_slice(self,destination,message_id,path,sha,size,request_token):
        return await self.verify_local(destination,message_id,path,sha,size,request_token,slice_budget=8)

    async def verify_local(self,destination,message_id,path,sha,size,request_token,*,slice_budget=None):
        """Verify all server hash ranges against the validated local artifact."""
        if not self.hash_proof:
            return await self.verify(destination,message_id)
        from .hash_proof_v6 import verify_document, HashUnavailable
        import logging
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        self.pacer.check_cooldown()
        msg=await self.reader.get_messages(destination,ids=message_id)
        if msg is None or not getattr(msg,"document",None) or getattr(msg,"noforwards",False):
            raise PublishHeld("Remote document unavailable or protected")
        key=(await CaptionInventoryVerifier(destination)(msg))[0]
        if (msg.id!=message_id or msg.document.size!=size or field(msg.raw_text,"SHA-256")!=sha
            or field(msg.raw_text,"Request")!=request_token or field(msg.raw_text,"File")!=msg.file.name):
            raise PublishHeld("Remote proof identity mismatch")
        started=time.monotonic()
        def tail_reader(offset):
            snapshot=getattr(self.reader,"proof_tail_from_message",None)
            if self.snapshot_tail and callable(snapshot):
                return snapshot(destination,message_id,msg,offset)
            method=getattr(self.reader,"proof_tail",None)
            if not callable(method):
                method=self.reader.chunks
            return method(destination,message_id,msg.document.id,offset)
        checkpoint=(self.proof_checkpoints.bind(request_token,destination,message_id,msg.document,
            msg.raw_text,msg.file.name,sha,size,path) if self.proof_checkpoints is not None else None)
        try:
            await verify_document(self.reader,msg.document,path,size,sha,self.pacer.check_cooldown,
                tail=tail_reader,checkpoint=checkpoint,slice_budget=slice_budget if checkpoint is not None else None)
        except HashUnavailable:
            # Unsupported or incomplete API response is not proof. Use the
            # existing full remote byte verifier; never on a wait or mismatch.
            logging.getLogger(__name__).warning("HASH_PROOF_FALLBACK")
            return await self.verify(destination,message_id)
        # Detect document replacement or caption edits during proof.
        self.pacer.check_cooldown()
        final=await self.reader.get_messages(destination,ids=message_id)
        if (final is None or not getattr(final,"document",None) or getattr(final,"noforwards",False)
            or final.id!=message_id or final.chat_id!=destination
            or final.document.id!=msg.document.id or final.document.size!=size
            or final.raw_text!=msg.raw_text or final.file.name!=msg.file.name):
            raise PublishHeld("Remote document changed during proof")
        logging.getLogger(__name__).warning("PROOF_V16_COMPLETE bytes=%d elapsed_ms=%d snapshot_tail=%s",
            size,round((time.monotonic()-started)*1000),self.snapshot_tail)
        return RemoteReceipt(destination,message_id,key,sha,size,msg.file.name,request_token)

    async def verify(self,destination,message_id):
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        self.pacer.check_cooldown()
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
        stream=self.reader.chunks(destination,message_id,msg.document.id,0).__aiter__()
        try:
            while True:
                self.pacer.check_cooldown()
                try:
                    chunk=await anext(stream)
                except StopAsyncIteration:
                    break
                count+=len(chunk)
                digest.update(chunk)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("BYTE_PROOF_STOP type=%s covered=%d size=%d",type(exc).__name__,count,size)
            raise
        finally:
            if hasattr(stream,'aclose'):
                await stream.aclose()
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
