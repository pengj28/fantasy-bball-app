"""The full-strength league: every team as it would stand with its IR players back.

The League Board scores the rosters as they are. A team carrying two injured starters reads
weak there, correctly, for as long as they are out. This answers the other question --
"who is good once everybody is healthy?" -- by bringing every IR player back onto his
team's active roster and scoring the board on that.

A RETURN CAN OVERFILL A ROSTER, and then somebody sits. Seven active plus two back from IR
is nine bodies for seven spots, and in real life the team drops two. Which two is the
team's call, so it is made the way the team would make it: every way of keeping seven is
scored against the league, and the one with the best vs-field win rate is kept (the
League Board's headline number -- the question this view answers is "who is best", not
"who beats the top teams"). "Drop the two worst by baseline value" is not the same rule:
baseline is a fit to the whole league, and a weak body who is a team's only shot-blocker
can be worth more to that team than a better player it already has three of. At the live
20 x 7 + 2 the most a team ever chooses from is nine, so this is C(9, 7) = 36 lineups at
most, scored in one batch.

AGAINST A FROZEN ROOM, so the answer does not depend on league order. Each team's choice
depends on who it plays, and who it plays depends on their choices. Solving that as a
best-response loop has no convergence guarantee and would be a different model; instead
every team chooses against the same reference league, in which each over-full team keeps
its top seven by value. That is the rule `imputation.py` already uses for stand-ins,
for the same reason.

THE PLAYERS WHO SIT STAY OWNED. They are flagged IR in the hypothetical state, which means
owned and contributing nothing. Removing them from the log instead would put them back on
the wire, where another team's open slot could claim them as its stand-in, so the view
would quietly hand one team's bench to another.

EVERYONE PLAYS 82 GAMES. The real board thins every player by gp/82, and a long absence
is already in his GP (Hashtag cuts it), so keeping projected GP would bring a player out
for months "back" still missing most weeks -- Jimmy Butler at 25 GP sat on his own team
here when it did. So this view sets a = 1 for every player, not only the returning ones:
giving the injured 82 games while the healthy kept their 65-75 would make an IR return
look better than a healthy player of the same quality. "Full strength" is then exactly
"everybody healthy", and a few things follow:

  * Contributions are rebuilt at a = 1 (`full_contributions`). The long-absence mixture in
    `weekly_covariance` has weight (1 - a) * s, so it vanishes: no wire weeks, no
    clustered-absence variance.
  * Players are ranked by `aggregate`, the G-score value before durability thins it,
    which is what `baseline_value` is at a = 1. That orders the frozen room, breaks ties,
    and sets each team's strength for the top-weighted column's opponent weights.
  * A team's "Δ now" is therefore its IR returns AND its durability: a roster of
    injury-prone players gains even with nobody on IR.

Stand-ins for any slot still open are chosen by the ordinary completion, at projected
GP; the board then scores them at 82 like everyone else. At the live league no team has
an open slot once its IR players are back.

DISPLAY ONLY, like `matchups.py`: it lives in `api/`, writes nothing, and nothing in
`pricing/` or `model/` imports it.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import combinations

import numpy as np

from functools import lru_cache

from ..constants import GAMES_IN_SEASON
from ..league.state import DraftState, derive
from ..model.imputation import Projection, project_rosters, top_contributors
from ..model.variance import weekly_covariance
from ..model.winprob import (
    Contributions, category_moments, contributions, matchup_grid, negated_mask,
)
from ..settings import get_settings, settings_version
from .matchups import league_board, league_board_payload


@dataclass(frozen=True)
class FullStrength:
    """The hypothetical state, and what changed on each team to get there."""

    state: DraftState
    #: team -> person ids back from IR and in the seven.
    returning: dict[str, tuple[int, ...]]
    #: team -> person ids left out to get back to the roster limit, IR or not.
    sitting: dict[str, tuple[int, ...]]


def full_strength(board, state: DraftState) -> FullStrength:
    """`state` with every IR player active, and over-full rosters cut to the best seven."""
    spots = get_settings().roster_spots
    index_by_id = board.scored.index_by_id()
    value = board.scored.aggregate

    # Who each team chooses from: everyone it owns who is in the projections. A rostered
    # player missing from the projections still holds a spot -- he is not a choice, and
    # he is not cut -- so he comes off the count of spots to fill.
    choices: dict[str, list[int]] = {}
    room: dict[str, int] = {}
    for name, roster in state.teams.items():
        choices[name] = [index_by_id[p.person_id] for p in roster.purchases
                         if p.person_id in index_by_id]
        off_pool = sum(1 for p in roster.active if p.person_id not in index_by_id)
        room[name] = max(0, spots - off_pool)

    over = [name for name in state.teams if len(choices[name]) > room[name]]
    # The frozen room: an over-full team keeps its top seven by 82-game value.
    kept = {
        name: (top_contributors(choices[name], value, room[name]) if name in over
               else tuple(choices[name]))
        for name in state.teams
    }
    reference = project_rosters(board, _with_active(board, state, kept))
    for name in over:
        kept[name] = _best_subset(board, reference, name, choices[name], room[name])

    players = board.pool.players
    returning, sitting = {}, {}
    for name, roster in state.teams.items():
        keep = set(kept[name])
        returning[name] = tuple(
            p.person_id for p in roster.injured
            if p.person_id in index_by_id and index_by_id[p.person_id] in keep
        )
        sitting[name] = tuple(
            players[i].person_id for i in choices[name] if i not in keep
        )
    return FullStrength(
        state=_with_active(board, state, kept), returning=returning, sitting=sitting,
    )


def _with_active(board, state: DraftState, kept: dict[str, tuple[int, ...]]) -> DraftState:
    """`state` with exactly `kept` active on each team, everyone else flagged IR. Nobody
    changes team and nobody leaves the log. A player off the projections keeps his own
    flag: activating him would fill a spot with a body that contributes nothing."""
    index_by_id = board.scored.index_by_id()
    keep = {i for indices in kept.values() for i in indices}
    purchases = tuple(
        replace(p, ir=index_by_id[p.person_id] not in keep) if p.person_id in index_by_id
        else p
        for p in state.purchases
    )
    return derive(purchases, state.version)


def full_strength_payload(board, state: DraftState, *, team: str | None = None) -> dict:
    """The League Board's payload for the full-strength league, plus, per team, who came
    back, who sits, and how far the team moved from the real board."""
    full = full_strength(board, state)
    projection = at_full_strength(board, project_rosters(board, full.state))
    scored = league_board(board, projection, layout=full_contributions(board))
    out = league_board_payload(board, projection, team=team, scored=scored)
    now = league_board(board, project_rosters(board, state))
    now_by_team = dict(zip(now.teams, now.vs_field))

    by_id = board.pool.by_id()
    for row in out["teams"]:
        name = row["name"]
        row["returning"] = [by_id[pid].name for pid in full.returning[name]]
        row["sitting"] = [by_id[pid].name for pid in full.sitting[name]]
        row["vs_field_now"] = float(now_by_team[name])
    out["full_strength"] = True
    return out


def _best_subset(board, reference: Projection, team: str, choices, size: int) -> tuple:
    """The `size` of `choices` with the best mean win probability against `reference`'s
    other teams, everyone at 82 games. Ties go to the higher-value set, so the answer is
    deterministic."""
    layout = full_contributions(board)
    opponents = reference.opponents_of(team)
    value = board.scored.aggregate
    ordered = sorted(choices, key=lambda i: (-value[i], i))
    subsets = [tuple(c) for c in combinations(ordered, size)]
    if not opponents:
        return subsets[0]

    totals = np.stack([layout.totals(s) for s in subsets])
    mu_a, cov_a = category_moments(totals, layout)
    mu_b, cov_b = category_moments(
        np.stack([layout.totals(o.lineup) for o in opponents]), layout,
    )
    grid = matchup_grid(mu_a[:, None], cov_a[:, None], mu_b[None], cov_b[None],
                        negated_mask(layout.categories))
    win = grid.matchup().mean(axis=1)                       # (subsets,)
    strength = np.array([value[list(s)].sum() for s in subsets])
    # lexsort sorts by the LAST key first: best win, then the stronger set.
    best = np.lexsort((-strength, -win))[0]
    return subsets[int(best)]


def full_contributions(board) -> Contributions:
    """Every player's weekly contributions at 82 games (a = 1).

    The same construction as `imputation.live_contributions`, on copies of the players
    with `gp` set to a full season. At a = 1 the long-absence weight is zero, so the
    replacement level is never read and is passed as None.
    """
    return _cached_full(board, settings_version())


@lru_cache(maxsize=4)
def _cached_full(board, _settings_version: int) -> Contributions:
    players = [replace(p, gp=GAMES_IN_SEASON) for p in board.pool.players]
    return contributions(
        weekly_covariance(players, replacement=None),
        counting_categories=board.scored.weekly.counting_categories,
        percentage_categories=board.scored.weekly.percentage_categories,
    )


def at_full_strength(board, projection: Projection) -> Projection:
    """`projection` with each team's strength re-summed at 82 games, so the top-weighted
    column weighs opponents by the same values the board scores them at."""
    value = board.scored.aggregate
    return Projection(teams={
        name: replace(team, strength=float(value[list(team.roster)].sum())
                      if team.roster else 0.0)
        for name, team in projection.teams.items()
    })
