"""Category win probability and the Poisson-binomial threshold objective.

Section 13.1 requires two of these by name: `P(A beats B) + P(B beats A) = 1` per
category, and the Poisson-binomial tail matching brute-force enumeration. The rest pin
down the property the whole system is built on -- that maximising `P(>= majority)` is NOT the
same as maximising `sum(p_c)`, which is where punting and diminishing returns come from.
"""
from __future__ import annotations

import itertools

import numpy as np
import pytest

from backend.fbb.model.variance import weekly_stats
from backend.fbb.model.winprob import (
    category_moments, category_win_probability, contributions,
    matchup_win_probability, negated_mask, poisson_binomial_tail,
)
from backend.fbb.settings import (
    ALL_CATEGORIES, COUNTING_CATEGORIES, PERCENTAGE_CATEGORIES, get_settings,
)
from backend.tests.conftest import make_player

# Fixture width and threshold are DERIVED, never written as 9 and 5. These tests were
# originally sized by hand, and when the league went to eleven categories the hand-sized
# ones failed against a live threshold that had correctly moved to six -- the fixtures
# were wrong, not the engine. Deriving them means the next category change is a settings
# edit rather than a test-rewriting exercise.
N_CATEGORIES = len(ALL_CATEGORIES)


def _layout(players, availability=None):
    return contributions(weekly_stats(players, availability=availability))


# -- the Poisson-binomial DP ---------------------------------------------------

def _brute_force_tail(p, threshold):
    """Enumerate all 2^n outcomes. Tractable at n = 9 (512) and n = 11 (2048)."""
    total = 0.0
    n = len(p)
    for bits in itertools.product([0, 1], repeat=n):
        if sum(bits) < threshold:
            continue
        prob = 1.0
        for bit, p_c in zip(bits, p):
            prob *= p_c if bit else (1 - p_c)
        total += prob
    return total


@pytest.mark.parametrize("n, threshold", [(9, 5), (11, 6)])
def test_poisson_binomial_matches_brute_force_enumeration(n, threshold):
    """Section 13.1's named test. Enumerable at both league shapes."""
    rng = np.random.default_rng(0)
    for _ in range(12):
        p = rng.uniform(0.05, 0.95, size=n)
        assert poisson_binomial_tail(p, threshold) == pytest.approx(
            _brute_force_tail(p, threshold)
        )


def test_poisson_binomial_handles_certainty_and_impossibility():
    assert poisson_binomial_tail(np.ones(9), 5) == pytest.approx(1.0)
    assert poisson_binomial_tail(np.zeros(9), 5) == pytest.approx(0.0)
    # Exactly five certain wins clears a five-category threshold.
    p = np.array([1.0] * 5 + [0.0] * 4)
    assert poisson_binomial_tail(p, 5) == pytest.approx(1.0)
    assert poisson_binomial_tail(p, 6) == pytest.approx(0.0)


@pytest.mark.parametrize("n, threshold", [(9, 5), (11, 6)])
def test_all_coin_flips_gives_the_symmetric_answer(n, threshold):
    """n fair coins, majority threshold: exactly one half by symmetry.

    Holds at 9 and at 11 because both are ODD -- a drawn matchup is impossible, so the
    two sides' win probabilities partition 1.0 exactly. An even category count would
    break this, which is why `LeagueSettings.validate` refuses one.
    """
    assert poisson_binomial_tail(np.full(n, 0.5), threshold) == pytest.approx(0.5)


@pytest.mark.parametrize("n, threshold", [(9, 5), (11, 6)])
def test_the_dp_vectorises_over_leading_axes(n, threshold):
    """A (candidates, opponents) grid must cost n array ops, not C*O separate DPs."""
    rng = np.random.default_rng(1)
    p = rng.uniform(0.1, 0.9, size=(4, 3, n))
    batched = poisson_binomial_tail(p, threshold)
    assert batched.shape == (4, 3)
    for i in range(4):
        for j in range(3):
            assert batched[i, j] == pytest.approx(
                poisson_binomial_tail(p[i, j], threshold)
            )


