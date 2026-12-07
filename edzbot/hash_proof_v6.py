"""Optional Telegram server range proof, with strict full-file coverage."""
import asyncio
import hashlib
import logging
import os
import re
from collections import OrderedDict
from telethon.tl.functions.upload import GetFileHashesRequest
from telethon.tl.types import InputDocumentFileLocation
from .publisher_v2 import PublishHeld, ProofSliceYield
from .performance_v18 import note_proof_read

log=logging.getLogger(__name__)

class HashUnavailable(Exception):
    """Method or coverage unavailable; not positive proof."""

# Never fall back on flood, authentication, network, or integrity errors.
UNSUPPORTED={"MethodInvalidError","BotMethodInvalidError","LocationInvalidError",
             "FileMigrateError","OffsetInvalidError"}

MAX_TAIL=1024*1024

# Volatile local SHA contexts only; durable checkpoint validation and
# remote proof identity remain mandatory.
_LOCAL_CONTEXTS=OrderedDict()
_MAX_LOCAL_CONTEXTS=64
# Benchmark crossover at 24 MiB with 8 x 1 MiB ranges per turn.
# Keep a conservative margin before paying for an extra full-file hash.
_MIN_CONTEXT_BYTES=32*1024**2

def _context_key(path,expected,saved):
    return (os.path.abspath(path),expected,saved[0],saved[1],saved[2])

def _remember_context(key,full):
    _LOCAL_CONTEXTS[key]=full.copy()
    _LOCAL_CONTEXTS.move_to_end(key)
    while len(_LOCAL_CONTEXTS)>_MAX_LOCAL_CONTEXTS:
        _LOCAL_CONTEXTS.popitem(last=False)


async def _read_local(stream,length):
    chunk=await asyncio.to_thread(stream.read,length)
    note_proof_read(len(chunk))
    return chunk


def fingerprint(s):
    return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)

