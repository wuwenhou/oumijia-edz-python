#!/bin/bash
# Build a real runtime image and replace ONLY the metadata container.
set -euo pipefail
umask 077
[[ "$(id -u)" == 0 && $# == 2 && "$1" =~ ^[1-9][0-9]*$ && "$2" =~ ^[1-9][0-9]*$ && "$1" != "$2" ]] || exit 2
repo=/home/oumijia/opencode/EDZ
base=/opt/oumijia/edz
data="$base/data"
splitter="$base/source/vendor/edzsplit/edzsplit"
[[ "$(docker container inspect --format '{{.State.Running}}' edz)" == false ]] || { echo "Legacy EDZ must be stopped"; exit 2; }
[[ -x "$splitter" && -f "$data/state-v2.sqlite3" && -f "$base/config/edz.env" ]] || exit 2
exec 9>/run/lock/oumijia-edz-runtime-install.lock
flock -n 9 || exit 2
commit=$(git -c "safe.directory=$repo" -C "$repo" rev-parse HEAD)
image="oumijia/edz-production-v2:${commit:0:12}"
context=$(mktemp -d /tmp/edz-production.XXXXXXXX)
trap 'rm -rf -- "$context"' EXIT
git -c "safe.directory=$repo" -C "$repo" archive "$commit" | tar -xf - -C "$context"
install -m 755 "$splitter" "$context/edzsplit-bin"
cat > "$context/Dockerfile.production" <<'DOCKER'
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data MAX_GROUP_GIB=150
RUN apt-get update && apt-get install -y --no-install-recommends p7zip-full ca-certificates tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN install -m 755 edzsplit-bin /usr/local/bin/edzsplit && groupadd -g 10001 edz && useradd -u 10001 -g 10001 -m edz
USER 10001:10001
DOCKER
docker build -t "$image" -f "$context/Dockerfile.production" "$context"
# Fail before stopping the live metadata worker if the image cannot import.
docker run --rm --network none "$image" python -c 'import edzbot.production_runtime_v2'
docker run --rm --network none --memory 1g --cpus 1 "$image" python -m unittest discover -s tests -p 'test_filename_policy_smoke.py' -v
docker run --rm --network none --memory 1g --cpus 1 "$image" python -m unittest discover -s tests -p 'test_publisher_v4*.py' -v
if docker container inspect edz-v2-metadata >/dev/null 2>&1; then docker stop -t 30 edz-v2-metadata; fi
if docker container inspect edz-v2-production >/dev/null 2>&1; then
    docker stop -t 60 edz-v2-production
    docker rm edz-v2-production
fi
python3 - "$data" "$base/acceptance-backups" <<'PY'
import datetime,fcntl,os,pathlib,sqlite3,sys
data,root=map(pathlib.Path,sys.argv[1:])
fds=[]
try:
    for name in ("edzbot.lock","runtime.lock"):
        fd=os.open(data/name,os.O_RDWR|os.O_NOFOLLOW)
        fds.append(fd);fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    root.mkdir(mode=0o700,exist_ok=True)
    if root.is_symlink(): raise RuntimeError("Unsafe backup path")
    p=root/("before-production-"+datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".sqlite3")
    with sqlite3.connect(f"file:{data/'state-v2.sqlite3'}?mode=ro",uri=True) as src,sqlite3.connect(p) as dst:
        src.backup(dst)
        assert dst.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        assert dst.execute("PRAGMA foreign_key_check").fetchone() is None
    print("Backup:",p)
    scratch=data/"inventory-scratch"
    # Delete only obsolete inventory temporary EDZ downloads, not any database,
    # source input, processed output, session, or unrecognized file.
    if scratch.is_dir() and not scratch.is_symlink():
        for folder in scratch.iterdir():
            if folder.name.startswith("inventory-") and folder.is_dir() and not folder.is_symlink():
                entries=list(folder.iterdir())
                if not entries:
                    folder.rmdir()
                elif len(entries)==1 and entries[0].name=="document.edz" and entries[0].is_file() and not entries[0].is_symlink():
                    entries[0].unlink();folder.rmdir()
                    print("Removed old inventory scratch:",folder.name)
finally:
    for fd in reversed(fds): os.close(fd)
PY
install -d -m 0750 -o 10001 -g 10001 "$base/held"
docker run -d --name edz-v2-production --restart unless-stopped \
  --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 \
  --memory 5g --cpus 2 --security-opt no-new-privileges \
  --log-opt max-size=20m --log-opt max-file=5 \
  --env-file "$base/config/edz.env" -e DATA_DIR=/data -e MAX_GROUP_GIB=150 \
  -e READER_USER_ID_1="$1" -e READER_USER_ID_2="$2" \
  -e EDZ_AUTO_STRUCTURAL=true -e EDZ_CAPTION_DUPLICATE_CLEANUP=true \
  -v "$data:/data" -v "$base/held:/data/held" "$image" python -m edzbot.production_runtime_v2
docker ps --filter name=edz-v2-production
echo "Follow actual production status: docker logs -f --tail 50 edz-v2-production"
