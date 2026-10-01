"""The frozen pre-draft board: the Draft tab exactly as it looked at pick 0, kept forever.

FROZEN, NOT RECOMPUTED. Everything else in the app answers "what is true now", and that is
exactly why this page has to be a file rather than a view. The live board moves whenever
the projections are refreshed (the 2026-10-01 refresh moved Anthony Davis by $22), and
once the draft is concluded the Draft tab only shows the leftovers. So
`backend/scripts/freeze_predraft.py` runs the ordinary snapshot ONCE, at an empty draft,
from the projections file that was live during the auction, and writes it to
`backend/data/predraft_snapshot.json`. The Pre-draft tab renders that file with the same
`Board` component the Draft tab uses, so it is the board the room was bidding from rather
than an imitation of it.

The same file also prices the Rosters tab's "board value": each team's non-IR players at
their pre-draft market price.

DISPLAY ONLY, like the other `api/` modules: nothing in `pricing/` or `model/` imports it.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ..league.state import derive
from ..settings import get_settings
from .snapshot import snapshot

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
SNAPSHOT_PATH = DATA_DIR / "predraft_snapshot.json"


class SnapshotMissing(Exception):
    """No frozen board on disk. The message says how to make one."""


def build_snapshot(board, *, source: str) -> dict:
    """The Draft tab's own payload at pick 0, plus a note of what produced it.

    REFUSES A LOCKED LEAGUE. Once the draft is concluded every open slot's stand-in is
    imputed at $0 (`imputation_budget`), which is right in season and wrong at pick 0,
    where every team has its whole budget. Freezing under the lock would produce a
    plausible board with the wrong walk-aways, so the script runs on an unlocked copy of
    the settings instead.
    """
    settings = get_settings()
    if settings.draft_locked:
        raise ValueError(
            "the league is marked concluded; freeze under an unlocked copy of the settings "
            "(freeze_predraft.py does this)"
        )
    view = snapshot(board, derive(()), use_cache=False)
    return {
        "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source,
        "settings": {
            "teams": settings.teams,
            "roster_spots": settings.roster_spots,
            "budget": settings.budget,
            "categories": list(settings.categories),
        },
        # Exactly the fields the Draft tab hands its board and footer.
        "board": view["board"],
        "categories": view["league"]["categories"],
        "wtp_curves": view["signals"]["wtp_curves"],
    }


def write_snapshot(payload: dict, path: Path | None = None) -> Path:
    path = path or SNAPSHOT_PATH
    path.write_text(json.dumps(payload, indent=1))
    return path


def load_snapshot(path: Path | None = None) -> dict:
    # Resolved at call time, not as a default argument, so a test can redirect it.
    path = path or SNAPSHOT_PATH
    if not path.exists():
        raise SnapshotMissing(
            "No frozen pre-draft board yet. Make one with "
            "`.venv/bin/python backend/scripts/freeze_predraft.py`."
        )
    return json.loads(path.read_text())
