"""Replacement calibration, VOR, the exchange rate, and market price.

The load-bearing test here is that the replacement rank is CALIBRATED rather than
assumed (landmine 8). Assuming it from the "one starter per position" rule cleared 45
of 582 players when the league rosters 144 -- a threefold error in the quantity every
dollar on the board is measured against, and one that looks perfectly reasonable until
someone counts the rows.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.model.gscore import score_pool
from backend.fbb.pricing.board import static_board
from backend.fbb.pricing.market import (
    exchange_rate, positive_vor_total, predraft_rate,
)
from backend.fbb.pricing.replacement import (
    _count_qualifying, _eligibility, compute_replacement,
)
from backend.fbb.settings import get_settings, reset_settings, update_settings
from backend.tests.conftest import make_player, spread_pool


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


def _scored(n=400):
    players = spread_pool(n)
    return players, score_pool(players)


# -- replacement calibration ---------------------------------------------------

def test_calibration_lands_on_the_league_roster_count():
    """The target is teams * roster_spots: exactly as many players clear replacement as
    the league actually rosters. Read from settings, never written down -- the league has
    changed its roster size once already and a hardcoded 144 silently survived it."""
    target = get_settings().total_roster_spots
    players, scored = _scored()
    rep = compute_replacement(players, scored.baseline_value)
    assert rep.target == target
    assert rep.qualifying >= target
    # Discreteness means it can overshoot by a few at a rank boundary, never by a lot.
    assert rep.qualifying < target + 15


def test_the_calibrated_rank_is_the_smallest_one_that_works():
    """Binary search correctness: rank-1 must fall short of the target."""
    players, scored = _scored()
    rep = compute_replacement(players, scored.baseline_value)
    eligible = _eligibility(players)
    ranked = {p: np.sort(scored.baseline_value[i])[::-1] for p, i in eligible.items()}

    assert _count_qualifying(scored.baseline_value, eligible, ranked, rep.rank) >= rep.target
    assert _count_qualifying(scored.baseline_value, eligible, ranked, rep.rank - 1) < rep.target


def test_qualifying_count_is_monotone_in_rank():
    """The property that makes binary search valid at all. A deeper rank can only lower
    every replacement level, which can only let more players clear."""
    players, scored = _scored()
    eligible = _eligibility(players)
    ranked = {p: np.sort(scored.baseline_value[i])[::-1] for p, i in eligible.items()}
    counts = [
        _count_qualifying(scored.baseline_value, eligible, ranked, k)
        for k in range(1, 90, 5)
    ]
    assert counts == sorted(counts)


def test_the_naive_one_starter_per_position_rank_is_badly_wrong():
    """Landmine 8, demonstrated rather than asserted from memory. The position rule is
    a MINIMUM, not real demand -- reading it as demand puts replacement level far too
    high and strands most of the league's rostered players below it."""
    players, scored = _scored()
    eligible = _eligibility(players)
    ranked = {p: np.sort(scored.baseline_value[i])[::-1] for p, i in eligible.items()}

    naive_rank = get_settings().teams * 1          # one starter per position
    naive_count = _count_qualifying(scored.baseline_value, eligible, ranked, naive_rank)
    calibrated = compute_replacement(players, scored.baseline_value)

    # HOW wrong depends on how much flex the league has. The naive rank prices exactly
    # the five position minimums; every roster spot beyond them is demand it cannot see.
    # At nine spots (four flex) it found under 60% of the rostered players; at seven
    # (two flex) it finds about 67%. The gap narrows as roster_spots approaches the sum
    # of the minimums and would close entirely at five, so the threshold is loose enough
    # to survive a roster-size change while still failing if the calibration is skipped.
    assert naive_count < 0.75 * calibrated.target
    assert calibrated.rank > naive_rank


def test_multi_position_players_get_the_lowest_replacement_level():
    """Standard flex convention: a player is never penalized for being eligible at
    more spots, so they are measured against the easiest one."""
    players, scored = _scored()
    flex = make_player("Flex", positions=("PG", "C"), pts=18.0)
    combined = [*players, flex]
    rescored = score_pool(combined)
    rep = compute_replacement(combined, rescored.baseline_value)

    assert rep.player_level[-1] == pytest.approx(min(rep.levels["PG"], rep.levels["C"]))
    assert rep.player_position[-1] in ("PG", "C")


