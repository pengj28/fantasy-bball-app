"""ESPN standings and the projected playoff bracket (`espn/standings.py`,
`api/espn.standings_payload`). Offline: every ESPN answer here is built by hand in the
shape the live league returned on 2026-12-22."""
from __future__ import annotations

import pytest

from backend.fbb.espn import config as espn_config
from backend.fbb.espn.client import EspnUnavailable
from backend.fbb.espn.config import EspnConfig
from backend.fbb.espn.standings import (
    bracket_rounds, clear_cache, load_standings_raw, parse_standings, seed_order,
)
from backend.fbb.settings import LeagueSettings, reset_settings


def record(w, l, t=0, gb=0.0, streak=("WIN", 1)) -> dict:
    return {"wins": w, "losses": l, "ties": t, "percentage": (w + t / 2) / max(w + l + t, 1),
            "gamesBack": gb, "streakType": streak[0], "streakLength": streak[1]}


def raw_standings(n: int = 12, *, playoff_teams: int = 10, divisions=((2, "North"),),
                  schedule=(), current: int = 10) -> dict:
    """Team i (1..n) is seeded i, in division `divisions[i % len(divisions)]`."""
    return {
        "id": 777, "seasonId": 2027,
        "status": {"currentMatchupPeriod": current, "finalScoringPeriod": 167},
        "settings": {"name": "Test", "scheduleSettings": {
            "divisions": [{"id": d, "name": name, "size": 0} for d, name in divisions],
            "matchupPeriodCount": 19, "playoffMatchupPeriodLength": 1,
            "playoffReseed": False, "playoffSeedingRule": "H2H_RECORD",
            "playoffTeamCount": playoff_teams,
        }},
        "teams": [
            {"id": i, "name": f"  ESPN  {i} ", "abbrev": f"E{i}",
             "divisionId": divisions[i % len(divisions)][0], "playoffSeed": i,
             "record": {"overall": record(n - i, i - 1, gb=i - 1.0),
                        "division": record(1, 0)}}
            for i in range(1, n + 1)
        ],
        "schedule": list(schedule),
    }


@pytest.fixture(autouse=True)
def clean_state():
    names = tuple(f"T{i}" for i in range(1, 13))
    reset_settings(LeagueSettings(teams=12, team_names=names, my_team="T7"))
    espn_config.save_config(EspnConfig(
        league_id=777, season=2027, team_map={i: f"T{i}" for i in range(1, 12)},
    ))
    clear_cache()
    yield
    clear_cache()
    reset_settings()
    espn_config.save_config(EspnConfig())


# -- the bracket's shape -------------------------------------------------------------

def test_seed_order_keeps_the_top_seeds_apart():
    assert seed_order(8) == [1, 8, 4, 5, 2, 7, 3, 6]
    assert seed_order(16)[:4] == [1, 16, 8, 9]


def test_ten_teams_give_six_byes_and_a_fixed_bracket():
    rounds = bracket_rounds(10)
    assert len(rounds) == 4
    assert [m["slots"] for m in rounds[0]] == [
        [{"seed": 8}, {"seed": 9}], [{"seed": 7}, {"seed": 10}],
    ]
    # No reseeding: 1 meets the 8/9 winner, 2 the 7/10 winner.
    assert [m["slots"] for m in rounds[1]] == [
        [{"seed": 1}, {"from": "r1m0"}], [{"seed": 4}, {"seed": 5}],
        [{"seed": 2}, {"from": "r1m1"}], [{"seed": 3}, {"seed": 6}],
    ]
    assert [len(r) for r in rounds] == [2, 4, 2, 1]
    # Round one's games sit among eight spots, six of them byes: 8/9 feeds spot 1
    # (seed 1's round-two match), 7/10 spot 5 (seed 2's). Later rounds have no byes.
    assert [m["position"] for m in rounds[0]] == [1, 5]
    assert [[m["position"] for m in r] for r in rounds[1:]] == [[0, 1, 2, 3], [0, 1], [0]]


def test_a_power_of_two_field_has_no_byes():
    rounds = bracket_rounds(4)
    assert [m["slots"] for m in rounds[0]] == [
        [{"seed": 1}, {"seed": 4}], [{"seed": 2}, {"seed": 3}],
    ]
    assert rounds[1] == [{"id": "r2m0", "slots": [{"from": "r1m0"}, {"from": "r1m1"}],
                          "position": 0}]


