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

TWO FAMILIES OF OPTION, AND THE SECOND ONE IS NOT OPTIONAL. Building `unfilled - 1` slots
from scratch is not the only affordable way to carry a new player: you can also take the
FULL continuation you would otherwise have run and evict one body to clear the roster
spot. Those rosters are feasible -- they cost strictly less than a continuation you could
already afford -- so a frontier that leaves them out is maximising over too small a set.

Leaving them out was a real defect and phase 12's S3 exposed it. A free Tyrese Haliburton
scored -0.020 against the greedy-8 family while `base continuation minus a $2 body, plus
Haliburton` scored +0.076 at $196 of a $200 budget. Greedy is myopic and path-dependent
through the per-slot budget split, so a fresh 8-slot run is simply a DIFFERENT roster from
the 9-slot one minus a body -- often a worse one. Under `contributors = 7` the gap was
hidden, because the lineup discarded the two weakest bodies anyway and the comparison
could not see which of them you were carrying; at `contributors = roster_spots` every body
counts and the omission flipped the sign on most of the board.

Adding options can only RAISE the frontier, and each added option has a fixed cost, so the
feasible set stays nested in budget and monotonicity survives untouched.

A THIRD FAMILY, AND IT IS A SEARCH FIX RATHER THAN A MODELLING ONE (section 20.7). Both
families above are objective-greedy, so they share greedy's failure mode. Section 9's
projected roster -- the very roster `base_score` subtracts -- is a complete, affordable
continuation and was beating the frontier at most measured states. That is a maximum
losing to a point inside its own feasible set, which is a search failure by definition.
`imputation_seeds` hands the frontier that roster plus the sequential walk-down rerun at
each budget, and the paragraph above is exactly why it is safe: fixed costs, nested
feasible set, and a maximum that can only rise.

THE OUTPUT IS A WALK-AWAY PRICE, NOT A BIDDING POLICY. Phase 12 removed the opponent
model's expected clearing price from this number: what somebody else may pay is useful
auction information, but it cannot lower what the player is worth to your roster.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from ..league.state import DraftState
from ..model.imputation import (
    Projection, available_pool, completion_objective, completion_options,
    imputation_seeds, merge_options, project_rosters, replacements_for_completion,
    top_contributors,
)
from ..settings import get_settings

#: Samples across [0, feasibility cap], as a COUNT. Section 7.3 fixed this at 9 and
#: section 12 listed "the 9-point grid, never validated as sufficient" as the top suspect
#: for the open problem. It is no longer the default -- `DOLLAR_RESOLVED` is -- and it
#: survives as the number the historical measurements were taken at, so a sweep can still
#: ask for it by name.
#:
#: Since the decoupling below this is the PRICE resolution ONLY: how finely the curve is
#: sampled, and therefore how tightly `zero_crossing` can bracket the walk-away price.
#: It costs one masked max per candidate per sample and nothing else.
GRID_POINTS = 9

#: `grid_points=DOLLAR_RESOLVED` samples the curve once per whole dollar of the
#: feasibility cap. This is the default, and it is a statement about the auction rather
#: than a tuned number: bids are whole dollars -- `sim/seats.py` casts with `int()` and a
#: real auctioneer takes no cents -- so a price sample per dollar leaves no interpolation
#: error a bidder could act on, and there is nothing finer worth resolving.
#:
#: Nine samples across a ~$194 cap bracket the crossing to about $24 and then interpolate
#: a STRAIGHT LINE across it. The frontier is not a line across that span; it is a
#: staircase, because it only moves when some option becomes affordable (section 20.8
#: measured $30-wide plateaus in `V(b)` directly). Linear interpolation across a $24
#: bracket of a staircase is not a small error and it is not a centred one either.
#:
#: What it cost the board, measured at pick 0 against a 1025-sample reference: mean
#: absolute error $5.33, worst row $21.34, and 54 of 112 rows wrong by more than $5. The
#: MEDIAN of the board was fine throughout -- $41.82 against a converged $42.53 -- which
#: is why section 20.8's collapse/median/mean table could not see this at all. The errors
#: are two-sided and cancel in aggregate; the operator reads one row.
DOLLAR_RESOLVED = None

#: How many budget levels the continuation generators are run at. This was `GRID_POINTS`
#: until section 20.8 named the conflation: `budgets = budget_remaining - prices` made one
#: number serve two unrelated jobs, and the sweep that followed could not attribute its
#: own result. Price resolution moves the INTERPOLATED CROSSING in either direction --
#: resampling a curve does not make it higher or lower -- while option supply moves the
#: FRONTIER ITSELF, and only ever upward, because a maximum over a superset cannot fall.
#: The coupled sweep in section 20.8 was non-monotone in the grid for exactly that reason:
#: two effects of opposite character under one knob.
#:
#: Separated, each is cheap or expensive on its own terms. Price samples are nearly free.
#: Generation budgets are not: each one runs the greedy imputation twice and adds rosters
#: to the batch every candidate is scored against.
OPTION_POINTS = GRID_POINTS


