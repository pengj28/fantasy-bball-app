"""Weekly moments: what one week of a player looks like, in mean and variance.

This module is the foundation of everything above it. Section 4.5 of REBUILD_PROMPT.md
records that getting it wrong was "the single biggest pure-math error" of the previous
build, in two stacked pieces:

(a) SCHEDULE VARIANCE WAS OMITTED. An earlier version treated a week as exactly 3.4
    i.i.d. games. Real weekly game counts range 2-5, and the correct weekly variance is
    `E[G]*Var_game + Var[G]*r^2`. That second term DOMINATES for high-rate categories:
    for a 30 PPG player it contributes 0.59*900 = 531 against roughly 3.28*30*phi from
    per-game noise. About four fifths of the PTS variance was simply missing, which
    pushed every category win probability toward 0/1 and made P(>=6) overconfident.

(b) POISSON UNDER-DISPERSION. Points arrive in 2s and 3s, so per-game variance is
    `phi_c * rate`, not `rate`. The fitted phi for PTS came out at 3.30 against a
    literature-informed guess of 2.0 -- high-volume categories are LESS reliable to win
    than intuition says, and that ordering drives the whole punt calculus.

TWO LAYERS, TWO VARIANCE MODELS -- AND WHY THAT IS NOW SAFE. Until phase 14 both the
static G-score layer and the live Model-B layer called `weekly_stats`, because landmine 11
was a build where the two treated availability differently and fit delta -- live minus
neutral -- picked up a phantom on fragile stars. Fit delta is now Model B against Model B
(`marginal.neutral_marginals` runs the live layer at an empty draft), so the landmine
cannot recur through the G-score layer, and the two have been allowed to diverge:

  * `weekly_stats` (G-score). Diagonal variances, game-level dispersion. It is a RANKING
    PRIOR -- a linearised value used to sort players and size opponents -- and the draft
    it priced is over; re-fitting it would re-price that board for no win-probability gain.
  * `weekly_covariance` (live). The full 12x12 weekly covariance of a player's box score,
    which is what every win probability in the app is computed from. See its section below.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Sequence

import numpy as np

from ..constants import DISPERSION, GAMES_PER_WEEK, GAMES_PER_WEEK_VAR
from ..projections.schema import PlayerProjection
from ..settings import DATA_DIR
from ..settings import COUNTING_CATEGORIES, PERCENTAGE_CATEGORIES, PERCENTAGE_COMPONENTS


@dataclass(frozen=True)
class WeeklyStats:
    """Per-player weekly moments, as arrays aligned to one player ordering.

    Counting and percentage categories are kept in separate arrays rather than one
    11-wide block because they are genuinely different objects. A counting category's
    team total is a SUM, so a player carries a mean and a variance. A percentage
    category's team total is a RATIO of sums, so a player carries weekly makes,
    weekly attempts, and the variance of those makes -- the ratio only exists once a
    whole team is assembled. Flattening them into one array would force a fake "mean"
    for the percentage columns, which is precisely the mistake the schema's refusal to
    store a percentage field is there to prevent.
    """

    #: Player ordering these arrays are aligned to.
    person_ids: np.ndarray

    #: Category name per column, matching the array layouts below.
    counting_categories: tuple[str, ...]
    percentage_categories: tuple[str, ...]

    #: (n_players, n_counting) expected weekly total, e.g. points in a week.
    counting_mean: np.ndarray

    #: (n_players, n_counting) variance of that weekly total.
    counting_var: np.ndarray

    #: (n_players, n_percentage) expected weekly makes and attempts.
    pct_makes: np.ndarray
    pct_attempts: np.ndarray

    #: (n_players, n_percentage) variance of weekly MAKES (binomial). Attempts are
    #: treated as deterministic -- see the note in `weekly_stats`.
    pct_makes_var: np.ndarray

    #: (n_players, n_percentage) the three accumulators behind the SCHEDULE-COMPOSITION
    #: variance of a team percentage: `m^2 V`, `m a V` and `a^2 V`, where `m` and `a` are
    #: PER-GAME makes and attempts and `V` is the variance of the player's weekly game
    #: count. Per-game, deliberately -- these are not weekly quantities, and scaling them
    #: by expected games would count the schedule twice.
    #:
    #: They are plain per-player sums, which is the whole reason this term is affordable:
    #: a team's schedule variance is a function of three sums, so additivity, the
    #: subtract-and-add swap and the vectorised candidate batch all survive. See
    #: `winprob.category_moments`, which is where they combine.
    pct_sched_mm: np.ndarray
    pct_sched_ma: np.ndarray
    pct_sched_aa: np.ndarray

    #: (n_players,) availability a = gp/82 actually applied. 1.0 for a generic
    #: playing week.
    availability: np.ndarray

    def __len__(self) -> int:
        return len(self.person_ids)

    @property
    def pct_rate(self) -> np.ndarray:
        """(n_players, n_percentage) the player's own percentage, makes/attempts.

        Identical whether computed per-game or per-week: both numerator and
        denominator scale by the same expected game count.
        """
        return np.divide(
            self.pct_makes,
            self.pct_attempts,
            out=np.zeros_like(self.pct_makes),
            where=self.pct_attempts > 0,
        )


def games_played_moments(availability: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Mean and variance of the number of games a player actually PLAYS in a week.

    Two independent sources of randomness compose here by the law of total variance:
    the schedule decides how many games are available (mean 3.28, variance 0.592,
    both fitted from real (team, ISO-week) counts), and then each scheduled game is
    played with probability `a = gp/82`.

        E[G_played]   = E[G] * a
        Var[G_played] = Var[G] * a^2  +  E[G] * a * (1 - a)

    The second term is the thinning: even a perfectly regular schedule would produce
    week-to-week variance for a player who misses a fifth of their games.
    """
    expected = GAMES_PER_WEEK * availability
    variance = GAMES_PER_WEEK_VAR * availability**2 + GAMES_PER_WEEK * availability * (
        1.0 - availability
    )
    return expected, variance