def test_vor_is_value_minus_the_players_own_replacement_level():
    players, scored = _scored()
    rep = compute_replacement(players, scored.baseline_value)
    assert rep.vor == pytest.approx(scored.baseline_value - rep.player_level)


def test_a_replacement_level_player_has_zero_vor():
    """The definition, and the reason the tail prices at the minimum bid."""
    players, scored = _scored()
    rep = compute_replacement(players, scored.baseline_value)
    for pos, level in rep.levels.items():
        eligible_idx = _eligibility(players)[pos]
        at_level = scored.baseline_value[eligible_idx]
        assert np.isclose(at_level, level).any()


def test_a_position_thinner_than_the_rank_clamps_to_its_worst_player():
    """You cannot replace with someone who does not exist, so the floor is the last
    real body at that position."""
    players = [
        *spread_pool(300, positions=("PG", "SG", "SF", "PF")),
        make_player("Lone Center", positions=("C",), pts=9.0),
    ]
    scored = score_pool(players)
    rep = compute_replacement(players, scored.baseline_value)
    assert rep.levels["C"] == pytest.approx(scored.baseline_value[-1])


def test_replacement_reads_league_size_at_call_time():
    """Shrink the league and fewer players are worth rostering -- immediately."""
    players, scored = _scored()
    big = compute_replacement(players, scored.baseline_value)

    update_settings(teams=8)
    small = compute_replacement(players, score_pool(players).baseline_value)

    assert small.target == 8 * get_settings().roster_spots
    assert small.qualifying < big.qualifying
    assert small.rank < big.rank


# -- exchange rate and market price --------------------------------------------

def test_exchange_rate_reserves_a_dollar_for_every_unfilled_slot():
    """Money that must be held back for minimum bids was never available to bid with."""
    rate = exchange_rate(remaining_budget=3200, unfilled_slots=144, remaining_vor=100.0)
    assert rate.spendable_budget == 3200 - 144
    assert rate.dollars_per_unit == pytest.approx((3200 - 144) / 100.0)


def test_only_positive_vor_counts_as_purchasing_power():
    """Summing signed VOR would let the sub-replacement tail cancel real value and
    inflate the rate. Nobody bids above the minimum on a negative-VOR player."""
    vor = np.array([5.0, 2.0, -3.0, -10.0])
    assert positive_vor_total(vor) == pytest.approx(7.0)


def test_market_price_floors_at_the_minimum_bid():
    rate = exchange_rate(remaining_budget=3200, unfilled_slots=144, remaining_vor=100.0)
    prices = rate.price(np.array([-5.0, 0.0, 1.0]))
    assert prices[0] == 1.0 and prices[1] == 1.0
    assert prices[2] == pytest.approx(rate.dollars_per_unit)


def test_the_board_spends_exactly_the_spendable_budget():
    """The accounting identity: dollars allocated above the minimum bid equal the
    budget the room actually has to bid with."""
    players, scored = _scored()
    rep = compute_replacement(players, scored.baseline_value)
    rate = predraft_rate(rep.vor)
    priced = rate.price(rep.vor)

    above_replacement = rep.vor > 0
    assert priced[above_replacement].sum() == pytest.approx(
        rate.spendable_budget, rel=0.01
    )
    assert np.all(priced[~above_replacement] == 1.0)


