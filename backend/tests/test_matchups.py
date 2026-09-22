"""Phase 7's League Board: all-pairs matchup probabilities.

Three tests carry this module, and they are the three ways a grid like this goes wrong
without looking wrong.

`test_the_top_weighted_column_reproduces_the_pricing_objective` is the important one.
This is a display module, and display modules drift: `strengths.py` already had to break
the pricing layer's rules on purpose, and the risk is that a second display module breaks
them by accident and nobody notices, because a plausible-looking percentage is
indistinguishable from a correct one. Pinning the column against `objective_for` to
floating point means the tab either agrees with what the engine maximises or the suite
goes red.

`test_every_pair_is_complementary` catches a sign error in the turnover negation and a
mis-set DP threshold at once -- both of which survive a shape check and produce numbers
that look fine.

`test_an_untouched_draft_is_a_league_of_coin_flips` is the pick-0 checkpoint the live
layer already has in another form (`fit delta == 0` at an empty draft). If every team is
the same imputed roster, every matchup is 50% and anything else means imputation is
treating teams differently when nothing distinguishes them.
"""
from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.app import app
from backend.fbb.api.matchups import league_board, league_board_payload
from backend.fbb.model.imputation import project_rosters
from backend.fbb.model.marginal import objective_for
from backend.fbb.league.events import get_draft_log
from backend.fbb.league.state import Draft
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import get_settings, reset_settings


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
def client():
    return TestClient(app)


def _scored(state=None):
    board = static_board()
    state = state if state is not None else Draft(get_draft_log()).state()
    return board, league_board(board, project_rosters(board, state))


def _stack_a_roster(client, team: str, count: int | None = None, price: int = 20):
    """Buy the best LEGALLY ROSTERABLE players for one team, so it is the best roster.

    Returns the snapshot afterwards. Prices are kept small so the budget rule never
    refuses the purchase -- this is about who is on the roster, not what was paid.

    `count` defaults to a full roster, read from settings rather than written down.

    "Best available" is not simply `board[0]`: the top of this pool holds four
    centre-eligible players and `position_maximums` caps the team at three, so taking
    the top rows blindly asks for a roster the league does not allow and the API
    refuses. `blocked_by` is the backend's own verdict on that, which is what makes
    skipping those rows here a use of the rule rather than a second copy of it.

    Every call views the board AS `team`, because `blocked_by` is answered for the team
    whose board is being read -- the same rule against a different roster gives a
    different answer, and reading "Me"'s board while stacking "Team 2" would report no
    blocked rows at all.
    """
    params = {"team": team}
    count = get_settings().roster_spots if count is None else count
    snap = client.get("/api/snapshot", params=params).json()
    for _ in range(count):
        row = next(r for r in snap["board"] if not r["blocked_by"])
        response = client.post(
            "/api/purchase", params=params,
            json={"person_id": row["person_id"], "team": team, "price": price},
        )
        assert response.status_code == 200, response.json()
        snap = response.json()
    return snap


# -- the grid ------------------------------------------------------------------

def test_every_pair_is_complementary():
    """P(A beats B) + P(B beats A) == 1, exactly.

    An ODD category count and a majority threshold make a tie impossible: if A takes k, B
    takes 9 - k, and k >= 5 exactly when 9 - k <= 4. So the grid must be antisymmetric
    about 0.5 to floating point -- and it only is if the turnover negation flips with
    the pair and the DP threshold is the same on both sides.
    """
    _, scored = _scored()
    assert np.allclose(scored.matchup + scored.matchup.T, 1.0, atol=1e-12)

    # The same property one level down, per category, which is where a sign error in
    # the negated mask would actually live.
    assert np.allclose(
        scored.category + np.transpose(scored.category, (1, 0, 2)), 1.0, atol=1e-12
    )


def test_an_untouched_draft_is_a_league_of_coin_flips():
    """At pick 0 every team is the same imputed roster, so every matchup is even money.

    The live layer's equivalent checkpoint is `fit delta == 0` at an empty draft. This is
    that identity seen from the league board: nothing distinguishes the teams, so nothing
    in the grid may.
    """
    _, scored = _scored()
    off_diagonal = ~np.eye(len(scored.teams), dtype=bool)
    assert np.allclose(scored.matchup[off_diagonal], 0.5, atol=1e-9)
    assert np.allclose(scored.vs_field, 0.5, atol=1e-9)


