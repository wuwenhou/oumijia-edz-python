"""RC23 phase 0: read-only upload pipeline baseline. No credentials, paths or tokens."""
import json
import math
import sqlite3
import time

KEYS = ("v4_interval", "v4_target", "v4_auto", "v8_max_mode",
        "next_send", "flood_until", "v5_proof_until", "v5_proof_streak")

def quantiles(values):
    values = sorted(values)
    if not values:
        return None
    return {k: round(values[max(0, math.ceil(len(values)*p)-1)], 3)
            for k, p in (("p50", .5), ("p95", .95), ("max", 1))}

def report(db, now):
    cfg = dict(db.execute("SELECT key,value FROM scanner_control WHERE key IN (" +
                          ",".join("?" for _ in KEYS) + ")", KEYS))
    interval = cfg.get("v4_interval")
    result = {"shared_interval_s": interval, "target_interval_s": cfg.get("v4_target"),
              "nominal_send_ceiling_per_h": round(3600/interval, 2) if interval and interval > 0 else None,
              "auto": cfg.get("v4_auto"), "max_mode": cfg.get("v8_max_mode"),
              "send_wait_s": round(max(0, cfg.get("next_send",0)-now),3),
              "flood_wait_s": round(max(0, cfg.get("flood_until",0)-now),3),
              "proof_wait_s": round(max(0, cfg.get("v5_proof_until",0)-now),3),
              "proof_streak": cfg.get("v5_proof_streak",0)}
    q = db.execute("SELECT count(*),COALESCE(sum(size_bytes),0),"
                   "count(ack_at),min(ack_at) FROM publisher_v4_queue").fetchone()
    result["queue"] = {"reserved":q[0], "bytes":q[1], "ack_pending":q[2],
                       "oldest_ack_age_s":round(max(0,now-q[3]),3) if q[3] is not None else None}
    result["windows"] = {}
    for minutes in (5,15,60):
        since = now-minutes*60
        ack = db.execute("""SELECT a.slot,x.ack_at,x.size_bytes FROM (
            SELECT token,ack_at,size_bytes FROM publisher_v4_queue WHERE ack_at BETWEEN ? AND ?
            UNION ALL
            SELECT token,ack_at,size_bytes FROM publisher_v4_confirmed WHERE ack_at BETWEEN ? AND ?
            AND NOT EXISTS(SELECT 1 FROM publisher_v4_queue q WHERE q.token=publisher_v4_confirmed.token)
            ) x JOIN publish_attempts a USING(token) ORDER BY x.ack_at""",(since,now,since,now)).fetchall()
        proof = db.execute("""SELECT a.slot,c.ack_at,c.verified_at,c.size_bytes
            FROM publisher_v4_confirmed c JOIN publish_attempts a USING(token)
            WHERE c.verified_at BETWEEN ? AND ? AND c.ack_at IS NOT NULL""",(since,now)).fetchall()
        result["windows"][str(minutes)] = {
            "ack_count":len(ack), "verified_count":len(proof),
            "ack_per_h":round(len(ack)*60/minutes,2),
            "verified_per_h":round(len(proof)*60/minutes,2),
            "ack_gap_s":quantiles([b[1]-a[1] for a,b in zip(ack,ack[1:])]),
            "ack_to_verified_s":quantiles([r[2]-r[1] for r in proof if r[2]>=r[1]]),
            "verified_mib":round(sum(r[3] for r in proof)/1024**2,3),
            "by_slot":{str(i):{"ack":sum(r[0]==i for r in ack),
                               "verified":sum(r[0]==i for r in proof)} for i in range(1,5)}}
    return result

def main():
    with sqlite3.connect("file:/data/state-v2.sqlite3?mode=ro",uri=True,timeout=5) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        print(json.dumps(report(db,time.time()),indent=2))
        db.rollback()

if __name__ == "__main__":
    main()
