#!/usr/bin/env python3
"""Fit the live layer's covariance constants. Reads two seasons of game logs; run rarely.

    .venv/bin/python backend/scripts/build_covariance_fit.py [--fit 2025-26 --prior 2024-25]

Writes `backend/data/covariance_fit.json`, which IS COMMITTED -- the same decision as
`build_pf_rates.py`, for the same reason: the inputs are gitignored caches that need a
network call to rebuild, and the app must not depend on them. Build the caches first:

    .venv/bin/python backend/scripts/fetch_game_logs.py --season 2025-26
    .venv/bin/python backend/scripts/fetch_game_logs.py --season 2024-25

FOUR THINGS ARE FITTED, and each is checked against something before it is written.

1. WEEKLY DISPERSION AND CORRELATION, in `variance.NOISE_COORDS`. For player i in week w
   with G_w games, the residual `X_w - G_w r_i` around the player's OWN season rate has
   covariance `G_w * S_i` if games are independent, with `S_i,kl = rho_kl sqrt(phi_k
   s_ik phi_l s_il)`. phi and rho are pooled over players, with the exact degrees-of-
   freedom correction for estimating r_i from the same weeks.
     CHECK: run per GAME instead of per week, the same estimator reproduces
     `constants.DISPERSION` to three decimals. It then comes out 5-25% higher per week --
     games inside a week are positively correlated -- and that gap is the measurement.
     REPLICATION: the prior season is fitted too and the largest correlation gap printed.

2. REPLACEABLE ABSENCE SHARE. Walk each regular's team schedule; every team game he did
   not play is a missed game, grouped into consecutive spells. A spell's first
   `IR_REACTION_LAG_GAMES` games are zeros (nobody knows yet that it is long); the rest
   are replaceable. Averaged over both seasons.

3. CARRY-FORWARD ERROR. Fit each stat's next-season per-game rate on this season's
   (prior -> fit season, regulars only), take the residual covariance, and subtract the
   sampling noise of the season it is scored against (each player's per-game covariance
   over his games) -- that noise is the WEEKLY model's job, and counting it here would
   count it twice. Absolute per-game units, not relative: measured across minutes tiers,
   absolute error is roughly flat (PTS 3.7 / 4.1 / 3.0 at 24-28 / 28-32 / 32+ mpg) while
   relative error halves for stars, so one matrix for everybody is honest in these units.

4. PROJECTION SKILL. If Hashtag is an efficient forecaster, its error is orthogonal to
   everything it knows -- including the carry-forward -- so

       Var(truth - carry-forward) = Var(Hashtag error) + Var(Hashtag - carry-forward)

   The left side is (3); the right's second term is measured by putting this season's
   carry-forward next to Hashtag's forecast for next season. The ratio is Hashtag's share
   of the carry-forward error. EFFICIENCY IS AN ASSUMPTION AND IT IS GENEROUS: any noise
   in Hashtag's departures from the carry-forward is credited to it as skill, so this is
   the OPTIMISTIC end of its error, and the model's uncertainty is if anything too small.

5. IN-SEASON DRIFT, for the live projections (`projections/live.py`). Their update
   assumes a player's true rate is fixed all season, which makes its posterior error
   shrink like 1/n. It does not: roles and health move. Replay the update on the fit
   season -- carry-forward prior, Omega = (3), first n games observed -- and compare its
   error against the rest of the season with what the posterior predicts (its own
   covariance plus the rest-average's sampling noise). The gap is the error that does
   NOT shrink with games. It is stable across checkpoints (PTS 2.1-2.6 from 10 to 30
   games, 1.4 at 5), so one matrix, averaged over DRIFT_CHECKPOINTS, is the fit.

6. UNPROJECTED PLAYERS, for the live projections' players the saved page does not list
   (`live.unprojected_players`). Such a player has no projection to update, so his prior
   is the POPULATION he comes from: players a projection knows little about -- no
   regular role the season before (`unprojected_ids`) -- who then held a role for
   `MIN_GAMES_REGULAR` games. The prior mean is their average per-game line; its error
   is the spread of their true rates around it, measured like (3): residual covariance
   less each season's sampling noise. NOT the carry-forward error: that is the error of
   projecting a man from HIS OWN last season, and blocks are stable enough year to year
   that it allows 0.17 a game, where an unknown centre and an unknown guard differ by
   more than one. `check_unprojected.py` backtests it out of sample.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np  # noqa: E402

from backend.fbb.constants import DISPERSION, IR_REACTION_LAG_GAMES  # noqa: E402
from backend.fbb.model.variance import (  # noqa: E402
    COVARIANCE_FIT_PATH, NOISE_COORDS, RAW_STATS, CovarianceFit, per_game_covariance,
)
from backend.fbb.sim.gamelogs import CATEGORY_COLUMNS, GameRows, load_game_rows  # noqa: E402

#: Games a player needs in a season to contribute a dispersion residual. Matches the
#: cut-off DISPERSION was fitted at.
MIN_GAMES_NOISE = 15

#: "Regulars": the population the absence and projection fits are measured on. A 20x7
#: league rosters 140 players, and these cuts select ~170-200 per season -- the tier that
#: actually sits in lineups, rather than end-of-bench players whose absences are DNPs.
MIN_GAMES_REGULAR = 20
MIN_MPG_REGULAR = 24.0
MIN_GAMES_CARRY = 30

#: Smallest eigenvalue the pooled correlation is allowed. See where it is applied.
CORRELATION_EIGEN_FLOOR = 1e-3

#: Games observed at each replay of the live update in the drift fit (section 5). Three
#: is left out: that few games put more of the gap down to which three they were.
DRIFT_CHECKPOINTS = (5, 10, 15, 20, 30)

#: A player needs this many games in the fit season to be replayed: the last checkpoint
#: plus enough games left to average against.
MIN_GAMES_DRIFT = 40

#: Section 6: under this many minutes a game the season before, a player counts as one a
#: projection knows little about. STRUCTURAL, from where the source runs out: the
#: 2026-27 Hashtag page's rows 350-400 average 11.0 mpg and its last 50 average 6.4, so a
#: man who played under 12 is one it lists at the very bottom or drops.
UNPROJECTED_MAX_PRIOR_MPG = 12.0

assert tuple(CATEGORY_COLUMNS) == RAW_STATS, "game-log columns must match RAW_STATS"
COL = {stat: i for i, stat in enumerate(RAW_STATS)}


def by_player(rows: GameRows) -> dict[int, np.ndarray]:
    """person_id -> row indices, date-sorted."""
    out: dict[int, list[int]] = defaultdict(list)
    for k, pid in enumerate(rows.person_id):
        out[int(pid)].append(k)
    return {pid: np.array(sorted(ks, key=lambda k: rows.date[k])) for pid, ks in out.items()}


def iso_week(yyyymmdd: int) -> int:
    d = date(yyyymmdd // 10000, yyyymmdd // 100 % 100, yyyymmdd % 100).isocalendar()
    return d[0] * 100 + d[1]


# -- 1. weekly dispersion and correlation --------------------------------------

def _player_residuals(X: np.ndarray, G: np.ndarray):
    """Residuals in NOISE_COORDS, their scales, and the dof correction per coordinate.

    `X` is (weeks, 12) raw totals and `G` (weeks,) games. Counting coordinates use
    `X - G r`; makes-luck uses `fgm - p fga`, whose variance is proportional to ATTEMPTS
    rather than games, so its dof correction is weighted by attempts.
    """
    r = X.sum(0) / G.sum()
    resid = np.zeros((len(G), len(NOISE_COORDS)))
    scale = np.zeros(len(NOISE_COORDS))
    dof = np.zeros(len(NOISE_COORDS))
    g_dof = G.sum() - (G**2).sum() / G.sum()
    for k, coord in enumerate(NOISE_COORDS):
        if coord in ("fgm_luck", "ftm_luck"):
            makes, attempts = ("fgm", "fga") if coord == "fgm_luck" else ("ftm", "fta")
            A = X[:, COL[attempts]]
            pct = X[:, COL[makes]].sum() / A.sum()
            resid[:, k] = X[:, COL[makes]] - pct * A
            scale[k] = r[COL[attempts]] * pct * (1 - pct)
            # Expressed in games so it divides the same per-game scale as the rest.
            dof[k] = (A.sum() - (A**2).sum() / A.sum()) / A.sum() * G.sum()
        else:
            resid[:, k] = X[:, COL[coord]] - G * r[COL[coord]]
            scale[k] = r[COL[coord]]
            dof[k] = g_dof
    return resid, scale, dof


def fit_weekly_noise(rows: GameRows) -> tuple[np.ndarray, np.ndarray, int]:
    """(phi, rho, players) over NOISE_COORDS, from one season's weeks."""
    weeks = np.array([iso_week(int(d)) for d in rows.date])
    samples = []
    for ks in by_player(rows).values():
        if len(ks) < MIN_GAMES_NOISE:
            continue
        keys, inverse = np.unique(weeks[ks], return_inverse=True)
        if len(keys) < 5:
            continue
        X = np.zeros((len(keys), len(RAW_STATS)))
        np.add.at(X, inverse, rows.stats[ks])
        G = np.bincount(inverse).astype(float)
        totals = X.sum(0)
        if totals[COL["fga"]] <= 0 or totals[COL["fta"]] <= 0:
            continue
        samples.append(_player_residuals(X, G))

    k = len(NOISE_COORDS)
    phi = np.array([
        sum((res[:, j] ** 2).sum() for res, _, _ in samples)
        / sum(sc[j] * dof[j] for _, sc, dof in samples)
        for j in range(k)
    ])
    rho = np.eye(k)
    for i in range(k):
        for j in range(i + 1, k):
            num = sum((res[:, i] * res[:, j]).sum() for res, _, _ in samples)
            den = sum(
                np.sqrt(phi[i] * sc[i] * phi[j] * sc[j]) * np.sqrt(dof[i] * dof[j])
                for _, sc, dof in samples
            )
            rho[i, j] = rho[j, i] = num / den
    return phi, rho, len(samples)


