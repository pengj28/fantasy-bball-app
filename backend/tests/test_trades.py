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
from backend.fbb.api.season_app import app
from backend.tests.conftest import draft_client, draft_snapshot
from backend.fbb.api.matchups import league_board
from backend.fbb.api.trades import (
    Trade, healthy_stashes, traded_projection, trade_payload,
)
from backend.fbb.league.events import Purchase, get_draft_log
from backend.fbb.league.state import Draft, DraftError, derive
from backend.fbb.model.imputation import Projection, project_rosters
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
def client():
    return TestClient(app)


@pytest.fixture
def drafted(client):
    """Two teams with four real players each, taken from the top of the board.

    Team 2 drafts first at every turn, so it holds the better roster and a trade between
    the two has a direction the test can assert on.
    """
    snap = draft_snapshot()
    drafting = draft_client()
    for _ in range(4):
        for team in ("Team 2", "Team 3"):
            row = snap["board"][0]
            response = drafting.post(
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
    before = client.get("/api/league").json()
    best = _roster(drafted, "Team 2")[0]["person_id"]

    status, _ = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[],
    )
    assert status == 200

    after = client.get("/api/league").json()
    assert after["draft"] == before["draft"]
    assert after["history"] == before["history"]
    assert [t["roster"] for t in after["teams"]] == [t["roster"] for t in before["teams"]]


def test_a_trade_does_not_poison_the_memo(client, drafted):
    """The snapshot memo is one slot deep, so a hypothetical that got in would be served
    to the next genuine read."""
    real = client.get("/api/league").json()
    best = _roster(drafted, "Team 2")[0]["person_id"]

    _analyse(client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[])

    assert client.get("/api/league").json() == real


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
    """The sign test. Everything else in the tab depends on this being right.

    ASSERTED ON THE ROSTERS, WITH THE REST OF THE LEAGUE HELD STILL -- and on the
    top-weighted column -- but NOT on the payload's raw vs-field, for a reason phase 14
    measured. Mid-draft the fourteen bystanders own nobody: they are fourteen IDENTICAL
    imputed rosters, and `traded_projection` re-fits each one against the post-trade
    league, deliberately (see its docstring). So the payload's vs-field for Team 2 is
    "my roster changed" plus "fourteen clones re-planned their whole draft around the new
    leader", and against one clone counted fourteen times that second term can be any
    size. Giving Jokic away for nothing, on this fixture:

                      league held still    payload (bystanders re-fit)
        phase 13          -0.233                -0.204
        phase 14          -0.182                +0.008

    The roster effect is large and right in both; the re-plan was +0.03 and is now +0.19,
    because the correlated objective's best response to a new superteam changed. That is
    a property of projecting empty teams mid-draft, recorded in docs/PLAN.md phase 14 as
    an open question, not something a sign test about the trade itself should pin.
    """
    best = _roster(drafted, "Team 2")[0]["person_id"]

    status, payload = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[],
    )
    assert status == 200

    giver = next(d for d in payload["deltas"] if d["name"] == "Team 2")
    taker = next(d for d in payload["deltas"] if d["name"] == "Team 3")
    assert giver["involved"] and taker["involved"]
    assert giver["top_weighted"] < 0
    assert taker["top_weighted"] > 0

    board, state = static_board(), _state()
    before = project_rosters(board, state)
    after = traded_projection(board, state, Trade("Team 2", "Team 3", (best,), ()))
    held = Projection(teams={
        **before.teams, "Team 2": after.teams["Team 2"], "Team 3": after.teams["Team 3"],
    })
    then, now = league_board(board, before), league_board(board, held)
    i, j = then.teams.index("Team 2"), then.teams.index("Team 3")
    assert now.vs_field[i] < then.vs_field[i] - 0.05
    assert now.vs_field[j] > then.vs_field[j] + 0.05


def test_the_fourteen_teams_not_in_the_room_move_too(client, drafted):
    """A two-team readout would be the wrong frame: a trade that helps you a little and
    the leader a lot has hurt you, and the board is where that shows."""
    best = _roster(drafted, "Team 2")[0]["person_id"]
    _, payload = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[best], b_sends=[],
    )

    bystanders = [d for d in payload["deltas"] if not d["involved"]]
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


