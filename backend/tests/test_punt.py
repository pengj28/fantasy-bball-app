"""The punt ensemble: viability, slope normalisation, blending, opponent inference.

Two tests here carry the phase. `test_end_state_fit_is_not_mechanically_anti_punt`
demonstrates landmine 6 by computing BOTH evaluations side by side and showing they
disagree in the way the spec says they must. `test_punt_marginals_are_rescaled_...`
covers landmine 5, which silently underbid an entire board and left $150 unspent.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.constants import (
    PUNT_TEMPERATURE_HIGH, PUNT_TEMPERATURE_LOW, VIABILITY_FIT_WEIGHT,
    VIABILITY_REST_WEIGHT,
)
from backend.fbb.league.events import DraftLog, Purchase
from backend.fbb.league.state import Draft, derive
from backend.fbb.model.imputation import opponent_weights, project_rosters
from backend.fbb.model.marginal import live_contributions, undrafted_candidates
from backend.fbb.model.numerics import safe_zscore, softmax
from backend.fbb.model.punt import (
    BALANCED, STRATEGIES, Strategy, active_menu, blend_temperature,
    infer_opponent_strategy,
    punt_ensemble,
)
from backend.fbb.model.winprob import category_moments, matchup_grid, negated_mask
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import get_settings, reset_settings


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def board():
    return static_board()


@pytest.fixture
def draft(tmp_path):
    return Draft(DraftLog(tmp_path / "draft_log.jsonl"))


def _worst_at(board, category, *, among=60, count=3):
    """The most negative G-scores in `category` among the top `among` players.

    Chosen programmatically rather than by name so the test survives a re-saved
    projections file with a different player pool.
    """
    order = np.argsort(-board.scored.baseline_value)[:among]
    column = board.scored.category_index(category)
    return sorted(order, key=lambda i: board.scored.gscores[i, column])[:count]


def _current_roster_fit(board, state, team, strategy):
    """P(>=T of contested) at the CURRENT projected roster -- the anti-punt evaluation
    the spec says must NOT be used. Reproduced here only so a test can compare."""
    layout = live_contributions(board)
    projection = project_rosters(board, state)
    opponents = projection.opponents_of(team)

    mine = layout.totals(projection.teams[team].lineup)
    theirs = np.stack([layout.totals(o.lineup) for o in opponents])
    mu_a, cov_a = category_moments(mine, layout)
    mu_b, cov_b = category_moments(theirs, layout)
    grid = matchup_grid(mu_a, cov_a, mu_b, cov_b, negated_mask(layout.categories))
    mask = np.array([c in set(strategy.punts) for c in layout.categories], dtype=bool)
    weights = opponent_weights(np.array([o.strength for o in opponents]))
    return float((grid.matchup(mask) * weights).sum())


# -- the menu ------------------------------------------------------------------

def test_the_menu_is_single_and_double_punts_only():
    """Research consensus is to stop at ~3 conceded categories; the menu never reaches
    it. Menu contents are a named tuning knob, but its SHAPE is a design decision."""
    assert STRATEGIES[0] is BALANCED and BALANCED.punts == ()
    assert all(len(s.punts) <= 2 for s in STRATEGIES)
    assert len({s.name for s in STRATEGIES}) == len(STRATEGIES)
    assert len({s.punts for s in STRATEGIES}) == len(STRATEGIES)


def test_viability_weights_keep_the_stated_invariant():
    """FIT + 2*REST = 1. Roster fit is the only component that is a function of YOUR
    roster, so it must not be outvoted by the two roster-agnostic ones."""
    assert VIABILITY_FIT_WEIGHT + 2 * VIABILITY_REST_WEIGHT == pytest.approx(1.0)
    assert VIABILITY_FIT_WEIGHT > 2 * VIABILITY_REST_WEIGHT


def test_contested_is_the_complement_of_punts():
    strategy = Strategy("Punt FT%+TO", ("ft_pct", "tov"))
    contested = strategy.contested(("fg_pct", "ft_pct", "pts", "tov"))
    assert contested == ("fg_pct", "pts")


# -- LANDMINE 6: end-state fit, not current-roster fit -------------------------

def test_end_state_fit_is_not_mechanically_anti_punt(board, draft):
    """The phase's headline test.

    Evaluating P(>=T) with punted categories zeroed AT A FIXED CURRENT ROSTER can only
    lower the number, so Balanced wins on that component always -- the standings drift
    instead of committing. Evaluating at a strategy-consistent END STATE lets a build's
    future picks count, which is where a punt's upside actually lives.

    Built on a roster of elite big men with dreadful free-throw shooting: the archetypal
    Punt FT% start. The two evaluations must disagree, and in a specific direction.
    """
    for index in _worst_at(board, "ft_pct"):
        player = board.scored.players[index]
        draft.record(player.person_id, "Me", int(round(float(board.market_price[index]))))

    state = draft.state()
    assert state.team("Me").unfilled > 0, "end state only differs while slots remain"

    ensemble = punt_ensemble(board, state, "Me", undrafted_candidates(board, state)[:80])
    standings = ensemble.by_name()

    current = {
        name: _current_roster_fit(board, state, "Me", s.strategy)
        for name, s in standings.items()
    }
    end_state = {name: s.roster_fit for name, s in standings.items()}

    # The failure mode, reproduced: at a fixed roster, Balanced dominates.
    assert max(current, key=current.get) == "Balanced"

    # The mechanism, stated as the comparison that actually matters. Every build scores
    # better at its own end state than at the generic projected roster -- Balanced
    # included, since its end-state fills are the best affordable players rather than
    # price-matched stand-ins. What distinguishes a punt is that it gains MORE, because
    # its upside lives in picks that only a strategy-consistent completion can make.
    punts = [name for name in end_state if name != "Balanced"]
    best_punt = max(punts, key=lambda n: end_state[n] - current[n])
    assert (end_state[best_punt] - current[best_punt]
            > 2 * (end_state["Balanced"] - current["Balanced"]))

    # And it has to close most of Balanced's mechanical head start, not merely dent it.
    #
    # THIS USED TO ASSERT A SIGN FLIP -- that some punt overtook Balanced outright. That
    # held at `contributors = 7` and stopped holding when phase 12's S3 set
    # `contributors = roster_spots`: on THIS fixture the end state now closes 73% of
    # Balanced's lead (+0.0463 -> +0.0127) instead of 625% of it. The sign flip was
    # always incidental to what the test is named for, and it was fixture-deep: the
    # winning build here was "Punt 3PM" even at 7, never the Punt FT% the roster was
    # built to suggest. What is NOT incidental is that punts gain several times more,
    # which is asserted above and got STRONGER, and that the real board still commits to
    # a punt, which the test below asserts directly.
    current_gap = current["Balanced"] - max(current[n] for n in punts)
    end_gap = end_state["Balanced"] - max(end_state[n] for n in punts)
    assert end_gap < 0.5 * current_gap


def test_the_real_board_keeps_a_punt_in_contention_at_pick_zero(board):
    """The operational form of the test above, on real projections rather than a fixture.

    A punt ensemble that collapses onto Balanced is an ensemble that never commits, which
    is the failure phase 4 exists to prevent. Kept separate because it is a property of
    THIS pool rather than of the mechanism.

    THIS USED TO ASSERT THAT A PUNT LEADS. That was written for an eleven-category board
    where punting got ~7x stronger (finding 7), and after the league went back to nine it
    held by a hair: Punt REB 0.1592 against Balanced 0.1583. MODEL_BRIEF §20.28's
    durability fix tipped it -- Balanced 0.1691, Punt FT% 0.1510 -- which matches the
    harness, where the ensemble picks Balanced in 86% of drafts (§23.6). What the test is
    for is that a punt stays a live option, so that is what it now asserts.
    """
    ensemble = punt_ensemble(board, derive(()), "Me", undrafted_candidates(board, derive(())))
    standings = ensemble.by_name()
    best_punt = max((s for s in standings.values() if s.strategy.punts),
                    key=lambda s: s.weight)
    assert best_punt.weight > 0.8 * standings["Balanced"].weight, (
        f"best punt {best_punt.strategy.name} carries {best_punt.weight:.4f} against "
        f"Balanced {standings['Balanced'].weight:.4f}: the ensemble has collapsed"
    )


def test_end_state_equals_current_only_when_the_roster_is_full(board, draft):
    """A consequence worth knowing: with no slots left there are no future picks to
    differentiate builds, so the two evaluations necessarily coincide. Strategy
    standings are meaningless at a full roster -- there is nothing left to buy."""
    for index in undrafted_candidates(board, derive(()))[: get_settings().roster_spots]:
        player = board.scored.players[index]
        draft.record(player.person_id, "Me", 1)

    state = draft.state()
    assert state.team("Me").unfilled == 0

    standings = punt_ensemble(board, state, "Me", []).by_name()
    for name, standing in standings.items():
        assert standing.roster_fit == pytest.approx(
            _current_roster_fit(board, state, "Me", standing.strategy)
        )


# -- LANDMINE 5: slope normalisation -------------------------------------------

def test_punt_marginals_are_rescaled_before_blending(board):
    """Conceding categories flattens the P(>=T) tail, so punt marginals live on a
    smaller scale. Blending them raw deflates the ensemble's LEVEL below the Balanced
    values every other team is priced with, and the whole board gets underbid.

    PHASE 14 CHANGED WHAT "FLATTENS" MEANS, and this test used to assert the old answer.
    With independent categories every single punt cost the same by symmetry -- each factor
    was exactly 1.125 at pick 0, each double 1.5 -- so "every punt is scaled UP" held as an
    identity. With correlated categories the cost depends on WHICH category goes. Measured
    at pick 0:

        Punt PTS 0.988   Punt REB 1.005   Punt 3PM 1.026   Punt FT% 1.088   Punt TO 1.229
        Punt FG%+AST 1.212   Punt FT%+TO 1.408

    PTS loads hardest on the shared factor, so its wins were largely redundant with the
    other counting stats and conceding it barely flattens the tail; TO moves AGAINST them,
    so conceding it flattens it most. A factor a hair under 1 is that redundancy, not a
    deflation bug. What still has to hold: Balanced is the anchor, nothing is rescaled
    by enough to bend the board, and conceding two costs more than conceding one."""
    state = derive(())
    candidates = undrafted_candidates(board, state)[:60]
    ensemble = punt_ensemble(board, state, "Me", candidates)

    by_name = ensemble.by_name()
    assert by_name["Balanced"].normalization == pytest.approx(1.0)
    singles = [s.normalization for s in ensemble.standings if len(s.strategy.punts) == 1]
    doubles = [s.normalization for s in ensemble.standings if len(s.strategy.punts) == 2]
    for factor in singles + doubles:
        assert 0.95 < factor < 2.0
    assert min(doubles) > float(np.mean(singles))
    # And the correlation is doing work: under independence these would all be equal.
    assert max(singles) - min(singles) > 0.05


def test_slope_normalisation_stays_in_a_bounded_band(board, draft):
    """The spec measured this rather than assuming it: as a build commits, the factor
    dips and recovers, staying in a narrow band. What must NOT happen is runaway
    inflation, which would make a committed punt bid the board up without limit."""
    punt = next(s for s in STRATEGIES if s.name == "Punt FT%+TO")
    columns = [board.scored.category_index(c)
               for c in punt.contested(board.scored.categories)]
    build_score = board.scored.gscores[:, columns].sum(axis=1)

    factors = []
    for _ in range(get_settings().roster_spots):
        state = draft.state()
        affordable = [
            i for i in undrafted_candidates(board, state)
            if board.market_price[i] <= state.team("Me").max_bid
        ]
        pick = max(affordable, key=lambda i: build_score[i])
        player = board.scored.players[pick]
        draft.record(player.person_id, "Me", int(round(float(board.market_price[pick]))))

        ensemble = punt_ensemble(board, draft.state(), "Me", [])
        factors.append(ensemble.by_name()["Punt FT%+TO"].normalization)

    assert all(0.5 < f < 2.0 for f in factors), factors
    assert max(factors) / min(factors) < 2.0        # no runaway


def test_normalised_marginals_are_the_raw_ones_times_the_factor(board):
    """Section 6 says to expose the NORMALISED per-strategy marginals, so the UI can
    show per-build chips instead of a silent bend."""
    from backend.fbb.model.marginal import marginal_values

    state = derive(())
    candidates = undrafted_candidates(board, state)[:40]
    ensemble = punt_ensemble(board, state, "Me", candidates)
    raw = marginal_values(
        board, state, "Me", candidates,
        excluded=[s.strategy.punts for s in ensemble.standings],
    ).values

    factors = np.array([s.normalization for s in ensemble.standings])
    assert ensemble.normalized == pytest.approx(raw * factors[:, None])


def test_the_blend_is_the_weighted_sum_of_the_normalised_marginals(board):
    state = derive(())
    candidates = undrafted_candidates(board, state)[:40]
    ensemble = punt_ensemble(board, state, "Me", candidates)
    weights = np.array([s.weight for s in ensemble.standings])
    assert ensemble.blended == pytest.approx(weights @ ensemble.normalized)


# -- the temperature-annealed blend --------------------------------------------

def test_temperature_anneals_from_high_to_low():
    assert blend_temperature(0.0) == pytest.approx(PUNT_TEMPERATURE_HIGH)
    assert blend_temperature(1.0) == pytest.approx(PUNT_TEMPERATURE_LOW)
    assert blend_temperature(0.5) == pytest.approx(
        (PUNT_TEMPERATURE_HIGH + PUNT_TEMPERATURE_LOW) / 2
    )
    assert blend_temperature(-1.0) == pytest.approx(PUNT_TEMPERATURE_HIGH)
    assert blend_temperature(5.0) == pytest.approx(PUNT_TEMPERATURE_LOW)


def test_the_blend_is_near_uniform_early(board):
    """High temperature early: you do not know your build yet, so the board stays
    balanced rather than committing on one pick's worth of evidence."""
    ensemble = punt_ensemble(board, derive(()), "Me", [])
    weights = np.array([s.weight for s in ensemble.standings])

    assert weights.sum() == pytest.approx(1.0)
    assert ensemble.temperature == pytest.approx(PUNT_TEMPERATURE_HIGH)
    assert weights.max() / weights.min() < 3.0


