"""Real destination verifier for the exclusive, read-only inventory stage.

One temporary document at a time; never use remote names as local paths.
No publisher, no source cleanup, no remote mutations.
"""
from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path

from .destination_inventory import verified_manifest_keys, validate_keys
from .limits_v2 import GIB, RESERVE, PROCESS_HEADROOM
from .source_scanner import SourceScanner
from .state_v2 import StateError


class InventoryVerifier:
    def __init__(self, transport, destination, scratch, *,
                 max_bytes=8*GIB, reserve=RESERVE+PROCESS_HEADROOM,
                 free_bytes=None, reader=verified_manifest_keys):
        self.transport,self.destination=transport,destination
        raw=Path(scratch)
        raw.mkdir(mode=0o700,parents=True,exist_ok=True)
        if raw.is_symlink() or not raw.is_dir() or raw.resolve()!=raw.absolute():
            raise ValueError("Unsafe inventory scratch directory")
        if max_bytes<=0 or reserve<0:
            raise ValueError("Invalid verification limits")
        self.scratch=raw.resolve()
        self.max_bytes,self.reserve=max_bytes,reserve
        self.free_bytes=free_bytes or (lambda:shutil.disk_usage(self.scratch).free)
        self.reader=reader
        self.lock=asyncio.Lock()

    async def __call__(self,message):
        async with self.lock:
            item=SourceScanner._file(message)
            if item is None or item[2]!="edz" or item[3]>self.max_bytes:
                raise ValueError("Unsupported destination EDZ")
            if getattr(message,"chat_id",None)!=self.destination:
                raise StateError("Destination message identity mismatch")
            mid,name,_,size=item
            original=message.document.id
            if self.free_bytes()-self.reserve<size:
                raise OSError("Inventory disk headroom unavailable")
            before=await self.transport.inspect(self.destination,mid)
            if (before.document_id,before.name,before.size_bytes)!=(original,name,size):
                raise StateError("Destination document changed")
            # A crash can leave a private temporary directory. Never silently
            # remove unknown leftovers; report them in the operator runbook.
            with tempfile.TemporaryDirectory(prefix="inventory-",dir=self.scratch) as tmp:
                path=Path(tmp)/"document.edz"
                count=0
                with path.open("xb") as f:
                    async for chunk in self.transport.chunks(self.destination,mid,original,0):
                        if not isinstance(chunk,bytes) or not chunk or count+len(chunk)>size:
                            raise StateError("Unexpected destination stream")
                        if self.free_bytes()-self.reserve<len(chunk):
                            raise OSError("Inventory disk reserve reached")
                        f.write(chunk)
                        count+=len(chunk)
                if count!=size:
                    raise OSError("Destination download truncated")
                # The exclusive read-only stage deliberately performs local
                # verification synchronously: no task can delete this temp file
                # before the manifest reader has returned.
                keys=validate_keys(self.reader(path))
                after=await self.transport.inspect(self.destination,mid)
                if after!=before:
                    raise StateError("Destination document changed during verification")
                return keys