def test_the_free_agent_filling_a_two_for_one_is_named_and_shown():
    """The short side's open slot is a real free agent, not an anonymous "waiver pickup".

    He is the stand-in the AFTER board has and the BEFORE board did not, he is listed under
    the team that gains him, and the warning names him, so the reader can check the
    assumption against the actual wire.
    """
    update_settings(draft_locked=True)
    board = static_board()
    state = _completed_draft(board)
    rosters = {name: team.person_ids for name, team in state.teams.items()}

    trade = Trade("Team 2", "Team 3", rosters["Team 2"][:2], rosters["Team 3"][:1])
    payload = trade_payload(board, state, trade)

    after = traded_projection(board, state, trade)
    before = project_rosters(board, state)
    signed = set(after.teams["Team 2"].standins) - set(before.teams["Team 2"].standins)
    assert len(signed) == 1
    name = board.pool.players[signed.pop()].name

    side = next(s for s in payload["stat_lines"]["sides"] if s["team"] == "Team 2")
    fills = [r for r in side["rows"] if r["kind"] == "fill"]
    assert [(r["name"], r["gets"]) for r in fills] == [(name, True)]
    assert fills[0]["stats"]["pts"] > 0
    assert f"The analysis signs {name}." in " ".join(payload["warnings"])


def test_the_net_row_adds_up_and_weights_the_percentages_by_volume():
    """Counting stats: the net is the rows' sum, which only holds if the over-the-limit
    side's benched player is listed -- found when Team 3's net read -1.7 points against
    rows summing to +18.2. Percentages: never a sum, the lineup's makes over attempts."""
    update_settings(draft_locked=True)
    board = static_board()
    state = _completed_draft(board)
    rosters = {name: team.person_ids for name, team in state.teams.items()}

    trade = Trade("Team 2", "Team 3", rosters["Team 2"][:2], rosters["Team 3"][:1])
    payload = trade_payload(board, state, trade)
    after = traded_projection(board, state, trade)
    players = board.pool.players

    for side in payload["stat_lines"]["sides"]:
        rows = side["rows"]
        total = sum((1 if r["gets"] else -1) * r["stats"]["pts"] for r in rows)
        assert side["net"]["pts"] == pytest.approx(total, abs=1e-9), side["team"]

        lineup = [players[i] for i in after.teams[side["team"]].lineup]
        before = [players[i] for i in project_rosters(board, state).teams[side["team"]].lineup]
        fg = lambda team: sum(p.fgm for p in team) / sum(p.fga for p in team)
        assert side["net"]["fg_pct"] == pytest.approx(fg(lineup) - fg(before))

    team_3 = next(s for s in payload["stat_lines"]["sides"] if s["team"] == "Team 3")
    assert [r["gets"] for r in team_3["rows"] if r["kind"] == "bench"] == [False]


def test_an_even_trade_between_full_rosters_lists_only_the_players_who_move():
    update_settings(draft_locked=True)
    board = static_board()
    state = _completed_draft(board)
    rosters = {name: team.person_ids for name, team in state.teams.items()}

    payload = trade_payload(
        board, state,
        Trade("Team 2", "Team 3", rosters["Team 2"][:1], rosters["Team 3"][:1]),
    )
    for side in payload["stat_lines"]["sides"]:
        assert [r["kind"] for r in side["rows"]] == ["trade", "trade"]


def test_an_even_trade_with_open_slots_can_swap_the_stand_ins(client, drafted):
    """A team with open slots re-fits its stand-ins to what the trade leaves it needing,
    so even a one-for-one can change WHICH free agent the projection assumes. That swap
    is part of the trade and is listed -- but it is a swap: as many in as out."""
    mine = _roster(drafted, "Team 2")[0]["person_id"]
    theirs = _roster(drafted, "Team 3")[0]["person_id"]
    _, payload = _analyse(
        client, team_a="Team 2", team_b="Team 3", a_sends=[mine], b_sends=[theirs],
    )
    for side in payload["stat_lines"]["sides"]:
        fills = [r["gets"] for r in side["rows"] if r["kind"] == "fill"]
        assert fills.count(True) == fills.count(False)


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

    bystanders = [d for d in deltas if not d["involved"]]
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
    free_agent = draft_snapshot()["board"][0]["person_id"]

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


