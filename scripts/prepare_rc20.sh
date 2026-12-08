#!/bin/bash
# Build and test RC20 using the accepted source and the existing RC19 dependencies.
# PREPARE ONLY: never stop, rename, remove, start or modify a production container.
set -euo pipefail
umask 077
[[ "$(id -u)" == 0 ]] || { echo "Run with sudo"; exit 2; }
exec 9>/run/lock/oumijia-edz-runtime-install.lock
flock -n 9 || { echo "Another installation is active"; exit 2; }
commit=176c7fa0c52c383504d35da49e539d3a53123732
base=oumijia/edz-production-v2:7900719ce1e6
expected_base=sha256:529fe7640a3c435b15ef9389d0bca48e8e1c028cad6168d3851abbf12ecfeea5
image=oumijia/edz-production-v2:${commit:0:12}
[[ "$(docker image inspect -f '{{.Id}}' "$base")" == "$expected_base" ]] || {
    echo "RC19 dependency image differs from accepted baseline"; exit 2;
}
[[ "$(docker container inspect -f '{{.State.Running}}' edz-v2-production)" == true ]] || {
    echo "Production is not running; investigate before preparing release"; exit 2;
}
[[ "$(docker container inspect -f '{{.Image}}' edz-v2-production)" == "$expected_base" ]] || {
    echo "Production is not using accepted RC19 image"; exit 2;
}
docker exec -w /workspace/EDZ opencode git cat-file -e "$commit^{commit}"
free=$(df -B1 --output=avail /opt/oumijia/edz | tail -1 | tr -d ' ')
[[ "$free" =~ ^[0-9]+$ ]] && (( free >= 21*1024*1024*1024 )) || {
    echo "Insufficient disk space for release preparation (requires 21 GiB free)"; exit 2;
}
context=$(mktemp -d /tmp/edz-rc20-prepare.XXXXXXXX)
trap 'rm -rf -- "$context"' EXIT
docker exec -w /workspace/EDZ opencode git archive "$commit" | tar -xf - -C "$context"
cat > "$context/Dockerfile.rc20" <<'DOCKER'
FROM oumijia/edz-production-v2:7900719ce1e6
WORKDIR /app-rc20
ENV PYTHONPATH=/app-rc20 PYTHONDONTWRITEBYTECODE=1
COPY --chown=10001:10001 . .
LABEL org.opencontainers.image.revision="176c7fa0c52c383504d35da49e539d3a53123732"
USER 10001:10001
DOCKER
docker build --pull=false --network none -t "$image" -f "$context/Dockerfile.rc20" "$context"
docker run --rm --network none --memory 1g --cpus 1 \
  -e EDZ_HASH_CONTEXT_V18=true -e EDZ_CLEANUP_REUSE_V18=true -e EDZ_PERFORMANCE_V18=true -e EDZ_CLEANUP_SLICE_V19=true -e EDZ_HELD_MODE_V20=metadata -e EDZ_HELD_QUOTA_GIB=5 \
  --entrypoint sh "$image" -c '
    set -e
    python -c "import edzbot.production_runtime_v2 as m; assert m.__file__.startswith(\"/app-rc20/\"); print(m.__file__)"
    command -v 7z
    command -v edzsplit
    python -m unittest discover -s tests -p "test_filename_policy_smoke.py" -q
    python -m unittest discover -s tests -p "test_publisher_v4*.py" -q >/tmp/rc20-publisher.log 2>&1 || { cat /tmp/rc20-publisher.log; exit 1; }
    tail -5 /tmp/rc20-publisher.log
    python -m unittest discover -s tests -p "test_*_v18.py" -q >/tmp/rc20-modules.log 2>&1 || { cat /tmp/rc20-modules.log; exit 1; }
    tail -5 /tmp/rc20-modules.log
    python -m unittest discover -s tests -p "test_*_v19.py" -q
    python -m unittest discover -s tests -p "test_held_*_v20.py" -v
    python -m edzbot.benchmark_cleanup_v19 --outputs 52248
  '
echo "===== RC20 IMAGE PREPARED ====="
docker image inspect -f 'Image={{.Id}} Source={{index .Config.Labels "org.opencontainers.image.revision"}} User={{.Config.User}} Workdir={{.Config.WorkingDir}}' "$image"
[[ "$(docker container inspect -f '{{.Image}} {{.State.Running}}' edz-v2-production)" == "$expected_base true" ]] || {
    echo "Production state changed during preparation"; exit 2;
}
echo "===== PRODUCTION STILL RUNNING ====="
docker container inspect -f 'Running={{.State.Running}} Image={{.Image}} Restarts={{.RestartCount}} OOMKilled={{.State.OOMKilled}}' edz-v2-production
echo "===== DISK SPACE ====="
df -h /opt/oumijia/edz
echo "PREPARE COMPLETE: NO PRODUCTION CUTOVER"
