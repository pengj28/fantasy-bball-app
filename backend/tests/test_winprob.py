"""Category win probability and the threshold objective.

Section 13.1 requires two of these by name: `P(A beats B) + P(B beats A) = 1` per
category, and the Poisson-binomial tail matching brute-force enumeration. The rest pin
down the property the whole system is built on -- that maximising `P(>= majority)` is NOT the
same as maximising `sum(p_c)`, which is where punting and diminishing returns come from --
and, since phase 14, that correlated categories are handled by conditioning the DP on one
shared factor without disturbing anything the DP alone guaranteed.
"""
from __future__ import annotations

import itertools

import numpy as np
import pytest

from scipy.special import ndtr

from backend.fbb.model.variance import CovarianceFit, NOISE_COORDS, weekly_covariance
from backend.fbb.model.winprob import (
    category_moments, category_win_probability, contributions, matchup_grid,
    negated_mask, poisson_binomial_slopes, poisson_binomial_tail,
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


#: A deliberately plain fit for tests that check algebra rather than calibration: Poisson
#: noise, no correlation between stats, no projection error, nothing replaceable. Under it
#: every number below can be worked out by hand.
PLAIN_FIT = CovarianceFit(
    dispersion=np.ones(len(NOISE_COORDS)),
    correlation=np.eye(len(NOISE_COORDS)),
    carry_forward_error=np.zeros((12, 12)),
    projection_skill=1.0,
    replaceable_share=0.0,
    drift_error=np.zeros((12, 12)),
)


def _layout(players, fit=None):
    return contributions(
        weekly_covariance(players, replacement=None, fit=fit),
        counting_categories=COUNTING_CATEGORIES,
        percentage_categories=PERCENTAGE_CATEGORIES,
    )


def _diagonal(var):
    """(..., C) variances -> (..., C, C) covariance with no correlation."""
    var = np.asarray(var, dtype=float)
    return var[..., :, None] * np.eye(var.shape[-1])


def _correlated(n, rho, scale=1.0):
    """Equicorrelated covariance: every pair of categories correlated at `rho`."""
    return scale * ((1 - rho) * np.eye(n) + rho * np.ones((n, n)))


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


# -- the correlated matchup ----------------------------------------------------

def test_with_no_correlation_the_grid_is_the_independent_dp():
    """The factor construction has the right limit: no correlation gives zero loadings,
    and the matchup is exactly the Poisson-binomial tail of Phi(z) -- the pre-phase-13
    model, to rounding."""
    rng = np.random.default_rng(3)
    mu_a, mu_b = rng.normal(0, 2, (2, 7, N_CATEGORIES))
    var_a, var_b = rng.uniform(1, 4, (2, 7, N_CATEGORIES))
    negated = negated_mask(ALL_CATEGORIES)
    grid = matchup_grid(mu_a, _diagonal(var_a), mu_b, _diagonal(var_b), negated)

    p = category_win_probability(mu_a, _diagonal(var_a), mu_b, _diagonal(var_b), negated)
    assert grid.matchup() == pytest.approx(poisson_binomial_tail(p), abs=1e-12)


def test_the_factor_never_moves_a_categorys_own_probability():
    """Correlation changes WHICH categories fall together, never how often each one
    does. `category` is exactly Phi(z); the quadrature reproduces it from the conditionals."""
    n = 9
    mu_a = np.linspace(-1.0, 1.0, n)
    cov = _correlated(n, 0.5, scale=2.0)
    grid = matchup_grid(mu_a, cov, np.zeros(n), cov, np.zeros(n, dtype=bool))

    assert grid.category == pytest.approx(ndtr(mu_a / 2.0))
    assert grid.conditional.T @ grid.weights == pytest.approx(grid.category, abs=1e-3)


def test_correlated_categories_pull_a_matchup_toward_its_category_odds():
    """Nine categories each won 60% of the time. Independent, a majority comes up 73% of
    the time -- the threshold's amplification. If the nine moved as one, it would be 60%.
    Real categories sit between, and the more they move together the less the threshold
    amplifies: this is the measured overconfidence phase 14 removed."""
    n = 9
    z = 0.2533  # Phi(z) = 0.6
    negated = np.zeros(n, dtype=bool)
    answers = []
    for rho in (0.0, 0.3, 0.6):
        cov = _correlated(n, rho, scale=0.5)
        grid = matchup_grid(np.full(n, z), cov, np.zeros(n), cov, negated)
        assert grid.category == pytest.approx(np.full(n, 0.6), abs=1e-4)
        answers.append(float(grid.matchup(threshold=5)))
    independent = poisson_binomial_tail(np.full(n, float(ndtr(z))), 5)
    assert answers[0] == pytest.approx(independent)
    assert answers[0] > answers[1] > answers[2] > 0.6


def test_the_grid_agrees_with_brute_force_multivariate_normal_sampling():
    """Against the exact quantity -- draw the nine differences jointly and count -- on a
    correlation structure shaped like a real roster's: a big positive block, TO pulling
    the other way, the percentages nearly independent."""
    rng = np.random.default_rng(11)
    n = 9
    loadings = np.array([0.15, 0.1, 0.55, 0.7, 0.6, 0.55, 0.4, 0.35, -0.5])
    corr = np.outer(loadings, loadings)
    np.fill_diagonal(corr, 1.0)
    z = rng.normal(0, 0.6, (6, n))
    grid = matchup_grid(z, corr / 2, np.zeros(n), corr / 2, np.zeros(n, dtype=bool))

    draws = rng.multivariate_normal(np.zeros(n), corr, size=400_000)
    for i in range(len(z)):
        exact = ((draws + z[i] > 0).sum(axis=1) >= 5).mean()
        assert grid.matchup(threshold=5)[i] == pytest.approx(exact, abs=0.01)


def test_matchups_are_complementary_under_correlation():
    """P(A takes the majority) + P(B takes it) = 1, exactly: both directions share one
    correlation matrix and the quadrature is symmetric. An odd category count makes a
    drawn matchup impossible, which is the other half of why this holds."""
    rng = np.random.default_rng(5)
    mu_a, mu_b = rng.normal(0, 1, (2, N_CATEGORIES))
    A = rng.normal(size=(N_CATEGORIES, N_CATEGORIES))
    cov_a = A @ A.T / N_CATEGORIES + np.eye(N_CATEGORIES)
    cov_b = cov_a * 1.3
    negated = negated_mask(ALL_CATEGORIES)

    # A MAJORITY of this fixture's width, stated: the live threshold belongs to the
    # league's category count, which need not be this one.
    majority = N_CATEGORIES // 2 + 1
    forward = matchup_grid(mu_a, cov_a, mu_b, cov_b, negated).matchup(threshold=majority)
    reverse = matchup_grid(mu_b, cov_b, mu_a, cov_a, negated).matchup(threshold=majority)
    assert forward + reverse == pytest.approx(1.0, abs=1e-12)


def test_excluding_categories_concedes_them():
    n = N_CATEGORIES
    cov = _correlated(n, 0.3)
    grid = matchup_grid(np.full(n, 1.2), cov, np.zeros(n), cov, np.zeros(n, dtype=bool))
    mask = np.array([True, True] + [False] * (n - 2))

    conceded = grid.matchup(mask)
    assert conceded < grid.matchup(None)
    # Identical to zeroing those categories in every conditional by hand.
    by_hand = poisson_binomial_tail(
        np.where(mask, 0.0, grid.conditional), get_settings().categories_to_win
    ) @ grid.weights
    assert conceded == pytest.approx(by_hand)


def test_a_majority_of_contested_equals_the_same_majority_with_punts_zeroed():
    """Section 6 says "P(>= majority of contested)"; section 5.3 says "zero them before
    the DP". They are the same quantity, because a conceded category contributes zero
    wins -- and note the threshold does NOT drop when you concede. Punting two of eleven
    still needs six wins, out of nine categories instead of eleven. That is the whole
    cost of a punt, and a test that lowered the threshold alongside the mask would assert
    punting away for free."""
    contested = N_CATEGORIES - 2
    mu = np.array([1.3] * contested + [-0.25, -0.25])
    var = np.ones(N_CATEGORIES) / 2
    negated = np.zeros(N_CATEGORIES, dtype=bool)
    mask = np.array([False] * contested + [True, True])
    full = matchup_grid(mu, _diagonal(var), np.zeros(N_CATEGORIES), _diagonal(var), negated)
    assert full.matchup(mask) == pytest.approx(poisson_binomial_tail(
        ndtr(mu[:contested]), get_settings().categories_to_win
    ))


def test_slopes_are_the_derivative_per_unit_of_category_probability():
    """`slopes` is what the punt layer normalises by, so it has to BE a derivative.
    Checked against a finite difference: nudge one category's mean, divide the change in
    P(matchup) by the change in that category's own win probability."""
    n = 9
    rng = np.random.default_rng(2)
    mu = rng.normal(0, 0.7, n)
    cov = _correlated(n, 0.35, scale=0.5)
    negated = np.zeros(n, dtype=bool)
    grid = matchup_grid(mu, cov, np.zeros(n), cov, negated)
    slopes = grid.slopes()

    h = 1e-5
    for c in (0, 4, 8):
        bumped = mu.copy()
        bumped[c] += h
        moved = matchup_grid(bumped, cov, np.zeros(n), cov, negated)
        numeric = (moved.matchup() - grid.matchup()) / (moved.category[c] - grid.category[c])
        assert slopes[c] == pytest.approx(numeric, rel=1e-3)


def test_slopes_reduce_to_the_dp_slopes_when_independent():
    rng = np.random.default_rng(4)
    mu = rng.normal(0, 1, N_CATEGORIES)
    var = np.ones(N_CATEGORIES)
    grid = matchup_grid(mu, _diagonal(var), np.zeros(N_CATEGORIES), _diagonal(var),
                        np.zeros(N_CATEGORIES, dtype=bool))
    assert grid.slopes() == pytest.approx(poisson_binomial_slopes(grid.category), abs=1e-10)


def test_conceded_categories_have_zero_slope():
    cov = _correlated(N_CATEGORIES, 0.3)
    grid = matchup_grid(np.zeros(N_CATEGORIES), cov, np.zeros(N_CATEGORIES), cov,
                        np.zeros(N_CATEGORIES, dtype=bool))
    mask = np.array([True] + [False] * (N_CATEGORIES - 1))
    assert grid.slopes(mask)[0] == 0.0
    assert (grid.slopes(mask)[1:] > 0).all()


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

    forward = category_win_probability(mu_a, _diagonal(var_a), mu_b, _diagonal(var_b), negated)
    reverse = category_win_probability(mu_b, _diagonal(var_b), mu_a, _diagonal(var_a), negated)
    assert forward + reverse == pytest.approx(np.ones(N_CATEGORIES))


def test_equal_teams_are_coin_flips():
    mu = np.array([0.5, 0.8, 3.0])
    var = _diagonal(np.full(3, 2.0))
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
    var = _diagonal(np.full(N_CATEGORIES, 4.0))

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
    var = np.zeros((3, 3))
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


def test_counting_categories_carry_their_covariance_into_the_team():
    """The schedule term is one random game count per player, so a player's PTS and REB
    move together; that covariance must survive aggregation, positive and additive.
    (Counting categories only: a percentage is a ratio of team sums and is not.)"""
    players = [make_player(pts=25.0, reb=10.0), make_player(pts=12.0, reb=3.0)]
    layout = _layout(players)
    i = layout.categories.index("pts")
    j = layout.categories.index("reb")

    _, one = category_moments(layout.totals([0]), layout)
    _, two = category_moments(layout.totals([1]), layout)
    _, both = category_moments(layout.totals([0, 1]), layout)
    counting = [layout.categories.index(c) for c in layout.counting_categories]
    block = np.ix_(counting, counting)
    assert one[i, j] > 0
    assert both[block] == pytest.approx(one[block] + two[block])


def test_percentage_variance_is_binomial_when_every_shooter_shoots_the_team_rate():
    """Phase 12's S4 term, now derived rather than bolted on. When every shooter shoots
    the team rate, schedule and attempt-volume noise move makes and attempts in exact
    proportion and cancel in the ratio, leaving only shooting luck:
    Var(FG%) = sum E[G] fga p (1 - p) / A^2. Make the two shooters different and the
    cancellation fails, so the variance has to grow."""
    same = [make_player(fgm=5.0, fga=10.0), make_player(fgm=10.0, fga=20.0)]
    layout = _layout(same, fit=PLAIN_FIT)
    k = layout.categories.index("fg_pct")
    _, cov = category_moments(layout.totals([0, 1]), layout)

    games = 3.28                                 # gp = 82: every scheduled game
    attempts = games * 30.0
    binomial = games * 30.0 * 0.5 * 0.5 / attempts**2
    assert cov[k, k] == pytest.approx(binomial)

    # .650 on 10 and .425 on 20: the same 15-of-30 team line, different shooters.
    mixed = [make_player(fgm=6.5, fga=10.0), make_player(fgm=8.5, fga=20.0)]
    layout = _layout(mixed, fit=PLAIN_FIT)
    _, cov_mixed = category_moments(layout.totals([0, 1]), layout)
    luck_only = games * (10.0 * 0.65 * 0.35 + 20.0 * 0.425 * 0.575) / attempts**2
    assert cov_mixed[k, k] > luck_only * 1.05


def test_fgmi_is_derived_from_the_raw_stats_it_is_made_of():
    """Field goals missed is fga - fgm, mean AND covariance -- never a stored column."""
    layout = contributions(
        weekly_covariance([make_player(fgm=7.0, fga=16.0)], replacement=None),
        counting_categories=("pts", "fgmi"),
        percentage_categories=("fg_pct",),
    )
    mu, cov = category_moments(layout.totals([0]), layout)
    assert mu[layout.categories.index("fgmi")] == pytest.approx(3.28 * 9.0)
    assert cov[layout.categories.index("fgmi")].sum() != 0.0

