"""Sampled weeks (`sim/week.py`): real box scores, with the closed form's moments.

Two contracts. Every sampled line must be a box score that could happen -- makes within
attempts, threes within makes, points exactly 2*FGM + 3PM + FTM. And the weekly moments
must be the live layer's own at fixed games, `G r` and `G S + G^2 Omega`, or the
simulator and the League Board would disagree for a reason that is not luck.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.model.variance import (
    RAW_STATS, load_covariance_fit, per_game_covariance, raw_rates,
)
from backend.fbb.sim.week import sample_weeks
from backend.tests.conftest import make_player

C = {stat: i for i, stat in enumerate(RAW_STATS)}

GUARD = make_player("Guard", fgm=8.0, fga=17.5, ftm=4.5, fta=5.2, fg3m=2.8,
                    pts=23.3, reb=4.5, ast=6.5, stl=1.2, blk=0.4, tov=2.8)
SPECIALIST = make_player("Specialist", fgm=4.2, fga=9.3, ftm=1.3, fta=1.5, fg3m=3.1,
                         pts=12.8, reb=3.1, ast=1.8, stl=0.8, blk=0.2, tov=0.7)
CENTRE = make_player("Centre", fgm=4.5, fga=6.7, ftm=2.3, fta=3.8, fg3m=0.0,
                     pts=11.3, reb=11.1, ast=1.7, stl=0.8, blk=1.5, tov=1.3)
PLAYERS = [GUARD, SPECIALIST, CENTRE]
GAMES = np.array([4, 3, 2])


@pytest.fixture(scope="module")
def sampled():
    return sample_weeks(raw_rates(PLAYERS), GAMES, 40000, np.random.default_rng(11))


def test_every_line_is_a_real_box_score(sampled):
    g = sampled.games
    assert (g >= 0).all()
    assert (g[..., C["fgm"]] <= g[..., C["fga"]]).all()
    assert (g[..., C["ftm"]] <= g[..., C["fta"]]).all()
    assert (g[..., C["fg3m"]] <= g[..., C["fgm"]]).all()
    assert (g[..., C["pts"]] == 2 * g[..., C["fgm"]] + g[..., C["fg3m"]] + g[..., C["ftm"]]).all()


def test_games_past_a_players_count_never_happen(sampled):
    # The centre plays 2 of the 4 game slots; slots 3 and 4 must be empty.
    assert not sampled.games[:, 2, 2:].any()
    assert sampled.games[:, 2, :2].any()


def test_a_player_with_no_games_scores_nothing():
    s = sample_weeks(raw_rates(PLAYERS), np.array([3, 0, 2]), 200, np.random.default_rng(0))
    assert not s.week[:, 1].any()


def test_a_stat_projected_at_zero_stays_at_zero(sampled):
    """Omega's 3PM error is one number for everyone (sd 0.38 a game). Added and clipped,
    it handed a non-shooting centre 0.6 threes a week; drawn lognormal it cannot."""
    assert not sampled.week[:, 2, C["fg3m"]].any()


def test_weekly_means_are_the_projection_times_games(sampled):
    rates = raw_rates(PLAYERS)
    week = sampled.week.astype(float)
    for j in range(len(PLAYERS)):
        for stat in ("fgm", "fga", "ftm", "fta", "reb", "ast", "stl", "blk", "tov"):
            expected = GAMES[j] * rates[j, C[stat]]
            assert week[:, j, C[stat]].mean() == pytest.approx(expected, rel=0.02, abs=0.02)
        # Threes are a share of makes, so the specialist -- 74% of his makes are threes --
        # is the case a cap would have bent. Measured -3% under the retired cap.
        expected = GAMES[j] * rates[j, C["fg3m"]]
        assert week[:, j, C["fg3m"]].mean() == pytest.approx(expected, rel=0.02, abs=0.02)


def test_weekly_spread_matches_the_closed_form(sampled):
    """sd within 10% of sqrt(G S + G^2 Omega) on every category stat a balanced guard
    records. PTS is derived from makes rather than drawn, so it inherits its variance from
    the parts; it still has to land near the fitted figure."""
    fit = load_covariance_fit()
    rates = raw_rates([GUARD])
    g = GAMES[0]
    cov = g * per_game_covariance(rates, fit)[0] + g**2 * fit.projection_error
    week = sampled.week[:, 0].astype(float)
    for stat in ("fga", "fgm", "fta", "ftm", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov"):
        assert week[:, C[stat]].std() == pytest.approx(
            np.sqrt(cov[C[stat], C[stat]]), rel=0.10
        ), stat


def test_stats_move_together_as_the_fit_says(sampled):
    """The phase 14 lesson: independent stats overstate every edge. A big-attempt week is
    a big-points week, and the size of that link is the closed form's."""
    fit = load_covariance_fit()
    rates = raw_rates([GUARD])
    g = GAMES[0]
    cov = g * per_game_covariance(rates, fit)[0] + g**2 * fit.projection_error
    model = cov / np.sqrt(np.outer(np.diag(cov), np.diag(cov)))
    sim = np.corrcoef(sampled.week[:, 0].astype(float).T)
    for a, b in (("fga", "pts"), ("reb", "ast"), ("pts", "tov"), ("fga", "ast")):
        assert sim[C[a], C[b]] == pytest.approx(model[C[a], C[b]], abs=0.08), (a, b)
    assert sim[C["fga"], C["pts"]] > 0.6