@dataclass(frozen=True)
class WtpCurves:
    """The sampled curves and where each one crosses zero."""

    #: Pool indices the rows correspond to.
    candidates: tuple[int, ...]

    #: (n_grid,) trial prices, from $0 to the feasibility cap.
    prices: np.ndarray

    #: (n_candidates, n_grid) values from the nested feasible completion frontier.
    raw: np.ndarray

    #: (n_candidates,) dollars where the frontier crosses zero.
    crossing: np.ndarray

    #: The budget-feasibility cap: the most you could spend on ONE more player.
    feasibility_cap: float

    #: Whether the candidate contributes in the best zero-price continuation.
    #: Diagnostic only.
    contributes: np.ndarray

    #: Every pool index appearing in any generated completion option. Diagnostic only,
    #: and it exists because "is this candidate a natural stand-in" is the difference
    #: between two candidates who are equally lineup-inert: one of them is somebody the
    #: continuation was going to roster anyway, so buying them refunds a stand-in's
    #: market price into the budget and the two genuinely differ. A check that treats
    #: both as interchangeable is asking the wrong question.
    standin_pool: frozenset[int] = frozenset()

def willingness_to_pay(
    board,
    state: DraftState,
    team: str,
    candidates: Sequence[int],
    *,
    excluded: Sequence[Sequence[str]] = ((),),
    blend: np.ndarray | None = None,
    projection: Projection | None = None,
    grid_points: int | None = DOLLAR_RESOLVED,
    option_points: int | None = None,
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

    `grid_points` and `option_points` are two knobs on one former knob; see the module
    constants. `option_points=None` means `OPTION_POINTS`. Raising it can only raise the
    curve pointwise -- the generators are deterministic per budget level and dedupe on
    roster identity, so a finer ladder returns a SUPERSET of the options a coarser one
    returns, and the frontier is a maximum over that set. That makes it a knob with a
    direction, and `check_dollar_value.py --option-sweep` asserts the direction rather
    than assuming it.
    """
    candidates = tuple(candidates)
    me = state.team(team)
    cap = float(me.max_bid)
    if grid_points is None:
        # One sample per whole dollar, computed from the cap rather than from a constant,
        # so it follows `budget` and `roster_spots` without capturing either at import --
        # and shrinks by itself as the cap falls, which makes the late draft cheaper than
        # the early one rather than paying a fixed grid everywhere.
        grid_points = max(2, int(np.ceil(cap)) + 1)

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
            standin_pool=frozenset(),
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
    # Two budget arrays, because they answer two questions. `budgets` is one per PRICE
    # SAMPLE: the money left if you pay that price, and what the frontier is read off at.
    # `option_budgets` is one per GENERATION LEVEL: a budget to run the greedy imputation
    # and the walk-down at, purely to manufacture candidate rosters. An option's actual
    # frozen-price cost is what decides whether it is affordable at a price sample, so the
    # two arrays never have to line up -- and when `option_points == grid_points` they are
    # bitwise identical, which is what keeps the shipped default unchanged.
    budgets = me.budget_remaining - prices
    option_budgets = me.budget_remaining - np.linspace(
        0.0, cap, OPTION_POINTS if option_points is None else option_points
    )
    unfilled = me.unfilled - 1
    shared = merge_options(
        completion_options(
            board,
            real=real,
            unfilled=unfilled,
            budgets=option_budgets,
            pool=pool,
            objective=objective,
        ),
        imputation_seeds(
            board, real=real, unfilled=unfilled, budgets=option_budgets, pool=pool,
        ),
    )
    # The eviction family: full continuations, one body of which the candidate replaces.
    # Seeded with YOUR OWN projected roster, which is the one continuation the frontier
    # is not permitted to lose to -- `base_score` below is that roster's objective.
    full = merge_options(
        completion_options(
            board,
            real=real,
            unfilled=me.unfilled,
            budgets=option_budgets,
            pool=pool,
            objective=objective,
        ),
        imputation_seeds(
            board,
            real=real,
            unfilled=me.unfilled,
            budgets=option_budgets,
            pool=pool,
            projected=projection.teams[team].standins,
        ),
    )
    price = board.market_price
    standin_pool = frozenset(
        int(i) for option in (*shared, *full) for i in option.standins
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

        # Evict one body from each full continuation and put the candidate in its place.
        # When the candidate IS one of the bodies, the only sound eviction is that body:
        # you are buying them outright instead of standing them in, and evicting anyone
        # else would count them twice.
        for option in full:
            bodies = option.standins
            evictable = ((int(candidate),) if candidate in bodies else bodies)
            for body in evictable:
                standins = tuple(i for i in bodies if i != body)
                roster = (*real, int(candidate), *standins)
                lineup = top_contributors(
                    roster, baseline, get_settings().contributors
                )
                contribution.append(candidate in lineup)
                totals.append(layout.totals(lineup))
                costs.append(option.cost - float(price[body]))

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
        standin_pool=standin_pool,
    )


def max_bids(curves: WtpCurves) -> np.ndarray:
    """Your walk-away prices: WTP crossings capped only by your own feasibility.

    The grid ends at the feasibility cap, so a curve that never crosses is capped by
    construction. Expected clearing price belongs beside this value, never inside it:
    another team's willingness to pay does not change the player's value to your roster.
    """
    return np.clip(curves.crossing, 0.0, curves.feasibility_cap)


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
