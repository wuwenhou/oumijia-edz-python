#!/bin/bash
set -euo pipefail
umask 077
[[ "$(id -u)" == 0 && $# == 1 && "$1" =~ ^[1-9][0-9]*$ ]] || exit 2
repo=/home/oumijia/opencode/EDZ
base=/opt/oumijia/edz
data="$base/data"
[[ "$(docker container inspect --format '{{.State.Running}}' edz)" == false ]] || { echo "Legacy EDZ must be stopped"; exit 2; }
exec 9>/run/lock/oumijia-edz-runtime-install.lock
flock -n 9 || exit 2
if docker container inspect edz-v2-metadata >/dev/null 2>&1; then
    echo "Metadata container already exists; use docker logs -f edz-v2-metadata"
    exit 0
fi
# Build once from the checked out commit, without interactive Telegram login.
commit=$(git -c "safe.directory=$repo" -C "$repo" rev-parse HEAD)
image="oumijia/edz-metadata:${commit:0:12}"
context=$(mktemp -d /tmp/edz-runtime.XXXXXXXX)
trap 'rm -rf -- "$context"' EXIT
git -c "safe.directory=$repo" -C "$repo" archive "$commit" | tar -xf - -C "$context"
cat > "$context/Dockerfile.runtime" <<'DOCKER'
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data MAX_GROUP_GIB=150
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN groupadd -g 10001 edz && useradd -u 10001 -g 10001 -m edz
USER 10001:10001
DOCKER
docker build -t "$image" -f "$context/Dockerfile.runtime" "$context"
docker run -d --name edz-v2-metadata --restart unless-stopped \
  --read-only --tmpfs /tmp:rw,nosuid,nodev,size=256m,mode=1777 \
  --memory 2g --cpus 1.5 --security-opt no-new-privileges \
  --log-opt max-size=10m --log-opt max-file=3 \
  --env-file "$base/config/edz.env" -e READER_USER_ID="$1" \
  -v "$data:/data" "$image" python -m edzbot.metadata_runtime_v2
docker ps --filter name=edz-v2-metadata
echo "Metadata-only service started; no source downloads or publishing. docker logs -f edz-v2-metadata"
