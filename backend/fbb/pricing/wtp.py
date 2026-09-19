"""Generation 3: the price-aware willingness-to-pay curve. YOUR bid, not the room's.

    wtp(P) = P(win | roster + C, budget - P)  -  P(win | roster, budget)
    max_bid = the P where wtp crosses zero

Marginal values are computed price-blind, but money spent here is money not spent on the
slots behind this one. Buying a player at $100 leaves a different roster than buying the
same player at $60, so worth-to-you is a DECLINING CURVE IN PRICE and "max bid" is not a
scaled valuation -- it is a crossing point.

The whole curve is affordable because completion is per-team independent: opponents stay
at their current projected rosters while your candidate-independent completion options
are generated once across the budget grid. For a candidate at price P, the model scores
every generated completion whose ACTUAL frozen-price cost fits `budget - P` and takes the
best. Any option affordable at B remains affordable above B, so the curve is monotone by
construction. This is a feasible-set frontier, not a smoothed sequence of noisy samples.

If the candidate already appears in a generated completion, that option is regenerated
with the candidate in the real roster. Otherwise the player would be counted twice and
the apparent value of exactly the most natural stand-in would collapse to zero.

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
    Projection, available_pool, completion_objective, completion_options,
    project_rosters, replacements_for_completion, top_contributors,
)
from ..settings import get_settings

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

    #: (n_candidates, n_grid) values from the nested feasible completion frontier.
    raw: np.ndarray

    #: (n_candidates,) dollars where the frontier crosses zero. NOT yet capped by
    #: the opponent ceiling -- that is a separate signal and lives in `max_bids`.
    crossing: np.ndarray

    #: The budget-feasibility cap: the most you could spend on ONE more player.
    feasibility_cap: float

    #: Whether the candidate contributes in the best zero-price continuation.
    #: Diagnostic only.
    contributes: np.ndarray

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
            crossing=np.zeros(len(candidates)),
            feasibility_cap=max(cap, 0.0),
            contributes=np.zeros(len(candidates), dtype=bool),
        )

    prices = np.linspace(0.0, cap, grid_points)
    pool = available_pool(board, state)
    index_by_id = board.scored.index_by_id()
    real = tuple(
        index_by_id[p.person_id] for p in me.purchases if p.person_id in index_by_id
    )

    objective = completion_objective(
        board, opponents, excluded=excluded, blend=blend
    )
    layout = objective.layout
    budgets = me.budget_remaining - prices
    unfilled = me.unfilled - 1
    shared = completion_options(
        board,
        real=real,
        unfilled=unfilled,
        budgets=budgets,
        pool=pool,
        objective=objective,
    )
    replacements = {
        (option, candidate): replacement
        for option in shared
        for candidate, replacement in replacements_for_completion(
            board,
            real=real,
            option=option,
            candidates=candidates,
            pool=pool,
            objective=objective,
        ).items()
    }

    base = layout.totals(projection.teams[team].lineup)
    baseline = board.scored.baseline_value
    raw = np.empty((len(candidates), grid_points))
    all_totals = [base]
    costs_by_candidate: list[np.ndarray] = []
    contribution_by_candidate: list[np.ndarray] = []
    spans: list[slice] = []
    contributes = np.zeros(len(candidates), dtype=bool)

    for ci, candidate in enumerate(candidates):
        totals: list[np.ndarray] = []
        costs: list[float] = []
        contribution: list[bool] = []
        for option in shared:
            standins = option.standins
            cost = option.cost
            if candidate in standins:
                replacement = replacements.get((option, int(candidate)))
                if replacement is None:
                    continue
                standins = replacement.standins
                cost = replacement.cost

            roster = (*real, int(candidate), *standins)
            lineup = top_contributors(
                roster, baseline, get_settings().contributors
            )
            contribution.append(candidate in lineup)
            totals.append(layout.totals(lineup))
            costs.append(cost)

        start = len(all_totals)
        all_totals.extend(totals)
        spans.append(slice(start, len(all_totals)))
        costs_by_candidate.append(np.asarray(costs))
        contribution_by_candidate.append(np.asarray(contribution, dtype=bool))

    # Carry the unchanged base through the same vectorised objective call. This
    # preserves the float-exact subtraction discipline established in Phase 3, and one
    # large DP is materially cheaper than one tiny DP per candidate.
    scores = objective.score(np.stack(all_totals))
    base_score = scores[0]
    for ci, (span, option_costs, contribution) in enumerate(zip(
        spans, costs_by_candidate, contribution_by_candidate
    )):
        option_scores = scores[span]
        for ki, budget in enumerate(budgets):
            feasible = option_costs <= budget + 1e-12
            raw[ci, ki] = (
                float(option_scores[feasible].max() - base_score)
                if feasible.any() else -float("inf")
            )
            if ki == 0 and feasible.any():
                feasible_indices = np.flatnonzero(feasible)
                best = feasible_indices[int(np.argmax(option_scores[feasible]))]
                contributes[ci] = contribution[best]

    if np.any(np.diff(raw, axis=1) > 1e-12):
        raise AssertionError("completion frontier must be non-increasing in price")
    crossing = np.array([zero_crossing(prices, row) for row in raw])

    return WtpCurves(
        candidates=candidates,
        prices=prices,
        raw=raw,
        crossing=crossing,
        feasibility_cap=cap,
        contributes=contributes,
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
