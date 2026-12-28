#!/usr/bin/env bash
# One command from a fresh clone to both apps running.
#
#   ./setup.sh              # install, check the projections page, start both apps
#   ./setup.sh --no-start       # install and check only
#   ./setup.sh --install-only   # install and stop (what ./demo.sh uses)
#
# Just want to look around first? ./demo.sh needs neither projections nor ESPN.
#
# What it does, in order: a Python virtualenv in .venv with requirements.txt, the
# frontend's exact dependency tree (npm ci, from package-lock.json), then -- if the
# projections page is in place -- validates it and starts the season helper (:8000) and
# the draft helper (:8001) through ./reload.sh, which also builds the frontend.
#
# THE ONE THING IT CANNOT DO is supply the projections. They are a saved copy of a paid
# Hashtag Basketball page (README, "Getting the projections"), and the repo never ships
# it. Without it, setup installs everything, says exactly what to save where, and stops
# before starting anything: an app with no projections can only show errors.
#
# Safe to re-run: an existing .venv is reused and every install is idempotent. The
# season's game logs are not fetched here; the season helper fetches them itself on
# start (projections/live.py).
set -euo pipefail

cd "$(dirname "$0")"
START=1
CHECK=1
case "${1:-}" in
  "") ;;
  --no-start) START=0 ;;
  --install-only) CHECK=0 ;;
  *) echo "usage: $0 [--no-start|--install-only]" >&2; exit 2 ;;
esac

need() {
  command -v "$1" >/dev/null 2>&1 || { echo "setup: $1 not found. Install $2 first." >&2; exit 1; }
}
need python3 "Python 3.10 or newer"
need npm "Node.js 20 or newer (https://nodejs.org)"
need curl "curl"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || {
  echo "setup: Python 3.10 or newer is required; python3 is $(python3 --version 2>&1)." >&2
  exit 1
}

echo "1/3 Python environment (.venv)..."
[[ -d .venv ]] || python3 -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt

echo "2/3 Frontend dependencies..."
(cd frontend && npm ci --no-audit --no-fund --loglevel=error)

[[ $CHECK -eq 1 ]] || exit 0

PAGE=backend/data/hashtag_projections.html
echo "3/3 Projections page..."
if [[ ! -f "$PAGE" ]]; then
  cat <<EOF

Installed. One step left: the projections. The paid page is the good option:

  1. Log in at https://hashtagbasketball.com/fantasy-basketball-projections
     (the full table is a \$2.50/mo Patreon tier).
  2. Set the filters in README.md, "Getting the projections" -- Show: All, Based On:
     Averages, Pos & ADP: ESPN, Data From: Rest of Season Projections, every
     category ticked.
  3. Save the page as HTML only, to:
       $PAGE
  4. Run ./setup.sh again.

Free, but weaker (last season's averages: no rookies, no injuries, no role changes):

  .venv/bin/python backend/scripts/build_free_projections.py --out $PAGE
  ./setup.sh

Or look around a made-up league first: ./demo.sh

Nothing was started.
EOF
  exit 0
fi

if ! .venv/bin/python backend/scripts/check_import.py; then
  echo "setup: the saved page did not pass check_import.py (above). Fix the filters it" >&2
  echo "names, save it again to $PAGE, and re-run ./setup.sh." >&2
  exit 1
fi

if [[ $START -eq 0 ]]; then
  echo "Ready. Start the apps with ./reload.sh"
  exit 0
fi

./reload.sh
cat <<EOF

Next, in the season helper (http://127.0.0.1:${SEASON_PORT:-8000}):
  * Link your ESPN league (Rosters tab): league id, plus your espn_s2 and SWID cookies
    if the league is private. "Set up from ESPN" builds the teams, rosters and auction
    prices from ESPN itself.
  * Or import a draft exported from the draft helper (Import draft, top right).
EOF
