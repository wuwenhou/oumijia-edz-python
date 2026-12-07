#!/bin/bash
# Build and test RC18 using the accepted source and the existing RC17 dependencies.
# PREPARE ONLY: never stop, rename, remove, start or modify a production container.
set -euo pipefail
umask 077
[[ "$(id -u)" == 0 ]] || { echo "Run with sudo"; exit 2; }
commit=882db2885fc49df763f030280f2d3998b8d2f39d
base=oumijia/edz-production-v2:80e9d4c29c0f
expected_base=sha256:d96c52f8584eff079c7ed8f2bdd240223c56fdfa658acb0ce2eb1db604fc5607
image=oumijia/edz-production-v2:${commit:0:12}
[[ "$(docker image inspect -f '{{.Id}}' "$base")" == "$expected_base" ]] || {
    echo "RC17 dependency image differs from accepted baseline"; exit 2;
}
[[ "$(docker container inspect -f '{{.State.Running}}' edz-v2-production)" == true ]] || {
    echo "Production is not running; investigate before preparing release"; exit 2;
}
[[ "$(docker container inspect -f '{{.Image}}' edz-v2-production)" == "$expected_base" ]] || {
    echo "Production is not using accepted RC17 image"; exit 2;
}
docker exec -w /workspace/EDZ-RC18 opencode git cat-file -e "$commit^{commit}"
exec 9>/run/lock/oumijia-edz-runtime-install.lock
flock -n 9 || { echo "Another installation is active"; exit 2; }
context=$(mktemp -d /tmp/edz-rc18-prepare.XXXXXXXX)
trap 'rm -rf -- "$context"' EXIT
docker exec -w /workspace/EDZ-RC18 opencode git archive "$commit" | tar -xf - -C "$context"
cat > "$context/Dockerfile.rc18" <<'DOCKER'
FROM oumijia/edz-production-v2:80e9d4c29c0f
WORKDIR /app-rc18
ENV PYTHONPATH=/app-rc18 PYTHONDONTWRITEBYTECODE=1
COPY --chown=10001:10001 . .
LABEL org.opencontainers.image.revision="882db2885fc49df763f030280f2d3998b8d2f39d"
USER 10001:10001
DOCKER
docker build --pull=false --network none -t "$image" -f "$context/Dockerfile.rc18" "$context"
docker run --rm --network none --memory 1g --cpus 1 \
  -e EDZ_HASH_CONTEXT_V18=true -e EDZ_CLEANUP_REUSE_V18=true -e EDZ_PERFORMANCE_V18=true \
  --entrypoint sh "$image" -c '
    set -e
    python -c "import edzbot.production_runtime_v2 as m; assert m.__file__.startswith(\"/app-rc18/\"); print(m.__file__)"
    command -v 7z
    command -v edzsplit
    python -m unittest discover -s tests -p "test_filename_policy_smoke.py" -q
    python -m unittest discover -s tests -p "test_publisher_v4*.py" -q >/tmp/rc18-publisher.log 2>&1 || { cat /tmp/rc18-publisher.log; exit 1; }
    tail -5 /tmp/rc18-publisher.log
    python -m unittest discover -s tests -p "test_*_v18.py" -q >/tmp/rc18-modules.log 2>&1 || { cat /tmp/rc18-modules.log; exit 1; }
    tail -5 /tmp/rc18-modules.log
  '
echo "===== RC18 IMAGE PREPARED ====="
docker image inspect -f 'Image={{.Id}} Source={{index .Config.Labels "org.opencontainers.image.revision"}} User={{.Config.User}} Workdir={{.Config.WorkingDir}}' "$image"
echo "===== PRODUCTION STILL RUNNING ====="
docker container inspect -f 'Running={{.State.Running}} Image={{.Image}} Restarts={{.RestartCount}} OOMKilled={{.State.OOMKilled}}' edz-v2-production
echo "===== DISK SPACE ====="
df -h /opt/oumijia/edz
echo "PREPARE COMPLETE: NO PRODUCTION CUTOVER"
