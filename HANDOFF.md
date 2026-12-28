# Handoff

Where the work stands, for whichever agent picks it up next. Rewrite in place; git has the
history. Rules are in [AGENTS.md](AGENTS.md), usage in [README.md](README.md), detail in
[docs/REFERENCE.md](docs/REFERENCE.md).

Updated 2026-12-28.

## Goal

Run the season helper (:8000) through the 2026-27 season. Recent work is on what the user
sees there and on checking the live projections.

## State

- Season tabs, in the user's chosen order: Rosters, League board, Matchup sim,
  Standings/bracket, Waivers, Trades, Player stats (`71d863b`).
- Waivers and Player stats have an All/Healthy toggle (`fa06888`). Day-to-day counts as
  healthy; the rule is `useIsHealthy()` in `frontend/src/shared/injuries.jsx`.
- The live-update backtest now has 40, 50 and 60 game checkpoints (`fca58c3`).
- The repo is public and set up for other people: a short README with demo-league
  screenshots (`docs/images/`), `./demo.sh` (ports 8010/8011, own store), free projections
  from public logs, and every league-shape field in Settings. The old README's detail is in
  [docs/REFERENCE.md](docs/REFERENCE.md).
- The user's own servers need one `./reload.sh` to pick up the new Settings form.
- Nothing is half-finished.

## Settled, so don't redo

- **Late-season weighting of projection against actual games: leave it alone.** The current
  weighting beat the season average at every checkpoint in both 2025-26 and 2024-25. The
  per-stat hints (free throws in one season, blocks in the other) did not repeat across
  seasons, so they are noise. The 2024-25 run changed no code, so it has no commit. Rerun:
  `PYTHONPATH=. .venv/bin/python backend/scripts/check_live_update.py --fit 2024-25 --prior 2023-24`

## Next step

None queued. Ask the user.
