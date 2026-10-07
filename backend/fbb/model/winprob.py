"""Category win probability and the threshold objective.

Two ideas, and the second one is the crux of the whole system.

CATEGORY WIN PROBABILITY (section 4.1). A team's weekly total in a category is a sum over
its active players' contributions, so by the CLT it is approximately Normal:

    diff_c   = mu_c(T) - mu_c(O)
    var_c    = Var_c(T) + Var_c(O)
    P(win c) = Phi( diff_c / sqrt(var_c) )        # sign flipped for TO

THE THRESHOLD OBJECTIVE (section 4.2). A matchup is won by taking a majority of the
categories, and **maximising sum(p_c) is not the same thing**. The difference is where the
system's behaviour comes from:

  * diminishing returns once p_c -> 1 (a category you already win is worth nothing more)
  * huge value in pushing a coin flip from 0.50 to 0.75
  * PUNTING emerges automatically as optimal, rather than being hard-coded

THE CATEGORIES ARE NOT INDEPENDENT, AND SINCE PHASE 14 THE MATCHUP KNOWS IT. Until then the
number of categories won was Poisson-binomial: independent Bernoullis with different p,
counted by an exact DP. Measured against real player-weeks on the live league, that
overstated every matchup edge by about a third (real joint spread 0.77x the model's), and
it overstated lopsided builds most -- a big-man roster's REB, BLK and FG% rise and fall
together, so they are closer to one bet than three. The covariance that causes it was
already half in the model: the schedule term `Var[G] r^2` is the SAME random G for every
stat a player records, and the old layer computed it per category and dropped the rest.

The fix keeps the DP and conditions it. The nine category differences are jointly Normal
with a correlation matrix R; approximate R by ONE shared factor plus independent noise,

    D_c = loading_c * F + sqrt(1 - loading_c^2) * e_c        F, e_c ~ N(0, 1)

and given F the categories ARE independent, so the existing DP is exact conditionally.
Integrate F out with Gauss-Hermite quadrature: `MATCHUP_QUADRATURE_NODES` DPs instead of
one. Against an exact multivariate-Normal calculation on the live league this is off by
0.0035 on average (worst 0.016), where the independent DP was off by up to 0.073. With R
equal to the identity the loadings are exactly zero and it IS the old DP, to 1e-16.

Two properties the factor construction guarantees rather than approximates:

  * every category's marginal P(win) is still exactly `Phi(z_c)` -- the factor only
    redistributes WHICH categories tend to fall together, never how often each does;
  * P(A beats B) + P(B beats A) = 1, because the two directions share one R and the
    quadrature nodes are symmetric.

ADDITIVITY IS WHY THIS IS FAST. Every quantity a team needs -- the summed mean and summed
12x12 covariance of its raw box score -- is a SUM over the players in the lineup. So a
player is one row of additive numbers, a team is the sum of its rows, and swapping one
player for another is a single vectorised subtract-and-add. The categories, ratios
included, are derived from team totals only at the end.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Sequence

import numpy as np
from scipy.special import ndtr

from ..constants import MATCHUP_QUADRATURE_NODES, MAX_FACTOR_COMMUNALITY
from ..settings import NEGATED_CATEGORIES, PERCENTAGE_COMPONENTS, get_settings
from .variance import RAW_STATS, WeeklyCovariance

_N_RAW = len(RAW_STATS)

#: Power-iteration steps for the factor loadings. See `factor_loadings`.
_POWER_ITERATIONS = 4
_TRIU = np.triu_indices(_N_RAW)

#: Counting categories that are not themselves a raw stat, as (plus, minus).
_DERIVED_COUNTING = {"fgmi": ("fga", "fgm")}


@dataclass(frozen=True)
class Contributions:
    """Per-player additive weekly quantities, laid out as one matrix.

    Column layout: the 12 weekly raw-stat means (`variance.RAW_STATS`), then the upper
    triangle of the 12x12 weekly covariance -- 90 columns. Keeping them in one array
    means building a team is `values[lineup].sum(axis=0)` and swapping a player is a
    subtract-and-add, both of which vectorise over a whole candidate batch.

    Every block is a PLAIN SUM over players. That is the property the whole layer rests
    on: players are independent, so covariances add exactly as means do.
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


