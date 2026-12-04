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
uncertainty than he had before he played. For a 24+ mpg regular lambda is a median 0.68
after one game, 1.0 after two, and 1.0 for everyone by four. Each
updated player carries this in `PlayerProjection.projection_error`, and
`variance.projection_errors` reads it everywhere Omega is used.

WHAT IT ASSUMES, stated rather than buried:
  * A player's true rate is fixed between trades. A TRADE restarts the update from the
    posterior at the trade date with the preseason uncertainty (`apply_live`). A role
    change on the same team is pooled with the games before it, so the update reacts at
    the speed of the evidence rather than of the news. `check_live_update.py` backtests
    both on 2025-26 with the drift included.
  * S is evaluated at the PRIOR rate, so the weight cannot feed back on the data.
  * FT% is the one stat NOT taken from the linear update: free throws made are
    re-derived from a rate update of the percentage (`_free_throw_rate`), because the
    linear one cannot hold a low-volume shooter's percentage still.
  * Availability (gp) is NOT updated. Hashtag's GP is a durability forecast, and missed
    games come in spells, so a first-week absence says little about March. Injuries
    still reach the model through the IR flag and a Hashtag re-save.

A PLAYER THE PAGE DOES NOT LIST IS ADDED, NOT DROPPED (`unprojected_players`). Hashtag's
full list stops at ~430 players, so a man it gave no role -- a summer camp cut who signed
in October, a two-way rookie -- has games in the logs and no projection to update, and
used to fall out of the pool: on a roster he was valued as a waiver stand-in, and on the
wire he did not exist. Mo Bamba, 20 mpg and 1.7 blocks through 11 games, was the case
that showed it. Such a player now starts from a fitted POPULATION prior (section 6 of
`build_covariance_fit.py`) and is updated by the same posterior as everyone else, with
that population's own, much wider, error in Omega's place.
"""
from __future__ import annotations

import os
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Sequence

import numpy as np

from .. import workspace
from ..model.variance import (
    NOISE_COORDS, RAW_STATS, CovarianceFit, load_covariance_fit, per_game_covariance,
)
from .schema import PlayerProjection

_COL = {stat: i for i, stat in enumerate(RAW_STATS)}

#: The eleven stats the posterior updates: RAW_STATS less PTS (see `posterior`).
_UPDATED = [i for i, stat in enumerate(RAW_STATS) if stat != "pts"]

#: (12, 11) linear map from the eleven back to RAW_STATS: each stat is itself, and PTS
#: is 2 FGM + 3PM + FTM. `_DERIVE_SELECT` (11, 12) picks the eleven out of twelve.
_DERIVE = np.zeros((len(RAW_STATS), len(_UPDATED)))
_DERIVE[_UPDATED, range(len(_UPDATED))] = 1.0
for _stat, _weight in (("fgm", 2.0), ("fg3m", 1.0), ("ftm", 1.0)):
    _DERIVE[_COL["pts"], _UPDATED.index(_COL[_stat])] = _weight
_DERIVE_SELECT = np.eye(len(RAW_STATS))[_UPDATED]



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
    `(n, 12, 12)` matrix taking `sample_mean - prior` to the move in `rates`, returned so
    a caller can see how far each stat moved.

    POINTS ARE NOT UPDATED, THEY ARE DERIVED. In every box score PTS = 2 FGM + 3PM + FTM
    exactly, so the twelve stats are collinear. Omega has nearly learned that (the
    identity's own variance under it is 0.011, against 8.5 for PTS), but S has not -- PTS
    is a noise coordinate of its own, so S claims a points total carries a sliver of
    information its makes do not. Updated as a twelfth stat, (Omega + S/n) is then
    near-singular (condition number 4,517 for Jokic after two games, 139 without PTS)
    and the solve invents huge offsetting gains: two games of 8.5-for-21 RAISED his FGM
    10.5 -> 11.7 and his PTS 28.4 -> 31.9. So the update runs on the other eleven, and
    points come from the posterior makes through the identity, `rates = L r11`, with
    the covariance mapped the same way, `Omega_post = L Omega_post11 L^T`. Replayed on
    2025-26 this lowered the relative MSE at every checkpoint (0.955 -> 0.838 after one
    game, 0.804 -> 0.722 after three, 0.541 -> 0.528 after twenty).
    """
    fit = fit or load_covariance_fit()
    prior = np.asarray(prior, dtype=float)
    sample_mean = np.asarray(sample_mean, dtype=float)
    games = np.asarray(games, dtype=float)
    n = len(prior)
    omega = np.broadcast_to(fit.projection_error[np.ix_(_UPDATED, _UPDATED)],
                            (n, len(_UPDATED), len(_UPDATED)))

    observed = games > 0
    noise = per_game_covariance(prior, fit)[:, _UPDATED][:, :, _UPDATED]
    noise = noise / np.where(observed, games, 1.0)[:, None, None]
    # K = Omega A^-1 with A = Omega + S/n. Both are symmetric, so K^T = A^-1 Omega,
    # which `solve` gives directly without forming an inverse.
    gain = np.linalg.solve(omega + noise, omega).transpose(0, 2, 1)
    gain[~observed] = 0.0

    moved = prior[:, _UPDATED] + np.einsum("nij,nj->ni", gain, (sample_mean - prior)[:, _UPDATED])
    rates = np.where(observed[:, None], moved @ _DERIVE.T, prior)
    post11 = omega - gain @ omega
    omega_post = _DERIVE @ (0.5 * (post11 + post11.transpose(0, 2, 1))) @ _DERIVE.T
    omega_post[~observed] = fit.projection_error
    rates = _free_throw_rate(_feasible(rates), prior, sample_mean, games, fit)
    return rates, omega_post, _DERIVE @ gain @ _DERIVE_SELECT


