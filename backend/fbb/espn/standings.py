"""ESPN's standings and the playoff bracket they project, for the League Board.

WHAT ESPN STATES, read straight off the league (views `mTeam`, `mSettings`, `mStatus`,
`mMatchupScore`):

    settings.scheduleSettings.divisions[]           id / name
    settings.scheduleSettings.matchupPeriodCount    regular-season matchup periods
    settings.scheduleSettings.playoffTeamCount / playoffMatchupPeriodLength / playoffReseed
    teams[].divisionId / .playoffSeed / .record.overall / .record.division
    schedule[].playoffTierType == "WINNERS_BRACKET" / .winner     once the playoffs start

`playoffSeed` is ESPN's own seeding of the standings as they are today, its tiebreakers
and division winners included, so this module never re-derives an order from records.

WHAT IS INFERRED: THE BRACKET'S SHAPE. Until the playoffs start ESPN's schedule holds no
playoff matchups, and its bracket page draws a projection client-side. This draws the
standard seeded bracket: pad the field to the next power of two with byes and pair seeds
the usual way (1 v 16, 8 v 9, ...), a bye being a "game" against a seed that does not exist.
For this league's 10 teams in 4 rounds that is forced anyway -- round one must cut ten to
eight, so seeds 1-6 sit and it is 7 v 10 and 8 v 9 -- and with `playoffReseed` false the
later rounds are fixed: 1 meets the 8/9 winner, 2 the 7/10 winner. A league that reseeds
gets the same fixed bracket with a note saying later rounds may pair differently.

Once ESPN has played a winners-bracket matchup its `winner` is a fact, and the round's
pick is locked to it.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from .client import EspnError, _clean, fetch_raw

STANDINGS_VIEWS = ("mTeam", "mSettings", "mStatus", "mMatchupScore")

#: Standings move once a night (ESPN's nightly processor); a page reload inside this
#: window reuses the last answer instead of asking ESPN again.
CACHE_SECONDS = 600


@dataclass(frozen=True)
class Record:
    wins: int
    losses: int
    ties: int
    percentage: float
    games_back: float
    streak_type: str      # "WIN", "LOSS", "TIE", or "" before any matchup
    streak_length: int


@dataclass(frozen=True)
class Standing:
    team_id: int
    name: str
    abbrev: str
    division_id: int
    seed: int
    overall: Record
    division: Record


@dataclass(frozen=True)
class Standings:
    divisions: tuple[tuple[int, str], ...]
    teams: tuple[Standing, ...]
    playoff_teams: int
    regular_periods: int
    #: Matchup periods per playoff round.
    round_length: int
    reseed: bool
    seeding_rule: str
    current_period: int
    #: frozenset({team id, team id}) -> winning team id, for every winners-bracket
    #: matchup ESPN has decided. A pair meets at most once in a bracket, so the pair is key.
    decided: Mapping[frozenset, int]

    @property
    def rounds(self) -> int:
        return max(1, (self.playoff_teams - 1).bit_length()) if self.playoff_teams > 1 else 0

    def seeded(self) -> list[Standing]:
        """The playoff field, best seed first."""
        return sorted(self.teams, key=lambda t: t.seed)[: self.playoff_teams]


def _record(raw: Mapping | None) -> Record:
    raw = raw or {}
    return Record(
        wins=int(raw.get("wins") or 0),
        losses=int(raw.get("losses") or 0),
        ties=int(raw.get("ties") or 0),
        percentage=float(raw.get("percentage") or 0.0),
        games_back=float(raw.get("gamesBack") or 0.0),
        streak_type=str(raw.get("streakType") or ""),
        streak_length=int(raw.get("streakLength") or 0),
    )


def parse_standings(raw: Mapping) -> Standings:
    if not isinstance(raw, Mapping) or "teams" not in raw:
        raise EspnError("ESPN's response had no teams in it; is the league id right?")
    schedule_settings = (raw.get("settings") or {}).get("scheduleSettings") or {}
    status = raw.get("status") or {}

    teams = []
    for team in raw["teams"]:
        record = team.get("record") or {}
        name = team.get("name") or f"{team.get('location', '')} {team.get('nickname', '')}"
        teams.append(Standing(
            team_id=int(team["id"]),
            name=_clean(name) or f"Team {team['id']}",
            abbrev=_clean(team.get("abbrev") or ""),
            division_id=int(team.get("divisionId") or 0),
            seed=int(team.get("playoffSeed") or 0) or 999,
            overall=_record(record.get("overall")),
            division=_record(record.get("division")),
        ))
    # A team ESPN has not seeded (0) sorts last, then by team id, so the order is stable.
    teams.sort(key=lambda t: (t.seed, t.team_id))

    divisions = tuple(
        (int(d["id"]), _clean(d.get("name") or f"Division {d['id']}"))
        for d in schedule_settings.get("divisions") or [] if "id" in d
    )
    known = {d for d, _ in divisions}
    divisions += tuple(sorted(
        (d, f"Division {d}") for d in {t.division_id for t in teams} - known
    ))

    decided: dict[frozenset, int] = {}
    for matchup in raw.get("schedule") or []:
        if matchup.get("playoffTierType") != "WINNERS_BRACKET":
            continue
        home = (matchup.get("home") or {}).get("teamId")
        away = (matchup.get("away") or {}).get("teamId")
        winner = matchup.get("winner")
        if home is None or away is None or winner not in ("HOME", "AWAY"):
            continue
        decided[frozenset((int(home), int(away)))] = int(home if winner == "HOME" else away)

    playoff_teams = int(schedule_settings.get("playoffTeamCount") or 0)
    return Standings(
        divisions=divisions,
        teams=tuple(teams),
        playoff_teams=min(playoff_teams, len(teams)),
        regular_periods=int(schedule_settings.get("matchupPeriodCount") or 0),
        round_length=int(schedule_settings.get("playoffMatchupPeriodLength") or 1),
        reseed=bool(schedule_settings.get("playoffReseed")),
        seeding_rule=str(schedule_settings.get("playoffSeedingRule") or ""),
        current_period=int(status.get("currentMatchupPeriod") or 0),
        decided=decided,
    )


# -- the bracket -------------------------------------------------------------------------

def seed_order(size: int) -> list[int]:
    """Seeds in bracket order for a power-of-two field: adjacent pairs meet in round one,
    adjacent pairs of pairs in round two, and so on. 8 -> [1, 8, 4, 5, 2, 7, 3, 6].

    Built by doubling: every seed s in the half-size order is joined by its mirror
    2n + 1 - s, which keeps the top seeds apart until the last possible round.
    """
    order = [1]
    while len(order) < size:
        n = len(order) * 2
        order = [x for s in order for x in (s, n + 1 - s)]
    return order


def bracket_rounds(teams: int) -> list[list[dict]]:
    """The fixed seeded bracket for `teams` seeds, as rounds of matches.

    Each match is `{"id": "r1m0", "slots": [slot, slot], "position": k}` and a slot is
    `{"seed": n}` or `{"from": match id}` for that match's winner. A bye never appears as a
    match: the seed it would have been played by goes straight into the next round as
    `{"seed": n}`. `position` is the match's place among its round's 2^(rounds - r) spots,
    byes counted, which is what lets the page draw round one's few real games level with
    the round-two slot each one feeds.
    """
    if teams < 2:
        return []
    size = 1 << (teams - 1).bit_length()
    # One entry per position: a slot, or None for a bye seed that does not exist.
    positions: list[dict | None] = [{"seed": s} if s <= teams else None
                                    for s in seed_order(size)]
    rounds = []
    number = 1
    while len(positions) > 1:
        matches, nxt = [], []
        for position, (a, b) in enumerate(zip(positions[::2], positions[1::2])):
            if a is None or b is None:
                nxt.append(a or b)          # a bye: the real seed walks through
                continue
            match = {"id": f"r{number}m{len(matches)}", "slots": [a, b],
                     "position": position}
            matches.append(match)
            nxt.append({"from": match["id"]})
        rounds.append(matches)
        positions = nxt
        number += 1
    return rounds


# -- fetching, with a short cache --------------------------------------------------------

_lock = threading.Lock()
_cache: dict[tuple, tuple[float, dict]] = {}


def load_standings_raw(league_id: int, season: int, credentials: Mapping[str, str], *,
                       fetch: Callable[..., dict] | None = None,
                       clock: Callable[[], float] | None = None) -> tuple[dict, str | None]:
    """(ESPN's raw answer, a note or None). NETWORK CALL, at most once per
    `CACHE_SECONDS`. If ESPN fails and an older answer is cached, that one is returned with
    a note saying so; with nothing cached, the `EspnError` propagates."""
    fetch = fetch or fetch_raw
    clock = clock or time.monotonic
    key = (league_id, season)
    with _lock:
        hit = _cache.get(key)
        if hit is not None and clock() - hit[0] < CACHE_SECONDS:
            return hit[1], None
        try:
            raw = fetch(league_id, season, credentials, views=STANDINGS_VIEWS)
        except EspnError as exc:
            if hit is None:
                raise
            return hit[1], f"ESPN could not be reached ({exc}); these standings are older."
        _cache[key] = (clock(), raw)
        return raw, None


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def round_periods(standings: Standings, number: int) -> Sequence[int]:
    """The matchup periods playoff round `number` (from 1) is played over."""
    first = standings.regular_periods + (number - 1) * standings.round_length + 1
    return list(range(first, first + standings.round_length))
