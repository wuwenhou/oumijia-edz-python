#!/usr/bin/env bash
# Long-running edz_lite worker (container entrypoint).
#
# Loop: run the ordered queue -> idle -> repeat.  A monthly source scan runs
# only when scan_state.next_scan_at is due.  If any unit is paused (operator
# action required) the loop backs off instead of hammering Telegram.
#
# Required environment:
#   EDZ_LITE_DB          SQLite path (e.g. /data/control.sqlite3)
#   EDZ_LITE_DATA        data dir (work/, logs/, lock) (e.g. /data)
#   TG_API_ID, TG_API_HASH, TG_SESSION   Telegram credentials + session file
# Optional:
#   EDZ_LITE_7Z, EDZ_LITE_EDZSPLIT        tool paths
#   EDZ_LITE_SLEEP_IDLE   seconds to sleep when the queue is empty (default 60)
#   EDZ_LITE_SLEEP_ERROR  seconds to sleep on errors/paused units (default 300)
set -u

: "${EDZ_LITE_DB:?EDZ_LITE_DB is required}"
: "${EDZ_LITE_DATA:?EDZ_LITE_DATA is required}"

SLEEP_IDLE="${EDZ_LITE_SLEEP_IDLE:-60}"
SLEEP_ERROR="${EDZ_LITE_SLEEP_ERROR:-300}"
SEND_DELAY="${EDZ_LITE_SEND_DELAY:-0.5}"
PARALLEL_POSTS="${EDZ_LITE_PARALLEL_POSTS:-4}"

log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] $*"; }

count_query() {
    python - "$1" <<'PY'
import os, sqlite3, sys, time
sql = sys.argv[1]
conn = sqlite3.connect("file:" + os.environ["EDZ_LITE_DB"] + "?mode=ro", uri=True)
try:
    value = conn.execute(sql, (time.time(),)).fetchone()[0]
finally:
    conn.close()
print(int(value or 0))
PY
}

mkdir -p "$EDZ_LITE_DATA/work" "$EDZ_LITE_DATA/logs"

while true; do
    due=$(count_query \
        "SELECT COUNT(*) FROM scan_state WHERE next_scan_at IS NULL OR next_scan_at <= ?" 2>/dev/null || echo 0)
    if [ "${due:-0}" -gt 0 ]; then
        log "monthly scan due ($due chat) - scanning sources"
        if ! python -m edz_lite scan --db "$EDZ_LITE_DB" --data-dir "$EDZ_LITE_DATA" --live; then
            log "scan failed - backing off"
            sleep "$SLEEP_ERROR"
            continue
        fi
    fi

    log "run start (parallel_posts=$PARALLEL_POSTS send_delay=$SEND_DELAY)"
    python -m edz_lite run --db "$EDZ_LITE_DB" --data-dir "$EDZ_LITE_DATA" \
        --live --send-delay "$SEND_DELAY" --parallel-posts "$PARALLEL_POSTS"
    rc=$?
    paused=$(count_query "SELECT COUNT(*) FROM units WHERE status='paused'" 2>/dev/null || echo 1)
    if [ "$rc" -ne 0 ] || [ "${paused:-1}" -gt 0 ]; then
        log "run rc=$rc paused=$paused - sleep ${SLEEP_ERROR}s"
        sleep "$SLEEP_ERROR"
    else
        log "run rc=$rc - sleep ${SLEEP_IDLE}s"
        sleep "$SLEEP_IDLE"
    fi
done
