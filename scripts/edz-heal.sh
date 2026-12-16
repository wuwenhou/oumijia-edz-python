#!/bin/bash
# Self-healing maintenance for the EDZ pipeline (no service restart required).
# Never stops or restarts the production service, never deletes source/partial data.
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

# 0) v21: retire provably unproven ambiguous tokens from ACK-queue capacity.
#    Reversible marker, journalled, no claim/source/partial deletion, no resend.
docker exec -i edz-v2-production python -c "
from edzbot.retire_unproven_v1 import ensure_schema, retire_once
from edzbot.state_v2 import StateV2
db=StateV2('/data/state-v2.sqlite3')
try:
    with db.tx(): ensure_schema(db)
    n=retire_once(db, min_age=1800, max_per_tick=256,
                  journal_path='/data/backups/retired-unproven.jsonl')
    print('retired_unproven', n)
finally:
    db.close()
" >>"$LOG" 2>&1 || log "retire_unproven unavailable (old image)"

# 1) Relieve admitted-volume-group reservation deadlock (reversible, no data deleted).
docker run --rm -v /opt/oumijia/edz/data:/data -v "$TOOLS":/tools:ro "$IMAGE" \
  python /tools/edz-unadmit-deadlocked.py >>"$LOG" 2>&1

# 2) Requeue downloads held by recoverable errors (resumable, hash-verified partials).
#    FileReferenceExpiredError: clear ONLY the stale Telegram document_id BEFORE
#    requeue so retry re-resolves a fresh reference; partial bytes/checksum stay.
docker exec edz-v2-production python -c "
import sqlite3
db=sqlite3.connect('/data/state-v2.sqlite3',timeout=30)
db.execute('PRAGMA busy_timeout=30000')
with db:
    cleared=db.execute(\"UPDATE download_state SET document_id=NULL,retry_at=0 WHERE reason='FileReferenceExpiredError' AND job_id IN (SELECT id FROM jobs WHERE stage='download' AND state='held')\").rowcount
    n=db.execute(\"UPDATE jobs SET state='queued',token=NULL WHERE stage='download' AND state='held' AND EXISTS(SELECT 1 FROM download_state ds WHERE ds.job_id=jobs.id AND ds.reason IN ('ConnectionError','TimeoutError','OperationalError','FileReferenceExpiredError'))\").rowcount
print('cleared_expired_refs',cleared,'requeued', n)
" >>"$LOG" 2>&1

log "done"
