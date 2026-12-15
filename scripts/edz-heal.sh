#!/bin/bash
# Self-healing maintenance for the EDZ pipeline after network disruptions.
#
# - When the ACK queue is at/over THRESHOLD and every ambiguous attempt is old
#   and unproven on the destination, archive them (journaled, D-09) and restart
#   the service so publishing resumes.
# - Requeue download jobs held by network errors.
# - Never deletes Telegram-side evidence; every removed row is journaled.
# Runs as oumijia via cron and uses the docker group.
set -u
THRESHOLD=${THRESHOLD:-200}
MIN_AGE=${MIN_AGE:-7200}
LOG=/home/oumijia/edz-heal.log
LOCK=/home/oumijia/.edz-heal.lock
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
log "queue=$COUNT ack_pending=$PENDING"

if [ -n "${COUNT:-}" ] && [ "$COUNT" -ge "$THRESHOLD" ]; then
  # ZERO-DOWNTIME MODE: never stop/restart the production service from the timer.
  # Archiving needs exclusive locks, so it is deferred to a rolling runtime fix
  # or an owner-approved maintenance window.
  log "QUEUE_HIGH queue=$COUNT archive_deferred zero_downtime_mode"
  COUNT=0
fi
if false; then
  TS=$(date -u +%Y%m%dT%H%M%SZ)
  docker stop -t 60 edz-v2-production >>"$LOG" 2>&1
  RESULT=$(docker run --rm -v /opt/oumijia/edz/data:/data -v /home/oumijia/edz-tools:/tools:ro \
    oumijia/edz-production-v2:rc27-fixes-20261210 python /tools/archive_unproven_v1.py \
    --db /data/state-v2.sqlite3 --apply --journal "/data/backups/unproven-archive-auto-$TS.jsonl" \
    --locks --min-age-seconds "$MIN_AGE" --only-no-evidence 2>&1 | tr '\n' ' ')
  docker start edz-v2-production >>"$LOG" 2>&1
  log "archive: $RESULT"
fi

# Requeue downloads held by network errors (resumable, hash-verified partials).
docker exec edz-v2-production python -c "
import sqlite3
db=sqlite3.connect('/data/state-v2.sqlite3',timeout=30)
db.execute('PRAGMA busy_timeout=30000')
with db:
    n=db.execute(\"UPDATE jobs SET state='queued',token=NULL WHERE stage='download' AND state='held' AND EXISTS(SELECT 1 FROM download_state ds WHERE ds.job_id=jobs.id AND ds.reason IN ('ConnectionError','TimeoutError','OperationalError'))\").rowcount
print('requeued', n)
" >>"$LOG" 2>&1
log "done"
