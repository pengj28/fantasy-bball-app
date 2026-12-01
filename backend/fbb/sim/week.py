"""Sampled weeks: real box scores drawn from the live layer's own distributions.

The board's win probabilities are computed in closed form: weekly moments, a Normal
approximation per category, a factor-conditioned DP over the nine. This module draws the
same week as actual games, one box score at a time, so a matchup can be played out and
looked at. It is the matchup simulator's engine and it is DISPLAY ONLY: nothing in
`pricing/` or `model/` imports it.

WHAT A SAMPLED STAT LINE MUST BE, and why it is not a Normal draw rounded off.

  1. A REAL BOX SCORE. Makes never exceed attempts, threes never exceed field goals made,
     and points are not sampled at all: they are 2*FGM + 3PM + FTM, so 5/9 FG with three
     threes and 4/4 FT is 17 points, always. Sampling PTS as its own column would let a
     line read 5/9, 4/4 and 31 points.
  2. CORRELATED THE WAY REAL GAMES ARE. Phase 14 measured that treating stats as
     independent overstates every edge by about a third. Each game is drawn through a
     Gaussian copula on the FITTED within-player correlation (`covariance_fit.json`,
     NOISE_COORDS): one correlated normal vector per game, pushed through each stat's own
     discrete distribution. A big-attempt game is a big-points game; a hot shooting game
     is a big-points game.
  3. THE SAME MOMENTS THE BOARD USES. With games fixed at G, the live layer's weekly
     covariance is `G * S + G^2 * Omega`. Both pieces are reproduced:
       * `S`, per-game noise: counts are negative binomial with mean `r` and variance
         `phi * r` (the fitted weekly dispersion -- games inside a week are correlated, and
         drawing them independently at the weekly phi reproduces the weekly variance,
         which is exactly how the closed form treats them too). Makes are binomial given
         attempts, which is what the fitted makes-luck dispersions (0.93 FG, 1.05 FT)
         say they are.
       * `Omega`, projection error: once per player per WEEK, the true per-game rate is
         drawn with covariance Omega around the projection (lognormal, so it cannot go
         negative -- see `_week_rates`), and every game that week is played at it. A
         projection that is off is off for all G games -- that is the G^2.
     `tests/test_week.py` pins the sampled moments against the closed form.

A GAME UNDER WAY IS A SHORTER GAME, NOT A SCALED ONE (`partial`). A player 22 minutes
into a game he is projected to play 32 of has about 10 minutes left, so the rest of his
night is drawn as a game of length f = 10 / 32: every count's mean is f r, and its
variance phi f r. Production is treated as a process in MINUTES, so the
variance-to-mean ratio of a ten-minute stretch is the same as a whole game's. The
fragment goes through the same copula, so its stats still move together. Makes are
binomial given attempts, and threes a share of makes, so the percentages are those of a
real game. Scaling a full-game draw by f would get the mean right and nothing else: its
variance would be f^2 phi r rather than f phi r, which is too narrow by 1/f, and its
lines would be fractions. The week's true rate, the Omega draw, is shared with the
fragment like any other game, so projection error enters as (G + f)^2 Omega. The closed
form needs no change beyond G -> G + f: the noise is linear in game length and the
projection error quadratic, as for whole games.

WHAT IS NOT MODELLED: injuries mid-week (the caller sets each player's games, which is
the point of a live-week tool) and the long-absence wire mixture, for the same reason.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.special import ndtr

from ..model.variance import RAW_STATS, CovarianceFit, NOISE_COORDS, load_covariance_fit

_COL = {stat: i for i, stat in enumerate(RAW_STATS)}
_NOISE = {coord: i for i, coord in enumerate(NOISE_COORDS)}

#: Counting stats drawn directly as negative binomials. PTS is absent on purpose: it is
#: derived from makes. Makes are absent because they are binomial given attempts, and
#: 3PM because it is a share of field goals made (see `sample_weeks`).
_COUNTS = ("fga", "fta", "reb", "ast", "stl", "blk", "tov", "pf")

#: Keeps a copula uniform off exactly 1.0, where an inverse CDF has no finite answer.
_U_MAX = 1.0 - 1e-12

#: Hard stop for an inverse-CDF walk. A per-game count past this is not basketball.
_MAX_COUNT = 200

#: A per-game percentage is clipped into this band before it drives a binomial, so a
#: rate perturbed to 0 or 1 cannot make every make or every miss certain.
_PCT_BAND = (1e-6, 1.0 - 1e-6)


@dataclass(frozen=True)
class SampledWeeks:
    """`n` simulated weeks for `p` players.

    `games` is `(n, p, slots, 12)` integer box scores over RAW_STATS; a player's
    games past their own count are all zeros. A player with a game under way has its
    remainder in slot 0 and his whole games after it. `week` is the per-week total.
    """

    games: np.ndarray
    played: np.ndarray            # (p,) whole games each player plays
    partial: np.ndarray           # (p,) the share of a game still to play tonight, or 0

    @property
    def week(self) -> np.ndarray:
        """(n, p, 12) each player's weekly box score."""
        return self.games.sum(axis=2)