def test_lower_temperature_concentrates_the_blend():
    """The mechanism, on the pure function: the same viability scores concentrate hard
    once the temperature drops."""
    viability = np.array([2.0, 1.0, 0.0, -1.0])
    early = softmax(viability / PUNT_TEMPERATURE_HIGH)
    late = softmax(viability / PUNT_TEMPERATURE_LOW)
    assert late.max() > early.max()
    assert int(np.argmax(early)) == int(np.argmax(late)) == 0


# -- the manual punt lock ------------------------------------------------------

def test_a_lock_keeps_only_supersets_and_renormalises(board):
    """The manual overlay and the ensemble are the SAME mechanism: a lock is a hard
    filter on the menu, not a separate override path. Locking {TO} keeps both Punt TO
    and Punt FT%+TO."""
    ensemble = punt_ensemble(board, derive(()), "Me", [], locked=("tov",))
    names = {s.strategy.name for s in ensemble.standings}

    # Every build whose punt set CONTAINS turnovers, derived from the ACTIVE menu rather
    # than listed -- adding a strategy to the menu should not break this test. It has to
    # be `active_menu()` and not `STRATEGIES`: the superset carries eleven-category builds
    # like Punt TO+PF, which concede a category this league no longer scores and are
    # filtered out before the lock is applied.
    expected = {s.name for s in active_menu() if "tov" in s.punts}
    assert names == expected
    assert {"Punt TO", "Punt FT%+TO"} <= names
    assert sum(s.weight for s in ensemble.standings) == pytest.approx(1.0)


