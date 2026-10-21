"""The H2H Matchup Simulator (`api/simulator.py`).

The checkpoint is agreement with the closed form on the SAME week: with games fixed,
`P(A takes a category) + P(tie) / 2` must match the board's own maths to within Monte
Carlo error. The rest pins the scoring rules -- ties as ESPN counts them -- and the
refusals.
"""
from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.season_app import app
from backend.fbb.api.simulator import SimRequest, simulate_payload, simulator_setup
from backend.fbb.league.events import get_draft_log
from backend.fbb.league.state import Draft, DraftError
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


def _league(board) -> Draft:
    """Every team full at $1 from different depths of the pool, locked, with one IR move
    opening an active slot on the second team -- so a stand-in exists to be flagged."""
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


def _games(setup, teams, count=3):
    by_name = {t["name"]: t for t in setup["teams"]}
    return {p["person_id"]: count for name in teams for p in by_name[name]["players"]}


def test_simulated_categories_match_the_closed_form_on_the_same_week(board):
    state = _league(board).state()
    a, b = get_settings().team_names[:2]
    setup = simulator_setup(board, state)
    games = _games(setup, (a, b))
    result = simulate_payload(board, state, SimRequest(a, b, games, 10000, seed=3))
    for c in result["categories"]:
        # 10,000 runs: one standard error is at most 0.005.
        assert c["a"] + c["tie"] / 2 == pytest.approx(c["closed_form_a"], abs=0.03), c["label"]
        assert c["a"] + c["tie"] + c["b"] == pytest.approx(1.0)
    m = result["matchup"]
    assert m["a"] + m["tie"] + m["b"] == pytest.approx(1.0)
    assert m["a"] + m["tie"] / 2 == pytest.approx(m["closed_form_a"], abs=0.04)


def test_nobody_playing_is_a_tie_in_every_category(board):
    """The tie rule end to end: equal counts tie, 0-for-0 against 0-for-0 ties."""
    state = _league(board).state()
    a, b = get_settings().team_names[:2]
    games = _games(simulator_setup(board, state), (a, b), count=0)
    result = simulate_payload(board, state, SimRequest(a, b, games, 10, seed=1))
    assert result["matchup"]["tie"] == 1.0
    assert all(c["tie"] == 1.0 for c in result["categories"])


def test_a_team_that_plays_beats_one_that_does_not(board):
    state = _league(board).state()
    a, b = get_settings().team_names[:2]
    setup = simulator_setup(board, state)
    games = {**_games(setup, (a,), count=4), **_games(setup, (b,), count=0)}
    result = simulate_payload(board, state, SimRequest(a, b, games, 100, seed=2))
    by = {c["category"]: c for c in result["categories"]}
    assert by["pts"]["a"] == 1.0
    assert by["tov"]["b"] == 1.0          # lower is better: zero turnovers wins TO


def test_one_seed_reproduces_a_run(board):
    state = _league(board).state()
    a, b = get_settings().team_names[:2]
    games = _games(simulator_setup(board, state), (a, b))
    one = simulate_payload(board, state, SimRequest(a, b, games, 100, seed=9))
    two = simulate_payload(board, state, SimRequest(a, b, games, 100, seed=9))
    assert one == two


def test_a_single_run_returns_one_full_week(board):
    state = _league(board).state()
    a, b = get_settings().team_names[:2]
    games = _games(simulator_setup(board, state), (a, b))
    result = simulate_payload(board, state, SimRequest(a, b, games, 1, seed=4))
    assert len(result["samples"]) == 1
    sample = result["samples"][0]
    for side in ("a", "b"):
        for row in sample[side]["players"]:
            assert len(row["games"]) == 3
            fgm, fga, ftm, fta, fg3m, pts = row["week"][:6]
            assert pts == 2 * fgm + fg3m + ftm
            assert fgm <= fga and ftm <= fta and fg3m <= fgm
    assert sample["won_a"] + sample["won_b"] <= len(result["categories"])


def test_the_lineup_is_the_boards_with_stand_ins_flagged(board):
    state = _league(board).state()
    names = get_settings().team_names
    setup = simulator_setup(board, state)
    by_name = {t["name"]: t for t in setup["teams"]}
    assert len(by_name[names[1]]["players"]) == get_settings().roster_spots
    assert sum(p["imputed"] for p in by_name[names[1]]["players"]) == 1
    assert not any(p["imputed"] for p in by_name[names[0]]["players"])


def test_the_default_week_is_the_next_one_with_games(board):
    state = _league(board).state()
    setup = simulator_setup(board, state, today=date(2026, 10, 7))
    if not setup["schedule_available"]:
        pytest.skip("no schedule cache")
    assert setup["week"] == setup["weeks"][0]
    assert date.fromisoformat(setup["week"]).weekday() == 0
    assert len(setup["days"]) == 7
    for team in setup["teams"]:
        for p in team["players"]:
            assert p["scheduled"] is None or len(p["scheduled"]) == 7


@pytest.mark.parametrize("change, message", [
    ({"runs": 5}, "runs must be one of"),
    ({"team_b": "SAME"}, "two different teams"),
    ({"games": "MISSING"}, "no game count"),
    ({"games": "EIGHT"}, "is not a week"),
])
def test_refusals_say_what_is_wrong(board, change, message):
    state = _league(board).state()
    a, b = get_settings().team_names[:2]
    games = _games(simulator_setup(board, state), (a, b))
    request = dict(team_a=a, team_b=b, games=games, runs=10)
    request.update(change)
    if request["team_b"] == "SAME":
        request["team_b"] = a
    if request["games"] == "MISSING":
        request["games"] = dict(list(games.items())[1:])
    elif request["games"] == "EIGHT":
        request["games"] = {k: 8 for k in games}
    with pytest.raises(DraftError, match=message):
        simulate_payload(board, state, SimRequest(**request))


def test_the_endpoints_answer_and_refuse_as_400s(board):
    _league(board)
    client = TestClient(app)
    setup = client.get("/api/simulator").json()
    a, b = setup["teams"][0]["name"], setup["teams"][1]["name"]
    games = {str(k): v for k, v in _games(setup, (a, b)).items()}
    ok = client.post("/api/simulate", json={"team_a": a, "team_b": b, "games": games, "runs": 10})
    assert ok.status_code == 200 and len(ok.json()["samples"]) == 10
    bad = client.post("/api/simulate", json={"team_a": a, "team_b": a, "games": games, "runs": 10})
    assert bad.status_code == 400 and "two different teams" in bad.json()["detail"]
    assert client.get("/api/simulator?week=not-a-date").status_code == 400
