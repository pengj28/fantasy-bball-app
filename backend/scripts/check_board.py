#!/usr/bin/env python3
"""Eyeball the static board before trusting a price on it.

Section 13.4 of REBUILD_PROMPT.md makes this a required step, not a convenience: three
of this system's worst bugs (landmines 1, 2 and 3) were invisible to unit tests and to
reading the formulas, and obvious within thirty seconds of looking at an actual board.
Unit tests pin down invariants; only a human looking at names and dollars notices that
the board is internally consistent and still wrong.

The known-good reference shape, from a sane pool:

  * about as many players clear replacement as the league rosters -- 142 against a
    target of 140 at 20x7, and the search re-runs on a settings edit
  * the top of the board is the consensus top-5 fantasy players, at roughly $69-139
  * the tail bottoms out near $1

    python backend/scripts/check_board.py [path-to-saved-page]
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.fbb.pricing.board import format_board, static_board  # noqa: E402
from backend.fbb.settings import CATEGORY_LABELS, MAIN_POSITIONS, get_settings  # noqa: E402

OK, WARN, BAD = "  ok ", " WARN", " FAIL"


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else None
    board = static_board(path)
    settings = get_settings()
    scored = board.scored
    rep = board.replacement
    rate = board.frozen_rate
    problems = 0

    print(f"\nprojections: {board.pool.source_path}")
    print(f"league: {settings.teams} teams x {settings.roster_spots} spots, "
          f"${settings.budget} each\n" + "=" * 72)

    # -- G-score sanity ------------------------------------------------------
    ref_mean = scored.gscores[scored.anchors.reference_index].mean(axis=0)
    print(f"  reference pool: {len(scored.anchors.reference_index)} players "
          f"of {len(scored)}")
    if np.abs(ref_mean).max() < 1e-6:
        print(f"{OK}  reference-pool G-scores average to zero in all "
              f"{len(scored.categories)} categories")
    else:
        print(f"{BAD}  reference-pool G-scores are off-centre: "
              f"max |mean| = {np.abs(ref_mean).max():.2e}")
        problems += 1

    # Landmine 9: if units ever slip to season totals, tau vanishes against sigma and
    # the G-score silently degrades into a plain Z-score. Nothing raises; show it.
    anchors = scored.anchors
    inflation = np.sqrt(
        anchors.counting_sd**2 + settings.kappa * anchors.counting_tau2
    ) / anchors.counting_sd
    print("\n  week-to-week noise, as denominator inflation over a plain Z-score:")
    for cat, sigma, tau, ratio in zip(
        anchors.counting_categories, anchors.counting_sd,
        np.sqrt(anchors.counting_tau2), inflation,
    ):
        flag = OK if ratio > 1.05 else WARN
        print(f"{flag}  {CATEGORY_LABELS[cat]:>4}  sigma {sigma:7.3f}  "
              f"tau {tau:7.3f}  x{ratio:.3f}")
    if inflation.min() <= 1.05:
        print(f"{WARN}  a category with tau ~ 0 means G-scores have collapsed "
              f"toward Z-scores -- check that units are WEEKLY")
        problems += 1

    # -- replacement ---------------------------------------------------------
    print(f"\n  replacement rank: {rep.rank} (calibrated by search, not assumed)")
    for pos in MAIN_POSITIONS:
        depth = sum(1 for p in scored.players if pos in p.positions)
        print(f"         {pos:>2}: level {rep.levels[pos]:+7.3f}   "
              f"pool depth {depth}")

    print(f"\n  clearing replacement: {rep.qualifying} (target {rep.target})")
    if rep.qualifying < rep.target:
        print(f"{BAD}  fewer players clear replacement than the league rosters -- "
              f"the pool is too shallow or too truncated to price")
        problems += 1
    elif rep.qualifying > rep.target * 1.10:
        print(f"{WARN}  {rep.qualifying - rep.target} more than the league rosters; "
              f"expected a handful at most from rank-boundary ties")
        problems += 1
    else:
        print(f"{OK}  matches the {rep.target} players this league actually rosters")

    # -- dollars -------------------------------------------------------------
    priced = board.market_price
    above = rep.vor > 0
    allocated = priced[above].sum()
    print(f"\n  exchange rate: ${rate.dollars_per_unit:.2f} per unit of VOR")
    print(f"  spendable budget: ${rate.spendable_budget:,.0f} "
          f"(${settings.total_budget:,} less ${settings.min_bid} x "
          f"{rate.unfilled_slots} unfilled slots)")
    print(f"  allocated above replacement: ${allocated:,.0f}")
    if abs(allocated - rate.spendable_budget) > 0.02 * rate.spendable_budget:
        print(f"{BAD}  allocation does not match the spendable budget")
        problems += 1
    else:
        print(f"{OK}  the board spends exactly what the room has to spend")

    top_price = priced.max()
    print(f"\n  top price ${top_price:.0f}, tail ${priced.min():.0f}")
    # A FRACTION OF ONE TEAM'S BUDGET, not a dollar range. The old literal was $75-115,
    # measured at 16x9, and it started warning on a healthy board the moment the league
    # changed shape -- the top price tracks league size (~$108 at 16x9, $148 at 16x7,
    # $139 at 20x7, $127 at 20x8, all sane). The band still catches what this guard is
    # for: a board whose top player is priced like a bench body, or one valuing the top
    # of the pool at several budgets' worth.
    lo, hi = 0.25 * settings.budget, 0.90 * settings.budget
    if not lo <= top_price <= hi:
        print(f"{WARN}  expected the most expensive player between ${lo:.0f} and "
              f"${hi:.0f} (25-90% of a ${settings.budget} budget)")
        problems += 1
    if priced.min() > settings.min_bid:
        print(f"{WARN}  nothing prices at the ${settings.min_bid} minimum -- "
              f"the pool may be truncated above replacement level")
        problems += 1

    # -- PF provenance, inside the tier that actually gets drafted ------------
    # The board-wide coverage number is the wrong one to look at: a guessed foul rate on
    # a player nobody drafts costs nothing. What matters is guessed rates carrying real
    # dollars, so this counts them over the rostered tier and prices them.
    guessed = [
        row for row in board.rows(rep.target) if row["pf_source"] == "prior"
    ]
    print(f"\n  PF provenance in the top {rep.target} (the rostered tier): "
          f"{rep.target - len(guessed)} modelled, {len(guessed)} on a positional prior")
    if guessed:
        exposure = sum(row["market_price"] for row in guessed)
        print(f"        ${exposure:,.0f} of board value rests on a guessed foul rate:")
        for row in guessed:
            big = "  <-- big, prior is widest here" if (
                "C" in row["positions"] or "PF" in row["positions"]
            ) else ""
            print(f"        #{row['rank']:>3}  {row['name'][:24]:24} "
                  f"${row['market_price']:>5.0f}{big}")
        if exposure > 0.05 * settings.total_budget:
            print(f"{WARN}  that is over 5% of the league's money on guessed fouls -- "
                  f"hand-correct the expensive ones in overrides.json")
            problems += 1

    # -- the actual board ----------------------------------------------------
    print("\n" + "=" * 72)
    print("TOP 20 -- these should be recognisable as the consensus top of the draft\n")
    print(format_board(board, 20))

    print("\nAROUND THE REPLACEMENT CLIFF -- value here should be near zero\n")
    cliff = board.rows(rep.qualifying + 3)[-6:]
    for row in cliff:
        print(f"{row['rank']:>3} {row['name'][:24]:24} "
              f"{'/'.join(row['positions']):9} "
              f"base {row['baseline_value']:+6.2f}  VOR {row['vor']:+6.2f}  "
              f"${row['market_price']:>5.0f}  (vs {row['replacement_position']})")

    print("\n" + "=" * 72)
    print("PASS -- board shape matches the reference\n" if problems == 0
          else f"{problems} thing(s) to look at above\n")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