def test_an_impossible_lock_raises(board):
    """Better to say so than to silently price the board with a build the user rejected."""
    with pytest.raises(ValueError, match="no strategy in the menu"):
        punt_ensemble(board, derive(()), "Me", [], locked=("stl", "blk", "reb"))


def test_a_lock_still_normalises_against_balanced(board):
    """Even when the lock filters Balanced out of the menu. Balanced is the scale every
    OTHER team in the league is priced with, so anchoring to a surviving punt build
    instead would bend the whole board relative to the room."""
    ensemble = punt_ensemble(board, derive(()), "Me", [], locked=("tov",))
    assert all(s.strategy.name != "Balanced" for s in ensemble.standings)
    assert all(s.normalization > 1.0 for s in ensemble.standings)


# -- opponent build inference --------------------------------------------------

def test_an_opponent_with_too_few_picks_is_priced_as_balanced(board, draft):
    """An early roster looks like every build at once."""
    assert infer_opponent_strategy(board, derive(()), "Team 2") is BALANCED

    index = undrafted_candidates(board, derive(()))[0]
    draft.record(board.scored.players[index].person_id, "Team 2", 1)
    assert infer_opponent_strategy(board, draft.state(), "Team 2") is BALANCED


def test_a_committed_opponent_is_recognised(board, draft):
    """A team that has visibly conceded free throws will not bid like one that has not."""
    for index in _worst_at(board, "ft_pct", count=4):
        draft.record(board.scored.players[index].person_id, "Team 2", 1)

    inferred = infer_opponent_strategy(board, draft.state(), "Team 2")
    assert "ft_pct" in inferred.punts


