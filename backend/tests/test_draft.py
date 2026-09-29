"""The event log, replay, and the rules a purchase must satisfy.

Section 13.1 names the record -> undo -> replay roundtrip as a required test. The rest of
this file exists because event sourcing's payoff -- edit anything, replay, get a correct
answer -- is only real if editing an OLD event is genuinely safe, which is where the
interesting failure modes live.
"""
from __future__ import annotations

import pytest

from backend.fbb.league.events import (
    DraftEvent, DraftLog, DraftLogError, replay,
)
from backend.fbb.league.state import Draft, DraftError, derive, validate_purchase
from backend.fbb.settings import get_settings, reset_settings, update_settings


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def log(tmp_path):
    return DraftLog(tmp_path / "draft_log.jsonl")


@pytest.fixture
def draft(log):
    return Draft(log)


# -- the log ------------------------------------------------------------------

def test_record_then_replay_gives_back_the_purchase(log):
    log.record(person_id=203999, team="Me", price=60)
    (purchase,) = log.purchases()
    assert (purchase.person_id, purchase.team, purchase.price) == (203999, "Me", 60)


def test_record_undo_replay_roundtrip(log):
    """Section 13.1's required roundtrip."""
    log.record(203999, "Me", 60)
    log.record(1629029, "Team 2", 55)
    before = log.purchases()

    log.record(201939, "Team 3", 44)
    log.undo()

    assert log.purchases() == before


def test_undo_appends_rather_than_truncating(log):
    """The log stays append-only, so the undo is itself part of the audit trail."""
    log.record(203999, "Me", 60)
    log.undo()
    assert len(log.events) == 2
    assert [e.kind for e in log.events] == ["record", "delete"]
    assert log.purchases() == ()


def test_undo_removes_the_most_recent_purchase_not_the_most_recent_event(log):
    """After editing an old pick, undo must still drop the newest PURCHASE."""
    log.record(203999, "Me", 60)
    log.record(1629029, "Team 2", 55)
    log.edit(1, price=58)                     # amend the first pick
    log.undo()

    (remaining,) = log.purchases()
    assert remaining.person_id == 203999
    assert remaining.price == 58


def test_undo_on_an_empty_draft_raises(log):
    with pytest.raises(DraftLogError, match="nothing to undo"):
        log.undo()


def test_edit_updates_in_place_and_preserves_draft_order(log):
    """"That was $34, not $43" must not reorder the draft."""
    log.record(203999, "Me", 60)
    log.record(1629029, "Team 2", 43)
    log.record(201939, "Team 3", 20)

    log.edit(2, price=34)

    ids = [p.person_id for p in log.purchases()]
    assert ids == [203999, 1629029, 201939]
    assert log.purchases()[1].price == 34


def test_edit_can_change_player_and_team_too(log):
    log.record(203999, "Me", 60)
    log.edit(1, person_id=1629029, team="Team 2")
    (purchase,) = log.purchases()
    assert (purchase.person_id, purchase.team, purchase.price) == (1629029, "Team 2", 60)


def test_edit_must_change_something(log):
    log.record(203999, "Me", 60)
    with pytest.raises(DraftLogError, match="at least one"):
        log.edit(1)


def test_editing_or_deleting_a_dead_purchase_raises(log):
    log.record(203999, "Me", 60)
    log.delete(1)
    with pytest.raises(DraftLogError, match="no live purchase"):
        log.edit(1, price=10)
    with pytest.raises(DraftLogError, match="no live purchase"):
        log.delete(1)


def test_event_ids_are_never_reused(log):
    """A retired id must stay retired -- the log persists ids, and reuse would make an
    old edit event silently apply to a different player."""
    log.record(203999, "Me", 60)
    log.delete(1)
    log.record(1629029, "Me", 55)
    assert log.purchases()[0].event_id == 2


def test_deleting_any_past_purchase_leaves_the_rest_intact(log):
    """Without edit-any, a mis-entered price three picks back costs three good entries."""
    for i, pid in enumerate([1, 2, 3, 4], start=1):
        log.record(pid, "Me", 10 * i)
    log.delete(2)
    assert [p.person_id for p in log.purchases()] == [1, 3, 4]


# -- persistence and recovery --------------------------------------------------

