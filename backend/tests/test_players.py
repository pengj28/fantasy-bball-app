"""The Player Stats tab's Actual view: raw per-game averages from the season's games."""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.api.players import actual_lines
from backend.fbb.model.variance import RAW_STATS
from backend.fbb.sim.gamelogs import GameRows


def _line(**stats) -> list[float]:
    return [float(stats.get(s, 0)) for s in RAW_STATS]


def _rows(games: list[tuple[int, list[float], float]]) -> GameRows:
    """(person_id, RAW_STATS line, minutes) per game."""
    return GameRows(
        season="2026-27",
        person_id=np.array([g[0] for g in games], dtype=np.int64),
        team_id=np.zeros(len(games), dtype=np.int64),
        game_id=np.arange(len(games), dtype=np.int64),
        date=np.full(len(games), 20261101, dtype=np.int64),
        stats=np.array([g[1] for g in games], dtype=float),
        minutes=np.array([g[2] for g in games], dtype=float),
    )


def test_averages_are_per_game_and_percentages_are_season_totals():
    out = actual_lines(_rows([
        (7, _line(fgm=1, fga=1, ftm=0, fta=0, pts=2, reb=4, tov=1), 20.0),
        (7, _line(fgm=5, fga=19, ftm=3, fta=4, pts=16, reb=10, tov=3), 40.0),
    ]))
    line = out[7]
    assert line["games"] == 2 and line["mpg"] == 30.0
    assert line["stats"]["pts"] == 9.0 and line["stats"]["reb"] == 7.0
    # 6 of 20, not the average of 100% and 26%.
    assert line["stats"]["fg_pct"] == pytest.approx(0.30)
    assert line["stats"]["ft_pct"] == pytest.approx(0.75)
    assert line["stats"]["fgmi"] == 7.0          # (20 - 6) / 2
    assert line["fga"] == 10.0


def test_no_attempts_is_no_percentage_not_zero():
    out = actual_lines(_rows([(3, _line(fgm=2, fga=4, pts=4), 12.0)]))
    assert out[3]["stats"]["ft_pct"] is None


def test_nothing_played_is_empty():
    assert actual_lines(None) == {}
