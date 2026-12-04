"""Games left this week (the Waivers tab's column), and the 8 AM rule it shares with the
live projections refresh. No ESPN link in the suite, so the week is Monday-Sunday."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from backend.fbb.api.games_left import games_left_by_player, remaining_week
from backend.fbb.projections.live import refresh_boundary
from backend.fbb.sim.schedule import load_schedule
from backend.tests.conftest import make_player

WEDNESDAY = date(2026, 11, 4)


def _at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour)


def test_a_day_counts_as_played_from_8_am_the_next_morning():
    left_early, week = remaining_week(_at(WEDNESDAY, 7))
    left_late, _ = remaining_week(_at(WEDNESDAY, 9))
    tuesday = WEDNESDAY - timedelta(days=1)
    assert left_early[0] == tuesday          # before 8: last night not yet rolled over
    assert left_late[0] == WEDNESDAY
    assert left_late[-1] == WEDNESDAY + timedelta(days=4)    # through Sunday
    assert week["label"] == "Mon–Sun" and week["start"] == "2026-11-02"


def test_games_left_is_the_teams_schedule_over_the_days_left():
    schedule = load_schedule()
    now = _at(WEDNESDAY, 9)
    left, _ = remaining_week(now)
    nuggets = replace(make_player("Den"), team="DEN")
    spurs = replace(make_player("Spurs"), team="SA")      # Hashtag's spelling still resolves
    games, week = games_left_by_player([nuggets, spurs], now)
    column = {d: i for i, d in enumerate(schedule.dates)}
    for player, code in ((nuggets, "DEN"), (spurs, "SAS")):
        row = schedule.team_rows([code])[0]
        expected = sum(bool(schedule.plays[row, column[d]]) for d in left if d in column)
        assert games[player.person_id] == expected
    assert week["schedule"] and 0 <= games[nuggets.person_id] <= 4


def test_a_player_with_no_team_has_no_count():
    games, _ = games_left_by_player([replace(make_player(), team=None)], _at(WEDNESDAY, 9))
    assert list(games.values()) == [None]


def test_a_player_on_no_nba_team_has_no_games_left():
    """Waived: the week is known, and it is empty -- not unknown, like no team at all."""
    from backend.fbb.api.simulator import _scheduled_days
    from backend.fbb.sim.schedule import FREE_AGENT

    games, _ = games_left_by_player([replace(make_player(), team=FREE_AGENT)], _at(WEDNESDAY, 9))
    assert list(games.values()) == [0]
    days = [WEDNESDAY + timedelta(days=d) for d in range(3)]
    assert _scheduled_days(load_schedule(), FREE_AGENT, days) == [False] * 3
    assert _scheduled_days(None, FREE_AGENT, days) == [False] * 3


def test_the_stats_refresh_turns_over_at_the_same_8_am():
    assert refresh_boundary(_at(WEDNESDAY, 9)) == _at(WEDNESDAY, 8)
    assert refresh_boundary(_at(WEDNESDAY, 7)) == _at(WEDNESDAY - timedelta(days=1), 8)


# -- the schedule refetch ------------------------------------------------------------

def _payload(moved: bool = False, teams: int = 30) -> dict:
    """A league of `teams` paired off into games on 2026-12-02, except that `moved` puts
    the first game on the 3rd -- the shape of the NBA moving a game."""
    codes = [f"T{i:02d}" for i in range(teams)]
    games = [
        {"gameId": f"00226{k:05d}", "gameDateEst": "2026-12-03T00:00:00Z" if moved and k == 0
         else "2026-12-02T00:00:00Z",
         "homeTeam": {"teamTricode": codes[2 * k]}, "awayTeam": {"teamTricode": codes[2 * k + 1]}}
        for k in range(teams // 2)
    ]
    return {"leagueSchedule": {"gameDates": [{"games": games}]}}


def _stub_schedule(monkeypatch, tmp_path, payload):
    from nba_api.stats.endpoints import scheduleleaguev2

    from backend.fbb.sim import schedule as schedule_module

    class Fake:
        def __init__(self, **kw):
            pass

        def get_dict(self):
            return payload()

    monkeypatch.setattr(scheduleleaguev2, "ScheduleLeagueV2", Fake)
    monkeypatch.setattr(schedule_module, "DATA_DIR", tmp_path)
    return schedule_module


def test_the_schedule_is_rewritten_only_when_the_nba_changed_it(tmp_path, monkeypatch):
    """The cache is committed, so an unchanged schedule must not touch the file; a moved
    game must reach every per-team reader the next morning."""
    answer = {"moved": False}
    schedule = _stub_schedule(monkeypatch, tmp_path, lambda: _payload(**answer))

    assert schedule.fetch_schedule("2026-27") is True
    first = schedule.cache_path("2026-27").stat().st_mtime_ns
    assert schedule.fetch_schedule("2026-27") is False
    assert schedule.cache_path("2026-27").stat().st_mtime_ns == first

    answer["moved"] = True
    assert schedule.fetch_schedule("2026-27") is True
    moved = schedule.load_schedule("2026-27")
    assert moved.dates == (date(2026, 12, 2), date(2026, 12, 3))
    assert moved.plays[moved.team_rows(["T00"])[0]].tolist() == [0, 1]
    assert not list(tmp_path.glob("*.partial"))


def test_a_schedule_without_every_team_is_refused(tmp_path, monkeypatch):
    schedule = _stub_schedule(monkeypatch, tmp_path, lambda: _payload(teams=28))
    with pytest.raises(RuntimeError, match="28 teams"):
        schedule.fetch_schedule("2026-27")
    assert not schedule.cache_path("2026-27").exists()
