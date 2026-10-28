"""G-scores: the static seed value for every player.

Rosenof, arXiv:2307.02188. For a counting stat M:

    G_M(q) = ( mu_M(q) - mubar_M ) / sqrt( sigma_M^2 + kappa * tau_M^2 )

`mu_M(q)` is the player's own weekly mean. `sigma_M` is the player-to-player SD across
the reference pool -- that term ALONE is the classic Z-score. `tau_M` is the week-to-week
SD, and adding it is the whole point: a category that swings wildly week to week is less
reliable to win in head-to-head, so the players who lead it deserve less credit. Z-score
is exactly the tau = 0 special case.

READ THE SUBSCRIPTS. `mu` carries the player argument `(q)`; `sigma_M` and `tau_M` do
not. They are CATEGORY-LEVEL POOL CONSTANTS, not per-player quantities, and that is not
a simplification -- it is what makes the G-score an affine function of the player's own
mean within a category, which is in turn what makes the paper's theorem

    E[categories won] = 1/2 * [ 9 + const * sum_c G_c ]

hold. A per-player denominator would break the linearity and the aggregate G-score would
stop being the linearized player value the rest of the system relies on. So
`tau_M^2` here is the reference pool's MEAN per-player weekly variance, E[tau^2].

Two traps this module exists to avoid:

UNITS DISCIPLINE (section 4.3). mu, sigma and tau must all be WEEKLY. Feed season totals
into the same ratio as a week-to-week SD and tau becomes numerically negligible against
sigma, which silently collapses the G-score back into a plain Z-score and deletes the
entire reason for using G-scores. Nothing errors; the numbers just quietly get worse.

REFERENCE-POOL BOOTSTRAP (landmine 7). Scoring the full ~580-player pool against its own
mean includes garbage-time and two-way players, drags down the "average player", and
badly miscalibrates replacement level -- only 45 of 582 players cleared replacement
instead of ~144. One bootstrap pass fixes it, and one is enough: the fringe of the top
200 is not sensitive to which exact players anchor the statistics.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from ..constants import REFERENCE_POOL_SIZE
from ..projections.schema import PlayerProjection
from ..settings import (
    COUNTING_CATEGORIES,
    NEGATED_CATEGORIES,
    PERCENTAGE_CATEGORIES,
    get_settings,
)
from .variance import WeeklyStats, load_covariance_fit, player_availability, weekly_stats


@dataclass(frozen=True)
class PoolAnchors:
    """The reference-pool statistics every G-score is measured against.

    Computed once from the bootstrapped top-N subset and then applied to the WHOLE
    pool -- fringe players are still scored, they are simply scored against a
    reference that does not include themselves dragging the mean down.
    """

    counting_categories: tuple[str, ...]
    percentage_categories: tuple[str, ...]

    #: (n_counting,) reference-pool mean and SD of the weekly mean, across players.
    counting_mean: np.ndarray
    counting_sd: np.ndarray

    #: (n_counting,) reference-pool MEAN per-player weekly variance, i.e. E[tau^2].
    counting_tau2: np.ndarray

    #: (n_percentage,) mean weekly attempts, and the VOLUME-WEIGHTED pool percentage.
    mean_attempts: np.ndarray
    pool_pct: np.ndarray

    #: (n_percentage,) SD of the impact quantity across players, and E[tau_i^2].
    impact_sd: np.ndarray
    impact_tau2: np.ndarray

    #: Indices (into the full pool ordering) of the players that anchored these.
    reference_index: np.ndarray


@dataclass(frozen=True)
class ScoredPool:
    """Every player's static value, and the pieces it was built from."""

    players: tuple[PlayerProjection, ...]

    #: Category name per column of `gscores`.
    categories: tuple[str, ...]

    #: (n_players, n_categories) per-category G-score, TO already negated.
    gscores: np.ndarray

    #: (n_players,) sum of the per-category G-scores. The linearized player value:
    #: a seed, a sanity check, and the sort key wherever the full objective would be
    #: circular -- never the final live value.
    aggregate: np.ndarray

    #: (n_players,) the aggregate over a whole season, missed games included: a weighted
    #: mean of his playing week, the wire's, and an empty one. See `_season_value`. What
    #: the pricing layer consumes.
    baseline_value: np.ndarray

    #: (n_players,) availability a = gp/82.
    availability: np.ndarray

    #: Pool indices of the waiver wire that covers a long absence. Chosen here, once, and
    #: read by the live layer too (`imputation.replacement_tier`), so both layers back an
    #: absence with the same players.
    wire_tier: np.ndarray

    anchors: PoolAnchors
    weekly: WeeklyStats

    def __len__(self) -> int:
        return len(self.players)

    def index_by_id(self) -> dict[int, int]:
        return {p.person_id: i for i, p in enumerate(self.players)}

    def category_index(self, category: str) -> int:
        return self.categories.index(category)


