#!/bin/bash
# Build and test RC19 using the accepted source and the existing RC18 dependencies.
# PREPARE ONLY: never stop, rename, remove, start or modify a production container.
set -euo pipefail
umask 077
[[ "$(id -u)" == 0 ]] || { echo "Run with sudo"; exit 2; }
exec 9>/run/lock/oumijia-edz-runtime-install.lock
flock -n 9 || { echo "Another installation is active"; exit 2; }
commit=7900719ce1e66b439a5fa7b8ec8b21e048f70cf2
base=oumijia/edz-production-v2:882db2885fc4
expected_base=sha256:0e2551ec42ed846b25fe0c696f223799e89b0d4853c0d10135d7b219e3d44da7
image=oumijia/edz-production-v2:${commit:0:12}
[[ "$(docker image inspect -f '{{.Id}}' "$base")" == "$expected_base" ]] || {
    echo "RC18 dependency image differs from accepted baseline"; exit 2;
}
[[ "$(docker container inspect -f '{{.State.Running}}' edz-v2-production)" == true ]] || {
    echo "Production is not running; investigate before preparing release"; exit 2;
}
[[ "$(docker container inspect -f '{{.Image}}' edz-v2-production)" == "$expected_base" ]] || {
    echo "Production is not using accepted RC18 image"; exit 2;
}
docker exec -w /workspace/EDZ-RC19 opencode git cat-file -e "$commit^{commit}"
free=$(df -B1 --output=avail /opt/oumijia/edz | tail -1 | tr -d ' ')
[[ "$free" =~ ^[0-9]+$ ]] && (( free >= 21*1024*1024*1024 )) || {
    echo "Insufficient disk space for release preparation (requires 21 GiB free)"; exit 2;
}
context=$(mktemp -d /tmp/edz-rc19-prepare.XXXXXXXX)
trap 'rm -rf -- "$context"' EXIT
docker exec -w /workspace/EDZ-RC19 opencode git archive "$commit" | tar -xf - -C "$context"
cat > "$context/Dockerfile.rc19" <<'DOCKER'
FROM oumijia/edz-production-v2:882db2885fc4
WORKDIR /app-rc19
ENV PYTHONPATH=/app-rc19 PYTHONDONTWRITEBYTECODE=1
COPY --chown=10001:10001 . .
LABEL org.opencontainers.image.revision="7900719ce1e66b439a5fa7b8ec8b21e048f70cf2"
USER 10001:10001
DOCKER
docker build --pull=false --network none -t "$image" -f "$context/Dockerfile.rc19" "$context"
docker run --rm --network none --memory 1g --cpus 1 \
  -e EDZ_HASH_CONTEXT_V18=true -e EDZ_CLEANUP_REUSE_V18=true -e EDZ_PERFORMANCE_V18=true -e EDZ_CLEANUP_SLICE_V19=true \
  --entrypoint sh "$image" -c '
    set -e
    python -c "import edzbot.production_runtime_v2 as m; assert m.__file__.startswith(\"/app-rc19/\"); print(m.__file__)"
    command -v 7z
    command -v edzsplit
    python -m unittest discover -s tests -p "test_filename_policy_smoke.py" -q
    python -m unittest discover -s tests -p "test_publisher_v4*.py" -q >/tmp/rc19-publisher.log 2>&1 || { cat /tmp/rc19-publisher.log; exit 1; }
    tail -5 /tmp/rc19-publisher.log
    python -m unittest discover -s tests -p "test_*_v18.py" -q >/tmp/rc19-modules.log 2>&1 || { cat /tmp/rc19-modules.log; exit 1; }
    tail -5 /tmp/rc19-modules.log
    python -m unittest discover -s tests -p "test_*_v19.py" -q
    python -m edzbot.benchmark_cleanup_v19 --outputs 52248
  '
echo "===== RC19 IMAGE PREPARED ====="
docker image inspect -f 'Image={{.Id}} Source={{index .Config.Labels "org.opencontainers.image.revision"}} User={{.Config.User}} Workdir={{.Config.WorkingDir}}' "$image"
[[ "$(docker container inspect -f '{{.Image}} {{.State.Running}}' edz-v2-production)" == "$expected_base true" ]] || {
    echo "Production state changed during preparation"; exit 2;
}
echo "===== PRODUCTION STILL RUNNING ====="
docker container inspect -f 'Running={{.State.Running}} Image={{.Image}} Restarts={{.RestartCount}} OOMKilled={{.State.OOMKilled}}' edz-v2-production
echo "===== DISK SPACE ====="
df -h /opt/oumijia/edz
echo "PREPARE COMPLETE: NO PRODUCTION CUTOVER"
