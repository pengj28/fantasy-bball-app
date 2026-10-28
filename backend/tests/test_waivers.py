"""The Waiver Wire, and the draft-concluded latch that gives it a reason to exist.

Two tests carry this module and they are the two ways this page lies without looking
wrong.

`test_the_base_matches_the_league_boards_own_number` is the important one. This is a
display module computing a win probability by a DIFFERENT route from the one the League
board uses -- its own Phi grid over its own candidate stack -- and two plausible-looking
percentages are indistinguishable on screen. Pinning the unchanged base against
`league_board`'s `vs_field` to floating point means the tab either agrees with the League
board about how good your team is right now or the suite goes red. It is the same
discipline `test_matchups.py` applies to `objective_for`.

`test_a_pickup_that_cannot_crack_the_lineup_is_exactly_zero` pins the claim the whole
page's default filter rests on. At the live shape most free agents score exactly 0, and
"exactly" has to be exact: a 5.6e-17 would make the filter's own predicate flaky and put
a row that adds nothing above one that does.
"""
from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.season_app import app
from backend.fbb.api.matchups import league_board
from backend.fbb.api.waivers import waiver_payload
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
def client():
    return TestClient(app)


@pytest.fixture
def board():
    return static_board()


def _state():
    return Draft(get_draft_log()).state()


def _fill(team: str, count: int, price: int = 20, skip: int = 0) -> None:
    """Buy `count` real players for one team, cheaply, from the top of the pool."""
    draft = Draft(get_draft_log())
    rows = static_board().rows()
    taken = set(_state().drafted_ids)
    bought = 0
    for row in rows[skip:]:
        if bought == count:
            break
        if row["person_id"] in taken:
            continue
        draft.record(row["person_id"], team, price)
        bought += 1


# -- the checkpoint ------------------------------------------------------------

def test_the_base_matches_the_league_boards_own_number(board):
    """Two routes to "how good is my team right now" must agree to floating point.

    The League board averages a row of its all-pairs grid; this page averages the row-0
    slice of its own candidate stack. They are different code paths over the same model
    and nothing but a test stops them drifting.
    """
    _fill("Me", get_settings().roster_spots)
    state = _state()
    projection = project_rosters(board, state)

    payload = waiver_payload(board, state, team="Me", projection=projection)
    scored = league_board(board, projection)
    mine = scored.teams.index("Me")

    assert payload["base"]["win"] == pytest.approx(
        float(scored.vs_field[mine]), abs=1e-12
    )
    assert payload["base"]["objective"] == pytest.approx(
        float(scored.top_weighted[mine]), abs=1e-12
    )


def test_a_pickup_that_cannot_crack_the_lineup_is_exactly_zero(board):
    """Exactly, not approximately -- the open-slot filter rests on it.

    Row 0 travels the identical code path as every candidate for this reason; computing
    the base separately accumulates in a different order and lands on 5.6e-17 instead of
    0. `marginal.py` documents the same trap.

    OPEN SLOT ON PURPOSE. A full roster is scored as a forced swap for a named drop, so a
    worse free agent reads NEGATIVE there, not zero; the exact zero only exists where
    signing him would displace nobody -- a free agent below the stand-in.
    """
    _fill("Me", get_settings().roster_spots)
    draft = Draft(get_draft_log())
    state = draft.edit(draft.state().team("Me").purchases[0].event_id, ir=True)
    payload = waiver_payload(board, state, team="Me")

    benched = [r for r in payload["rows"] if r["value_note"] == "no_lineup_gain"]
    assert benched, "expected some free agents below the stand-in"
    for row in benched:
        assert row["win_delta"] == 0.0
        assert row["objective_delta"] == 0.0
        assert all(v == 0.0 for v in row["categories"])


# -- what the page claims ------------------------------------------------------

