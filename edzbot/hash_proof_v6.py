"""Optional Telegram server range proof, with strict full-file coverage."""
import asyncio
import hashlib
import logging
import os
from telethon.tl.functions.upload import GetFileHashesRequest
from telethon.tl.types import InputDocumentFileLocation
from .publisher_v2 import PublishHeld

log=logging.getLogger(__name__)

class HashUnavailable(Exception):
    """Method or coverage unavailable; not positive proof."""

# Never fall back on flood, authentication, network, or integrity errors.
UNSUPPORTED={"MethodInvalidError","BotMethodInvalidError","LocationInvalidError",
             "FileMigrateError","OffsetInvalidError"}

MAX_TAIL=1024*1024

async def compare_ranges(fetch,path,size,expected,check,*,tail=None):
    if type(size) is not int or size<=0:
        raise PublishHeld("Invalid proof size")
    offset=0
    full=hashlib.sha256()
    calls=0
    try:
        with open(path,"rb") as stream:
            before=os.fstat(stream.fileno())
            if before.st_size!=size:
                raise PublishHeld("Local size changed")
            while offset<size:
                try:
                    check()
                    if calls>=128:
                        raise HashUnavailable("Hash request budget exceeded")
                    calls+=1
                    entries=await fetch(offset)
                    if not isinstance(entries,(list,tuple)) or not entries or len(entries)>4096:
                        raise HashUnavailable("No usable hash ranges")
                    start=offset
                    for entry in entries:
                        pos=getattr(entry,"offset",None)
                        length=getattr(entry,"limit",None)
                        digest=getattr(entry,"hash",None)
                        if (type(pos) is not int or type(length) is not int or pos<0 or
                            not 0<length<=1024*1024 or not isinstance(digest,bytes) or len(digest)!=32):
                            raise HashUnavailable("Unsupported range shape")
                        if pos+length<=start:
                            continue
                        if pos!=offset or pos+length>size:
                            raise HashUnavailable("Incomplete or overlapping range")
                        chunk=await asyncio.to_thread(stream.read,length)
                        if len(chunk)!=length or hashlib.sha256(chunk).digest()!=digest:
                            raise PublishHeld("Remote hash range differs from local bytes")
                        full.update(chunk)
                        offset+=length
                    if offset==start:
                        raise HashUnavailable("Hash response made no progress")
                except HashUnavailable:
                    # A prefix is already positively verified. Only a bounded
                    # missing suffix may use bytes; never accept unchecked data.
                    # Flood, integrity and network errors are NOT fallbacks.
                    remaining=size-offset
                    if tail is None or offset<=0 or not 0<remaining<=MAX_TAIL:
                        raise
                    tail_start=offset
                    check()
                    stream_tail=tail(offset).__aiter__()
                    try:
                        while True:
                            check()
                            try:
                                chunk=await anext(stream_tail)
                            except StopAsyncIteration:
                                break
                            if not isinstance(chunk,bytes) or not 0<len(chunk)<=size-offset:
                                raise PublishHeld("Invalid remote tail length")
                            local=await asyncio.to_thread(stream.read,len(chunk))
                            if chunk!=local:
                                raise PublishHeld("Remote tail differs from local bytes")
                            full.update(local)
                            offset+=len(chunk)
                    finally:
                        if hasattr(stream_tail,"aclose"):
                            await stream_tail.aclose()
                    if offset!=size:
                        raise PublishHeld("Remote tail truncated")
                    log.warning("HASH_PROOF_TAIL_COMPLETE offset=%d bytes=%d",tail_start,size-tail_start)
            after=os.fstat(stream.fileno())
            current=os.stat(path,follow_symlinks=False)
            def fp(s): return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
            if fp(before)!=fp(after) or fp(after)!=fp(current) or full.hexdigest()!=expected:
                raise PublishHeld("Local artifact changed during hash proof")
            check()
    except Exception as exc:
        log.warning("HASH_PROOF_STOP type=%s covered=%d size=%d rpc=%d",type(exc).__name__,offset,size,calls)
        raise
    log.warning("HASH_PROOF_COMPLETE covered=%d size=%d rpc=%d",offset,size,calls)

async def verify_document(reader,document,path,size,expected,check,*,tail=None):
    location=InputDocumentFileLocation(id=document.id,access_hash=document.access_hash,
        file_reference=document.file_reference,thumb_size="")
    async def fetch(offset):
        try:
            return await reader._wait(reader.client(GetFileHashesRequest(location=location,offset=offset)))
        except Exception as exc:
            if type(exc).__name__ in UNSUPPORTED:
                raise HashUnavailable(type(exc).__name__) from exc
            raise
    await compare_ranges(fetch,path,size,expected,check,tail=tail)
