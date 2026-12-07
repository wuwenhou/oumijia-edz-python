"""Offline RC18 proof benchmark with real local files and SQLite checkpoints.

Run in an isolated test container: python -m edzbot.benchmark_v18
No Telegram calls, production database, or production artifacts.
"""
import argparse
import asyncio
from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

from . import hash_proof_v6 as proof
from .performance_v18 import Profiler
from .proof_checkpoint_v12 import ProofCheckpoints
from .publisher_v2 import ProofSliceYield

MIB=1024**2
TOKEN="a"*32


class BenchmarkDB:
    def __init__(self,path):
        self.conn=sqlite3.connect(path,isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("CREATE TABLE IF NOT EXISTS publish_attempts(token TEXT PRIMARY KEY,stage TEXT)")
        self.conn.execute("INSERT OR IGNORE INTO publish_attempts VALUES(?,'ambiguous')",(TOKEN,))

    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise


def fixture(path,size):
    sha=hashlib.sha256()
    entries={}
    with path.open("wb") as f:
        for offset in range(0,size,MIB):
            chunk=hashlib.shake_256(str(offset).encode()).digest(min(MIB,size-offset))
            f.write(chunk)
            sha.update(chunk)
            entries[offset]=SimpleNamespace(offset=offset,limit=len(chunk),hash=hashlib.sha256(chunk).digest())
    return sha.hexdigest(),entries


async def measure(path,size,sha,entries,enabled,*,restart=False):
    dbpath=path.parent/("checkpoint-"+str(enabled)+"-"+str(restart)+".sqlite3")
    db=BenchmarkDB(dbpath)
    doc=SimpleNamespace(id=100,access_hash=200)
    def bind():
        return ProofCheckpoints(db).bind(TOKEN,-2001,100,doc,"test","test.edz",sha,size,path)
    cp=bind()
    profiler=Profiler(True,io_reader=lambda:None)
    calls=[]
    slices=0
    async def fetch(offset):
        calls.append(offset)
        return [entries[offset]]
    async def turn():
        return await proof.compare_ranges(fetch,path,size,sha,lambda:None,checkpoint=cp,slice_budget=8)
    proof._LOCAL_CONTEXTS.clear()
    started=time.monotonic()
    try:
        with patch.dict(os.environ,{"EDZ_HASH_CONTEXT_V18":str(enabled).lower()}):
            while True:
                slices+=1
                try:
                    await profiler.run("proof",turn)
                    break
                except ProofSliceYield:
                    if restart and slices==1:
                        saved=cp.load()
                        assert saved and saved[0]==8*MIB
                        db.conn.close()
                        proof._LOCAL_CONTEXTS.clear()
                        db=BenchmarkDB(dbpath)
                        cp=bind()
                        assert cp.load()==saved
                        other=ProofCheckpoints(db).bind(TOKEN,-2001,100,
                            SimpleNamespace(id=999,access_hash=200),"test","test.edz",sha,size,path)
                        assert other.load() is None
        assert cp.load() is None
        assert calls==list(entries)
        return dict(size_bytes=size,context_enabled=enabled,restart=restart,
            slices=slices,rpc=len(calls),
            local_read_bytes=profiler.snapshot()["workers"]["proof"]["proof_local_bytes"],
            wall_seconds=round(time.monotonic()-started,6))
    finally:
        db.conn.close()
        proof._LOCAL_CONTEXTS.clear()


async def run(sizes):
    results=[]
    with tempfile.TemporaryDirectory(prefix="edz-rc18-bench-") as root:
        for mib in sizes:
            folder=Path(root)/str(mib)
            folder.mkdir()
            path=folder/"test.edz"
            size=mib*MIB
            sha,entries=fixture(path,size)
            legacy=await measure(path,size,sha,entries,False)
            new=await measure(path,size,sha,entries,True)
            turns=list(range(8*MIB,size,8*MIB))+[size]
            assert legacy["local_read_bytes"]==sum(turns)
            eligible=size>=32*MIB
            expected_read=size*(2 if len(turns)>1 else 1) if eligible else sum(turns)
            assert new["local_read_bytes"]==expected_read
            assert legacy["rpc"]==new["rpc"]
            row=dict(mib=mib,legacy=legacy,v18=new,
                     logical_read_reduction_pct=round(100*(1-new["local_read_bytes"]/legacy["local_read_bytes"]),2))
            if mib>=24:
                recovered=await measure(path,size,sha,entries,True,restart=True)
                assert recovered["local_read_bytes"]==new["local_read_bytes"]+(8*MIB if eligible else 0)
                row["v18_restart"]=recovered
            results.append(row)
            path.unlink()
    print(json.dumps({"mode":"offline_mock_remote_real_file_sqlite","results":results},indent=2))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes",type=int,nargs="+",default=[8,16,24,31,32,64,128])
    args=parser.parse_args()
    if any(not 1<=n<=128 for n in args.sizes) or len(set(args.sizes))!=len(args.sizes):
        parser.error("Use unique sizes from 1 to 128 MiB")
    logging.basicConfig(level=logging.ERROR)
    asyncio.run(run(args.sizes))


if __name__=="__main__":
    main()
