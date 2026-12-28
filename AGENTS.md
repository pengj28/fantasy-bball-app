# Working rules for this repo

Shared by Claude and Codex. `CLAUDE.md` only imports this file, so edit rules here.
Where the work currently stands is in [HANDOFF.md](HANDOFF.md).

## Git: commit freely, never push

**The agent commits. The human pushes.**

- Commit automatically at any sensible checkpoint — a passing phase, a bug fix, a
  verified finding. No need to ask first.
- **Never run `git push`.** The human pushes from GitHub Desktop, and that is the only
  way commits reach the remote.
- Never run `git pull`, `git fetch`, or anything else that touches the remote either,
  unless explicitly asked. Local history is the agent's; the remote is the human's.
- Write real commit messages: what changed, and *why* — especially the reasoning behind
  a non-obvious decision. This repo's history is part of its documentation.
- End commit messages with a `Co-Authored-By:` line naming the agent that did the work.

Note: commits `de43a0d`, `d213a1c` and `c6f45ac` were pushed before this rule existed.

## Never commit

- `backend/data/hashtag_projections.html` — paid Patreon content, do not redistribute.
- ESPN cookies (`SWID`, `espn_s2`), `.env`, any credential.
- `backend/data/draft/` and `backend/data/season/` (each app's settings, log, ESPN link
  and backups), `overrides.json`, and `draft-handoff-*.json` exports — personal state,
  and the exports carry paid projections.

- Anything from the real league in docs, tests or screenshots: team names, league id,
  leaguemates. The repo is **public**. Take screenshots from the demo league (`./demo.sh`).

`backend/data/` is ignored by default; `.gitignore` lists the public files by name, so add a
line there when a new one should be committed. All of the above are gitignored. Verify with `git ls-files` before committing if a
change touched `.gitignore`.

## Settings are read at call time

Never capture a league setting at import time. A module doing
`TEAMS = get_settings().teams` at module scope bakes in whatever the config was at
first import and silently ignores every later edit from the League Settings tab — a bug
that only surfaces mid-draft. Call `get_settings()` inside the function that needs it.

Tests must never write to either app's store; `conftest.py` redirects every state
file (`FBB_SETTINGS_PATH`, `FBB_DRAFT_LOG_PATH`, ...). This has already caused one real bug where a test
left `roster_spots: 13` in the live config.

## Before trusting a new projections file

```bash
.venv/bin/python backend/scripts/check_import.py
```

A wrong page filter mostly still *parses* — that is the danger. See README for the
required filter settings.

## Constants have provenance

`backend/fbb/constants.py` groups constants as FITTED / STRUCTURAL / GUESS. Do not
"tune" a FITTED constant — there is a data fit behind it. Do not tune a GUESS constant
against a small sample either; a prior sweep of every guess produced only confidence
intervals straddling zero, so tuning them against noise is placebo.

## Two apps, two stores

The draft helper (`api/draft_app.py`, :8001) and the season helper (`api/season_app.py`,
:8000) are separate processes with separate state (`backend/fbb/workspace.py`). Code
shared by both lives in `model/`, `projections/`, `league/`, `pricing/board.py` and
`api/common.py`. Draft-only: the live board (`pricing/live.py` and what it calls) and the
auction harness in `sim/`. Season-only: the ESPN sync (`espn/sync.py`, `espn/matchups.py`),
`sim/week.py`, the live projections (`projections/live.py`, gated in `pool.py` on
`workspace.activated()`, refreshed by `api/live_projections.py`) and the season `api/`
modules. The only thing that crosses between them is the handoff file
(`backend/fbb/handoff.py`). Never make one app read the other's store.