def test_crash_recovery_is_just_replaying_the_file(tmp_path):
    """There is no separate recovery path: replay IS how state is built."""
    path = tmp_path / "draft_log.jsonl"
    first = DraftLog(path)
    first.record(203999, "Me", 60)
    first.record(1629029, "Team 2", 55)
    first.edit(1, price=58)

    recovered = DraftLog(path)
    assert [(p.person_id, p.price) for p in recovered.purchases()] == [
        (203999, 58), (1629029, 55),
    ]


def test_every_mutation_is_flushed_immediately(tmp_path):
    """Appended and fsynced per entry -- a crash mid-draft must not lose the last pick."""
    path = tmp_path / "draft_log.jsonl"
    log = DraftLog(path)
    log.record(203999, "Me", 60)
    assert path.read_text().count("\n") == 1
    assert DraftLog(path).purchases()[0].price == 60


def test_export_import_roundtrip(log, tmp_path):
    log.record(203999, "Me", 60)
    log.record(1629029, "Team 2", 55)
    backup = log.export_text()

    restored = DraftLog(tmp_path / "restored.jsonl")
    restored.import_text(backup)
    assert restored.purchases() == log.purchases()


def test_a_corrupt_backup_cannot_destroy_a_working_draft(log):
    log.record(203999, "Me", 60)
    with pytest.raises((DraftLogError, ValueError)):
        log.import_text('{"kind": "edit", "event_id": 99, "price": 5}\n')
    # The live draft survived the failed import.
    assert len(log.purchases()) == 1


def test_a_malformed_line_names_the_line_number(tmp_path):
    path = tmp_path / "draft_log.jsonl"
    path.write_text('{"kind": "record", "event_id": 1, "person_id": 1, '
                    '"team": "Me", "price": 5}\nnot json\n')
    with pytest.raises(DraftLogError, match=r":2:"):
        DraftLog(path)


def test_unknown_event_fields_raise(tmp_path):
    """Same rule as settings and overrides: a silently ignored field is the worst
    possible failure mode on draft day."""
    path = tmp_path / "draft_log.jsonl"
    path.write_text('{"kind": "record", "event_id": 1, "person_id": 1, '
                    '"team": "Me", "prcie": 5}\n')
    with pytest.raises(DraftLogError, match="unknown field"):
        DraftLog(path)


def test_replay_rejects_an_edit_with_no_target():
    with pytest.raises(DraftLogError, match="not a live purchase"):
        replay([DraftEvent(kind="edit", event_id=7, price=5)])


# -- derived state -------------------------------------------------------------

def test_budgets_and_rosters_are_derived_not_stored(draft):
    draft.record(203999, "Me", 60)
    draft.record(1629029, "Me", 55)
    state = draft.state()

    me = state.team("Me")
    spots = get_settings().roster_spots
    assert me.spent == 115
    assert me.budget_remaining == 85
    assert me.filled == 2 and me.unfilled == spots - 2


def test_max_bid_reserves_a_dollar_for_every_other_unfilled_slot(draft):
    """A team with $85 left cannot spend it all: every other empty slot needs $1."""
    draft.record(203999, "Me", 60)
    draft.record(1629029, "Me", 55)
    me = draft.state().team("Me")
    assert me.max_bid == 85 - (me.unfilled - 1) * get_settings().min_bid


def test_a_full_roster_cannot_bid(draft):
    for pid in range(1, get_settings().roster_spots + 1):
        draft.record(pid, "Me", 1)
    me = draft.state().team("Me")
    assert me.is_full
    assert me.max_bid == 0


def test_fill_fraction_tracks_the_whole_league(draft):
    assert draft.state().fill_fraction() == 0.0
    draft.record(203999, "Me", 60)
    assert draft.state().fill_fraction() == pytest.approx(
        1 / get_settings().total_roster_spots
    )


def test_state_version_follows_the_log(draft):
    """Section 9.2 keys draft-dependent caches on this counter."""
    before = draft.state().version
    draft.record(203999, "Me", 60)
    assert draft.state().version > before


# -- the five hard constraints -------------------------------------------------

def test_unknown_team_is_rejected(draft):
    with pytest.raises(DraftError, match="unknown team"):
        draft.record(203999, "Nobody", 10)


def test_price_below_the_minimum_is_rejected(draft):
    with pytest.raises(DraftError, match="below the .1 minimum"):
        draft.record(203999, "Me", 0)


