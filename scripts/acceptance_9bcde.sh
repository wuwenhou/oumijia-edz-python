#!/bin/bash
# Host-only grouped acceptance. Does not start or recreate either service.
set -euo pipefail
umask 077
test "$(id -u)" = 0 || { echo "Run with sudo on Ubuntu Host"; exit 1; }
mode="${1:-live}"
[[ "$mode" == live || "$mode" == --offline-only || "$mode" == --permissions-only ]] || exit 2
repo=/home/oumijia/opencode/EDZ
base=/opt/oumijia/edz
envfile="$base/config/edz.env"
data="$base/data"
splitter="$base/source/vendor/edzsplit/edzsplit"
exec 9>/run/lock/oumijia-edz-acceptance.lock
flock -n 9 || { echo "Acceptance already running"; exit 1; }
[[ "$(docker container inspect --format '{{.State.Running}}' edz)" == false ]] || {
    echo "STOP: EDZ production must be stopped"; exit 1;
}
gitcmd=(git -c "safe.directory=$repo" -C "$repo")
[[ "$("${gitcmd[@]}" symbolic-ref --short HEAD)" == chatgpt/edz-phase1-20261202 ]] || {
    echo "Unexpected development branch"; exit 1;
}
commit=$("${gitcmd[@]}" rev-parse HEAD)
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || exit 1
[[ -x "$splitter" && -d "$data" ]] || { echo "Missing verified splitter or data directory"; exit 1; }
context=$(mktemp -d /tmp/edz-acceptance.XXXXXXXX)
trap 'rm -rf -- "$context"' EXIT
"${gitcmd[@]}" archive "$commit" | tar -xf - -C "$context"
install -m 755 "$splitter" "$context/acceptance-edzsplit"
cat > "$context/Dockerfile.acceptance" <<'DOCKER'
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MAX_GROUP_GIB=150 DATA_DIR=/data
RUN apt-get update && apt-get install -y --no-install-recommends p7zip-full ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt pytest
COPY . .
RUN install -m 755 acceptance-edzsplit /usr/local/bin/edzsplit \
    && groupadd -g 10001 edz && useradd -u 10001 -g 10001 -m edz
USER 10001:10001
DOCKER
: > "$context/Dockerfile.acceptance.dockerignore"
image="oumijia/edz-acceptance:${commit:0:12}"
echo "===== 9B / 9C: OFFLINE ACCEPTANCE $commit ====="
docker build -t "$image" -f "$context/Dockerfile.acceptance" "$context"
offline=(docker run --rm --network none --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g,mode=1777 --memory 4g --cpus 2 --security-opt no-new-privileges "$image")
"${offline[@]}" python --version
"${offline[@]}" python -m pytest tests -q -p no:cacheprovider
"${offline[@]}" edzsplit version
docker run --rm --network none --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g,mode=1777 --memory 4g --cpus 2 --security-opt no-new-privileges -w /tmp "$image" edzsplit selftest
echo "9B_MODULE_REGRESSION=PASS; FULL_LIVE_RUNTIME=NOT_YET_ACCEPTED"
echo "9C_PYTHON_AND_SPLITTER_SELFTEST=PASS; EPLAN_IMPORT=NOT_TESTED"
if [[ "$mode" == --offline-only ]]; then
    exit 0
fi
[[ -t 0 && -t 1 ]] || { echo "Run live acceptance from interactive terminal"; exit 1; }
[[ -f "$envfile" && ! -L "$envfile" ]] || { echo "Missing local config"; exit 1; }
live=(docker run --rm --network bridge --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777
    --memory 4g --cpus 2 --security-opt no-new-privileges
    --env-file "$envfile" -e DATA_DIR=/data -e MAX_GROUP_GIB=150
    -v "$data:/data")
echo "===== 9D: TELEGRAM READ-ONLY PERMISSION CHECK ====="
"${live[@]}" "$image" python -m edzbot.bot_preflight_v2
"${live[@]}" -it "$image" python -m edzbot.read_cli_v2 login --reader 1
read -r -p "Confirm Reader 1 user ID displayed above: " reader
[[ "$reader" =~ ^[1-9][0-9]*$ ]] || { echo "Invalid Reader 1 ID"; exit 1; }
"${live[@]}" -e "READER_USER_ID=$reader" "$image" python -m edzbot.read_cli_v2 probe --reader 1
"${live[@]}" -it "$image" python -m edzbot.read_cli_v2 login --reader 2
read -r -p "Confirm Reader 2 user ID displayed above: " reader2
[[ "$reader2" =~ ^[1-9][0-9]*$ && "$reader2" != "$reader" ]] || { echo "Reader accounts must be distinct"; exit 1; }
"${live[@]}" -e "READER_USER_ID=$reader2" "$image" python -m edzbot.read_cli_v2 probe --reader 2
echo "9D_TWO_READER_AND_BOT_PERMISSION_PROBE=PASS; LIVE_SEND_CONTROL_NOT_TESTED"
if [[ "$mode" == --permissions-only ]]; then
    echo "Permissions checked; catalog and inventory not started; production still stopped"
    exit 0
fi
read -r -p "Type BACKED_UP only after verifying an offline SQLite backup (or confirming no v2 DB exists): " backup_answer
[[ "$backup_answer" == BACKED_UP ]] || { echo "Catalog not started"; exit 2; }
echo "===== 9E: SOURCE METADATA CATALOG ====="
"${live[@]}" -e "READER_USER_ID=$reader" "$image" python -m edzbot.read_cli_v2 catalog --reader 1
echo "===== 9E: DESTINATION CAPTION INVENTORY (NO DOWNLOADS) ====="
echo "Stop ALL other writers/edits/deletions on destination before continuing."
read -r -p "Type FROZEN only if destination is actually frozen and redistribution is authorized: " answer
[[ "$answer" == FROZEN ]] || { echo "Destination inventory not started"; exit 2; }
"${live[@]}" -e "READER_USER_ID=$reader" -e EDZ_DESTINATION_FROZEN=true "$image" python -m edzbot.read_cli_v2 inventory --reader 1
"${live[@]}" "$image" python -c '
import os, sqlite3, json, sys
c=sqlite3.connect("file:/data/state-v2.sqlite3?mode=ro",uri=True)
sources=[int(x.strip()) for x in os.environ["SOURCE_CHATS"].split(",") if x.strip()]
dest=int(os.environ["DEST_CHAT"])
source_rows=c.execute("SELECT chat_id,initial_complete FROM source_scan_status").fetchall()
complete_sources={r[0] for r in source_rows if r[1]}
d=c.execute("SELECT complete,highwater FROM destination WHERE chat_id=?",(dest,)).fetchone()
unresolved=c.execute("SELECT count(*) FROM inventory_unresolved WHERE destination_id=?",(dest,)).fetchone()[0]
paused=c.execute("SELECT paused FROM runtime_control").fetchone()[0]
upload=c.execute("SELECT enabled FROM publish_policy").fetchone()[0]
parts=c.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=?",(dest,)).fetchone()[0]
ok=set(sources).issubset(complete_sources) and d is not None and d[0]==1 and unresolved==0 and paused==1 and upload==0
print(json.dumps({"9E_complete":bool(ok),"source_files":c.execute("SELECT count(*) FROM source_files").fetchone()[0],"distinct_destination_parts":parts,"unresolved":unresolved,"paused":paused,"upload":upload}))
sys.exit(0 if ok else 2)
'
echo "9E_COMPLETE; PRODUCTION STILL STOPPED"
echo "Remaining: full live runtime / publisher and control transport, EPLAN import, backups and HELD integration, controlled production cutover."