def _free_throw_rate(
    rates: np.ndarray, prior: np.ndarray, sample_mean: np.ndarray, games: np.ndarray,
    fit: CovarianceFit,
) -> np.ndarray:
    """Re-derive FTM from an update of the PERCENTAGE, keeping the posterior's FTA.

    THE LINEAR UPDATE CANNOT CARRY A LOW-VOLUME SHOOTER'S FT%. Omega's makes error is in
    absolute FTM, measured on regulars shooting ~4 a game, where it means a percentage
    error of about 3 points. On a man shooting 0.5 a game the same absolute error means
    ~19 points (two seasons of logs put the real figure at ~4 at every volume), so a
    couple of games overwrite his prior. And makes and attempts move separately, so near
    zero their ratio is anything: three games without a free throw took a 74% shooter to
    0.00/0.02, and the old clip of makes to attempts printed exact 100%s.

    So the percentage is updated as a rate, beta-binomial style:

        pct = (K * prior_pct + makes so far) / (K + attempts so far)

    with K the prior's worth in attempts, phi p(1-p) / sigma^2, and sigma the percentage
    error Omega implies at the volume it was measured at (`reference_fta`). For a regular
    that IS the linear update's weight on makes luck -- the same Omega, the same phi -- so
    nothing new is assumed; what changes is that it cannot run away at low volume, and a
    percentage is always a weighted mean of two percentages, so it stays in [0, 1].

    FREE THROWS ONLY, ON MEASUREMENT. Replayed on 2025-26 it beat both the linear update
    and the bare projection on rest-of-season FT% at every minutes tier and checkpoint
    (8-16 mpg after 3 games: 0.079 against 0.181 and 0.081; worst miss 0.30 against
    0.78), and FTM and PTS came out equal or better. FG% did NOT: shot mix moves with a
    role, and the multivariate update learns that from 3PM, REB and attempts -- after 10
    games it beat the rate-only update for bench players (0.048 against 0.055). FT% is a
    pure skill, uncorrelated with role, which is why the rate update suits it alone.

    `omega_post` is left as the linear update made it: this moves the point estimate, and
    the error it hands the weekly model only matters there through FT% variance at low
    volume, where it errs wide.
    """
    if fit.reference_fta is None:
        return rates
    ftm, fta, fgm, fg3m, pts = (_COL[s] for s in ("ftm", "fta", "fgm", "fg3m", "pts"))
    omega = fit.projection_error
    p0 = np.divide(prior[:, ftm], prior[:, fta], out=np.zeros(len(prior)), where=prior[:, fta] > 0)
    luck = omega[ftm, ftm] - 2.0 * p0 * omega[ftm, fta] + p0**2 * omega[fta, fta]
    phi = fit.dispersion[NOISE_COORDS.index("ftm_luck")]
    strength = np.divide(phi * p0 * (1.0 - p0) * fit.reference_fta**2, luck,
                         out=np.zeros(len(prior)), where=luck > 0)
    made, tried = games * sample_mean[:, ftm], games * sample_mean[:, fta]
    total = strength + tried
    pct = np.divide(strength * p0 + made, total, out=p0.copy(), where=total > 0)

    out = rates.copy()
    observed = games > 0
    out[observed, ftm] = pct[observed] * out[observed, fta]
    # Points are derived from the makes (see `posterior`), so they follow the new FTM.
    out[observed, pts] = 2.0 * out[observed, fgm] + out[observed, fg3m] + out[observed, ftm]
    return out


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
    rows = align_ids(rows, players)
    # Date order within each player, so his games split cleanly into team stints.
    order = np.lexsort((rows.date, rows.person_id))
    ids = rows.person_id[order]
    starts = np.searchsorted(ids, [p.person_id for p in players], side="left")
    ends = np.searchsorted(ids, [p.person_id for p in players], side="right")

    played = [i for i, (a, b) in enumerate(zip(starts, ends)) if b > a]
    if not played:
        return list(players)

    blocks = [order[starts[i]:ends[i]] for i in played]
    stints = [team_stints(rows.team_id[b]) for b in blocks]
    rates = np.array([[getattr(players[i], s) for s in RAW_STATS] for i in played])
    mpg = np.array([players[i].mpg for i in played], dtype=float)
    omega_post = np.empty((len(played), len(RAW_STATS), len(RAW_STATS)))

    # A TRADE RESTARTS THE UPDATE. Each team stint is its own posterior: the first starts
    # from the projection, each later one from where the last ended, and every one with
    # the PRESEASON Omega -- a new team makes the old posterior's certainty stale. Pooling
    # a traded player's games instead lets months on the old team outvote his new role.
    # Replayed on every one-move trade of two seasons (19 and 24 players, 12+ mpg, 10+
    # games before and 20+ after), restarting cut the relative MSE against his rest of
    # season to 0.82 / 0.86 of pooling after 3 games on the new team, 0.86 / 0.80 after
    # 10. Restarting with the posterior's own (smaller) error got about half that gain,
    # and a larger-than-preseason Omega no more: the preseason Omega is the fit.
    for round_ in range(max(len(s) for s in stints)):
        now = [j for j, s in enumerate(stints) if len(s) > round_]
        games = np.array([len(stints[j][round_]) for j in now], dtype=float)
        picked = [blocks[j][stints[j][round_]] for j in now]
        sample = np.array([rows.stats[b].mean(axis=0) for b in picked])
        minutes = np.array([rows.minutes[b].mean() for b in picked])
        mpg[now] += _minutes_weight(rates[now], games, fit) * (minutes - mpg[now])
        rates[now], omega_post[now], _ = posterior(rates[now], sample, games, fit)
    omega_live = live_error(omega_post, fit)

    out = list(players)
    for j, i in enumerate(played):
        p = players[i]
        latest = blocks[j][-1]
        out[i] = replace(
            p,
            **{s: float(rates[j, c]) for c, s in enumerate(RAW_STATS)},
            mpg=float(mpg[j]),
            team=_team_now(p.team, int(rows.team_id[latest])),
            projection_error=tuple(float(v) for v in omega_live[j].ravel()),
            live_games=len(blocks[j]),
        )
    return out


