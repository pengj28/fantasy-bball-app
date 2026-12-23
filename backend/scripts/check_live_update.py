"""Backtest the live projection update on a finished season. Offline; reads the caches.

    .venv/bin/python backend/scripts/check_live_update.py [--fit 2025-26 --prior 2024-25]

THE QUESTION: after a player's first n games, which predicts his REST OF SEASON per-game
line best -- the projection, his average so far, or `live.posterior` of the two?

THE PROJECTION IS A STAND-IN. There are no saved Hashtag lines for a finished season, so
the prior is the regressed carry-forward from the season before (the same one
`build_covariance_fit.py` measures), with its own error covariance as Omega (skill 1.0).
The machinery is identical to the live one; only the prior is worse than Hashtag, which
makes the data look MORE useful here than it is live. Two caveats, both small: the
carry-forward's regression coefficients are fitted on the very season being predicted,
and its error matrix was measured on it too.

LATE CHECKPOINTS (40-60) SCORE FEWER PLAYERS: only those with MIN_REST games left after
the checkpoint, so every row prints its own count. Relative MSE is against the prior on
that same population, so it compares methods within a row, not one row with another. The
target is also only ~10-40 games, so its sampling noise dominates the RMSEs there.

THE TRUE RATE DRIFTS, and this test keeps the drift in: the target is games n+1 onward,
not the season average, so a role change mid-season counts against every method.

TRADES are checked separately (`trades`): every player who changed teams once with 10+
games before and 20+ after, predicted after k games on the new team, by pooling all his
games against restarting at the trade as `live.apply_live` does. The trade section uses
a 12 mpg cut whatever `--min-mpg` says: at 24 there are too few trades to read.

SCALED OMEGA is the calibration check. If the fitted Omega is right, scaling it by 0.5
or 2 should do worse than 1.0. That is a check on the fit, NOT a tuning knob.

Error is reported per stat as RMSE, plus one summary: the sum over stats of MSE divided
by the prior's MSE, so every stat counts equally whatever its units.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np  # noqa: E402

from backend.fbb.model.variance import (  # noqa: E402
    RAW_STATS, load_covariance_fit, per_game_covariance,
)
from backend.fbb.projections.live import posterior, team_stints  # noqa: E402
from backend.fbb.sim.gamelogs import load_game_rows  # noqa: E402
from backend.scripts.build_covariance_fit import (  # noqa: E402
    MIN_GAMES_CARRY, MIN_MPG_REGULAR, by_player, carry_forward, season_lines,
)

SHOWN = ("fga", "fgm", "fta", "ftm", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov")
CHECKPOINTS = (1, 2, 3, 5, 10, 20, 30, 40, 50, 60)

#: Games a player must have AFTER a checkpoint to be scored at it. Up to 30 games the
#: 40-game entry cut already leaves 10+; past that each checkpoint drops the players who
#: did not reach it plus MIN_REST, so the late rows score a smaller, healthier population.
MIN_REST = 10
SCALES = (0.5, 1.0, 2.0)


TRADE_GAMES = (1, 3, 5, 10)
TRADE_MIN_MPG = 12.0


def trades(rows, games_of, prior_lines, coef, base, cols) -> None:
    """Pooled vs restarted at the trade date, relative MSE against pooled."""
    cases = []
    for p, ks in games_of.items():
        if p not in prior_lines or prior_lines[p][0] < MIN_GAMES_CARRY:
            continue
        if prior_lines[p][3] < TRADE_MIN_MPG:
            continue
        stints = team_stints(rows.team_id[ks])
        if len(stints) == 2 and len(stints[0]) >= 10 and len(stints[1]) >= 20:
            cases.append((p, len(stints[0])))
    if not cases:
        print("no traded players to check")
        return
    start = np.array([
        [np.polyval(coef[j], prior_lines[p][1][j]) for j in range(len(RAW_STATS))]
        for p, _ in cases
    ])
    before = np.array([float(cut) for _, cut in cases])
    pre = np.array([rows.stats[games_of[p][:cut]].mean(0) for p, cut in cases])
    at_trade = posterior(start, pre, before, base)[0]
    print(f"{len(cases)} traded players (one move, {TRADE_MIN_MPG:g}+ mpg, 10+ games "
          f"before, 20+ after): relative MSE of restarting, against pooling")
    for k in TRADE_GAMES:
        so_far = np.array([rows.stats[games_of[p][:cut + k]].mean(0) for p, cut in cases])
        since = np.array([rows.stats[games_of[p][cut:cut + k]].mean(0) for p, cut in cases])
        rest = np.array([rows.stats[games_of[p][cut + k:]].mean(0) for p, cut in cases])
        pooled = posterior(start, so_far, before + k, base)[0]
        restart = posterior(at_trade, since, np.full(len(cases), float(k)), base)[0]
        ratio = ((restart - rest) ** 2).mean(0)[cols] / ((pooled - rest) ** 2).mean(0)[cols]
        print(f"  {k:2d} games on the new team: {np.mean(ratio):.3f}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fit", default="2025-26")
    parser.add_argument("--prior", default="2024-25")
    parser.add_argument("--min-mpg", type=float, default=MIN_MPG_REGULAR,
                        help="prior-season minutes cut; lower it to include the bench")
    args = parser.parse_args()

    rows = load_game_rows(args.fit)
    prior_lines = season_lines(load_game_rows(args.prior))
    fit_lines = season_lines(rows)
    coef, error, _ = carry_forward(prior_lines, fit_lines)
    base = replace(load_covariance_fit(), carry_forward_error=error, projection_skill=1.0)

    games_of = by_player(rows)
    ids = [
        p for p in games_of
        if p in prior_lines and prior_lines[p][0] >= MIN_GAMES_CARRY
        and prior_lines[p][3] >= args.min_mpg and len(games_of[p]) >= 40
    ]
    prior = np.array([
        [np.polyval(coef[j], prior_lines[p][1][j]) for j in range(len(RAW_STATS))]
        for p in ids
    ])
    print(f"{len(ids)} players: >= {MIN_GAMES_CARRY} games and {args.min_mpg:g} mpg in "
          f"{args.prior}, >= 40 games in {args.fit}\n")

    cols = [RAW_STATS.index(s) for s in SHOWN]
    header = "  n  method        " + " ".join(f"{s:>6}" for s in SHOWN) + "   rel MSE"
    all_ids, all_prior = ids, prior
    for n in CHECKPOINTS:
        keep = np.array([len(games_of[p]) >= n + MIN_REST for p in all_ids])
        ids, prior = [p for p, k in zip(all_ids, keep) if k], all_prior[keep]
        so_far = np.array([rows.stats[games_of[p][:n]].mean(0) for p in ids])
        rest = np.array([rows.stats[games_of[p][n:]].mean(0) for p in ids])
        games = np.full(len(ids), float(n))
        print(f"after {n} games: {len(ids)} players with >= {MIN_REST} games left")

        candidates = {"projection": prior, "season so far": so_far}
        for scale in SCALES:
            fit = replace(base, projection_skill=scale)
            label = "posterior" if scale == 1.0 else f"  Omega x{scale:g}"
            candidates[label] = posterior(prior, so_far, games, fit)[0]

        mse_prior = ((prior - rest) ** 2).mean(0)[cols]
        print(header)
        for label, guess in candidates.items():
            mse = ((guess - rest) ** 2).mean(0)[cols]
            rmse = " ".join(f"{v:6.3f}" for v in np.sqrt(mse))
            print(f"{n:3d}  {label:<13} {rmse}   {np.mean(mse / mse_prior):7.3f}")

        # OMEGA_POST IS WHAT THE LIVE LAYER IS HANDED, so its size is checked too. The
        # posterior's expected squared error against the rest-of-season average is its
        # own uncertainty plus that average's sampling noise, S over the games left.
        _, omega_post, _ = posterior(prior, so_far, games, base)
        left = np.array([len(games_of[p]) - n for p in ids], dtype=float)
        noise = per_game_covariance(prior, base) / left[:, None, None]
        expected = np.diagonal(omega_post + noise, axis1=1, axis2=2).mean(0)[cols]
        print(f"{n:3d}  {'(predicted)':<13} " + " ".join(f"{v:6.3f}" for v in np.sqrt(expected)))
        print()

    trades(rows, games_of, prior_lines, coef, base, cols)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
