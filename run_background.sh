#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8787}"

server_path="$PWD/server.py"
is_dashboard() {
  [[ "$1" =~ ^[1-9][0-9]*$ ]] || return 1
  local command_line
  command_line=$(ps -p "$1" -o command=) || return 1
  [[ "$command_line" == *" $server_path --host $HOST --port $PORT" ]]
}

pid=""
if [[ -f dashboard.pid ]]; then
  pid=$(cat dashboard.pid)
fi
if is_dashboard "$pid"; then
  if [[ "${1:-}" == stop ]]; then
    kill "$pid"
  else
    echo "Dashboard already running with pid $pid"
  fi
  exit 0
fi
if [[ "${1:-}" == stop ]]; then
  echo "No matching dashboard process found for this script" >&2
  exit 1
fi

if command -v setsid >/dev/null 2>&1; then
  setsid env PYTHONUNBUFFERED=1 python3 "$server_path" --host "$HOST" --port "$PORT" >> dashboard.log 2>&1 < /dev/null &
else
  nohup env PYTHONUNBUFFERED=1 python3 "$server_path" --host "$HOST" --port "$PORT" >> dashboard.log 2>&1 < /dev/null &
fi
pid=$!
sleep 0.5
if ! is_dashboard "$pid"; then
  echo "Startup failed. Check dashboard.log" >&2
  exit 1
fi
echo "$pid" > dashboard.pid
echo "Dashboard started on http://${HOST}:${PORT} with pid $(cat dashboard.pid)"
