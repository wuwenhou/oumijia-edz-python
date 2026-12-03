#!/usr/bin/env bash
# Read-only diagnostics. Never print environment/config/session contents.
set -euo pipefail
name=edz-v2-production
echo '=== Runtime ==='
docker inspect -f 'Image={{.Config.Image}} Status={{.State.Status}} Restarts={{.RestartCount}} Started={{.State.StartedAt}}' "$name"
docker stats --no-stream "$name"
df -h /opt/oumijia/edz/data
echo '=== SQLite read-only snapshot ==='
docker exec -i "$name" python - <<'PY'
import sqlite3, time, datetime
db = sqlite3.connect("file:/data/state-v2.sqlite3?mode=ro", uri=True, timeout=3)
db.execute("PRAGMA query_only=ON")
db.execute("BEGIN")
queries = {
 "schema": "PRAGMA user_version",
 "jobs": "SELECT stage,state,count(*) FROM jobs GROUP BY stage,state",
 "publish": "SELECT state,count(*) FROM publish GROUP BY state",
 "publish reasons": "SELECT stage,reason,count(*) FROM publish_attempts WHERE stage IN ('ambiguous','held') GROUP BY stage,reason",
 "inventory": "SELECT cursor,complete FROM filename_inventory",
 "caption": "SELECT state,count(*) FROM caption_fill_queue GROUP BY state",
 "pause": "SELECT paused FROM runtime_control",
 "upload": "SELECT enabled FROM publish_policy",
 "cleanup": "SELECT state,count(*),sum(size_bytes) FROM cleanup_journal GROUP BY state",
 "incidents open": "SELECT count(*) FROM incidents WHERE resolved=0",
 "active downloads": "SELECT j.id,f.size_bytes,COALESCE(d.durable_bytes,0) FROM jobs j JOIN source_files f USING(chat_id,message_id) LEFT JOIN download_state d ON d.job_id=j.id WHERE j.stage='download' AND j.state='active'",
 "download reservations": "SELECT COALESCE(sum(reserved_bytes),0) FROM download_state",
 "download wait reasons": "SELECT reason,count(*) FROM download_state WHERE reason IS NOT NULL GROUP BY reason ORDER BY count(*) DESC LIMIT 15",
 "volume plan": "SELECT admitted,count(*) FROM volume_plan GROUP BY admitted",
 "heartbeat": "SELECT worker,state,last_seen FROM worker_heartbeats ORDER BY worker",
 "source backups": "SELECT origin,state,count(*) FROM source_backups GROUP BY origin,state"
}
for label, sql in queries.items():
    print("\n==", label, "==")
    try:
        for row in db.execute(sql):
            # Reasons from DB are controlled diagnostics; suppress arbitrary paths/URLs.
            if label in ("publish reasons","download wait reasons"):
                row = tuple(v if not isinstance(v,str) else ("[redacted]" if any(x in v.lower() for x in ("http", "token=", "api_hash", "session", "/opt/", "/data/")) else v[:160]) for v in row)
            print(row)
    except sqlite3.Error as exc:
        print("UNAVAILABLE", getattr(exc,"sqlite_errorname",type(exc).__name__))
r=db.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
print("\nCooldown remaining seconds:", max(0,round(r[0]-time.time())) if r else 0)
db.rollback()
db.close()
PY
echo '=== Recent worker events (review locally; do not share secrets) ==='
docker logs --tail 80 "$name" 2>&1