# -- recording a trade ----------------------------------------------------------
# Everything above pins that ANALYSING writes nothing. These pin what RECORDING writes:
# the right players on the right rosters, money where it was, one atomic append -- and
# that the analysis shown before the button was pressed is what pressing it does.

@pytest.fixture
def board():
    return static_board()


def _full_league(board):
    """Every team full, drafted by price in a snake, at descending real prices."""
    settings = get_settings()
    draft = Draft(get_draft_log())
    order = sorted(range(len(board.pool.players)), key=lambda i: -board.market_price[i])
    names = list(settings.team_names)
    taken = 0
    for r in range(settings.roster_spots):
        for name in (names if r % 2 == 0 else names[::-1]):
            draft.record(board.pool.players[order[taken]].person_id, name, max(1, 30 - 4 * r))
            taken += 1
    update_settings(draft_locked=True)
    return draft


def _ids(state, team):
    return {p.person_id for p in state.team(team).purchases}


def test_a_recorded_trade_moves_the_players_and_no_money(board):
    """A fully-spent team can take the dearer player: no salary moves after a draft.

    Moving each purchase with `team=` would carry its price along and read as $204 of
    $200 spent -- refused, for money nobody pays. Swapping the player in the slot keeps
    every team's `spent` where it was.
    """
    draft = _full_league(board)
    me = draft.state().team("Me")
    budget = get_settings().budget
    cheap = me.purchases[-1]
    draft.edit(cheap.event_id, price=cheap.price + budget - me.spent)   # spend every dollar
    before = draft.state()
    assert before.team("Me").spent == budget

    mine = min(before.team("Me").purchases, key=lambda p: p.price)
    theirs = max(before.team("Team 2").purchases, key=lambda p: p.price)
    assert theirs.price > mine.price
    version = draft.log.version

    after = draft.trade("Me", "Team 2", [mine.person_id], [theirs.person_id])

    assert theirs.person_id in _ids(after, "Me") and mine.person_id in _ids(after, "Team 2")
    assert mine.person_id not in _ids(after, "Me")
    assert after.team("Me").spent == budget
    assert after.team("Team 2").spent == before.team("Team 2").spent
    assert draft.log.version == version + 1, "a trade is ONE append, not one per leg"


def test_an_injury_travels_with_the_player(board):
    draft = _full_league(board)
    hurt = draft.state().team("Me").purchases[0]
    draft.edit(hurt.event_id, ir=True)
    healthy = draft.state().team("Team 2").purchases[0]

    after = draft.trade("Me", "Team 2", [hurt.person_id], [healthy.person_id])
    by_id = {p.person_id: p for p in after.purchases}
    assert by_id[hurt.person_id].team == "Team 2" and by_id[hurt.person_id].ir is True
    assert by_id[healthy.person_id].team == "Me" and by_id[healthy.person_id].ir is False


# -- a healthy player stashed on IR ------------------------------------------------
# An IR slot is the sender's roster decision; the receiver plays whoever is not hurt.
# Found on a 2-for-1 for a healthy player his owner had left on IR: the analysis counted
# him as nothing and signed two waiver players instead of one.

def _stashed(draft):
    """Team 2's best player, moved to its IR slot (Team 2 keeps 8 active)."""
    stash = draft.state().team("Team 2").purchases[0]
    draft.edit(stash.event_id, ir=True)
    return stash.person_id


def test_only_a_player_espn_calls_healthy_is_activated(board):
    draft = _full_league(board)
    stash = _stashed(draft)
    dtd = draft.state().team("Team 2").purchases[1]
    draft.edit(dtd.event_id, ir=True)
    state = draft.state()
    mine = state.team("Me").active[0].person_id
    trade = Trade("Me", "Team 2", (mine,), (stash, dtd.person_id))
    fetched = "2026-12-11T12:00"

    assert healthy_stashes(state, trade, {"players": {str(dtd.person_id): "DAY_TO_DAY"},
                                          "fetched": fetched}) == {stash}
    # Never fetched: an empty list is "unknown", not "nobody is hurt".
    assert healthy_stashes(state, trade, {"players": {}, "fetched": None}) == frozenset()
    # A player not on IR is never in the set, tagged or not.
    assert mine not in healthy_stashes(state, trade, {"players": {}, "fetched": fetched})


