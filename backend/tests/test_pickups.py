"""The Waiver Pickup Analyzer.

The checkpoint is the same one the Trade Analyzer carries: the AFTER board must equal the
real board once the pickup is recorded, to floating point. The analyzer builds its
hypothetical state, the page records through the ordinary purchase and edit endpoints, and
nothing but these tests stops those two paths drifting.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.matchups import league_board
from backend.fbb.api.pickups import Pickup, pickup_payload
from backend.fbb.league.events import get_draft_log
from backend.fbb.league.state import Draft, DraftError
from backend.fbb.model.imputation import project_rosters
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


def _league(board, *, open_slots=("Me",)) -> Draft:
    """Every team full at $1 from different depths of the pool, locked, with an IR move
    opening an active slot on each team named."""
    spots = get_settings().roster_spots
    draft = Draft(get_draft_log())
    rows = board.rows()
    taken: set[int] = set()
    for n, name in enumerate(get_settings().team_names):
        bought = 0
        for row in rows[0 if name == "Me" else 60 + 8 * n:]:
            if bought == spots:
                break
            if row["person_id"] in taken:
                continue
            draft.record(row["person_id"], name, 1)
            taken.add(row["person_id"])
            bought += 1
    update_settings(draft_locked=True)
    for name in open_slots:
        draft.edit(draft.state().team(name).purchases[0].event_id, ir=True)
    return draft


def _free_agent(board, state, skip: int = 0) -> int:
    owned = state.drafted_ids
    free = [r["person_id"] for r in board.rows() if r["person_id"] not in owned]
    return free[skip]


def _vs_field(board, state):
    return league_board(board, project_rosters(board, state)).vs_field


def test_signing_into_an_open_slot_is_what_the_analysis_said(board):
    draft = _league(board)
    add = _free_agent(board, draft.state())
    payload = pickup_payload(board, draft.state(), Pickup(team="Me", add=add))

    recorded = draft.record(add, "Me", 0)          # what Sign does
    predicted = [row["vs_field"] for row in payload["after"]["teams"]]
    np.testing.assert_allclose(predicted, _vs_field(board, recorded), atol=1e-12, rtol=0)
    assert payload["moves"]["drop"] is None
    assert payload["moves"]["replaces_standins"], "an open slot replaces its stand-in"


def test_a_drop_and_add_is_what_the_analysis_said(board):
    draft = _league(board, open_slots=())
    state = draft.state()
    drop = state.team("Me").active[-1]
    add = _free_agent(board, state)
    payload = pickup_payload(board, state, Pickup(team="Me", add=add, drop=drop.person_id))

    recorded = draft.edit(drop.event_id, person_id=add)      # what the page records
    predicted = [row["vs_field"] for row in payload["after"]["teams"]]
    np.testing.assert_allclose(predicted, _vs_field(board, recorded), atol=1e-12, rtol=0)
    # Money does not move: the slot keeps its price.
    assert recorded.team("Me").spent == state.team("Me").spent
    swing = {s["category"]: s for s in payload["stat_swing"]}
    assert all(s["swing"] == pytest.approx(s["add"] - s["drop"]) for s in swing.values())


def test_deltas_cover_every_team_and_mark_the_one_that_signed(board):
    draft = _league(board)
    payload = pickup_payload(
        board, draft.state(), Pickup(team="Me", add=_free_agent(board, draft.state()))
    )
    deltas = payload["deltas"]
    assert len(deltas) == len(get_settings().team_names)
    assert [d["name"] for d in deltas if d["involved"]] == ["Me"]
    assert sum(d["vs_field"] for d in deltas) == pytest.approx(0, abs=1e-12)


def test_signing_another_teams_stand_in_moves_that_team(board):
    """Taking a free agent off the wire takes him from everyone. A bystander who was
    imputing him for its own open slot falls to its next-best option -- the real effect of
    exclusive stand-ins, and the reason a pickup moves teams that were not in it."""
    draft = _league(board, open_slots=("Me", "Team 2"))
    state = draft.state()
    theirs = project_rosters(board, state).teams["Team 2"].standins[0]
    add = board.pool.players[theirs].person_id

    payload = pickup_payload(board, state, Pickup(team="Me", add=add))
    name = board.pool.players[theirs].name

    def lineup(which):
        team = next(t for t in payload[which]["teams"] if t["name"] == "Team 2")
        return {p["name"] for p in team["lineup"]}

    assert name in lineup("before") and name not in lineup("after")
    team2 = next(d for d in payload["deltas"] if d["name"] == "Team 2")
    assert not team2["involved"]
    # Its NET move is not pinned: it lost a stand-in, but Me's lineup changed too, and
    # vs_field nets every matchup. That it moved at all is the property.
    assert team2["vs_field"] != 0


def test_the_refusals_say_what_to_do(board):
    draft = _league(board, open_slots=())
    state = draft.state()
    add = _free_agent(board, state)
    mine = state.team("Me")

    with pytest.raises(DraftError, match="choose a player to drop"):
        pickup_payload(board, state, Pickup(team="Me", add=add))
    with pytest.raises(DraftError, match="already on"):
        pickup_payload(board, state, Pickup(
            team="Me", add=mine.active[0].person_id, drop=mine.active[1].person_id,
        ))
    other = state.team("Team 2").active[0].person_id
    with pytest.raises(DraftError, match="is not on Me"):
        pickup_payload(board, state, Pickup(team="Me", add=add, drop=other))

    hurt = draft.edit(mine.active[0].event_id, ir=True).team("Me").injured[0]
    with pytest.raises(DraftError, match="on IR"):
        pickup_payload(board, draft.state(), Pickup(
            team="Me", add=add, drop=hurt.person_id,
        ))