def sample_weeks(
    rates: np.ndarray,
    played: np.ndarray,
    n: int,
    rng: np.random.Generator,
    *,
    fit: CovarianceFit | None = None,
    omega: np.ndarray | None = None,
    partial: np.ndarray | None = None,
) -> SampledWeeks:
    """Draw `n` weeks for players with per-game `rates` `(p, 12)` playing `played` games.

    `rates` are projections over RAW_STATS (see `variance.raw_rates`). `omega` is each
    player's projection error `(p, 12, 12)` (`variance.projection_errors`); None is the
    preseason Omega for all of them. `partial` is `(p,)`: for a player whose game is
    under way, the share of a projected game he has left (see the module docstring),
    drawn as one shorter game before his whole ones. None is no game under way.
    """
    fit = fit or load_covariance_fit()
    rates = np.asarray(rates, dtype=float)
    played = np.asarray(played, dtype=int)
    p = rates.shape[0]
    partial = (np.zeros(p) if partial is None
               else np.clip(np.asarray(partial, dtype=float), 0.0, None))
    tonight = partial > 0
    slots = played + tonight
    max_games = int(slots.max()) if p else 0

    if omega is None:
        omega = np.broadcast_to(fit.projection_error, (p, len(RAW_STATS), len(RAW_STATS)))
    true_rates = _week_rates(rates, n, rng, omega)                 # (n, p, 12)
    shape = (n, p, max_games)
    games = np.zeros(shape + (len(RAW_STATS),), dtype=np.int32)
    if max_games == 0:
        return SampledWeeks(games=games, played=played, partial=partial)

    # Each slot's length in games: 1 for a whole game, f for tonight's remainder (slot
    # 0), 0 past a player's own count. A slot of length 0 has mean 0 and draws nothing.
    length = (np.arange(max_games)[None, :] < slots[:, None]).astype(float)   # (p, slots)
    length[tonight, 0] = partial[tonight]

    # One correlated normal vector per game, in the coordinates the correlation was
    # fitted in, then to uniforms. Everything below is a marginal inverse CDF of these.
    root = _psd_root(fit.correlation)
    z = rng.standard_normal(shape + (len(NOISE_COORDS),)) @ root.T
    u = np.minimum(ndtr(z), _U_MAX)

    # Every game of a week is played at that week's true rate, for its own length. Per
    # stat, not as one (n, p, slots, 12) array: at 10,000 runs that is 175 MB.
    def mean(stat: str) -> np.ndarray:
        return true_rates[:, :, None, _COL[stat]] * length[None]

    # A percentage or a share is a ratio of two rates, the same for any game length.
    def ratio(top: str, bottom: str) -> np.ndarray:
        t, b = true_rates[..., _COL[top]], true_rates[..., _COL[bottom]]
        return np.broadcast_to(
            np.divide(t, b, out=np.zeros_like(t), where=b > 0)[:, :, None], shape)

    phi = dict(zip(NOISE_COORDS, fit.dispersion))

    for stat in _COUNTS:
        games[..., _COL[stat]] = _count_ppf(
            u[..., _NOISE[stat]], mean(stat), float(phi[stat])
        )

    fga, fta = games[..., _COL["fga"]], games[..., _COL["fta"]]
    fg_pct = np.clip(ratio("fgm", "fga"), *_PCT_BAND)
    ft_pct = np.clip(ratio("ftm", "fta"), *_PCT_BAND)
    games[..., _COL["fgm"]] = _binomial_ppf(u[..., _NOISE["fgm_luck"]], fga, fg_pct)
    games[..., _COL["ftm"]] = _binomial_ppf(u[..., _NOISE["ftm_luck"]], fta, ft_pct)

    # A THREE IS A FIELD GOAL, so 3PM is drawn as a share of FGM: Binomial(FGM, s), with
    # s = 3PM / FGM from this week's rate. Drawing it as its own count and capping it at
    # FGM was measured first and rejected: for a high-volume shooter the cap binds often
    # (Isaiah Joe lost a full three per week, 8.15 against 9.30). Thinning makes the cap
    # structural and the mean exact.
    #
    # ITS UNIFORM IS INDEPENDENT, NOT 3PM's COPULA COLUMN. The fitted 3PM correlation
    # with attempts and shooting luck (0.51, 0.42) is a MARGINAL correlation, and the
    # thinning already delivers it through FGM, the binomial's trial count. Reusing the
    # copula column counted it twice -- measured: 3PM mean +10%, sd +25% on Curry.
    fgm = games[..., _COL["fgm"]]
    three_share = np.clip(ratio("fg3m", "fgm"), 0.0, 1.0)
    games[..., _COL["fg3m"]] = _binomial_ppf(
        np.minimum(rng.random(shape), _U_MAX), fgm, three_share
    )
    games[..., _COL["pts"]] = (
        2 * fgm + games[..., _COL["fg3m"]] + games[..., _COL["ftm"]]
    )

    # Games past a player's own count never happened.
    games[np.broadcast_to(length[None] == 0, shape)] = 0
    return SampledWeeks(games=games, played=played, partial=partial)