def test_inference_uses_real_picks_only(board, draft):
    """Never imputed stand-ins -- those are generic by construction and would wash the
    signal out. A team with 3 real picks and 6 stand-ins must be judged on the 3."""
    for index in _worst_at(board, "ft_pct", count=3):
        draft.record(board.scored.players[index].person_id, "Team 2", 1)

    state = draft.state()
    assert len(state.team("Team 2").purchases) == 3
    assert project_rosters(board, state).teams["Team 2"].standins  # stand-ins exist
    assert "ft_pct" in infer_opponent_strategy(board, state, "Team 2").punts


def test_a_roster_of_high_usage_stars_reads_as_punt_to(board, draft):
    """A finding, not a quirk. The spec records that TOV's G-score correlates strongly
    negatively with the sum of every other category's (r = -0.5 to -0.8), because the
    players who fill up the other eight categories are the high-usage ones who also turn
    it over. So a roster of the five best players in the pool genuinely does look like a
    turnover punt, and inferring that is correct rather than noise -- those teams really
    will not bid like a team protecting its TOV.

    Worth pinning because it means Punt TO is inferred more often than any other build,
    which is exactly why `VIABILITY_FIT_WEIGHT` keeps the roster-agnostic components from
    outvoting roster fit in the ensemble.
    """
    for index in undrafted_candidates(board, derive(()))[:5]:
        draft.record(board.scored.players[index].person_id, "Team 2", 1)
    assert "tov" in infer_opponent_strategy(board, draft.state(), "Team 2").punts


