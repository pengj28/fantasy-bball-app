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
  * its ACTUAL line (`actual_lines`): what he has really averaged in this season's
    finished games, with no prior at all. The tab's "Actual" view. The projection shrinks
    a hot two weeks toward the preseason line; this is the two weeks as they happened.
    It carries its own VALUE and RANK (`actual_values`), scored exactly as the board
    scores the projections, so the Actual view is a real ranking of the season so far.

Who owns each player comes from the league log, so a pickup or a synced ESPN move shows
here on the next fetch.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Mapping, Sequence

import numpy as np

from ..league.state import DraftState
from ..pricing.board import StaticBoard
from ..projections.schema import PlayerProjection
from ..settings import (
    CATEGORY_LABELS, COUNTING_CATEGORIES, NEGATED_CATEGORIES, PERCENTAGE_CATEGORIES,
    get_settings,
)


def players_payload(
    board: StaticBoard, preseason: StaticBoard, state: DraftState,
    last_week: StaticBoard | None = None, *, week_ago: date | None = None,
    actual: Mapping[int, dict] | None = None, season: str | None = None,
) -> dict:
    """Rows best first, the league's categories to render, the preseason baseline, and
    each player's rank on `last_week`'s board (as of the morning of `week_ago`)."""
    before = {row["person_id"]: row for row in preseason.rows()}
    week_rank = ({row["person_id"]: row["rank"] for row in last_week.rows()}
                 if last_week is not None else {})
    settings = get_settings()
    actual = actual or {}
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
            "actual": actual.get(row["person_id"]),
            "preseason": None if then is None else {
                "rank": then["rank"], "mpg": then["mpg"], "value": then["baseline_value"],
                "fga": then["fga"], "fta": then["fta"], "stats": then["stats"],
            },
        })
    return {
        "rows": rows,
        "my_team": settings.my_team,
        "week_ago": week_ago.isoformat() if week_ago else None,
        "season": season,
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


def actual_lines(rows, players: Sequence[PlayerProjection] = ()) -> dict[int, dict]:
    """person_id -> his real per-game line from `rows` (the season's FINISHED games,
    `live.load_rows`): games, MPG, makes and attempts, and every category.

    No prior and no shrinkage -- the raw average. Percentages are season totals, made over
    attempted, not an average of nightly percentages, which would let a 1-for-1 night
    count as much as a 10-for-20 one; with no attempts at all the percentage is None, not
    0. Passing the pool's `players` moves a synthetic-id rookie's games onto his id
    (`live.align_ids`). Empty before any game has been played.
    """
    from ..model.variance import RAW_STATS
    from ..projections import live

    rows = live.align_ids(rows, players)
    if rows is None or not len(rows.person_id):
        return {}
    col = {stat: i for i, stat in enumerate(RAW_STATS)}
    # One pass for every player: `inverse` maps each game row to its player's slot.
    ids, inverse = np.unique(rows.person_id, return_inverse=True)
    games = np.bincount(inverse)
    totals = np.zeros((len(ids), len(RAW_STATS)))
    np.add.at(totals, inverse, rows.stats)
    minutes = np.bincount(inverse, weights=rows.minutes)

    out = {}
    for k, pid in enumerate(ids.tolist()):
        n, t = int(games[k]), totals[k]
        fgm, fga, ftm, fta = (float(t[col[s]]) for s in ("fgm", "fga", "ftm", "fta"))
        per_game = {c: float(t[col[c]]) / n for c in COUNTING_CATEGORIES if c in col}
        per_game["fgmi"] = (fga - fgm) / n
        out[pid] = {
            "games": n,
            "mpg": float(minutes[k]) / n,
            "fgm": fgm / n, "fga": fga / n, "ftm": ftm / n, "fta": fta / n,
            "stats": {
                "fg_pct": fgm / fga if fga else None,
                "ft_pct": ftm / fta if fta else None,
                **per_game,
            },
        }
    return out


def actual_values(rows, players: Sequence[PlayerProjection],
                  lines: Mapping[int, dict]) -> dict[int, tuple[int, float]]:
    """person_id -> (rank, value) of his ACTUAL season, scored exactly as the board
    scores a projection: `score_pool` over the pool's players who have played, each
    with his actual per-game line in place of his projected one.

    THE SAME FORMULA, ONE INPUT REINTERPRETED. `score_pool` reads a player's per-game
    rates and `gp`, and `gp` is what sets availability (gp/82). For a projection it is
    the games he is expected to play; here it is the games he HAS played as a share of
    his team's, scaled to 82. So a player who has sat out half his team's games is
    valued as one who misses half the season, missed games priced against the wire the
    same way, and a hot one-game sample cannot top the list. His team is the one of his
    latest game; after a trade that is a slightly different count, for a few days.

    Everyone is scored against the others who have played, as the board scores against
    the projected pool. Empty before any game.
    """
    from ..model.gscore import score_pool
    from ..projections import live

    rows = live.align_ids(rows, players)
    if rows is None or not len(rows.person_id) or not lines:
        return {}
    team_games = {
        int(team): len(np.unique(rows.game_id[rows.team_id == team]))
        for team in np.unique(rows.team_id)
    }
    latest_team = {}
    for k in np.argsort(rows.date, kind="stable"):
        latest_team[int(rows.person_id[k])] = int(rows.team_id[k])

    season = []
    for p in players:
        line = lines.get(p.person_id)
        if line is None:
            continue
        games = line["games"]
        share = min(1.0, games / max(team_games.get(latest_team.get(p.person_id), games), 1))
        stats = line["stats"]
        season.append(replace(
            p, gp=round(82 * share), mpg=line["mpg"],
            fgm=line["fgm"], fga=line["fga"], ftm=line["ftm"], fta=line["fta"],
            **{c: stats[c] for c in ("fg3m", "pts", "reb", "ast", "stl", "blk", "tov", "pf")},
            projection_error=None, live_games=games,
        ))
    if not season:
        return {}
    value = score_pool(season).baseline_value
    order = np.argsort(-value, kind="stable")
    return {season[i].person_id: (rank, float(value[i]))
            for rank, i in enumerate(order.tolist(), start=1)}
