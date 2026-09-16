"""Generation 3: the price-aware willingness-to-pay curve. YOUR bid, not the room's.

    wtp(P) = P(win | roster + C, budget - P)  -  P(win | roster, budget)
    max_bid = the P where wtp crosses zero

Marginal values are computed price-blind, but money spent here is money not spent on the
slots behind this one. Buying a player at $100 leaves a different roster than buying the
same player at $60, so worth-to-you is a DECLINING CURVE IN PRICE and "max bid" is not a
scaled valuation -- it is a crossing point.

The whole curve is affordable because imputation is per-team independent: each trial
price re-imputes only YOUR team at `budget - P`, holding every opponent at their current
projected roster. That answers "what is C worth to my budget", which is the question,
rather than re-equilibrating the entire board, which is not.

LANDMINE 13 -- THE CURVE IS NOT SMOOTH, SO DO NOT BISECT IT. The trend is non-increasing,
but each sample re-picks a SPECIFIC REAL UNDRAFTED PLAYER as a stand-in. A small price
change can cross a value-tier boundary, swap in a different real player, and that
player's own quirks -- a low-GP star whose live marginal is negative despite a high
static baseline -- make win probability HOP independently of price. Bisection trusts
monotonicity at every step, locks onto one bad sample, and returns $0 for an obviously
valuable player; this was caught live on Embiid. So: a fixed grid, an isotonic fit that
uses every sample to pull the curve back to non-increasing, then interpolate. The grid
is not an approximation of bisection, it is the thing that makes the answer robust.

THE OUTPUT IS A WALK-AWAY PRICE, NOT A BIDDING POLICY. A seat that literally bids its
max-bid output loses nearly every contested lot: the opponent ceiling caps you at
modelled-others + $1, so any error in the opponent model loses the player. That is fine
for a human in an ascending auction and fatal as a sealed bid. The UI must say so.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from ..league.state import DraftState
from ..model.imputation import (
    Projection, available_pool, opponent_weights, project_rosters, project_team,
)
from ..model.marginal import exclusion_masks, live_contributions
from ..model.winprob import (
    category_moments, category_win_probability, matchup_win_probability, negated_mask,
)

#: Samples across [0, feasibility cap]. Section 7.3 fixes this at 9 and section 12 lists
#: "the 9-point grid, never validated as sufficient" as the top suspect for the open
#: problem -- so it is a named knob, not a magic number buried in a call.
GRID_POINTS = 9


@dataclass(frozen=True)
class WtpCurves:
    """The sampled curves and where each one crosses zero."""

    #: Pool indices the rows correspond to.
    candidates: tuple[int, ...]

    #: (n_grid,) trial prices, from $0 to the feasibility cap.
    prices: np.ndarray

    #: (n_candidates, n_grid) raw samples, before the isotonic fit.
    raw: np.ndarray

    #: (n_candidates, n_grid) after pool-adjacent-violators. This is what is interpolated.
    smoothed: np.ndarray

    #: (n_candidates,) dollars where the smoothed curve crosses zero. NOT yet capped by
    #: the opponent ceiling -- that is a separate signal and lives in `max_bids`.
    crossing: np.ndarray

    #: The budget-feasibility cap: the most you could spend on ONE more player.
    feasibility_cap: float

    #: How many candidates' raw samples were not already non-increasing. Direct evidence
    #: for landmine 13: every one of these is a curve bisection could have locked onto.
    non_monotone: int


def willingness_to_pay(
    board,
    state: DraftState,
    team: str,
    candidates: Sequence[int],
    *,
    excluded: Sequence[Sequence[str]] = ((),),
    blend: np.ndarray | None = None,
    projection: Projection | None = None,
    grid_points: int = GRID_POINTS,
) -> WtpCurves:
    """Sample each candidate's WTP curve and find where it crosses zero.

    `blend` is a per-strategy multiplier -- in practice the punt ensemble's
    `weight * normalization` -- so the curve is computed in the SAME strategy mixture
    that prices the rest of the board. A Balanced-only max bid sitting next to a
    blended fit delta would have the two halves of the same row disagreeing about what
    build you are drafting.

    THE GRID IS THE SAME FOR EVERY CANDIDATE, which is not an approximation: the
    feasibility cap depends on your budget and your unfilled slots, never on who you
    are bidding on.
    """
    candidates = tuple(candidates)
    me = state.team(team)
    cap = float(me.max_bid)

    layout = live_contributions(board)
    masks = exclusion_masks(excluded, layout.categories)
    weights = _blend_weights(blend, len(masks))

    projection = projection or project_rosters(board, state)
    opponents = projection.opponents_of(team)

    # A full roster cannot bid, and a league with no opponents has no objective. Both
    # are real states -- the first one arrives in every draft -- so they return an
    # honest zero rather than raising.
    if cap <= 0 or not opponents or not candidates:
        return WtpCurves(
            candidates=candidates,
            prices=np.zeros(grid_points),
            raw=np.zeros((len(candidates), grid_points)),
            smoothed=np.zeros((len(candidates), grid_points)),
            crossing=np.zeros(len(candidates)),
            feasibility_cap=max(cap, 0.0),
            non_monotone=0,
        )

    prices = np.linspace(0.0, cap, grid_points)
    pool = available_pool(board, state)
    index_by_id = board.scored.index_by_id()
    real = tuple(
        index_by_id[p.person_id] for p in me.purchases if p.person_id in index_by_id
    )

    # -- sample: re-impute MY team only, at each (candidate, price) --------------
    lineups = np.empty((len(candidates), grid_points, layout.values.shape[1]))
    for ci, candidate in enumerate(candidates):
        roster = (*real, int(candidate))
        for ki, price in enumerate(prices):
            projected = project_team(
                board,
                name=team,
                real=roster,
                unfilled=me.unfilled - 1,
                budget_remaining=me.budget_remaining - float(price),
                pool=pool,
            )
            lineups[ci, ki] = layout.totals(projected.lineup)

    # Row 0 is the UNCHANGED base, carried through the identical code path rather than
    # computed separately. Phase 3 learned this the hard way: `sum(win * weights)` and
    # `win @ weights` accumulate in different orders and disagree by an ULP, which is
    # enough to turn a structural zero into 5.6e-17.
    base = layout.totals(projection.teams[team].lineup)
    stacked = np.concatenate([base[None, :], lineups.reshape(-1, base.shape[0])])

    mu_a, var_a = category_moments(stacked, layout)
    opponent_totals = np.stack([layout.totals(o.lineup) for o in opponents])
    mu_b, var_b = category_moments(opponent_totals, layout)

    p = category_win_probability(
        mu_a[:, None, :], var_a[:, None, :],
        mu_b[None, :, :], var_b[None, :, :],
        negated_mask(layout.categories),
    )
    opponent_weight = opponent_weights(np.array([o.strength for o in opponents]))

    objective = np.zeros(p.shape[0])
    for s, mask in enumerate(masks):
        objective += weights[s] * (matchup_win_probability(p, mask) @ opponent_weight)

    raw = (objective[1:] - objective[0]).reshape(len(candidates), grid_points)

    # -- isotonic fit, then the crossing ----------------------------------------
    smoothed = np.stack([isotonic_decreasing(row) for row in raw])
    non_monotone = int(sum(1 for row in raw if np.any(np.diff(row) > 0)))
    crossing = np.array([zero_crossing(prices, row) for row in smoothed])

    return WtpCurves(
        candidates=candidates,
        prices=prices,
        raw=raw,
        smoothed=smoothed,
        crossing=crossing,
        feasibility_cap=cap,
        non_monotone=non_monotone,
    )


def max_bids(curves: WtpCurves, ceiling: np.ndarray | None = None) -> np.ndarray:
    """The final walk-away price: the crossing, under both of section 7.3's caps.

    The feasibility cap is already the right-hand end of the grid, so a curve that never
    crosses is capped by construction. The opponent-budget ceiling is applied here,
    separately, because it is a fact about the ROOM rather than about your valuation --
    and because mixing it into the curve would hide where the `+$1` artifact comes from.
    """
    bids = np.clip(curves.crossing, 0.0, curves.feasibility_cap)
    if ceiling is None:
        return bids
    return np.minimum(bids, np.clip(np.asarray(ceiling, dtype=float), 0.0, None))


def isotonic_decreasing(values: np.ndarray) -> np.ndarray:
    """Closest non-increasing sequence in squared error: pool-adjacent-violators.

    PAVA in one pass. Walk left to right holding a stack of blocks, each a (mean,
    count); whenever a new block's mean is HIGHER than the block before it -- an
    increase, which a non-increasing fit forbids -- merge the two into their
    count-weighted mean and re-check backwards, since the merge can raise the block
    above ITS predecessor. What comes out is the L2 projection onto the non-increasing
    cone, which is the standard result and the reason to use it rather than, say,
    a running minimum: a running minimum throws away every sample after a bad one,
    whereas PAVA averages a hop with its neighbours and keeps the level.

    The point here is robustness, not smoothing. One hopped sample cannot drag the
    crossing far, because it is pooled with the samples on either side of it.
    """
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return values.copy()

    means: list[float] = []
    counts: list[int] = []
    for value in values:
        means.append(float(value))
        counts.append(1)
        while len(means) > 1 and means[-1] > means[-2]:
            merged = means[-1] * counts[-1] + means[-2] * counts[-2]
            total = counts[-1] + counts[-2]
            means[-2:] = [merged / total]
            counts[-2:] = [total]

    return np.repeat(np.array(means), np.array(counts))


def zero_crossing(prices: np.ndarray, values: np.ndarray) -> float:
    """Where a non-increasing curve first hits zero, by linear interpolation.

    Three honest answers rather than one clever one:
      * already at or below zero at $0 -- the player is worth nothing to you, walk away;
      * still positive at the feasibility cap -- worth more than you can legally spend,
        so the cap IS the answer;
      * crosses in between -- interpolate within the bracketing interval.
    """
    values = np.asarray(values, dtype=float)
    if values.size == 0 or values[0] <= 0:
        return 0.0

    for i in range(1, len(values)):
        if values[i] <= 0:
            span = values[i - 1] - values[i]
            # span > 0 is guaranteed: values[i-1] > 0 >= values[i].
            t = values[i - 1] / span
            return float(prices[i - 1] + t * (prices[i] - prices[i - 1]))

    return float(prices[-1])


def _blend_weights(blend: np.ndarray | None, n_strategies: int) -> np.ndarray:
    if blend is None:
        return np.ones(n_strategies)
    weights = np.asarray(blend, dtype=float)
    if weights.shape != (n_strategies,):
        raise ValueError(
            f"blend has {weights.shape} weights for {n_strategies} exclusion sets"
        )
    return weights
