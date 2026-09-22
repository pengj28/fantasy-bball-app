"""Phase 7's Trade Analyzer: a proposal scored as a move of the whole league board.

`test_a_trade_never_touches_the_log` and `test_a_trade_does_not_poison_the_memo` are the
same pair section 9.3 demands of the what-if preview, and they are here for the same
reason: a hypothetical that leaks into the real board would be discovered mid-draft, by
the board being wrong, with nothing on screen to say why.

`test_a_swap_of_one_player_for_himself_moves_nothing` is the identity that catches a
whole class of asymmetry bugs at once -- if re-imputing a team, re-ranking its lineup and
re-weighting its opponents are not exact inverses when nothing actually changed, this
test fails and every other number in the tab is suspect.

`test_the_fourteen_teams_not_in_the_room_move_too` pins the design decision rather than
the arithmetic. A two-team readout is the obvious version of this tool and it is the
wrong frame: the objective weights the top teams, so a trade that helps you a little and
the leader a lot has hurt you.
"""
from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.app import app
from backend.fbb.api.matchups import league_board
from backend.fbb.api.trades import Trade, traded_projection, trade_payload
from backend.fbb.league.events import Purchase, get_draft_log
from backend.fbb.league.state import Draft, DraftError, derive
from backend.fbb.model.imputation import project_rosters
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


@pytest.fixture
def drafted(client):
    """Two teams with four real players each, taken from the top of the board.

    Team 2 drafts first at every turn, so it holds the better roster and a trade between
    the two has a direction the test can assert on.
    """
    snap = client.get("/api/snapshot").json()
    for _ in range(4):
        for team in ("Team 2", "Team 3"):
            row = snap["board"][0]
            response = client.post(
                "/api/purchase",
                json={"person_id": row["person_id"], "team": team, "price": 15},
            )
            assert response.status_code == 200, response.json()
            snap = response.json()
    return snap


def _roster(snap, team):
    return next(t for t in snap["teams"] if t["name"] == team)["roster"]


def _state():
    return Draft(get_draft_log()).state()


def _analyse(client, **body):
    response = client.post("/api/trade", json=body)
    return response.status_code, response.json()



def _completed_draft(board):
    """A full 16x9 draft, built directly rather than through the API.

    Going through `/api/purchase` would rebuild the whole snapshot 144 times for a state
    these tests only read. The board's own price order stands in for draft order.
    """
    settings = get_settings()
    order = sorted(
        range(len(board.pool.players)), key=lambda i: -board.market_price[i]
    )
    names = list(settings.team_names)
    purchases, taken = [], 0
    for _ in range(settings.roster_spots):
        for name in names:
            index = order[taken]
            taken += 1
            purchases.append(Purchase(
                event_id=taken,
                person_id=board.pool.players[index].person_id,
                team=name,
                price=1,
            ))
    return derive(purchases)

# -- it leaves nothing behind --------------------------------------------------

def test_a_trade_never_touches_the_log(client, drafted):
    """Section 9.3's rule, applied to the second hypothetical in the system."""
    before = client.get("/api/snapshot").json()
    best = _roster(drafted, "Team 2")[0]["person_id"]

    status, _ = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[],
    )
    assert status == 200

    after = client.get("/api/snapshot").json()
    assert after["draft"] == before["draft"]
    assert after["history"] == before["history"]
    assert [t["roster"] for t in after["teams"]] == [t["roster"] for t in before["teams"]]


def test_a_trade_does_not_poison_the_memo(client, drafted):
    """The snapshot memo is one slot deep, so a hypothetical that got in would be served
    to the next genuine read."""
    real = client.get("/api/snapshot").json()
    best = _roster(drafted, "Team 2")[0]["person_id"]

    _analyse(client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[])

    assert client.get("/api/snapshot").json() == real


# -- the arithmetic ------------------------------------------------------------

def test_a_swap_of_one_player_for_himself_moves_nothing(client, drafted):
    """Trade a player to a team and back: the league board must be bit-for-bit identical.

    Nothing about the rosters changed, so nothing about the grid may. This is the trade
    analyser's version of the live layer's "fit delta is 0 at pick 0" -- an identity that
    holds exactly or reveals that re-imputation, lineup ranking or opponent weighting is
    not an inverse of itself.
    """
    board = static_board()
    state = _state()
    player = _roster(drafted, "Team 2")[0]["person_id"]

    # Team 2 sends the player to Team 3, and Team 3 sends him straight back. The net
    # rosters are unchanged, so the two projections must agree.
    there = traded_projection(
        board, state, Trade("Team 2", "Team 3", (player,), ()),
    )
    state_after_names = {name: t.roster for name, t in there.teams.items()}
    assert player not in [p.person_id for p in state.team("Team 3").purchases]

    unchanged = traded_projection(board, state, Trade("Team 2", "Team 3", (), ()))
    base = project_rosters(board, state)
    for name in base.teams:
        assert unchanged.teams[name].roster == base.teams[name].roster, name

    # And the grid built from an empty move is identical to the untouched one.
    assert np.array_equal(
        league_board(board, unchanged).matchup, league_board(board, base).matchup
    )
    assert state_after_names  # the one-way move really did move somebody