def team_stints(team_ids: np.ndarray) -> list[np.ndarray]:
    """Index arrays of each run of consecutive games for one team, oldest first.
    `team_ids` is one player's games in date order."""
    cuts = np.flatnonzero(team_ids[1:] != team_ids[:-1]) + 1
    return np.split(np.arange(len(team_ids)), cuts)


def _minutes_weight(prior: np.ndarray, games: np.ndarray, fit: CovarianceFit) -> np.ndarray:
    """How far minutes move toward the sample. Minutes are not one of the twelve stats
    the fit covers; they move with the weight the fit gives ATTEMPTS ALONE, the box-score
    stat that tracks minutes most closely: Omega_fga / (Omega_fga + S_fga / n). NOT the
    fga diagonal of the gain matrix K: in a multivariate update each diagonal entry is
    offset by weights on correlated stats, so used alone it is too big: 0.28 for Jokic
    after two games, against 0.17 here. (It was 0.74 while PTS was still updated as a
    twelfth stat -- see `posterior` -- and that put the Nuggets atop the minutes column
    after one overtime game.) Display and the (inert) foul model read mpg; nothing is
    priced off it."""
    fga = _COL["fga"]
    omega_fga = fit.projection_error[fga, fga]
    noise_fga = per_game_covariance(prior, fit)[:, fga, fga] / games
    return omega_fga / (omega_fga + noise_fga)


