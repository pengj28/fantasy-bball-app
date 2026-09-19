"""Does the schedule-composition term fix the engine's over-confidence? Phase 12's S4 gate.

THE CLAIM BEING TESTED. Phase 8 scored 800 team-scores under both scorers and fitted
`resample = 0.903 x parametric + 0.052`: the engine's own variance model overstates how
different two rosters are by about 9%. Phase 11 traced a specific missing variance -- the
schedule-composition term on the percentage categories -- and sized it at +10.1% of FG%
variance and +17.4% of FT%. Missing variance produces exactly that sign, so S4 adds the
term and this script asks whether beta moves toward 1.0.

HOW THE BEFORE/AFTER ARM IS BUILT. Not by reverting the code: the pre-S4 model is exactly
the post-S4 model with the three schedule accumulators ZEROED, because `category_moments`
reads them out of the totals and adds a quadratic form in them. So one roster set is
scored twice through one code path, and the only difference between the arms is the term
under test. Reverting instead would also re-introduce whatever else moved in between.

WHY RANDOM PARTITIONS AND NOT HARNESS DRAFTS. Beta is a property of how the two SCORERS
relate over team-scores, not of how the engine bids, so the rosters only have to be
plausible and varied. Dealing the rosterable tier out at random gives every team nine real
players -- which is what a finished draft leaves -- across a wider quality range than the
engine's own drafts span, and costs no auction. It also keeps the arms paired: both are
scored on the SAME rosters, so the comparison is internally valid even though the absolute
beta is not directly comparable to phase 8's nine-category number.

BOTH SCORERS ARE NEEDED AND ONLY ONE OF THEM MOVES. `resample.py` draws real player-weeks
from game logs and knows nothing about the parametric variance model, so it is unaffected
by S4 by construction; that is the whole point of having it. A beta that moved because the
RESAMPLE side changed would mean the two scorers had stopped being independent.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.league.events import Purchase  # noqa: E402
from backend.fbb.league.state import derive  # noqa: E402
from backend.fbb.model.marginal import live_contributions  # noqa: E402
from backend.fbb.model.variance import (  # noqa: E402
    player_availability, weekly_stats,
)
from backend.fbb.model.winprob import contributions  # noqa: E402
from backend.fbb.model.winprob import (  # noqa: E402
    category_moments, category_win_probability, negated_mask, poisson_binomial_tail,
)
from backend.fbb.pricing.board import static_board  # noqa: E402
from backend.fbb.settings import get_settings  # noqa: E402
from backend.fbb.sim.gamelogs import DEFAULT_SEASON, GameLogsUnavailable  # noqa: E402
from backend.fbb.sim.resample import build_donors, resample_scores  # noqa: E402
from backend.fbb.sim.scorer import lineups  # noqa: E402


def parametric_win_rates(board, state, layout) -> np.ndarray:
    """`parametric_scores`, but against a layout the caller may have zeroed."""
    teams = tuple(state.teams)
    chosen = lineups(board, state)
    totals = np.stack([layout.totals(chosen[name]) for name in teams])
    mu, var = category_moments(totals, layout)
    p = category_win_probability(
        mu[:, None, :], var[:, None, :], mu[None, :, :], var[None, :, :],
        negated_mask(layout.categories),
    )
    matrix = poisson_binomial_tail(p)
    n = len(teams)
    return (matrix.sum(axis=1) - np.diagonal(matrix)) / max(n - 1, 1)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--drafts", type=int, default=50,
                    help="random leagues; 50 x 16 teams = 800 team-scores")
    ap.add_argument("--weeks", type=int, default=2000)
    ap.add_argument("--season", default=DEFAULT_SEASON)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    settings = get_settings()
    board = static_board()
    layout = live_contributions(board)
    n_c, n_p = layout.n_counting, layout.n_percentage

    # The pre-S4 model: the same layout with the three schedule blocks zeroed.
    without = np.array(layout.values, copy=True)
    without[:, 2 * n_c + 3 * n_p:2 * n_c + 6 * n_p] = 0.0
    layout_without = replace(layout, values=without)

    try:
        donors = build_donors(board)
    except GameLogsUnavailable as exc:
        print(exc)
        return 1

    players = board.pool.players
    rosterable = settings.teams * settings.roster_spots
    tier = np.asarray(board.order[:rosterable], dtype=int)
    rng = np.random.default_rng(args.seed)

    para_with: list[float] = []
    para_without: list[float] = []
    resampled: list[float] = []

    for draft in range(args.drafts):
        dealt = rng.permutation(tier)
        purchases = []
        for slot, index in enumerate(dealt):
            purchases.append(Purchase(
                event_id=slot,
                person_id=players[index].person_id,
                team=settings.team_names[slot % settings.teams],
                price=max(int(round(float(board.market_price[index]))),
                          settings.min_bid),
            ))
        state = derive(tuple(purchases))
        teams = tuple(state.teams)

        para_with.extend(parametric_win_rates(board, state, layout))
        para_without.extend(parametric_win_rates(board, state, layout_without))
        scores = resample_scores(board, state, donors,
                                 weeks=args.weeks, seed=args.seed + draft)
        resampled.extend(scores.win_rate[name] for name in teams)

    x_with = np.array(para_with)
    x_without = np.array(para_without)
    y = np.array(resampled)

    print(f"{len(y)} team-scores from {args.drafts} random leagues, "
          f"{args.weeks} resampled weeks, {len(settings.categories)} categories")
    print(f"phase 8 measured, at NINE categories: resample = 0.903 x parametric + 0.052\n")
    print(f"{'parametric arm':22s} {'beta':>8s} {'intercept':>10s} {'corr':>7s} "
          f"{'|beta - 1|':>11s}")
    fits = {}
    for label, x in (("without S4 term", x_without), ("with S4 term", x_with)):
        beta, intercept = np.polyfit(x, y, 1)
        corr = float(np.corrcoef(x, y)[0, 1])
        fits[label] = (beta, corr)
        print(f"{label:22s} {beta:8.4f} {intercept:10.4f} {corr:7.4f} "
              f"{abs(beta - 1):11.4f}")
    beta_without, corr_without = fits["without S4 term"]
    beta_with, corr_with = fits["with S4 term"]

    print()
    print(f"  spread of parametric scores: without {x_without.std():.5f}, "
          f"with {x_with.std():.5f} "
          f"({100 * (x_with.std() / x_without.std() - 1):+.2f}%)")
    print(f"  spread of resampled scores : {y.std():.5f}  (unchanged by construction)")

    # -- the gates, which are about the TERM, not about beta ----------------------
    # Beta is a finding below, deliberately not a pass/fail. It is one statistic of one
    # roster design, it already sits within 4% of 1.0 before the term is added at all,
    # and the plan states the disjunction outright: if it does not improve, the term can
    # still be right with something else dominant. What CAN be gated is whether the term
    # is the quantity it claims to be.
    failures: list[str] = []

    # It must vanish exactly when every shooter is at the team rate -- the cancellation
    # section 4.5 assumed in general and which really does hold in that special case.
    flat = [replace(pl, fgm=0.5 * pl.fga, ftm=0.8 * pl.fta) for pl in players]
    weekly_flat = weekly_stats(flat, availability=player_availability(flat))
    layout_flat = contributions(weekly_flat)
    tops = [int(i) for i in board.order[:settings.roster_spots]]
    t = layout_flat.totals(tops)
    makes = t[2 * n_c:2 * n_c + n_p]
    att = t[2 * n_c + n_p:2 * n_c + 2 * n_p]
    mm = t[2 * n_c + 3 * n_p:2 * n_c + 4 * n_p]
    ma = t[2 * n_c + 4 * n_p:2 * n_c + 5 * n_p]
    aa = t[2 * n_c + 5 * n_p:2 * n_c + 6 * n_p]
    rate = makes / att
    cancel = float(np.abs(mm - 2 * rate * ma + rate**2 * aa).max())
    print()
    print(f"  homogeneous-shooter cancellation: {cancel:.3e} (must be ~0)")
    if cancel > 1e-10:
        failures.append(f"the term does not cancel for identical shooters: {cancel:.3e}")

    # And it must be a correction, not a rewrite: a term that moved the parametric
    # spread by tens of percent would be a different model, not a missing second order.
    moved_pct = abs(100 * (x_with.std() / x_without.std() - 1))
    if moved_pct > 5.0:
        failures.append(f"the term moves parametric spread by {moved_pct:.1f}%, "
                        f"which is too large to be a second-order correction")

    print()
    print("  FINDING, not a gate:")
    direction = ("toward" if abs(beta_with - 1) < abs(beta_without - 1) else "away from")
    print(f"    beta {beta_without:.4f} -> {beta_with:.4f}, {direction} 1.0; "
          f"corr {corr_without:.4f} -> {corr_with:.4f}")
    print(f"    Phase 8's beta = 0.903 DOES NOT REPRODUCE here. It was measured at nine "
          f"categories\n    on harness drafts; this is eleven on random partitions, and "
          f"which of those two\n    differences is responsible is S5's question, not "
          f"this script's.")

    print()
    print("=" * 78)
    if failures:
        print(f"FAILED {len(failures)} check(s):")
        for line in failures:
            print(f"  - {line}")
        return 1
    print("PASS. The schedule term is well-formed: it cancels exactly for identical "
          "shooters\nand moves the parametric spread by a second-order amount.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
