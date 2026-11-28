#!/usr/bin/env bash
set -euo pipefail

source_root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
work="$(mktemp -d)"
server_pid=
cleanup() {
    if [[ -n "$server_pid" ]]; then
        kill -TERM "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

cd -- "$source_root"
cp -a -- app tests tools .env.example pytest.ini requirements.txt setup.sh start.sh "$work/"
cd -- "$work"
export PYTHONDONTWRITEBYTECODE=1 MONITOR_HOST=127.0.0.1
export MONITOR_PORT=18773 SMOKE_PORT=18774 COOKIE_SECURE=false SENTINEL_DATA_DIR="$work/data"
export PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PCSENTINEL_TEST_HARDWARE=0

grep -E '^(PRETTY_NAME|VERSION_ID|BUILD_ID)=' /etc/os-release
python3 --version
node --version
password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
printf '%s\n' "$password" "$password" | setsid --wait bash ./setup.sh
unset password
.venv/bin/python -m pip check
.venv/bin/python -m pytest -q -rs -p no:cacheprovider
node --check app/static/app.js
node --test tests/dashboard.test.cjs

cd /
bash "$work/start.sh" > "$work/server.log" 2>&1 &
server_pid=$!
if ! "$work/.venv/bin/python" - <<'PY'
import os
import time
import urllib.error
import urllib.request


base = 'http://127.0.0.1:' + os.environ['MONITOR_PORT']
for _ in range(80):
    try:
        for path in ('/health', '/', '/static/app.js', '/static/styles.css'):
            with urllib.request.urlopen(base + path, timeout=2) as response:
                assert response.status == 200
        print('Live startup, health, and dashboard assets passed.')
        break
    except urllib.error.URLError:
        time.sleep(.25)
else:
    raise SystemExit('Server did not become ready')
PY
then
    cat "$work/server.log" >&2
    exit 1
fi
kill -TERM "$server_pid"
wait "$server_pid" || test "$?" -eq 143
server_pid=
grep 'Application shutdown complete' "$work/server.log"

cd -- "$work"
.venv/bin/python -m tools.smoke_test
