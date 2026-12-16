#!/bin/bash
# Self-healing maintenance for the EDZ pipeline (zero-downtime).
# Never stops or restarts the production service.
set -u
THRESHOLD=${THRESHOLD:-200}
LOG=/home/oumijia/edz-heal.log
LOCK=/home/oumijia/.edz-heal.lock
TOOLS=/home/oumijia/edz-tools
IMAGE=oumijia/edz-production-v2:rc27-fixes-20261210
exec 9>"$LOCK"
flock -n 9 || exit 0
log() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }

if ! docker ps --filter name=edz-v2-production --format '{{.Names}}' | grep -q edz-v2-production; then
  log "service not running; skip"
  exit 0
fi

read -r COUNT PENDING <<EOF
$(docker exec edz-v2-production python -c "
import sqlite3
db=sqlite3.connect('file:/data/state-v2.sqlite3?mode=ro',uri=True)
n,p=db.execute('SELECT count(*), COALESCE(SUM(ack_at IS NOT NULL),0) FROM publisher_v4_queue').fetchone()
print(n,p)
" 2>/dev/null)
EOF
log "queue=${COUNT:-?} ack_pending=${PENDING:-?}"
if [ -n "${COUNT:-}" ] && [ "$COUNT" -ge "$THRESHOLD" ]; then
  log "QUEUE_HIGH queue=$COUNT archive_deferred zero_downtime_mode"
fi

# 1) Relieve admitted-volume-group reservation deadlock (reversible, no data deleted).
docker run --rm -v /opt/oumijia/edz/data:/data -v "$TOOLS":/tools:ro "$IMAGE" \
  python /tools/edz-unadmit-deadlocked.py >>"$LOG" 2>&1

# 2) Requeue downloads held by network errors (resumable, hash-verified partials).
docker exec edz-v2-production python -c "
import sqlite3
db=sqlite3.connect('/data/state-v2.sqlite3',timeout=30)
db.execute('PRAGMA busy_timeout=30000')
with db:
    n=db.execute(\"UPDATE jobs SET state='queued',token=NULL WHERE stage='download' AND state='held' AND EXISTS(SELECT 1 FROM download_state ds WHERE ds.job_id=jobs.id AND ds.reason IN ('ConnectionError','TimeoutError','OperationalError'))\").rowcount
print('requeued', n)
" >>"$LOG" 2>&1

log "done"