def weekly_stats(
    players: Sequence[PlayerProjection],
    *,
    availability: np.ndarray | float | None = None,
    counting_categories: tuple[str, ...] = COUNTING_CATEGORIES,
    percentage_categories: tuple[str, ...] = PERCENTAGE_CATEGORIES,
) -> WeeklyStats:
    """Weekly mean/variance per player per category.

    `availability=None` means a GENERIC PLAYING WEEK (a = 1.0), which is what the
    G-score layer wants: section 4.5 is explicit that an availability factor must not
    be applied inside the G-score itself, because durability is applied exactly once
    afterward as `baseline_value = weekly_gscore * (gp/82)`. Applying it in both places
    punishes low-GP players twice. Pass `availability="player"` -- i.e. the array from
    `player_availability` -- in the live layer, where the projected roster genuinely
    needs expected production rather than per-playing-week rates.
    """
    n = len(players)
    a = _availability_array(players, availability)

    expected_games, var_games = games_played_moments(a)
    eg = expected_games[:, None]
    vg = var_games[:, None]

    # -- counting categories -----------------------------------------------------
    # For per-game rate r: a week is a random number of games, each contributing a
    # quasi-Poisson draw with variance phi*r.
    #     E[week]   = E[G] * r
    #     Var[week] = E[G] * phi * r  +  Var[G] * r^2
    rates = np.array(
        [[p.counting_stat(c) for c in counting_categories] for p in players],
        dtype=float,
    ).reshape(n, len(counting_categories))
    phi = np.array([DISPERSION[c] for c in counting_categories], dtype=float)

    counting_mean = eg * rates
    counting_var = eg * phi * rates + vg * rates**2

    # -- percentage categories ---------------------------------------------------
    # Section 4.5: percentage categories DELIBERATELY OMIT THE SCHEDULE TERM. A heavy
    # or light week moves a player's makes and attempts together, so game-count
    # fluctuation largely cancels in the team ratio. What does not cancel is shooting
    # luck, so attempts are held at their expected value (deterministic denominator)
    # and only makes carry variance, binomially.
    makes_rate = np.array(
        [[getattr(p, PERCENTAGE_COMPONENTS[c][0]) for c in percentage_categories]
         for p in players],
        dtype=float,
    ).reshape(n, len(percentage_categories))
    attempts_rate = np.array(
        [[getattr(p, PERCENTAGE_COMPONENTS[c][1]) for c in percentage_categories]
         for p in players],
        dtype=float,
    ).reshape(n, len(percentage_categories))

    pct_makes = eg * makes_rate
    pct_attempts = eg * attempts_rate
    # A genuine case, not a guard against bad data: deep-bench players really do
    # project to zero free-throw attempts. Their shooting variance is then zero and
    # their impact quantity is zero, which is the correct answer -- they cannot move a
    # team's aggregate percentage at all.
    rate = np.divide(
        pct_makes, pct_attempts, out=np.zeros_like(pct_makes), where=pct_attempts > 0
    )
    pct_makes_var = pct_attempts * rate * (1.0 - rate)

    # -- schedule composition, the term section 4.5 left out ----------------------
    # The comment above is right that a heavy week moves ONE player's makes and attempts
    # together and cancels. It is wrong for a TEAM ratio over heterogeneous shooters: if
    # your 92% free-throw guard happens to play four games in a week your centre plays
    # two, the team's FT% is dragged UP, and a week the other way drags it down. Nothing
    # cancels, because the players being reweighted shoot at different rates.
    #
    # Phase 11 sized the omission at +10.1% of FG% variance and +17.4% of FT%, and phase
    # 8 independently measured the engine overstating roster separation by ~9%
    # (`resample = 0.903 x parametric + 0.052`). Missing variance produces exactly that
    # sign, from two directions, at the same magnitude.
    #
    # First-order (delta method) in the players' weekly game counts G_i, for P = N/D:
    #
    #     dP/dG_i  = (m_i - P a_i) / D  =  a_i (p_i - P) / D
    #     Var(P)  ~= sum_i (a_i (p_i - P) / D)^2 V_i
    #              =  ( S1 - 2 P S2 + P^2 S3 ) / D^2
    #
    # which is EXACTLY zero when every player shoots the team rate -- the cancellation
    # the old comment assumed, recovered as the special case it always was.
    #
    # G_i is taken as independent across players, as everywhere else in this model. Two
    # players on the same NBA team actually share a schedule exactly, so this understates
    # the term for a roster stacked on one club; that is a third dependence, distinct
    # from the counting/percentage covariance noted in `category_moments`, and neither is
    # in scope here.
    pct_sched_mm = makes_rate**2 * vg
    pct_sched_ma = makes_rate * attempts_rate * vg
    pct_sched_aa = attempts_rate**2 * vg

    return WeeklyStats(
        person_ids=np.array([p.person_id for p in players], dtype=np.int64),
        counting_categories=tuple(counting_categories),
        percentage_categories=tuple(percentage_categories),
        counting_mean=counting_mean,
        counting_var=counting_var,
        pct_makes=pct_makes,
        pct_attempts=pct_attempts,
        pct_makes_var=pct_makes_var,
        pct_sched_mm=pct_sched_mm,
        pct_sched_ma=pct_sched_ma,
        pct_sched_aa=pct_sched_aa,
        availability=a,
    )


