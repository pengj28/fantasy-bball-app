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


def test_hoarding_centres_is_no_longer_a_verdict():
    """The `C: 3` maximum was retired with the draft; `legal` now means "minimums met".

    Four centres used to come back illegal here, on an anti-hoarding cap this project
    invented rather than a league rule. It was strictly stricter than legality, and the
    roster below proves it: all five minimums are matched, so the league would field it.
    What is still reported is the real gap -- four interchangeable centres cannot cover
    the guard slots -- and nothing about the count.
    """
    four_centres = coverage([("C",), ("C",), ("PF", "C"), ("C",)])
    assert not four_centres.legal          # because PG/SG/SF are uncovered
    assert sorted(four_centres.uncovered) == ["PG", "SF", "SG"]

    # The roster the retired cap refused and the league always allowed.
    legal = coverage([
        ("C",), ("C",), ("PF", "C"), ("PF", "C"), ("PG",), ("SG",), ("SF",),
    ])
    assert legal.legal and legal.satisfied
    assert legal.uncovered == ()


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


def test_guidance_no_longer_pushes_centres_away():
    """The exclusion half of the heuristic went with the maximums.

    It used to refuse a centre once three were held, which needed a tie-break against
    `require` for the case where the only uncovered slot WAS centre -- the two halves
    contradicted each other there and `accepts` rejected every candidate, imputing nobody
    at all. With nothing to exclude, that contradiction is gone by construction.
    """
    guidance = slot_guidance([("C",), ("C",), ("C",)], remaining_slots=6)
    assert guidance.require == ()
    assert guidance.accepts(("C",))
    assert guidance.accepts(("PF", "C"))
    assert guidance.accepts(("PG",))


def test_guidance_still_requires_a_centre_when_only_that_slot_is_open():
    """The `require` half is untouched: it is the position MINIMUMS, which are advice
    that steers imputation and never a refusal."""
    guidance = slot_guidance([("PG",), ("SG",), ("SF",), ("PF",)], remaining_slots=1)
    assert guidance.require == ("C",)
    assert guidance.accepts(("C",))
    assert not guidance.accepts(("PG",))