def test_the_deltas_are_measured_against_the_displaced_player(board):
    """A pickup is worth what he adds OVER somebody, which is why he can be negative.

    If this page measured against an empty slot every free agent would score positive,
    which is landmine 2 from `imputation.py` wearing a different hat.

    MID-POOL ON PURPOSE. `_fill` takes from the top by default, and a roster of the seven
    best players in the league genuinely cannot be improved from the wire -- every delta
    comes back 0 or negative and the test would fail on a correct answer. Skipping sixty
    leaves real talent unowned, which is the state a waiver page is actually read in.
    """
    _fill("Me", get_settings().roster_spots, skip=60)
    payload = waiver_payload(board, _state(), team="Me")
    deltas = [r["win_delta"] for r in payload["rows"]]

    assert max(deltas) > 0, "nobody on the wire improves a roster of mid-pool players"
    assert min(deltas) < 0, "every free agent scored non-negative -- measured against 0?"


def test_an_ir_move_opens_a_slot_and_the_page_says_what_it_compares_against(board):
    """IRing somebody leaves an open slot, and the stand-in filling it is the baseline.

    The stand-in himself therefore reads `already_there`: the projection already assumed
    you pick him up, so signing him changes nothing. That zero means "already counted",
    not "worthless", and the two must stay distinguishable.
    """
    _fill("Me", get_settings().roster_spots)
    draft = Draft(get_draft_log())
    victim = max(draft.state().team("Me").purchases, key=lambda p: p.price)
    state = draft.edit(victim.event_id, ir=True)

    payload = waiver_payload(board, state, team="Me")
    assert payload["base"]["imputed"] == 1

    assumed = [r for r in payload["rows"] if r["value_note"] == "already_there"]
    assert len(assumed) == 1, "exactly the stand-in should be flagged as assumed"
    assert assumed[0]["win_delta"] == 0.0


def test_an_ir_player_is_not_offered_on_the_waiver_wire(board):
    """He is still owned. Being unavailable to his own team is the point of IR."""
    _fill("Me", get_settings().roster_spots)
    draft = Draft(get_draft_log())
    victim = draft.state().team("Me").purchases[0]
    state = draft.edit(victim.event_id, ir=True)

    payload = waiver_payload(board, state, team="Me")
    assert victim.person_id not in {r["person_id"] for r in payload["rows"]}


def test_the_wire_is_answered_for_the_team_that_asks(board):
    """The same free agent is worth different amounts to two different rosters, which is
    the entire reason this page takes a team at all."""
    _fill("Me", get_settings().roster_spots)
    _fill("Team 2", get_settings().roster_spots, skip=40)

    mine = waiver_payload(board, _state(), team="Me")["rows"]
    theirs = waiver_payload(board, _state(), team="Team 2")["rows"]
    by_id = {r["person_id"]: r["win_delta"] for r in theirs}

    assert any(
        r["win_delta"] != by_id[r["person_id"]] for r in mine if r["person_id"] in by_id
    ), "two different rosters valued every free agent identically"


# -- the named drop on a full roster ---------------------------------------------

def _full_league() -> None:
    """Every team full, so no opponent's stand-in can move when one roster changes and a
    realized delta is exactly the one counterfactual being tested."""
    spots = get_settings().roster_spots
    for n, name in enumerate(get_settings().team_names):
        _fill(name, spots, price=1, skip=60 if name == "Me" else 100 + 10 * n)


def test_a_full_roster_names_the_drop_and_it_allows_the_best_swap(board):
    """The suggestion is the drop whose best swap is best, and the page says who it is.

    Pinned against the alternatives the payload itself lists, so the suggestion cannot
    quietly drift back to "lowest baseline value" -- the rule it replaced, which ignores
    which categories YOUR roster can spare.
    """
    _fill("Me", get_settings().roster_spots, skip=60)
    payload = waiver_payload(board, _state(), team="Me")

    drop = payload["drop"]
    roster_ids = {p.person_id for p in _state().team("Me").active}
    assert drop["person_id"] in roster_ids and drop["suggested"]
    assert payload["suggested_drop"] == drop["person_id"]
    assert len(payload["drops"]) == len(roster_ids)

    best = max(d["best_objective"] for d in payload["drops"])
    assert payload["drops"][0]["person_id"] == drop["person_id"]
    assert payload["drops"][0]["best_objective"] == best
    assert max(r["objective_delta"] for r in payload["rows"]) == pytest.approx(best)


