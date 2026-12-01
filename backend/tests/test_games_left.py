"""Games left this week (the Waivers tab's column), and the 8 AM rule it shares with the
live projections refresh. No ESPN link in the suite, so the week is Monday-Sunday."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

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
