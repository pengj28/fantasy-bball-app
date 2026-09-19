"""Is the continuation value monotone in remaining budget? Phase 12's S1 gate.

THE QUESTION THIS ANSWERS. A player's walk-away price is where
`P(win | roster + C, budget - P)` crosses `P(win | roster, budget)`, so the whole curve
rests on one property: **more budget cannot be worth less**. Any completion affordable at
`B` is affordable at `B' > B`, so a correct continuation value is monotone by a
feasible-set argument, with no fitting involved.

The build does not have that property. `wtp.py` carries an isotonic (PAVA) fit precisely
because the raw curves hop, and phase 5 recorded 145 of 145 raw curves arriving
non-monotone. This script measures the hop at its source -- the completion rule -- rather
than at the curve, and it is the falsification test Phase 12's S1 must pass.

WHY IT SWEEPS THE OBJECTIVE AND NOT BASELINE VALUE. Phase 11 checked monotonicity in
summed `baseline_value`, found it clean (0 inversions of 19), and wrongly concluded the
completion rule was exonerated. Baseline is not what the WTP curve is made of. Swept
against the actual top-weighted `P(>=6)` the same rule inverts on 17 of 32 steps, the
worst by +0.146 -- twice the best single punt available at eleven categories. The yardstick
was the whole error, so this script only offers the objective.

THE THREE RULES. `nearest` is `imputation.py` today: fill each slot with whoever costs
about the slot's budget share. `baseline` is the shape `punt.py`'s end-state fill already
uses: the best affordable player, by value rather than by price. `objective` is greedy on
the real objective. Expect the ordering to be stark -- price-matching does not merely
estimate the room noisily, it models every manager as someone who buys whoever costs
about the right amount, and it lands ~0.25 of objective below what the same budget buys.

Greedy is myopic and path-dependent through the per-slot budget split, so even rule C
inverts. Monotonicity is not meant to come from the generator: it comes from taking a
running maximum over the budget grid. This script deliberately does NOT apply that, so
that S1's implementation has an honest before-and-after to point at.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.league.positions import slot_guidance
from backend.fbb.league.state import derive
from backend.fbb.model.imputation import (
    available_pool, opponent_weights, project_rosters, project_team,
)
from backend.fbb.model.marginal import live_contributions
from backend.fbb.model.winprob import (
    category_moments, category_win_probability, matchup_win_probability, negated_mask,
)
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import get_settings

RULES = ("nearest", "baseline", "objective")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--low", type=int, default=40, help="lowest budget to sweep")
    ap.add_argument("--high", type=int, default=200, help="highest budget to sweep")
    ap.add_argument("--step", type=int, default=5)
    ap.add_argument("--verbose", action="store_true", help="print every sweep point")
    args = ap.parse_args()

    settings = get_settings()
    board = static_board()
    state = derive(())
    projection = project_rosters(board, state)
    pool = available_pool(board, state)
    layout = live_contributions(board)

    opponents = projection.opponents_of(settings.my_team)
    if not opponents:
        print("no opponents configured; nothing to measure")
        return 1

    theirs = np.stack([layout.totals(o.lineup) for o in opponents])
    mu_b, var_b = category_moments(theirs, layout)
    weights = opponent_weights(np.array([o.strength for o in opponents]))
    negated = negated_mask(layout.categories)

    def objective(totals: np.ndarray) -> np.ndarray:
        """(n,) top-weighted P(>=majority) for a batch of summed contribution rows."""
        totals = np.atleast_2d(totals)
        mu_a, var_a = category_moments(totals, layout)
        p = category_win_probability(
            mu_a[:, None, :], var_a[:, None, :],
            mu_b[None, :, :], var_b[None, :, :], negated,
        )
        return matchup_win_probability(p) @ weights

    baseline = board.scored.baseline_value
    price = board.market_price
    players = board.pool.players
    tolerance = 1.15

    def complete(budget: float, rule: str) -> list[int]:
        """Fill a full roster from an empty one under `rule`, spending down `budget`."""
        taken: set[int] = set()
        chosen: list[int] = []
        left = float(budget)
        for slot in range(settings.roster_spots):
            remaining = settings.roster_spots - slot
            target = max(
                float(settings.min_bid),
                (left - settings.min_bid * (remaining - 1)) / remaining,
            )
            guidance = slot_guidance(
                [players[i].positions for i in chosen], remaining
            )
            affordable = np.flatnonzero(price <= target * tolerance)
            usable = [
                int(i) for i in affordable
                if int(i) not in taken and guidance.accepts(players[int(i)].positions)
            ]
            if not usable:
                # Same fallback as imputation: an awkward roster beats no roster.
                usable = [int(i) for i in affordable if int(i) not in taken]
            if not usable:
                break
            if rule == "baseline":
                pick = max(usable, key=lambda i: (baseline[i], -i))
            else:
                current = layout.totals(chosen)
                batch = current[None, :] + layout.values[np.asarray(usable, dtype=int)]
                pick = usable[int(np.argmax(objective(batch)))]
            chosen.append(pick)
            taken.add(pick)
            left = max(0.0, left - float(price[pick]))
        return chosen

    budgets = list(range(args.high, args.low - 1, -args.step))
    print(f"sweeping ${args.high} down to ${args.low} in ${args.step} steps, "
          f"{len(budgets)} points, at pick 0\n")
    print(f"{'rule':<24} {'inversions':>14} {'worst':>10} "
          f"{'obj@high':>9} {'obj@low':>9}")

    failures = 0
    for rule in RULES:
        values = []
        for budget in budgets:
            if rule == "nearest":
                team = project_team(
                    board, name=settings.my_team, real=(),
                    unfilled=settings.roster_spots,
                    budget_remaining=float(budget), pool=pool,
                )
                lineup = team.lineup
            else:
                roster = complete(budget, rule)
                from backend.fbb.model.imputation import top_contributors
                lineup = top_contributors(roster, baseline, settings.contributors)
            values.append(float(objective(layout.totals(lineup))[0]))

        rises = [
            (budgets[i], values[i] - values[i - 1])
            for i in range(1, len(values))
            if values[i] > values[i - 1] + 1e-12
        ]
        worst = max((d for _, d in rises), default=0.0)
        if rises:
            failures += 1
        print(f"{rule:<24} {len(rises):>6} of {len(values) - 1:<5} "
              f"{'+' + format(worst, '.5f'):>10} {values[0]:>9.5f} {values[-1]:>9.5f}")
        if args.verbose:
            for budget, value in zip(budgets, values):
                print(f"      ${budget:>4}  {value:.5f}")

    print()
    if failures:
        print("NON-MONOTONE. A correct continuation value cannot fall when budget rises;")
        print("every inversion above is a hop the WTP curve inherits and PAVA hides.")
        print("Phase 12 S1 passes when the implemented rule reports 0 inversions.")
    else:
        print("MONOTONE on every rule swept.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
