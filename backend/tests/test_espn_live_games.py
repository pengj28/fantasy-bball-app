"""Games under way (`espn/live_games.py`): the clock, the minutes left, the lines so far.

What would be wrong without looking wrong:

  1. Minutes left that ignore the game clock. A starter who has played 20 of his 32 has
     12 to go, but not with 6 minutes left in the game: `test_minutes_left_*`.
  2. A line credited to the wrong game. ESPN's `proTeamId` lagged a trade on 2026-11-30
     (Herro, Ware); the split's own event id did not: `test_the_lines_own_game_*`.
  3. A player ruled out drawn as if he would check in. Four Nuggets sat at 0 minutes into
     the third quarter, each still drawn most of a game: `test_a_player_ruled_out_*`.
"""
from __future__ import annotations

from datetime import date

import pytest

from backend.fbb.espn import live_games
from backend.fbb.espn.live_games import (
    GameClock, clock_for, load_clocks, minutes_left, parse_live_lines, parse_scoreboard,
)
from backend.fbb.model.variance import RAW_STATS


def _clock(state="in", period=3, seconds=360.0, teams=(30, 27)):
    return GameClock(event_id=1, state=state, period=period, seconds=seconds,
                     team_ids=teams, abbrevs=("CHA", "WSH"))


# -- the clock ---------------------------------------------------------------------------

def test_game_left_counts_the_quarters_still_to_come():
    assert _clock(period=3, seconds=360).game_left() == pytest.approx(18.0)
    assert _clock(period=1, seconds=720).game_left() == pytest.approx(48.0)
    assert _clock(period=2, seconds=0).game_left() == pytest.approx(24.0)    # halftime
    assert _clock(period=5, seconds=120).game_left() == pytest.approx(2.0)   # overtime
    assert _clock(state="post", period=4, seconds=0).game_left() == 0.0
    assert _clock(state="pre", period=0, seconds=0).game_left() == 48.0


def test_minutes_left_is_his_minutes_less_what_he_has_played():
    assert minutes_left(32.0, 22.0, _clock(period=3, seconds=360)) == pytest.approx(10.0)


def test_minutes_left_is_capped_by_the_game_clock():
    # 30 expected, 4 played, 6 minutes on the clock in the fourth: 6, not 26.
    assert minutes_left(30.0, 4.0, _clock(period=4, seconds=360)) == pytest.approx(6.0)


def test_minutes_left_never_goes_negative():
    assert minutes_left(28.0, 31.0, _clock(period=4, seconds=300)) == 0.0


def test_overtime_lengthens_the_game_he_is_expected_to_play():
    # 36 a game is 39.75 of a 53-minute game. Past regulation at 38, he has 1.75 left;
    # without the overtime he would sit it out.
    assert minutes_left(36.0, 38.0, _clock(period=5, seconds=240)) == pytest.approx(1.75)


def test_a_finished_game_has_nothing_left():
    assert minutes_left(34.0, 20.0, _clock(state="post", period=4, seconds=0)) == 0.0


# -- ESPN's two reads --------------------------------------------------------------------

SCOREBOARD = {"events": [
    {"id": "401910061", "competitions": [{
        "status": {"clock": 360.0, "period": 3,
                   "type": {"state": "in", "shortDetail": "6:00 - 3rd"}},
        "competitors": [{"team": {"id": "30", "abbreviation": "CHA"}},
                        {"team": {"id": "27", "abbreviation": "WSH"}}],
    }]},
    {"id": "401910066", "competitions": [{
        "status": {"clock": 632.0, "period": 2,
                   "type": {"state": "in", "shortDetail": "10:32 - 2nd"}},
        "competitors": [{"team": {"id": "15", "abbreviation": "MIL"}},
                        {"team": {"id": "24", "abbreviation": "SA"}}],
    }]},
    {"id": "401910067", "competitions": [{
        "status": {"clock": 0.0, "period": 0, "type": {"state": "pre"}},
        "competitors": [{"team": {"id": "23", "abbreviation": "SAC"}},
                        {"team": {"id": "3", "abbreviation": "NO"}}],
    }]},
]}