@pytest.mark.parametrize("teams", range(2, 17))
def test_every_seed_appears_exactly_once(teams):
    rounds = bracket_rounds(teams)
    seeds = [s["seed"] for r in rounds for m in r for s in m["slots"] if "seed" in s]
    assert sorted(seeds) == list(range(1, teams + 1))
    assert len(rounds[-1]) == 1


# -- parsing -------------------------------------------------------------------------

def test_parse_reads_seeds_records_and_divisions():
    raw = raw_standings(divisions=((1, "East"), (2, "West")))
    raw["teams"][0]["divisionId"] = 9            # a division the settings never named
    s = parse_standings(raw)
    assert s.divisions == ((1, "East"), (2, "West"), (9, "Division 9"))
    assert s.teams[0].name == "ESPN 1"
    assert s.teams[0].overall.wins == 11 and s.teams[0].overall.games_back == 0.0
    assert [t.seed for t in s.seeded()] == list(range(1, 11))
    assert s.rounds == 4


def test_only_a_decided_winners_bracket_matchup_counts():
    schedule = [
        {"matchupPeriodId": 20, "playoffTierType": "WINNERS_BRACKET", "winner": "AWAY",
         "home": {"teamId": 8}, "away": {"teamId": 9}},
        {"matchupPeriodId": 20, "playoffTierType": "WINNERS_BRACKET", "winner": "UNDECIDED",
         "home": {"teamId": 7}, "away": {"teamId": 10}},
        {"matchupPeriodId": 20, "playoffTierType": "LOSERS_CONSOLATION_LADDER",
         "winner": "HOME", "home": {"teamId": 11}, "away": {"teamId": 12}},
    ]
    s = parse_standings(raw_standings(schedule=schedule))
    assert s.decided == {frozenset((8, 9)): 9}


# -- the cache -----------------------------------------------------------------------

def test_a_failed_refetch_serves_the_older_answer_with_a_note():
    answers = [raw_standings(), EspnUnavailable("down")]

    def fetch(*args, **kwargs):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    now = [0.0]
    first, note = load_standings_raw(777, 2027, {}, fetch=fetch, clock=lambda: now[0])
    assert note is None
    now[0] = 10_000.0
    again, note = load_standings_raw(777, 2027, {}, fetch=fetch, clock=lambda: now[0])
    assert again is first and "older" in note


def test_with_nothing_cached_the_error_reaches_the_page():
    def fetch(*args, **kwargs):
        raise EspnUnavailable("down")

    with pytest.raises(EspnUnavailable):
        load_standings_raw(777, 2027, {}, fetch=fetch)


# -- the payload ---------------------------------------------------------------------

def payload(raw):
    from backend.fbb.api.espn import standings_payload
    return standings_payload(fetch=lambda *a, **k: raw, nba_dates=())


def test_payload_puts_our_names_beside_espn_teams():
    p = payload(raw_standings())
    rows = p["divisions"][0]["teams"]
    assert rows[0]["team"] == "T1" and rows[0]["name"] == "ESPN 1"
    assert rows[6]["is_me"] and rows[6]["streak"] == "W1"
    assert rows[11]["team"] is None              # an unlinked ESPN team stays visible
    assert [r["in_playoffs"] for r in rows] == [True] * 10 + [False] * 2
    assert [s["seed"] for s in p["playoffs"]["seeds"]] == list(range(1, 11))
    assert p["playoffs"]["rounds"][0]["periods"] == [20]
    assert p["playoffs"]["rounds"][-1]["label"] == "Final"
    assert p["playoffs"]["started"] is False


def test_espn_results_lock_the_bracket_round_by_round():
    schedule = [
        {"matchupPeriodId": 20, "playoffTierType": "WINNERS_BRACKET", "winner": "AWAY",
         "home": {"teamId": 8}, "away": {"teamId": 9}},
        # Seed 1 beat the 8/9 winner (seed 9) in round two.
        {"matchupPeriodId": 21, "playoffTierType": "WINNERS_BRACKET", "winner": "HOME",
         "home": {"teamId": 1}, "away": {"teamId": 9}},
    ]
    rounds = payload(raw_standings(schedule=schedule, current=21))["playoffs"]["rounds"]
    assert rounds[0]["matches"][0]["winner"] == 9
    assert rounds[0]["matches"][1]["winner"] is None
    assert rounds[1]["matches"][0]["winner"] == 1


def test_no_link_is_not_an_error():
    espn_config.save_config(EspnConfig())
    from backend.fbb.api.espn import standings_payload
    assert standings_payload(fetch=lambda *a, **k: pytest.fail("no fetch")) == {
        "configured": False,
    }
