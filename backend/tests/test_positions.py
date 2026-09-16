"""Position coverage as a matching problem, not a count.

The test that matters most here is the swingman one: it is the exact case a per-position
count gets wrong, and it is the reason section 10 specifies bipartite matching at all.
"""
from __future__ import annotations

import pytest

from backend.fbb.league.positions import (
    coverage, expand_positions, improves_coverage, slot_guidance,
)
from backend.fbb.settings import reset_settings, update_settings


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


def test_a_roster_with_one_of_each_position_is_covered():
    state = coverage([("PG",), ("SG",), ("SF",), ("PF",), ("C",)])
    assert state.satisfied
    assert state.uncovered == ()
    assert len(state.assignment) == 5


def test_counting_over_credits_a_roster_of_swingmen():
    """The whole point of section 10. Five PG/SG players satisfy a naive per-position
    check at both guard spots -- there IS an eligible player for PG and for SG -- and
    still cannot field a centre, or even two distinct guards' worth of coverage."""
    roster = [("PG", "SG")] * 5
    state = coverage(roster)

    # The naive check every position independently would pass PG and SG.
    assert any("PG" in p for p in roster) and any("SG" in p for p in roster)
    # The exact check knows five interchangeable guards fill exactly two slots.
    assert not state.satisfied
    assert len(state.assignment) == 2
    assert sorted(state.uncovered) == ["C", "PF", "SF"]


def test_a_dual_eligible_player_fills_only_one_slot():
    state = coverage([("PG", "SG")])
    assert len(state.assignment) == 1
    assert len(state.uncovered) == 4


def test_matching_reassigns_to_find_a_valid_assignment():
    """Kuhn's augmenting path: the flex player must be bumped off C so the pure centre
    can take it, leaving the flex player to cover PF. A greedy first-come assignment
    that put the flex player on C and stopped would wrongly report PF uncovered."""
    roster = [("PG",), ("SG",), ("SF",), ("PF", "C"), ("C",)]
    state = coverage(roster)
    assert state.satisfied, state.uncovered


def test_uncovered_reports_what_is_actually_missing():
    state = coverage([("PG",), ("SG",), ("SF",)])
    assert sorted(state.uncovered) == ["C", "PF"]


def test_centre_cap_counts_eligibility_not_assignment():
    """Section 10: the cap stands in for "don't hoard bigs who can't play anywhere
    else", so a PF/C counts against it even though they need not play centre."""
    state = coverage([("C",), ("C",), ("PF", "C"), ("PG",)])
    assert state.centers == 3
    assert state.center_cap == 3
    assert not state.over_center_cap

    over = coverage([("C",), ("C",), ("PF", "C"), ("C",)])
    assert over.centers == 4
    assert over.over_center_cap
    assert not over.legal


def test_position_minimums_are_read_from_settings_at_call_time():
    """Two required centres need two DISTINCT centre-eligible players."""
    update_settings(position_minimums={"PG": 1, "SG": 1, "SF": 1, "PF": 1, "C": 2})
    one_centre = coverage([("PG",), ("SG",), ("SF",), ("PF",), ("C",)])
    assert not one_centre.satisfied
    assert one_centre.uncovered == ("C",)

    two_centres = coverage([("PG",), ("SG",), ("SF",), ("PF",), ("C",), ("C",)])
    assert two_centres.satisfied


def test_improves_coverage_accounts_for_freeing_an_existing_player():
    """Not the same question as "is this player eligible somewhere uncovered". Adding a
    pure centre lets the PF/C swingman slide over to PF, closing TWO gaps with one
    signing -- so the gain is real even though the new player covers only C directly."""
    roster = [("PG",), ("SG",), ("SF",), ("PF", "C")]
    assert improves_coverage(roster, ("C",))
    # A fourth guard closes nothing.
    assert not improves_coverage(roster, ("PG", "SG"))


def test_legacy_position_letters_expand_to_main_positions():
    """Only for legacy sources -- Hashtag's ESPN view gives real tokens."""
    assert expand_positions(["G"]) == ("PG", "SG")
    assert expand_positions(["F"]) == ("SF", "PF")
    assert expand_positions(["GF"]) == ("SG", "SF")
    assert expand_positions(["FC"]) == ("PF", "C")
    assert expand_positions(["PG", "SG"]) == ("PG", "SG")
    # Order follows MAIN_POSITIONS so differently-ordered sources compare equal.
    assert expand_positions(["SG", "PG"]) == ("PG", "SG")
    assert expand_positions(["", "???"]) == ()


# -- the imputation steering heuristic ----------------------------------------

def test_guidance_stays_out_of_the_way_while_there_is_slack():
    """A stand-in exercise does not need to be legal at every intermediate step."""
    guidance = slot_guidance([("PG",)], remaining_slots=8)
    assert guidance.require == ()
    assert guidance.accepts(("PG",))


def test_guidance_forces_the_issue_when_slots_run_out():
    """Four gaps and four slots left: every remaining pick must close one."""
    roster = [("PG",), ("PG",), ("PG",), ("PG",), ("PG",)]
    guidance = slot_guidance(roster, remaining_slots=4)
    assert set(guidance.require) == {"SG", "SF", "PF", "C"}
    assert guidance.accepts(("C",))
    assert not guidance.accepts(("PG",))


def test_guidance_excludes_centres_at_the_cap():
    roster = [("C",), ("C",), ("C",)]
    guidance = slot_guidance(roster, remaining_slots=6)
    assert guidance.exclude == ("C",)
    assert not guidance.accepts(("C",))
    assert not guidance.accepts(("PF", "C"))
    assert guidance.accepts(("PG",))


def test_a_forced_centre_outranks_the_centre_cap():
    """An illegal-by-count roster is recoverable; an uncoverable one is not. If the only
    uncovered slot is C and the cap is somehow already met, the requirement wins."""
    update_settings(position_maximums={"C": 1})
    roster = [("PG",), ("SG",), ("SF",), ("PF", "C")]
    guidance = slot_guidance(roster, remaining_slots=1)
    assert "C" in guidance.require
    assert guidance.accepts(("C",))
