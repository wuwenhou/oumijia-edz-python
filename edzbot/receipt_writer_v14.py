"""Durable bounded receipt spool and one batched confirmation writer.
Claims/ACKs/waits stay in SQLite immediately. Only final positive receipts
are buffered. This is not a general SQLite single-writer implementation.
"""
from __future__ import annotations
import asyncio
from dataclasses import asdict
import json
import logging
import os
from pathlib import Path
import re
import stat
import uuid
from .publisher_v2 import RemoteReceipt, PublishHeld
from .state_v2 import StateError

log=logging.getLogger(__name__)
TOKEN=re.compile(r"[0-9a-f]{32}")
SHA=re.compile(r"[0-9a-f]{64}")

def fsync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)

class ReceiptWriter:
    def __init__(self,db,publishers,root,on_commit,*,capacity=256,batch_size=20,flush_seconds=0.5):
        if not 1<=batch_size<=capacity<=256 or not 0<=flush_seconds<=5:
            raise ValueError("Invalid receipt buffer limits")
        self.db=db
        self.by_slot={p.slot:p for p in publishers}
        self.root=Path(root)
        self.on_commit=on_commit
        self.capacity,self.batch_size,self.flush_seconds=capacity,batch_size,flush_seconds
        self.pending={}
        self.wake=asyncio.Event()
        self.root.mkdir(mode=0o700,exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise StateError("Unsafe receipt spool")
        fsync_dir(self.root.parent)
        for path in sorted(self.root.glob("*.json")):
            token=path.stem
            if not TOKEN.fullmatch(token):
                raise StateError("Invalid receipt spool filename")
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,"rb") as stream:
                st=os.fstat(stream.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>16384:
                    raise StateError("Invalid receipt spool file")
                raw=stream.read(16385)
            try:
                entry=json.loads(raw)
                self._decode(token,entry)
            except (ValueError,TypeError,KeyError) as exc:
                raise StateError("Invalid receipt spool data") from exc
            self.pending[token]=entry
            if len(self.pending)>capacity:
                raise StateError("Receipt spool exceeds capacity")
        if self.pending: self.wake.set()

    def tokens(self):
        return tuple(self.pending)

    def _decode(self,token,entry):
        if not TOKEN.fullmatch(token) or not isinstance(entry,dict) or set(entry)!={"slot","size","receipt"}:
            raise StateError("Invalid receipt journal record")
        slot,size=entry["slot"],entry["size"]
        if type(slot) is not int or slot not in self.by_slot or type(size) is not int or size<=0:
            raise StateError("Invalid receipt journal owner or size")
        r=RemoteReceipt(**entry["receipt"])
        if (type(r.destination_id) is not int or type(r.message_id) is not int or r.message_id<=0
            or not isinstance(r.part_key,str) or not r.part_key
            or not isinstance(r.sha256,str) or not SHA.fullmatch(r.sha256)
            or type(r.size_bytes) is not int or r.size_bytes!=size
            or r.request_token!=token or not isinstance(r.filename,str)
            or not r.filename):
            raise StateError("Invalid journal receipt")
        return self.by_slot[slot],r,size

    def _persist(self,token,entry):
        target=self.root/(token+".json")
        tmp=self.root/("."+token+"."+uuid.uuid4().hex+".tmp")
        raw=json.dumps(entry,ensure_ascii=True,separators=(",",":")).encode()
        if len(raw)>16384:
            raise StateError("Receipt too large")
        try:
            fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,"wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp,target)
            fsync_dir(self.root)
        finally:
            if tmp.exists(): tmp.unlink()

    async def submit(self,p,token,receipt,size):
        entry={"slot":p.slot,"size":size,"receipt":asdict(receipt)}
        self._decode(token,entry)
        row=p._get(token)
        if (row["stage"]!="ambiguous" or row["candidate_message_id"]!=receipt.message_id
            or row["part_key"]!=receipt.part_key or row["sha256"]!=receipt.sha256
            or receipt.destination_id!=p.dest):
            raise PublishHeld("Buffered receipt identity mismatch")
        if token in self.pending:
            if self.pending[token]!=entry: raise StateError("Conflicting buffered receipt")
            return
        if len(self.pending)>=self.capacity:
            raise StateError("Receipt buffer full")
        # No network or SQLite lock during journal fsync. If killed before
        # publication of this journal, durable ACK reconciliation re-verifies.
        await asyncio.to_thread(self._persist,token,entry)
        self.pending[token]=entry
        self.wake.set()

    def _already_committed(self,p,token,r,size):
        row=p._get(token)
        if row["stage"]!="posted" or row["state"]!="posted":
            return False
        if (row["candidate_message_id"]!=r.message_id or row["sha256"]!=r.sha256
            or row["part_key"]!=r.part_key or p.dest!=r.destination_id
            or not self.db.conn.execute("""SELECT 1 FROM upload_proofs
                WHERE destination_id=? AND message_id=? AND part_key=? AND sha256=? AND size_bytes=?""",
                (p.dest,r.message_id,r.part_key,r.sha256,size)).fetchone()):
            raise StateError("Committed receipt conflicts with journal")
        return True

    def flush(self):
        batch=list(self.pending.items())[:self.batch_size]
        if not batch: return []
        committed=[]
        # One transaction; any error rolls back the whole batch and retains
        # all journal records. No cleanup is notified before commit returns.
        with self.db.tx():
            for token,entry in batch:
                p,r,size=self._decode(token,entry)
                if not self._already_committed(p,token,r,size):
                    p._confirm_tx(token,r,size)
                committed.append((token,p.slot,p._get(token)["path"]))
        return committed

    def _forget(self,token):
        path=self.root/(token+".json")
        path.unlink(missing_ok=True)
        fsync_dir(self.root)

    async def run_once(self):
        if not self.pending:
            self.wake.clear()
            if not self.pending:
                try: await asyncio.wait_for(self.wake.wait(),1)
                except TimeoutError: return None
        deadline=asyncio.get_running_loop().time()+self.flush_seconds
        while len(self.pending)<self.batch_size:
            remaining=deadline-asyncio.get_running_loop().time()
            if remaining<=0: break
            self.wake.clear()
            try: await asyncio.wait_for(self.wake.wait(),remaining)
            except TimeoutError: break
        committed=self.flush()
        for token,slot,path in committed:
            # A crash after commit and before journal unlink is idempotently
            # recovered. Maintenance cleanup is the fallback if notify is lost.
            await asyncio.to_thread(self._forget,token)
            self.pending.pop(token,None)
            self.on_commit(slot,path)
        return len(committed) or None