def game_level_dispersion(rows: GameRows) -> dict[str, float]:
    """The METHOD CHECK: DISPERSION's own estimator, per game, on the same rows."""
    num: dict[str, float] = defaultdict(float)
    den: dict[str, float] = defaultdict(float)
    for ks in by_player(rows).values():
        if len(ks) < MIN_GAMES_NOISE:
            continue
        X = rows.stats[ks]
        rate = X.mean(0)
        for stat in DISPERSION:
            if stat not in COL or rate[COL[stat]] <= 0:
                continue
            num[stat] += ((X[:, COL[stat]] - rate[COL[stat]]) ** 2).sum()
            den[stat] += rate[COL[stat]] * (len(ks) - 1)
    return {stat: num[stat] / den[stat] for stat in num}


# -- 2. replaceable absence share ----------------------------------------------

def absence_spells(rows: GameRows) -> np.ndarray:
    """Lengths of every run of consecutive team games a regular did not play.

    A player is walked along the schedule of whichever team he was on: his first team
    from the start of the season, his last to the end, and each stint between his first
    and last game for it. Season-opening injuries and end-of-season shutdowns are
    therefore counted -- both are real absences a fantasy roster has to cover.
    """
    schedule: dict[int, list[tuple[int, int]]] = defaultdict(list)
    seen = set()
    for t, g, d in zip(rows.team_id, rows.game_id, rows.date):
        if (t, g) not in seen:
            seen.add((t, g))
            schedule[int(t)].append((int(d), int(g)))
    for t in schedule:
        schedule[t].sort()

    spells: list[int] = []
    for ks in by_player(rows).values():
        if len(ks) < MIN_GAMES_REGULAR or rows.minutes[ks].mean() < MIN_MPG_REGULAR:
            continue
        mine = {int(rows.game_id[k]) for k in ks}
        stints: list[list[int]] = []
        for k in ks:
            team, day = int(rows.team_id[k]), int(rows.date[k])
            if stints and stints[-1][0] == team:
                stints[-1][2] = day
            else:
                stints.append([team, day, day])
        stints[0][1], stints[-1][2] = 0, 99_999_999

        run = 0
        for team, start, end in stints:
            for day, game in schedule[team]:
                if not start <= day <= end:
                    continue
                if game in mine:
                    if run:
                        spells.append(run)
                    run = 0
                else:
                    run += 1
        if run:
            spells.append(run)
    return np.array(spells)


