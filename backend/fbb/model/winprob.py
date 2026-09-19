"""Category win probability and the threshold objective.

Two ideas, and the second one is the crux of the whole system.

CATEGORY WIN PROBABILITY (section 4.1). A team's weekly total in a category is a sum over
its active players' contributions, so by the CLT it is approximately Normal:

    diff_c   = mu_c(T) - mu_c(O)
    var_c    = sum_{q in T} tau_c(q)^2 + sum_{q in O} tau_c(q)^2
    P(win c) = Phi( diff_c / sqrt(var_c) )        # sign flipped for TO

THE THRESHOLD OBJECTIVE (section 4.2). A matchup is won by taking >=6 of 11 categories, so
the number of categories won is Poisson-binomial -- independent Bernoullis with DIFFERENT
p -- and is computed exactly by an 11-step DP. **Maximising sum(p_c) is not the same thing**,
and the difference is where the system's behaviour comes from:

  * diminishing returns once p_c -> 1 (a category you already win is worth nothing more)
  * huge value in pushing a coin flip from 0.50 to 0.75
  * PUNTING emerges automatically as optimal, rather than being hard-coded -- conceding
    4-5 categories to push the other 6-7 toward certainty genuinely maximises P(>=6)

Everything is vectorised over a whole `(candidates, opponents, categories)` batch. The DP
is 11 vectorised steps over the batch, not `candidates x opponents` separate DPs.

ADDITIVITY IS WHY THIS IS FAST. Every quantity a team needs -- summed means, summed
variances, summed makes, summed attempts, summed shooting variance -- is a SUM over the
players in the lineup. So a player is one row of additive numbers, a team is the sum of
its rows, and swapping one player for another is a single vectorised subtract-and-add.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np
from scipy.special import ndtr

from ..settings import NEGATED_CATEGORIES, get_settings
from .variance import WeeklyStats


@dataclass(frozen=True)
class Contributions:
    """Per-player additive weekly quantities, laid out as one matrix.

    Column layout, in order: counting means, counting variances, percentage makes,
    percentage attempts, percentage shooting variances, then the three schedule-
    composition accumulators (`m^2 V`, `m a V`, `a^2 V`) per percentage category. Keeping
    them in a single array means building a team is `values[lineup].sum(axis=0)` and
    swapping a player is a subtract-and-add, both of which vectorise over a whole
    candidate batch.

    Every block is a PLAIN SUM over players, including the three added in phase 12's S4.
    That is the property the whole layer rests on, and it is why a variance term that
    looks irreducibly team-level costs three columns rather than a rewrite.
    """

    #: (n_players, width)
    values: np.ndarray

    counting_categories: tuple[str, ...]
    percentage_categories: tuple[str, ...]

    @property
    def n_counting(self) -> int:
        return len(self.counting_categories)

    @property
    def n_percentage(self) -> int:
        return len(self.percentage_categories)

    @property
    def categories(self) -> tuple[str, ...]:
        """Percentage first, then counting -- matching `ScoredPool.categories`."""
        return self.percentage_categories + self.counting_categories

    def totals(self, lineup: Sequence[int]) -> np.ndarray:
        """(width,) summed contribution of a set of players."""
        if len(lineup) == 0:
            return np.zeros(self.values.shape[1])
        return self.values[np.asarray(lineup, dtype=int)].sum(axis=0)


def contributions(weekly: WeeklyStats) -> Contributions:
    """Pack weekly per-player stats into the additive matrix.

    The weekly stats passed here should carry REAL availability (`gp/82`), not the
    generic playing week the G-score layer uses: a projected roster is about expected
    production, so a player who misses a third of the season contributes a third less.
    Section 4.5 puts availability in the live layer exactly here, and linearly.
    """
    return Contributions(
        values=np.concatenate(
            [
                weekly.counting_mean,
                weekly.counting_var,
                weekly.pct_makes,
                weekly.pct_attempts,
                weekly.pct_makes_var,
                weekly.pct_sched_mm,
                weekly.pct_sched_ma,
                weekly.pct_sched_aa,
            ],
            axis=1,
        ),
        counting_categories=weekly.counting_categories,
        percentage_categories=weekly.percentage_categories,
    )


def category_moments(
    totals: np.ndarray, layout: Contributions
) -> tuple[np.ndarray, np.ndarray]:
    """Split summed contributions into per-category mean and variance.

    Counting categories are already means and variances of a sum. Percentage categories
    are not: the team's figure is a RATIO of sums, `sum(makes)/sum(attempts)`, which is
    exactly why adding a player shifts numerator and denominator together and why the
    projection schema refuses to store a bare percentage.

    A percentage carries TWO variances, and phase 12's S4 added the second:

      shooting    `Var(sum makes) / D^2`, with attempts held deterministic. Shooting luck
                  at a fixed number of attempts.
      schedule    `(S1 - 2 P S2 + P^2 S3) / D^2`. Which of your shooters happened to play
                  four games this week and which played two. Zero exactly when every
                  player shoots the team rate, and largest when they differ most -- which
                  is why FT% carries more of it than FG%.

    They add because the two mechanisms are independent given the week's game counts.

    NOT MODELLED, and worth naming rather than burying: the same `G_i` drives a player's
    counting totals, so schedule shocks correlate the percentage categories WITH the
    counting ones. The Poisson-binomial DP above assumes categories independent, so that
    dependence is unrepresented here. It is the category-covariance item on phase 12's
    secondary list, not this one.
    """
    n_c, n_p = layout.n_counting, layout.n_percentage
    counting_mean = totals[..., 0:n_c]
    counting_var = totals[..., n_c:2 * n_c]
    makes = totals[..., 2 * n_c:2 * n_c + n_p]
    attempts = totals[..., 2 * n_c + n_p:2 * n_c + 2 * n_p]
    makes_var = totals[..., 2 * n_c + 2 * n_p:2 * n_c + 3 * n_p]
    sched_mm = totals[..., 2 * n_c + 3 * n_p:2 * n_c + 4 * n_p]
    sched_ma = totals[..., 2 * n_c + 4 * n_p:2 * n_c + 5 * n_p]
    sched_aa = totals[..., 2 * n_c + 5 * n_p:2 * n_c + 6 * n_p]

    safe = np.where(attempts > 0, attempts, 1.0)
    pct_mean = np.where(attempts > 0, makes / safe, 0.0)
    # Clipped at zero only against float cancellation: the quadratic form is a sum of
    # squares and cannot be negative in exact arithmetic, but `S1 - 2 P S2 + P^2 S3`
    # evaluates it in a form that can land a few ulps below zero when every shooter sits
    # at the team rate -- which is precisely the case it is supposed to send to zero.
    sched_var = np.maximum(
        sched_mm - 2.0 * pct_mean * sched_ma + pct_mean**2 * sched_aa, 0.0
    )
    pct_var = np.where(attempts > 0, (makes_var + sched_var) / safe**2, 0.0)

    return (
        np.concatenate([pct_mean, counting_mean], axis=-1),
        np.concatenate([pct_var, counting_var], axis=-1),
    )


def negated_mask(categories: Sequence[str]) -> np.ndarray:
    """True where lower is better. TO is the only one, but the sign lives at a named
    step rather than being buried in a subtraction somewhere."""
    return np.array([c in NEGATED_CATEGORIES for c in categories], dtype=bool)


def category_win_probability(
    mu_a: np.ndarray, var_a: np.ndarray,
    mu_b: np.ndarray, var_b: np.ndarray,
    negated: np.ndarray,
) -> np.ndarray:
    """P(team A beats team B) per category, broadcasting over any leading axes.

    `ndtr` is scipy's vectorised standard normal CDF; bare NumPy has no vectorised Phi,
    and calling a scalar one inside a loop is what makes this layer slow.
    """
    diff = mu_a - mu_b
    diff = np.where(negated, -diff, diff)

    var = var_a + var_b
    # A category where nobody on either side does anything -- no free throws attempted
    # at all, say -- is a genuine tie, not a division by zero.
    safe = np.where(var > 0, var, 1.0)
    return np.where(var > 0, ndtr(diff / np.sqrt(safe)), 0.5)


def poisson_binomial_tail(p: np.ndarray, threshold: int | None = None) -> np.ndarray:
    """P(at least `threshold` successes) for independent Bernoullis with different p.

    The DP carries the full distribution over "how many categories did we win":

        dist[0] = 1
        for each category c:  dist'[j] = dist[j]*(1 - p_c) + dist[j-1]*p_c

    `p` has shape `(..., n_categories)` and the leading axes are carried through
    untouched, so a whole `(candidates, opponents)` grid costs 11 array operations.
    """
    n = p.shape[-1]
    if threshold is None:
        # Read at CALL time, never captured at import: the threshold is a majority of the
        # ACTIVE category set, so a Settings-tab edit has to move it. A module-level
        # constant here is exactly the bug the repo's settings rule exists to prevent --
        # and it bit for real when the league went from 9 categories to 11.
        threshold = get_settings().categories_to_win
    # A caller may still pass a batch with fewer columns than the league has categories
    # (a punt mask is applied to the full width, but tests and the harness build narrower
    # grids), so the clamp stays.
    threshold = min(threshold, n)

    dist = np.zeros(p.shape[:-1] + (n + 1,), dtype=float)
    dist[..., 0] = 1.0
    for c in range(n):
        p_c = p[..., c, None]
        shifted = np.zeros_like(dist)
        shifted[..., 1:] = dist[..., :-1]
        dist = dist * (1.0 - p_c) + shifted * p_c
    return dist[..., threshold:].sum(axis=-1)


def matchup_win_probability(
    p: np.ndarray,
    excluded: np.ndarray | None = None,
    threshold: int | None = None,
) -> np.ndarray:
    """P(win the matchup) from per-category win probabilities.

    `excluded` is a boolean mask over categories that are CONCEDED: their win
    probability is zeroed before the DP, so they can never contribute a category win.
    That single parameter is how the punt ensemble reuses this function unchanged
    instead of being a parallel engine -- and note that "P(>=6 of the contested ones)"
    and "P(>=6 of 11 with the punted ones zeroed)" are the same quantity, because a
    conceded category contributes zero wins either way.
    """
    if excluded is not None and excluded.any():
        p = np.where(excluded, 0.0, p)
    return poisson_binomial_tail(p, threshold)


def poisson_binomial_slopes(
    p: np.ndarray, threshold: int | None = None
) -> np.ndarray:
    """dP(>=threshold)/dp_c for every category c. Shape matches `p`.

    The derivative has a clean closed form. Condition on category c:

        P(>=T) = p_c * P(>=T-1 among the others) + (1 - p_c) * P(>=T among the others)

    which is affine in p_c, so

        dP(>=T)/dp_c = P(>=T-1 of the others) - P(>=T of the others)
                     = P(EXACTLY T-1 of the others)

    For this league's 11-category, 6-to-win case that is "P(exactly 5 of the other 10)" --
    the probability that category c is precisely the one that decides the matchup. It is
    near zero when a category is already locked or already lost, and largest when the
    rest of the roster leaves the matchup on a knife edge, which is exactly the
    sensitivity the punt layer needs.

    Computed by eleven leave-one-out DPs of ten steps each. Deconvolving the full
    distribution would be asymptotically cheaper and numerically unstable when some p_c
    sits at 0 or 1 -- which is common here, since conceded categories are zeroed
    outright. At n = 11 the honest version costs nothing.
    """
    n = p.shape[-1]
    if threshold is None:
        threshold = get_settings().categories_to_win
    threshold = min(threshold, n)

    slopes = np.empty_like(p)
    for c in range(n):
        others = np.delete(p, c, axis=-1)
        dist = _poisson_binomial_distribution(others)
        # P(exactly threshold-1 of the others). Out of range means it cannot happen.
        slopes[..., c] = dist[..., threshold - 1] if threshold - 1 <= n - 1 else 0.0
    return slopes


def _poisson_binomial_distribution(p: np.ndarray) -> np.ndarray:
    """(..., n+1) full distribution over the number of successes."""
    n = p.shape[-1]
    dist = np.zeros(p.shape[:-1] + (n + 1,), dtype=float)
    dist[..., 0] = 1.0
    for c in range(n):
        p_c = p[..., c, None]
        shifted = np.zeros_like(dist)
        shifted[..., 1:] = dist[..., :-1]
        dist = dist * (1.0 - p_c) + shifted * p_c
    return dist