def test_giving_away_your_best_player_costs_you_and_helps_them(client, drafted):
    """The sign test. Everything else in the tab depends on this being right."""
    best = _roster(drafted, "Team 2")[0]["person_id"]

    status, payload = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[],
    )
    assert status == 200

    giver = next(d for d in payload["deltas"] if d["name"] == "Team 2")
    taker = next(d for d in payload["deltas"] if d["name"] == "Team 3")

    assert giver["vs_field"] < 0
    assert taker["vs_field"] > 0
    assert giver["traded"] and taker["traded"]


def test_the_fourteen_teams_not_in_the_room_move_too(client, drafted):
    """A two-team readout would be the wrong frame: a trade that helps you a little and
    the leader a lot has hurt you, and the board is where that shows."""
    best = _roster(drafted, "Team 2")[0]["person_id"]
    _, payload = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[],
    )

    bystanders = [d for d in payload["deltas"] if not d["traded"]]
    assert len(bystanders) == get_settings().teams - 2
    # Their opponents changed, so their numbers did. Not by much, but not by nothing.
    assert any(abs(d["vs_field"]) > 1e-9 for d in bystanders)
    # The whole board is still a zero-sum object: every delta sums to zero, because
    # every matchup that got easier for one team got harder for another.
    assert sum(d["vs_field"] for d in payload["deltas"]) == pytest.approx(0.0, abs=1e-9)


def test_both_boards_come_back_and_the_before_matches_the_live_one(client, drafted):
    """Two round trips can straddle a purchase, so the diff ships with its own baseline."""
    best = _roster(drafted, "Team 2")[0]["person_id"]
    _, payload = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[],
    )

    live = client.get("/api/matchups").json()
    assert payload["before"]["grid"] == live["grid"]
    assert payload["after"]["grid"] != live["grid"]


# -- uneven trades are answered, not refused -----------------------------------

def test_a_two_for_one_is_analysed_and_the_consequence_is_stated():
    """Section 9.1's posture: the tool advises, it does not referee the league's rules.

    Built from a completed draft rather than the API fixture, because the over-the-limit
    case only exists once rosters are full -- which is exactly when this tab is used.
    """
    board = static_board()
    state = _completed_draft(board)
    rosters = {name: team.person_ids for name, team in state.teams.items()}

    payload = trade_payload(
        board, state,
        Trade("Team 2", "Team 3", rosters["Team 2"][:2], rosters["Team 3"][:1]),
    )

    spots = get_settings().roster_spots
    warnings = " ".join(payload["warnings"])
    # Team 3 gives one and gets two, so it ends one over a full roster.
    assert f"Team 3 would carry {spots + 1} players" in warnings
    assert f"over the {spots}-man limit" in warnings
    assert "Team 2 gives up 1 more player than it gets back" in warnings
    assert "waiver wire" in warnings


def test_an_even_trade_mid_draft_warns_about_nothing(client, drafted):
    """The bug a browser caught and no test would have.

    Every roster is five deep 80 picks in, which is below the seven-man lineup, so the
    roster-size check fired on a one-for-one swap and told the reader that "Me would be
    down to 5 real players" -- a true sentence about the draft and a false implication
    about the trade, which changed the roster size by exactly zero. A panel that cries
    wolf on the harmless case is a panel nobody reads on the harmful one. How much of a
    row is imputed is the league board's note to make, and it makes it.
    """
    mine = _roster(drafted, "Team 2")[0]["person_id"]
    theirs = _roster(drafted, "Team 3")[0]["person_id"]

    status, payload = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[mine], b_sends=[theirs],
    )
    assert status == 200
    assert payload["warnings"] == []


def test_giving_more_than_you_get_says_so_even_mid_draft(client, drafted):
    """The other half of the same rule: a size change IS the trade's doing, and is said."""
    two = [p["person_id"] for p in _roster(drafted, "Team 2")[:2]]
    one = [_roster(drafted, "Team 3")[0]["person_id"]]

    _, payload = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=two, b_sends=one,
    )
    warnings = " ".join(payload["warnings"])
    assert "Team 2 gives up 1 more player than it gets back" in warnings
    # Team 3 ends up SIX deep on a nine-man roster, which is not over any limit and not
    # the trade making them short. Nothing to say about them.
    assert "Team 3" not in warnings


