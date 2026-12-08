#!/bin/bash
# Prepare RC27 from the exact running RC26 image; never modifies production.
set -euo pipefail
umask 077
[[ "$(id -u)" == 0 ]] || { echo "Run with sudo"; exit 2; }
exec 9>/run/lock/oumijia-edz-runtime-install.lock
flock -n 9 || { echo "Another installation is active"; exit 2; }

commit=3d3c630b092958cb692578ce82c59fbb7b753fc0
branch=chatgpt/rc27-independent-publish-20261208
expected_base_revision=929f309589da8a1225dc1db6ca7d2016907fa0bb
live=edz-v2-production
image=oumijia/edz-production-v2:${commit:0:12}

[[ "$(docker container inspect -f '{{.State.Running}}' "$live")" == true ]] || {
    echo "RC26 Production is not running; do not prepare against another image"; exit 2;
}
base_tag=oumijia/edz-production-v2:929f309589da
base_image_id="$(docker container inspect -f '{{.Image}}' "$live")"
base_tag_id="$(docker image inspect -f '{{.Id}}' "$base_tag")"
base_revision="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$base_tag")"
base_workdir="$(docker image inspect -f '{{.Config.WorkingDir}}' "$base_tag")"
[[ "$base_tag_id" == "$base_image_id" && "$base_revision" == "$expected_base_revision" && "$base_workdir" == "/app-rc26" ]] || {
    echo "Live container is not the accepted, locally tagged RC26 image"; exit 2;
}
base_image="$base_tag"
docker container inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$live"     | grep -Fxq 'EDZ_ACK_COMMIT_V24=true' || {
    echo "RC26 ACK commit mode is not enabled"; exit 2;
}

docker exec -w /workspace/EDZ opencode git fetch origin "$branch"
docker exec -w /workspace/EDZ opencode git cat-file -e "$commit^{commit}"

free=$(df -B1 --output=avail /opt/oumijia/edz | tail -1 | tr -d ' ')
[[ "$free" =~ ^[0-9]+$ ]] && (( free >= 21*1024*1024*1024 )) || {
    echo "Insufficient disk space for release preparation (requires 21 GiB free)"; exit 2;
}

context=$(mktemp -d /tmp/edz-rc27-prepare.XXXXXXXX)
trap 'rm -rf -- "$context"' EXIT
docker exec -w /workspace/EDZ opencode git archive "$commit" | tar -xf - -C "$context"

cat > "$context/Dockerfile.rc27" <<'DOCKER'
ARG RC26_BASE_IMAGE
FROM ${RC26_BASE_IMAGE}
WORKDIR /app-rc27
ENV PYTHONPATH=/app-rc27 PYTHONDONTWRITEBYTECODE=1
COPY --chown=10001:10001 . .
LABEL org.opencontainers.image.revision="3d3c630b092958cb692578ce82c59fbb7b753fc0"
USER 10001:10001
DOCKER

docker build --pull=false --network none \
  --build-arg RC26_BASE_IMAGE="$base_image" \
  -t "$image" -f "$context/Dockerfile.rc27" "$context"

docker run --rm --network none --memory 1g --cpus 1 \
  -e EDZ_UPLOAD_PART_KIB_V25=512 \
  -e EDZ_UPLOAD_METRICS_V25=true \
  -e EDZ_ACK_COMMIT_V24=true \
  -e EDZ_BOT_INTERVAL_SECONDS=0.5 \
  -e EDZ_MIN_SEND_INTERVAL_SECONDS=3 \
  -e EDZ_HASH_CONTEXT_V18=true \
  -e EDZ_CLEANUP_REUSE_V18=true \
  -e EDZ_PERFORMANCE_V18=true \
  -e EDZ_CLEANUP_SLICE_V19=true \
  -e EDZ_HELD_MODE_V20=metadata \
  -e EDZ_HELD_QUOTA_GIB=5 \
  --entrypoint sh "$image" -c '
    set -e
    python -c "import edzbot.production_runtime_v2 as m; assert m.__file__.startswith(\"/app-rc27/\"); print(m.__file__)"
    command -v 7z
    command -v edzsplit
    python -m compileall -q edzbot
    python -m unittest discover -s tests -p "test_independent_publish_v27.py" -v
    python -m unittest discover -s tests -p "test_filename_policy_smoke.py" -q
    python -m unittest discover -s tests -p "test_publisher_v4*.py" -q
    python -m unittest discover -s tests -p "test_*_v18.py" -q
    python -m unittest discover -s tests -p "test_*_v19.py" -q
    python -m unittest discover -s tests -p "test_held_*_v20.py" -q
    python -m unittest discover -s tests -p "test_verified_held_reclaim_v21.py" -q
    python -m unittest discover -s tests -p "test_adaptive_rate_v23.py" -q
    python -m unittest discover -s tests -p "test_ack_commit_v24.py" -q
    python -m unittest discover -s tests -p "test_upload_transport_v25.py" -q
    python -m unittest discover -s tests -p "test_control_report_v26.py" -q
    python -m unittest discover -s tests -p "test_upload_baseline_rc23.py" -q
  '

docker image inspect -f 'Image={{.Id}} Source={{index .Config.Labels "org.opencontainers.image.revision"}} User={{.Config.User}} Workdir={{.Config.WorkingDir}}' "$image"
[[ "$(docker container inspect -f '{{.Image}} {{.State.Running}}' "$live")" == "$base_image_id true" ]] || {
    echo "Production changed during preparation"; exit 2;
}
docker image inspect -f '{{.Id}}' "$image" > /root/rc27-image-id
chmod 600 /root/rc27-image-id

echo "===== RC27 IMAGE PREPARED ====="
echo "===== PRODUCTION STILL RC26 ====="
docker container inspect -f 'Running={{.State.Running}} Image={{.Image}} Restarts={{.RestartCount}} OOMKilled={{.State.OOMKilled}}' "$live"
df -h /opt/oumijia/edz
echo "PREPARE COMPLETE: NO PRODUCTION CUTOVER"