def test_the_top_weighted_column_reproduces_the_pricing_objective(client):
    """The board's own summary must be the quantity the engine maximises.

    `objective_for` is what Model B differentiates to price a player. If this column
    drifted from it, the tab would be ranking teams by something the tool does not
    actually optimise, and there would be nothing on screen to say so.
    """
    _stack_a_roster(client, "Team 2", count=4)
    _stack_a_roster(client, "Team 5", count=2)

    board, scored = _scored()
    projection = project_rosters(board, Draft(get_draft_log()).state())

    for i, name in enumerate(scored.teams):
        expected = float(objective_for(board, projection, name)[0])
        assert scored.top_weighted[i] == pytest.approx(expected, abs=1e-12), name


def test_a_stacked_roster_rises_and_the_team_it_was_taken_from_does_not(client):
    """The grid has to move in the obvious direction, or none of the rest matters."""
    _stack_a_roster(client, "Team 2")

    _, scored = _scored()
    index = scored.teams.index("Team 2")

    assert scored.vs_field[index] > 0.5
    assert scored.matchup[index].sum() > scored.matchup.sum(axis=1).mean()
    # Everyone else is worse off than even money: the best players are gone.
    others = [i for i in range(len(scored.teams)) if i != index]
    assert all(scored.vs_field[i] < 0.5 for i in others)


def test_the_diagonal_is_not_offered_as_a_reading(client):
    """A team against itself is 0.5 by construction. The payload must say `null`."""
    _, scored = _scored()
    assert np.allclose(np.diag(scored.matchup), 0.5, atol=1e-12)

    payload = league_board_payload(*_payload_args())
    for i, row in enumerate(payload["grid"]):
        assert row[i] is None
        assert all(value is not None for j, value in enumerate(row) if j != i)


def _payload_args():
    board = static_board()
    return board, project_rosters(board, Draft(get_draft_log()).state())


# -- the payload ---------------------------------------------------------------

def test_the_payload_states_how_much_of_it_is_projection(client):
    """Mid-draft the grid is mostly stand-ins, and the reader has to be told."""
    payload = league_board_payload(*_payload_args())
    settings = get_settings()

    assert payload["projection"]["real"] == 0
    assert payload["projection"]["imputed"] == settings.total_roster_spots
    assert payload["projection"]["complete"] is False

    _stack_a_roster(client, "Team 3", count=3)
    payload = league_board_payload(*_payload_args())
    assert payload["projection"]["real"] == 3
    row = next(r for r in payload["teams"] if r["name"] == "Team 3")
    assert (row["real"], row["imputed"]) == (3, settings.roster_spots - 3)


def test_ranks_follow_the_field_column(client):
    _stack_a_roster(client, "Team 4", count=6)
    payload = league_board_payload(*_payload_args())

    ordered = sorted(payload["teams"], key=lambda r: r["rank"])
    assert [r["rank"] for r in ordered] == list(range(1, len(ordered) + 1))
    assert ordered[0]["name"] == "Team 4"
    assert all(
        a["vs_field"] >= b["vs_field"] for a, b in zip(ordered, ordered[1:])
    )


def test_only_the_contributing_lineup_is_listed(client):
    """Nine rostered, seven contribute. Listing nine would imply the 8th man is in the
    numbers on this page, and he is not."""
    payload = league_board_payload(*_payload_args())
    contributors = get_settings().contributors
    assert all(len(row["lineup"]) == contributors for row in payload["teams"])
    assert all(
        all(player["imputed"] for player in row["lineup"]) for row in payload["teams"]
    )


# -- the endpoint --------------------------------------------------------------

def test_the_endpoint_serves_the_board(client):
    response = client.get("/api/matchups")
    assert response.status_code == 200

    payload = response.json()
    settings = get_settings()
    assert set(payload) == {"teams", "grid", "categories", "projection"}
    assert len(payload["teams"]) == settings.teams
    assert len(payload["grid"]) == settings.teams
    assert len(payload["categories"]) == len(settings.categories)
    assert sum(row["is_me"] for row in payload["teams"]) == 1


def test_the_endpoint_answers_for_another_seat(client):
    payload = client.get("/api/matchups", params={"team": "Team 7"}).json()
    assert next(r for r in payload["teams"] if r["is_me"])["name"] == "Team 7"


def test_a_league_the_log_no_longer_fits_explains_itself(client):
    """The same failure `_guard` was fixed for on /api/snapshot: a renamed team must
    produce the domain error's own sentence, not an opaque 500."""
    _stack_a_roster(client, "Team 2", count=1)

    # Renaming a team out from under a live draft is a real thing to do by accident in
    # the settings tab. The settings write itself already 400s (it re-derives the
    # snapshot), but the rename has landed by then -- which is precisely the state the
    # read endpoints have to survive.
    names = list(get_settings().team_names)
    names[names.index("Team 2")] = "Renamed"
    client.post("/api/settings", json={"team_names": names})

    response = client.get("/api/matchups")
    assert response.status_code == 400
    assert "Team 2" in response.json()["detail"]
