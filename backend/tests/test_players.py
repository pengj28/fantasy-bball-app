"""The Player Stats tab's Actual view: raw per-game averages from the season's games."""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.api.players import actual_lines, actual_values
from backend.fbb.model.variance import RAW_STATS
from backend.fbb.sim.gamelogs import GameRows
from backend.tests.conftest import make_player


def _line(**stats) -> list[float]:
    return [float(stats.get(s, 0)) for s in RAW_STATS]


def _rows(games: list[tuple[int, list[float], float]], *, game_ids=None, teams=None) -> GameRows:
    """(person_id, RAW_STATS line, minutes) per game."""
    return GameRows(
        season="2026-27",
        person_id=np.array([g[0] for g in games], dtype=np.int64),
        team_id=np.array(teams if teams is not None else [0] * len(games), dtype=np.int64),
        game_id=np.array(game_ids if game_ids is not None else range(len(games)), dtype=np.int64),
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


def test_actual_value_uses_the_board_formula_with_games_missed_as_availability():
    # Two players with identical nights on one team that has played four games: one
    # played all four, the other two. Plus a spread of others, so the categories vary.
    good = _line(fgm=9, fga=17, ftm=5, fta=6, fg3m=3, pts=26, reb=8, ast=6, stl=1.5,
                 blk=1, tov=2, pf=2)
    players = [make_player(person_id=pid) for pid in range(1, 13)]
    games, ids, teams = [], [], []
    for g in range(4):
        games.append((1, good, 34.0)); ids.append(g); teams.append(10)
    for g in range(2):
        games.append((2, good, 34.0)); ids.append(g); teams.append(10)
    for pid in range(3, 13):
        for g in range(4):
            line = _line(fgm=2 + pid % 5, fga=6 + pid % 7, ftm=pid % 4, fta=1 + pid % 4,
                         fg3m=pid % 3, pts=6 + pid, reb=2 + pid % 6, ast=1 + pid % 5,
                         stl=0.5, blk=pid % 3 * 0.5, tov=1 + pid % 3, pf=2)
            games.append((pid, line, 25.0)); ids.append(100 * pid + g); teams.append(pid)
    rows = _rows(games, game_ids=ids, teams=teams)
    values = actual_values(rows, players, actual_lines(rows, players))

    assert sorted(rank for rank, _ in values.values()) == list(range(1, 13))
    # Same nights, half the games: valued lower, as a projection missing half the season is.
    assert values[1][1] > values[2][1]
    assert values[1][0] < values[2][0]


def test_no_games_no_values():
    assert actual_values(None, [make_player(person_id=1)], {}) == {}