async def compare_ranges(fetch,path,size,expected,check,*,tail=None,checkpoint=None,slice_budget=None):
    if type(size) is not int or size<=0:
        raise PublishHeld("Invalid proof size")
    if slice_budget is not None and (type(slice_budget) is not int or not 1<=slice_budget<=128 or checkpoint is None):
        raise ValueError("Sliced proof requires a bounded budget and checkpoint")
    offset=0
    full=hashlib.sha256()
    calls=0
    prefix=None
    before=None
    cached_used=False
    context_enabled=(os.getenv("EDZ_HASH_CONTEXT_V18","false").lower()=="true"
                     and slice_budget is not None
                     and size>=_MIN_CONTEXT_BYTES)
    try:
        with open(path,"rb") as stream:
            before=os.fstat(stream.fileno())
            if before.st_size!=size:
                raise PublishHeld("Local size changed")
            # Never trust an offset without matching file identity and prefix
            # digest. On a volatile cache miss, reconstruct the SHA context locally.
            if checkpoint is not None:
                saved=checkpoint.load()
                if saved is not None:
                    pos,digest,fp=saved
                    if (type(pos) is int and 0<pos<size and fp==fingerprint(before)
                        and isinstance(digest,str) and re.fullmatch(r"[0-9a-f]{64}",digest)):
                        check()
                        cached=(_LOCAL_CONTEXTS.pop(_context_key(path,expected,saved),None)
                                if context_enabled else None)
                        if cached is not None and cached.hexdigest()==digest:
                            full=cached
                            stream.seek(pos)
                            cached_used=True
                            log.warning("HASH_CONTEXT_V18_HIT covered=%d size=%d",pos,size)
                        else:
                            remaining=pos
                            while remaining:
                                chunk=await _read_local(stream,min(remaining,1024*1024))
                                if not chunk:
                                    raise PublishHeld("Cached prefix truncated")
                                full.update(chunk)
                                remaining-=len(chunk)
                        if full.hexdigest()==digest:
                            offset=pos
                            prefix=(pos,digest,fp)
                            log.warning("HASH_PROOF_RESUME covered=%d size=%d",offset,size)
                        else:
                            stream.seek(0)
                            full=hashlib.sha256()
                            checkpoint.clear()
                    else:
                        checkpoint.clear()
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
                        chunk=await _read_local(stream,length)
                        if len(chunk)!=length or hashlib.sha256(chunk).digest()!=digest:
                            raise PublishHeld("Remote hash range differs from local bytes")
                        full.update(chunk)
                        offset+=length
                        if checkpoint is not None and offset<size:
                            prefix=(offset,full.hexdigest(),fingerprint(before))
                    if offset==start:
                        raise HashUnavailable("Hash response made no progress")
                    if slice_budget is not None and calls>=slice_budget and offset<size and prefix is not None:
                        check()
                        if fingerprint(os.fstat(stream.fileno()))!=prefix[2] or fingerprint(os.stat(path,follow_symlinks=False))!=prefix[2]:
                            raise PublishHeld("Local artifact changed before proof yield")
                        checkpoint.save(*prefix)
                        # A cache failure must not lead to an endless yield
                        # loop with no durable progress. Finish this turn
                        # under the existing hard 128-RPC guard instead.
                        if checkpoint.load()==prefix:
                            if context_enabled:
                                _remember_context(_context_key(path,expected,prefix),full)
                            log.warning("HASH_PROOF_YIELD covered=%d size=%d rpc=%d",offset,size,calls)
                            raise ProofSliceYield()
                        log.warning("HASH_PROOF_YIELD_CACHE_UNAVAILABLE")
                        slice_budget=None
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
                            local=await _read_local(stream,len(chunk))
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
            # A RAM hit never substitutes for fresh full local integrity proof.
            if cached_used:
                stream.seek(0)
                final=hashlib.sha256()
                remaining=size
                while remaining:
                    check()
                    chunk=await _read_local(stream,min(remaining,1024*1024))
                    if not chunk:
                        raise PublishHeld("Final local hash truncated")
                    final.update(chunk)
                    remaining-=len(chunk)
                if final.hexdigest()!=expected:
                    raise PublishHeld("Final local hash mismatch")
                log.warning("HASH_CONTEXT_V18_FINAL_SHA_OK size=%d",size)
            after=os.fstat(stream.fileno())
            current=os.stat(path,follow_symlinks=False)
            if fingerprint(before)!=fingerprint(after) or fingerprint(after)!=fingerprint(current) or full.hexdigest()!=expected:
                raise PublishHeld("Local artifact changed during hash proof")
            check()
    except ProofSliceYield:
        raise
    except BaseException as exc:
        # Store only contiguous positively matched server hash ranges, never
        # partially read tails. No retry, deadline change or fallback on waits.
        if checkpoint is not None:
            transient=(isinstance(exc,(asyncio.CancelledError,TimeoutError,ConnectionError))
                or type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError",
                    "SlowModeWaitError","SlowModeWait","ScanCooldown"))
            if transient:
                if prefix is not None:
                    try:
                        if fingerprint(os.stat(path,follow_symlinks=False))==prefix[2]:
                            checkpoint.save(*prefix)
                            log.warning("HASH_PROOF_CHECKPOINT covered=%d size=%d",prefix[0],size)
                        else:
                            checkpoint.clear()
                    except OSError:
                        checkpoint.clear()
            else:
                checkpoint.clear()
        log.warning("HASH_PROOF_STOP type=%s covered=%d size=%d rpc=%d",type(exc).__name__,offset,size,calls)
        raise
    if checkpoint is not None:
        checkpoint.clear()
    log.warning("HASH_PROOF_COMPLETE covered=%d size=%d rpc=%d",offset,size,calls)

async def verify_document(reader,document,path,size,expected,check,*,tail=None,checkpoint=None,slice_budget=None):
    location=InputDocumentFileLocation(id=document.id,access_hash=document.access_hash,
        file_reference=document.file_reference,thumb_size="")
    async def fetch(offset):
        try:
            return await reader._wait(reader.client(GetFileHashesRequest(location=location,offset=offset)))
        except Exception as exc:
            if type(exc).__name__ in UNSUPPORTED:
                raise HashUnavailable(type(exc).__name__) from exc
            raise
    await compare_ranges(fetch,path,size,expected,check,tail=tail,checkpoint=checkpoint,slice_budget=slice_budget)