def test_one_seed_is_one_week():
    rates = raw_rates(PLAYERS)
    a = sample_weeks(rates, GAMES, 50, np.random.default_rng(5)).games
    b = sample_weeks(rates, GAMES, 50, np.random.default_rng(5)).games
    assert np.array_equal(a, b)


# -- a game under way ----------------------------------------------------------------------

def test_the_rest_of_a_game_is_a_shorter_game_not_a_scaled_one():
    """Tonight's remainder at f = 0.4 of a game: mean f r and spread sqrt(f S + f^2 Omega),
    production as a process in minutes. A whole game scaled by f has the right mean and
    the spread f sqrt(S + Omega), too narrow by about 1/sqrt(f) -- the shortcut this
    replaces."""
    f = 0.4
    fit = load_covariance_fit()
    rates = raw_rates([GUARD])
    s = sample_weeks(rates, np.array([0]), 40000, np.random.default_rng(3),
                     partial=np.array([f]))
    assert s.games.shape[2] == 1
    week = s.week[:, 0].astype(float)
    noise, omega = per_game_covariance(rates, fit)[0], fit.projection_error
    cov = f * noise + f**2 * omega
    for stat in ("fga", "fgm", "fta", "ftm", "fg3m", "pts", "reb", "ast", "stl", "tov"):
        assert week[:, C[stat]].mean() == pytest.approx(f * rates[0, C[stat]], rel=0.03)
        assert week[:, C[stat]].std() == pytest.approx(
            np.sqrt(cov[C[stat], C[stat]]), rel=0.10), stat
    scaled = f * np.sqrt(noise[C["pts"], C["pts"]] + omega[C["pts"], C["pts"]])
    assert week[:, C["pts"]].std() > 1.3 * scaled

    g = s.games
    assert (g[..., C["fgm"]] <= g[..., C["fga"]]).all()
    assert (g[..., C["fg3m"]] <= g[..., C["fgm"]]).all()
    assert (g[..., C["pts"]] == 2 * g[..., C["fgm"]] + g[..., C["fg3m"]] + g[..., C["ftm"]]).all()


def test_tonights_rest_comes_first_and_the_whole_games_after():
    rates = raw_rates(PLAYERS)
    s = sample_weeks(rates, GAMES, 20000, np.random.default_rng(4),
                     partial=np.array([0.5, 0.0, 0.0]))
    assert s.games.shape[2] == GAMES.max() + 1
    fga = s.games[:, 0, :, C["fga"]].astype(float).mean(axis=0)
    r = rates[0, C["fga"]]
    assert fga[0] == pytest.approx(0.5 * r, rel=0.05)       # slot 0: tonight's rest
    assert fga[1:5] == pytest.approx([r] * 4, rel=0.05)      # then his four whole games
    # The others have no game under way: their slots are as before.
    assert not s.games[:, 2, 2:].any()


def test_rest_and_whole_games_share_one_weeks_rate():
    """G whole games plus a remainder f are G + f games of one true rate: the closed
    form's (G + f) r and (G + f) S + (G + f)^2 Omega, the projection error counted
    once across all of them."""
    f, games = 0.5, 2
    fit = load_covariance_fit()
    rates = raw_rates([GUARD])
    s = sample_weeks(rates, np.array([games]), 40000, np.random.default_rng(5),
                     partial=np.array([f]))
    g = games + f
    cov = g * per_game_covariance(rates, fit)[0] + g**2 * fit.projection_error
    week = s.week[:, 0].astype(float)
    for stat in ("fga", "pts", "reb", "ast"):
        assert week[:, C[stat]].mean() == pytest.approx(g * rates[0, C[stat]], rel=0.02)
        assert week[:, C[stat]].std() == pytest.approx(
            np.sqrt(cov[C[stat], C[stat]]), rel=0.10), stat
