#!/bin/bash
# Consolidated, resumable acceptance of existing modules. Never starts production.
set -euo pipefail
umask 077
[[ "$(id -u)" == 0 ]] || { echo "Run with sudo"; exit 1; }
repo=/home/oumijia/opencode/EDZ
base=/opt/oumijia/edz
data="$base/data"
envfile="$base/config/edz.env"
[[ $# == 2 && "$1" =~ ^[1-9][0-9]*$ && "$2" =~ ^[1-9][0-9]*$ && "$1" != "$2" ]] || { echo "Usage: acceptance_remaining.sh READER1_ID READER2_ID"; exit 2; }
reader1=$1
reader2=$2
[[ -f "$envfile" && ! -L "$envfile" && -f "$data/state-v2.sqlite3" ]] || { echo "Existing config and catalog required"; exit 2; }
exec 9>/run/lock/oumijia-edz-remaining.lock
flock -n 9 || { echo "Remaining acceptance already running"; exit 2; }
[[ "$(docker container inspect --format '{{.State.Running}}' edz)" == false ]] || { echo "STOP: EDZ production must be stopped"; exit 2; }
# Build pinned checkout and run offline regression using existing host script.
bash "$repo/scripts/acceptance_9bcde.sh" --offline-only
exec 8>/run/lock/oumijia-edz-acceptance.lock
flock -n 8 || { echo "Another acceptance is running"; exit 2; }
commit=$(git -c "safe.directory=$repo" -C "$repo" rev-parse HEAD)
image="oumijia/edz-acceptance:${commit:0:12}"
echo "===== DATABASE CHECK AND CONSISTENT LOCAL BACKUP ====="
python3 - "$data" "$base/acceptance-backups" <<'PY'
import datetime, fcntl, json, os, pathlib, sqlite3, sys
data, backups = map(pathlib.Path,sys.argv[1:])
fds=[]
try:
    for name in ("edzbot.lock","runtime.lock"):
        fd=os.open(data/name,os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC)
        fds.append(fd)
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    backups.mkdir(mode=0o700,exist_ok=True)
    if backups.is_symlink() or backups.resolve()!=backups.absolute():
        raise RuntimeError("Unsafe backup path")
    os.chmod(backups,0o700)
    with sqlite3.connect(f"file:{data/'state-v2.sqlite3'}?mode=ro",uri=True) as src:
        assert src.execute("PRAGMA integrity_check").fetchall()==[("ok",)],"SQLite integrity failure"
        assert not src.execute("PRAGMA foreign_key_check").fetchall(),"Foreign key failure"
        assert src.execute("PRAGMA user_version").fetchone()[0]==13,"Unexpected schema"
        assert src.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()==(1,),"Runtime not paused"
        assert src.execute("SELECT enabled FROM publish_policy WHERE id=1").fetchone()==(0,),"Upload enabled"
        assert not src.execute("SELECT 1 FROM jobs WHERE state='active'").fetchone(),"Active jobs"
        stamp=datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path=backups/("state-v2-"+stamp+".sqlite3")
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        os.close(fd)
        with sqlite3.connect(path) as dst:
            src.backup(dst)
            assert dst.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
            assert not dst.execute("PRAGMA foreign_key_check").fetchall()
        with path.open("rb") as fp: os.fsync(fp.fileno())
        dfd=os.open(backups,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
        print(json.dumps({"backup":str(path),"integrity":"ok","schema":13,"catalog_files":src.execute("SELECT count(*) FROM source_files").fetchone()[0]}))
finally:
    for fd in reversed(fds): os.close(fd)
PY
live=(docker run --rm --network bridge --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777
    --memory 4g --cpus 2 --security-opt no-new-privileges
    --env-file "$envfile" -e DATA_DIR=/data -e MAX_GROUP_GIB=150 -v "$data:/data")
echo "===== EXISTING SESSIONS AND BOT PERMISSIONS ====="
"${live[@]}" "$image" python -m edzbot.bot_preflight_v2
"${live[@]}" -e "READER_USER_ID=$reader1" "$image" python -m edzbot.read_cli_v2 probe --reader 1
"${live[@]}" -e "READER_USER_ID=$reader2" "$image" python -m edzbot.read_cli_v2 probe --reader 2
echo "===== CATALOG / CHECKPOINT REFRESH ====="
"${live[@]}" -e "READER_USER_ID=$reader1" "$image" python -m edzbot.read_cli_v2 catalog --reader 1
echo "===== DESTINATION MANIFEST INVENTORY ====="
echo "This downloads destination EDZ files one at a time for manifest verification, potentially a large transfer."
echo "Stop all destination writers, edits and deletions; proceed only with authorization to inspect these documents."
read -r -p "Type FROZEN to confirm: " answer
[[ "$answer" == FROZEN ]] || { echo "Inventory not started; production remains stopped"; exit 2; }
"${live[@]}" -e "READER_USER_ID=$reader1" -e EDZ_DESTINATION_FROZEN=true "$image" python -m edzbot.read_cli_v2 inventory --reader 1
"${live[@]}" "$image" python -c '
import json,os,sqlite3,sys
with sqlite3.connect("file:/data/state-v2.sqlite3?mode=ro",uri=True) as db:
    sources={int(s.strip()) for s in os.environ["SOURCE_CHATS"].split(",") if s.strip()}
    dest=int(os.environ["DEST_CHAT"])
    control=int(os.environ.get("EDZ_INBOX_CHAT","0"))
    complete={r[0] for r in db.execute("SELECT chat_id FROM source_scan_status WHERE initial_complete=1")}
    row=db.execute("SELECT complete,highwater FROM destination WHERE chat_id=?",(dest,)).fetchone()
    unresolved=db.execute("SELECT count(*) FROM inventory_unresolved WHERE destination_id=?",(dest,)).fetchone()[0]
    integrity=db.execute("PRAGMA integrity_check").fetchall()==[("ok",)] and not db.execute("PRAGMA foreign_key_check").fetchall()
    paused=db.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()[0]
    upload=db.execute("SELECT enabled FROM publish_policy WHERE id=1").fetchone()[0]
    ok=bool(integrity and sources.issubset(complete) and row and row[0]==1 and unresolved==0 and paused==1 and upload==0)
    print(json.dumps({"sqlite_integrity":integrity,"catalog_complete":sources.issubset(complete),"inventory_complete":bool(row and row[0]),"unresolved":unresolved,"destination_highwater":row[1] if row else None,"verified_destination_parts":db.execute("SELECT count(DISTINCT part_key) FROM receipts WHERE destination_id=?",(dest,)).fetchone()[0],"control_source_overlap":control in sources,"offline_integration":"pass","source_live_download":"not_tested","runtime_foundation":"not_implemented","live_runtime_integration":"not_accepted","production":"stopped","paused":paused,"publish_enabled":bool(upload),"available_acceptance_complete":ok}))
    sys.exit(0 if ok else 2)
'
echo "Available acceptance complete. Production remains stopped; live source download and runtime implementation are outstanding."