def test_a_player_cannot_be_bought_twice(draft):
    draft.record(203999, "Me", 60)
    with pytest.raises(DraftError, match="already bought by Me"):
        draft.record(203999, "Team 2", 30)


def test_a_full_roster_cannot_buy(draft):
    spots = get_settings().roster_spots
    for pid in range(1, spots + 1):
        draft.record(pid, "Me", 1)
    with pytest.raises(DraftError, match=f"all {spots} roster spots"):
        draft.record(99, "Me", 1)


def test_a_team_cannot_spend_money_it_must_reserve(draft):
    """Every other empty slot is reserved at the minimum bid, so the whole budget is
    never biddable on one player."""
    s = get_settings()
    cap = s.budget - (s.roster_spots - 1) * s.min_bid
    with pytest.raises(
        DraftError, match=rf"most they can spend on one player is \${cap}"
    ):
        draft.record(203999, "Me", cap + 1)
    draft.record(203999, "Me", cap)


def test_position_eligibility_is_deliberately_not_enforced(draft):
    """Section 9.1. The real league lets you buy whoever you want and sort the lineup
    out later, so eligibility is advice, never a refusal. An all-centre roster is legal
    as far as this layer is concerned -- see `positions.py` for the advisory verdict."""
    spots = get_settings().roster_spots
    for pid in range(1, spots + 1):
        draft.record(pid, "Me", 1)
    assert draft.state().team("Me").filled == spots


# -- editing an old event is where the interesting failures live ----------------

def test_an_edit_that_would_break_a_budget_is_rejected(draft):
    """Raising a price three picks back can break a budget that was fine at the time.
    An incremental check would not see it; deriving the whole candidate state does."""
    draft.record(203999, "Me", 100)
    draft.record(1629029, "Me", 90)
    with pytest.raises(DraftError, match="exceeds the .200 budget"):
        draft.edit(1, price=195)

    # Rejected cleanly: the log is untouched and the draft still works.
    assert draft.state().team("Me").spent == 190
    draft.edit(1, price=95)
    assert draft.state().team("Me").spent == 185


def test_an_edit_that_duplicates_a_player_is_rejected(draft):
    draft.record(203999, "Me", 60)
    draft.record(1629029, "Team 2", 55)
    with pytest.raises(DraftError, match="owned twice"):
        draft.edit(2, person_id=203999)


def test_deleting_never_needs_validation(draft):
    """Removing a purchase only frees resources, so it cannot make a state illegal."""
    draft.record(203999, "Me", 192)
    draft.delete(1)
    assert draft.state().team("Me").spent == 0


# -- what-if preview (section 9.3) ---------------------------------------------

def test_preview_overlays_state_without_touching_the_log(draft):
    draft.record(203999, "Me", 60)
    previewed = draft.preview(1629029, "Me", 50)

    assert previewed.team("Me").spent == 110
    assert previewed.team("Me").filled == 2
    # The real state and the file are unchanged.
    assert draft.state().team("Me").spent == 60
    assert len(draft.log.events) == 1


def test_preview_validates_like_a_real_purchase(draft):
    draft.record(203999, "Me", 60)
    with pytest.raises(DraftError, match="already bought"):
        draft.preview(203999, "Team 2", 10)


# -- settings are read at call time --------------------------------------------

def test_league_resize_changes_derived_state_without_a_restart(draft):
    spots = get_settings().roster_spots
    draft.record(203999, "Me", 60)
    assert draft.state().team("Me").unfilled == spots - 1

    # Since S3 set contributors = roster_spots, shrinking the roster alone would leave
    # more contributors than spots; `update_settings` pulls it down rather than
    # rejecting a resize the user would reasonably expect to just work.
    update_settings(roster_spots=spots - 2)
    assert draft.state().team("Me").unfilled == spots - 3
    assert get_settings().contributors == spots - 2


def test_renaming_a_team_mid_draft_is_reported_not_swallowed(draft):
    """Reachable by editing settings while a draft is live. Silently dropping somebody's
    roster would be far worse than saying so."""
    draft.record(203999, "Me", 60)
    names = list(get_settings().team_names)
    names[0] = "Renamed"
    update_settings(team_names=names, my_team="Renamed")

    with pytest.raises(DraftError, match="unknown team 'Me'"):
        draft.state()


def test_derive_is_pure(draft):
    """Same purchases in, same state out -- no hidden accumulation between calls."""
    draft.record(203999, "Me", 60)
    purchases = draft.log.purchases()
    assert derive(purchases).team("Me").spent == derive(purchases).team("Me").spent