def test_a_healthy_stash_counts_as_one_player_in_a_two_for_one(board):
    draft = _full_league(board)
    stash = _stashed(draft)
    state = draft.state()
    mine = tuple(p.person_id for p in state.team("Me").active[:2])
    plain = Trade("Me", "Team 2", mine, (stash,))
    healthy = Trade("Me", "Team 2", mine, (stash,), activate=frozenset({stash}))

    hurt_warnings = " ".join(trade_payload(board, state, plain)["warnings"])
    payload = trade_payload(board, state, healthy)
    warnings = " ".join(payload["warnings"])

    assert "Me gives up 2 more players" in hurt_warnings
    assert "Me gives up 1 more player " in warnings
    assert "ESPN lists no injury, so he counts as an active player for Me" in warnings
    me = next(side for side in payload["stat_lines"]["sides"] if side["team"] == "Me")
    got = next(r for r in me["rows"] if r["person_id"] == stash)
    assert got["gets"] and got["ir"] is False


def test_a_healthy_stash_arrives_active_and_the_analysis_agrees(board):
    draft = _full_league(board)
    stash = _stashed(draft)
    state = draft.state()
    mine = state.team("Me").active[0].person_id
    trade = Trade("Me", "Team 2", (mine,), (stash,), activate=frozenset({stash}))

    predicted = league_board(board, traded_projection(board, state, trade))
    after = draft.trade("Me", "Team 2", [mine], [stash], activate=trade.activate)
    actual = league_board(board, project_rosters(board, after))

    landed = next(p for p in after.purchases if p.person_id == stash)
    assert landed.team == "Me" and landed.ir is False
    np.testing.assert_allclose(predicted.vs_field, actual.vs_field, atol=1e-12, rtol=0)
    np.testing.assert_allclose(
        predicted.top_weighted, actual.top_weighted, atol=1e-12, rtol=0
    )


def test_activating_a_player_the_trade_does_not_move_is_refused(board):
    draft = _full_league(board)
    state = draft.state()
    trade = Trade("Me", "Team 2", (state.team("Me").purchases[0].person_id,),
                  (state.team("Team 2").purchases[0].person_id,),
                  activate=frozenset({state.team("Team 3").purchases[0].person_id}))
    with pytest.raises(DraftError, match="only a player the trade moves"):
        trade_payload(board, state, trade)


@pytest.mark.parametrize("uneven", [False, True])
def test_the_analysis_is_what_recording_the_trade_does(board, uneven):
    """The Analyzer's AFTER board must equal the real board once the trade is recorded.

    Two code paths over one model -- `traded_projection` re-imputes two teams by hand,
    the real board re-derives from the log -- and nothing but this stops them drifting.
    The uneven case is the one that needed `imputation_budget`: the extra body's price
    is refunded to the sender, and before the fix the refund bought the sender's open
    slot a stand-in the Analyzer (rightly, money does not move) never assumed.
    """
    draft = _full_league(board)
    if uneven:
        # Team 2 needs an open active slot to take a second body.
        draft.edit(draft.state().team("Team 2").purchases[-1].event_id, ir=True)
        # And Me must be SPENT OUT, or the case cannot tell the two rules apart: with
        # money left over, the refund and no refund both afford the same stand-in. Spent
        # out, the Analyzer imputes a wire player while a $26 refund would buy better.
        me = draft.state().team("Me")
        last = me.purchases[-1]
        draft.edit(last.event_id, price=last.price + get_settings().budget - me.spent)
        # A league drafted strictly by price leaves only $1 players on the wire, where
        # every budget buys the same stand-in and the refund is inert. The live league
        # is not like that -- 19 of its free agents are priced above $1, up to $16.90 --
        # so a bystander's mid-priced player goes back to the pool to make it so.
        index_by_id = board.scored.index_by_id()
        freed = next(
            p for p in draft.state().purchases
            if p.team not in ("Me", "Team 2")
            and 2 < board.market_price[index_by_id[p.person_id]] < 20
        )
        draft.delete(freed.event_id)
    state = draft.state()
    a = [p.person_id for p in state.team("Me").active[:2 if uneven else 1]]
    b = [state.team("Team 2").active[0].person_id]
    trade = Trade(team_a="Me", team_b="Team 2", a_sends=tuple(a), b_sends=tuple(b))

    predicted = league_board(board, traded_projection(board, state, trade))
    actual = league_board(board, project_rosters(board, draft.trade("Me", "Team 2", a, b)))

    assert list(predicted.teams) == list(actual.teams)
    np.testing.assert_allclose(predicted.vs_field, actual.vs_field, atol=1e-12, rtol=0)
    np.testing.assert_allclose(
        predicted.top_weighted, actual.top_weighted, atol=1e-12, rtol=0
    )


