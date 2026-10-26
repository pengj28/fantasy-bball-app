"""The Player Stats tab: every projected player's live per-game line, ranked.

SEASON HELPER ONLY. It replaced the Pre-draft tab, which showed the auction's board
frozen at pick 0. The frozen board still exists (`/api/predraft`): the Rosters tab reads
its prices as "board $". This tab answers a different question -- what each player is
projected to do from here, with every game played so far folded in (`projections/live.py`).

RANKED BY THE BOARD'S OWN VALUE, the aggregate G-score times availability that every
other value on the board starts from, so this list orders players the way the model does
rather than by one stat. Each row also carries:

  * its rank A WEEK AGO, from the live board rebuilt with only the games played before
    then (`static_board(before=...)`): the +/- column, "who is moving right now". Recomputed
    rather than read from a saved history, so it works from the first day of the season;
    a week before any game was played it is simply the preseason board.
  * its PRESEASON rank and line, from the board over the projections as saved, which the
    cell tooltips compare against.

Who owns each player comes from the league log, so a pickup or a synced ESPN move shows
here on the next fetch.
"""
from __future__ import annotations

from datetime import date

from ..league.state import DraftState
from ..pricing.board import StaticBoard
from ..settings import CATEGORY_LABELS, NEGATED_CATEGORIES, PERCENTAGE_CATEGORIES, get_settings


def players_payload(
    board: StaticBoard, preseason: StaticBoard, state: DraftState,
    last_week: StaticBoard | None = None, *, week_ago: date | None = None,
) -> dict:
    """Rows best first, the league's categories to render, the preseason baseline, and
    each player's rank on `last_week`'s board (as of the morning of `week_ago`)."""
    before = {row["person_id"]: row for row in preseason.rows()}
    week_rank = ({row["person_id"]: row["rank"] for row in last_week.rows()}
                 if last_week is not None else {})
    settings = get_settings()
    rows = []
    for row in board.rows():
        owner = state.owners.get(row["person_id"])
        then = before.get(row["person_id"])
        rows.append({
            "rank": row["rank"],
            "person_id": row["person_id"],
            "name": row["name"],
            "team": row["team"],
            "positions": row["positions"],
            "gp": row["gp"],
            "mpg": row["mpg"],
            "live_games": row["live_games"],
            "value": row["baseline_value"],
            "fgm": row["fgm"], "fga": row["fga"], "ftm": row["ftm"], "fta": row["fta"],
            "stats": row["stats"],
            "owner": owner.team if owner else None,
            "ir": bool(owner and owner.ir),
            "last_week_rank": week_rank.get(row["person_id"]),
            "preseason": None if then is None else {
                "rank": then["rank"], "mpg": then["mpg"], "value": then["baseline_value"],
                "fga": then["fga"], "fta": then["fta"], "stats": then["stats"],
            },
        })
    return {
        "rows": rows,
        "my_team": settings.my_team,
        "week_ago": week_ago.isoformat() if week_ago else None,
        "categories": [
            {
                "key": c,
                "label": CATEGORY_LABELS.get(c, c.upper()),
                "kind": "percentage" if c in PERCENTAGE_CATEGORIES else "counting",
                "lower_is_better": c in NEGATED_CATEGORIES,
            }
            for c in settings.categories
        ],
    }