def test_validate_purchase_does_not_mutate(draft):
    state = draft.state()
    validate_purchase(state, 203999, "Me", 60)
    assert state.total_spent == 0


# -- positions, which are advice and nothing else ------------------------------
#
# This section used to pin the opposite: six tests around a `C: 3` maximum that refused a
# fourth centre, plus the `positions_of` resolver `validate_purchase` took so it could
# apply one. The cap was this project's own anti-hoarding GUESS rather than a league rule,
# it was strictly stricter than legality, and the draft it guarded is over -- so it, the
# resolver and its deliberate "no resolver, no check" hole are all gone. What is pinned
# now is that nothing about position shape can refuse a purchase.

def test_no_position_shape_refuses_a_purchase(draft):
    """Four centres, an all-guard roster: both record fine.

    `validate_purchase` takes no position information at all any more, so there is nothing
    left to mis-wire. Coverage gaps are reported by `positions.py` and shown on screen.
    """
    for person_id in (1, 2, 3, 4):
        draft.record(person_id, "Me", 1)
    assert draft.state().team("Me").filled == 4

    for person_id in (5, 6, 7):
        draft.record(person_id, "Team 2", 1)
    assert draft.state().team("Team 2").filled == 3


# -- injured reserve -----------------------------------------------------------
#
# IR is an `edit` carrying `ir`, not an event kind of its own, so these also pin that it
# inherits edit-any's full replay-and-recheck. The arithmetic worth pinning is the part
# that looks like it should be one number and is two: an IR'd player is PAID FOR but does
# not hold an ACTIVE SPOT, so he leaves a vacancy that costs no money to carry.

def test_moving_a_player_to_ir_frees_an_active_spot_without_refunding_him(draft):
    draft.record(1, "Me", 30)
    draft.record(2, "Me", 20)
    state = draft.edit(1, ir=True)
    me = state.team("Me")

    assert me.ir_used == 1 and me.ir_free == 1
    assert [p.person_id for p in me.injured] == [1]
    assert [p.person_id for p in me.active] == [2]
    # Still owned, so nobody else can buy him.
    assert 1 in state.drafted_ids
    # Still paid for.
    assert me.spent == 50
    # But no longer holding an active spot.
    assert me.filled == 1
    assert me.unfilled == get_settings().roster_spots - 1


def test_activating_a_player_puts_him_back(draft):
    draft.record(1, "Me", 30)
    draft.edit(1, ir=True)
    state = draft.edit(1, ir=False)

    assert state.team("Me").ir_used == 0
    assert state.team("Me").filled == 1
    # `ir: false` has to survive a reload, so it must be a real value in the log rather
    # than an omitted field.
    assert draft.log.purchases()[0].ir is False


def test_a_price_correction_leaves_ir_status_alone(draft):
    """`ir=None` means "leave it", which is what makes every other edit safe on an
    injured player."""
    draft.record(1, "Me", 30)
    draft.edit(1, ir=True)
    state = draft.edit(1, price=25)

    assert state.team("Me").ir_used == 1
    assert state.team("Me").spent == 25


def test_a_third_player_cannot_go_into_two_ir_slots(draft):
    for person_id in (1, 2, 3):
        draft.record(person_id, "Me", 1)
    draft.edit(1, ir=True)
    draft.edit(2, ir=True)

    with pytest.raises(DraftError, match="more than the 2 IR slots"):
        draft.edit(3, ir=True)

    # And the refusal left the log alone: still exactly two on IR.
    assert draft.state().team("Me").ir_used == 2


def test_ir_slots_sit_outside_the_roster_limit(draft):
    """A full active roster plus two on IR is legal, which is the point of IR slots.

    Counting them against `roster_spots` would make the second IR move fail with "has
    more active players than roster spots available" on a roster the league allows.
    """
    # The minimums come down with the roster: five of them will not fit in three spots,
    # and that check is unrelated to what this test is about.
    update_settings(
        roster_spots=3, ir_slots=2, position_minimums={"PG": 1, "SG": 1, "C": 1},
    )
    # The real sequence, which is also the only one that works: fill the active roster,
    # then IR somebody and pick up a replacement for the spot that opens. Buying a fifth
    # body first would be refused, correctly -- there is nowhere to put him yet.
    for person_id in (1, 2, 3):
        draft.record(person_id, "Me", 1)
    draft.edit(1, ir=True)
    draft.record(4, "Me", 1)
    draft.edit(2, ir=True)
    draft.record(5, "Me", 1)

    me = draft.state().team("Me")
    assert me.filled == 3 and me.ir_used == 2
    assert len(me.purchases) == 5
    assert me.is_full and me.unfilled == 0


