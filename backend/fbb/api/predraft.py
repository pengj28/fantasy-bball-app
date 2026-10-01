"""The frozen pre-draft board: every player's value and projection as it stood at the auction.

FROZEN, NOT RECOMPUTED. Everything else in the app answers "what is true now", and that is
exactly why this page has to be a file rather than a view. The live board moves whenever
the projections are refreshed (the 2026-10-01 refresh moved Anthony Davis by $22), so a
"pre-draft" page computed on request would quietly show the CURRENT pool's prices and call
them pre-draft. `backend/scripts/freeze_predraft.py` computes the board once, from the
projections file that was live during the auction, and writes it to
`backend/data/predraft_snapshot.json`. This module builds that payload and reads it back.

THE AUCTION RESULT IS FROZEN TOO, and cut at the last PAID purchase. After that point the
log carries in-season moves -- $0 pickups, trades that swap who sits in a slot, IR toggles
-- and none of them are "what did this player go for". A trade in particular keeps the
slot's price and changes its occupant (`Draft.trade`), so reading prices off the current
rosters would credit the auction price to whoever was traded in. Replaying the log only up
to the last priced `record` gives the room as the hammer left it.

DISPLAY ONLY, like the other `api/` modules: nothing in `pricing/` or `model/` imports it.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from ..league.events import DraftEvent, replay
from ..settings import get_settings

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
SNAPSHOT_PATH = DATA_DIR / "predraft_snapshot.json"

#: Fields of `StaticBoard.rows()` carried into the snapshot. `pf_source` and
#: `aggregate_gscore` are diagnostics for the draft screen, not projections.
ROW_FIELDS = (
    "rank", "person_id", "name", "team", "positions", "gp", "baseline_value", "vor",
    "replacement_position", "market_price", "stats", "gscores",
)


class SnapshotMissing(Exception):
    """No frozen board on disk. The message says how to make one."""


def auction_events(events: Sequence[DraftEvent]) -> list[DraftEvent]:
    """The log up to and including its last priced purchase -- the auction, nothing after."""
    last = max(
        (k for k, e in enumerate(events) if e.kind == "record" and (e.price or 0) > 0),
        default=-1,
    )
    return list(events[: last + 1])


def build_snapshot(board, events: Sequence[DraftEvent], *, source: str) -> dict:
    """The payload the page renders: frozen rows, the auction result, and what made them."""
    settings = get_settings()
    bought = {p.person_id: p for p in replay(auction_events(events))}
    auction_end = max(
        (e.ts for e in auction_events(events) if e.ts), default=None
    )

    players = []
    for row in board.rows():
        out = {field: row[field] for field in ROW_FIELDS}
        purchase = bought.get(row["person_id"])
        out["drafted_by"] = purchase.team if purchase else None
        out["paid"] = purchase.price if purchase else None
        players.append(out)

    return {
        "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source,
        "auction_end": auction_end,
        # The settings the values were computed under. A later edit to the league does
        # not reach this page, so it says which league it describes.
        "settings": {
            "teams": settings.teams,
            "roster_spots": settings.roster_spots,
            "budget": settings.budget,
            "min_bid": settings.min_bid,
            "categories": list(settings.categories),
        },
        "team_names": list(settings.team_names),
        "players": players,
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