def player_availability(players: Sequence[PlayerProjection]) -> np.ndarray:
    """a = gp/82 per player, clamped to [0, 1]. The live layer's availability input."""
    return np.array([p.availability for p in players], dtype=float)


def _availability_array(
    players: Sequence[PlayerProjection], availability: np.ndarray | float | None
) -> np.ndarray:
    n = len(players)
    if availability is None:
        return np.ones(n, dtype=float)
    a = np.asarray(availability, dtype=float)
    if a.ndim == 0:
        return np.full(n, float(a))
    if a.shape != (n,):
        raise ValueError(
            f"availability has shape {a.shape}, expected ({n},) to match the players"
        )
    return a


# =============================================================================
# THE LIVE LAYER: a player's whole weekly box score, as one covariance matrix
# =============================================================================
#
# Phase 14 replaced the live layer's per-category variances with this, after measuring
# the old model against real player-weeks on the live 20x7 league. Per category it was
# well calibrated (slopes 0.95-1.04). It went wrong in three places, all of them
# variance it could not see:
#
#   1. CATEGORIES MOVE TOGETHER. A four-game week lifts a player's PTS, REB, AST, 3PM,
#      STL, BLK and TO at once, and a hot shooting week wins FG% and PTS together
#      (shooting luck correlates 0.54 with points). The old model computed the shared
#      schedule term `Var[G] r^2` per category and then threw its covariance away, so the
#      Poisson-binomial DP treated nine correlated outcomes as nine coin flips. Measured:
#      the real joint outcome's spread was 0.77x the model's. That is section 4.2's
#      threshold amplification, real, but overstated by a third.
#   2. PROJECTIONS ARE NOT KNOWN. Every scorer in this repo rescaled to the projections,
#      so none could see their error. A season's per-game line lands ~3.5 PTS from a
#      regressed carry-forward, and the errors move together (a role change moves
#      PTS, FGA, AST and TO as one).
#   3. ABSENCES ARRIVE IN BLOCKS, AND LONG ONES GET A REPLACEMENT. `gp/82` thinned every
#      game independently and filled nothing. Real absences are clustered -- 70% of
#      missed games fall in spells of four or more -- and a team with IR slots fills a
#      long one from the wire.
#
# ADDITIVITY SURVIVES, which is the whole reason this is affordable. Players are
# independent, so a team's covariance is the SUM of its players' 12x12 matrices, exactly
# as a team's mean is the sum of their means. A lineup is still `values[lineup].sum()`
# and a swap is still a subtract-and-add; the matrices just make each row wider. The
# categories -- ratios like FG% included -- are derived from team totals at the end, in
# `winprob.category_moments`.

