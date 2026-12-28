"""Which state store this process reads and writes: the draft helper's, or the season's.

TWO APPS, TWO STORES. The draft helper (`api/draft_app.py`) and the season helper
(`api/season_app.py`) are separate processes with separate league state:

    backend/data/draft/     settings.json, draft_log.jsonl         -- the auction
    backend/data/season/    settings.json, draft_log.jsonl,        -- the league after it
                            espn*.json, predraft_snapshot.json,
                            backups/

Shared INPUTS -- the projections page, overrides, alias table, fitted rates, game logs --
stay in `backend/data/` itself, because both apps price the same players.

The only thing that crosses from one store to the other is a handoff bundle
(`handoff.py`), exported by the draft helper and imported by the season helper. Nothing in
either app reads the other's files, which is what makes "re-run next year's draft" and
"keep this season's league" independent: neither can clobber the other.

WHY A PROCESS-WIDE SWITCH rather than threading a store through every call: settings and
the log are already process-wide singletons read at call time (see `settings.py`), and
each app is its own uvicorn process. So an app activates its workspace once, at import,
and every path below resolves under it. A per-file environment override
(`FBB_SETTINGS_PATH`, `FBB_DRAFT_LOG_PATH`, ...) still wins over the workspace, which is
how the test suite keeps every write in a temp directory.

Nothing activated means `season`: the scripts that read "the league" (calibration, the
roster-vs-projections diff) mean the live one.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

DRAFT, SEASON = "draft", "season"
WORKSPACES = (DRAFT, SEASON)

#: Each app's fixed mode. `LeagueSettings.draft_locked` used to be a latch the operator
#: flipped in a single shared app; now the auction and the season are different apps, so
#: the value is a fact about which app is running. The draft helper is always mid-auction
#: (purchases cost at least `min_bid`, stand-ins are bought with real budget); the season
#: helper is always post-draft ($0 pickups, trades, exclusive waiver stand-ins).
LOCKED = {DRAFT: False, SEASON: True}

#: Files that belong to the season store. Used only by the one-time legacy migration.
SEASON_FILES = (
    "settings.json", "draft_log.jsonl", "draft_log.pre-espn-sync.jsonl",
    "espn.json", "espn_credentials.json", "espn_matchups.json",
    "predraft_snapshot.json",
)

_active: str | None = None


def activate(name: str) -> None:
    """Point this process at one store. Called once, by an app module, at import."""
    global _active
    if name not in WORKSPACES:
        raise ValueError(f"unknown workspace {name!r}; expected one of {WORKSPACES}")
    _active = name


def active() -> str:
    return _active or os.environ.get("FBB_WORKSPACE") or SEASON


def activated() -> str | None:
    """The store an APP pinned this process to, or None in a script that never did.

    `active()` falls back to `season` for scripts; this does not. It is for behaviour
    that belongs to a running app and must not leak into an offline fit or check -- the
    live projections (`projections/live.py`) are the case.
    """
    return _active


def stores_dir() -> Path:
    """The folder both stores live in. `FBB_STORES_DIR` moves it, which is how the demo
    (`./demo.sh`) runs a whole second league beside a real one without touching it."""
    override = os.environ.get("FBB_STORES_DIR")
    return Path(override) if override else DATA_DIR


def workspace_dir(name: str | None = None) -> Path:
    return stores_dir() / (name or active())


def path(filename: str, env: str | None = None) -> Path:
    """`filename` inside the active store, unless `env` names an override that is set.

    Resolved at CALL time, like every path in this repo, so a test that sets the override
    after import is still honoured.
    """
    if env:
        override = os.environ.get(env)
        if override:
            return Path(override)
    return workspace_dir() / filename


def migrate_legacy(name: str | None = None) -> list[str]:
    """Create a store from the pre-split single-app files, once. Returns what it did.

    Before the split everything lived in `backend/data/` directly, and that state is the
    live SEASON: a concluded auction plus every trade, pickup and IR move since. So:

      * season <- a COPY of those files. Copied, not moved: the originals stay put until
        a human deletes them, so a bad migration costs nothing.
      * draft  <- the same league shape with an EMPTY log, unlocked. Ready for the next
        auction; it deliberately does not inherit the season ledger, whose $0 pickups and
        traded slots are not a draft.

    Runs only when the store does not exist yet and a legacy settings file does. Any
    existing store is left alone, so this is safe to call on every startup.
    """
    name = name or active()
    target = workspace_dir(name)
    legacy_settings = stores_dir() / "settings.json"
    if target.exists() or not legacy_settings.exists():
        return []

    target.mkdir(parents=True)
    done: list[str] = []
    if name == SEASON:
        for filename in SEASON_FILES:
            source = stores_dir() / filename
            if source.exists():
                shutil.copy2(source, target / filename)
                done.append(f"copied {filename} into {target}")
    else:
        settings = json.loads(legacy_settings.read_text())
        settings["draft_locked"] = False
        (target / "settings.json").write_text(json.dumps(settings, indent=2))
        done.append(f"created {target / 'settings.json'} from the legacy league shape")
    return done