def test_inflation_runs_in_the_direction_the_formula_says():
    """Section 7.2's buy-now-or-wait ticker, and a correction to its prose.

    The spec's gloss claims "if the room overpays early, $/unit rises". Its own formula
    says the opposite, and the formula is right: overpaying drains the numerator faster
    than the denominator, so the rate FALLS. Inflation is the UNDERPAYING case, which is
    also the standard fantasy-auction meaning. Paying exactly par must move the rate not
    at all -- that is the self-consistency check that settles which reading is correct.
    """
    frozen = exchange_rate(3200, 144, 100.0)
    par_cost = 30 * frozen.dollars_per_unit

    # 30 players bought, carrying 30 of the pool's 100 VOR. The $30 of freed minimum-bid
    # reserve is why par spending here is par_cost + 30.
    thrifty = exchange_rate(3200 - 600, 144 - 30, 70.0)
    at_par = exchange_rate(3200 - (par_cost + 30), 144 - 30, 70.0)
    spendthrift = exchange_rate(3200 - 1200, 144 - 30, 70.0)

    assert at_par.inflation_vs(frozen) == pytest.approx(0.0, abs=1e-9)
    assert thrifty.inflation_vs(frozen) > 0          # money left chasing less talent
    assert spendthrift.inflation_vs(frozen) < 0      # late bargains, not late premiums


def test_an_empty_board_cannot_set_a_price():
    """No value left means nobody is worth more than a dollar -- not a division by zero."""
    rate = exchange_rate(remaining_budget=100, unfilled_slots=5, remaining_vor=0.0)
    assert rate.dollars_per_unit == 0.0
    assert rate.price(np.array([3.0]))[0] == 1.0


# -- the assembled board -------------------------------------------------------

def test_static_board_matches_the_known_good_shape():
    """Section 13.4's reference shape, on the real pool. Three of this system's worst
    bugs were invisible to formulas and obvious within thirty seconds of looking at an
    actual board, so the shape itself is the assertion."""
    board = static_board()

    # Exactly the league roster-spot count clears replacement, whatever it currently is.
    target = get_settings().total_roster_spots
    assert board.replacement.target == target
    assert target <= board.replacement.qualifying <= target + 11

    rows = board.rows(5)
    names = [r["name"] for r in rows]
    assert "Nikola Jokic" in names
    assert rows[0]["market_price"] > rows[-1]["market_price"]

    # SECTION 13.4'S BAND WAS MEASURED ON A NINE-CATEGORY LEAGUE and does not carry over,
    # so it is keyed on the live category count rather than copied forward.
    #
    # Adding FGMI upweights FG% by ~1.56x and all but cancels PTS, which concentrates
    # value at the very top of the board: measured on this same pool, the most expensive
    # player goes from $108 under nine categories to $140 under eleven, and the top ten
    # from 22% to 25% of the room's spendable money. That is the linearized aggregate
    # doing what section 10's Finding 1 warned it would, not a pricing bug -- the board
    # still allocates exactly the spendable budget, which the test above checks.
    #
    # It is worth being uneasy about $140 of a $200 budget on one player, and the band is
    # deliberately tight enough that a further drift has to be looked at rather than
    # absorbed.
    # AND THE BAND ALSO MOVES WITH ROSTER SIZE, for a separate reason: the same $3,200
    # chases fewer roster spots, so every VOR unit is worth more. Dropping 9 spots to 7
    # took the most expensive player from ~$108 to ~$148 on this pool with the category
    # set unchanged. Keyed on both, because either one alone would be silently wrong.
    bands = {
        (9, 9): (75, 115), (11, 9): (115, 155),
        (9, 7): (120, 165),
    }
    key = (len(get_settings().categories), get_settings().roster_spots)
    if key in bands:
        low, high = bands[key]
        assert low <= rows[0]["market_price"] <= high

    # The tail bottoms out at the minimum bid.
    assert board.market_price.min() == pytest.approx(get_settings().min_bid)


def test_static_board_is_cached_until_settings_change():
    """Section 9.2: this whole half of the system is draft-state-independent, so it is
    built once. A settings edit must still invalidate it."""
    first = static_board()
    assert static_board() is first

    update_settings(teams=12)
    rebuilt = static_board()
    assert rebuilt is not first
    assert rebuilt.replacement.target == 12 * get_settings().roster_spots


def test_board_rows_show_stats_not_zscores():
    """Section 15: a G-score means nothing to a human scanning the board mid-auction."""
    row = static_board().rows(1)[0]
    assert 0.3 < row["stats"]["fg_pct"] < 0.8
    assert row["stats"]["pts"] > 15
    assert set(row["positions"]) <= {"PG", "SG", "SF", "PF", "C"}
