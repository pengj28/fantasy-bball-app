"""Why does a WTP curve collapse at $0? Section 20.1's open lead, decomposed.

THE QUESTION THIS ANSWERS. Section 20.1 records that 33.9% of walk-away crossings sit at
$0 and treats the number as one pathology. A second-opinion review pushed back on exactly
that framing: under a coherent continuation frontier some free players genuinely ARE worth
nothing to you, because a roster spot is scarce and spending one on a body who cannot crack
your nine is a real loss. A single percentage cannot tell that case apart from a frontier
that failed to find the roster it was looking for, and the two want opposite fixes.

THE BUCKETS, ordered by how much they should worry anybody:

  standin    -- the projected roster already holds this player, so buying them changes
                the lineup not at all and a zero crossing is the arithmetic working.
  inert      -- they do not out-value the weakest body your projection already rosters,
                so they cannot improve the lineup at any price. WTP <= 0 is the correct
                answer and the slot is worth more than the body. The reviewer's
                "true zero".
  slot-cost  -- they DO out-value the weakest projected contributor and the frontier
                still cannot build a roster around them worth more than the base.
                Legitimate in principle -- a scarce slot is a real cost -- and also the
                bucket most likely to be hiding a search failure. Reported separately for
                that reason, never folded into "inert".
  infeasible -- no completion was affordable at all. A hard failure; should be zero.

WHY NOT `WtpCurves.contributes`. It is the natural field to reach for and it is dead.
`contributes` asks whether the candidate appears in `top_contributors(roster, ...)`, and
section 19.4 moved `contributors` from 7 to 9 to match `roster_spots`. Every member of a
nine-man roster is now a contributor by construction, so the flag has been unconditionally
True since that change and cannot separate anything. The buckets below use the Model B
flags -- `displaces` and `already_there` -- which are the ones `live.py` already trusts for
`value_note`.

THE BASELINE CHECK IS THE OTHER HALF, AND IT IS THE HALF THAT FOUND SOMETHING. `wtp.py`
subtracts `base_score`, the objective of the projected lineup built by section 9's
imputation -- a sequential budget walk-down that never consults the objective. The
candidate rosters it compares against come from `completion_options`, the section 11
frontier. Those are two different completion rules, so any gap between them is a constant
offset sitting under every curve before a single candidate is considered.

Section 11's gate (`check_continuation.py`) measures that gap under the BALANCED objective
and finds the frontier ahead. The live layer does not run the Balanced objective -- it runs
the punt-blended one. This script measures both, because they do not have to agree, and at
pick 0 they do not.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.league.state import derive
from backend.fbb.model.imputation import (
    available_pool, completion_objective, completion_options, imputation_seeds,
    merge_options, top_contributors,
)
from backend.fbb.pricing import wtp
from backend.fbb.pricing.board import static_board
from backend.fbb.pricing.live import live_board
from backend.fbb.settings import get_settings, settings_path
from backend.fbb.sim.auction import run_auction

BUCKETS = ("standin", "inert", "slot-cost", "infeasible")


def baseline_gap(board, state, team, live, *, blended):
    """(imputation, frontier) objective of two complete rosters at the same budget.

    `blended=False` reproduces what `check_continuation.py` gates on; `blended=True` is
    what `wtp.py` actually subtracts. The frontier value maximises over the SAME budget
    grid `wtp.py` sweeps -- `completion_options` generates its rosters per budget level,
    so handing it a single budget builds a thinner option set and understates the
    frontier for reasons that have nothing to do with the model.
    """
    settings = get_settings()
    me = state.team(team)
    kw = {}
    if blended:
        kw = dict(
            excluded=[s.strategy.punts for s in live.ensemble.standings],
            blend=np.array(
                [s.weight * s.normalization for s in live.ensemble.standings]
            ),
        )
    objective = completion_objective(board, live.projection.opponents_of(team), **kw)
    layout = objective.layout
    baseline = board.scored.baseline_value

    index_by_id = board.scored.index_by_id()
    real = tuple(
        # `active`, like every other lineup builder: an IR'd body contributes nothing.
        # No simulated draft ever has one, so this is consistency rather than a fix --
        # but these scripts can be pointed at the live log, which now does.
        index_by_id[p.person_id] for p in me.active if p.person_id in index_by_id
    )
    imputed = float(objective.score(
        layout.totals(live.projection.teams[team].lineup)[None, :]
    )[0])

    # OPTION_POINTS, not the price grid. These budgets are handed to the two generators
    # purely to manufacture rosters, which is the job section 20.8 separated out of
    # `GRID_POINTS`; the price resolution of the curve has nothing to do with how big an
    # option set the frontier maximises over, and since the shipped price grid became
    # dollar-resolved the two numbers are no longer even the same order of magnitude.
    grid = float(me.budget_remaining) - np.linspace(
        0.0, float(me.max_bid), wtp.OPTION_POINTS
    )
    pool = available_pool(board, state)
    # Mirror `wtp.py`'s option set exactly, seeds included. An instrument that measured a
    # frontier the board does not run would be reporting a gap nobody is exposed to --
    # and closing the seeded gap is the whole point of the seeds.
    options = merge_options(
        completion_options(
            board, real=real, unfilled=me.unfilled, budgets=grid,
            pool=pool, objective=objective,
        ),
        imputation_seeds(
            board, real=real, unfilled=me.unfilled, budgets=grid, pool=pool,
            projected=live.projection.teams[team].standins,
        ),
    )
    frontier = max(
        (
            float(objective.score(layout.totals(top_contributors(
                (*real, *option.standins), baseline, settings.contributors,
            ))[None, :])[0])
            for option in options if option.cost <= me.budget_remaining + 1e-12
        ),
        default=float("nan"),
    )
    return imputed, frontier


def decompose(board, state, team):
    """One state: the two baseline gaps and the collapse buckets."""
    live = live_board(board, state, team=team)
    curves = live.curves
    me = state.team(team)
    n = len(curves.candidates)
    if n == 0:
        return None

    at_zero = curves.raw[:, 0]
    collapsed = curves.crossing <= 0.0

    marginals = live.ensemble.marginals
    position_of = {c: i for i, c in enumerate(marginals.candidates)}
    displaces = np.array(
        [bool(marginals.displaces[position_of[c]]) for c in curves.candidates]
    )
    already = np.array(
        [bool(marginals.already_there[position_of[c]]) for c in curves.candidates]
    )

    counts = dict.fromkeys(BUCKETS, 0)
    slot_cost_rows = []
    for i in range(n):
        if not collapsed[i]:
            continue
        if not np.isfinite(at_zero[i]):
            counts["infeasible"] += 1
        elif already[i]:
            counts["standin"] += 1
        elif not displaces[i]:
            counts["inert"] += 1
        else:
            counts["slot-cost"] += 1
            slot_cost_rows.append(i)

    return {
        "picks": len(me.purchases),
        "budget": me.budget_remaining,
        "unfilled": me.unfilled,
        "priced": n,
        "collapsed": int(collapsed.sum()),
        "counts": counts,
        "balanced": baseline_gap(board, state, team, live, blended=False),
        "blended": baseline_gap(board, state, team, live, blended=True),
        "slot_cost_rows": slot_cost_rows,
        "live": live,
        "curves": curves,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--team", default=None, help="seat to price for")
    ap.add_argument("--picks", type=int, nargs="*", default=[0],
                    help="draft states to measure, as a number of completed lots")
    ap.add_argument("--seed", type=int, default=0,
                    help="seed for the all-bot auction that supplies mid-draft states")
    ap.add_argument("--verbose", action="store_true",
                    help="name the players in the slot-cost bucket")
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

    print(f"\nWTP COLLAPSE DECOMPOSITION -- {team}"
          + ("" if max(picks) == 0 else f", mid-draft states from seed {args.seed}"))

    # NAME THE LEAGUE THIS MEASURED, the way `run_harness.py` does. Every number below
    # is a number about one league shape, and a table of them carries no record of which.
    # That is not a hypothetical: sweeping `teams` through `FBB_SETTINGS_PATH` produced a
    # cell that silently measured the DEFAULT league, because `_load_from_disk` falls
    # back to defaults when an explicitly-set override points at a file that is not there
    # -- the same "it still parses, so it looks fine" failure the import check exists for.
    # The result was plausible, wrong, and caught only by being identical to another row.
    print(f"league: {settings.teams} teams, ${settings.budget}, "
          f"{settings.roster_spots} spots, {len(settings.categories)} categories, "
          f"{settings.contributors} contributors, "
          f"{len(board.pool.players)} in pool, config {settings_path()}")

    print("\nbaseline comparability: two completion rules, same budget, same roster")
    print("  the gap is a constant offset under every WTP curve at that state\n")
    print(f"  {'picks':>5} {'budget':>7} | {'BALANCED obj':^24} | "
          f"{'BLENDED obj (what ships)':^24}")
    print(f"  {'':>5} {'':>7} | {'imput.':>7} {'front.':>7} {'gap':>8} | "
          f"{'imput.':>7} {'front.':>7} {'gap':>8}")
    results = []
    for k in picks:
        result = decompose(board, derive(purchases[:k]), team)
        if result is None:
            print(f"  {k:>5}   (no candidates priced)")
            continue
        results.append(result)
        bi, bf = result["balanced"]
        li, lf = result["blended"]
        print(f"  {result['picks']:>5} {result['budget']:>7} | "
              f"{bi:>7.5f} {bf:>7.5f} {bf - bi:>+8.5f} | "
              f"{li:>7.5f} {lf:>7.5f} {lf - li:>+8.5f}")

    print("\ncollapse buckets\n")
    print(f"  {'picks':>5} {'priced':>7} {'collapsed':>10} {'':>6} "
          + " ".join(f"{b:>11}" for b in BUCKETS))
    for result in results:
        rate = 100.0 * result["collapsed"] / result["priced"]
        cells = " ".join(f"{result['counts'][b]:>11}" for b in BUCKETS)
        print(f"  {result['picks']:>5} {result['priced']:>7} "
              f"{result['collapsed']:>10} {rate:>5.1f}% {cells}")

    total_collapsed = sum(r["collapsed"] for r in results)
    if total_collapsed:
        true_zero = sum(
            r["counts"]["standin"] + r["counts"]["inert"] for r in results
        )
        suspect = sum(
            r["counts"]["slot-cost"] + r["counts"]["infeasible"] for r in results
        )
        print(f"\n  across all states: {total_collapsed} collapsed curves")
        print(f"    correctly zero (standin + inert): {true_zero:>4}"
              f"  ({100.0 * true_zero / total_collapsed:.1f}%)")
        print(f"    worth investigating (slot-cost + infeasible): {suspect:>4}"
              f"  ({100.0 * suspect / total_collapsed:.1f}%)")

    if args.verbose:
        for result in results:
            rows = result["slot_cost_rows"]
            if not rows:
                continue
            price = board.market_price
            curves = result["curves"]
            print(f"\n  slot-cost rows at {result['picks']} picks, "
                  f"dearest first:")
            rows = sorted(rows, key=lambda i: -price[curves.candidates[i]])
            for i in rows[:20]:
                player = board.scored.players[curves.candidates[i]]
                print(f"    {player.name:<28} ${price[curves.candidates[i]]:>5.0f}"
                      f"  wtp(0) = {curves.raw[i, 0]:+.5f}")

    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
