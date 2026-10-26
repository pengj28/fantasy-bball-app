"""Live projections: the preseason projection, updated with this season's box scores.

SEASON HELPER ONLY. The draft helper prices the auction off the projections exactly as
saved; this module runs only when `pool.py` sees the season workspace activated (see
`live_enabled`). The frozen pre-draft board is a separate snapshot and never moves.

THE UPDATE IS A NORMAL-NORMAL POSTERIOR, AND EVERY NUMBER IN IT IS ALREADY FITTED. The
live layer already says how wrong a projection is and how noisy a game is:

    prior   true per-game rate  r ~ N(h, Omega)       h = Hashtag's line,
                                                      Omega = projection_error (phase 14)
    data    mean of n games     x ~ N(r, S / n)       S = per_game_covariance at h

so the best estimate of `r` after n games is the textbook posterior

    K          = Omega (Omega + S/n)^-1
    r_post     = h + K (x - h)
    Omega_post = Omega - K Omega

Nothing here is a new knob: there is no "trust recent games this much" constant. A
player's weight on his own games falls out of how uncertain his projection was against
how noisy his stats are. Blocks and steals (noisy, rarely mis-projected) move slowly;
attempts and points (role-driven, often mis-projected) move faster. The update is
MULTIVARIATE: Omega's correlations let a jump in FGA move PTS, and a role change move
attempts, assists and turnovers together, the way phase 14 measured they do.

ITS ERROR GOES BACK INTO THE LIVE LAYER, PLUS THE DRIFT THE POSTERIOR CANNOT SEE. A
projection five weeks into the season is better than a preseason one, so its error term
shrinks; leaving the preseason Omega in place would hold every win probability too close
to 50% all season. But Omega_post shrinks like 1/n because the update assumes a fixed true
rate, and the backtest (`check_live_update.py`) measured it too small by a stable amount:
the real rate drifts. That gap is FITTED (`drift_error`, section 5 of
`build_covariance_fit.py`) and added back, so what a player carries is

    Omega_live = Omega_post + lambda * D,    lambda = min(1, tr(Omega - Omega_post) / tr(D))

The ramp keeps it continuous with the preseason: no player is ever handed MORE
uncertainty than he had before he played. For a 24+ mpg regular lambda is a median 0.57
after one game, 1.0 after three, and 1.0 for everyone by six. Each
updated player carries this in `PlayerProjection.projection_error`, and
`variance.projection_errors` reads it everywhere Omega is used.

WHAT IT ASSUMES, stated rather than buried:
  * A player's true rate is fixed within the season. A trade or a role change is pooled
    with the games before it, so the update reacts at the speed of the evidence rather
    than of the news. `check_live_update.py` backtests the update on 2025-26 with the
    drift included.
  * S is evaluated at the PRIOR rate, so the weight cannot feed back on the data.
  * Availability (gp) is NOT updated. Hashtag's GP is a durability forecast, and missed
    games come in spells, so a first-week absence says little about March. Injuries
    still reach the model through the IR flag and a Hashtag re-save.
"""
from __future__ import annotations

import os
from dataclasses import replace
from datetime import date, datetime, time
from pathlib import Path
from typing import Sequence

import numpy as np

from .. import workspace
from ..model.variance import (
    RAW_STATS, CovarianceFit, load_covariance_fit, per_game_covariance,
)
from .schema import PlayerProjection

_COL = {stat: i for i, stat in enumerate(RAW_STATS)}



def current_season(today: date | None = None) -> str:
    """The NBA season in the stats API's form, e.g. "2026-27". A season starts in October;
    August is the cut so the summer reads as the season coming up."""
    today = today or date.today()
    start = today.year if today.month >= 8 else today.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def logs_path() -> Path:
    """The current season's game-log cache. `FBB_LIVE_LOGS_PATH` overrides it, which is
    how the test suite keeps the live layer off real data."""
    override = os.environ.get("FBB_LIVE_LOGS_PATH")
    if override:
        return Path(override)
    from ..sim.gamelogs import cache_path
    return cache_path(current_season())


def live_enabled() -> bool:
    """Only an app that activated the SEASON store. The fallback in `workspace.active()`
    (scripts that never activate a store) does not count: the covariance fit, the harness
    and `check_import.py` all measure the projections as saved, and must keep doing so."""
    return workspace.activated() == workspace.SEASON


