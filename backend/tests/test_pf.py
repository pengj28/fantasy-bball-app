"""The modelled foul rate: the one scored category with no projection source.

Everything else in this system reads a number someone else forecast. PF is forecast
here, from a shrunk per-minute rate times projected minutes, so these tests cover the
two things that can go wrong with a model nobody else publishes: the cascade quietly
falling through to a guess, and the guess being indistinguishable from a real number.
"""
from __future__ import annotations

import json

import pytest

from backend.fbb.projections.overrides import apply_overrides
from backend.fbb.projections.pf import (
    MINUTES_PER_36, PFRates, PFRatesUnavailable, attach_pf, coverage, load_pf_rates,
)
from backend.tests.conftest import make_player


def rates(**overrides) -> PFRates:
    payload = {
        "generated": "2026-09-18",
        "seasons": ["2025-26", "2024-25"],
        "league_mean_pf36": 3.1,
        "positional_prior": {"PG": 2.8, "SG": 2.9, "SF": 2.9, "PF": 3.1, "C": 3.5},
        "rates": {"1001": {"pf36": 2.0, "source": "logs_2025-26"}},
    }
    payload.update(overrides)
    return PFRates(payload)


# -- the model itself ----------------------------------------------------------

def test_fouls_are_minutes_times_a_rate():
    """The whole model in one assertion. Two players with the SAME per-minute foul rate
    and different minutes must not project the same fouls -- that is exactly the error a
    per-game carry-forward makes, and why PF/36 carries at r=0.76 where PF/game manages
    0.67."""
    starter = make_player(person_id=1001, mpg=36.0)
    reserve = make_player(person_id=1001, mpg=18.0)

    table = rates()
    projected = attach_pf([starter, reserve], table)

    assert projected[0].pf == pytest.approx(2.0)          # 2.0 per 36, playing 36
    assert projected[1].pf == pytest.approx(1.0)          # same rate, half the minutes
    assert projected[0].pf == pytest.approx(2.0 * 36.0 / MINUTES_PER_36)


def test_a_player_with_no_history_falls_back_to_their_positions_and_says_so():
    rookie = make_player(person_id=999999, positions=("C",), mpg=36.0)
    projected = attach_pf([rookie], rates())[0]

    assert projected.pf_source == "prior"
    assert projected.pf == pytest.approx(3.5)             # the C prior, at 36 minutes


def test_the_prior_averages_every_position_a_player_is_eligible_at():
    """A PF/C is genuinely between the two. Taking the first token instead would make the
    guess depend on the order the projection source happened to print the eligibility."""
    big = make_player(person_id=999998, positions=("PF", "C"), mpg=36.0)
    projected = attach_pf([big], rates())[0]

    assert projected.pf == pytest.approx((3.1 + 3.5) / 2)


def test_the_prior_is_widest_exactly_where_it_matters_most():
    """Centres are the position group fouls actually move, so the fallback spread has to
    survive: a guessed rate for a rookie big is a guess on the decisive axis."""
    table = rates()
    guard = attach_pf([make_player(person_id=1, positions=("PG",), mpg=36.0)], table)[0]
    centre = attach_pf([make_player(person_id=2, positions=("C",), mpg=36.0)], table)[0]

    assert centre.pf > guard.pf
    assert centre.pf - guard.pf == pytest.approx(0.7, abs=0.01)


# -- the flag ------------------------------------------------------------------

def test_a_real_rate_and_a_guess_are_distinguishable():
    """The number alone cannot carry 'we guessed'. If these two came back with the same
    tag, the board could not flag one and not the other."""
    known = make_player(person_id=1001)
    unknown = make_player(person_id=999999)
    projected = attach_pf([known, unknown], rates())

    assert projected[0].pf_source == "logs_2025-26"
    assert projected[1].pf_source == "prior"
    assert coverage(projected) == {"logs_2025-26": 1, "prior": 1}


def test_an_override_wins_and_retags_the_source():
    """`overrides.py` exists for precisely this category: a rookie big on a positional
    average is the case the operator is expected to correct by hand, and once they have,
    the board must stop flagging the row as a guess."""
    rookie = attach_pf([make_player(person_id=999999, positions=("C",))], rates())
    corrected = apply_overrides(list(rookie), {999999: {"pf": 4.4}})[0]

    assert corrected.pf == pytest.approx(4.4)
    assert corrected.pf_source == "override"


# -- fgmi ----------------------------------------------------------------------

def test_fgmi_is_derived_and_cannot_be_set():
    """Field goals missed is `fga - fgm`. Storing it would let an override put the two out
    of step, so it is a property and `overrides.py` refuses the field by name."""
    from backend.fbb.projections.overrides import OverrideError

    player = make_player(fgm=8.0, fga=19.0)
    assert player.fgmi == pytest.approx(11.0)

    with pytest.raises(OverrideError, match="fgmi"):
        apply_overrides([player], {player.person_id: {"fgmi": 3.0}})

    # Correcting the attempts moves the derived value, with no second copy to update.
    corrected = apply_overrides([player], {player.person_id: {"fga": 15.0}})[0]
    assert corrected.fgmi == pytest.approx(7.0)


# -- failure modes -------------------------------------------------------------

def test_a_missing_table_names_the_command_that_builds_it(tmp_path):
    with pytest.raises(PFRatesUnavailable, match="build_pf_rates.py"):
        load_pf_rates(tmp_path / "nope.json")


def test_the_table_round_trips_through_disk(tmp_path):
    path = tmp_path / "pf_rates.json"
    path.write_text(json.dumps({
        "generated": "2026-09-18", "seasons": ["2025-26"], "league_mean_pf36": 3.1,
        "positional_prior": {"PG": 2.8, "SG": 2.9, "SF": 2.9, "PF": 3.1, "C": 3.5},
        "rates": {"1001": {"pf36": 2.0, "source": "logs_2025-26"}},
    }))
    table = load_pf_rates(path)
    # JSON object keys are strings; the join key is an int person_id.
    assert table.rates[1001] == (2.0, "logs_2025-26")


def test_a_stale_game_log_cache_is_refused_rather_than_misread(tmp_path, monkeypatch):
    """The cache stores its own column names. A file written before PF was a category has
    the right shape for its own era and the wrong one for this code, and reading it
    anyway is how a scorer silently grades ten of eleven categories."""
    import numpy as np

    from backend.fbb.sim import gamelogs

    monkeypatch.setattr(gamelogs, "DATA_DIR", tmp_path)
    old_columns = ("person_id", "games", *gamelogs.CATEGORY_COLUMNS[:-1])
    np.savez_compressed(
        tmp_path / "game_logs_2025-26.npz",
        season=np.array("2025-26"),
        weeks=np.zeros((3, len(old_columns))),
        team_week_games=np.array([3.0]),
        columns=np.array(old_columns),
    )

    with pytest.raises(gamelogs.GameLogsUnavailable, match="fetch_game_logs.py"):
        gamelogs.load_weekly_logs("2025-26")
