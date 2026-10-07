#!/usr/bin/env python3
"""Is the live layer's matchup probability calibrated against REAL joint weeks? Phase 14's gate.

    .venv/bin/python backend/scripts/check_calibration.py [--weeks 40000]

Scores the live league's projected lineups three ways and compares them matchup by
matchup:

  resample      real 2025-26 player-weeks, rescaled to the projections, every category
                counted jointly from one simulated week per team -- the independent scorer
                (`sim/resample.py`). Shares no variance model with the engine.
  independent   the pre-phase-14 engine: per-category Phi, then the Poisson-binomial DP
                as if the nine categories were unrelated.
  model         the phase-14 engine with ONLY what the resample can also see -- weekly
                noise and its covariance. Projection error and the injury replacement
                mixture are switched off for this comparison, because the resample has
                neither: it rescales to the projections (no projection error) and its
                cache has no rows for weeks a player sat out entirely.

The statistic is the slope of resample on each scorer, centred at 0.5 -- "how far from a
coin flip does the real joint outcome land, per unit of how far the scorer said". 1.0 is
calibrated; below 1.0 the scorer overstates every edge. Measured when this was built:
independent 0.77, model 1.04. The per-category slopes check that the MARGINALS still agree
(the factor construction is not supposed to touch them).

What this cannot validate, by construction: the projection-error and absence terms. Those
are fitted directly from game logs in `build_covariance_fit.py`, each with its own check.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np  # noqa: E402

from backend.fbb.league.events import get_draft_log  # noqa: E402
from backend.fbb.league.state import Draft  # noqa: E402
from backend.fbb.model.imputation import project_rosters  # noqa: E402
from backend.fbb.model.variance import load_covariance_fit, weekly_covariance  # noqa: E402
from backend.fbb.model.winprob import (  # noqa: E402
    category_moments, contributions, matchup_grid, negated_mask, poisson_binomial_tail,
)
from backend.fbb.pricing.board import static_board  # noqa: E402
from backend.fbb.settings import get_settings  # noqa: E402
from backend.fbb.sim.gamelogs import CATEGORY_COLUMNS, GameLogsUnavailable  # noqa: E402
from backend.fbb.sim.resample import _category_values, build_donors  # noqa: E402


def slope(x: np.ndarray, y: np.ndarray) -> float:
    return float(np.polyfit(x - 0.5, y - 0.5, 1)[0])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--weeks", type=int, default=40_000)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    settings = get_settings()
    board = static_board()
    state = Draft(get_draft_log()).state()
    projection = project_rosters(board, state)
    names = tuple(projection.teams)
    n = len(names)
    off = ~np.eye(n, dtype=bool)
    upper = np.triu_indices(n, 1)
    categories = settings.categories
    negated = negated_mask(categories)
    threshold = settings.categories_to_win

    # -- the engine, restricted to what the resample can see ---------------------
    fit = replace(load_covariance_fit(), projection_skill=0.0)
    layout = contributions(
        weekly_covariance(board.pool.players, replacement=None, fit=fit),
        counting_categories=board.scored.weekly.counting_categories,
        percentage_categories=board.scored.weekly.percentage_categories,
    )
    totals = np.stack([layout.totals(projection.teams[t].lineup) for t in names])
    mu, cov = category_moments(totals, layout)
    grid = matchup_grid(mu[:, None], cov[:, None], mu[None], cov[None], negated)
    model = grid.matchup()
    independent = poisson_binomial_tail(grid.category, threshold)

    # -- the resample ------------------------------------------------------------
    try:
        donors = build_donors(board)
    except GameLogsUnavailable as exc:
        print(exc)
        return 1
    rng = np.random.default_rng(args.seed)
    weekly = np.zeros((args.weeks, n, len(CATEGORY_COLUMNS)))
    for t, name in enumerate(names):
        for index in projection.teams[name].lineup:
            weeks = donors.deviations[index]
            weekly[:, t, :] += donors.expected[index] * weeks[
                rng.integers(0, len(weeks), args.weeks)
            ]
    values = _category_values(weekly, categories)
    won = np.zeros((args.weeks, n, n))
    category_rate = np.zeros((n, n, len(categories)))
    for c in range(len(categories)):
        diff = values[:, :, c][:, :, None] - values[:, :, c][:, None, :]
        if negated[c]:
            diff = -diff
        outcome = (diff > 0) + 0.5 * (diff == 0)
        won += outcome
        category_rate[:, :, c] = outcome.mean(axis=0)
    cut = threshold - 0.5
    resample = ((won > cut) + 0.5 * (won == cut)).mean(axis=0)

    print(f"{n} teams, {len(upper[0])} matchups, {args.weeks} joint weeks each\n")
    print("per-category slope, resample on model (marginals; 1.0 = calibrated):")
    print("  " + "  ".join(
        f"{c} {slope(grid.category[:, :, i][off], category_rate[:, :, i][off]):.3f}"
        for i, c in enumerate(categories)
    ))
    print("\nmatchup slope, resample on scorer (1.0 = calibrated):")
    for label, scored in (("independent DP", independent), ("phase-14 model", model)):
        err = np.abs(scored[upper] - resample[upper])
        print(f"  {label:15s} slope {slope(scored[upper], resample[upper]):.3f}   "
              f"mean |err| {err.mean():.4f}   worst {err.max():.4f}")

    print("\nvs-field win rate, by team:")
    print(f"  {'team':28s} {'resample':>9s} {'model':>7s} {'indep':>7s}")
    rows = lambda m: np.array([m[i, off[i]].mean() for i in range(n)])  # noqa: E731
    r, m, d = rows(resample), rows(model), rows(independent)
    for i in np.argsort(-r):
        print(f"  {names[i][:28]:28s} {r[i]:9.3f} {m[i]:7.3f} {d[i]:7.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