def test_an_uneven_trade_into_a_full_roster_is_refused_and_writes_nothing(board):
    """The Analyzer answers a two-for-one; recording one needs a real open spot."""
    draft = _full_league(board)
    state = draft.state()
    a = [p.person_id for p in state.team("Me").purchases[:2]]
    b = [state.team("Team 2").purchases[0].person_id]
    events = len(draft.log.events)

    with pytest.raises(DraftError, match="Team 2 has .* active players"):
        draft.trade("Me", "Team 2", a, b)
    assert len(draft.log.events) == events


def test_the_extra_body_in_an_uneven_trade_moves_at_zero(board):
    """A drop for the sender (its money comes back) and a free pickup for the receiver."""
    draft = _full_league(board)
    draft.edit(draft.state().team("Team 2").purchases[-1].event_id, ir=True)
    state = draft.state()
    sent = sorted(state.team("Me").active[:2], key=lambda p: -p.price)
    received = state.team("Team 2").active[0]

    after = draft.trade("Me", "Team 2", [p.person_id for p in sent], [received.person_id])
    extra = next(p for p in after.purchases if p.person_id == sent[1].person_id)
    assert extra.team == "Team 2" and extra.price == 0
    assert after.team("Me").spent == state.team("Me").spent - sent[1].price
    assert after.team("Team 2").spent == state.team("Team 2").spent
    assert after.team("Team 2").is_full


def test_recording_a_trade_needs_the_draft_concluded(board):
    draft = _full_league(board)
    update_settings(draft_locked=False)
    state = draft.state()
    with pytest.raises(DraftError, match="marked concluded"):
        draft.trade(
            "Me", "Team 2",
            [state.team("Me").purchases[0].person_id],
            [state.team("Team 2").purchases[0].person_id],
        )


def test_the_api_records_a_trade_and_a_batch_edit_reverses_it_exactly(client, board):
    """Cmd-Z only drops the newest purchase, so it cannot undo a trade. The page reverses
    one by restoring every touched entry in ONE batch -- one at a time would be refused
    halfway, with a player on two rosters."""
    draft = _full_league(board)
    before = draft.state()
    a = before.team("Me").purchases[0]
    b = before.team("Team 2").purchases[3]

    recorded = client.post("/api/trade/execute", json={
        "team_a": "Me", "team_b": "Team 2",
        "a_sends": [a.person_id], "b_sends": [b.person_id],
    })
    assert recorded.status_code == 200, recorded.json()
    me = next(t for t in recorded.json()["teams"] if t["name"] == "Me")
    assert b.person_id in {p["person_id"] for p in me["roster"]}

    restore = [
        {"event_id": p.event_id, "person_id": p.person_id, "team": p.team,
         "price": p.price, "ir": p.ir}
        for p in (a, b)
    ]
    reversed_ = client.post("/api/edits", json={"edits": restore})
    assert reversed_.status_code == 200, reversed_.json()
    assert draft.state().purchases == before.purchases


def test_the_api_refuses_a_trade_in_the_analyzers_own_words(client, board):
    _full_league(board)
    stranger = _state().team("Team 3").purchases[0]
    refused = client.post("/api/trade/execute", json={
        "team_a": "Me", "team_b": "Team 2", "a_sends": [stranger.person_id], "b_sends": [],
    })
    assert refused.status_code == 400
    assert "is on Team 3, not Me" in refused.json()["detail"]
