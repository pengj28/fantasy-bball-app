"""Backtest the prior for players the projections do not list. Offline; reads the caches.

    .venv/bin/python backend/scripts/check_unprojected.py [--fit 2024-25 --prior 2023-24
                                                          --test 2025-26]

THE QUESTION: for a player no projection knows -- no regular role the season before --
which predicts his REST OF SEASON per-game line best after his first n games: his
average so far, or `live.posterior` from the section 6 population prior?

OUT OF SAMPLE. The prior is fitted on `--fit` (unknown relative to `--prior`, exactly as
`build_covariance_fit.py` section 6 does) and scored on `--test`, whose unknowns are
judged against `--fit`. The committed fit is measured on 2025-26 itself; this runs the
same estimator a season earlier so the score is not the fit grading its own homework.

THREE COMPARISONS, the reasons the prior is built the way it is:
  * `sample`  -- the average so far. 1.000 by construction; below it is better.
  * `cf x1`   -- the same prior mean with the CARRY-FORWARD error as Omega, which is
                 what reusing the live layer's fit unchanged would have meant.
  * `pop`     -- the population's own error: what `unprojected_players` uses.

Reported as the mean over stats of MSE / the sample's MSE, for every unknown with at
least n + 10 games, and again for those averaging 15+ minutes over their first n -- the
players anyone would roster. The target is games n+1 onward, so in-season drift counts
against every method.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np  # noqa: E402

from backend.fbb.model.variance import RAW_STATS, Unprojected, load_covariance_fit  # noqa: E402
from backend.fbb.projections.live import posterior  # noqa: E402
from backend.fbb.sim.gamelogs import load_game_rows  # noqa: E402
from backend.scripts.build_covariance_fit import (  # noqa: E402
    by_player, fit_unprojected, season_lines, unprojected_ids,
)

SHOWN = [RAW_STATS.index(s) for s in
         ("fga", "fgm", "fta", "ftm", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov")]
CHECKPOINTS = (1, 2, 3, 5, 10, 15, 20)
ROTATION_MPG = 15.0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fit", default="2024-25", help="season the prior is fitted on")
    ap.add_argument("--prior", default="2023-24", help="season before --fit")
    ap.add_argument("--test", default="2025-26", help="season it is scored on")
    args = ap.parse_args()

    fit_rows, test_rows = load_game_rows(args.fit), load_game_rows(args.test)
    fit_lines = season_lines(fit_rows)
    raw = fit_unprojected(season_lines(load_game_rows(args.prior)), fit_lines)
    prior = Unprojected(mean=raw["mean"], error=raw["error"], mpg=raw["mpg"], gp=raw["gp"],
                        reference_fta=raw["reference_fta"])
    base = load_covariance_fit()
    fits = {
        "cf x1": replace(prior.fit(base), carry_forward_error=base.carry_forward_error,
                         reference_fta=base.reference_fta),
        "pop": prior.fit(base),
    }
    print(f"prior fitted on {raw['players']} unknowns of {args.fit}: "
          f"{raw['mpg']:.1f} mpg, median {raw['gp']} games")

    games_of = by_player(test_rows)
    unknown = set(unprojected_ids(fit_lines, season_lines(test_rows), min_games=2))
    for n in CHECKPOINTS:
        ids = [p for p in games_of if p in unknown and len(games_of[p]) >= n + 10]
        so_far = np.array([test_rows.stats[games_of[p][:n]].mean(0) for p in ids])
        rest = np.array([test_rows.stats[games_of[p][n:]].mean(0) for p in ids])
        mpg = np.array([test_rows.minutes[games_of[p][:n]].mean() for p in ids])
        start = np.repeat(prior.mean[None], len(ids), axis=0)
        games = np.full(len(ids), float(n))
        guesses = {name: posterior(start, so_far, games, f)[0] for name, f in fits.items()}

        line = f"n={n:2d}"
        for label, mask in (("all", np.ones(len(ids), bool)), (f"{ROTATION_MPG:g}+ mpg", mpg >= ROTATION_MPG)):
            def mse(guess):
                return ((guess - rest)[mask][:, SHOWN] ** 2).mean(axis=0)
            sample = mse(so_far)
            scores = "  ".join(f"{name} {(mse(g) / sample).mean():.3f}" for name, g in guesses.items())
            line += f"  | {label} ({mask.sum():3d}): sample 1.000  {scores}"
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