def contributions(
    weekly: WeeklyCovariance,
    *,
    counting_categories: tuple[str, ...],
    percentage_categories: tuple[str, ...],
) -> Contributions:
    """Pack per-player weekly moments into the additive matrix.

    The weekly moments passed here should carry REAL availability: a projected roster is
    about expected production, so a player who misses a third of the season contributes
    less -- and, since phase 14, has a replacement for part of it. See
    `variance.weekly_covariance`.
    """
    return Contributions(
        values=np.concatenate([weekly.mean, weekly.cov[:, _TRIU[0], _TRIU[1]]], axis=1),
        counting_categories=tuple(counting_categories),
        percentage_categories=tuple(percentage_categories),
    )


def category_moments(
    totals: np.ndarray, layout: Contributions
) -> tuple[np.ndarray, np.ndarray]:
    """Team totals -> per-category mean `(..., C)` and covariance `(..., C, C)`.

    Counting categories are linear in the raw stats, so their moments are exact. A
    percentage is a RATIO of sums, `P = M / A`, which is exactly why adding a player
    shifts numerator and denominator together and why the projection schema refuses to
    store a bare percentage. Its moments come from the delta method, linearising at the
    team's own totals:

        dP = (dM - P dA) / A

    One Jacobian row per category, then `cov = J Sigma J^T`. Everything phase 12's S4 had
    to add as three special-purpose accumulators -- the schedule-composition variance of a
    team percentage over heterogeneous shooters -- falls out of this automatically: it is
    `J (Var[G_i] r_i r_i^T) J^T`, which is `Var[G_i] (m_i - P a_i)^2 / A^2`, exactly S4's
    term, and it is zero when every shooter shoots the team rate.
    """
    mean = totals[..., :_N_RAW]
    cov = np.zeros(totals.shape[:-1] + (_N_RAW, _N_RAW))
    upper = totals[..., _N_RAW:]
    cov[..., _TRIU[0], _TRIU[1]] = upper
    cov[..., _TRIU[1], _TRIU[0]] = upper

    categories = layout.categories
    jacobian = np.zeros(totals.shape[:-1] + (len(categories), _N_RAW))
    mu = np.zeros(totals.shape[:-1] + (len(categories),))
    column = {stat: i for i, stat in enumerate(RAW_STATS)}

    for c, category in enumerate(categories):
        if category in PERCENTAGE_COMPONENTS:
            makes, attempts = (column[s] for s in PERCENTAGE_COMPONENTS[category])
            A = mean[..., attempts]
            # A category nobody on the team attempts has rate 0 and no variance: a
            # genuine case (deep-bench lineups shoot no free throws), not bad data.
            safe = np.where(A > 0, A, 1.0)
            P = np.where(A > 0, mean[..., makes] / safe, 0.0)
            mu[..., c] = P
            jacobian[..., c, makes] = np.where(A > 0, 1.0 / safe, 0.0)
            jacobian[..., c, attempts] = np.where(A > 0, -P / safe, 0.0)
        elif category in _DERIVED_COUNTING:
            plus, minus = (column[s] for s in _DERIVED_COUNTING[category])
            mu[..., c] = mean[..., plus] - mean[..., minus]
            jacobian[..., c, plus] = 1.0
            jacobian[..., c, minus] = -1.0
        else:
            mu[..., c] = mean[..., column[category]]
            jacobian[..., c, column[category]] = 1.0

    return mu, jacobian @ cov @ np.swapaxes(jacobian, -1, -2)


def negated_mask(categories: Sequence[str]) -> np.ndarray:
    """True where lower is better. The sign lives at a named step rather than being
    buried in a subtraction somewhere."""
    return np.array([c in NEGATED_CATEGORIES for c in categories], dtype=bool)