def _team_now(projected: str | None, team_id: int) -> str | None:
    """The team he last played for (see `_spelled`). A traded player's schedule has to
    follow him."""
    from nba_api.stats.static import teams

    found = teams.find_team_name_by_id(team_id)
    if not found:
        return projected
    return _spelled(projected, found["abbreviation"])


def _spelled(projected: str | None, now: str) -> str:
    """`now`, an NBA tricode, but in the projection's spelling when it is the same team,
    so the board does not mix two tricode styles for no reason."""
    from ..sim.schedule import TRICODE_ALIASES

    if projected and TRICODE_ALIASES.get(projected, projected) == now:
        return projected
    return now


def load_rows(now: datetime | None = None, *, before: date | None = None,
              since: date | None = None):
    """The current season's FINISHED game rows, or None if there is no cache yet.

    Every game before today's cutoff day (the 8 AM rule) is final. On the cutoff day
    itself only games `poll_games` has seen Final on the scoreboard count: the logs are
    refetched mid-evening, and a game still being played must not be folded into a
    projection or fixed in the Matchup sim as if it were over.

    `before` keeps only games played before that day: the projections as they stood at
    8 AM on it. The Player Stats tab's week-ago ranks. `since` keeps only games played
    on or after that day: the ones a projection updated that day cannot already know.
    """
    from ..espn.matchups import cutoff
    from ..sim.gamelogs import GameLogsUnavailable, load_game_rows

    path = logs_path()
    if not path.exists():
        return None
    try:
        rows = load_game_rows(current_season(), path=path)
    except GameLogsUnavailable:
        return None
    edge = cutoff(now)
    edge_int = edge.year * 10000 + edge.month * 100 + edge.day
    done = np.isin(rows.game_id, list(logged_finals(edge)))
    keep = (rows.date < edge_int) | ((rows.date == edge_int) & done)
    if before is not None:
        keep &= rows.date < before.year * 10000 + before.month * 100 + before.day
    if since is not None:
        keep &= rows.date >= since.year * 10000 + since.month * 100 + since.day
    if keep.all():
        return rows
    return replace(
        rows, person_id=rows.person_id[keep], team_id=rows.team_id[keep],
        game_id=rows.game_id[keep], date=rows.date[keep], stats=rows.stats[keep],
        minutes=rows.minutes[keep], name=None if rows.name is None else rows.name[keep],
    )


def align_ids(rows, players: Sequence[PlayerProjection]):
    """`rows` with each SYNTHETIC-id player's games moved onto his synthetic id.

    The projections give a rookie the bundled NBA player list does not know yet a
    synthetic id (`identity.py`), so his real NBA id in the logs joins to nobody and his
    line would never update. The logs carry the NBA's spelling of his name, and that is
    matched here, accent-folded, exactly as identity resolution matches names -- but only
    to an NBA id no projected player already has, so a real player's games never move.
    """
    from .identity import SYNTHETIC_ID_BASE, normalize_name

    synthetic = [p for p in players if p.person_id >= SYNTHETIC_ID_BASE]
    if rows is None or rows.name is None or not synthetic:
        return rows
    known = {p.person_id for p in players}
    by_name: dict[str, set[int]] = {}
    for pid, name in zip(rows.person_id.tolist(), rows.name.tolist()):
        if pid not in known:
            by_name.setdefault(normalize_name(name), set()).add(pid)
    person_id = rows.person_id.copy()
    for p in synthetic:
        ids = by_name.get(normalize_name(p.name), set())
        if len(ids) == 1:
            person_id[rows.person_id == next(iter(ids))] = p.person_id
    return replace(rows, person_id=person_id)


