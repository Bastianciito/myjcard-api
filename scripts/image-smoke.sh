#!/usr/bin/env bash
set -euo pipefail

image="${1:?usage: scripts/image-smoke.sh IMAGE}"
name="myjcard-api-smoke-$$"
healthz='import sys, urllib.request; sys.exit(urllib.request.urlopen("http://127.0.0.1:8000/api/v1/healthz", timeout=2).status != 200)'
no_installer='import importlib.util, sys; sys.exit(any(map(importlib.util.find_spec, ("pip", "ensurepip"))))'
installer_paths=('(' -name pip -o -name 'pip[0-9-]*' -o -name ensurepip ')')

cleanup() {
  docker rm --force --volumes "$name" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
  printf 'image smoke test failed: %s\n' "$1" >&2
  docker logs "$name" >&2 || true
  exit 1
}

find_as_root() {
  docker run --rm --user 0:0 --network none \
    --read-only --cap-drop ALL --cap-add DAC_READ_SEARCH --security-opt no-new-privileges:true \
    --entrypoint find "$image" / -xdev "$@" -print
}

docker run --detach --name "$name" \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --env MYJCARD_ENV=ci \
  --env MYJCARD_DATABASE_URL=postgresql+asyncpg://myjcard_app:unused@127.0.0.1:1/myjcard \
  --env MYJCARD_PUBLIC_ORIGIN=https://localhost:3000 \
  --env MYJCARD_MEDIA_ROOT=/srv/media \
  --env OTEL_SDK_DISABLED=true \
  "$image" >/dev/null

for _ in $(seq 1 30); do
  if docker exec "$name" python -c "$healthz" 2>/dev/null; then
    break
  fi
  sleep 1
done
docker exec "$name" python -c "$healthz" || fail "/api/v1/healthz did not answer 200"

[[ "$(docker exec "$name" id -u)" == 10001 ]] || fail "process does not run as uid 10001"
[[ "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$name")" == true ]] ||
  fail "root filesystem is writable"
docker exec "$name" sh -c '! touch /app/probe 2>/dev/null' || fail "/app is writable"
docker exec "$name" sh -c '! command -v uv' >/dev/null || fail "uv is present in the runtime image"
for python in /usr/local/bin/python /app/.venv/bin/python; do
  docker exec "$name" "$python" -c "$no_installer" || fail "$python can import pip or ensurepip"
done
installer_files="$(find_as_root "${installer_paths[@]}")" || fail "could not search for pip files"
[[ -z "$installer_files" ]] || fail "pip files are present: $installer_files"
set_id_files="$(find_as_root -perm /6000)" || fail "could not search for setuid and setgid bits"
[[ -z "$set_id_files" ]] || fail "setuid or setgid bits are present: $set_id_files"
docker exec "$name" ffmpeg -version >/dev/null || fail "ffmpeg is missing"
docker exec "$name" ffprobe -version >/dev/null || fail "ffprobe is missing"
docker exec "$name" alembic --help >/dev/null || fail "alembic is missing for the migrate container"
docker exec "$name" myjcard-jobs --help >/dev/null || fail "myjcard-jobs is missing for the scheduler"
docker exec "$name" test -f /app/migrations/env.py || fail "migrations are missing"
docker exec "$name" sh -c '! test -e /app/tests' || fail "tests leaked into the image"
docker logs "$name" 2>&1 | head -n 1 | python3 -c 'import json, sys; json.loads(sys.stdin.readline())' ||
  fail "first log line is not JSON"

printf 'image smoke test passed: %s\n' "$image"
