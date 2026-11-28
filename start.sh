#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
umask 077

if [[ ! -x .venv/bin/python ]]; then
    echo 'Python environment is missing. Run bash ./setup.sh first.' >&2
    exit 1
fi
echo 'PC Sentinel runs one process. Press Ctrl+C to stop.'
exec .venv/bin/python -m app