def replaceable_share(spells: np.ndarray, lag: int) -> float:
    return float(np.maximum(spells - lag, 0).sum() / spells.sum())


# -- 3 and 4. projection error -------------------------------------------------

def season_lines(rows: GameRows) -> dict[int, tuple[int, np.ndarray, np.ndarray, float]]:
    """person_id -> (games, per-game rates, sampling covariance of those rates, mpg)."""
    out = {}
    for pid, ks in by_player(rows).items():
        if len(ks) < 2:
            continue
        X = rows.stats[ks]
        out[pid] = (len(ks), X.mean(0), np.cov(X.T) / len(ks), float(rows.minutes[ks].mean()))
    return out


def carry_forward_ids(prior: dict, fit: dict) -> list[int]:
    """The players the carry-forward error is measured on: regulars in both seasons."""
    return [
        p for p in prior if p in fit
        and prior[p][0] >= MIN_GAMES_CARRY and fit[p][0] >= MIN_GAMES_CARRY
        and prior[p][3] >= MIN_MPG_REGULAR
    ]


def reference_fta(prior: dict, fit: dict) -> float:
    """RMS free throws attempted per game across the carry-forward population, in the fit
    season. The error's makes component is in absolute FTM; this is the volume at which it
    means a percentage error (`projections/live.py`). RMS, not mean, because the pooled
    makes error averages attempts-squared times the percentage error."""
    fta = np.array([fit[p][1][COL["fta"]] for p in carry_forward_ids(prior, fit)])
    return float(np.sqrt((fta ** 2).mean()))