def _week_rates(
    rates: np.ndarray, n: int, rng: np.random.Generator, omega: np.ndarray
) -> np.ndarray:
    """(n, p, 12) the per-game rate each player actually plays at, one draw per week.

    `omega` is `(p, 12, 12)`: the preseason Omega, or a live-updated player's own.

    The closed form adds `delta ~ N(0, Omega)` to the projection. A sampled box score
    cannot: Omega is one matrix for every player, so its 3PM error (sd 0.38 a game) would
    hand Rudy Gobert 0.6 threes a week once negatives were clipped -- measured, from a 0.0
    projection. So each rate is drawn LOGNORMAL with the same mean and the same variance,
    correlated through Omega's own correlation matrix: never negative, mean exact, and a
    stat projected at zero stays at zero.

    IN PARTS, SO THE BOX SCORE CANNOT BE IMPOSSIBLE. Drawn as FGM, FGA and 3PM, a week
    rate can come out with more threes than makes, and capping it was measured to cost a
    specialist 3% of his threes (Isaiah Joe: 74% of his makes are threes). Instead the
    draw is in parts that are each non-negative -- 2PM, 3PM, FG misses, FTM, FT misses --
    with Omega carried over by the same linear map, and makes and attempts are rebuilt by
    adding. Every identity holds by construction and nothing is capped. PTS is carried
    along but never read -- points are derived from makes.
    """
    p = rates.shape[0]
    to_parts = _parts_map()
    parts = rates @ to_parts.T
    omega = to_parts[None] @ omega @ to_parts.T[None]                # (p, 12, 12)
    sd = np.sqrt(np.clip(np.diagonal(omega, axis1=1, axis2=2), 0.0, None))
    unit = np.where(sd > 0, sd, 1.0)
    root = _psd_root(omega / (unit[:, :, None] * unit[:, None, :]))  # (p, 12, 12)
    eps = np.einsum("npk,pjk->npj", rng.standard_normal((n, p, len(RAW_STATS))), root)
    # Var[x e^(s eps - s^2/2)] = x^2 (e^(s^2) - 1) = Omega_kk  =>  s^2 = log(1 + Omega_kk / x^2)
    s2 = np.log1p(np.divide(sd**2, parts**2, out=np.zeros_like(parts), where=parts > 0))
    drawn = parts[None] * np.exp(np.sqrt(s2)[None] * eps - s2[None] / 2.0)
    return drawn @ np.linalg.inv(to_parts).T


