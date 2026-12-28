#!/usr/bin/env bash
# Rebuild the frontend and restart the backends that serve it.
#
#   ./reload.sh              # both apps
#   ./reload.sh season       # the season helper only  (http://127.0.0.1:8000)
#   ./reload.sh draft        # the draft helper only   (http://127.0.0.1:8001)
#   ./reload.sh stop         # stop both
#
# Ports: SEASON_PORT=8100 DRAFT_PORT=8101 ./reload.sh. A port held by some other program
# is reported, never taken: only this repo's own servers are stopped.
#
# TWO APPS, TWO PROCESSES. Each uvicorn serves its own API and its own page of the one
# frontend build, from its own store (backend/data/season/, backend/data/draft/). They
# share nothing at runtime; a draft reaches the season only as an exported file.
#
# BOTH HALVES OF AN APP, because a rebuilt bundle talking to a backend started before the
# last commit gets the old payloads -- a new field is simply missing, and whatever the UI
# gates on it silently never renders.
#
# THE BUILD RUNS FIRST, and a running server is only stopped if it succeeds. A broken
# build must leave the working app up, not take it down with nothing to replace it.
#
# Each server is detached (nohup), logs to out/<app>.log (gitignored), and the script
# returns once /api/health answers -- the first request builds the board, which takes a
# few seconds. Only the process LISTENING on the port is stopped; all state is files on
# disk, so a restart loses nothing.
set -euo pipefail

cd "$(dirname "$0")"
WHICH="${1:-all}"
SEASON_PORT="${SEASON_PORT:-8000}"
DRAFT_PORT="${DRAFT_PORT:-8001}"

case "$WHICH" in
  all|season|draft|stop) ;;
  *) echo "usage: $0 [all|season|draft|stop]" >&2; exit 2 ;;
esac
command -v lsof >/dev/null 2>&1 || { echo "reload: lsof not found; install it first." >&2; exit 1; }

# Stop whatever of ours listens on the port. Fails if something else holds it.
stop_server() {
  local name=$1 module=$2 port=$3

  local old pid
  old=$(lsof -t -iTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)
  if [[ -n "$old" ]]; then
    for pid in $old; do
      if [[ "$(ps -ww -o command= -p "$pid")" != *"backend.fbb.api.$module"* ]]; then
        echo "Port $port is in use by another program (pid $pid); leaving it alone." >&2
        echo "Pick other ports: SEASON_PORT=8100 DRAFT_PORT=8101 $0" >&2
        return 1
      fi
    done
    echo "Stopping $name on :$port (pid $old)..."
    kill $old
    for _ in $(seq 50); do
      lsof -t -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1 || break
      sleep 0.2
    done
    if lsof -t -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      echo "Port $port still busy after 10s." >&2
      return 1
    fi
  fi
}

if [[ "$WHICH" == stop ]]; then
  status=0
  stop_server season season_app "$SEASON_PORT" || status=1
  stop_server draft draft_app "$DRAFT_PORT" || status=1
  exit $status
fi

echo "Building frontend..."
(cd frontend && npm run build --silent)
mkdir -p out

restart() {
  local name=$1 module=$2 port=$3
  # LOG_PREFIX keeps the demo's logs apart from the real league's (demo.sh).
  local log="out/${LOG_PREFIX:-}$name.log"

  stop_server "$name" "$module" "$port" || return 1

  echo "Starting $name on :$port (log: $log)..."
  nohup .venv/bin/python -m uvicorn "backend.fbb.api.$module:app" --port "$port" \
    >"$log" 2>&1 &
  local pid=$!

  for _ in $(seq 120); do
    if curl -fs "http://127.0.0.1:$port/api/health" >/dev/null 2>&1; then
      echo "Up: $name  http://127.0.0.1:$port  (pid $pid)"
      return 0
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "$name exited during startup. Last lines of $log:" >&2
      tail -20 "$log" >&2
      return 1
    fi
    sleep 0.5
  done
  echo "$name did not answer /api/health within 60s; see $log" >&2
  return 1
}

status=0
if [[ "$WHICH" == all || "$WHICH" == season ]]; then
  restart season season_app "$SEASON_PORT" || status=1
fi
if [[ "$WHICH" == all || "$WHICH" == draft ]]; then
  restart draft draft_app "$DRAFT_PORT" || status=1
fi
[[ $status -eq 0 ]] && echo "Hard-refresh open tabs (Cmd+Shift+R, or Ctrl+Shift+R)."
exit $status
