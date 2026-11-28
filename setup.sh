#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
umask 077

if [[ ! -x .venv/bin/python ]]; then
    if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
        echo 'Install Python 3.11 or later before running setup.' >&2
        exit 1
    fi
    python3 -m venv .venv
fi
.venv/bin/python -m pip --isolated install -r requirements.txt
if [[ ! -e .env ]]; then
    cp -- .env.example .env
fi
.venv/bin/python -m app.setup "$@"
echo 'Setup complete. Start with bash ./start.sh'