def test_the_margin_gates_the_inference(board, draft, monkeypatch):
    """Nothing gets crowned without clearing Balanced by a real margin. Raise the bar
    high enough and even a strongly-signalled roster stays Balanced."""
    for index in undrafted_candidates(board, derive(()))[:5]:
        draft.record(board.scored.players[index].person_id, "Team 2", 1)
    state = draft.state()
    assert infer_opponent_strategy(board, state, "Team 2") is not BALANCED

    monkeypatch.setattr("backend.fbb.model.punt.OPPONENT_FIT_MARGIN", 1e9)
    assert infer_opponent_strategy(board, state, "Team 2") is BALANCED


# -- remaining supply ----------------------------------------------------------

def test_supply_shrinks_as_the_board_empties(board, draft):
    spots = get_settings().roster_spots
    before = punt_ensemble(board, derive(()), "Me", []).by_name()["Balanced"].supply
    # Spread across teams: one roster cannot absorb two rosters' worth of players.
    for n, index in enumerate(undrafted_candidates(board, derive(()))[: spots * 2]):
        draft.record(
            board.scored.players[index].person_id, f"Team {2 + n // spots}", 1
        )
    after = punt_ensemble(board, draft.state(), "Me", []).by_name()["Balanced"].supply
    assert after < before


def test_a_narrower_build_has_less_supply_to_draw_on(board):
    standings = punt_ensemble(board, derive(()), "Me", []).by_name()
    assert standings["Balanced"].supply > standings["Punt FT%"].supply
    assert standings["Punt FT%"].supply > standings["Punt FT%+TO"].supply


# -- numerics: the float-dust regression ---------------------------------------

def test_contestedness_is_exactly_zero_in_a_symmetric_league(board):
    """A REGRESSION TEST for a real bug.

    At pick 0 all 16 projected teams are bitwise identical, so no category is more or
    less contested than any other and every contestedness score must be exactly 0. But
    `values.std(axis=0)` does NOT return zero on identical data -- NumPy's strided-axis
    reduction leaves ~1e-14 residuals -- so a `spread > 0` guard passed on float dust,
    the division turned it into +/-1 z-scores, and those fed the viability score at
    weight 0.15. Plausible-looking numbers, wrong for a structural reason, at exactly the
    state every draft starts from.
    """
    ensemble = punt_ensemble(board, derive(()), "Me", [])
    assert all(s.contestedness == 0.0 for s in ensemble.standings)