@pytest.mark.parametrize("contributors", [None, 5])
def test_a_rows_delta_is_what_swapping_him_for_the_drop_does(board, contributors):
    """Record the swap the row describes; the base must move by exactly the row's delta.

    At `contributors = 5` two rostered players are bench, which is the case where
    "his values minus the drop's values" is wrong and `_swap_delta` has to rebuild the
    lineup. Both drops are checked there: the suggested one and a bench body.
    """
    if contributors is not None:
        update_settings(contributors=contributors)
    _full_league()
    update_settings(draft_locked=True)
    me = _state().team("Me")

    before = waiver_payload(board, _state(), team="Me")
    drops = [before["drop"]["person_id"]]
    if contributors is not None:
        lineup = set(project_rosters(board, _state()).teams["Me"].lineup)
        index_by_id = board.scored.index_by_id()
        bench = [p.person_id for p in me.active if index_by_id[p.person_id] not in lineup]
        assert bench, "contributors < roster_spots should leave somebody on the bench"
        drops.append(bench[0])

    for drop in drops:
        scored = waiver_payload(board, _state(), team="Me", drop=drop)
        assert scored["drop"]["person_id"] == drop
        row = scored["rows"][0]
        entry = next(p for p in me.active if p.person_id == drop)

        draft = Draft(get_draft_log())
        draft.edit(entry.event_id, person_id=row["person_id"])
        after = waiver_payload(board, _state(), team="Me")
        draft.edit(entry.event_id, person_id=drop)           # put him back

        assert row["win_delta"] == pytest.approx(
            after["base"]["win"] - scored["base"]["win"], abs=1e-9
        )
        assert row["objective_delta"] == pytest.approx(
            after["base"]["objective"] - scored["base"]["objective"], abs=1e-9
        )


def test_a_chosen_drop_must_be_on_the_roster_and_needs_a_full_one(board, client):
    _fill("Me", get_settings().roster_spots)
    _fill("Team 2", get_settings().roster_spots, skip=40)
    theirs = _state().team("Team 2").purchases[0].person_id
    with pytest.raises(DraftError, match="not on Me's active roster"):
        waiver_payload(board, _state(), team="Me", drop=theirs)

    mine = _state().team("Me").purchases[-1].person_id
    via_api = client.get("/api/waivers", params={"drop": mine}).json()
    assert via_api["drop"]["person_id"] == mine

    draft = Draft(get_draft_log())
    state = draft.edit(draft.state().team("Me").purchases[0].event_id, ir=True)
    assert waiver_payload(board, state, team="Me")["drop"] is None
    with pytest.raises(DraftError, match="open roster spot"):
        waiver_payload(board, state, team="Me", drop=mine)


# -- the latch -----------------------------------------------------------------

def test_a_concluded_draft_refuses_a_purchase_and_still_allows_a_correction():
    """The lock stops AUCTION purchases, never corrections.

    (A $0 free-agent signing is the one addition it allows -- see the tests below. This
    one records at $1, which is an auction price and stays refused.)

    That split is the whole design: the reason to reopen a concluded draft -- a lot
    recorded against the wrong team -- is the same reason the Rosters tab exists, so
    edits, moves, deletes and IR toggles all stay live while locked.
    """
    _fill("Me", 2)
    draft = Draft(get_draft_log())
    pick = draft.state().team("Me").purchases[0]
    spare = next(
        row["person_id"] for row in static_board().rows()
        if row["person_id"] not in draft.state().drafted_ids
    )

    update_settings(draft_locked=True)
    with pytest.raises(DraftError, match="marked concluded"):
        draft.record(spare, "Me", 1)

    # ... but every correction path is untouched.
    assert draft.edit(pick.event_id, price=7).team("Me").spent == 27
    assert draft.edit(pick.event_id, ir=True).team("Me").ir_used == 1
    assert draft.edit(pick.event_id, team="Team 2").team("Team 2").filled == 0
    assert draft.delete(pick.event_id).team("Team 2").ir_used == 0

    update_settings(draft_locked=False)
    draft.record(spare, "Me", 1)


