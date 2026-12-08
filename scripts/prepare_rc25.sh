#!/bin/bash
# Build and test RC25 using the accepted source and the existing RC24 dependencies.
# PREPARE ONLY: never stop, rename, remove, start or modify a production container.
set -euo pipefail
umask 077
[[ "$(id -u)" == 0 ]] || { echo "Run with sudo"; exit 2; }
exec 9>/run/lock/oumijia-edz-runtime-install.lock
flock -n 9 || { echo "Another installation is active"; exit 2; }
commit=478ac4ecede52a7ac5fd5a9d9442d1af2c6137a1
base=oumijia/edz-production-v2:1a088ca1b033
expected_base=sha256:731c3d00608aaab5b8b8cc834c627e4db90e8c14580f9a741e5bf6334f20df87
image=oumijia/edz-production-v2:${commit:0:12}
[[ "$(docker image inspect -f '{{.Id}}' "$base")" == "$expected_base" ]] || {
    echo "RC24 dependency image differs from accepted baseline"; exit 2;
}
[[ "$(docker container inspect -f '{{.State.Running}}' edz-v2-production)" == true ]] || {
    echo "Production is not running; investigate before preparing release"; exit 2;
}
[[ "$(docker container inspect -f '{{.Image}}' edz-v2-production)" == "$expected_base" ]] || {
    echo "Production is not using accepted RC24 image"; exit 2;
}
docker exec -w /workspace/EDZ opencode git cat-file -e "$commit^{commit}"
free=$(df -B1 --output=avail /opt/oumijia/edz | tail -1 | tr -d ' ')
[[ "$free" =~ ^[0-9]+$ ]] && (( free >= 21*1024*1024*1024 )) || {
    echo "Insufficient disk space for release preparation (requires 21 GiB free)"; exit 2;
}
context=$(mktemp -d /tmp/edz-rc25-prepare.XXXXXXXX)
trap 'rm -rf -- "$context"' EXIT
docker exec -w /workspace/EDZ opencode git archive "$commit" | tar -xf - -C "$context"
cat > "$context/Dockerfile.rc25" <<'DOCKER'
FROM oumijia/edz-production-v2:1a088ca1b033
WORKDIR /app-rc25
ENV PYTHONPATH=/app-rc25 PYTHONDONTWRITEBYTECODE=1
COPY --chown=10001:10001 . .
LABEL org.opencontainers.image.revision="478ac4ecede52a7ac5fd5a9d9442d1af2c6137a1"
USER 10001:10001
DOCKER
docker build --pull=false --network none -t "$image" -f "$context/Dockerfile.rc25" "$context"
docker run --rm --network none --memory 1g --cpus 1 \
  -e EDZ_UPLOAD_PART_KIB_V25=512 -e EDZ_UPLOAD_METRICS_V25=true -e EDZ_ACK_COMMIT_V24=true -e EDZ_BOT_INTERVAL_SECONDS=0.5 -e EDZ_HASH_CONTEXT_V18=true -e EDZ_CLEANUP_REUSE_V18=true -e EDZ_PERFORMANCE_V18=true -e EDZ_CLEANUP_SLICE_V19=true -e EDZ_HELD_MODE_V20=metadata -e EDZ_HELD_QUOTA_GIB=5 \
  --entrypoint sh "$image" -c '
    set -e
    python -c "import edzbot.production_runtime_v2 as m; assert m.__file__.startswith(\"/app-rc25/\"); print(m.__file__)"
    command -v 7z
    command -v edzsplit
    python -m unittest discover -s tests -p "test_filename_policy_smoke.py" -q
    python -m unittest discover -s tests -p "test_publisher_v4*.py" -q >/tmp/rc25-publisher.log 2>&1 || { cat /tmp/rc25-publisher.log; exit 1; }
    tail -5 /tmp/rc25-publisher.log
    python -m unittest discover -s tests -p "test_*_v18.py" -q >/tmp/rc25-modules.log 2>&1 || { cat /tmp/rc25-modules.log; exit 1; }
    tail -5 /tmp/rc25-modules.log
    python -m unittest discover -s tests -p "test_*_v19.py" -q
    python -m unittest discover -s tests -p "test_held_*_v20.py" -v
    python -m unittest discover -s tests -p "test_verified_held_reclaim_v21.py" -v
    python -m unittest discover -s tests -p "test_adaptive_rate_v23.py" -v
    python -m unittest discover -s tests -p "test_ack_commit_v24.py" -v
    python -m unittest discover -s tests -p "test_upload_transport_v25.py" -v
    python -m unittest discover -s tests -p "test_upload_baseline_rc23.py" -v
    python -c "from edzbot.adaptive_rate_v23 import STEP_WINDOW_SECONDS, STEP_FACTOR; assert (STEP_WINDOW_SECONDS,STEP_FACTOR)==(540,0.75); print(\"LEGACY_RC24_RAMP_CONSTANTS_OK\")"
    python -c "from edzbot.processor_v2 import DIRECT_BATCH_PARTS, DIRECT_BATCH_BYTES, DIRECT_BATCH_SECONDS; assert (DIRECT_BATCH_PARTS,DIRECT_BATCH_BYTES,DIRECT_BATCH_SECONDS)==(20,268435456,30); print(\"RC25_BATCH_CONSTANTS_OK\")"
  '
echo "===== RC25 IMAGE PREPARED ====="
docker image inspect -f 'Image={{.Id}} Source={{index .Config.Labels "org.opencontainers.image.revision"}} User={{.Config.User}} Workdir={{.Config.WorkingDir}}' "$image"
[[ "$(docker container inspect -f '{{.Image}} {{.State.Running}}' edz-v2-production)" == "$expected_base true" ]] || {
    echo "Production state changed during preparation"; exit 2;
}
echo "===== PRODUCTION STILL RUNNING ====="
docker container inspect -f 'Running={{.State.Running}} Image={{.Image}} Restarts={{.RestartCount}} OOMKilled={{.State.OOMKilled}}' edz-v2-production
echo "===== DISK SPACE ====="
df -h /opt/oumijia/edz
echo "PREPARE COMPLETE: NO PRODUCTION CUTOVER"