def score_pool(
    players: Sequence[PlayerProjection],
    *,
    reference_size: int = REFERENCE_POOL_SIZE,
) -> ScoredPool:
    """G-score every player, with the one-pass reference-pool bootstrap.

    Pass 1 scores everyone against the full pool purely to get a ranking. Pass 2
    re-derives the anchors from the top `reference_size` of that ranking and rescores
    everyone against them. That is the whole bootstrap -- the spec is explicit that one
    pass settles.
    """
    settings = get_settings()
    active = set(settings.categories)
    counting = tuple(c for c in COUNTING_CATEGORIES if c in active)
    percentage = tuple(c for c in PERCENTAGE_CATEGORIES if c in active)
    if not counting and not percentage:
        raise ValueError("no active categories to score")

    # Availability is NOT passed here. G-scores rate a generic PLAYING week; durability
    # is applied exactly once, afterward. Section 4.5 is explicit that doing it in both
    # places punishes low-GP players twice.
    weekly = weekly_stats(
        players, counting_categories=counting, percentage_categories=percentage
    )

    everyone = np.arange(len(players))
    prelim_anchors = _anchors_from(weekly, everyone)
    prelim_gscores = _score_against(weekly, prelim_anchors, settings.kappa)
    prelim_aggregate = prelim_gscores.sum(axis=1)

    reference_index = _top_n(prelim_aggregate, reference_size)
    anchors = _anchors_from(weekly, reference_index)
    gscores = _score_against(weekly, anchors, settings.kappa)
    aggregate = gscores.sum(axis=1)

    availability = player_availability(players)
    empty = _empty_week(anchors, weekly.counting_categories, settings.kappa)
    share = load_covariance_fit().replaceable_share

    # The wire is "the `teams` players ranked just below the league's active-roster
    # count", and ranking needs a season value, which needs the wire. One bootstrap pass,
    # as with the reference pool: rank with every missed game an empty one, take the tier
    # from that, and value against it. The tier is twenty players averaged, so which
    # exact twenty barely moves its line.
    no_wire = _season_value(aggregate, availability, empty.sum(), empty.sum(), share)
    wire_tier = _wire_tier(no_wire, settings.teams * settings.roster_spots, settings.teams)
    wire = _wire_week(gscores, availability, wire_tier, empty)
    baseline_value = _season_value(aggregate, availability, wire, empty.sum(), share)

    return ScoredPool(
        players=tuple(players),
        categories=percentage + counting,
        gscores=gscores,
        aggregate=aggregate,
        baseline_value=baseline_value,
        availability=availability,
        anchors=anchors,
        weekly=weekly,
        wire_tier=wire_tier,
    )