def _spare() -> int:
    """The best undrafted player."""
    taken = _state().drafted_ids
    return next(
        row["person_id"] for row in static_board().rows()
        if row["person_id"] not in taken
    )


def _spent_out_and_injured() -> Draft:
    """The live shape of 18 of 20 teams: a full roster, every dollar spent, then an IR move.

    This is the case that made a pickup impossible before. `unbought` stays 0 after an IR
    move, so `max_bid` is exactly $0 and a $1 signing was refused on budget even with the
    lock off.
    """
    spots = get_settings().roster_spots
    _fill("Me", spots, price=20)
    draft = Draft(get_draft_log())
    first = draft.state().team("Me").purchases[0]
    draft.edit(first.event_id, price=get_settings().budget - 20 * (spots - 1))
    assert draft.state().team("Me").budget_remaining == 0

    update_settings(draft_locked=True)
    draft.edit(first.event_id, ir=True)
    return draft


def test_a_free_agent_signs_for_zero_into_a_slot_an_ir_move_opened():
    draft = _spent_out_and_injured()
    before = draft.state().team("Me")
    assert before.max_bid == 0 and before.unfilled == 1

    spare = _spare()
    after = draft.record(spare, "Me", 0).team("Me")

    assert spare in after.person_ids
    assert after.is_full
    assert after.spent == before.spent            # a pickup costs nothing
    assert after.ir_used == 1                     # the injured man is still owned

    # ... and with the slot filled he cannot come back without somebody leaving first,
    # which is the real league's rule, not a new one.
    injured = after.injured[0]
    with pytest.raises(DraftError, match="more than the"):
        draft.edit(injured.event_id, ir=False)


def test_the_delta_on_the_row_is_what_signing_him_does(board):
    """With an open slot, a row's win delta must equal the base's actual move on signing.

    The page used to measure every candidate against the weakest STARTER even with a slot
    open, so it scored "sign him, drop your worst player, still get the stand-in" -- two
    moves -- while the Sign button makes one. On the live league that read +6.6% for a
    signing worth +0.9%. Every team is filled so no opponent's stand-in can shift when
    the pool loses a player; what is left is exactly the one counterfactual.

    The weakest starter is pushed BELOW the stand-in on purpose (the top-of-pool roster
    has no such player), because that is the only shape in which the old rule was wrong.
    """
    spots = get_settings().roster_spots
    for n, name in enumerate(get_settings().team_names):
        _fill(name, spots, price=1, skip=0 if name == "Me" else 100 + 10 * n)
    draft = Draft(get_draft_log())
    me = draft.state().team("Me")
    draft.edit(me.purchases[0].event_id, ir=True)
    # Swap one of my starters for a deep-pool body, far below any stand-in.
    deep = static_board().rows()[-1]["person_id"]
    draft.edit(me.purchases[1].event_id, person_id=deep)
    update_settings(draft_locked=True)

    before = waiver_payload(board, _state(), team="Me")
    assert before["open_slots"] == 1
    top = before["rows"][0]
    draft.record(top["person_id"], "Me", 0)
    after = waiver_payload(board, _state(), team="Me")

    realized = after["base"]["win"] - before["base"]["win"]
    assert top["win_delta"] == pytest.approx(realized, abs=1e-9)


# -- exclusive stand-ins -------------------------------------------------------

#: The two teams the fixture opens a slot on. Chosen because, WITHOUT the exclusive-wire
#: rule, they impute the same free agent -- which depends on the board's values, so it
#: has to be re-checked when those move. Until 2026-10-28 it was ("Me", "Team 2"); the
#: durability fix (MODEL_BRIEF §20.28) gave those two different first choices, and the
#: control assertion below caught the test going vacuous.
OPEN_SLOTS = ("Team 3", "Team 4")