# -- players the projections do not list ----------------------------------------------

def unprojected_players(
    players: Sequence[PlayerProjection], rows, fit: CovarianceFit | None = None,
    listed: dict[int, str] | None = None,
) -> list[PlayerProjection]:
    """Every player with games in `rows` whom `players` does not list, projected from his
    games. Empty without game rows, without names in them, or without the fit's section 6.

    His prior is the fitted population line (`variance.Unprojected`), not the bottom of
    the page: backtested out of sample (`check_unprojected.py`, fit on 2024-25, scored on
    2025-26 against the rest of the season), it cut the error of the average-so-far by
    41% after two games and 15% after ten for a player getting 15+ minutes, and the
    prior's own wide error is what lets the games take over that fast. The carry-forward
    error in its place did WORSE than ignoring the prior by 15 games (1.047): it holds
    blocks to 0.17 either side of the population's, because it measures a man against
    himself.

    GP is the population's median and, as for everyone, never updated. Positions are the
    NBA's listing, read as the eligibility the page most often gives a player with that
    listing (`position_map`); a player the NBA lists nowhere gets none, so he covers no
    slot rather than a wrong one.
    """
    fit = fit or load_covariance_fit()
    if fit.unprojected is None or rows is None or rows.name is None:
        return []
    rows = align_ids(rows, players)
    known = {p.person_id for p in players}
    names: dict[int, str] = {}
    for pid, name in zip(rows.person_id.tolist(), rows.name.tolist()):
        if pid not in known:
            names.setdefault(pid, str(name))
    if not names:
        return []

    listed = read_positions() if listed is None else listed
    eligible = position_map(players, listed)
    prior = fit.unprojected
    priors = [
        PlayerProjection(
            person_id=pid, name=name,
            positions=eligible.get(listed.get(pid), ()),
            gp=prior.gp, mpg=prior.mpg, pf_source="unprojected",
            **{stat: float(prior.mean[c]) for c, stat in enumerate(RAW_STATS)},
        )
        for pid, name in sorted(names.items())
    ]
    return apply_live(priors, rows, prior.fit(fit))


def position_map(
    players: Sequence[PlayerProjection], listed: dict[int, str],
) -> dict[str, tuple[str, ...]]:
    """NBA listing ("G", "F-C", ...) -> the eligibility the projections most often give a
    player the NBA lists that way. Learned from the page itself, so it follows the source's
    eligibility (ESPN's, for Hashtag) instead of a hand-written table. On the 2026-27 page:
    C -> C, F -> SF/PF, F-C -> PF/C, G -> PG/SG, G-F -> SG/SF."""
    from collections import Counter, defaultdict

    seen: dict[str, Counter] = defaultdict(Counter)
    for p in players:
        nba = listed.get(p.person_id)
        if nba and p.positions:
            seen[nba][tuple(p.positions)] += 1
    return {nba: counts.most_common(1)[0][0] for nba, counts in seen.items()}


def positions_path() -> Path:
    """The NBA's listed position per player this season, beside the logs, so the test
    suite's redirect of the logs moves it too."""
    return logs_path().with_name(f"nba_positions_{current_season()}.json")


def read_positions() -> dict[int, str]:
    import json

    path = positions_path()
    try:
        raw = json.loads(path.read_text()) if path.exists() else {}
    except (ValueError, OSError):
        return {}
    return {int(pid): pos for pid, pos in raw.items()}


def rosters_path() -> Path:
    """Who the NBA lists on which team now, beside the logs like the positions."""
    return logs_path().with_name(f"nba_rosters_{current_season()}.json")


def read_rosters() -> tuple[int, dict[int, tuple[str, str | None]]]:
    """(the day it was fetched as YYYYMMDD, person_id -> (name, NBA tricode or None)),
    or (0, {}) before the first fetch."""
    import json

    path = rosters_path()
    try:
        raw = json.loads(path.read_text()) if path.exists() else {}
    except (ValueError, OSError):
        return 0, {}
    if not raw.get("players"):
        return 0, {}
    fetched = int(raw["fetched"].replace("-", ""))
    return fetched, {int(pid): (name, team) for pid, (name, team) in raw["players"].items()}