def _standardised_difference(
    mu_a: np.ndarray, cov_a: np.ndarray,
    mu_b: np.ndarray, cov_b: np.ndarray,
    negated: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """z-scores `(..., C)` and correlation `(..., C, C)` of "A beats B" per category.

    The sign flip for lower-is-better categories is applied to the mean AND to the
    covariance's rows and columns, so the correlation describes WINNING: more turnovers
    goes with more points, which makes "win TO" anti-correlated with "win PTS".

    A category with no variance on either side -- nobody attempted a free throw -- is a
    genuine tie: z = 0, and it is given no correlation with anything, so it sits at
    exactly 0.5 in every conditional as well.
    """
    sign = np.where(negated, -1.0, 1.0)
    diff = (mu_a - mu_b) * sign
    cov = (cov_a + cov_b) * sign[:, None] * sign[None, :]

    var = np.diagonal(cov, axis1=-2, axis2=-1)
    live = var > 0
    sd = np.sqrt(np.where(live, var, 1.0))
    z = np.where(live, diff / sd, 0.0)
    corr = cov / (sd[..., :, None] * sd[..., None, :])
    both = live[..., :, None] & live[..., None, :]
    eye = np.eye(len(negated), dtype=bool)
    corr = np.where(both & ~eye, corr, 0.0) + eye
    return z, corr


def category_win_probability(
    mu_a: np.ndarray, cov_a: np.ndarray,
    mu_b: np.ndarray, cov_b: np.ndarray,
    negated: np.ndarray,
) -> np.ndarray:
    """P(team A beats team B) per category, broadcasting over any leading axes.

    Marginal, so only the covariances' diagonals matter. `ndtr` is scipy's vectorised
    standard normal CDF; bare NumPy has no vectorised Phi.
    """
    z, _ = _standardised_difference(mu_a, cov_a, mu_b, cov_b, negated)
    return ndtr(z)


def factor_loadings(corr: np.ndarray) -> np.ndarray:
    """(..., C) loadings of each category on ONE shared factor.

    One step of principal-axis factoring: put each category's starting COMMUNALITY -- an
    estimate of how much of it the other categories share -- on the diagonal, and take the
    leading eigenvector of that reduced matrix. The factor then fits the off-diagonal
    correlations, which are the only thing the DP is missing.

    The start is the classic one, each category's largest absolute correlation with any
    other. Two alternatives were measured and lost:

      * plain PCA (communality 1) has the wrong limit: on a near-identity R it hands one
        category the whole factor, its conditional becomes a step function, and a fixed
        quadrature integrates a step badly. Max-|r| sends an identity R to zero loadings,
        so the matchup reduces to the independent DP exactly.
      * squared multiple correlations, the textbook refinement, came out no more accurate
        against an exact multivariate-Normal answer on the live league (mean error 0.0036
        against 0.0039) and need a matrix inverse per pair.

    The leading eigenvector comes from POWER ITERATION, not `eigh`. This runs for every
    (candidate, opponent) pair in the pricing layer's batches -- thousands of 9x9
    matrices per call -- and a LAPACK call per matrix cost 4x the whole rest of the
    pipeline. Four multiplications from the column of the most-shared category (which
    carries the signs) reproduce `eigh` to 1e-5 in P(matchup).
    """
    n = corr.shape[-1]
    idx = np.arange(n)
    reduced = corr.copy()
    reduced[..., idx, idx] = 0.0
    communality = np.clip(np.abs(reduced).max(axis=-1), 0.0, MAX_FACTOR_COMMUNALITY)
    reduced[..., idx, idx] = communality

    # An identity R reduces to the zero matrix: the start is zero, the guard keeps it
    # zero, and the loadings come out exactly 0 -- the independent limit.
    start = np.argmax(communality, axis=-1)[..., None, None]
    v = np.take_along_axis(reduced, start, axis=-1)[..., 0]
    for _ in range(_POWER_ITERATIONS):
        v = np.einsum("...ij,...j->...i", reduced, v)
        v = v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-300)
    eigenvalue = np.einsum("...i,...ij,...j->...", v, reduced, v)
    loading = v * np.sqrt(np.clip(eigenvalue, 0.0, None))[..., None]
    cap = np.sqrt(MAX_FACTOR_COMMUNALITY)
    return np.clip(loading, -cap, cap)