def _season_value(
    aggregate: np.ndarray, availability: np.ndarray,
    wire: float, empty: float, share: float,
) -> np.ndarray:
    """A player's aggregate over the season, with what fills his missed games priced in.

    The live layer's absence model (`variance.weekly_covariance`), carried into G units.
    Of the `1 - a` games he misses, the fitted replaceable share `s` fall in spells long
    enough to IR him and play the wire, and the rest are simply empty. His expected week is
    then the mixture

        a * (his week)  +  (1 - a) s * (the wire's)  +  (1 - a)(1 - s) * (nothing)

    and because a G-score is AFFINE in the weekly mean (percentages included: impact is
    linear in makes and attempts, and an empty week has zero of both), the G-score of that
    mixture is the same weighted mean of the three G-scores. Exact, not an approximation.

    WHY NOT `aggregate * a`, which this replaced. That is the same mixture with every
    missed game filled by a G = 0 player, the reference pool's AVERAGE: about the 95th
    best player in a 20 x 7 league, far better than the real wire (~141st) and infinitely
    better than an empty game. It understated every absence, and for a below-average line
    it ran backwards: shrinking a negative aggregate toward zero lifted a 10-game player
    with a poor line (Mark Williams, #98) over a 75-game one with a better line (Randle,
    #100). The players it moved were not a sub-replacement tail -- in 20 x 7 everyone from
    about 95 to 140 is rostered.

    Still applied exactly once, to an aggregate with no availability inside it, and still
    linear in `a` -- landmine 11's two rules both hold. And a player at full health is
    worth exactly his aggregate, so nothing changes for the full-strength board.
    """
    missed = 1.0 - availability
    return availability * aggregate + missed * (share * wire + (1.0 - share) * empty)


def _empty_week(
    anchors: PoolAnchors, counting: tuple[str, ...], kappa: float
) -> np.ndarray:
    """(n_categories,) the G-score of a week with no games in it, percentage columns first.

    Zero in the percentages (no attempts, no impact on the team rate) and `-mean / denom`
    in each counting category -- POSITIVE in TO, because an empty week commits none.
    """
    denom = _denominator(anchors.counting_sd, anchors.counting_tau2, kappa)
    sign = np.array([-1.0 if c in NEGATED_CATEGORIES else 1.0 for c in counting])
    return np.concatenate([
        np.zeros(len(anchors.percentage_categories)),
        -anchors.counting_mean / denom * sign,
    ])


def _wire_tier(value: np.ndarray, rostered: int, size: int) -> np.ndarray:
    """Pool indices of the `size` players ranked just below the first `rostered`.

    STRUCTURAL rather than fitted: in a 20 x 7 league the 140 best are rostered, so the
    best healthy free agents sit at about 141-160, and averaging twenty of them stands for
    "whoever is on the wire that week" without pretending to know which one. Static by
    design -- it does not track who is actually unowned. A pool too small to reach that far
    has no wire, and every missed game is an empty one.
    """
    order = np.argsort(-value, kind="stable")
    return order[rostered:rostered + size]


def _wire_week(
    gscores: np.ndarray, availability: np.ndarray, tier: np.ndarray, empty: np.ndarray
) -> float:
    """The aggregate G-score of a week of the wire, as the live layer plays it
    (`variance.replacement_level`): the tier's average line, at the tier's MEDIAN
    availability, with the wire's own missed games empty -- nobody streams a stand-in for
    the stand-in."""
    if not len(tier):
        return float(empty.sum())
    a = float(np.median(availability[tier]))
    return float(a * gscores[tier].mean(axis=0).sum() + (1.0 - a) * empty.sum())


def impact(
    weekly: WeeklyStats, anchors: PoolAnchors
) -> tuple[np.ndarray, np.ndarray]:
    """Volume-weighted percentage impact and its weekly variance (section 4.4).

        i_P(q) = ( a_P(q) / abar_P ) * ( p_P(q) - pbar_P )

    A player's effect on a team's AGGREGATE percentage depends on attempt VOLUME, not
    on their raw rate. This is the formula that keeps the consequence the spec insists
    on: a 90% FT shooter at 2 FTA/game is roughly neutral, while the same shooter at
    9 FTA/game is category-defining.

    `pbar` MUST be the volume-weighted pool percentage (sum makes / sum attempts), not
    the mean of per-player percentages. That is not a refinement -- it is what makes
    `mean(i)` EXACTLY zero over the reference pool, since

        sum_q a_q*(p_q - pbar) = sum_q makes_q - pbar * sum_q attempts_q = 0

    by the definition of pbar. Using a mean-of-percentages instead leaves a systematic
    offset in every percentage G-score. `test_gscore.py` asserts the identity.

    Variance comes from binomial sampling of a week's makes with the denominator held
    fixed at its expected value:  Var(i) = attempts_week * p(1-p) / abar^2.
    """
    scaled = weekly.pct_attempts / anchors.mean_attempts
    values = scaled * (weekly.pct_rate - anchors.pool_pct)
    variances = weekly.pct_makes_var / anchors.mean_attempts**2
    return values, variances