def fetch_player_index() -> None:
    """Every player's listed position and current team, from the NBA's player index.
    NETWORK CALL, one request for the whole league.

    An answer that does not cover all 30 teams is refused and the files stay as they
    were: a truncated roster list would otherwise read as half the league waived."""
    import json

    from nba_api.stats.endpoints import playerindex

    raw = playerindex.PlayerIndex(season=current_season(), league_id="00", timeout=60)
    result = raw.get_dict()["resultSets"][0]
    col = {name: i for i, name in enumerate(result["headers"])}
    rows = result["rowSet"]
    teams = {row[col["TEAM_ABBREVIATION"]] for row in rows} - {None, ""}
    if len(teams) < 30:
        raise RuntimeError(f"the NBA player index lists only {len(teams)} teams")
    listed = {str(row[col["PERSON_ID"]]): row[col["POSITION"]]
              for row in rows if row[col["POSITION"]]}
    rosters = {
        str(row[col["PERSON_ID"]]): [
            f"{row[col['PLAYER_FIRST_NAME']]} {row[col['PLAYER_LAST_NAME']]}",
            row[col["TEAM_ABBREVIATION"]] or None,
        ]
        for row in rows
    }
    for path, body in (
        (positions_path(), listed),
        (rosters_path(), {"fetched": date.today().isoformat(), "players": rosters}),
    ):
        partial = path.with_name(path.name + ".partial")
        partial.write_text(json.dumps(body, indent=0, sort_keys=True))
        partial.replace(path)


def current_teams(
    players: Sequence[PlayerProjection], rows,
    rosters: tuple[int, dict[int, tuple[str, str | None]]] | None = None,
) -> list[PlayerProjection]:
    """Every player on the team the NBA lists him on today, or `FREE_AGENT` on none.

    The game logs alone (`_team_now`) move a player only once he PLAYS for someone new,
    and the projection's team is the summer's. Kevin Porter Jr., waived by the Bucks and
    signed by the Magic without a game for either, was still a Buck -- on the Bucks'
    schedule -- and five waived players were still on theirs. The NBA's player index
    (`fetch_player_index`, every morning with the logs) knows a signing, a trade or a
    release the day it happens, so it decides, with three exceptions:

      * A GAME LOGGED ON OR AFTER THE DAY IT WAS FETCHED is newer than it, and his team
        stays the logs'. The mid-evening poll refetches the logs, not the index, so a
        man signed today who plays tonight is not sent back to his old team.
      * The index lists everyone on a roster this season, with no team once he is
        released. A player it does not list at all has not been on one: a free agent,
        unless he has games (then the logs know better) or a synthetic id it cannot
        name -- a rookie is matched by name, as `align_ids` matches his games, and one
        it cannot match keeps his team rather than lose his schedule to a guess.
      * No index yet (tests, the first start before the fetch): nothing moves.
    """
    from ..sim.schedule import FREE_AGENT
    from .identity import SYNTHETIC_ID_BASE, normalize_name

    fetched, listed = read_rosters() if rosters is None else rosters
    if not listed:
        return list(players)
    rows = align_ids(rows, players)
    last: dict[int, int] = {}
    if rows is not None:
        for pid, day in zip(rows.person_id.tolist(), rows.date.tolist()):
            last[pid] = max(last.get(pid, 0), day)
    known = {p.person_id for p in players}
    by_name: dict[str, set[int]] = {}
    for pid, (name, _) in listed.items():
        if pid not in known:
            by_name.setdefault(normalize_name(name), set()).add(pid)

    out = []
    for p in players:
        nba_id: int | None = p.person_id
        if p.person_id >= SYNTHETIC_ID_BASE:
            ids = by_name.get(normalize_name(p.name), set())
            nba_id = next(iter(ids)) if len(ids) == 1 else None
        played = last.get(p.person_id, 0)
        if nba_id is None or played >= fetched or (nba_id not in listed and played):
            out.append(p)
            continue
        team = listed[nba_id][1] if nba_id in listed else None
        out.append(replace(p, team=_spelled(p.team, team) if team else FREE_AGENT))
    return out