def carry_forward(prior: dict, fit: dict):
    """Per-stat regression of fit-season rates on prior-season rates, and its error."""
    ids = carry_forward_ids(prior, fit)
    X = np.array([prior[p][1] for p in ids])
    Y = np.array([fit[p][1] for p in ids])
    coef = [np.polyfit(X[:, j], Y[:, j], 1) for j in range(len(RAW_STATS))]
    pred = np.column_stack([np.polyval(coef[j], X[:, j]) for j in range(len(RAW_STATS))])
    sampling = np.mean([fit[p][2] for p in ids], axis=0)
    error = np.cov((Y - pred).T) - sampling
    return coef, error, len(ids)


def projection_skill(fit: dict, coef, error: np.ndarray) -> tuple[float, int]:
    """Hashtag's share of the carry-forward error, under the efficiency assumption."""
    from backend.fbb.pricing.board import static_board

    projected = {p.person_id: p for p in static_board().pool.players}
    ids = [
        p for p in fit if p in projected
        and fit[p][0] >= MIN_GAMES_CARRY and fit[p][3] >= MIN_MPG_REGULAR
    ]
    cf = np.array([
        [np.polyval(coef[j], fit[p][1][j]) for j in range(len(RAW_STATS))] for p in ids
    ])
    hashtag = np.array([[getattr(projected[p], s) for s in RAW_STATS] for p in ids])
    departure = np.cov((hashtag - cf).T)
    return 1.0 - np.trace(departure) / np.trace(error), len(ids)