def _anchors_from(weekly: WeeklyStats, index: np.ndarray) -> PoolAnchors:
    ref_mean = weekly.counting_mean[index]

    # ddof=0: the reference pool IS the population being defined, not a sample drawn
    # from some larger one. With n=200 the choice moves sigma by ~0.25% anyway.
    counting_mean = ref_mean.mean(axis=0)
    counting_sd = ref_mean.std(axis=0)
    counting_tau2 = weekly.counting_var[index].mean(axis=0)

    ref_attempts = weekly.pct_attempts[index]
    mean_attempts = ref_attempts.mean(axis=0)
    # Guard a degenerate reference pool (a tiny synthetic pool where nobody shoots free
    # throws) rather than emitting a silent nan that propagates into every price.
    mean_attempts = np.where(mean_attempts > 0, mean_attempts, 1.0)

    total_attempts = ref_attempts.sum(axis=0)
    pool_pct = np.divide(
        weekly.pct_makes[index].sum(axis=0),
        total_attempts,
        out=np.zeros(ref_attempts.shape[1]),
        where=total_attempts > 0,
    )

    partial = PoolAnchors(
        counting_categories=weekly.counting_categories,
        percentage_categories=weekly.percentage_categories,
        counting_mean=counting_mean,
        counting_sd=counting_sd,
        counting_tau2=counting_tau2,
        mean_attempts=mean_attempts,
        pool_pct=pool_pct,
        impact_sd=np.zeros(ref_attempts.shape[1]),
        impact_tau2=np.zeros(ref_attempts.shape[1]),
        reference_index=index,
    )

    # The impact spread has to be measured on the reference pool too, which needs the
    # anchors above -- hence the two-step construction.
    values, variances = impact(weekly, partial)
    return PoolAnchors(
        counting_categories=partial.counting_categories,
        percentage_categories=partial.percentage_categories,
        counting_mean=partial.counting_mean,
        counting_sd=partial.counting_sd,
        counting_tau2=partial.counting_tau2,
        mean_attempts=partial.mean_attempts,
        pool_pct=partial.pool_pct,
        impact_sd=values[index].std(axis=0),
        impact_tau2=variances[index].mean(axis=0),
        reference_index=index,
    )


def _score_against(
    weekly: WeeklyStats, anchors: PoolAnchors, kappa: float
) -> np.ndarray:
    """(n_players, n_percentage + n_counting) G-scores, percentage columns first."""
    counting_denom = _denominator(anchors.counting_sd, anchors.counting_tau2, kappa)
    counting_g = (weekly.counting_mean - anchors.counting_mean) / counting_denom

    # TO is negated: fewer turnovers is better, so a below-average turnover count must
    # score POSITIVE. Every sign flip in this system lives at an explicit named step.
    sign = np.array(
        [-1.0 if c in NEGATED_CATEGORIES else 1.0 for c in weekly.counting_categories]
    )
    counting_g = counting_g * sign

    values, _ = impact(weekly, anchors)
    pct_denom = _denominator(anchors.impact_sd, anchors.impact_tau2, kappa)
    # No centering term: mean(i) is exactly zero over the reference pool by
    # construction, which is why pbar is volume-weighted. See `impact`.
    pct_g = values / pct_denom

    return np.concatenate([pct_g, counting_g], axis=1)


def _denominator(sd: np.ndarray, tau2: np.ndarray, kappa: float) -> np.ndarray:
    denom = np.sqrt(sd**2 + kappa * tau2)
    # A category with literally no spread and no noise cannot discriminate anyone;
    # returning 1.0 makes every G-score there 0 instead of inf.
    return np.where(denom > 0, denom, 1.0)


def _top_n(values: np.ndarray, n: int) -> np.ndarray:
    """Indices of the n largest values, ascending by index for stable downstream use."""
    n = min(n, len(values))
    return np.sort(np.argsort(-values, kind="stable")[:n])