def posterior(
    prior: np.ndarray, sample_mean: np.ndarray, games: np.ndarray,
    fit: CovarianceFit | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The update for `n` players at once. Returns `(rates, omega_post, gain)`.

    `prior` and `sample_mean` are `(n, 12)` per-game rates over RAW_STATS; `games` is
    `(n,)`. A player with no games keeps his prior and the preseason Omega. `gain` is the
    `(n, 12, 12)` matrix K, returned so a caller can see how far each stat moved.
    """
    fit = fit or load_covariance_fit()
    prior = np.asarray(prior, dtype=float)
    sample_mean = np.asarray(sample_mean, dtype=float)
    games = np.asarray(games, dtype=float)
    n, k = prior.shape
    omega = np.broadcast_to(fit.projection_error, (n, k, k))

    observed = games > 0
    noise = per_game_covariance(prior, fit) / np.where(observed, games, 1.0)[:, None, None]
    # K = Omega A^-1 with A = Omega + S/n. Both are symmetric, so K^T = A^-1 Omega,
    # which `solve` gives directly without forming an inverse.
    gain = np.linalg.solve(omega + noise, omega).transpose(0, 2, 1)
    gain[~observed] = 0.0

    rates = prior + np.einsum("nij,nj->ni", gain, sample_mean - prior)
    omega_post = omega - gain @ omega
    omega_post = 0.5 * (omega_post + omega_post.transpose(0, 2, 1))
    return _feasible(rates), omega_post, gain


def live_error(omega_post: np.ndarray, fit: CovarianceFit) -> np.ndarray:
    """`(n, 12, 12)`: the posterior error plus the fitted in-season drift, ramped in so it
    never exceeds what the player had preseason. See the module docstring."""
    drift = fit.drift_error
    learned = np.trace(fit.projection_error) - np.trace(omega_post, axis1=1, axis2=2)
    total = np.trace(drift)
    ramp = np.clip(learned / total, 0.0, 1.0) if total > 0 else np.zeros(len(omega_post))
    return omega_post + ramp[:, None, None] * drift[None]


def _feasible(rates: np.ndarray) -> np.ndarray:
    """No negative rates, no more makes than attempts, no more threes than makes. The
    posterior respects these in expectation but a linear update can graze past them for a
    player near zero, and the sampler builds box scores from these exact numbers."""
    out = np.clip(rates, 0.0, None)
    fgm, fga, ftm, fta, fg3m = (_COL[s] for s in ("fgm", "fga", "ftm", "fta", "fg3m"))
    out[:, fgm] = np.minimum(out[:, fgm], out[:, fga])
    out[:, ftm] = np.minimum(out[:, ftm], out[:, fta])
    out[:, fg3m] = np.minimum(out[:, fg3m], out[:, fgm])
    return out


def apply_live(
    players: Sequence[PlayerProjection], rows, fit: CovarianceFit | None = None,
) -> list[PlayerProjection]:
    """Every player with games this season, updated; everyone else unchanged.

    `rows` is a `sim.gamelogs.GameRows` for the current season. Players join on NBA
    person id, which both the projections and the stats API use.
    """
    fit = fit or load_covariance_fit()
    order = np.argsort(rows.person_id, kind="stable")
    ids = rows.person_id[order]
    starts = np.searchsorted(ids, [p.person_id for p in players], side="left")
    ends = np.searchsorted(ids, [p.person_id for p in players], side="right")

    played = [i for i, (a, b) in enumerate(zip(starts, ends)) if b > a]
    if not played:
        return list(players)

    prior = np.array([[getattr(players[i], s) for s in RAW_STATS] for i in played])
    games = np.array([ends[i] - starts[i] for i in played], dtype=float)
    blocks = [order[starts[i]:ends[i]] for i in played]
    sample = np.array([rows.stats[b].mean(axis=0) for b in blocks])
    rates, omega_post, gain = posterior(prior, sample, games, fit)
    omega_live = live_error(omega_post, fit)

    out = list(players)
    fga = _COL["fga"]
    for j, i in enumerate(played):
        p = players[i]
        block = blocks[j]
        latest = block[np.argmax(rows.date[block])]
        # Minutes are not one of the twelve stats the fit covers. They move with the gain
        # the fit gives ATTEMPTS, the box-score stat that tracks minutes most closely.
        # Display and the (inert) foul model read mpg; nothing is priced off it.
        mpg = p.mpg + gain[j, fga, fga] * (float(rows.minutes[block].mean()) - p.mpg)
        out[i] = replace(
            p,
            **{s: float(rates[j, c]) for c, s in enumerate(RAW_STATS)},
            mpg=mpg,
            team=_team_now(p.team, int(rows.team_id[latest])),
            projection_error=tuple(float(v) for v in omega_live[j].ravel()),
            live_games=int(games[j]),
        )
    return out


def _team_now(projected: str | None, team_id: int) -> str | None:
    """The team he last played for, in the NBA's tricode, but only when it differs from
    the projection's. A traded player's schedule has to follow him; everyone else keeps
    the source's spelling, so the board does not mix two tricode styles for no reason."""
    from nba_api.stats.static import teams

    from ..sim.schedule import TRICODE_ALIASES

    found = teams.find_team_name_by_id(team_id)
    if not found:
        return projected
    now = found["abbreviation"]
    if projected and TRICODE_ALIASES.get(projected, projected) == now:
        return projected
    return now


def load_rows():
    """The current season's game rows, or None if there is no cache yet."""
    from ..sim.gamelogs import GameLogsUnavailable, load_game_rows

    path = logs_path()
    if not path.exists():
        return None
    try:
        return load_game_rows(current_season(), path=path)
    except GameLogsUnavailable:
        return None


def refresh_boundary(now: datetime | None = None) -> datetime:
    """The latest 8 AM at or before `now`. Logs fetched before it are stale.

    THE 8 AM RULE (`espn.matchups.cutoff`), shared with the Matchup sim and the Waivers
    tab's games-left column: by 8 AM ET every game of the night before is final and ESPN
    has rolled its day over, so the stats and "games left this week" turn over together,
    once a day, and agree with each other all day.
    """
    from ..espn.matchups import REFRESH_HOUR, cutoff

    return datetime.combine(cutoff(now), time(REFRESH_HOUR))


def refresh(now: datetime | None = None) -> bool:
    """Fetch the season's game logs if the cache is missing or predates the latest 8 AM.
    NETWORK CALL. Returns whether it fetched. Raises on a failed fetch: the old cache stays
    in place, so a failure costs freshness and nothing else, and the next check retries."""
    from ..sim.gamelogs import fetch_game_logs

    path = logs_path()
    if path.exists() and datetime.fromtimestamp(path.stat().st_mtime) >= refresh_boundary(now):
        return False
    fetch_game_logs(current_season(), path=path)
    return True