def test_the_scoreboard_gives_each_game_its_clock():
    clocks = parse_scoreboard(SCOREBOARD)
    cha = clocks[401910061]
    assert (cha.state, cha.period, cha.seconds) == ("in", 3, 360.0)
    assert cha.team_ids == (30, 27) and cha.abbrevs == ("CHA", "WSH")
    assert cha.detail == "6:00 - 3rd" and cha.started
    assert not clocks[401910067].started


def test_the_scoreboard_is_asked_at_most_once_a_minute():
    calls, now = [], [0.0]

    def fetch(day):
        calls.append(day)
        return SCOREBOARD

    day = date(2026, 11, 30)
    load_clocks(day, fetch=fetch, clock=lambda: now[0])
    now[0] = live_games.CLOCK_SECONDS - 1
    load_clocks(day, fetch=fetch, clock=lambda: now[0])
    assert len(calls) == 1
    now[0] = live_games.CLOCK_SECONDS + 1
    load_clocks(day, fetch=fetch, clock=lambda: now[0])
    assert len(calls) == 2


def _entry(espn_id, name, slot, *, pro_team, period=42, event=None, minutes=0, pts=0,
           injury="ACTIVE"):
    stats = []
    if event is not None:
        stats.append({"id": f"05{event}", "scoringPeriodId": period, "statSourceId": 0,
                      "statSplitTypeId": 5,
                      "stats": {"40": minutes, "0": pts, "13": 6, "14": 15, "6": 2, "3": 4}})
    return {"playerId": espn_id, "lineupSlotId": slot, "playerPoolEntry": {"player": {
        "fullName": name, "proTeamId": pro_team, "injuryStatus": injury, "stats": stats}}}


def test_a_line_so_far_carries_its_minutes_and_its_game():
    raw = {"teams": [{"id": 1, "roster": {"entries": [
        _entry(10, "Brandon Miller", 0, pro_team=30, event=401910061, minutes=22, pts=16),
        _entry(11, "Benched", 12, pro_team=27, event=401910061, minutes=5, pts=2),
        _entry(12, "No line yet", 0, pro_team=24),
    ]}}]}
    lines = parse_live_lines(raw, 42)
    miller = lines[10]
    assert miller.event_id == 401910061 and miller.minutes == 22
    assert miller.line[RAW_STATS.index("pts")] == 16
    assert miller.line[RAW_STATS.index("fga")] == 15
    assert 11 in lines                      # bench too: the caller picks the slots
    assert lines[12].event_id is None and lines[12].minutes == 0
    assert not any(lines[12].line)


def test_the_lines_own_game_beats_a_stale_pro_team():
    # Herro's proTeamId still said one team; his line was from SA @ MIL.
    clocks = parse_scoreboard(SCOREBOARD)
    raw = {"teams": [{"id": 1, "roster": {"entries": [
        _entry(10, "Tyler Herro", 0, pro_team=30, event=401910066, minutes=9),
        _entry(11, "No line yet", 0, pro_team=24),
    ]}}]}
    lines = parse_live_lines(raw, 42)
    assert clock_for(lines[10], clocks).event_id == 401910066
    assert clock_for(lines[11], clocks).event_id == 401910066     # by pro team: SA


def test_a_player_ruled_out_with_no_minutes_is_out_tonight():
    raw = {"teams": [{"id": 1, "roster": {"entries": [
        _entry(10, "Jamal Murray", 0, pro_team=7, injury="OUT"),
        _entry(11, "Played then tagged", 0, pro_team=7, event=1, minutes=12, injury="OUT"),
        _entry(12, "Day to day", 0, pro_team=7, injury="DAY_TO_DAY"),
    ]}}]}
    lines = parse_live_lines(raw, 42)
    assert lines[10].out_tonight
    assert not lines[11].out_tonight         # stale tag or an exit mid-game: unknown
    assert not lines[12].out_tonight
