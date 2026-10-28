"""G-score invariants.

These are the tests section 13.1 asks for plus the ones guarding landmines 7, 9, 11 and
20. The recurring theme: every failure mode in this layer is SILENT. A collapsed tau
still produces a plausible-looking board; a mean-of-percentages anchor still produces a
plausible-looking board. Only an assertion on the underlying identity catches them.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from backend.fbb.constants import REFERENCE_POOL_SIZE
from backend.fbb.model.gscore import _denominator, impact, score_pool
from backend.fbb.model.imputation import replacement_tier
from backend.fbb.model.variance import weekly_stats
from backend.fbb.settings import ALL_CATEGORIES, get_settings, reset_settings, update_settings
from backend.tests.conftest import make_player, spread_pool


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


def test_reference_pool_gscores_average_to_zero():
    """Section 13.1's first listed invariant. The reference pool defines "average", so
    by construction the average player in it must score 0 in every category."""
    scored = score_pool(spread_pool())
    reference = scored.gscores[scored.anchors.reference_index]
    assert reference.mean(axis=0) == pytest.approx(np.zeros(len(scored.categories)), abs=1e-9)


def test_percentage_impact_is_exactly_centered_by_volume_weighting():
    """The identity that forces pbar to be volume-weighted (section 4.4).

        sum_q a_q*(p_q - pbar) = sum_q makes_q - pbar * sum_q attempts_q = 0

    holds if and only if pbar = sum(makes)/sum(attempts). It is not a rounding
    coincidence -- it is why the percentage G-scores need no centering term.
    """
    scored = score_pool(spread_pool())
    values, _ = impact(scored.weekly, scored.anchors)
    ref = values[scored.anchors.reference_index]
    assert ref.sum(axis=0) == pytest.approx(np.zeros(ref.shape[1]), abs=1e-9)


def test_a_mean_of_percentages_anchor_would_not_be_centered():
    """The negative half of the test above: show the identity is specific to volume
    weighting, so nobody "simplifies" pbar into a plain average later."""
    players = spread_pool()
    scored = score_pool(players)
    weekly = scored.weekly
    idx = scored.anchors.reference_index
    j = weekly.percentage_categories.index("fg_pct")

    naive_pbar = weekly.pct_rate[idx, j].mean()        # mean of per-player percentages
    scaled = weekly.pct_attempts[idx, j] / scored.anchors.mean_attempts[j]
    naive_impact = scaled * (weekly.pct_rate[idx, j] - naive_pbar)

    volume_weighted, _ = impact(weekly, scored.anchors)
    # The comparison is scale-free on purpose: the volume-weighted anchor centres to
    # float noise, the naive one leaves a residual many orders of magnitude larger.
    # How large depends on how wide the pool's percentage spread is, so assert on the
    # gap between the two rather than on an absolute figure.
    assert abs(volume_weighted[idx, j].sum()) < 1e-9
    assert abs(naive_impact.sum()) > 1e6 * abs(volume_weighted[idx, j].sum())
    assert scored.anchors.pool_pct[j] != pytest.approx(naive_pbar)


def test_volume_decides_how_much_a_percentage_shooter_matters():
    """Section 4.4's consequence, stated as a requirement: a 90% FT shooter at 2 FTA is
    roughly neutral; the same shooter at 9 FTA is category-defining."""
    pool = spread_pool()
    low = make_player("Low Volume", ftm=1.8, fta=2.0)
    high = make_player("High Volume", ftm=8.1, fta=9.0)
    scored = score_pool([*pool, low, high])

    j = scored.category_index("ft_pct")
    g_low = scored.gscores[-2, j]
    g_high = scored.gscores[-1, j]

    assert g_high > 4 * g_low
    assert abs(g_low) < 0.5                # same 90% rate, but nearly no leverage


def test_turnovers_are_negated():
    """Fewer turnovers must score POSITIVE. Every sign flip lives at a named step."""
    pool = spread_pool()
    careful = make_player("Careful", tov=0.5)
    careless = make_player("Careless", tov=5.0)
    scored = score_pool([*pool, careful, careless])

    j = scored.category_index("tov")
    assert scored.gscores[-2, j] > 0 > scored.gscores[-1, j]


def test_gscore_reduces_to_zscore_when_week_to_week_noise_vanishes():
    """The defining relationship: Z-score is the tau = 0 special case. G-scores differ
    from Z-scores only by down-weighting categories that swing week to week."""
    sd = np.array([2.0, 5.0])
    assert _denominator(sd, np.zeros(2), kappa=1.077) == pytest.approx(sd)
    inflated = _denominator(sd, np.array([1.0, 1.0]), kappa=1.077)
    assert np.all(inflated > sd)


def test_week_to_week_noise_is_not_negligible_against_player_spread():
    """Landmine 9, as a magnitude assertion. If units ever slip to season totals, tau^2
    becomes numerically invisible next to sigma^2 and the G-score silently degrades
    into a Z-score with nothing raising. On a realistic pool tau must MATTER."""
    scored = score_pool(spread_pool())
    anchors = scored.anchors
    kappa = get_settings().kappa
    ratio = np.sqrt(anchors.counting_sd**2 + kappa * anchors.counting_tau2) / anchors.counting_sd
    assert np.all(ratio > 1.1)             # every category meaningfully inflated


def test_bootstrap_lifts_the_reference_above_the_full_pool():
    """Landmine 7. Scoring the full pool against its own mean includes garbage-time
    players, drags the "average player" down and miscalibrates replacement badly. The
    bootstrap re-anchors on the top 200, which must raise the bar."""
    players = spread_pool(400)
    scored = score_pool(players)

    full_pool_mean = scored.weekly.counting_mean.mean(axis=0)
    bootstrapped_mean = scored.anchors.counting_mean

    j = scored.weekly.counting_categories.index("pts")
    assert bootstrapped_mean[j] > full_pool_mean[j]
    assert len(scored.anchors.reference_index) == REFERENCE_POOL_SIZE

    # And the practical consequence: fewer players clear the (higher) bar.
    assert (scored.aggregate > 0).sum() < len(players) / 2


def test_reference_pool_is_the_top_of_the_board():
    scored = score_pool(spread_pool(300))
    ranked = np.argsort(-scored.aggregate)[:REFERENCE_POOL_SIZE]
    overlap = len(set(ranked.tolist()) & set(scored.anchors.reference_index.tolist()))
    # One bootstrap pass settles; the spec notes the fringe is insensitive to which
    # exact players anchor the statistics, so near-total overlap is the expectation.
    assert overlap > 0.95 * REFERENCE_POOL_SIZE


def test_durability_is_applied_once_and_linearly():
    """Landmine 11. Availability is never inside the G-score, enters the season value
    linearly (never sqrt), and a player at full health is worth exactly his aggregate."""
    pool = spread_pool()
    lines = [make_player(f"GP {gp}", gp=gp, pts=25.0) for gp in (82, 54, 27)]
    scored = score_pool([*pool, *lines])
    agg, value, a = (x[-3:] for x in (scored.aggregate, scored.baseline_value,
                                      scored.availability))

    # Identical stat lines, so identical G-scores: availability is NOT inside them.
    assert agg == pytest.approx(np.full(3, agg[0]))
    assert value[0] == pytest.approx(agg[0])
    # Affine in a: equal slope between any two availabilities. sqrt would bend it.
    slope = np.diff(value) / np.diff(a)
    assert slope[0] == pytest.approx(slope[1])


def test_a_missed_game_is_not_filled_by_an_average_player():
    """The bug `aggregate * a` had. It filled every missed game with a G = 0 player --
    the reference pool's average, far better than the wire -- so a below-average line got
    BETTER the more games it missed, and a 10-game player outranked a 75-game one with a
    stronger line. Missing games must cost a rostered-quality player, whatever his sign."""
    pool = spread_pool()
    scored = score_pool(pool)
    below_average = int(np.flatnonzero(scored.aggregate < 0)[0])
    healthy = replace(pool[below_average], gp=82, person_id=900_001, name="Healthy")
    hurt = replace(pool[below_average], gp=10, person_id=900_002, name="Hurt")

    rescored = score_pool([*pool, healthy, hurt])
    assert rescored.aggregate[-1] < 0
    assert rescored.baseline_value[-1] < rescored.baseline_value[-2]


def test_the_live_layer_backs_an_absence_with_the_same_wire():
    """One tier, chosen once. If the live layer picked its own, the two layers would value
    the same absence differently -- the disagreement landmine 11 is about."""
    scored = score_pool(spread_pool())
    settings = get_settings()
    assert len(scored.wire_tier) == settings.teams
    assert replacement_tier(SimpleNamespace(scored=scored)) == tuple(scored.wire_tier)


def test_a_pool_too_small_to_reach_the_wire_values_missed_games_as_empty():
    scored = score_pool(spread_pool(100))
    assert len(scored.wire_tier) == 0
    assert np.isfinite(scored.baseline_value).all()


def test_aggregate_is_the_sum_of_the_category_scores():
    scored = score_pool(spread_pool())
    assert scored.aggregate == pytest.approx(scored.gscores.sum(axis=1))


def test_categories_are_read_from_settings_at_call_time():
    """The repo's architectural rule. Drop a category in the settings tab and the next
    scoring pass must reflect it without a restart."""
    players = spread_pool()
    # Against the LIVE setting, not `ALL_CATEGORIES` -- that tuple is the validation
    # universe and carries `pf`/`fgmi`, which the league stopped scoring on 2026-09-22.
    # Asserting the two are equal is the same conflation that made a fresh install price
    # an eleven-category league.
    assert score_pool(players).categories == get_settings().categories

    update_settings(categories=("pts", "reb", "ast"))
    scored = score_pool(players)
    assert scored.categories == ("pts", "reb", "ast")
    assert scored.gscores.shape[1] == 3


def test_percentage_scores_survive_a_player_who_never_shoots():
    """A zero-attempt player must land at exactly neutral, not nan."""
    pool = spread_pool()
    ghost = make_player("Ghost", fgm=0.0, fga=0.0, ftm=0.0, fta=0.0)
    scored = score_pool([*pool, ghost])
    assert np.isfinite(scored.gscores).all()
    assert scored.gscores[-1, scored.category_index("ft_pct")] == pytest.approx(0.0)


def test_scoring_the_real_pool_puts_the_right_players_on_top():
    """Section 13.4's eyeball check, as an assertion. Nothing about the math guarantees
    this -- it is the end-to-end sanity that caught three bugs formulas could not."""
    from backend.fbb.projections.pool import load_pool

    pool = load_pool()
    scored = score_pool(pool.players)
    top = [scored.players[i].name for i in np.argsort(-scored.baseline_value)[:5]]
    assert "Nikola Jokic" in top
    assert "Shai Gilgeous-Alexander" in top
    assert "Victor Wembanyama" in top