def test_safe_zscore_treats_reduction_dust_as_no_spread():
    """The underlying hazard, isolated."""
    identical = np.tile(np.array([0.5, 36.112, 110.0]), (16, 1))
    assert identical.std(axis=0).max() > 0          # the dust is really there
    assert np.all(safe_zscore(identical, axis=0) == 0.0)


def test_safe_zscore_still_scores_real_spread():
    values = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    z = safe_zscore(values)
    assert z.mean() == pytest.approx(0.0)
    assert z.std() == pytest.approx(1.0)
    assert z[0] < 0 < z[-1]


def test_safe_zscore_handles_empty_input():
    assert safe_zscore(np.zeros(0)).shape == (0,)


def test_opponent_weights_survive_identical_strengths(board):
    """The same hazard would hand one arbitrary team the entire top-team prior."""
    weights = opponent_weights(np.full(15, 6.047))
    assert weights == pytest.approx(np.full(15, 1 / 15))


# -- the ensemble is not a second engine ---------------------------------------

def test_the_ensemble_reuses_model_b(board):
    """Section 6: a punt strategy is one `excluded_categories` argument. Balanced's
    normalised marginals must equal a plain Model-B call, since its factor is 1."""
    from backend.fbb.model.marginal import marginal_values

    state = derive(())
    candidates = undrafted_candidates(board, state)[:40]
    ensemble = punt_ensemble(board, state, "Me", candidates)
    plain = marginal_values(board, state, "Me", candidates).values[0]

    balanced_row = next(
        i for i, s in enumerate(ensemble.standings) if s.strategy is BALANCED
    )
    assert ensemble.normalized[balanced_row] == pytest.approx(plain)


def test_an_empty_candidate_list_still_produces_standings(board):
    """Strategy standings are a panel in their own right, not a by-product of pricing."""
    ensemble = punt_ensemble(board, derive(()), "Me", [])
    assert len(ensemble.standings) == len(active_menu())
    assert ensemble.blended.shape == (0,)


# -- the menu follows the category set -----------------------------------------

