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
from backend.fbb.pricing import wtp
from backend.fbb.pricing.board import static_board
from backend.fbb.pricing.live import live_board
from backend.fbb.pricing.wtp import max_bids, willingness_to_pay
from backend.fbb.settings import get_settings, settings_path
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
        # `active`, like every other lineup builder: an IR'd body contributes nothing.
        # No simulated draft ever has one, so this is consistency rather than a fix --
        # but these scripts can be pointed at the live log, which now does.
        index_by_id[p.person_id] for p in me.active if p.person_id in index_by_id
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


def grid_sweep(board, state, team, pairs, *, monotone_in_options=False):
    """Sweep the two knobs that used to be one, and report what each of them does.

    `GRID_POINTS` was never only the price resolution of the WTP curve. `wtp.py` derived
    the option-generation budgets from the same grid -- `budgets = budget_remaining -
    prices` -- so one number also set HOW MANY continuation rosters got generated. Those
    two effects have opposite characters, which is why section 20.8's sweep came out
    non-monotone and could not attribute itself:

      * PRICE RESOLUTION moves the interpolated crossing, in either direction. Sampling a
        fixed curve more finely does not make the curve higher; it relocates where the
        straight line between two samples is judged to hit zero. There is no reason for
        that to have a sign, and nine samples across a ~$194 cap bracket the crossing to
        about $24, so there is every reason for it to be noisy.
      * OPTION SUPPLY moves the frontier itself, and only upward. The generators are
        deterministic per budget level and dedupe on roster identity, so the option set at
        a finer ladder is a SUPERSET of the set at a coarser one whenever the ladders nest
        -- 9, 17, 33, 65, 129 all do, being 8, 16, 32, 64, 128 intervals. A maximum over a
        superset cannot fall.

    `monotone_in_options` asserts the second bullet instead of trusting it. It only makes
    sense when the price grid is held fixed, because otherwise the rows are curves sampled
    at different places and are not comparable pointwise.

    Section 19.11 rejected tuning `GRID_POINTS`, correctly, when the continuation value
    was incoherent and a finer grid would only have made a wrong function smoother. That
    was a different architecture, and it is also a different knob from the one the bullets
    above say has a direction.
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
    print(f"  {'price':>5} {'option':>6} {'collapsed':>10} {'median bid':>11} "
          f"{'mean bid':>10} {'options':>8} {'secs':>7}")
    previous = None
    violations = 0
    for grid_points, option_points in pairs:
        start = time.perf_counter()
        curves = willingness_to_pay(
            board, state, team, candidates, excluded=punts, blend=blend,
            projection=live.projection, grid_points=grid_points,
            option_points=option_points,
        )
        elapsed = time.perf_counter() - start
        bids = max_bids(curves)
        # `standin_pool` is every player appearing in any generated option, which is the
        # closest thing to "how much option supply did that buy" the curves carry out.
        print(f"  {'$1' if grid_points is None else grid_points:>5} {option_points:>6} "
              f"{100.0 * (curves.crossing <= 0).mean():>9.1f}% "
              f"{np.median(bids):>11.2f} {bids.mean():>10.2f} "
              f"{len(curves.standin_pool):>8} {elapsed:>7.2f}")
        if monotone_in_options and previous is not None:
            # -inf means "nothing affordable", and it is the one value that legitimately
            # improves to a finite number; comparing it numerically would read as a rise
            # from -inf and tell us nothing, so only finite pairs are checked.
            both = np.isfinite(previous) & np.isfinite(curves.raw)
            violations += int(np.sum(curves.raw[both] < previous[both] - 1e-12))
        previous = curves.raw

    if monotone_in_options:
        print(f"    -> frontier monotone in option supply: "
              f"{'YES' if violations == 0 else f'NO, {violations} points fell'}")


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
                    help="instead of dV/db, sweep BOTH knobs together the way they were\n"
                         "coupled before section 20.8 (default 9 33 65; slow)")
    ap.add_argument("--option-sweep", type=int, nargs="*", default=None,
                    metavar="N",
                    help="sweep option supply alone, price grid held at GRID_POINTS.\n"
                         "This is the one with a direction (default 9 17 33 65; slow)")
    ap.add_argument("--price-sweep", type=int, nargs="*", default=None,
                    metavar="N",
                    help="sweep price resolution alone, option supply held at\n"
                         "OPTION_POINTS. Nearly free (default 9 17 33 65 129 257)")
    ap.add_argument("--price-grid", type=int, default=None, metavar="N",
                    help="pin the price grid during --option-sweep. The default is the\n"
                         "shipped DOLLAR_RESOLVED; pass 9 to reproduce section 20.8's\n"
                         "recorded option-supply table")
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
    # Name the league, for the reason `check_wtp_collapse.py` names it: sweeping `teams`
    # through `FBB_SETTINGS_PATH` once produced a cell that silently measured the DEFAULT
    # league, because `_load_from_disk` falls back to defaults when an override points at
    # a file that is not there. This script is swept the same way and was the last one
    # still reporting numbers that carried no record of what they were numbers about.
    print(f"league: {settings.teams} teams, ${settings.budget}, "
          f"{settings.roster_spots} spots, {len(settings.categories)} categories, "
          f"{settings.contributors} contributors, "
          f"{len(board.pool.players)} in pool, config {settings_path()}")
    sweeps = [
        (args.grid_sweep, [9, 33, 65], "coupled, as before section 20.8",
         lambda n: (n, n), False),
        (args.option_sweep, [9, 17, 33, 65], "option supply alone",
         lambda n: (args.price_grid, n), True),
        (args.price_sweep, [9, 17, 33, 65, 129, 257], "price resolution alone",
         lambda n: (n, wtp.OPTION_POINTS), False),
    ]
    for requested, default, label, pair, monotone in sweeps:
        if requested is None:
            continue
        print(f"  {label}: price samples x option-generation levels")
        if monotone and args.price_grid is None:
            print("  price grid pinned to the shipped DOLLAR_RESOLVED "
                  "(--price-grid 9 reproduces section 20.8's table)")
        for k in picks:
            grid_sweep(board, derive(purchases[:k]), team,
                       [pair(n) for n in (requested or default)],
                       monotone_in_options=monotone)
        print()
    if any(requested is not None for requested, *_ in sweeps):
        return 0

    for k in picks:
        report(board, derive(purchases[:k]), team,
               blended=args.blended, step=args.step, verbose=args.verbose)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