#: Raw per-game box-score stats the live covariance is carried in. Every category this
#: model can score is a function of these: counting ones directly (FGMI is fga - fgm) and
#: the percentages as ratios. Order matches `sim.gamelogs.CATEGORY_COLUMNS`, which is
#: what the fit is measured from.
RAW_STATS: tuple[str, ...] = (
    "fgm", "fga", "ftm", "fta", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov", "pf",
)

#: The coordinates per-game noise is FITTED in. As RAW_STATS, except each `makes` column
#: is replaced by MAKES LUCK: makes minus the player's own percentage times attempts.
#:
#: Why not fit makes directly: a quasi-Poisson `phi * rate` is the wrong shape for makes.
#: Given attempts they are binomial, so their variance depends on the player's percentage
#: and a pooled phi would misprice a 60% centre against a 35% wing. In these coordinates
#: makes luck has variance `fga * p * (1 - p)` times a fitted dispersion -- which comes
#: out 0.93 for FG and 1.05 for FT, i.e. binomial, which is the check -- and it is
#: uncorrelated with attempts by construction. Makes are recovered linearly afterwards.
NOISE_COORDS: tuple[str, ...] = (
    "fga", "fgm_luck", "fta", "ftm_luck",
    "fg3m", "pts", "reb", "ast", "stl", "blk", "tov", "pf",
)

COVARIANCE_FIT_PATH = DATA_DIR / "covariance_fit.json"


