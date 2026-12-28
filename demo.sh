#!/usr/bin/env bash
# Try both apps on a made-up league: no projections page, no ESPN account.
#
#   ./demo.sh          # install if needed, build the league, start both apps
#   ./demo.sh stop     # stop them
#
# Everything it writes is in backend/data/demo/ (gitignored) and it uses its own ports, so
# it can run beside your real league. Each start rebuilds the league from scratch.
set -euo pipefail
cd "$(dirname "$0")"

export SEASON_PORT="${DEMO_SEASON_PORT:-8010}" DRAFT_PORT="${DEMO_DRAFT_PORT:-8011}"
export LOG_PREFIX=demo-

case "${1:-}" in
  "") ;;
  stop) exec ./reload.sh stop ;;
  *) echo "usage: $0 [stop]" >&2; exit 2 ;;
esac

DEMO="$PWD/backend/data/demo"
export FBB_STORES_DIR="$DEMO"
export PROJECTIONS_PATH="$DEMO/last_season_projections.html"
# Off the network, and off the real league's caches.
export FBB_LIVE_REFRESH=0
export FBB_LIVE_LOGS_PATH="$DEMO/no_live_logs.npz"
# Per-file overrides win over FBB_STORES_DIR; one left in the shell would point the demo
# at another league's files.
unset FBB_SETTINGS_PATH FBB_DRAFT_LOG_PATH FBB_PREDRAFT_PATH FBB_ESPN_PATH \
  FBB_ESPN_CREDENTIALS_PATH FBB_ESPN_MATCHUPS_PATH FBB_LIVE_FINALS_PATH ESPN_S2 ESPN_SWID

[[ -x .venv/bin/python && -d frontend/node_modules ]] || ./setup.sh --install-only

./reload.sh stop
rm -rf "$DEMO"
.venv/bin/python backend/scripts/build_free_projections.py --out "$PROJECTIONS_PATH"
.venv/bin/python backend/scripts/make_demo.py
./reload.sh

cat <<EOF

Demo league running. Projections are last season's averages, not a forecast.
  Season helper  http://127.0.0.1:$SEASON_PORT
  Draft helper   http://127.0.0.1:$DRAFT_PORT
Stop it with ./demo.sh stop
EOF
