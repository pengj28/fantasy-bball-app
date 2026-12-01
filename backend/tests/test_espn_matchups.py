"""ESPN's matchup weeks in the simulator: the calendar, the 8 AM rule, finished days.

The two things that would lie without looking wrong:

  1. A wrong calendar puts a day in the wrong matchup, and every number on the page is
     then for a week that does not exist. The calendar is inferred, so it must give way
     to what ESPN reports: `test_a_calendar_espn_contradicts_gives_way`.
  2. A finished day must be counted exactly once, as fact. Counted twice (as banked and
     as simulated) a team is credited with a phantom game;
     `test_a_finished_day_is_banked_and_never_simulated`.
  3. A traded player's game counts for ONE team, the one he is on that day. An accepted
     trade moves nobody until ESPN processes it, so his games before the switch are his
     old team's; `test_a_traded_player_counts_for_each_team_on_its_own_days`.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pytest

from backend.fbb.api import snapshot as snapshot_module
from dataclasses import replace

from backend.fbb.api.simulator import (
    LiveWeek, Move, SimRequest, default_games, simulate_payload, simulate_week_payload,
    simulator_setup, week_lineups,
)
from backend.fbb.espn import matchups
from backend.fbb.espn.matchups import calendar, cutoff, load_week, parse_day
from backend.fbb.league.events import get_draft_log
from backend.fbb.league.state import Draft
from backend.fbb.model.variance import RAW_STATS
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import get_settings, reset_settings, update_settings

OPENER = date(2026, 10, 20)                      # a Tuesday, as 2026-27's was


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


#: Every day has games except an All-Star break straddling the Sunday of Feb 21.
GAME_DAYS = [d for d in _days(OPENER, date(2027, 4, 11))
             if not date(2027, 2, 19) <= d <= date(2027, 2, 24)]
FINAL = (date(2027, 4, 4) - OPENER).days + 1     # 167, the live league's


# -- the calendar ------------------------------------------------------------------------

def test_one_extra_week_is_the_all_star_break():
    cal = calendar(OPENER, FINAL, 23, GAME_DAYS)
    assert cal[0] == (OPENER, date(2026, 10, 25), False)          # opener to its Sunday
    long = [(s, e) for s, e, merged in cal if merged]
    assert long == [(date(2027, 2, 15), date(2027, 2, 28))]
    assert cal[-1][1] == date(2027, 4, 4)
    # Every day from opener to the final day is in exactly one period.
    covered = [d for s, e, _ in cal for d in _days(s, e)]
    assert covered == _days(OPENER, date(2027, 4, 4))


def test_a_calendar_espn_contradicts_gives_way():
    """If ESPN credits Oct 26 to matchup 1, matchup 1 is the long one -- not February."""
    day_7 = (date(2026, 10, 26) - OPENER).days + 1
    cal = calendar(OPENER, FINAL, 23, GAME_DAYS, observed={1: {1, day_7}})
    assert cal[0] == (OPENER, date(2026, 11, 1), True)
    assert not any(merged for _, _, merged in cal[1:])


def test_no_calendar_rather_than_a_wrong_one():
    assert calendar(OPENER, FINAL, 20, GAME_DAYS) is None          # three weeks too many
    assert calendar(OPENER, FINAL, 23, GAME_DAYS, observed={2: {1}}) is None


def test_a_plain_season_needs_no_merge():
    cal = calendar(OPENER, FINAL, 24, GAME_DAYS)
    assert not any(merged for _, _, merged in cal) and len(cal) == 24


# -- the 8 AM rule -----------------------------------------------------------------------

def test_yesterday_counts_from_eight_in_the_morning():
    assert cutoff(datetime(2026, 10, 21, 7, 59)) == date(2026, 10, 20)   # not yet
    assert cutoff(datetime(2026, 10, 21, 8, 0)) == date(2026, 10, 21)    # Oct 20 is done


# -- a finished day, parsed --------------------------------------------------------------

def _stat_entry(espn_id, name, slot, period, pts, *, source=0, split=5):
    return {
        "playerId": espn_id, "lineupSlotId": slot,
        "playerPoolEntry": {"player": {"fullName": name, "stats": [{
            "scoringPeriodId": period, "statSourceId": source, "statSplitTypeId": split,
            "stats": {"0": pts, "13": 5, "14": 10, "15": 2, "16": 2, "17": 1, "6": 4,
                      "3": 3, "2": 1, "1": 1, "11": 2},
        }]}},
    }


def test_only_lineup_slots_count_and_only_that_days_real_line():
    raw = {"teams": [{"id": 1, "roster": {"entries": [
        _stat_entry(10, "Starter", 0, 3, 20),
        _stat_entry(11, "On IR", 13, 3, 30),
        _stat_entry(12, "Benched", 12, 3, 40),
        _stat_entry(13, "Projection", 0, 3, 50, source=1),
        _stat_entry(14, "Other day", 0, 4, 60),
    ]}}]}
    rows = parse_day(raw, 3)[1]
    assert [r["name"] for r in rows] == ["Starter"]
    assert rows[0]["line"][RAW_STATS.index("pts")] == 20
    assert rows[0]["line"][RAW_STATS.index("fga")] == 10


# -- fetching and caching ----------------------------------------------------------------

def _schedule_raw(pairs=((1, 2),), observed=None):
    return {
        "settings": {"scheduleSettings": {"matchupPeriods": {str(i): [i] for i in range(1, 24)}}},
        "status": {"finalScoringPeriod": FINAL, "latestScoringPeriod": 3},
        "schedule": [
            {"matchupPeriodId": 1, "home": {"teamId": h, "pointsByScoringPeriod": observed or {}},
             "away": {"teamId": a}}
            for h, a in pairs
        ],
    }


class FakeEspn:
    def __init__(self):
        self.calls = []
        self.down = False

    def __call__(self, league_id, season, credentials, scoring_period=None, views=()):
        self.calls.append(scoring_period)
        if self.down:
            raise OSError("ESPN is down")
        if scoring_period is None:
            return _schedule_raw()
        return {"teams": [
            {"id": 1, "roster": {"entries": [_stat_entry(10, "Starter", 0, scoring_period, 20)]}},
            {"id": 2, "roster": {"entries": []}},
        ]}


def _load(fake, now):
    return load_week(777, 2027, {}, opener=OPENER, game_days=GAME_DAYS, now=now, fetch=fake)


def test_each_finished_day_is_fetched_once_and_the_schedule_once_a_morning():
    fake = FakeEspn()
    week = _load(fake, datetime(2026, 10, 22, 9, 0))
    assert week.finished == (date(2026, 10, 20), date(2026, 10, 21))
    assert fake.calls == [None, 1, 2]

    _load(fake, datetime(2026, 10, 22, 15, 0))                  # same morning: cached
    assert fake.calls == [None, 1, 2]

    week = _load(fake, datetime(2026, 10, 23, 9, 0))             # next morning: one new day
    assert fake.calls == [None, 1, 2, None, 3]
    assert len(week.finished) == 3


def test_never_a_day_espn_has_not_started():
    """`latestScoringPeriod` is 3: a clock past day 4 still does not fetch day 4."""
    fake = FakeEspn()
    week = _load(fake, datetime(2026, 10, 25, 9, 0))
    assert [ (d - OPENER).days + 1 for d in week.finished] == [1, 2, 3]


def test_espn_down_falls_back_to_the_cache():
    fake = FakeEspn()
    _load(fake, datetime(2026, 10, 22, 9, 0))
    fake.down = True
    week = _load(fake, datetime(2026, 10, 22, 9, 30))
    assert week is not None and len(week.finished) == 2


# -- the simulator, from a real score ----------------------------------------------------

@pytest.fixture
def league():
    reset_settings()
    get_draft_log().clear()
    snapshot_module.invalidate()
    board = static_board()
    draft = Draft(get_draft_log())
    spots = get_settings().roster_spots
    rows = board.rows()
    for n, name in enumerate(get_settings().team_names[:2]):
        for row in rows[n * spots:(n + 1) * spots]:
            draft.record(row["person_id"], name, 1)
    update_settings(draft_locked=True)
    yield board, draft.state()
    get_draft_log().clear()
    reset_settings()
    snapshot_module.invalidate()


def _live(state, banked_pts: int, finished_days: int = 3) -> LiveWeek:
    a, b = get_settings().team_names[:2]
    days = tuple(_days(date(2026, 10, 26), date(2026, 11, 1)))
    line = [0] * len(RAW_STATS)
    line[RAW_STATS.index("pts")] = banked_pts
    return LiveWeek(
        number=2, days=days, finished=frozenset(days[:finished_days]), inferred=False,
        pairs=((a, b),), lines={a: (("2026-10-26", None, "Somebody", tuple(line)),)},
        periods=((2, days[0], days[-1], False),), cutoff=days[finished_days],
    )


def test_a_finished_day_is_banked_and_never_simulated(league):
    board, state = league
    a, b = get_settings().team_names[:2]
    live = _live(state, banked_pts=0)
    setup = simulator_setup(board, state, live=live)
    assert setup["finished"] == [True, True, True, False, False, False, False]
    assert setup["matchup"]["pairs"] == [[a, b]]
    # Games left are scheduled days among the last four only.
    lineup = week_lineups(board, state, live.days, live)[a]
    assert all(0 <= g <= 4 for g in default_games(board, lineup, live).values())


def test_a_big_enough_lead_already_banked_wins_the_points(league):
    board, state = league
    a, b = get_settings().team_names[:2]
    live = _live(state, banked_pts=5000)
    setup = simulator_setup(board, state, live=live)
    games = {p["person_id"]: 1 for t in setup["teams"] if t["name"] in (a, b)
             for p in t["players"]}
    out = simulate_payload(board, state, SimRequest(a, b, games, runs=100, seed=1), live)
    pts = next(c for c in out["categories"] if c["category"] == "pts")
    assert pts["a"] == 1.0 and pts["closed_form_a"] > 0.999
    assert out["actual"]["a"][RAW_STATS.index("pts")] == 5000
    # The banked points are in the totals, not in any simulated box score.
    sampled = sum(r["week"][RAW_STATS.index("pts")] for r in out["samples"][0]["a"]["players"])
    assert out["samples"][0]["a"]["totals"][RAW_STATS.index("pts")] == sampled + 5000


def test_the_first_nights_finals_are_a_score_before_any_day_finishes(league):
    # 2026-11-02, the first night of matchup 3: no day finished until 8 AM, so the score
    # was hidden though 116 of the night's box scores were already counted.
    board, state = league
    a, _ = get_settings().team_names[:2]
    live = _live(state, banked_pts=0, finished_days=0)
    assert simulate_week_payload(board, state, live, runs=10)["matchups"][0]["so_far"] is None

    line = [0] * len(RAW_STATS)
    line[RAW_STATS.index("pts")] = 30
    pid = state.team(a).purchases[0].person_id
    tonight = replace(live, lines={a: ((live.days[0].isoformat(), pid, "X", tuple(line)),)})
    won, lost, tied = simulate_week_payload(board, state, tonight, runs=10)["matchups"][0]["so_far"]
    assert won >= 1 and won + lost + tied == len(get_settings().categories)


# -- a trade landing mid-week ------------------------------------------------------------

def _swap(state, live, effective: date):
    """A's first player and B's first player traded, switching on `effective`."""
    a, b = get_settings().team_names[:2]
    x = state.team(a).purchases[0].person_id
    y = state.team(b).purchases[0].person_id
    moves = (
        Move(x, "X", "trade", effective, before=(a, False), after=(b, False)),
        Move(y, "Y", "trade", effective, before=(b, False), after=(a, False)),
    )
    return replace(live, moves=moves), x, y


def test_a_traded_player_counts_for_each_team_on_its_own_days(league):
    board, state = league
    a, b = get_settings().team_names[:2]
    live, x, y = _swap(state, _live(state, banked_pts=0), date(2026, 10, 31))
    setup = simulator_setup(board, state, live=live)
    rows = {t["name"]: {p["person_id"]: p for p in t["players"]} for t in setup["teams"]}

    # Thursday and Friday left before the switch, Saturday and Sunday after it. Finished
    # days read True: their real box scores, not this, say who counted.
    assert rows[a][x]["on_team"] == [True] * 5 + [False] * 2
    assert rows[b][x]["on_team"] == [True] * 3 + [False] * 2 + [True] * 2
    assert rows[a][y]["on_team"] == rows[b][x]["on_team"]
    assert any("X counts for" in n for n in next(
        t for t in setup["teams"] if t["name"] == a)["moves"])

    week = week_lineups(board, state, live.days, live)
    games_a = default_games(board, week[a], live)
    games_b = default_games(board, week[b], live)
    assert games_a[x] <= 2 and games_b[x] <= 2       # two days on each side, at most
    assert games_a[x] + games_b[x] <= 4


def test_one_player_on_both_lineups_takes_each_sides_own_game_count(league):
    board, state = league
    a, b = get_settings().team_names[:2]
    live, x, _ = _swap(state, _live(state, banked_pts=0), date(2026, 10, 31))
    setup = simulator_setup(board, state, live=live)
    by_name = {t["name"]: t for t in setup["teams"]}
    games_a = {p["person_id"]: 0 for p in by_name[a]["players"]}
    games_b = {p["person_id"]: 0 for p in by_name[b]["players"]}
    games_a[x], games_b[x] = 2, 0
    out = simulate_payload(board, state, SimRequest(a, b, games_a, runs=10, seed=1,
                                                    games_b=games_b), live)
    played = {side: {r["person_id"]: len(r["games"]) for r in out["samples"][0][side]["players"]}
              for side in ("a", "b")}
    assert played["a"][x] == 2 and played["b"][x] == 0
    assert simulate_week_payload(board, state, live, runs=10)["matchups"]


def test_a_trade_landing_before_the_days_left_is_simply_the_new_roster(league):
    board, state = league
    a, b = get_settings().team_names[:2]
    live, x, y = _swap(state, _live(state, banked_pts=0), date(2026, 10, 27))
    setup = simulator_setup(board, state, live=live)
    rows = {t["name"]: {p["person_id"]: p for p in t["players"]} for t in setup["teams"]}
    assert x not in rows[a] and rows[b][x]["on_team"] is None
    assert y not in rows[b] and rows[a][y]["on_team"] is None


# -- tonight's finals, before ESPN's own line ----------------------------------------------

def _lineup_entry(espn: int, name: str, slot: int) -> dict:
    return {"playerId": espn, "lineupSlotId": slot,
            "playerPoolEntry": {"player": {"fullName": name}}}


def test_only_lineup_slots_are_read_as_tonights_starters():
    raw = {"teams": [{"id": 1, "roster": {"entries": [
        _lineup_entry(10, "Starter", 0), _lineup_entry(11, "On IR", 13),
        _lineup_entry(12, "Benched", 12),
    ]}}]}
    assert matchups.parse_lineups(raw) == {1: [(10, "Starter")]}


def test_tonights_lineups_are_asked_at_most_every_few_minutes():
    calls, now = [], [0.0]

    def fetch(league_id, season, credentials, scoring_period=None, views=()):
        calls.append(scoring_period)
        return {"teams": []}
    matchups._lineups.clear()
    day = date(2026, 11, 4)
    args = dict(opener=OPENER, day=day, fetch=fetch, clock=lambda: now[0])
    matchups.load_lineups(777, 2027, {}, **args)
    now[0] = matchups.LINEUP_SECONDS - 1
    matchups.load_lineups(777, 2027, {}, **args)
    assert calls == [(day - OPENER).days + 1]
    now[0] = matchups.LINEUP_SECONDS + 1
    matchups.load_lineups(777, 2027, {}, **args)
    assert len(calls) == 2
    matchups._lineups.clear()


def test_a_benched_players_final_tonight_does_not_count(league, tmp_path, monkeypatch):
    # 2026-11-10: Paul George's final counted for Albert, who had him on the bench, from
    # the NBA logs until ESPN's own line replaced it at 8 AM.
    from backend.fbb.api.espn import live_week
    from backend.fbb.espn import config as espn_config
    from backend.fbb.espn.config import EspnConfig
    from backend.fbb.projections import live as live_module

    board, state = league
    a, b = get_settings().team_names[:2]
    starter, benched = state.team(a).purchases[:2]
    names = {p.person_id: p.name for p in board.pool.players}
    monkeypatch.setenv("FBB_LIVE_LOGS_PATH", str(tmp_path / "logs.npz"))
    monkeypatch.setenv("FBB_LIVE_FINALS_PATH", str(tmp_path / "finals.json"))
    day, game = date(2026, 11, 4), 22600200
    stats = np.zeros((2, len(RAW_STATS)))
    stats[:, RAW_STATS.index("pts")] = (20, 30)
    np.savez_compressed(
        live_module.logs_path(), season=np.array("2026-27"),
        game_person=np.array([starter.person_id, benched.person_id], dtype=np.int64),
        game_team=np.array([1610612743, 1610612743], dtype=np.int64),
        game_id=np.array([game, game], dtype=np.int64),
        game_date=np.array([20261104, 20261104], dtype=np.int64),
        game_stats=stats, game_minutes=np.full(2, 30.0),
    )
    evening = datetime(2026, 11, 4, 23, 0)
    live_module.poll_games(evening, fetch_logs=lambda ids: None, scoreboard=lambda d: [
        {"id": game, "home": "DEN", "away": "LAL", "status": 3, "tip": "2026-11-04T23:00:00Z"}])

    class Espn(FakeEspn):
        down_lineups = False

        def __call__(self, league_id, season, credentials, scoring_period=None, views=()):
            if scoring_period == (day - OPENER).days + 1:
                if self.down_lineups:
                    raise OSError("ESPN is down")
                return {"teams": [{"id": 1, "roster": {"entries": [
                    _lineup_entry(1, names[starter.person_id], 0),
                    _lineup_entry(2, names[benched.person_id], BENCH := 12),
                ]}}, {"id": 2, "roster": {"entries": []}}]}
            return super().__call__(league_id, season, credentials, scoring_period, views)

    espn_config.save_config(EspnConfig(league_id=777, season=2027, team_map={1: a, 2: b}))
    matchups._lineups.clear()
    try:
        fake = Espn()
        week, note = live_week(board, state=state, now=evening, fetch=fake)
        assert note is None
        tonight = {pid for _, pid, _, _ in week.lines.get(a, ()) if pid is not None}
        assert tonight == {starter.person_id}

        # ESPN unreachable: every rostered man counts, and the page says so.
        matchups._lineups.clear()
        fake.down_lineups = True
        week, note = live_week(board, state=state, now=evening, fetch=fake)
        assert "benched players too" in note
        assert {pid for _, pid, _, _ in week.lines[a]} == {starter.person_id, benched.person_id}
    finally:
        matchups._lineups.clear()
        espn_config.save_config(EspnConfig())


def test_a_game_under_way_banks_its_line_and_draws_only_the_rest(league):
    """A starter 20 minutes into tonight's game: his line so far is in his team's score,
    tonight is not a whole game to draw, and the sim draws his expected minutes left.
    A benched player whose game has tipped gets nothing tonight."""
    from backend.fbb.api.espn import live_week
    from backend.fbb.espn import config as espn_config
    from backend.fbb.espn.config import EspnConfig

    board, state = league
    a, b = get_settings().team_names[:2]
    starter, benched = state.team(a).purchases[:2]
    pool = {p.person_id: p for p in board.pool.players}
    star, bench = pool[starter.person_id], pool[benched.person_id]
    day = date(2026, 11, 4)
    period = (day - OPENER).days + 1
    evening = datetime(2026, 11, 4, 21, 0)

    def entry(espn_id, player, slot, event=None, minutes=0, pts=0):
        stats = [] if event is None else [{
            "id": f"05{event}", "scoringPeriodId": period, "statSourceId": 0,
            "statSplitTypeId": 5,
            "stats": {"40": minutes, "0": pts, "13": 6, "14": 12, "6": 3, "3": 2}}]
        return {"playerId": espn_id, "lineupSlotId": slot, "playerPoolEntry": {"player": {
            "fullName": player.name, "proTeamId": 99, "injuryStatus": "ACTIVE",
            "stats": stats}}}

    class Espn(FakeEspn):
        def __call__(self, league_id, season, credentials, scoring_period=None, views=()):
            if scoring_period == period:
                return {"teams": [{"id": 1, "roster": {"entries": [
                    entry(1, star, 0, event=501, minutes=20, pts=17),
                    entry(2, bench, 12, event=502, minutes=10, pts=6),
                ]}}, {"id": 2, "roster": {"entries": []}}]}
            return super().__call__(league_id, season, credentials, scoring_period, views)

    def game(event, abbrev):
        return {"id": str(event), "competitions": [{
            "status": {"clock": 360.0, "period": 3,
                       "type": {"state": "in", "shortDetail": "6:00 - 3rd"}},
            "competitors": [{"team": {"id": "99", "abbreviation": abbrev}},
                            {"team": {"id": "98", "abbreviation": "ZZZ"}}]}]}

    scoreboard = lambda d: {"events": [game(501, star.team), game(502, bench.team)]}
    espn_config.save_config(EspnConfig(league_id=777, season=2027, team_map={1: a, 2: b}))
    matchups._lineups.clear()
    try:
        week, note = live_week(board, state=state, now=evening, fetch=Espn(),
                               scoreboard=scoreboard)
    finally:
        matchups._lineups.clear()
        espn_config.save_config(EspnConfig())
    assert note is None and week.games_on == 2

    # Only the started player is a game under way, for the team that started him.
    assert [(g.person_id, g.team) for g in week.live_games] == [(starter.person_id, a)]
    left = min(max(star.mpg - 20, 0.0), 18.0)
    assert week.rest(a, starter.person_id) == pytest.approx(left / star.mpg)
    assert week.rest(a, benched.person_id) == 0.0
    # His line so far is banked; the benched man's is not.
    assert week.base(a)[RAW_STATS.index("pts")] == 17

    # Tonight is not a whole game for either: one draws the rest, the other nothing.
    lineup = week_lineups(board, state, week.days, week)[a]
    tonight = week.days.index(day)
    on_lineup = {board.pool.players[i].person_id for i, _, _ in lineup}
    assert starter.person_id in on_lineup
    setup = simulator_setup(board, state, live=week)
    rows = {p["person_id"]: p for p in next(t for t in setup["teams"] if t["name"] == a)["players"]}
    assert rows[starter.person_id]["live"]["day"] == tonight
    assert rows[starter.person_id]["over"][tonight] is True
    assert setup["matchup"]["live_today"] == 1

    games = {pid: 0 for pid in rows} | {
        p["person_id"]: 0 for t in setup["teams"] if t["name"] == b for p in t["players"]}
    out = simulate_payload(board, state, SimRequest(a, b, games, runs=10, seed=2), week)
    sampled = {r["person_id"]: r for r in out["samples"][0]["a"]["players"]}
    assert sampled[starter.person_id]["rest_of_today"] is True
    assert len(sampled[starter.person_id]["games"]) == 1
    if benched.person_id in sampled:
        assert sampled[benched.person_id]["games"] == []
    assert out["actual"]["a"][RAW_STATS.index("pts")] == 17