# -- game by game: today's finals -------------------------------------------------------
#
# The 8 AM refresh folds in a whole night at once. Between refreshes, `poll_games` (run
# every few minutes by the season helper while games are on) watches the cutoff day's
# NBA scoreboard; when a game goes Final it refetches the season's logs and, once that
# game's box scores are in them, records it here as LOGGED. From then on that game is
# over everywhere: folded into the projections (`load_rows`), fixed in the Matchup sim
# (`edge_day_lines`), and gone from the Waivers tab's games left (`teams_done`).
#
# THE NBA STATS API, BOTH HALVES: ScoreboardV3 for which games are Final (0.2 s, one
# date), PlayerGameLogs for their box scores (the same request the 8 AM refresh makes).
# The NBA's live CDN feeds answer 403 to scripts, and this does not try to get round
# that. ScoreboardV2 is avoided on purpose: for this season it reports every game as
# scheduled (nba_api issue 596).

def finals_path() -> Path:
    """The cutoff day's scoreboard and which of its finals are logged. Season store."""
    return workspace.path("live_finals.json", "FBB_LIVE_FINALS_PATH")


def read_finals() -> dict:
    import json

    path = finals_path()
    try:
        return json.loads(path.read_text()) if path.exists() else {}
    except (ValueError, OSError):
        return {}


def _write_finals(state: dict) -> None:
    import json

    path = finals_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(state, indent=1))
    partial.replace(path)


def logged_finals(day: date) -> set[int]:
    """Game ids on `day` that are Final and whose box scores are in the logs."""
    state = read_finals()
    if state.get("date") != day.isoformat():
        return set()
    return {int(g) for g in state.get("logged", [])}


def teams_done(day: date) -> set[str]:
    """NBA tricodes whose game on `day` is over and logged."""
    state = read_finals()
    if state.get("date") != day.isoformat():
        return set()
    logged = set(state.get("logged", []))
    return {t for g in state.get("games", []) if g["id"] in logged for t in (g["home"], g["away"])}


def edge_day_lines(now: datetime | None = None,
                   players: Sequence[PlayerProjection] = ()) -> dict[int, tuple[int, ...]]:
    """person_id -> his 12-stat box score (RAW_STATS order) from a logged final on the
    cutoff day. What the Matchup sim fixes before ESPN's own line arrives at 8 AM. Pass
    the pool's `players` so a synthetic-id rookie's line comes back under his id."""
    from ..espn.matchups import cutoff

    rows = align_ids(load_rows(now), players)
    if rows is None:
        return {}
    edge = cutoff(now)
    edge_int = edge.year * 10000 + edge.month * 100 + edge.day
    out = {}
    for k in np.flatnonzero(rows.date == edge_int):
        out[int(rows.person_id[k])] = tuple(int(round(v)) for v in rows.stats[k])
    return out


def fetch_scoreboard(day: date) -> list[dict]:
    """One date's NBA games: id, tricodes, status (1 scheduled, 2 live, 3 final), tip
    (UTC ISO). NETWORK CALL."""
    from nba_api.stats.endpoints import scoreboardv3

    raw = scoreboardv3.ScoreboardV3(game_date=day.isoformat(), league_id="00", timeout=30)
    board = raw.get_dict().get("scoreboard", {})
    return [
        {
            "id": int(g["gameId"]),
            "home": g["homeTeam"]["teamTricode"],
            "away": g["awayTeam"]["teamTricode"],
            "status": int(g["gameStatus"]),
            "tip": g.get("gameTimeUTC"),
        }
        for g in board.get("games", [])
    ]


#: How long an EMPTY scoreboard is believed before it is asked again. An empty answer is
#: either a day with no games or a bad response, and the two look the same. Before this,
#: one empty answer was final: it was written over the games already known, and with no
#: games there is never a pending tip to trigger the next look, so the poll went quiet
#: for the rest of the day. That happened on 2026-11-02 at 9:47 PM, amid a network
#: blip, with 15 games on, and no final was logged until the 8 AM refresh. Half an hour
#: bounds that loss; on a real off day it costs 0.2 s every 30 minutes.
EMPTY_SCOREBOARD_RETRY = timedelta(minutes=30)