def fit_drift(prior: dict, rows: GameRows, coef, fit: CovarianceFit) -> tuple[np.ndarray, int]:
    """Section 5: the error the live update's posterior leaves out, averaged over
    DRIFT_CHECKPOINTS. `fit` must carry the carry-forward error at skill 1.0, because the
    replay's prior IS the carry-forward."""
    from backend.fbb.projections.live import posterior

    games_of = by_player(rows)
    ids = [
        p for p in games_of
        if p in prior and prior[p][0] >= MIN_GAMES_CARRY and prior[p][3] >= MIN_MPG_REGULAR
        and len(games_of[p]) >= MIN_GAMES_DRIFT
    ]
    start = np.array([
        [np.polyval(coef[j], prior[p][1][j]) for j in range(len(RAW_STATS))] for p in ids
    ])
    gaps = []
    for n in DRIFT_CHECKPOINTS:
        so_far = np.array([rows.stats[games_of[p][:n]].mean(0) for p in ids])
        rest = np.array([rows.stats[games_of[p][n:]].mean(0) for p in ids])
        post, omega_post, _ = posterior(start, so_far, np.full(len(ids), float(n)), fit)
        left = np.array([len(games_of[p]) - n for p in ids], dtype=float)
        noise = per_game_covariance(start, fit) / left[:, None, None]
        miss = post - rest
        gaps.append(miss.T @ miss / len(ids) - (omega_post + noise).mean(0))
    drift = np.mean(gaps, axis=0)
    w, V = np.linalg.eigh((drift + drift.T) / 2)
    return (V * np.clip(w, 0.0, None)) @ V.T, len(ids)


def unprojected_ids(prior: dict, fit: dict, min_games: int = MIN_GAMES_REGULAR) -> list[int]:
    """Section 6's population: no regular role the season before -- absent, under
    `MIN_GAMES_CARRY` games, or under `UNPROJECTED_MAX_PRIOR_MPG` -- and at least
    `min_games` games in the fit season."""
    def known(p):
        return (p in prior and prior[p][0] >= MIN_GAMES_CARRY
                and prior[p][3] >= UNPROJECTED_MAX_PRIOR_MPG)

    return [p for p in fit if fit[p][0] >= min_games and not known(p)]


def fit_unprojected(prior: dict, fit: dict) -> dict:
    """Section 6: the prior for a player with no projection, and its error."""
    ids = unprojected_ids(prior, fit)
    means = np.array([fit[p][1] for p in ids])
    center = means.mean(axis=0)
    resid = means - center
    error = resid.T @ resid / len(ids) - np.mean([fit[p][2] for p in ids], axis=0)
    w, V = np.linalg.eigh((error + error.T) / 2)
    error = (V * np.clip(w, 0.0, None)) @ V.T
    fta = means[:, COL["fta"]]
    return {
        "mean": center,
        "error": error,
        "mpg": float(np.mean([fit[p][3] for p in ids])),
        # Games played, as Hashtag's GP column is: a season total.
        "gp": int(np.median([fit[p][0] for p in ids])),
        # As `reference_fta`, for this population's volume.
        "reference_fta": float(np.sqrt((fta ** 2).mean())),
        "players": len(ids),
    }


def unprojected_payload(unprojected: dict) -> dict:
    return {
        "mean": [round(float(v), 4) for v in unprojected["mean"]],
        "error": [[round(float(v), 5) for v in row] for row in unprojected["error"]],
        "mpg": round(unprojected["mpg"], 2),
        "gp": unprojected["gp"],
        "reference_fta": round(unprojected["reference_fta"], 3),
        "players": unprojected["players"],
    }


