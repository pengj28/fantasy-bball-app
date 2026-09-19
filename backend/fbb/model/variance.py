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

ONE IMPLEMENTATION, TWO LAYERS. The static G-score layer and the live Model-B layer
both call `weekly_stats`, differing only in the `availability` argument. That is
deliberate: landmine 11 was a build where the static layer used sqrt(gp/82) and the
live layer used gp/82, so the two disagreed exactly at fragile stars and produced a
phantom positive fit-delta on injury-prone players. Sharing the function makes that
class of divergence impossible to reintroduce by editing only one side.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from ..constants import DISPERSION, GAMES_PER_WEEK, GAMES_PER_WEEK_VAR
from ..projections.schema import PlayerProjection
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