@dataclass(frozen=True)
class CovarianceFit:
    """The fitted constants behind `weekly_covariance`. See `build_covariance_fit.py`."""

    #: (12,) over NOISE_COORDS. Per-game-equivalent dispersion, measured on WEEKS.
    dispersion: np.ndarray

    #: (12, 12) over NOISE_COORDS. Within-player correlation of weekly residuals.
    correlation: np.ndarray

    #: (12, 12) over RAW_STATS, per-game units squared. Error of a regressed
    #: carry-forward, net of the sampling noise in the season it is scored against.
    carry_forward_error: np.ndarray

    #: Share of the carry-forward error variance a real projection system still has.
    projection_skill: float

    #: Share of missed games that a replacement plays.
    replaceable_share: float

    #: (12, 12) over RAW_STATS, per-game units squared. The part of a LIVE projection's
    #: error that does not shrink with games -- the true rate drifting in-season. Read
    #: only by `projections/live.py`.
    drift_error: np.ndarray

    #: Root-mean-square free throws attempted per game across the population the
    #: carry-forward error was measured on. Omega's makes error is in absolute FTM, so it
    #: describes a free-throw PERCENTAGE error only at this volume; `projections/live.py`
    #: converts it to one here. None in a hand-built fit, which skips that conversion.
    reference_fta: float | None = None

    #: The prior for a player the projections do not list (section 6), or None in a fit
    #: without one -- the live layer then adds nobody. Read only by `projections/live.py`.
    unprojected: Unprojected | None = None

    @property
    def projection_error(self) -> np.ndarray:
        """(12, 12) over RAW_STATS. The error covariance of the preseason projections.
        A live-updated player carries his own instead; read `projection_errors`."""
        return self.projection_skill * self.carry_forward_error


@dataclass(frozen=True)
class Unprojected:
    """Section 6 of `build_covariance_fit.py`: what a player the projections do not list
    is, before his games say otherwise -- the average line of players a projection knows
    little about, and how far their true rates spread around it."""

    mean: np.ndarray            # (12,) per-game, over RAW_STATS
    error: np.ndarray           # (12, 12) over RAW_STATS, per-game units squared
    mpg: float
    gp: int
    reference_fta: float

    def fit(self, base: CovarianceFit) -> CovarianceFit:
        """`base` with this prior's error in Omega's place, for `live.posterior`: its
        error IS the prior's whole error, so the projection-skill share is 1."""
        return replace(base, carry_forward_error=self.error, projection_skill=1.0,
                       reference_fta=self.reference_fta)


def load_covariance_fit(path: Path | None = None) -> CovarianceFit:
    """Read the committed fit. Raises with the rebuild command if it is missing."""
    return _load_covariance_fit(str(path or COVARIANCE_FIT_PATH))


@lru_cache(maxsize=4)
def _load_covariance_fit(path: str) -> CovarianceFit:
    if not Path(path).exists():
        raise FileNotFoundError(
            f"no covariance fit at {path}. It is committed; if it is genuinely missing, "
            f"rebuild it (needs both seasons' game-log caches):\n\n"
            f"    .venv/bin/python backend/scripts/build_covariance_fit.py\n"
        )
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if tuple(raw["noise_coords"]) != NOISE_COORDS or tuple(raw["raw_stats"]) != RAW_STATS:
        # A fit laid out for a different column order would silently mis-assign every
        # number in three matrices. The names are stored precisely so this can be checked.
        raise ValueError(f"{path} was fitted for a different stat layout; rebuild it")
    return CovarianceFit(
        dispersion=np.array([raw["weekly_dispersion"][c] for c in NOISE_COORDS]),
        correlation=np.array(raw["weekly_correlation"], dtype=float),
        carry_forward_error=np.array(raw["carry_forward_error"], dtype=float),
        projection_skill=float(raw["projection_skill"]),
        replaceable_share=float(raw["replaceable_absence_share"]),
        drift_error=np.array(raw["drift_error"], dtype=float),
        reference_fta=float(raw["reference_fta"]),
        unprojected=_unprojected(raw.get("unprojected")),
    )


def _unprojected(raw: dict | None) -> Unprojected | None:
    if raw is None:
        return None
    return Unprojected(
        mean=np.array(raw["mean"], dtype=float),
        error=np.array(raw["error"], dtype=float),
        mpg=float(raw["mpg"]),
        gp=int(raw["gp"]),
        reference_fta=float(raw["reference_fta"]),
    )