def test_the_menu_drops_builds_that_concede_an_unscored_category():
    """A build punting something the league does not score IS Balanced, and a duplicate
    of Balanced in the menu is not harmless -- the two split the viability softmax, so
    Balanced's blend weight is halved by a copy of itself and every price moves."""
    nine = ("fg_pct", "ft_pct", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov")
    menu = active_menu(categories=nine)

    assert all(set(s.punts) <= set(nine) for s in menu)
    assert {s.name for s in menu if s.punts} == {
        "Punt FT%", "Punt 3PM", "Punt TO", "Punt REB", "Punt PTS",
        "Punt FT%+TO", "Punt FG%+AST",
    }
    # `Punt FG%` and `Punt AST` were dropped 2026-09-23 on 95% intervals lying entirely
    # below zero (section 20.14). The single punts are gone; the DOUBLE that concedes both
    # stays, because its own interval straddles zero and that is not a conviction.
    #
    # Re-measured at 20x7 on 2026-09-28: `Punt AST` is still convicted, -0.0207 CI
    # [-0.0374, -0.0040], but `Punt FG%` FLIPPED SIGN to +0.0180 CI [+0.0027, +0.0334].
    # It stays out because it fails the menu's sd rule, not because it is convicted -- so
    # this assertion is pinning a live curation decision, not a permanent fact about the
    # build. See `punt.py` for the record.
    assert "Punt FG%" not in {s.name for s in menu}
    assert "Punt AST" not in {s.name for s in menu}
    assert "Punt FG%+AST" in {s.name for s in menu}
    # `Punt REB` added 2026-09-28 and PROVISIONAL: +0.0935 CI [+0.0600, +0.1270] at 20x7,
    # second of eleven and the only non-menu build clearing both the CI and the sd rule.
    # It comes back out if the paired harness A/B does not support it, so this line is
    # expected to change in whichever direction that measurement points.
    assert "Punt REB" in {s.name for s in menu}
    # No two builds concede the same set -- the duplicate-Balanced failure, generalised.
    punt_sets = [frozenset(s.punts) for s in menu]
    assert len(punt_sets) == len(set(punt_sets))


def test_opponent_inference_never_crowns_an_unscored_build():
    """A bug that already happened, and it was hiding behind `sorted` being stable.

    `contested()` cannot subtract a category the league does not score, so at nine
    categories `Punt FG%+FGMI` concedes exactly what `Punt FG%` concedes and the two tie
    on every roster. While `Punt FG%` was on the menu it won those ties by position, and
    `infer_opponent_strategy` defaulting to the raw `STRATEGIES` superset looked harmless.
    Dropping `Punt FG%` (section 20.14) handed the tie to the eleven-category twin, whose
    punt set contains `fgmi` -- and `exclusion_masks` raised on it in the middle of a
    simulated auction, which is where it was found.

    The roster is CONSTRUCTED to provoke it rather than hoping a fixture will: greedily
    pick the four players that most favour `Punt FG%+FGMI` over every rival build. On a
    roster picked any other way the unfiltered menu behaves, which is exactly how this
    survived.
    """
    nine = get_settings().categories
    assert "fgmi" not in nine and "pf" not in nine
    board = static_board()
    teams = list(get_settings().team_names)
    cats = list(board.scored.categories)
    gscores = board.scored.gscores
    trap = next(s for s in STRATEGIES if s.name == "Punt FG%+FGMI")
    assert trap not in active_menu(), "the trap must be filtered OUT at nine categories"

    def contested_total(totals, strategy):
        return sum(totals[cats.index(c)] for c in strategy.contested(cats))

    chosen: list[int] = []
    totals = np.zeros(len(cats))
    for _ in range(4):
        best, best_margin = None, -np.inf
        for i in range(len(gscores)):
            if i in chosen:
                continue
            t = totals + gscores[i]
            margin = contested_total(t, trap) - max(
                contested_total(t, s) for s in STRATEGIES if s is not trap
            )
            if margin > best_margin:
                best, best_margin = i, margin
        chosen.append(best)
        totals = totals + gscores[best]

    rest = [i for i in range(len(gscores)) if i not in set(chosen)]
    rows = [
        Purchase(event_id=n, person_id=board.pool.players[i].person_id,
                 team=teams[0], price=1)
        for n, i in enumerate(chosen)
    ]
    for team in teams[1:]:
        for _ in range(4):
            rows.append(Purchase(event_id=len(rows),
                                 person_id=board.pool.players[rest.pop(0)].person_id,
                                 team=team, price=1))
    state = derive(tuple(rows))

    # The construction works: the OLD default really does crown the unscored build here.
    assert infer_opponent_strategy(
        board, state, teams[0], menu=STRATEGIES
    ) is trap, "fixture no longer provokes the bug -- rebuild it before deleting this test"

    # The contract: whatever comes back concedes only categories the league scores.
    for team in teams:
        strategy = infer_opponent_strategy(board, state, team)
        assert set(strategy.punts) <= set(nine), (
            f"{team} was crowned {strategy.name}, which concedes "
            f"{sorted(set(strategy.punts) - set(nine))} -- not scored in this league"
        )


def test_punt_pts_is_withdrawn_exactly_when_fgmi_is_scored():
    """Measured, not assumed: with FGMI scored, conceding PTS gives up a whole category
    for almost nothing, because FGMI already cancels ~93% of the points signal. Without
    it, PTS carries full weight and the build is ordinary again.

    `incoherent_with` is what stops a category-set edit from silently reinstating a build
    the evidence retired -- the failure mode the eleven-category menu was written to avoid.
    """
    nine = ("fg_pct", "ft_pct", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov")
    eleven = (*nine, "pf", "fgmi")

    assert "Punt PTS" in {s.name for s in active_menu(categories=nine)}
    assert "Punt PTS" not in {s.name for s in active_menu(categories=eleven)}


def test_every_shipping_build_still_concedes_something_scored():
    """Guards the live config rather than a fixture: whatever the league scores today,
    the menu it produces must be usable -- Balanced plus at least one real punt."""
    menu = active_menu()
    assert BALANCED in menu
    assert any(s.punts for s in menu)
