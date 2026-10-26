"""The full-strength League Board: every IR player back, over-full rosters cut to seven.

`test_nobody_on_ir_changes_no_roster` is the identity. With nothing to bring back, the
hypothetical rosters ARE the rosters, and the board differs from the real one only by
playing everybody 82 games -- which `test_everyone_plays_82_games` pins on its own.

`test_the_seven_kept_are_the_best_seven` pins the choice against brute force: every way
of keeping seven, scored by the League Board itself (at 82 games) against the same
frozen room. The
module scores the subsets through its own batched grid, and a batched grid that drifts
from the board would pick the wrong bench without looking wrong.

`test_who_sits_stays_owned` is the reason the bench is flagged IR rather than dropped: a
dropped player is a free agent, and another team's open slot would claim him.
"""
from __future__ import annotations

from itertools import combinations

import numpy as np
import pytest

from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.full_strength import (
    _with_active, at_full_strength, full_contributions, full_strength, full_strength_payload,
)
from backend.fbb.api.matchups import league_board
from backend.fbb.league.events import get_draft_log
from backend.fbb.league.state import Draft
from backend.fbb.constants import GAMES_PER_WEEK
from backend.fbb.model.imputation import project_rosters, top_contributors
from backend.fbb.model.variance import RAW_STATS, raw_rates
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import get_settings, reset_settings, update_settings


@pytest.fixture(autouse=True)
def clean_state():
    reset_settings()
    get_draft_log().clear()
    snapshot_module.invalidate()
    yield
    get_draft_log().clear()
    reset_settings()
    snapshot_module.invalidate()


@pytest.fixture
def board():
    return static_board()


def _league(board, *, ir: bool) -> Draft:
    """Every team full at $1 from different depths of the pool, locked. With `ir`, the
    second team IRs its best player and signs a free agent into the open slot, so it has
    eight to choose seven from."""
    spots = get_settings().roster_spots
    draft = Draft(get_draft_log())
    rows = board.rows()
    taken: set[int] = set()
    names = get_settings().team_names
    for n, name in enumerate(names):
        bought = 0
        for row in rows[8 * n:]:
            if bought == spots:
                break
            if row["person_id"] in taken:
                continue
            draft.record(row["person_id"], name, 1)
            taken.add(row["person_id"])
            bought += 1
    update_settings(draft_locked=True)
    if ir:
        team = names[1]
        draft.edit(draft.state().team(team).purchases[0].event_id, ir=True)
        free = next(r["person_id"] for r in rows if r["person_id"] not in taken)
        draft.record(free, team, 0)
    return draft


def test_nobody_on_ir_changes_no_roster(board):
    state = _league(board, ir=False).state()
    full = full_strength(board, state)
    assert all(not v for v in full.returning.values())
    assert all(not v for v in full.sitting.values())
    assert full.state.purchases == state.purchases
    out = full_strength_payload(board, state)
    layout = full_contributions(board)
    expected = league_board(board, project_rosters(board, state), layout=layout)
    by_name = {r["name"]: r["vs_field"] for r in out["teams"]}
    for name, value in zip(expected.teams, expected.vs_field):
        assert by_name[name] == pytest.approx(value, abs=1e-12)


def test_everyone_plays_82_games(board):
    """At a = 1 a player's weekly mean is GAMES_PER_WEEK of his per-game line, whatever
    his projected GP -- no thinning, no wire weeks."""
    layout = full_contributions(board)
    rates = raw_rates(board.pool.players)
    np.testing.assert_allclose(
        layout.values[:, :len(RAW_STATS)], GAMES_PER_WEEK * rates, rtol=0, atol=1e-12)
    # And it is a different board from the real one, which thins by gp/82.
    assert any(p.gp < 82 for p in board.pool.players)


def test_top_weighting_uses_82_game_strength(board):
    state = _league(board, ir=False).state()
    projection = at_full_strength(board, project_rosters(board, state))
    value = board.scored.aggregate
    for team in projection.teams.values():
        assert team.strength == pytest.approx(float(value[list(team.roster)].sum()))


def test_the_seven_kept_are_the_best_seven(board):
    state = _league(board, ir=True).state()
    team = get_settings().team_names[1]
    roster = state.team(team)
    assert len(roster.purchases) == get_settings().roster_spots + 1

    full = full_strength(board, state)
    assert len(full.sitting[team]) == 1

    # Brute force, through the League Board at 82 games: the frozen room (top seven by
    # 82-game value), then every seven-man lineup for this team scored against it.
    index_by_id = board.scored.index_by_id()
    value = board.scored.aggregate
    layout = full_contributions(board)
    choices = [index_by_id[p.person_id] for p in roster.purchases]
    frozen = {name: tuple(index_by_id[p.person_id] for p in t.purchases)
              for name, t in state.teams.items()}
    frozen[team] = top_contributors(choices, value, get_settings().roster_spots)
    names = list(state.teams)
    win = {}
    for keep in combinations(choices, get_settings().roster_spots):
        trial = _with_active(board, state, {**frozen, team: tuple(keep)})
        win[frozenset(keep)] = league_board(
            board, project_rosters(board, trial), layout=layout).vs_field[names.index(team)]
    best = max(win.values())
    kept = {index_by_id[p.person_id] for p in roster.purchases
            if p.person_id not in full.sitting[team]}
    assert win[frozenset(kept)] == pytest.approx(best, abs=1e-12)


def test_who_sits_stays_owned(board):
    state = _league(board, ir=True).state()
    team = get_settings().team_names[1]
    full = full_strength(board, state)
    (sits,) = full.sitting[team]
    assert sits in full.state.drafted_ids
    assert [p.ir for p in full.state.team(team).purchases if p.person_id == sits] == [True]
    # No team's stand-in is anybody owned.
    index = board.scored.index_by_id()[sits]
    projection = project_rosters(board, full.state)
    assert all(index not in t.standins for t in projection.teams.values())


def test_the_payload_says_who_came_back_and_how_far_each_team_moved(board):
    state = _league(board, ir=True).state()
    team = get_settings().team_names[1]
    out = full_strength_payload(board, state)
    assert out["full_strength"] is True
    row = next(r for r in out["teams"] if r["name"] == team)
    by_id = board.pool.by_id()
    injured = by_id[state.team(team).injured[0].person_id].name
    assert row["returning"] == [injured] or row["sitting"] == [injured]
    now = league_board(board, project_rosters(board, state))
    assert row["vs_field_now"] == pytest.approx(now.vs_field[list(now.teams).index(team)])
