"""The Waiver Wire on this week's matchup.

`test_the_base_is_the_matchup_sims_closed_form` is the important one, the same discipline
`test_waivers.py` applies against the League Board: this page computes a win probability
by its own route, and it must agree with the Matchup sim's closed form about the week
before any pickup, or two tabs disagree about the same matchup.

`test_a_swap_is_the_closed_form_of_the_swapped_lineup` pins the algebra the page rests on:
a pickup changes the team total by the candidate's games added and the drop's taken away.
It replays one swap through `closed_form` itself and checks the delta matches.
"""
from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.season_app import app
from backend.fbb.api.simulator import (
    LiveWeek, Move, _categories, _games_for, closed_form, default_games, week_lineups,
)
from backend.fbb.api.waivers_week import pickup_day, week_waiver_payload
from backend.fbb.league.events import get_draft_log
from backend.fbb.league.state import Draft, DraftError
from backend.fbb.model.imputation import project_rosters
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import get_settings, reset_settings, update_settings

DAYS = tuple(date(2026, 11, 2 + i) for i in range(7))
#: Wednesday noon: Monday and Tuesday are finished, and a pickup plays from Wednesday.
NOON = datetime(2026, 11, 4, 12, 0)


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


def _league(board) -> Draft:
    """Every team full at $1, locked; the second team IRs one player, opening a slot."""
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
    draft.edit(draft.state().team(names[1]).purchases[0].event_id, ir=True)
    return draft


def _live(moves=()) -> LiveWeek:
    a, b = get_settings().team_names[:2]
    return LiveWeek(
        number=2, days=DAYS, finished=frozenset(DAYS[:2]), inferred=False,
        pairs=((a, b),), lines={}, periods=((2, DAYS[0], DAYS[-1], False),),
        cutoff=DAYS[2], moves=tuple(moves),
    )


def _closed(board, state, live, team, opponent, swap=None):
    """`closed_form` for `team` against `opponent`, optionally with (out, in, games_in)."""
    week = week_lineups(board, state, live.days, live)
    lineups, played = {}, {}
    for side, name in (("a", team), ("b", opponent)):
        entries = list(week[name])
        games = default_games(board, entries, live)
        lineup = [i for i, _, _ in entries]
        if side == "a" and swap is not None:
            out, add, g = swap
            pid = board.pool.players[add].person_id
            lineup = [add if i == out else i for i in lineup]
            games = {**games, pid: g}
        lineups[side] = lineup
        played[side] = _games_for(board, lineup, games, len(live.days))
    base = {"a": live.base(team), "b": live.base(opponent)}
    return closed_form(board, lineups, played, _categories(), base)["matchup"]


def test_the_base_is_the_matchup_sims_closed_form(board):
    state = _league(board).state()
    live = _live()
    a, b = get_settings().team_names[:2]
    for team, opponent in ((a, b), (b, a)):
        out = week_waiver_payload(board, state, live, team=team, now=NOON)
        assert out["opponent"] == opponent
        assert out["base"]["win"] == pytest.approx(
            _closed(board, state, live, team, opponent), abs=1e-12)


@pytest.mark.parametrize("which", [0, 1])
def test_a_swap_is_the_closed_form_of_the_swapped_lineup(board, which):
    """Team 0 is full (a drop); team 1 has an open slot (its stand-in is replaced)."""
    state = _league(board).state()
    live = _live()
    names = get_settings().team_names
    team, opponent = names[which], names[1 - which]
    out = week_waiver_payload(board, state, live, team=team, now=NOON)
    assert out["replaces"]["kind"] == ("drop" if which == 0 else "standin")

    index_by_id = board.scored.index_by_id()
    row = next(r for r in out["rows"]
               if r["games_left"] > 0 and r["value_note"] != "already_there")
    swap = (index_by_id[out["replaces"]["person_id"]], index_by_id[row["person_id"]],
            row["games_left"])
    after = _closed(board, state, live, team, opponent, swap)
    assert out["base"]["win"] + row["win_delta"] == pytest.approx(after, abs=1e-12)


def test_the_slot_player_keeps_his_games_before_the_pickup_lands(board):
    state = _league(board).state()
    live = _live()
    team = get_settings().team_names[0]
    # After the cutoff hour a pickup plays from tomorrow, so the drop keeps today.
    evening = datetime(2026, 11, 4, 21, 0)
    assert pickup_day(datetime(2026, 11, 4, 18, 59)) == date(2026, 11, 4)
    assert pickup_day(evening) == date(2026, 11, 5)
    noon = week_waiver_payload(board, state, live, team=team, now=NOON)
    late = week_waiver_payload(board, state, live, team=team, now=evening)
    assert late["pickup_day"] == "2026-11-05"
    assert late["replaces"]["games_left"] <= noon["replaces"]["games_left"]
    games = {r["person_id"]: r["games_left"] for r in noon["rows"]}
    assert all(r["games_left"] <= games[r["person_id"]] for r in late["rows"])


def test_a_player_with_a_pending_move_is_not_a_drop(board):
    state = _league(board).state()
    a, b = get_settings().team_names[:2]
    leaving = state.team(a).purchases[0]
    name = board.pool.by_id()[leaving.person_id].name
    move = Move(person_id=leaving.person_id, name=name, kind="trade",
                effective=DAYS[4], before=(a, False), after=(b, False))
    live = _live([move])
    out = week_waiver_payload(board, state, live, team=a, now=NOON)
    assert leaving.person_id not in {o["person_id"] for o in out["options"]}
    with pytest.raises(DraftError, match="move pending"):
        week_waiver_payload(board, state, live, team=a, drop=leaving.person_id, now=NOON)


def test_a_team_with_no_matchup_is_refused(board):
    state = _league(board).state()
    lonely = get_settings().team_names[2]
    with pytest.raises(DraftError, match="no matchup"):
        week_waiver_payload(board, state, _live(), team=lonely, now=NOON)


def test_the_endpoint_needs_an_espn_link(board):
    _league(board)
    response = TestClient(app).get("/api/waivers/week")
    assert response.status_code == 400
    assert "ESPN" in response.json()["detail"]