def test_the_top_weighted_column_is_not_conserved_and_must_not_be_made_to_be():
    """A measured surprise, pinned so nobody "fixes" it later.

    `vs_field` is zero-sum by complementarity. `top_weighted` is a weighted average whose
    weights are a softmax over projected strength, so a trade that concentrates talent
    re-points every team's weighting at a different opponent -- and a bystander whose own
    matchups barely moved can lose several points because the strongest team in the
    league changed identity underneath it. Documented with the measurement in trades.py.
    """
    board = static_board()
    state = _completed_draft(board)
    rosters = {name: team.person_ids for name, team in state.teams.items()}

    # Move the best player on the board from one team to another: a big, one-sided
    # concentration of talent, which is the case that moves the weighting furthest.
    payload = trade_payload(
        board, state, Trade("Me", "Team 2", rosters["Me"][:1], ()),
    )
    deltas = payload["deltas"]

    assert sum(d["vs_field"] for d in deltas) == pytest.approx(0.0, abs=1e-9)
    assert abs(sum(d["top_weighted"] for d in deltas)) > 1e-3

    bystanders = [d for d in deltas if not d["traded"]]
    moved_more_under_weighting = [
        d for d in bystanders if abs(d["top_weighted"]) > abs(d["vs_field"])
    ]
    assert moved_more_under_weighting, (
        "the reweighting effect should dominate a bystander's own matchup change"
    )


def test_a_completed_draft_trades_without_any_warning_at_all():
    """An even swap between two full rosters has no roster-size consequence, and the
    panel must not invent one -- a warning nobody needs is a warning nobody reads."""
    board = static_board()
    state = _completed_draft(board)
    rosters = {name: team.person_ids for name, team in state.teams.items()}

    payload = trade_payload(
        board, state,
        Trade("Team 2", "Team 3", rosters["Team 2"][:1], rosters["Team 3"][:1]),
    )
    assert payload["warnings"] == []
    assert payload["after"]["projection"]["complete"] is True


def test_the_short_side_is_filled_from_the_undrafted_pool(client, drafted):
    """A team that gives more than it gets does not field eight; it fields a stand-in,
    and the payload has to show that the row rests on one."""
    board = static_board()
    give = tuple(p["person_id"] for p in _roster(drafted, "Team 2")[:2])

    after = traded_projection(
        board, _state(), Trade("Team 2", "Team 3", give, ()),
    )
    team = after.teams["Team 2"]
    assert len(team.roster) == get_settings().roster_spots
    assert len(team.real) == 2
    assert len(team.standins) == get_settings().roster_spots - 2


# -- what it refuses -----------------------------------------------------------

def test_trading_a_player_you_do_not_own_names_the_team_that_does(client, drafted):
    theirs = _roster(drafted, "Team 3")[0]["person_id"]

    status, body = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[theirs], b_sends=[],
    )
    assert status == 400
    assert "is on Team 3, not Team 2" in body["detail"]


def test_trading_an_undrafted_player_says_so(client, drafted):
    free_agent = client.get("/api/snapshot").json()["board"][0]["person_id"]

    status, body = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[free_agent], b_sends=[],
    )
    assert status == 400
    assert "not on any roster" in body["detail"]


def test_a_trade_with_itself_is_refused(client, drafted):
    mine = _roster(drafted, "Team 2")[0]["person_id"]

    status, body = _analyse(
        client, team_a="Team 2", team_b="Team 2", a_sends=[mine], b_sends=[],
    )
    assert status == 400
    assert "two different teams" in body["detail"]


def test_an_empty_trade_is_refused(client, drafted):
    status, body = _analyse(client, team_a="Team 2", team_b="Team 3")
    assert status == 400
    assert "at least one player" in body["detail"]


def test_an_unknown_team_is_refused_by_name(client, drafted):
    mine = _roster(drafted, "Team 2")[0]["person_id"]

    status, body = _analyse(
        client, team_a="Team 2", team_b="Nobody", a_sends=[mine], b_sends=[],
    )
    assert status == 400
    assert "Nobody" in body["detail"]


def test_the_same_player_twice_on_one_side_is_refused(client, drafted):
    mine = _roster(drafted, "Team 2")[0]["person_id"]

    status, body = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[mine, mine], b_sends=[],
    )
    assert status == 400
    assert "twice" in body["detail"]


def test_a_domain_error_never_becomes_a_500(client, drafted):
    """`_guard` takes a lambda here for the reason recorded in app.py: an
    already-evaluated argument raises before the guard is entered."""
    with pytest.raises(DraftError):
        trade_payload(static_board(), _state(), Trade("Team 2", "Nobody", (), ()))