@dataclass(frozen=True)
class MatchupGrid:
    """Win probabilities for a batch of matchups, with categories correlated.

    Built once per batch by `matchup_grid`. Everything a strategy changes -- which
    categories are conceded -- is applied afterwards, which is what lets the punt
    ensemble re-run only the DP per build instead of the whole pipeline.
    """

    #: (..., C) marginal P(win category). Exactly Phi(z): the factor does not touch it.
    category: np.ndarray

    #: (..., Q, C) P(win category | shared factor at quadrature node q).
    conditional: np.ndarray

    #: (Q,) quadrature weights, summing to one.
    weights: np.ndarray

    #: (..., C), (..., Q, C) and (..., C): the standardised mean, each node's
    #: conditional argument, and each category's idiosyncratic sd. Kept so `slopes` can
    #: differentiate through the factor without every caller paying for it.
    z: np.ndarray
    argument: np.ndarray
    residual_sd: np.ndarray

    def matchup(
        self, excluded: np.ndarray | None = None, threshold: int | None = None
    ) -> np.ndarray:
        """P(win the matchup), `(...)`.

        `excluded` is a boolean mask over categories that are CONCEDED: zeroed in every
        conditional before the DP, so they can never contribute a category win. That is
        how the punt ensemble reuses this unchanged instead of being a parallel engine --
        and "P(majority of the contested ones)" and "P(majority with the punted ones
        zeroed)" are the same quantity, because a conceded category contributes zero wins
        either way. The threshold does NOT drop when you concede.
        """
        return self.matchups((excluded,), threshold)[0]

    def matchups(
        self,
        excluded: Sequence[np.ndarray | None],
        threshold: int | None = None,
    ) -> list[np.ndarray]:
        """`matchup` for several exclusion masks at once -- the punt ensemble's shape.

        Every mask only REMOVES categories, so the masks share almost all their work. One
        prefix DP and one suffix DP run over the categories in order; a mask then resumes
        the prefix at its first conceded category, steps over the live ones in its
        conceded stretch, and joins the suffix past its last by a truncated convolution:

            P(>= T) = sum_i  prefix_and_middle[i] * P(suffix >= T - i)

        A one-category punt costs a T-term convolution instead of a full DP. Exact -- the
        same sums in a different order -- and pinned against the naive DP by a test.
        """
        if threshold is None:
            threshold = get_settings().categories_to_win
        n = self.conditional.shape[-1]
        threshold = min(threshold, n)
        leading = self.conditional.shape[:-1]
        flat = np.moveaxis(self.conditional, -1, 0).reshape(n, -1)
        tails = _masked_tails(flat, [_as_mask(m, n) for m in excluded], threshold)
        return [tail.reshape(leading) @ self.weights for tail in tails]

    def slopes(self, excluded: np.ndarray | None = None) -> np.ndarray:
        """`(..., C)` d P(win matchup) / d p_c, holding the correlation fixed.

        "One unit of category win probability" is moved by shifting that category's
        mean, i.e. its z. Through the factor that is

            dP/dz_c = sum_q w_q  dDP/dp_c(q)  phi(cond arg) / sqrt(psi_c)

        and dividing by `dp_c/dz_c = phi(z_c)` gives the slope per unit of p_c. With
        independent categories this is exactly the DP's `P(exactly T-1 of the others)`.
        Conceded categories have slope zero: nothing can buy them back.
        """
        p = self._masked(excluded)
        per_node = poisson_binomial_slopes(p)
        # dp_c(node)/dz_c divided by dp_c/dz_c = phi(z_c). The guard covers a category so
        # far out of reach that phi(z_c) underflows -- its slope is zero anyway.
        phi_z = np.exp(-0.5 * self.z**2)[..., None, :]
        phi_node = np.exp(-0.5 * self.argument**2) / self.residual_sd[..., None, :]
        ratio = np.divide(phi_node, phi_z, out=np.zeros_like(phi_node), where=phi_z > 1e-280)
        slope = np.einsum("...qc,...qc,q->...c", per_node, ratio, self.weights)
        if excluded is not None:
            slope = np.where(excluded, 0.0, slope)
        return slope

    def _masked(self, excluded: np.ndarray | None) -> np.ndarray:
        if excluded is not None and excluded.any():
            return np.where(excluded, 0.0, self.conditional)
        return self.conditional