def test_threshold_objective_is_not_the_sum_of_probabilities():
    """The crux of section 4.2, as an assertion rather than a claim.

    Two rosters with the SAME sum of category win probabilities can have very different
    P(>=majority). The concentrated one -- near-locks plus outright concessions -- beats
    the uniformly mediocre one, which is exactly why punting emerges as optimal without
    being hard-coded anywhere.

    Checked at both league shapes. The 11-category case is the sharper one: conceding 4
    of 11 to lock 7 is a bigger edge than conceding 3 of 9 to lock 6, which is the
    measured reason punting got stronger when the league added PF and FGMI.
    """
    # 9 categories, >=5: sum 6.3 either way
    spread9 = np.full(9, 6.3 / 9)
    punted9 = np.array([0.95] * 6 + [0.2] * 3)
    assert spread9.sum() == pytest.approx(punted9.sum())
    assert poisson_binomial_tail(punted9, 5) > poisson_binomial_tail(spread9, 5)

    # 11 categories, >=6: sum 7.45 either way
    spread11 = np.full(11, 7.45 / 11)
    punted11 = np.array([0.95] * 7 + [0.2] * 4)
    assert spread11.sum() == pytest.approx(punted11.sum())
    assert poisson_binomial_tail(punted11, 6) > poisson_binomial_tail(spread11, 6)

    # and the edge is bigger at 11 than at 9 -- the punt lift the rule change created
    lift9 = poisson_binomial_tail(punted9, 5) - poisson_binomial_tail(spread9, 5)
    lift11 = poisson_binomial_tail(punted11, 6) - poisson_binomial_tail(spread11, 6)
    assert lift11 > lift9


def test_pushing_a_coin_flip_beats_padding_a_lock():
    """Diminishing returns: the same probability mass is worth far more where the
    outcome is in doubt. This is what makes marginal value context-dependent."""
    base = np.array([0.95, 0.95, 0.95, 0.95, 0.5, 0.2, 0.2, 0.2, 0.2])

    lift_coinflip = base.copy()
    lift_coinflip[4] += 0.2
    lift_lock = base.copy()
    lift_lock[0] = min(1.0, lift_lock[0] + 0.2)

    gain_coinflip = poisson_binomial_tail(lift_coinflip, 5) - poisson_binomial_tail(base, 5)
    gain_lock = poisson_binomial_tail(lift_lock, 5) - poisson_binomial_tail(base, 5)
    assert gain_coinflip > gain_lock


def test_excluding_categories_concedes_them():
    p = np.full(N_CATEGORIES, 0.8)
    mask = np.array([True, True] + [False] * (N_CATEGORIES - 2))
    conceded = matchup_win_probability(p, mask)

    # Identical to zeroing those categories by hand.
    by_hand = poisson_binomial_tail(
        np.where(mask, 0.0, p), get_settings().categories_to_win
    )
    assert conceded == pytest.approx(by_hand)
    assert conceded < matchup_win_probability(p, None)


def test_a_majority_of_contested_equals_the_same_majority_with_punts_zeroed():
    """Section 6 says "P(>= majority of contested)"; section 5.3 says "zero them before
    the DP". They are the same quantity, because a conceded category contributes zero
    wins -- and note the threshold does NOT drop when you concede. Punting two of eleven
    still needs six wins, out of nine categories instead of eleven. That is the whole
    cost of a punt, and a test that lowered the threshold alongside the mask would assert
    punting away for free."""
    contested = N_CATEGORIES - 2
    p = np.array([0.9] * contested + [0.4, 0.4])
    mask = np.array([False] * contested + [True, True])
    assert matchup_win_probability(p, mask) == pytest.approx(
        poisson_binomial_tail(p[:contested], get_settings().categories_to_win)
    )


def test_threshold_clamps_when_categories_are_reduced():
    """A settings edit must not ask for more wins than there are categories."""
    assert poisson_binomial_tail(np.ones(3), 5) == pytest.approx(1.0)


# -- category win probability --------------------------------------------------

def test_win_probabilities_are_complementary():
    """Section 13.1's named test: P(A beats B) + P(B beats A) = 1."""
    rng = np.random.default_rng(0)
    mu_a = rng.uniform(1.0, 100.0, N_CATEGORIES)
    mu_b = rng.uniform(1.0, 100.0, N_CATEGORIES)
    var_a = np.full(N_CATEGORIES, 4.0)
    var_b = np.full(N_CATEGORIES, 6.0)
    negated = negated_mask(PERCENTAGE_CATEGORIES + COUNTING_CATEGORIES)

    forward = category_win_probability(mu_a, var_a, mu_b, var_b, negated)
    reverse = category_win_probability(mu_b, var_b, mu_a, var_a, negated)
    assert forward + reverse == pytest.approx(np.ones(N_CATEGORIES))


