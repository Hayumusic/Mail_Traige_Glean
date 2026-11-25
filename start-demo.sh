#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
fi
export MAILBUDDY_DEMO=1
exec .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8892 --no-access-log