def _parts_map() -> np.ndarray:
    """(12, 12) linear map from RAW_STATS to the non-negative parts `_week_rates` draws.

    Row order follows RAW_STATS, with fgm -> 2PM, fga -> FG misses, fta -> FT misses.
    """
    T = np.eye(len(RAW_STATS))
    fgm, fga, ftm, fta, fg3m = (_COL[s] for s in ("fgm", "fga", "ftm", "fta", "fg3m"))
    T[fgm, fg3m] = -1.0                  # 2PM      = FGM - 3PM
    T[fga, fgm] = -1.0                   # FG miss  = FGA - FGM
    T[fta, ftm] = -1.0                   # FT miss  = FTA - FTM
    return T


def _psd_root(matrix: np.ndarray) -> np.ndarray:
    """A square root `L` with `L @ L.T == matrix`, tolerant of tiny negative eigenvalues.
    Works on one matrix or a stack of them."""
    values, vectors = np.linalg.eigh(matrix)
    return vectors * np.sqrt(np.clip(values, 0.0, None))[..., None, :]


def _count_ppf(u: np.ndarray, mean: np.ndarray, phi: float) -> np.ndarray:
    """Inverse CDF of a count with this mean and variance `phi * mean`.

    Negative binomial when `phi > 1` (size `mean / (phi - 1)`, success `1 / phi`),
    Poisson otherwise. Walks the pmf upward by its ratio recurrence, retiring each draw
    once the CDF passes its uniform, so the cost is the largest count drawn rather than a
    fixed grid.
    """
    out = np.zeros(u.shape, dtype=np.int32)
    flat_u, flat_mean = u.ravel(), np.ascontiguousarray(mean).ravel()
    live = np.flatnonzero(flat_mean > 0)
    if live.size == 0:
        return out
    uu, m = flat_u[live], flat_mean[live]

    if phi > 1.0:
        size = m / (phi - 1.0)
        fail = 1.0 - 1.0 / phi
        pmf = np.exp(size * np.log(1.0 / phi))

        def step(pmf, k, keep):
            return pmf * (k + size[keep]) / (k + 1) * fail
    else:
        pmf = np.exp(-m)

        def step(pmf, k, keep):
            return pmf * m[keep] / (k + 1)

    result = out.ravel()
    _walk(uu, pmf, step, live, result)
    return out


def _binomial_ppf(u: np.ndarray, trials: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Inverse CDF of Binomial(trials, p), elementwise. Never exceeds `trials`."""
    out = np.zeros(u.shape, dtype=np.int32)
    flat_n = trials.ravel()
    live = np.flatnonzero(flat_n > 0)
    if live.size == 0:
        return out
    uu = u.ravel()[live]
    nn = flat_n[live].astype(float)
    pp = np.ascontiguousarray(p).ravel()[live]
    ratio = pp / (1.0 - pp)
    pmf = np.exp(nn * np.log1p(-pp))

    def step(pmf, k, keep):
        return pmf * (nn[keep] - k) / (k + 1) * ratio[keep]

    result = out.ravel()
    _walk(uu, pmf, step, live, result)
    return np.minimum(out, trials)


def _walk(uu, pmf, step, live, result) -> None:
    """Shared inverse-CDF walk: result[live[i]] = smallest k with CDF(k) >= uu[i]."""
    cdf = pmf.copy()
    keep = np.arange(uu.size)
    k = 0
    while keep.size and k < _MAX_COUNT:
        open_ = uu[keep] > cdf
        done = keep[~open_]
        result[live[done]] = k
        keep, pmf, cdf = keep[open_], pmf[open_], cdf[open_]
        if not keep.size:
            break
        pmf = step(pmf, k, keep)
        cdf = cdf + pmf
        k += 1
        # A pmf that has underflowed to zero can never lift the CDF past its uniform;
        # those draws sit at the far tail, so they take the count reached.
        stuck = pmf <= 0.0
        if stuck.any():
            result[live[keep[stuck]]] = k
            keep, pmf, cdf = keep[~stuck], pmf[~stuck], cdf[~stuck]
    if keep.size:
        result[live[keep]] = k