@dataclass(frozen=True)
class Replacement:
    """What plays an absent player's slot during a long absence: the waiver wire.

    A per-game line and an availability, nothing more. It is a STATISTICAL stand-in for
    "whoever you pick up", in the same spirit as imputation's stand-ins, and it is never a
    reservation -- every team's injuries draw on the same notional wire.
    """

    rates: np.ndarray       # (12,) per-game, over RAW_STATS
    availability: float


@dataclass(frozen=True)
class WeeklyCovariance:
    """Per-player weekly moments of the raw box score, aligned to one player ordering."""

    person_ids: np.ndarray
    mean: np.ndarray        # (n, 12) over RAW_STATS
    cov: np.ndarray         # (n, 12, 12) over RAW_STATS

    def __len__(self) -> int:
        return len(self.person_ids)


def raw_rates(players: Sequence[PlayerProjection]) -> np.ndarray:
    """(n, 12) per-game rates over RAW_STATS."""
    return np.array(
        [[getattr(p, stat) for stat in RAW_STATS] for p in players], dtype=float
    ).reshape(len(players), len(RAW_STATS))


def projection_errors(
    players: Sequence[PlayerProjection], fit: CovarianceFit
) -> np.ndarray:
    """(n, 12, 12) over RAW_STATS: each player's projection error covariance.

    The preseason Omega for everyone, except a player the live layer has updated with
    this season's games, who carries his own (smaller) posterior. Every place the model
    uses Omega goes through here, so the two can never be applied inconsistently.
    """
    k = len(RAW_STATS)
    out = np.broadcast_to(fit.projection_error, (len(players), k, k)).copy()
    for i, p in enumerate(players):
        if p.projection_error is not None:
            out[i] = np.asarray(p.projection_error, dtype=float).reshape(k, k)
    return out


def replacement_level(
    players: Sequence[PlayerProjection], tier: Sequence[int]
) -> Replacement:
    """The average per-game line across `tier`, at the tier's MEDIAN availability.

    Median, not mean, because the tier holds a few players projected for 20-30 games --
    hurt, or not in a rotation yet -- and nobody streams an injured man into an injury
    slot. Their per-game lines still count: per game is per game.
    """
    if not len(tier):
        return Replacement(rates=np.zeros(len(RAW_STATS)), availability=0.0)
    chosen = [players[i] for i in tier]
    return Replacement(
        rates=raw_rates(chosen).mean(axis=0),
        availability=float(np.median(player_availability(chosen))),
    )


def per_game_covariance(rates: np.ndarray, fit: CovarianceFit) -> np.ndarray:
    """(n, 12, 12) over RAW_STATS: one game's box-score covariance for each player.

    Built in NOISE_COORDS, where the fitted structure is simple -- `sd_k = sqrt(phi_k *
    scale_k)` with a pooled correlation -- then mapped to RAW_STATS by the linear map
    `makes = pct * attempts + luck`. Everything here is per player, so a team's figure is
    still a plain sum.
    """
    n = rates.shape[0]
    fgm, fga, ftm, fta = rates[:, 0], rates[:, 1], rates[:, 2], rates[:, 3]
    p = np.divide(fgm, fga, out=np.zeros(n), where=fga > 0)
    q = np.divide(ftm, fta, out=np.zeros(n), where=fta > 0)

    scale = np.column_stack([fga, fga * p * (1 - p), fta, fta * q * (1 - q), rates[:, 4:]])
    sd = np.sqrt(fit.dispersion * np.clip(scale, 0.0, None))
    coord_cov = fit.correlation[None] * sd[:, :, None] * sd[:, None, :]

    # raw = T @ coords. Rows are RAW_STATS, columns NOISE_COORDS.
    T = np.zeros((n, len(RAW_STATS), len(NOISE_COORDS)))
    T[:, 0, 0], T[:, 0, 1] = p, 1.0          # fgm = p * fga + fgm_luck
    T[:, 1, 0] = 1.0                         # fga
    T[:, 2, 2], T[:, 2, 3] = q, 1.0          # ftm = q * fta + ftm_luck
    T[:, 3, 2] = 1.0                         # fta
    for k in range(4, len(RAW_STATS)):
        T[:, k, k] = 1.0
    return T @ coord_cov @ T.transpose(0, 2, 1)


