"""The weekly variance model -- section 4.5's "single biggest pure-math error".

Both halves of that error are silent: nothing raises, the numbers just quietly get
worse, category win probabilities drift toward 0/1 and P(>= majority) goes overconfident. So
they need tests that assert on the magnitudes, not just on the plumbing.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.constants import DISPERSION, GAMES_PER_WEEK, GAMES_PER_WEEK_VAR
from backend.fbb.model.variance import (
    games_played_moments, player_availability, weekly_stats,
)
from backend.tests.conftest import make_player


def _pts(stats):
    return stats.counting_categories.index("pts")


def test_generic_playing_week_uses_the_full_schedule():
    """availability=None means a generic PLAYING week: a = 1, no durability applied."""
    expected, variance = games_played_moments(np.array([1.0]))
    assert expected[0] == pytest.approx(GAMES_PER_WEEK)
    assert variance[0] == pytest.approx(GAMES_PER_WEEK_VAR)


def test_schedule_variance_is_the_dominant_term_for_high_rate_categories():
    """Landmine 10. Omitting Var[G]*r^2 loses most of a scorer's weekly variance.

    An earlier build treated a week as ~3.4 i.i.d. Poisson games, i.e. Var = 3.4*r.
    For a 30 PPG player that is 102 against a true ~858 -- about seven eighths of the
    variance simply missing, which is what made the matchup tail overconfident and got the
    RELATIVE reliability of categories backwards.
    """
    stats = weekly_stats([make_player(pts=30.0)])
    j = _pts(stats)
    total = stats.counting_var[0, j]

    schedule_term = GAMES_PER_WEEK_VAR * 30.0**2
    per_game_term = GAMES_PER_WEEK * DISPERSION["pts"] * 30.0

    assert total == pytest.approx(schedule_term + per_game_term)
    assert schedule_term > per_game_term          # the term that used to be missing
    assert total > 5 * (3.4 * 30.0)               # vs the naive i.i.d. Poisson week


def test_dispersion_is_applied_not_assumed_poisson():
    """Points arrive in 2s and 3s: per-game variance is phi*rate, not rate."""
    stats = weekly_stats([make_player(pts=20.0)])
    j = _pts(stats)
    poisson_equivalent = GAMES_PER_WEEK * 1.0 * 20.0 + GAMES_PER_WEEK_VAR * 20.0**2
    assert stats.counting_var[0, j] > poisson_equivalent
    # phi_pts = 3.301 is FITTED and far above the literature-informed guess of 2.0.
    assert DISPERSION["pts"] > 3.0


def test_availability_thins_both_the_mean_and_the_variance():
    """Law of total variance: missing games adds variance on top of scaling it down."""
    a = np.array([0.5])
    expected, variance = games_played_moments(a)
    assert expected[0] == pytest.approx(GAMES_PER_WEEK * 0.5)
    # Var[G]*a^2 alone would be 0.148; the thinning term adds E[G]*a*(1-a) = 0.82.
    assert variance[0] > GAMES_PER_WEEK_VAR * 0.25
    assert variance[0] == pytest.approx(
        GAMES_PER_WEEK_VAR * 0.25 + GAMES_PER_WEEK * 0.5 * 0.5
    )


def test_availability_enters_the_mean_linearly():
    """Landmine 11: durability must be LINEAR in both layers. A sqrt here (or there)
    makes the static and live layers disagree exactly at fragile stars."""
    full = weekly_stats([make_player(pts=25.0)])
    half = weekly_stats([make_player(pts=25.0)], availability=0.5)
    j = _pts(full)
    ratio = half.counting_mean[0, j] / full.counting_mean[0, j]
    assert ratio == pytest.approx(0.5)
    assert ratio != pytest.approx(np.sqrt(0.5), abs=1e-3)


def test_a_player_who_never_plays_contributes_nothing():
    stats = weekly_stats([make_player(gp=0)], availability=0.0)
    assert np.all(stats.counting_mean == 0.0)
    assert np.all(stats.counting_var == 0.0)
    assert np.all(stats.pct_attempts == 0.0)


def test_percentage_variance_is_binomial_and_omits_the_schedule_term():
    """Section 4.5: a heavy or light week moves makes and attempts TOGETHER, so the
    game-count fluctuation largely cancels in the team ratio. Attempts are therefore
    held deterministic and only makes carry variance -- binomially, with no Var[G].
    """
    player = make_player(ftm=4.5, fta=5.0)
    stats = weekly_stats([player])
    j = stats.percentage_categories.index("ft_pct")

    attempts_week = GAMES_PER_WEEK * 5.0
    p = 0.9
    assert stats.pct_attempts[0, j] == pytest.approx(attempts_week)
    assert stats.pct_makes_var[0, j] == pytest.approx(attempts_week * p * (1 - p))

    # The counting formula would have added GAMES_PER_WEEK_VAR * rate^2 here.
    assert stats.pct_makes_var[0, j] < attempts_week * p * (1 - p) + 1e-9


def test_zero_attempts_is_a_real_case_not_an_error():
    """Deep-bench players genuinely project to zero free-throw attempts. They must
    score as neutral, not as nan propagating into every downstream price."""
    stats = weekly_stats([make_player(ftm=0.0, fta=0.0)])
    j = stats.percentage_categories.index("ft_pct")
    assert stats.pct_makes_var[0, j] == 0.0
    assert stats.pct_rate[0, j] == 0.0
    assert np.isfinite(stats.pct_rate).all()


def test_weekly_not_per_game_units():
    """Units discipline (landmine 9). If these came out per-game, tau would be
    numerically negligible against sigma and the G-score would silently collapse into
    a plain Z-score."""
    stats = weekly_stats([make_player(pts=20.0)])
    assert stats.counting_mean[0, _pts(stats)] == pytest.approx(GAMES_PER_WEEK * 20.0)


def test_player_availability_reads_gp_over_82():
    players = [make_player(gp=82), make_player(gp=41), make_player(gp=0)]
    assert player_availability(players) == pytest.approx([1.0, 0.5, 0.0])


def test_availability_shape_is_validated():
    with pytest.raises(ValueError, match="shape"):
        weekly_stats([make_player(), make_player()], availability=np.array([1.0]))
