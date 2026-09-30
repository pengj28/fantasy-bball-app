#!/usr/bin/env bash
# Rebuild the frontend and restart the backend that serves it: one command, same URL.
#
#   ./reload.sh              # port 8000
#   PORT=8011 ./reload.sh    # any other port
#
# BOTH HALVES, because the app is one process: uvicorn serves `frontend/dist` AND the API.
# A rebuilt bundle talking to a backend started before the last commit gets the old
# payloads -- a new field is simply missing, and whatever the UI gates on it silently
# never renders. So a frontend reload that skips the restart can look like it did nothing.
#
# THE BUILD RUNS FIRST, and the running server is only stopped if it succeeds. A broken
# build must leave the working app up, not take it down with nothing to replace it.
#
# The new server is detached (nohup), logs to out/uvicorn.log (gitignored), and the script
# returns once /api/health answers -- the first request builds the board, which takes a
# few seconds. Only the process LISTENING on the port is stopped; the draft log and
# settings are files on disk, so a restart loses nothing.
set -euo pipefail

cd "$(dirname "$0")"
PORT="${PORT:-8000}"
LOG=out/uvicorn.log

echo "Building frontend..."
(cd frontend && npm run build --silent)

old=$(lsof -t -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true)
if [[ -n "$old" ]]; then
  echo "Stopping server on :$PORT (pid $old)..."
  kill $old
  for _ in $(seq 50); do
    lsof -t -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1 || break
    sleep 0.2
  done
  if lsof -t -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $PORT still busy after 10s; not starting a second server." >&2
    exit 1
  fi
fi

mkdir -p out
echo "Starting backend on :$PORT (log: $LOG)..."
nohup .venv/bin/python -m uvicorn backend.fbb.api.app:app --port "$PORT" >"$LOG" 2>&1 &
pid=$!

for _ in $(seq 120); do
  if curl -fs "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
    echo "Up: http://127.0.0.1:$PORT  (pid $pid) -- hard-refresh the tab (Cmd+Shift+R)."
    exit 0
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "Backend exited during startup. Last lines of $LOG:" >&2
    tail -20 "$LOG" >&2
    exit 1
  fi
  sleep 0.5
done
echo "Backend did not answer /api/health within 60s; see $LOG" >&2
exit 1