def _full_league_with_two_open_slots() -> Draft:
    spots = get_settings().roster_spots
    for n, name in enumerate(get_settings().team_names):
        _fill(name, spots, price=1, skip=0 if name == "Me" else 100 + 10 * n)
    draft = Draft(get_draft_log())
    for name in OPEN_SLOTS:
        draft.edit(draft.state().team(name).purchases[0].event_id, ir=True)
    return draft


def test_two_open_slots_never_sign_the_same_free_agent(board):
    """A free agent can be signed by ONE team, so once the draft is over two open slots
    cannot both be filled by him.

    Without this every team with an open slot imputed the same best free agent: on the
    live league 17 of 20 "drop your worst player" experiments imputed one man, which is
    how dropping a body jumped a team up to 10 places on the League board.
    """
    draft = _full_league_with_two_open_slots()
    update_settings(draft_locked=True)
    teams = project_rosters(board, draft.state()).teams

    mine, theirs = (teams[name].standins for name in OPEN_SLOTS)
    assert len(mine) == 1 and len(theirs) == 1
    assert not set(mine) & set(theirs)

    # The same league WITHOUT the rule hands both teams the same man. Asserted, so this
    # fixture keeps proving the bug it guards against rather than passing vacuously.
    shared = project_rosters(board, draft.state(), exclusive_standins=False).teams
    first, second = OPEN_SLOTS
    assert shared[first].standins == shared[second].standins


def test_stand_ins_are_shared_during_the_auction(board):
    """Mid-auction a stand-in is a notional future purchase, not a signing, and pricing's
    checkpoints need every team to see the same pool. Unlocked, nothing changes."""
    draft = _full_league_with_two_open_slots()
    default = project_rosters(board, draft.state()).teams
    shared = project_rosters(board, draft.state(), exclusive_standins=False).teams
    assert {n: t.standins for n, t in default.items()} == {
        n: t.standins for n, t in shared.items()
    }


def test_the_neutral_baseline_stays_symmetric_after_the_draft(board):
    """The neutral state is twenty identical empty teams, and fit delta rests on that
    symmetry. Locked, an exclusive wire would hand them twenty different rosters, so the
    neutral projection opts out explicitly."""
    from backend.fbb.model.marginal import neutral_projection

    update_settings(draft_locked=True)
    rosters = {t.roster for t in neutral_projection(board).teams.values()}
    assert len(rosters) == 1


def test_a_full_roster_cannot_sign_anybody():
    """"If a non-IR slot is open" -- no open active spot, no pickup, at any price."""
    _fill("Me", get_settings().roster_spots)
    update_settings(draft_locked=True)
    with pytest.raises(DraftError, match="roster spots filled"):
        Draft(get_draft_log()).record(_spare(), "Me", 0)


def test_zero_is_a_typo_during_the_auction():
    """The mode switch runs both ways: $0 is only a price once the auction is over."""
    _fill("Me", 2)
    with pytest.raises(DraftError, match="minimum bid"):
        Draft(get_draft_log()).record(_spare(), "Me", 0)


def test_reopening_the_draft_does_not_outlaw_a_pickup_already_made():
    """The trap in the ESPN plan, section 3.2, pinned.

    `check_state` re-checks the whole log after every edit. If its price floor followed
    the mode, reopening the draft to fix one auction price would make every $0 pickup on
    the books illegal, and that fix -- and every edit after it -- would be refused.
    """
    draft = _spent_out_and_injured()
    draft.record(_spare(), "Me", 0)

    update_settings(draft_locked=False)
    auction_pick = next(p for p in draft.state().team("Me").purchases if p.price == 20)
    assert draft.edit(auction_pick.event_id, price=19).team("Me").spent == 199


def test_the_wire_reports_open_active_slots_and_the_api_signs_at_zero(client):
    _fill("Me", get_settings().roster_spots)
    update_settings(draft_locked=True)
    assert client.get("/api/waivers").json()["open_slots"] == 0

    victim = _state().team("Me").purchases[0]
    client.post("/api/edit", json={"event_id": victim.event_id, "ir": True})
    wire = client.get("/api/waivers").json()
    assert wire["open_slots"] == 1               # the IR slot itself does not count

    spare = wire["rows"][0]["person_id"]
    signed = client.post(
        "/api/purchase", json={"person_id": spare, "team": "Me", "price": 0}
    )
    assert signed.status_code == 200, signed.json()
    assert client.get("/api/waivers").json()["open_slots"] == 0
    assert spare not in {r["person_id"] for r in client.get("/api/waivers").json()["rows"]}