def write_unprojected_only(args) -> int:
    """`--only unprojected`: fit section 6 and merge it into the existing file, leaving
    every other number as it was. Section 4 reads whatever projections page is saved now,
    so a full rebuild would also move `projection_skill` with the page (0.6785 -> 0.6784
    on 2026-11-18) -- a refit nobody asked for, of a constant everything is priced off."""
    path = Path(args.out)
    out = json.loads(path.read_text(encoding="utf-8"))
    if (out["fit_season"], out["prior_season"]) != (args.fit, args.prior):
        print(f"   !! {path} was fitted on {out['fit_season']} / {out['prior_season']}; "
              f"refusing to merge a section fitted on {args.fit} / {args.prior}")
        return 1
    prior = season_lines(load_game_rows(args.prior))
    fit = season_lines(load_game_rows(args.fit))
    print("6. unprojected players")
    unprojected = fit_unprojected(prior, fit)
    print(f"   {unprojected['players']} players, {unprojected['mpg']:.1f} mpg, "
          f"median {unprojected['gp']} games")
    out["unprojected"] = unprojected_payload(unprojected)
    out["samples"]["unprojected_players"] = unprojected["players"]
    path.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"merged into {path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fit", default="2025-26", help="season the fit is measured on")
    ap.add_argument("--prior", default="2024-25", help="season before it")
    ap.add_argument("--out", default=str(COVARIANCE_FIT_PATH))
    ap.add_argument("--only", choices=("unprojected",),
                    help="fit one section and merge it into the existing --out file")
    args = ap.parse_args()
    if args.only == "unprojected":
        return write_unprojected_only(args)

    fit_rows, prior_rows = load_game_rows(args.fit), load_game_rows(args.prior)

    print("1. weekly noise")
    phi, rho, n_noise = fit_weekly_noise(fit_rows)
    phi_prior, rho_prior, _ = fit_weekly_noise(prior_rows)
    check = game_level_dispersion(fit_rows)
    for stat in DISPERSION:
        if stat in check:
            j = NOISE_COORDS.index(stat)
            print(f"   {stat:5s} game-level {check[stat]:.3f} (DISPERSION {DISPERSION[stat]:.3f})"
                  f"   weekly {phi[j]:.3f}  ratio {phi[j] / check[stat]:.2f}")
    for coord in ("fga", "fgm_luck", "fta", "ftm_luck"):
        print(f"   {coord:8s} weekly {phi[NOISE_COORDS.index(coord)]:.3f}")
    worst_check = max(abs(check[s] - DISPERSION[s]) for s in check)
    rho_gap = float(np.abs(rho - rho_prior).max())
    print(f"   method check: max |game-level - DISPERSION| = {worst_check:.4f}")
    print(f"   replication:  max |rho {args.fit} - rho {args.prior}| = {rho_gap:.3f}")
    if worst_check > 0.01:
        print("   !! the estimator does not reproduce DISPERSION; refusing to write")
        return 1

    print("2. absences")
    shares = {}
    for season, rows in ((args.fit, fit_rows), (args.prior, prior_rows)):
        spells = absence_spells(rows)
        shares[season] = replaceable_share(spells, IR_REACTION_LAG_GAMES)
        print(f"   {season}: {len(spells)} spells, {spells.sum()} missed games, "
              f"replaceable at lag {IR_REACTION_LAG_GAMES}: {shares[season]:.3f}")
    share = float(np.mean(list(shares.values())))

    print("3. carry-forward error")
    fit_lines, prior_lines = season_lines(fit_rows), season_lines(prior_rows)
    coef, error, n_carry = carry_forward(prior_lines, fit_lines)
    print("   per-game sd: " + " ".join(
        f"{s} {np.sqrt(max(error[j, j], 0)):.2f}" for j, s in enumerate(RAW_STATS)))

    print("4. projection skill")
    skill, n_skill = projection_skill(fit_lines, coef, error)
    print(f"   Hashtag keeps {skill:.3f} of the carry-forward error variance "
          f"({n_skill} players)")

    # A covariance estimated as a difference (residual minus sampling noise) can lose
    # positive-definiteness in its smallest directions. Clip those eigenvalues at zero:
    # the fit is a variance and must stay one.
    w, V = np.linalg.eigh((error + error.T) / 2)
    error = (V * np.clip(w, 0.0, None)) @ V.T

    # The pooled correlation needs the same treatment, for a structural reason: points are
    # an exact linear combination of the shooting stats (2 fgm + fg3m + ftm), so the twelve
    # coordinates are collinear and pairwise correlations pooled across players need not
    # form a valid matrix -- this one came out with an eigenvalue of -0.002. Project to the
    # nearest one: clip the eigenvalues, then restore the unit diagonal. It moves no
    # correlation by more than the printed amount. The floor is well above zero so that
    # writing the matrix to JSON cannot round it back below.
    w, V = np.linalg.eigh(rho)
    if w.min() < CORRELATION_EIGEN_FLOOR:
        fixed = (V * np.clip(w, CORRELATION_EIGEN_FLOOR, None)) @ V.T
        d = np.sqrt(np.diag(fixed))
        fixed = fixed / np.outer(d, d)
        print(f"   correlation projected to valid: min eigenvalue {w.min():.4f}, "
              f"largest change {np.abs(fixed - rho).max():.4f}")
        rho = fixed

    print("5. in-season drift")
    replay = CovarianceFit(
        dispersion=phi, correlation=rho, carry_forward_error=error,
        projection_skill=1.0, replaceable_share=share, drift_error=np.zeros_like(error),
    )
    drift, n_drift = fit_drift(prior_lines, fit_rows, coef, replay)
    print("   per-game sd: " + " ".join(
        f"{s} {np.sqrt(drift[j, j]):.2f}" for j, s in enumerate(RAW_STATS)))

    print("6. unprojected players")
    unprojected = fit_unprojected(prior_lines, fit_lines)
    print(f"   {unprojected['players']} players, {unprojected['mpg']:.1f} mpg, "
          f"median {unprojected['gp']} games")
    print("   mean: " + " ".join(
        f"{s} {unprojected['mean'][j]:.2f}" for j, s in enumerate(RAW_STATS)))
    print("   sd:   " + " ".join(
        f"{s} {np.sqrt(unprojected['error'][j, j]):.2f}" for j, s in enumerate(RAW_STATS)))

    out = {
        "generated": date.today().isoformat(),
        "fit_season": args.fit,
        "prior_season": args.prior,
        "noise_coords": list(NOISE_COORDS),
        "raw_stats": list(RAW_STATS),
        "weekly_dispersion": {c: round(float(v), 4) for c, v in zip(NOISE_COORDS, phi)},
        "weekly_correlation": [[round(float(v), 6) for v in row] for row in rho],
        "replication": {
            "prior_weekly_dispersion": {
                c: round(float(v), 4) for c, v in zip(NOISE_COORDS, phi_prior)
            },
            "max_correlation_gap": round(rho_gap, 4),
            "game_level_dispersion": {s: round(v, 4) for s, v in check.items()},
        },
        "replaceable_absence_share": round(share, 4),
        "replaceable_by_season": {s: round(v, 4) for s, v in shares.items()},
        "ir_reaction_lag_games": IR_REACTION_LAG_GAMES,
        "carry_forward_error": [[round(float(v), 5) for v in row] for row in error],
        "projection_skill": round(float(skill), 4),
        "reference_fta": round(reference_fta(prior_lines, fit_lines), 3),
        "drift_error": [[round(float(v), 5) for v in row] for row in drift],
        "unprojected": unprojected_payload(unprojected),
        "samples": {"noise_players": n_noise, "carry_forward_players": n_carry,
                    "skill_players": n_skill, "drift_players": n_drift,
                    "unprojected_players": unprojected["players"]},
    }
    Path(args.out).write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