def _active_week(
    rates: np.ndarray, availability: np.ndarray, fit: CovarianceFit,
    omega: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Weekly mean and covariance for a player who is NOT in a long absence.

    `G` is games played this week. With per-game noise `S`, per-game rate `r` and a
    projection error `delta` on `r` (mean zero, covariance Omega, independent of `G`):

        week      = sum of G games, each r + delta + noise
        E[week]   = E[G] r
        Cov[week] = E[G] S  +  Var[G] r r^T  +  E[G^2] Omega

    The middle term is the schedule term this module has always had, now kept as a full
    outer product -- it is the SAME random G for every stat, which is precisely the
    covariance the old per-category layer discarded. The last is new: a projection that
    is off by delta is off by G * delta that week.

    `omega` is `(n, 12, 12)`, one per player (`projection_errors`); None is the
    preseason Omega for all of them.
    """
    if omega is None:
        omega = fit.projection_error[None]
    expected, variance = games_played_moments(availability)
    eg = expected[:, None, None]
    vg = variance[:, None, None]
    S = per_game_covariance(rates, fit)
    mean = expected[:, None] * rates
    cov = (
        eg * S
        + vg * rates[:, :, None] * rates[:, None, :]
        + (eg**2 + vg) * omega
    )
    return mean, cov


def weekly_covariance(
    players: Sequence[PlayerProjection],
    *,
    replacement: Replacement | None,
    fit: CovarianceFit | None = None,
) -> WeeklyCovariance:
    """Each player's weekly box score as a mean vector and a 12x12 covariance.

    AVAILABILITY IS A MIXTURE OF TWO KINDS OF WEEK. With `a = gp/82` and `s` the fitted
    replaceable share of missed games:

        pi = (1 - a) * s                       P(this is a long-absence week)
        long-absence week   the replacement plays the slot
        ordinary week       the player plays, missing games independently at a rate
                            that makes the overall availability come out to exactly a:
                            a_active = a / (1 - pi)

    and the mixture's moments are

        mean = (1 - pi) m_p + pi m_r
        cov  = (1 - pi) C_p + pi C_r + pi (1 - pi) (m_p - m_r)(m_p - m_r)^T

    The last term is what clustering buys: a week the star is out is a whole week of the
    wire, not a game thinned off each of four weeks, and that bigger swing is real
    variance the old per-game thinning understated.

    GP UNCERTAINTY NEEDS NO TERM OF ITS OWN, and that is a result rather than an omission.
    If true availability A is unknown with mean `a`, a long-absence week is Bernoulli(A),
    and a Bernoulli whose probability is itself uncertain is just Bernoulli(E[A]) for one
    week. The forecast's error moves the season, not the week.

    `replacement=None` turns the wire off: every missed game is a zero, as before phase 14.
    """
    fit = fit or load_covariance_fit()
    rates = raw_rates(players)
    a = player_availability(players)
    omega = projection_errors(players, fit)

    if replacement is None:
        mean, cov = _active_week(rates, a, fit, omega)
    else:
        pi = (1.0 - a) * fit.replaceable_share
        active = np.divide(a, 1.0 - pi, out=np.zeros_like(a), where=pi < 1.0)
        mean_p, cov_p = _active_week(rates, active, fit, omega)
        mean_r, cov_r = _active_week(
            replacement.rates[None, :], np.array([replacement.availability]), fit
        )
        gap = mean_p - mean_r
        w = pi[:, None]
        mean = (1.0 - w) * mean_p + w * mean_r
        cov = (
            (1.0 - w)[:, :, None] * cov_p
            + w[:, :, None] * cov_r
            + (pi * (1.0 - pi))[:, None, None] * gap[:, :, None] * gap[:, None, :]
        )

    return WeeklyCovariance(
        person_ids=np.array([p.person_id for p in players], dtype=np.int64),
        mean=mean,
        cov=cov,
    )
