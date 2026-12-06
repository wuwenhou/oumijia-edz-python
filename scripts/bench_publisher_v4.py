"""Synthetic offline benchmark. No network, no Telegram, no real EDZ files."""
import argparse
import asyncio
import hashlib
import json
import tempfile
import time
from pathlib import Path
from edzbot.state_v2 import StateV2
from edzbot.publisher_v2 import Publisher, RemoteReceipt, set_publish_enabled
from edzbot.publisher_v4 import AckQueue, VerificationWorker

DEST=-2001
class Remote:
    def __init__(self): self.receipts={}
    async def send(self,dest,path,token):
        await asyncio.sleep(0)
        b=path.read_bytes()
        k=b.decode()
        mid=len(self.receipts)+1
        self.receipts[mid]=RemoteReceipt(dest,mid,k,hashlib.sha256(b).hexdigest(),len(b),k+".edz",token)
        return mid
    async def verify(self,dest,mid):
        await asyncio.sleep(0)
        return self.receipts[mid]
    async def find(self,dest,token):
        return None

async def run(root,count):
    db=StateV2(root/"state.sqlite")
    try:
        db.bind_destination(DEST)
        db.add_source(-101)
        db.conn.execute("INSERT INTO filename_inventory VALUES(?,0,1)",(DEST,))
        with db.tx():
            for i in range(1,count+1):
                k=f"P{i:06d}"
                path=root/(k+".edz")
                b=k.encode()
                path.write_bytes(b)
                sha=hashlib.sha256(b).hexdigest()
                db.conn.execute("INSERT INTO source_files VALUES(-101,?,?, 'edz',?)",(i,path.name,len(b)))
                db._part(k)
                oid=db.conn.execute("INSERT INTO outputs(part_key,chat_id,message_id,path,sha256) VALUES(?,-101,?,?,?)",(k,i,str(path),sha)).lastrowid
                db.conn.execute("INSERT INTO output_validation(output_id,sha256,generated) VALUES(?,?,0)",(oid,sha))
        queue=AckQueue(db)
        remote=Remote()
        pubs=[Publisher(db,remote,slot=i,account_id=100+i,destination_id=DEST,roots=[root],
            max_upload_bytes=100,manifest_reader=lambda p:(p.read_text(),),filename_only=True,ack_queue=queue) for i in range(1,5)]
        db.conn.execute("UPDATE runtime_control SET paused=0")
        set_publish_enabled(db,DEST,True)
        verifier=VerificationWorker(queue,pubs)
        start=time.monotonic()
        confirmed=0
        while confirmed<count:
            sent=await asyncio.gather(*(p.run_once() for p in pubs))
            n=0
            while await verifier.run_once()=="posted":
                n+=1
            confirmed+=n
            if not n and not any(x=="awaiting_verification" for x in sent):
                raise RuntimeError("Benchmark stalled")
        elapsed=time.monotonic()-start
        assert len(remote.receipts)==count and queue.stats()["v4_reserved"]==0
        assert db.conn.execute("SELECT count(*) FROM upload_proofs").fetchone()[0]==count
        assert db.conn.execute("PRAGMA foreign_key_check").fetchone() is None
        print(json.dumps({"mode":"synthetic_fake_transport_no_rate_limit","confirmed":count,"seconds":round(elapsed,3),"internal_equivalent_per_hour":round(count*3600/elapsed)}))
    finally: db.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--count",type=int,default=400)
    args=parser.parse_args()
    if not 1<=args.count<=4000: parser.error("count must be 1..4000")
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(run(Path(tmp),args.count))