def matchup_grid(
    mu_a: np.ndarray, cov_a: np.ndarray,
    mu_b: np.ndarray, cov_b: np.ndarray,
    negated: np.ndarray,
) -> MatchupGrid:
    """Prepare every matchup in a broadcast batch for the threshold objective.

    `mu_*` are `(..., C)` and `cov_*` `(..., C, C)`, broadcasting together exactly as the
    old per-category variances did: `(n, 1, C)` against `(1, n, C)` scores a whole league
    in one call.
    """
    mu_a, mu_b = np.broadcast_arrays(mu_a, mu_b)
    cov_a, cov_b = np.broadcast_arrays(cov_a, cov_b)
    z, corr = _standardised_difference(mu_a, cov_a, mu_b, cov_b, negated)
    loading = factor_loadings(corr)
    psi = np.sqrt(1.0 - loading**2)

    nodes, weights = _quadrature()
    argument = (z[..., None, :] + loading[..., None, :] * nodes[:, None]) / psi[..., None, :]
    return MatchupGrid(
        category=ndtr(z),
        conditional=ndtr(argument),
        weights=weights,
        z=z,
        argument=argument,
        residual_sd=psi,
    )


#: Nodes whose normalised weight is at or below this are dropped. Every node costs a full
#: conditional DP, and Gauss-Hermite spends its outermost nodes on mass a probability
#: cannot feel: at 16 nodes the four dropped carry 2.6e-7 between them, which bounds the
#: error they could cause.
_NODE_WEIGHT_FLOOR = 1e-6


@lru_cache(maxsize=4)
def _gauss_hermite(n: int) -> tuple[np.ndarray, np.ndarray]:
    nodes, weights = np.polynomial.hermite_e.hermegauss(n)
    weights = weights / weights.sum()
    keep = weights > _NODE_WEIGHT_FLOOR
    return nodes[keep], weights[keep] / weights[keep].sum()


def _quadrature() -> tuple[np.ndarray, np.ndarray]:
    """Nodes and normalised weights for a standard Normal factor."""
    return _gauss_hermite(MATCHUP_QUADRATURE_NODES)


def _as_mask(excluded: np.ndarray | None, n: int) -> np.ndarray:
    if excluded is None:
        return np.zeros(n, dtype=bool)
    return np.asarray(excluded, dtype=bool)


def _dp_step(dist: np.ndarray, p: np.ndarray) -> None:
    """One category into a capped, count-first distribution, in place."""
    moved = dist[:-1] * p
    dist[:-1] -= moved
    dist[1:] += moved


