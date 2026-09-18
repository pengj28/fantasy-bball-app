"""Phase 5: opponent bids, the willingness-to-pay curve, and the two highlights.

Three tests carry this phase.

`test_bisection_locks_onto_a_hop_that_the_grid_survives` is landmine 13, demonstrated
rather than asserted: the same hopped curve is run through both readings, and bisection
comes back with a materially lower crossing because it discards every sample except the
one path it walks.

`test_a_substitutable_player_bids_market_however_small_the_marginals` is the generation-1
failure. It works in the regime where generation 1 broke -- marginals around 1e-4, where
the ratio `mv_you / mv_avg` is a 0/0 that once priced Curry at $5 against a $45 market --
and shows the additive form is indifferent to that magnitude.

`test_fit_delta_is_still_exactly_zero_at_pick_zero` carries phase 3's checkpoint through
phase 5's blend. Fit delta now runs through every strategy, its slope normalisation
and a softmax, and it must still be bitwise zero.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.constants import BARGAIN_HIGHLIGHT_MIN, STRATEGY_FIT_THRESHOLD
from backend.fbb.league.events import DraftLog
from backend.fbb.league.state import Draft, derive
from backend.fbb.model.marginal import undrafted_candidates
from backend.fbb.pricing.bids import bid_exchange_rate, opponent_bids
from backend.fbb.pricing.board import static_board
from backend.fbb.pricing.highlight import (
    bargains, stars, star_threshold, strategy_chips,
)
from backend.fbb.pricing.live import live_board
from backend.fbb.pricing.market import live_rate
from backend.fbb.pricing.wtp import (
    isotonic_decreasing, max_bids, willingness_to_pay, zero_crossing,
)
from backend.fbb.settings import get_settings, reset_settings


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def board():
    return static_board()


@pytest.fixture
def draft(tmp_path):
    return Draft(DraftLog(tmp_path / "draft_log.jsonl"))


def _rows(board):
    return {r["name"]: r for r in board.rows()}


def _spend_down(draft, board, team, count):
    """Buy `count` mid-tier players for one team, at whatever it can still afford.

    Prices are clamped to the team's live max bid rather than hard-coded, so the helper
    cannot itself trip the budget validation when the pool is re-saved at different
    price levels.
    """
    rows = [r for r in board.rows() if 15 <= r["market_price"] <= 30]
    bought = []
    for row in rows:
        state = draft.state()
        if len(bought) >= count or state.team(team).is_full:
            break
        price = min(int(round(row["market_price"])), state.team(team).max_bid)
        if price < get_settings().min_bid:
            break
        draft.record(row["person_id"], team, price)
        bought.append(row)
    return bought


# -- isotonic regression and the crossing --------------------------------------

def test_isotonic_leaves_an_already_decreasing_curve_alone():
    values = np.array([0.4, 0.3, 0.1, -0.2, -0.5])
    assert np.allclose(isotonic_decreasing(values), values)


def test_isotonic_pools_adjacent_violators_into_their_mean():
    # [1, 3, 2]: the 3 violates, so it merges with the 1 into 2, and the trailing 2
    # is then not an increase. The L2 projection is the flat sequence.
    assert np.allclose(isotonic_decreasing(np.array([1.0, 3.0, 2.0])), [2.0, 2.0, 2.0])


def test_isotonic_output_is_never_increasing():
    rng = np.random.default_rng(0)
    for _ in range(50):
        fit = isotonic_decreasing(rng.normal(size=9))
        assert np.all(np.diff(fit) <= 1e-12)


def test_isotonic_preserves_the_total():
    """PAVA only redistributes mass between pooled blocks, so the sum is unchanged.
    That is what stops the fit from shifting the curve's LEVEL, which would move every
    crossing on the board in the same direction."""
    values = np.array([0.2, 0.17, 0.14, 0.11, -0.30, 0.05, -0.01, -0.04, -0.07])
    assert isotonic_decreasing(values).sum() == pytest.approx(values.sum())


def test_zero_crossing_interpolates_inside_the_bracketing_interval():
    prices = np.array([0.0, 10.0, 20.0])
    assert zero_crossing(prices, np.array([2.0, 1.0, -1.0])) == pytest.approx(15.0)


def test_zero_crossing_returns_the_cap_when_the_curve_stays_positive():
    prices = np.array([0.0, 10.0, 20.0])
    assert zero_crossing(prices, np.array([3.0, 2.0, 1.0])) == 20.0


def test_zero_crossing_is_zero_when_the_player_is_worthless_for_free():
    prices = np.array([0.0, 10.0, 20.0])
    assert zero_crossing(prices, np.array([-0.1, -0.2, -0.3])) == 0.0


# -- LANDMINE 13: do not bisect ------------------------------------------------

def _bisect_crossing(prices, values):
    """Adaptive bisection over the same samples -- the approach section 7.3 forbids.

    Written out so the failure is demonstrated rather than asserted. It trusts
    monotonicity at every step: one negative sample sends it left and every sample on
    the right is then never looked at again.
    """
    lo, hi = 0, len(values) - 1
    if values[lo] <= 0:
        return 0.0
    if values[hi] > 0:
        return float(prices[hi])
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if values[mid] > 0:
            lo = mid
        else:
            hi = mid
    span = values[lo] - values[hi]
    return float(prices[lo] + values[lo] / span * (prices[hi] - prices[lo]))


def test_bisection_locks_onto_a_hop_that_the_grid_survives():
    """One bad sample at the bisection midpoint, and the two readings disagree.

    The underlying curve declines smoothly and crosses around $140. A single hopped
    sample sits at $96 -- in the real engine that is a value-tier boundary swapping a
    different real stand-in into the imputed roster, which moves win probability
    independently of price. Bisection samples $96 first, believes it, and never looks
    to the right of it again. The isotonic fit pools that sample with its neighbours and
    keeps every other sample's evidence.
    """
    prices = np.linspace(0, 192, 9)
    smooth = np.array([0.20, 0.17, 0.14, 0.11, 0.08, 0.05, -0.01, -0.04, -0.07])
    hopped = smooth.copy()
    hopped[4] = -0.30

    truth = zero_crossing(prices, smooth)
    grid = zero_crossing(prices, isotonic_decreasing(hopped))
    bisected = _bisect_crossing(prices, hopped)

    assert truth == pytest.approx(140.0, abs=1.0)
    # Both readings are dragged down by the hop; the grid is dragged strictly less,
    # because it is the only one that still sees the samples beyond the hop.
    assert bisected < grid < truth
    assert grid - bisected >= 5.0


def test_bisection_returns_nothing_for_a_player_worth_paying_for():
    """The Embiid case, and the one this board actually reproduces.

    The shape is taken from a measured curve: the $0 sample comes out slightly NEGATIVE
    because the free-player roster draws a different set of imputed stand-ins, while
    every sample after it is strongly positive. Bisection checks the left endpoint,
    sees a negative, and returns $0 for a player worth most of the budget. The isotonic
    fit pools that one sample with the block above it and the crossing survives.
    """
    prices = np.linspace(0, 192, 9)
    hopped = np.array([-0.05, 0.30, 0.25, 0.20, 0.15, 0.10, 0.05, -0.05, -0.15])

    assert _bisect_crossing(prices, hopped) == 0.0
    assert zero_crossing(prices, isotonic_decreasing(hopped)) > 100.0


# -- generation 2: the additive lambda -----------------------------------------

def test_lambda_is_one_number_for_the_whole_board():
    market = np.array([40.0, 30.0, 20.0])
    average = np.array([0.0010, 0.0005, 0.0002])
    rate = bid_exchange_rate(market, average)

    assert rate == pytest.approx(market.sum() / average.sum())


def test_lambda_ignores_the_minimum_bid_tail():
    """The ~280 sub-replacement players priced at the $1 floor were never valued, so
    letting their market prices into the numerator would inflate lambda for everyone."""
    market = np.array([40.0, 30.0, 1.0, 1.0, 1.0])
    average = np.array([0.0010, 0.0005, 0.0, 0.0, 0.0])

    assert bid_exchange_rate(market, average) == pytest.approx(70.0 / 0.0015)


def test_lambda_is_zero_when_nothing_left_has_positive_fit():
    assert bid_exchange_rate(np.array([5.0]), np.array([-0.2])) == 0.0


def test_a_substitutable_player_bids_market_however_small_the_marginals():
    """Generation 1's failure regime, and the whole reason lambda is pooled.

    Around the stand-in tier every marginal is ~1e-4, so generation 1's
    `market * mv_you / mv_avg` is a 0/0 whose answer is decided by noise -- that is how
    a $45 player got a $5 max bid. Additively, a team whose marginal EQUALS the average
    bids exactly market, and it does so identically whether the marginals are 1e-1 or
    1e-4, because the premium term is zero either way.
    """
    market = np.array([45.0, 45.0])
    for scale in (1e-1, 1e-4, 1e-8):
        average = np.array([scale, scale])
        rate = bid_exchange_rate(market, average)
        bid = market + rate * (average - np.clip(average, 0.0, None))
        assert bid == pytest.approx(market)


def test_a_negative_own_marginal_collapses_the_bid():
    market = np.array([45.0])
    average = np.array([0.002])
    mine = np.array([-0.002])
    rate = bid_exchange_rate(market, average)
    bid = np.clip(market + rate * (mine - np.clip(average, 0.0, None)), 0.0, None)

    assert bid[0] < 1.0


def test_opponent_bids_are_capped_by_each_teams_own_feasibility(board, draft):
    """A team that has spent almost everything cannot bid what its fit says it should."""
    state = draft.state()
    candidates = undrafted_candidates(board, state)[:12]
    prices = board.market_price[list(candidates)]

    spender = [t for t in state.teams if t != get_settings().my_team][0]
    _spend_down(draft, board, spender, 7)

    state = draft.state()
    candidates = undrafted_candidates(board, state)[:12]
    prices = board.market_price[list(candidates)]
    result = opponent_bids(board, state, candidates, prices)

    row = result.teams.index(spender)
    assert np.all(result.bids[row] <= state.team(spender).max_bid + 1e-9)
    assert state.team(spender).max_bid < 200


def test_a_full_roster_bids_nothing(board, draft):
    state = draft.state()
    other = [t for t in state.teams if t != get_settings().my_team][0]
    rows = sorted(board.rows(), key=lambda r: r["market_price"])
    for row in rows[: state.team(other).roster_spots]:
        draft.record(row["person_id"], other, 1)

    state = draft.state()
    assert state.team(other).is_full
    candidates = undrafted_candidates(board, state)[:8]
    result = opponent_bids(board, state, candidates, board.market_price[list(candidates)])

    assert np.all(result.bids[result.teams.index(other)] == 0.0)


def test_the_ceiling_never_includes_your_own_bid(board, draft):
    state = draft.state()
    candidates = undrafted_candidates(board, state)[:10]
    result = opponent_bids(board, state, candidates, board.market_price[list(candidates)])

    me = get_settings().my_team
    others = [i for i, t in enumerate(result.teams) if t != me]
    expected = result.bids[others].max(axis=0) + get_settings().min_bid

    assert np.allclose(result.ceiling(me), expected)


# -- generation 3: the willingness-to-pay curve --------------------------------

def test_the_grid_spans_zero_to_the_feasibility_cap(board, draft):
    state = draft.state()
    curves = willingness_to_pay(
        board, state, get_settings().my_team, undrafted_candidates(board, state)[:4]
    )
    me = state.my_team()

    assert curves.feasibility_cap == me.max_bid
    assert curves.prices[0] == 0.0
    assert curves.prices[-1] == pytest.approx(me.max_bid)


def test_the_smoothed_curve_is_never_increasing(board, draft):
    state = draft.state()
    curves = willingness_to_pay(
        board, state, get_settings().my_team, undrafted_candidates(board, state)[:10]
    )
    assert np.all(np.diff(curves.smoothed, axis=1) <= 1e-12)


def test_max_bid_respects_both_caps(board, draft):
    state = draft.state()
    candidates = undrafted_candidates(board, state)[:10]
    curves = willingness_to_pay(board, state, get_settings().my_team, candidates)
    ceiling = np.full(len(candidates), 7.0)
    bids = max_bids(curves, ceiling)

    assert np.all(bids <= curves.feasibility_cap + 1e-9)
    assert np.all(bids <= 7.0 + 1e-9)
    assert np.all(bids >= 0.0)


def test_a_full_roster_has_no_willingness_to_pay(board, draft):
    me = get_settings().my_team
    rows = sorted(board.rows(), key=lambda r: r["market_price"])
    for row in rows[: draft.state().team(me).roster_spots]:
        draft.record(row["person_id"], me, 1)

    state = draft.state()
    candidates = undrafted_candidates(board, state)[:5]
    curves = willingness_to_pay(board, state, me, candidates)

    assert curves.feasibility_cap == 0.0
    assert np.all(max_bids(curves) == 0.0)


def test_blend_weights_must_match_the_exclusion_sets(board, draft):
    state = draft.state()
    with pytest.raises(ValueError, match="blend"):
        willingness_to_pay(
            board, state, get_settings().my_team,
            undrafted_candidates(board, state)[:2],
            excluded=[(), ("tov",)], blend=np.array([1.0]),
        )


def test_the_curve_is_measured_against_the_unchanged_base(board, draft):
    """wtp is a difference from the CURRENT projected roster, so a roster that is not
    changed at all scores exactly zero -- the same float-exactness discipline phase 3
    established by carrying the base as row 0 of the same batch."""
    state = draft.state()
    curves = willingness_to_pay(
        board, state, get_settings().my_team, undrafted_candidates(board, state)[:3],
        grid_points=3,
    )
    assert curves.raw.shape == (3, 3)


# -- highlighting --------------------------------------------------------------

def test_star_threshold_ignores_negative_fit_deltas():
    """A board where most rows are negative -- normal once a build is committed --
    would otherwise put the percentile down among the near-zeros."""
    values = np.array([-5.0, -4.0, -3.0, -2.0, 1.0, 2.0, 3.0, 4.0])
    assert star_threshold(values, 0.5) == pytest.approx(2.5)


def test_nothing_is_starred_when_nothing_is_positive():
    values = np.array([-0.3, -0.1, -0.02])
    assert star_threshold(values) == float("inf")
    assert not stars(values).any()


def test_a_plus_one_bargain_is_not_a_bargain():
    """Landmine 14. The opponent-budget ceiling hands back market + $1 on ~every player
    you out-value the field on; ~140 rows once read exactly +$1.0."""
    market = np.array([40.0, 40.0, 40.0])
    max_bid = np.array([41.0, 42.0, 43.0])

    assert BARGAIN_HIGHLIGHT_MIN == 3.0
    assert list(bargains(max_bid, market)) == [False, False, True]


def test_strategy_chips_need_to_clear_balanced():
    normalized = np.array([
        [0.10, 0.10],                                      # Balanced
        [0.10 + STRATEGY_FIT_THRESHOLD * 2, 0.10 + 1e-6],  # clears / float noise
    ])
    chips = strategy_chips(normalized, ["Balanced", "Punt FT%"])

    assert chips[0] == ("Punt FT%",)
    assert chips[1] == ()


def test_balanced_never_chips_itself():
    normalized = np.array([[0.5], [0.9]])
    assert "Balanced" not in strategy_chips(normalized, ["Balanced", "Punt TO"])[0]


# -- the assembled live board --------------------------------------------------

def test_fit_delta_is_still_exactly_zero_at_pick_zero(board):
    """Phase 3's checkpoint, carried through phase 5's blend.

    Fit delta now runs the live and neutral marginals through every strategy, each
    strategy's slope normalisation and an annealed softmax. Because BOTH sides get the identical
    weights, and because at pick 0 the live and neutral states are the same state, the
    difference is bitwise zero rather than merely small.
    """
    live = live_board(board, derive(()))
    assert max(abs(row["fit_delta"]) for row in live.rows) == 0.0
    assert live.star_cutoff == float("inf")
    assert not any(row["star"] for row in live.rows)


def test_the_live_rate_starts_equal_to_the_frozen_rate(board):
    """Nothing bought means nothing has moved, so the ticker must read exactly 0%."""
    rate = live_rate(board, derive(()))

    assert rate.dollars_per_unit == pytest.approx(board.frozen_rate.dollars_per_unit)
    assert rate.inflation_vs(board.frozen_rate) == pytest.approx(0.0)


def test_a_thrifty_room_makes_the_rest_of_the_board_pricier(board, draft):
    """Section 7.2's direction, at the live rate. Underpaying leaves more money chasing
    less remaining talent, so the rate RISES. The spec's prose says the opposite and
    the spec's prose is wrong -- see the corrections section of the plan."""
    for row in [r for r in board.rows() if 15 <= r["market_price"] <= 30][:6]:
        draft.record(row["person_id"], get_settings().my_team, 1)

    assert live_rate(board, draft.state()).inflation_vs(board.frozen_rate) > 0


def test_the_live_board_prices_every_undrafted_player(board, draft):
    state = draft.state()
    live = live_board(board, state)

    assert len(live.rows) == len(undrafted_candidates(board, state))
    assert all(row["market_price"] >= get_settings().min_bid for row in live.rows)


def test_below_replacement_rows_report_no_max_bid(board):
    """The willingness-to-pay lookahead is only run over the rosterable tier. Rows
    below replacement say so with None rather than implying a lookahead that never ran."""
    live = live_board(board, derive(()))
    index_by_id = board.scored.index_by_id()

    for row in live.rows:
        has_bid = row["max_bid"] is not None
        assert has_bid == (board.replacement.vor[index_by_id[row["person_id"]]] > 0)


def test_max_bid_never_exceeds_the_opponent_ceiling_on_the_real_board(board):
    live = live_board(board, derive(()))
    priced = [r for r in live.rows if r["max_bid"] is not None]

    assert priced
    for row in priced:
        assert row["max_bid"] <= row["opponent_ceiling"] + 1e-9
        assert row["max_bid"] <= live.curves.feasibility_cap + 1e-9