def poll_games(now: datetime | None = None, *, scoreboard=None, fetch_logs=None) -> list[int]:
    """One look at the cutoff day's games. Returns the game ids newly logged as final.

    Cheap when nothing can have changed: no request at all once every game is logged, or
    before the next tip-off. Otherwise one scoreboard request, and a logs refetch only if
    a game has gone Final since the last look. PlayerGameLogs trails the scoreboard by up
    to half an hour, so the refetch fills any of the day's finals it lacks from their box
    scores (`gamelogs.box_score_rows`). ALL of them, logged ones too: the refetch replaces
    the whole cache, and a game filled at 10:30 that PlayerGameLogs still lacks at 10:35
    would otherwise drop out of it while staying logged. A Final game with no box score
    yet stays unlogged and is retried next time. An empty scoreboard never replaces games
    already known, and is asked again after `EMPTY_SCOREBOARD_RETRY`. `scoreboard` and
    `fetch_logs(final_ids)` stand in for the network in tests.
    """
    from datetime import timezone

    from ..espn.matchups import cutoff
    from ..sim.gamelogs import fetch_game_logs, load_game_rows

    scoreboard = scoreboard or fetch_scoreboard
    fetch_logs = fetch_logs or (lambda ids: fetch_game_logs(
        current_season(), path=logs_path(), fill={g: edge for g in ids}))
    edge = cutoff(now)
    state = read_finals()
    if state.get("date") != edge.isoformat():
        state = {"date": edge.isoformat(), "games": [], "logged": [], "fetched": False}
    logged = set(state["logged"])
    utc_now = (now.astimezone(timezone.utc) if now and now.tzinfo
               else (now or datetime.now()).astimezone(timezone.utc))

    def started(game) -> bool:
        tip = game.get("tip")
        return bool(tip) and datetime.fromisoformat(tip.replace("Z", "+00:00")) <= utc_now

    pending = [g for g in state["games"] if g["id"] not in logged]
    if state["fetched"] and state["games"] and not any(started(g) for g in pending):
        return []
    asked = state.get("asked")
    if state["fetched"] and not state["games"] and asked and \
            utc_now - datetime.fromisoformat(asked) < EMPTY_SCOREBOARD_RETRY:
        return []

    games = scoreboard(edge)
    # The day's games do not disappear: an empty answer after a full one is a bad one.
    if games or not state["games"]:
        state["games"] = games
    state["fetched"] = True
    state["asked"] = utc_now.isoformat(timespec="seconds")
    all_final = {g["id"] for g in state["games"] if g["status"] == 3}
    final = all_final - logged
    newly: list[int] = []
    if final:
        fetch_logs(all_final)
        rows = load_game_rows(current_season(), path=logs_path())
        edge_int = edge.year * 10000 + edge.month * 100 + edge.day
        present = set(rows.game_id[rows.date == edge_int].tolist())
        newly = sorted(final & present)
        logged |= set(newly)
    state["logged"] = sorted(logged)
    _write_finals(state)
    return newly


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
    in place, so a failure costs freshness and nothing else, and the next check retries.

    The NBA's player index comes along with the logs, once a day, and on its own if
    either of its files is missing: the listed positions name the slots a player the page
    does not list can fill (`unprojected_players`), and the rosters put every player on
    his current team (`current_teams`). Both change when someone signs.

    So does the NBA's schedule (`sim.schedule.fetch_schedule`), which the games-left
    counts, the Matchup sim and the Waivers week all read per team: the league moves
    games and fills the Cup's TBD slots in-season. It is rewritten only when it changed."""
    from ..sim.gamelogs import fetch_game_logs
    from ..sim.schedule import ScheduleUnavailable, fetch_schedule, load_schedule

    path = logs_path()
    fresh = path.exists() and \
        datetime.fromtimestamp(path.stat().st_mtime) >= refresh_boundary(now)
    if not fresh:
        fetch_game_logs(current_season(), path=path)
    if not fresh or not positions_path().exists() or not rosters_path().exists():
        fetch_player_index()
    try:
        load_schedule()
        have_schedule = True
    except ScheduleUnavailable:
        have_schedule = False
    if not fresh or not have_schedule:
        fetch_schedule()
    return not fresh
