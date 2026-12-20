#!/usr/bin/env bash
# Long-running edz_lite worker (container entrypoint).
#
# Loop: run the ordered queue -> idle -> repeat.  A source scan runs only when
# scan_state.next_scan_at is due (monthly schedule or an operator /scan).
# Operator pause (/pause) is honoured at the next unit boundary by the runner
# itself; this loop also parks while the control.paused flag is set.
#
# Background helpers (never allowed to stop the pipeline):
#   notify-daemon  polls new Errors/events/disk/summary and dispatches alerts
#   control-bot    receives /pause /resume /scan /status from the control group
#
# Required environment:
#   EDZ_LITE_DB          SQLite path (e.g. /data/control.sqlite3)
#   EDZ_LITE_DATA        data dir (work/, logs/, lock) (e.g. /data)
#   TG_API_ID, TG_API_HASH, TG_SESSION   Telegram credentials + session file
# Optional:
#   EDZ_LITE_7Z, EDZ_LITE_EDZSPLIT        tool paths
#   EDZ_LITE_SLEEP_IDLE   seconds to sleep when the queue is empty (default 60)
#   EDZ_LITE_SLEEP_ERROR  seconds to sleep on errors/paused units (default 300)
#   EDZ_LITE_SLEEP_OPERATOR_PAUSE  seconds to sleep while /pause is active (default 5)
#   EDZ_LITE_NOTIFY_INTERVAL  notify-daemon poll interval seconds (default 15)
#   EDZ_LITE_BOOT_ID      unique id for the startup notification (auto if unset)
#   EDZ_LITE_NOTIFY_*     notification config (token falls back to TG_SENDER_4_TOKEN)
#   EDZ_LITE_CONTROL_*    control bot config (admin ids, poll timeout)
set -u

: "${EDZ_LITE_DB:?EDZ_LITE_DB is required}"
: "${EDZ_LITE_DATA:?EDZ_LITE_DATA is required}"

SLEEP_IDLE="${EDZ_LITE_SLEEP_IDLE:-60}"
SLEEP_ERROR="${EDZ_LITE_SLEEP_ERROR:-300}"
SLEEP_OPERATOR_PAUSE="${EDZ_LITE_SLEEP_OPERATOR_PAUSE:-5}"
SEND_DELAY="${EDZ_LITE_SEND_DELAY:-0.5}"
PARALLEL_POSTS="${EDZ_LITE_PARALLEL_POSTS:-4}"
NOTIFY_INTERVAL="${EDZ_LITE_NOTIFY_INTERVAL:-15}"
BOOT_ID="${EDZ_LITE_BOOT_ID:-$(date -u '+%Y%m%dT%H%M%SZ')-$$}"
export EDZ_LITE_BOOT_ID="$BOOT_ID"

log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S')] $*"; }

count_query() {
    python - "$1" <<'PY'
import os, sqlite3, sys, time
sql = sys.argv[1]
conn = sqlite3.connect("file:" + os.environ["EDZ_LITE_DB"] + "?mode=ro", uri=True)
try:
    params = (time.time(),) if "?" in sql else ()
    value = conn.execute(sql, params).fetchone()[0]
finally:
    conn.close()
print(int(value or 0))
PY
}

meta_flag() {
    count_query \
        "SELECT CASE WHEN value='1' THEN 1 ELSE 0 END FROM meta WHERE key='$1'" \
        2>/dev/null || echo 0
}

mkdir -p "$EDZ_LITE_DATA/work" "$EDZ_LITE_DATA/logs"

# Additive schema migration (adds the internal notifications table) before
# any helper opens the database.
python - <<'PY' 2>/dev/null || log "schema init warning (continuing)"
import os
from edz_lite import db as dbm
conn = dbm.open_store(os.environ["EDZ_LITE_DB"])
conn.close()
PY

log "boot id $BOOT_ID"

# Background operator helpers.  They run independently and log to the same
# container stdout; failures inside them never affect the pipeline loop.
python -m edz_lite notify-daemon --db "$EDZ_LITE_DB" --interval "$NOTIFY_INTERVAL" &
NOTIFY_PID=$!
python -m edz_lite control-bot --db "$EDZ_LITE_DB" &
CONTROL_PID=$!

cleanup() {
    trap - EXIT INT TERM
    kill "$NOTIFY_PID" "$CONTROL_PID" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 0' INT TERM

# Startup notification (non-fatal; queued for retry if Telegram is unreachable).
python -m edz_lite notify-startup --db "$EDZ_LITE_DB" --boot-id "$BOOT_ID" \
    || log "notify-startup failed (non-fatal)"

while true; do
    op_paused=$(meta_flag "control.paused")
    if [ "${op_paused:-0}" = "1" ]; then
        log "operator pause active - sleep ${SLEEP_OPERATOR_PAUSE}s"
        sleep "$SLEEP_OPERATOR_PAUSE"
        continue
    fi

    due=$(count_query \
        "SELECT COUNT(*) FROM scan_state WHERE next_scan_at IS NULL OR next_scan_at <= ?" 2>/dev/null || echo 0)
    if [ "${due:-0}" -gt 0 ]; then
        log "source scan due ($due chat) - scanning sources"
        if ! python -m edz_lite scan --db "$EDZ_LITE_DB" --data-dir "$EDZ_LITE_DATA" --live; then
            log "scan failed - backing off"
            sleep "$SLEEP_ERROR"
            continue
        fi
    fi

    op_paused=$(meta_flag "control.paused")
    if [ "${op_paused:-0}" = "1" ]; then
        continue
    fi

    log "run start (parallel_posts=$PARALLEL_POSTS send_delay=$SEND_DELAY)"
    python -m edz_lite run --db "$EDZ_LITE_DB" --data-dir "$EDZ_LITE_DATA" \
        --live --send-delay "$SEND_DELAY" --parallel-posts "$PARALLEL_POSTS"
    rc=$?
    op_paused=$(meta_flag "control.paused")
    scan_pending=$(meta_flag "control.scan_pending")
    paused=$(count_query "SELECT COUNT(*) FROM units WHERE status='paused'" 2>/dev/null || echo 1)
    if [ "${op_paused:-0}" = "1" ]; then
        log "run rc=$rc operator_pause - sleep ${SLEEP_OPERATOR_PAUSE}s"
        sleep "$SLEEP_OPERATOR_PAUSE"
    elif [ "$rc" -eq 0 ] && [ "${scan_pending:-0}" = "1" ]; then
        log "run rc=$rc scan requested - continuing immediately"
        continue
    elif [ "$rc" -ne 0 ] || [ "${paused:-1}" -gt 0 ]; then
        log "run rc=$rc paused=$paused - sleep ${SLEEP_ERROR}s"
        sleep "$SLEEP_ERROR"
    else
        log "run rc=$rc - sleep ${SLEEP_IDLE}s"
        sleep "$SLEEP_IDLE"
    fi
done