def test_a_team_that_spent_its_whole_budget_can_still_use_ir(draft):
    """The regression this arithmetic exists for.

    Reserving a minimum bid against the slot an IR'd player vacates would make this fail
    with "has spent $200 and still needs 1 player at the $1 minimum" -- on every team that
    used its budget properly, with no way to undo it. The money for the injured man is
    already spent, so the vacancy carries no new commitment.
    """
    update_settings(
        roster_spots=2, budget=100, position_minimums={"PG": 1, "C": 1},
    )
    draft.record(1, "Me", 60)
    draft.record(2, "Me", 40)
    assert draft.state().team("Me").budget_remaining == 0

    state = draft.edit(1, ir=True)
    assert state.team("Me").ir_used == 1
    assert state.team("Me").unfilled == 1     # an open active spot...
    assert state.team("Me").unbought == 0     # ...that nobody has to be bought for


def test_ir_survives_an_export_import_roundtrip(draft):
    draft.record(1, "Me", 30)
    draft.record(2, "Me", 20)
    draft.edit(1, ir=True)
    text = draft.log.export_text()

    draft.log.clear()
    assert draft.state().team("Me").filled == 0
    draft.log.import_text(text)

    me = draft.state().team("Me")
    assert me.ir_used == 1
    assert [p.person_id for p in me.injured] == [1]


def test_undo_takes_back_an_ir_move_like_any_other_edit(draft):
    """IR rides the edit path, so the undo stack covers it for free -- `undo` deletes the
    last live PURCHASE, and an IR move is not one, so this pins what actually happens."""
    draft.record(1, "Me", 30)
    draft.edit(1, ir=True)
    draft.undo()
    # The purchase itself is gone, IR status and all.
    assert draft.state().team("Me").filled == 0
    assert draft.state().team("Me").ir_used == 0


def test_an_ir_edit_must_change_something(draft):
    draft.record(1, "Me", 30)
    with pytest.raises(DraftLogError, match="at least one of"):
        draft.log.edit(1)


# -- renaming a team, which is not a settings edit ----------------------------
#
# The log keys rosters by NAME, so a rename that only touches settings orphans every
# purchase the team owns and `derive` refuses the whole state. These pin that the
# operation moves both halves together -- and the failure it prevents is a blank screen
# mid-draft, which is why it is worth four tests.

def test_renaming_a_team_moves_its_picks_with_it(draft):
    draft.record(203999, "Me", 60)
    draft.record(1629029, "Team 2", 40)

    state = draft.rename_team("Me", "Jiarui")

    assert state.team("Jiarui").filled == 1
    assert state.team("Jiarui").spent == 60
    assert "Me" not in state.teams
    assert get_settings().my_team == "Jiarui"
    # Unaffected rosters are untouched.
    assert state.team("Team 2").spent == 40


def test_renaming_a_team_that_owns_nothing_is_fine(draft):
    state = draft.rename_team("Team 5", "The Ringers")
    assert state.team("The Ringers").filled == 0
    assert get_settings().my_team == "Me"


def test_a_rename_that_only_touched_settings_would_orphan_the_picks(draft):
    """The failure this operation exists to prevent, demonstrated directly."""
    draft.record(203999, "Me", 60)
    names = list(get_settings().team_names)
    names[0] = "Jiarui"
    update_settings(team_names=names, my_team="Jiarui")

    with pytest.raises(DraftError, match="unknown team 'Me'"):
        draft.state()


def test_a_duplicate_or_empty_name_is_refused_before_anything_moves(draft):
    draft.record(203999, "Me", 60)

    with pytest.raises(DraftError, match="already the name of another team"):
        draft.rename_team("Me", "Team 2")
    with pytest.raises(DraftError, match="a team needs a name"):
        draft.rename_team("Me", "   ")

    # Nothing moved: the roster and the settings are exactly as they were.
    assert draft.state().team("Me").spent == 60
    assert get_settings().my_team == "Me"