def test_equal_teams_are_coin_flips():
    mu = np.array([0.5, 0.8, 3.0])
    var = np.full(3, 2.0)
    negated = np.zeros(3, dtype=bool)
    assert category_win_probability(mu, var, mu, var, negated) == pytest.approx(
        np.full(3, 0.5)
    )


def test_turnovers_are_negated_in_the_matchup():
    """More turnovers must LOSE the category. The sign flip lives at a named step."""
    categories = PERCENTAGE_CATEGORIES + COUNTING_CATEGORIES
    negated = negated_mask(categories)
    j = categories.index("tov")

    mu_a = np.zeros(N_CATEGORIES); mu_a[j] = 20.0        # I turn it over more
    mu_b = np.zeros(N_CATEGORIES); mu_b[j] = 10.0
    var = np.full(N_CATEGORIES, 4.0)

    p = category_win_probability(mu_a, var, mu_b, var, negated)
    assert p[j] < 0.5

    # Every negated category flips the same way, at the same named step. Fouls and missed
    # field goals joined TO in the 11-category league and none of them is special-cased.
    for negative in ("pf", "fgmi"):
        k = categories.index(negative)
        more = np.zeros(N_CATEGORIES); more[k] = 20.0
        less = np.zeros(N_CATEGORIES); less[k] = 10.0
        assert category_win_probability(more, var, less, var, negated)[k] < 0.5


def test_zero_variance_is_a_tie_not_a_division_by_zero():
    """A category nobody on either side attempts -- no free throws at all."""
    mu = np.zeros(3)
    var = np.zeros(3)
    p = category_win_probability(mu, var, mu, var, np.zeros(3, dtype=bool))
    assert p == pytest.approx(np.full(3, 0.5))
    assert np.isfinite(p).all()


# -- team aggregation ----------------------------------------------------------

def test_team_totals_are_sums_over_the_lineup():
    players = [make_player(pts=20.0), make_player(pts=10.0), make_player(pts=5.0)]
    layout = _layout(players)
    j = layout.n_percentage + layout.counting_categories.index("pts")

    mu_all, _ = category_moments(layout.totals([0, 1, 2]), layout)
    mu_two, _ = category_moments(layout.totals([0, 1]), layout)
    assert mu_all[j] > mu_two[j]
    assert mu_all[j] == pytest.approx(
        category_moments(layout.totals([0]), layout)[0][j]
        + category_moments(layout.totals([1]), layout)[0][j]
        + category_moments(layout.totals([2]), layout)[0][j]
    )


def test_a_percentage_category_is_a_ratio_of_sums_not_a_mean_of_rates():
    """The whole reason the schema stores makes and attempts. A high-volume 40% shooter
    must drag a team's aggregate down further than a low-volume one, and averaging the
    two players' percentages would miss that entirely."""
    efficient = make_player(fgm=5.0, fga=10.0)          # .500 on 10 attempts
    volume_chucker = make_player(fgm=8.0, fga=20.0)     # .400 on 20 attempts
    layout = _layout([efficient, volume_chucker])
    j = layout.percentage_categories.index("fg_pct")

    mu, _ = category_moments(layout.totals([0, 1]), layout)
    assert mu[j] == pytest.approx(13.0 / 30.0)          # ratio of sums
    assert mu[j] != pytest.approx((0.5 + 0.4) / 2)      # not a mean of rates


def test_adding_a_player_moves_numerator_and_denominator_together():
    starter = make_player(fgm=5.0, fga=10.0)
    layout = _layout([starter, make_player(fgm=0.9, fga=1.0)])
    j = layout.percentage_categories.index("fg_pct")

    alone, _ = category_moments(layout.totals([0]), layout)
    with_sniper, _ = category_moments(layout.totals([0, 1]), layout)
    assert with_sniper[j] > alone[j]
    # A 90% shooter on one attempt barely moves a team shooting 10 -- volume decides.
    assert with_sniper[j] - alone[j] < 0.05


def test_an_empty_lineup_contributes_nothing():
    layout = _layout([make_player()])
    mu, var = category_moments(layout.totals([]), layout)
    assert np.all(mu == 0.0) and np.all(var == 0.0)
