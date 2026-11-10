"""Game by game: today's finals fixed in the sim, off games-left, into the projections.

The network is stood in for throughout: `scoreboard` and `fetch_logs` are fakes, and the
log and finals files live in tmp_path.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

import numpy as np
import pytest

from backend.fbb.api.games_left import games_left_by_player
from backend.fbb.projections import live
from backend.tests.conftest import make_player

DAY = date(2026, 11, 4)                     # a Wednesday with games
DAY_INT = 20261104
BEFORE_TIP = datetime(2026, 11, 4, 12, 0)   # local; after the 8 AM rollover
DURING = datetime(2026, 11, 4, 22, 0)
TIP = "2026-11-04T23:00:00Z"                # 6 or 7 PM Eastern
GAME, LIVE_GAME, OLD_GAME = 22600200, 22600201, 22600150
DEN, LAL = 1610612743, 1610612747


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setenv("FBB_LIVE_LOGS_PATH", str(tmp_path / "logs.npz"))
    monkeypatch.setenv("FBB_LIVE_FINALS_PATH", str(tmp_path / "finals.json"))
    return tmp_path


def _write_logs(games: list[tuple[int, int, int, int, float]]) -> None:
    """(person_id, team_id, game_id, yyyymmdd, points) -> a logs cache."""
    stats = np.zeros((len(games), 12))
    for k, g in enumerate(games):
        stats[k, 5] = g[4]                  # pts
        stats[k, 0], stats[k, 1] = 4, 9     # fgm, fga
    np.savez_compressed(
        live.logs_path(), season=np.array("2026-27"),
        game_person=np.array([g[0] for g in games], dtype=np.int64),
        game_team=np.array([g[1] for g in games], dtype=np.int64),
        game_id=np.array([g[2] for g in games], dtype=np.int64),
        game_date=np.array([g[3] for g in games], dtype=np.int64),
        game_stats=stats, game_minutes=np.full(len(games), 30.0),
    )


def _board(status_final: int = 3, status_live: int = 2):
    calls = []

    def scoreboard(day):
        calls.append(day)
        return [
            {"id": GAME, "home": "DEN", "away": "LAL", "status": status_final, "tip": TIP},
            {"id": LIVE_GAME, "home": "BOS", "away": "NYK", "status": status_live, "tip": TIP},
        ]
    return scoreboard, calls


def test_no_requests_before_tip_and_none_once_everything_is_logged(files):
    _write_logs([(1, DEN, OLD_GAME, 20261101, 20.0)])
    scoreboard, calls = _board(status_final=1, status_live=1)
    assert live.poll_games(BEFORE_TIP, scoreboard=scoreboard, fetch_logs=lambda ids: None) == []
    assert len(calls) == 1                  # one look to learn the tip times
    live.poll_games(BEFORE_TIP, scoreboard=scoreboard, fetch_logs=lambda ids: None)
    assert len(calls) == 1                  # nothing has tipped: no request


def test_a_final_game_counts_once_its_box_scores_are_in_the_logs(files):
    _write_logs([(1, DEN, OLD_GAME, 20261101, 20.0)])
    scoreboard, _ = _board()
    # Final on the scoreboard, but the logs do not have it yet: not counted.
    assert live.poll_games(DURING, scoreboard=scoreboard, fetch_logs=lambda ids: None) == []
    assert live.logged_finals(DAY) == set()

    def logs_arrive(ids):
        _write_logs([
            (1, DEN, OLD_GAME, 20261101, 20.0),
            (1, DEN, GAME, DAY_INT, 31.0),           # final
            (2, 1610612738, LIVE_GAME, DAY_INT, 12.0),   # still being played
        ])
    assert live.poll_games(DURING, scoreboard=scoreboard, fetch_logs=logs_arrive) == [GAME]
    assert live.logged_finals(DAY) == {GAME}
    assert live.teams_done(DAY) == {"DEN", "LAL"}

    # Only the final game is folded in; the live one's partial line is not.
    rows = live.load_rows(DURING)
    assert sorted(rows.game_id.tolist()) == [OLD_GAME, GAME]
    assert live.edge_day_lines(DURING) == {1: (4, 9, 0, 0, 0, 31, 0, 0, 0, 0, 0, 0)}


def test_an_empty_scoreboard_never_wipes_the_games_already_known(files):
    # 2026-11-02: one empty answer mid-evening replaced the 15 known games, and with no
    # games left to tip the poll never looked again that night.
    _write_logs([(1, DEN, GAME, DAY_INT, 31.0)])
    scoreboard, _ = _board(status_final=2)
    live.poll_games(DURING, scoreboard=scoreboard, fetch_logs=lambda ids: None)
    live.poll_games(DURING, scoreboard=lambda day: [], fetch_logs=lambda ids: None)
    assert {g["id"] for g in live.read_finals()["games"]} == {GAME, LIVE_GAME}

    final, _ = _board()
    assert live.poll_games(DURING, scoreboard=final, fetch_logs=lambda ids: None) == [GAME]


def test_an_empty_scoreboard_is_asked_again_after_a_while(files):
    _write_logs([(1, DEN, GAME, DAY_INT, 31.0)])
    calls = []

    def empty(day):
        calls.append(day)
        return []
    live.poll_games(DURING, scoreboard=empty, fetch_logs=lambda ids: None)
    live.poll_games(DURING.replace(minute=10), scoreboard=empty, fetch_logs=lambda ids: None)
    assert len(calls) == 1                  # an off day is not asked every five minutes

    # ...but it is not believed for the rest of the day either.
    later = DURING + live.EMPTY_SCOREBOARD_RETRY
    scoreboard, _ = _board()
    assert live.poll_games(later, scoreboard=scoreboard, fetch_logs=lambda ids: None) == [GAME]


def test_the_next_day_starts_a_fresh_record(files):
    _write_logs([(1, DEN, GAME, DAY_INT, 31.0)])
    scoreboard, _ = _board()
    live.poll_games(DURING, scoreboard=scoreboard, fetch_logs=lambda ids: None)
    assert live.logged_finals(DAY) == {GAME}
    # After the next 8 AM the day is simply finished: every row of it counts.
    tomorrow = datetime(2026, 11, 5, 9, 0)
    assert live.logged_finals(date(2026, 11, 5)) == set()
    assert live.load_rows(tomorrow).game_id.tolist() == [GAME]


def test_games_left_drops_a_game_the_moment_it_is_final(files):
    _write_logs([(1, DEN, GAME, DAY_INT, 31.0)])
    nuggets = replace(make_player("Den"), team="DEN")
    before, _ = games_left_by_player([nuggets], DURING)
    scoreboard, _ = _board()
    live.poll_games(DURING, scoreboard=scoreboard, fetch_logs=lambda ids: None)
    after, week = games_left_by_player([nuggets], DURING)
    assert after[nuggets.person_id] == before[nuggets.person_id] - 1
    assert week["final_today"] == 1


def test_the_sim_never_simulates_a_game_already_final():
    from backend.fbb.api.simulator import LiveWeek, default_games
    from backend.fbb.pricing.board import static_board

    from backend.fbb.sim.schedule import load_schedule

    board = static_board()
    schedule = load_schedule()
    column = list(schedule.dates).index(DAY)

    def plays(p):
        try:
            return bool(schedule.plays[schedule.team_rows([p.team])[0], column])
        except (KeyError, TypeError):
            return False
    player = next(p for p in board.pool.players if p.team and plays(p))
    index = board.pool.players.index(player)
    days = tuple(date(2026, 11, 2 + i) for i in range(7))
    common = dict(number=3, days=days, finished=frozenset(days[:2]), inferred=False,
                  pairs=(), periods=(), cutoff=DAY)
    lineup = [(index, [True] * 7, False)]
    without = default_games(board, lineup, LiveWeek(lines={}, **common))
    line = (4, 9, 0, 0, 0, 31, 0, 0, 0, 0, 0, 0)
    week = LiveWeek(lines={"Me": ((DAY.isoformat(), player.person_id, player.name, line),)},
                    **common)
    with_final = default_games(board, lineup, week)
    assert (player.person_id, DAY.isoformat()) in week.played()
    assert week.base("Me")[5] == 31
    # His game today is in the base, so it is one fewer game to simulate.
    assert with_final[player.person_id] == without[player.person_id] - 1


def test_a_player_whose_team_game_is_final_but_has_no_line_is_not_simulated():
    from backend.fbb.api.simulator import LiveWeek, default_games
    from backend.fbb.pricing.board import static_board
    from backend.fbb.sim.schedule import TRICODE_ALIASES, load_schedule

    board = static_board()
    schedule = load_schedule()
    column = list(schedule.dates).index(DAY)
    player = next(
        p for p in board.pool.players if p.team
        and TRICODE_ALIASES.get(p.team, p.team) in schedule.tricodes
        and schedule.plays[schedule.team_rows([p.team])[0], column]
    )
    index = board.pool.players.index(player)
    days = tuple(date(2026, 11, 2 + i) for i in range(7))
    common = dict(number=3, days=days, finished=frozenset(days[:2]), inferred=False,
                  pairs=(), periods=(), cutoff=DAY, lines={})
    lineup = [(index, [True] * 7, False)]
    before = default_games(board, lineup, LiveWeek(**common))[player.person_id]
    done = LiveWeek(done_today=frozenset({TRICODE_ALIASES.get(player.team, player.team)}),
                    **common)
    assert done.over(player.team, DAY)
    assert default_games(board, lineup, done)[player.person_id] == before - 1


def test_a_synthetic_id_rookie_finds_his_games_by_name():
    from backend.fbb.projections.identity import SYNTHETIC_ID_BASE
    from backend.fbb.sim.gamelogs import GameRows

    rookie = replace(make_player("Darius Acuff Jr."), person_id=SYNTHETIC_ID_BASE + 7)
    veteran = make_player("Somebody Else")
    rows = GameRows(
        season="2026-27",
        person_id=np.array([1642999, veteran.person_id], dtype=np.int64),
        team_id=np.array([DEN, DEN], dtype=np.int64),
        game_id=np.array([GAME, GAME], dtype=np.int64),
        date=np.array([DAY_INT, DAY_INT], dtype=np.int64),
        stats=np.ones((2, 12)), minutes=np.full(2, 20.0),
        name=np.array(["Darius Acuff Jr", "Somebody Else"]),
    )
    aligned = live.align_ids(rows, [rookie, veteran])
    assert aligned.person_id.tolist() == [rookie.person_id, veteran.person_id]
    assert live.apply_live([rookie, veteran], rows)[0].live_games == 1


def test_the_refresh_wait_ends_on_waking_not_five_minutes_later():
    from backend.fbb.api import live_projections

    now = [0.0]
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        now[0] += seconds
        if len(naps) == 2:
            now[0] += 3600          # the lid closes mid-wait for an hour

    live_projections._wait(live_projections.CHECK_SECONDS, clock=lambda: now[0], sleep=sleep)
    # Two steps and the wake: the wall clock says the wait is long over, so it ends there.
    assert naps == [live_projections.STEP_SECONDS] * 2


def test_the_poll_hands_every_final_of_the_day_to_the_fetch(files):
    # The fetch replaces the whole cache, so a game filled from its box score earlier
    # must be filled again while PlayerGameLogs still lacks it, or it drops out.
    _write_logs([(1, DEN, GAME, DAY_INT, 31.0)])
    scoreboard, _ = _board()
    live.poll_games(DURING, scoreboard=scoreboard, fetch_logs=lambda ids: None)
    seen = []
    both_final, _ = _board(status_live=3)
    live.poll_games(DURING, scoreboard=both_final, fetch_logs=seen.append)
    assert seen == [{GAME, LIVE_GAME}]


def _box(players):
    """A BoxScoreTraditionalV3 answer: (team_id, person_id, first, last, minutes, pts)."""
    def side(team_id):
        return {"teamId": team_id, "players": [
            {"personId": pid, "firstName": first, "familyName": last,
             "statistics": {"minutes": mins, "fieldGoalsMade": 4, "fieldGoalsAttempted": 9,
                            "freeThrowsMade": 0, "freeThrowsAttempted": 0,
                            "threePointersMade": 0, "points": pts, "reboundsTotal": 5,
                            "assists": 2, "steals": 1, "blocks": 0, "turnovers": 3,
                            "foulsPersonal": 2}}
            for tid, pid, first, last, mins, pts in players if tid == team_id]}
    return {"boxScoreTraditional": {"homeTeam": side(DEN), "awayTeam": side(LAL)}}


_PGL_HEADERS = ["PLAYER_ID", "PLAYER_NAME", "TEAM_ID", "GAME_ID", "GAME_DATE", "MIN",
                "FGM", "FGA", "FG3M", "FTM", "FTA", "REB", "AST", "TOV", "STL", "BLK",
                "PF", "PTS"]


def test_a_final_missing_from_the_season_logs_is_filled_from_its_box_score(
        files, monkeypatch):
    from types import SimpleNamespace

    from backend.fbb.sim import gamelogs
    from nba_api.stats.endpoints import boxscoretraditionalv3, playergamelogs

    old_row = [9, "Old Guy", DEN, f"{OLD_GAME:010d}", "2026-11-01T00:00:00", 30.0,
               4, 9, 0, 0, 0, 5, 2, 3, 1, 0, 2, 8]
    monkeypatch.setattr(playergamelogs, "PlayerGameLogs", lambda **kw: SimpleNamespace(
        get_dict=lambda: {"resultSets": [{"headers": _PGL_HEADERS, "rowSet": [old_row]}]}))
    asked = []

    def box(game_id, timeout):
        asked.append(game_id)
        return SimpleNamespace(get_dict=lambda: _box([
            (DEN, 1, "Nikola", "Jokic", "34:30", 31),
            (DEN, 3, "Bench", "Guy", "", 0),             # DNP: no row, no game played
            (LAL, 2, "LeBron", "James", "20:15", 12),
        ]))
    monkeypatch.setattr(boxscoretraditionalv3, "BoxScoreTraditionalV3", box)

    gamelogs.fetch_game_logs("2026-27", path=live.logs_path(),
                             fill={GAME: DAY, OLD_GAME: date(2026, 11, 1)})
    assert asked == [f"{GAME:010d}"]                  # the logged game is not re-asked
    rows = gamelogs.load_game_rows("2026-27", path=live.logs_path())
    filled = rows.game_id == GAME
    assert sorted(rows.person_id[filled].tolist()) == [1, 2]
    assert set(rows.date[filled].tolist()) == {DAY_INT}
    k = int(np.flatnonzero(rows.person_id == 1)[0])
    assert rows.team_id[k] == DEN and rows.name[k] == "Nikola Jokic"
    assert rows.minutes[k] == pytest.approx(34.5)
    assert rows.stats[k].tolist() == [4, 9, 0, 0, 0, 31, 5, 2, 1, 0, 3, 2]
