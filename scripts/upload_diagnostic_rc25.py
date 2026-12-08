"""Read-only RC24 upload diagnostic. No Telegram session, network request or DB write."""
import importlib
import importlib.util
import inspect
import json
import sqlite3
import statistics
import time
from pathlib import Path

def report():
    import telethon
    from telethon import utils
    from telethon.client.uploads import UploadMethods
    print("TELETHON_VERSION =",telethon.__version__)
    aes=importlib.import_module("telethon.crypto.aes")
    print("CRYPTG_INSTALLED =",importlib.util.find_spec("cryptg") is not None)
    print("CRYPTG_ACTIVE =",getattr(aes,"cryptg",None) is not None)
    print("LIBSSL_ACTIVE =",bool(getattr(aes,"libssl",None) and getattr(aes.libssl,"encrypt_ige",None)))
    print("UPLOAD_SIGNATURE =",inspect.signature(UploadMethods.upload_file))
    source=inspect.getsource(UploadMethods.upload_file)
    print("UPLOAD_AWAIT_PER_PART =", "await self(request)" in source)
    print("UPLOAD_DEFAULT_PART_KIB:")
    for mib in (1,13,34,45,100,500):
        print(mib,utils.get_appropriated_part_size(mib*1024**2))
    print("===== LAST 60 ACKS =====")
    with sqlite3.connect("file:/data/state-v2.sqlite3?mode=ro",uri=True,timeout=5) as db:
        db.execute("PRAGMA query_only=ON")
        rows=db.execute("""SELECT a.slot,k.size_bytes,k.ack_at-a.started_at,
             c.updated_at-k.ack_at,k.ack_at
             FROM publish_ack_v24 k JOIN publish_attempts a USING(token)
             JOIN outputs o ON o.id=k.output_id
             LEFT JOIN cleanup_journal c ON c.path=o.path AND c.state='cleaned'
             ORDER BY k.ack_at DESC LIMIT 60""").fetchall()
        if rows:
            print("SAMPLE_COUNT",len(rows),"MiB",round(sum(r[1] for r in rows)/1024**2,2))
            for slot in range(1,5):
                group=[r for r in rows if r[0]==slot and r[2]>0]
                if group:
                    print("BOT",slot,"N",len(group),"MEDIAN_CYCLE",round(statistics.median(r[2] for r in group),3),
                          "EFFECTIVE_MiB_s",round(sum(r[1] for r in group)/1024**2/sum(r[2] for r in group),3))
            for label,lo,hi in (("0-1",0,1),("1-10",1,10),("10-25",10,25),("25+",25,float("inf"))):
                group=[r for r in rows if lo<=r[1]/1024**2<hi]
                if group:
                    print("SIZE_MiB",label,"N",len(group),"MEDIAN_CYCLE",round(statistics.median(r[2] for r in group),3))
            clean=[r[3] for r in rows if r[3] is not None and r[3]>=0]
            if clean: print("MEDIAN_CLEANUP_SECONDS",round(statistics.median(clean),3))
        now=time.time()
        for slot,stage,size,started in db.execute("""SELECT a.slot,a.stage,COALESCE(q.size_bytes,0),a.started_at
                 FROM publish_attempts a LEFT JOIN publisher_v4_queue q USING(token)
                 WHERE a.stage IN ('preparing','sending') ORDER BY a.slot"""):
            print("ACTIVE",slot,stage,"MiB",round(size/1024**2,2),"ELAPSED",round(now-started,2))
        for key in ("v4_interval","v24_bot_gap_seconds","next_send","flood_until","v5_proof_until"):
            row=db.execute("SELECT value FROM scanner_control WHERE key=?",(key,)).fetchone()
            if row:
                v=row[0]
                if key.endswith("_until") or key=="next_send": v=max(0,v-now)
                print(key,round(v,3))
    def net():
        rx=tx=0
        for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
            iface,values=line.split(":",1)
            if iface.strip()=="lo": continue
            fields=values.split()
            rx+=int(fields[0]); tx+=int(fields[8])
        return rx,tx
    before=net(); start=time.monotonic()
    time.sleep(15)
    after=net(); seconds=time.monotonic()-start
    print("PASSIVE_CONTAINER_NET_15S",json.dumps({"seconds":round(seconds,3),
        "rx_Mbps":round((after[0]-before[0])*8/seconds/1e6,3),
        "tx_Mbps":round((after[1]-before[1])*8/seconds/1e6,3)}))
    print("NOTE: all container traffic; not ISP speed or per-file wire throughput.")
if __name__=="__main__":
    report()
