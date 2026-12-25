#!/usr/bin/env bash
set -euo pipefail

image="${1:?usage: scripts/image-smoke.sh IMAGE}"
name="myjcard-api-smoke-$$"
healthz='import sys, urllib.request; sys.exit(urllib.request.urlopen("http://127.0.0.1:8000/api/v1/healthz", timeout=2).status != 200)'
no_installer='import importlib.util, sys; sys.exit(any(map(importlib.util.find_spec, ("pip", "ensurepip"))))'
time_zones='
import sys
from datetime import datetime
from zoneinfo import ZoneInfo, available_timezones

from app.infra.timezones import current_time_zones

january, july = datetime(2026, 1, 1), datetime(2026, 7, 1)
santiago = ZoneInfo("America/Santiago")
known = available_timezones() >= {"UTC", "America/Argentina/Buenos_Aires", "Asia/Tokyo"}
current = current_time_zones()
listed = "America/Santiago" in current and "America/Buenos_Aires" not in current
sys.exit(not known or not listed or santiago.utcoffset(january) == santiago.utcoffset(july))
'
installer_paths=('(' -name pip -o -name 'pip[0-9-]*' -o -name ensurepip ')')
system_tools=(
  '(' -path /var/lib/dpkg -o -path /usr/share/doc ')' -prune -o
  '(' -name apt -o -name 'apt-*' -o -name debconf-apt-progress -o -name 'libapt-*'
  -o -name dpkg -o -name 'dpkg-*' -o -name update-alternatives -o -name start-stop-daemon
  -o -name su -o -name runuser
  -o -path '/usr/lib/apt/*' -o -path '/usr/lib/dpkg/*' -o -path '/usr/libexec/dpkg/*' ')' '!' -type d
)
file_capabilities='
import os
import struct
import sys


def stop(error):
    raise error


def capable_files():
    device = os.lstat("/").st_dev
    found = []
    for folder, folders, files in os.walk("/", onerror=stop):
        paths = {name: os.path.join(folder, name) for name in folders + files}
        folders[:] = [name for name in folders if os.lstat(paths[name]).st_dev == device]
        found += [
            path
            for path in paths.values()
            if os.lstat(path).st_dev == device
            and "security.capability" in os.listxattr(path, follow_symlinks=False)
        ]
    return found


found = capable_files()
planted = "/opt/planted/capability/probe"
os.makedirs(os.path.dirname(planted))
with open(planted, "x"):
    os.setxattr(planted, "security.capability", struct.pack("<5I", 0x02000000, 1 << 10, 0, 0, 0))
if planted not in capable_files():
    sys.exit("the scan does not see a planted capability")
print(*found, sep="\n")
'

cleanup() {
  docker rm --force --volumes "$name" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
  printf 'image smoke test failed: %s\n' "$1" >&2
  docker logs "$name" >&2 || true
  exit 1
}

run_as_root() {
  docker run --rm --user 0:0 --network none \
    --cap-drop ALL --cap-add DAC_OVERRIDE --security-opt no-new-privileges:true "$@"
}

find_as_root() {
  run_as_root --read-only --entrypoint find "$image" / -xdev "$@" -print
}

list_file_capabilities() {
  run_as_root --cap-add SETFCAP --entrypoint /usr/local/bin/python "$image" -I -c "$file_capabilities"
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
capable_files="$(list_file_capabilities)" ||
  fail "could not verify the file capabilities"
[[ -z "$capable_files" ]] || fail "file capabilities are present: $capable_files"
writable_files="$(find_as_root -type f -perm -0002)" || fail "could not search for world-writable files"
[[ -z "$writable_files" ]] || fail "world-writable files are present: $writable_files"
tool_files="$(find_as_root "${system_tools[@]}")" || fail "could not search for apt, dpkg and su"
[[ -z "$tool_files" ]] || fail "apt, dpkg or su files are present: $tool_files"
docker exec "$name" grep -qx 'Package: ffmpeg' /var/lib/dpkg/status ||
  fail "the package database is missing for the scanners"
docker exec "$name" python -I -c "$time_zones" || fail "the time zone data is missing or incomplete"
docker exec "$name" ffmpeg -version >/dev/null || fail "ffmpeg is missing"
docker exec "$name" ffprobe -version >/dev/null || fail "ffprobe is missing"
docker exec "$name" alembic --help >/dev/null || fail "alembic is missing for the migrate container"
docker exec "$name" myjcard-jobs --help >/dev/null || fail "myjcard-jobs is missing for the scheduler"
docker exec "$name" test -f /app/migrations/env.py || fail "migrations are missing"
docker exec "$name" sh -c '! test -e /app/tests' || fail "tests leaked into the image"
log="$(docker logs "$name" 2>&1)" || fail "could not read the container log"
[[ -n "$log" ]] || fail "the container log is empty"
python3 -c 'import json, sys; json.loads(sys.stdin.readline())' <<<"$log" ||
  fail "first log line is not JSON"

printf 'image smoke test passed: %s\n' "$image"