def test_any_team_can_be_scored_and_signed_for_not_just_mine(client):
    """The page's team picker: the wire is read and written for the selected roster.

    `open_slots` must follow the team asked about -- the Sign button is gated on it, so a
    payload that always reported MY slots would offer signings on other teams' full
    rosters, or hide them on open ones.
    """
    spots = get_settings().roster_spots
    _fill("Me", spots)
    _fill("Team 2", spots, skip=40)
    update_settings(draft_locked=True)
    victim = _state().team("Team 2").purchases[0]
    client.post("/api/edit", json={"event_id": victim.event_id, "ir": True})

    assert client.get("/api/waivers").json()["open_slots"] == 0
    wire = client.get("/api/waivers", params={"team": "Team 2"}).json()
    assert wire["team"] == "Team 2" and wire["open_slots"] == 1

    spare = wire["rows"][0]["person_id"]
    signed = client.post(
        "/api/purchase", json={"person_id": spare, "team": "Team 2", "price": 0}
    )
    assert signed.status_code == 200, signed.json()
    assert spare in _state().team("Team 2").person_ids
    assert spare not in _state().team("Me").person_ids


def test_the_latch_is_not_inferred_from_a_full_roster():
    """`DraftState.is_complete` is the wrong question and must not be wired to this.

    It means "no open active slots", which goes FALSE again the moment anyone is put on
    IR -- and a draft does not un-conclude because somebody got hurt.
    """
    _fill("Me", get_settings().roster_spots)
    draft = Draft(get_draft_log())
    assert draft.state().team("Me").is_full
    assert get_settings().draft_locked is False      # full, and still not concluded

    update_settings(draft_locked=True)
    victim = draft.state().team("Me").purchases[0]
    state = draft.edit(victim.event_id, ir=True)

    assert not state.team("Me").is_full              # a hole opened...
    assert get_settings().draft_locked is True       # ...and the latch did not move


def test_the_api_exposes_the_latch_and_the_wire(client):
    # The latch is the app's mode now, pinned at startup, and never a settings edit.
    refused = client.post("/api/settings", json={"draft_locked": True})
    assert refused.status_code == 400
    assert "which app this is" in refused.json()["detail"]

    update_settings(draft_locked=True)          # what the season helper's startup does
    assert client.get("/api/league").json()["league"]["draft_locked"] is True

    wire = client.get("/api/waivers")
    assert wire.status_code == 200, wire.json()
    payload = wire.json()
    assert payload["locked"] is True
    assert payload["available"] == len(payload["rows"])
    # Every row carries one delta per SCORED category, not one per total column.
    assert all(
        len(row["categories"]) == len(payload["categories"]) for row in payload["rows"]
    )

    # The purchase route refuses with a sentence the UI prints verbatim.
    spare = payload["rows"][0]["person_id"]
    refused = client.post(
        "/api/purchase", json={"person_id": spare, "team": "Me", "price": 1}
    )
    assert refused.status_code == 400
    assert "marked concluded" in refused.json()["detail"]


def test_the_wire_names_an_unknown_team_rather_than_guessing(client, board):
    with pytest.raises(Exception, match="unknown team"):
        waiver_payload(board, _state(), team="Nobody")


def test_rows_are_json_ready_floats(board):
    """No numpy escapes the api layer -- a numpy scalar serialises differently depending
    on which encoder gets to it, and that is not a thing to discover mid-season."""
    _fill("Me", 3)
    payload = waiver_payload(board, _state(), team="Me", limit=5)
    for row in payload["rows"]:
        assert type(row["win_delta"]) is float
        assert type(row["objective_delta"]) is float
        assert all(type(v) is float for v in row["categories"])
        assert type(row["displaces"]) is bool
    assert not isinstance(payload["base"]["win"], np.generic)
