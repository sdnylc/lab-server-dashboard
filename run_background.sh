#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8787}"

if [[ -f dashboard.pid ]] && kill -0 "$(cat dashboard.pid)" 2>/dev/null; then
  echo "Dashboard already running with pid $(cat dashboard.pid)"
  exit 0
fi

if command -v setsid >/dev/null 2>&1; then
  setsid env PYTHONUNBUFFERED=1 python3 server.py --host "$HOST" --port "$PORT" > dashboard.log 2>&1 < /dev/null &
else
  nohup env PYTHONUNBUFFERED=1 python3 server.py --host "$HOST" --port "$PORT" > dashboard.log 2>&1 < /dev/null &
fi
echo "$!" > dashboard.pid
echo "Dashboard started on http://${HOST}:${PORT} with pid $(cat dashboard.pid)"