def _masked_tails(
    flat: np.ndarray, masks: Sequence[np.ndarray], threshold: int
) -> list[np.ndarray]:
    """P(>= threshold live wins) for each mask. `flat` is (categories, batch)."""
    n, width = flat.shape
    if threshold <= 0:
        return [np.ones(width) for _ in masks]

    def start() -> np.ndarray:
        dist = np.zeros((threshold + 1, width))
        dist[0] = 1.0
        return dist

    first = [int(np.argmax(m)) if m.any() else n for m in masks]
    after = [int(n - np.argmax(m[::-1])) if m.any() else n for m in masks]

    # Prefix distributions, kept only where some mask resumes from them.
    prefix: dict[int, np.ndarray] = {}
    dist = start()
    for c in range(n + 1):
        if c in first:
            prefix[c] = dist.copy()
        if c < n:
            _dp_step(dist, flat[c])

    # Suffix TAILS, P(suffix >= j) for j = 0..T, where some mask joins them. The pass
    # stops at the earliest join: nothing below it is ever read.
    suffix_tail: dict[int, np.ndarray] = {}
    dist = start()
    for c in range(n, min(after) - 1, -1):
        if c in after:
            tail = np.empty_like(dist)
            tail[threshold] = dist[threshold]
            for j in range(threshold - 1, -1, -1):
                tail[j] = tail[j + 1] + dist[j]
            suffix_tail[c] = tail
        if c > min(after):
            _dp_step(dist, flat[c - 1])

    out = []
    for mask, s, e in zip(masks, first, after):
        live = [c for c in range(s, e) if not mask[c]]
        dist = prefix[s]
        if live:
            dist = dist.copy()          # only a mask that steps needs its own copy
            for c in live:
                _dp_step(dist, flat[c])
        tail = suffix_tail[e]
        out.append(sum(dist[i] * tail[threshold - i] for i in range(threshold + 1)))
    return out


def poisson_binomial_tail(p: np.ndarray, threshold: int | None = None) -> np.ndarray:
    """P(at least `threshold` successes) for independent Bernoullis with different p.

    The DP carries the full distribution over "how many categories did we win":

        dist[0] = 1
        for each category c:  dist'[j] = dist[j]*(1 - p_c) + dist[j-1]*p_c

    `p` has shape `(..., n_categories)` and the leading axes are carried through
    untouched, so a whole `(candidates, opponents, nodes)` grid costs n array operations.
    Since phase 14 it is only ever called CONDITIONALLY on the shared factor, where
    independence holds; see `MatchupGrid`.
    """
    n = p.shape[-1]
    if threshold is None:
        # Read at CALL time, never captured at import: the threshold is a majority of the
        # ACTIVE category set, so a Settings-tab edit has to move it. A module-level
        # constant here is exactly the bug the repo's settings rule exists to prevent --
        # and it bit for real when the league went from 9 categories to 11.
        threshold = get_settings().categories_to_win
    # A caller may still pass a batch with fewer columns than the league has categories
    # (tests and the harness build narrower grids), so the clamp stays.
    threshold = min(threshold, n)
    if threshold <= 0:
        return np.ones(p.shape[:-1])

    # Capped DP: states 0..T-1 count wins exactly and state T absorbs "T or more". The
    # tail is all this function returns, so tracking 10 or 12 counts to read off the top
    # few is wasted work -- and this loop is the engine's hot path, run once per
    # quadrature node for every candidate against every opponent.
    #
    # Laid out COUNT-FIRST, batch flattened: each step then touches contiguous rows, which
    # measured 5x faster than slicing the last axis of a (batch..., counts) array.
    leading = p.shape[:-1]
    flat = np.moveaxis(p, -1, 0).reshape(n, -1)
    dist = np.zeros((threshold + 1, flat.shape[1]))
    dist[0] = 1.0
    for c in range(n):
        _dp_step(dist, flat[c])
    return dist[threshold].reshape(leading)


def poisson_binomial_slopes(
    p: np.ndarray, threshold: int | None = None
) -> np.ndarray:
    """dP(>=threshold)/dp_c for every category c, independent case. Shape matches `p`.

    Condition on category c:

        P(>=T) = p_c * P(>=T-1 among the others) + (1 - p_c) * P(>=T among the others)

    which is affine in p_c, so

        dP(>=T)/dp_c = P(EXACTLY T-1 of the others)

    -- the probability that category c is precisely the one that decides the matchup.
    Computed by leave-one-out DPs rather than by deconvolving the full distribution,
    which is numerically unstable when some p_c sits at 0 or 1 (conceded categories are
    zeroed outright). At n = 9 or 11 the honest version costs nothing.
    """
    n = p.shape[-1]
    if threshold is None:
        threshold = get_settings().categories_to_win
    threshold = min(threshold, n)

    slopes = np.empty_like(p)
    for c in range(n):
        others = np.delete(p, c, axis=-1)
        dist = _poisson_binomial_distribution(others)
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
