"""What is one more dollar worth on the continuation frontier? Section 20.1, instrumented.

THE QUESTION THIS ANSWERS. Section 20.1 reports budget passivity: `corr(spend, delta) =
+0.210` at nine categories, the nineteen drafts spending $150-180 returning +0.0942 against
+0.1515 for the rest, and `corr($1 fills, delta) = -0.260` saying it from the other end. The
tempting fix is a heuristic that makes the seat spend more. A second-opinion review argued
for measuring first, and it is right: the seat holds a dollar because the frontier tells it
what a held dollar is worth, so the question is whether that number is too big.

WHAT IT MEASURES. For your real roster at a real draft state, the frontier's continuation
value `V(b)` -- the objective of the best complete roster affordable on `b` remaining
dollars -- swept across the budget, and its finite difference `dV/db`. That derivative is
the shadow price of a dollar in objective units, and it is exactly the quantity a walk-away
price is computed against: `wtp(P) = V(B - P) + candidate - V(B)` crosses zero where the
candidate's contribution equals `V(B) - V(B - P)`. Overstate the slope and every crossing
comes in low.

HOW TO READ IT. Two numbers matter.

  * WHERE THE CURVE FLATTENS. If `dV/db` falls to ~0 above some budget, dollars held above
    that point buy nothing and holding them is a straight loss. A seat that ends with $48
    unspent while the slope up there reads 0.0000 is not being patient, it is being wrong.
  * THE SLOPE AT THE MARGIN, against what a player is worth. The last column converts the
    slope into the currency the board is priced in: how many dollars of continuation value
    the median priced candidate's free marginal is worth. That is an implied max bid, and
    if it sits far below what the room actually pays, the underbidding is coming from here.

The frontier is queried exactly as `wtp.py` queries it -- same `completion_options`, same
running maximum over a nested feasible set -- so this is the shipped function, not a model
of it. `--blended` additionally prices it through the live punt ensemble, which is what the
live layer runs; the Balanced default is what `check_continuation.py` gates on. Section 11's
gate and the live layer do not have to agree and at pick 0 they do not, so both are offered.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.league.state import derive
from backend.fbb.model.imputation import (
    available_pool, completion_objective, completion_options, top_contributors,
)
from backend.fbb.pricing.board import static_board
from backend.fbb.pricing.live import live_board
from backend.fbb.pricing.wtp import max_bids, willingness_to_pay
from backend.fbb.settings import get_settings
from backend.fbb.sim.auction import run_auction


def frontier_curve(board, state, team, objective, budgets):
    """(n_budgets,) the frontier continuation value at each budget.

    The running maximum is the point: any completion affordable at `b` is affordable
    above it, so the feasible set is nested and `V` is monotone by construction rather
    than by smoothing. Options are generated across the whole grid at once, exactly as
    `wtp.py` does, because `completion_options` seeds its search per budget level.
    """
    settings = get_settings()
    me = state.team(team)
    baseline = board.scored.baseline_value
    layout = objective.layout
    index_by_id = board.scored.index_by_id()
    real = tuple(
        index_by_id[p.person_id] for p in me.purchases if p.person_id in index_by_id
    )
    options = completion_options(
        board, real=real, unfilled=me.unfilled, budgets=np.asarray(budgets, dtype=float),
        pool=available_pool(board, state), objective=objective,
    )
    if not options:
        return np.full(len(budgets), np.nan)
    values = np.array([
        float(objective.score(layout.totals(top_contributors(
            (*real, *option.standins), baseline, settings.contributors,
        ))[None, :])[0])
        for option in options
    ])
    costs = np.array([option.cost for option in options])
    return np.array([
        float(values[costs <= b + 1e-12].max()) if (costs <= b + 1e-12).any()
        else np.nan
        for b in budgets
    ])


def report(board, state, team, *, blended, step, verbose):
    live = live_board(board, state, team=team)
    me = state.team(team)
    kw = {}
    label = "Balanced"
    if blended:
        label = "live blend"
        kw = dict(
            excluded=[s.strategy.punts for s in live.ensemble.standings],
            blend=np.array(
                [s.weight * s.normalization for s in live.ensemble.standings]
            ),
        )
    objective = completion_objective(
        board, live.projection.opponents_of(team), **kw
    )

    budget = int(me.budget_remaining)
    if me.unfilled == 0 or budget < me.unfilled:
        print(f"  {len(me.purchases):>5} picks: roster full or budget exhausted")
        return
    # Anchor the grid at the TOP of the budget and walk down, so the last step is a
    # full one; a grid anchored at the floor leaves a stub at the top whose slope is
    # measured over $1 and reads as a spurious flat spot.
    floor = int(me.unfilled)  # you must still fill every slot at $1
    budgets = sorted({floor, budget} | set(range(budget, floor, -step)))
    values = frontier_curve(board, state, team, objective, budgets)

    # The median free marginal over the priced board: what a typical candidate is worth
    # before any price is charged. Divided by the shadow price of a dollar it becomes an
    # implied willingness to pay, in dollars.
    free = live.curves.raw[:, 0]
    free = free[np.isfinite(free)]
    median_free = float(np.median(free)) if free.size else float("nan")
    best_free = float(free.max()) if free.size else float("nan")

    print(f"\n  {len(me.purchases)} picks in, ${budget} left, {me.unfilled} slots "
          f"to fill, objective = {label}")
    print(f"  {'budget':>7} {'V(b)':>9} {'dV/db':>10} {'$/median cand':>15} "
          f"{'$/best cand':>13}")
    slopes = np.full(len(budgets), np.nan)
    for i in range(1, len(budgets)):
        if np.isfinite(values[i]) and np.isfinite(values[i - 1]):
            slopes[i] = (values[i] - values[i - 1]) / (budgets[i] - budgets[i - 1])

    # The dead-money point: the lowest budget above which EVERY step is flat. Walking
    # down from the top and stopping at the first live step is what makes it a
    # contiguous run rather than the lowest flat step anywhere on the curve.
    flat_from = None
    for i in range(len(budgets) - 1, 0, -1):
        if np.isfinite(slopes[i]) and slopes[i] > 1e-9:
            break
        flat_from = budgets[i - 1]

    rows = range(len(budgets) - 1, -1, -1)
    if not verbose:
        keep = {0, len(budgets) - 1}
        keep.update(range(len(budgets) - 1, -1, -max(1, len(budgets) // 12)))
        rows = [i for i in rows if i in keep]
    for i in rows:
        slope = slopes[i]
        implied_med = median_free / slope if slope > 1e-9 else float("inf")
        implied_best = best_free / slope if slope > 1e-9 else float("inf")
        print(f"  {budgets[i]:>7} {values[i]:>9.5f} "
              f"{'' if np.isnan(slope) else format(slope, '+.6f'):>10} "
              f"{'' if not np.isfinite(implied_med) else format(implied_med, '.1f'):>15} "
              f"{'' if not np.isfinite(implied_best) else format(implied_best, '.1f'):>13}")

    print(f"    median free marginal {median_free:+.5f}   "
          f"best free marginal {best_free:+.5f}")
    if flat_from is not None and flat_from < budget:
        print(f"    -> dV/db is flat from ${flat_from} up: the top "
              f"${budget - flat_from} of this budget buys NOTHING on the frontier.")
    elif flat_from is not None:
        print(f"    -> the frontier is flat at the top of the budget.")
    else:
        print(f"    -> the slope is positive across the whole budget; "
              f"no dead money at this state.")


def grid_sweep(board, state, team, grids):
    """How much of the walk-away price is an artefact of how coarsely V(b) is sampled?

    `GRID_POINTS` is not only the price resolution of the WTP curve. `wtp.py` derives the
    option-generation budgets from the same grid -- `budgets = budget_remaining - prices`
    -- so the grid also sets HOW MANY continuation rosters get generated. The frontier is
    a maximum over that set, and a maximum over fewer options can only be lower. So the
    grid is not a neutral resolution knob on this curve; it is a knob with a direction.

    Section 19.11 rejected tuning `GRID_POINTS`, correctly, when the continuation value
    was incoherent and a finer grid would only have made a wrong function smoother. That
    was a different architecture. The frontier is now coherent, and the question this
    sweep asks is a different one: whether nine samples resolve it.
    """
    live = live_board(board, state, team=team)
    candidates = live.curves.candidates
    me = state.team(team)
    if not candidates:
        print(f"  {len(me.purchases):>5} picks: no candidates priced")
        return
    punts = [s.strategy.punts for s in live.ensemble.standings]
    blend = np.array([s.weight * s.normalization for s in live.ensemble.standings])

    print(f"\n  {len(me.purchases)} picks in, ${me.budget_remaining} left, "
          f"{me.unfilled} slots, {len(candidates)} rows priced")
    print(f"  {'grid':>5} {'collapsed':>10} {'median bid':>11} {'mean bid':>10} "
          f"{'secs':>7}")
    for g in grids:
        start = time.perf_counter()
        curves = willingness_to_pay(
            board, state, team, candidates, excluded=punts, blend=blend,
            projection=live.projection, grid_points=g,
        )
        elapsed = time.perf_counter() - start
        bids = max_bids(curves)
        print(f"  {g:>5} {100.0 * (curves.crossing <= 0).mean():>9.1f}% "
              f"{np.median(bids):>11.2f} {bids.mean():>10.2f} {elapsed:>7.2f}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--team", default=None)
    ap.add_argument("--picks", type=int, nargs="*", default=[0],
                    help="draft states to measure, as a number of completed lots")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--step", type=int, default=5, help="budget grid step, in dollars")
    ap.add_argument("--blended", action="store_true",
                    help="price through the live punt ensemble, as wtp.py does")
    ap.add_argument("--verbose", action="store_true", help="print every grid point")
    ap.add_argument("--grid-sweep", type=int, nargs="*", default=None,
                    metavar="N",
                    help="instead of dV/db, sweep GRID_POINTS and report what the\n"
                         "walk-away prices do (default 9 33 65; slow)")
    args = ap.parse_args()

    settings = get_settings()
    team = args.team or settings.my_team
    board = static_board()
    picks = sorted(set(args.picks))
    purchases: tuple = ()
    if max(picks) > 0:
        purchases = run_auction(board, seed=args.seed).purchases
        if max(picks) > len(purchases):
            print(f"only {len(purchases)} lots in the simulated draft")
            return 1

    print(f"\nTHE MARGINAL VALUE OF A DOLLAR -- {team}"
          + ("" if max(picks) == 0 else f", mid-draft states from seed {args.seed}"))
    if args.grid_sweep is not None:
        grids = args.grid_sweep or [9, 33, 65]
        print("  grid resolution of the continuation frontier "
              "(GRID_POINTS sets option supply, not just price resolution)")
        for k in picks:
            grid_sweep(board, derive(purchases[:k]), team, grids)
        print()
        return 0

    for k in picks:
        report(board, derive(purchases[:k]), team,
               blended=args.blended, step=args.step, verbose=args.verbose)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
