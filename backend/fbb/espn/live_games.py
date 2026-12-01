"""Games under way tonight: each started player's line so far, and how much of his game is left.

SEASON HELPER ONLY, for the Matchup sim (`api.espn.live_week`). Until a game is final the
sim knew nothing about it: a player 30 minutes into a 40-point night was still a whole
game drawn from his projection. Now his line so far is banked like a final's, and only
the minutes he has left are drawn (`sim.week`, "A GAME UNDER WAY").

TWO ESPN READS, BOTH ALREADY CHEAP:

  * THE LINES come from the fantasy roster read the sim already makes for tonight's
    lineup slots (`matchups.load_day_roster`). For every rostered player whose game has
    started, ESPN's split for the day holds his line so far and his minutes (stat 40),
    and the split's id is "05" + the ESPN event id of his game. That last part matters:
    the player record's `proTeamId` is only the fallback for a player with no line yet.
  * THE CLOCKS come from ESPN's public scoreboard (site.api.espn.com, no cookies): each
    event's state (pre / in / post), period, and seconds left in the period.

THE NBA'S OWN FEEDS CANNOT DO THIS. Checked 2026-11-30 at 8:40 PM ET, six games live:
stats.nba.com's BoxScoreTraditionalV3 and V2 return empty player lists until a game is
final, and the cdn.nba.com live feeds answer 403 to scripts (see `projections.live`).
ScoreboardV3 has a clock, but it ran several minutes behind ESPN's.

HOW MUCH OF A GAME IS LEFT (`minutes_left`): his projected minutes, less what he has
played, never more than the game has left:

    left = min(max(mpg * L / 48 - played, 0), minutes left in the game)

L is the game's length so far: 48, plus 5 per overtime period reached. Without it a
starter who has played his 36 by the end of regulation would sit out every overtime. The
minutes are ESPN's, in whole minutes.

A PLAYER RULED OUT HAS NOTHING LEFT. On 2026-11-30 Murray, Gordon, Braun and Reed sat
at 0 minutes into the third quarter of DEN-DET, and the rule above still gave each 55% to
100% of a game. ESPN's roster read marks every one of them `injuryStatus: OUT`, so a
player with no minutes yet and that status is drawn nothing (`out_tonight`). Only with no
minutes: an OUT tag on a player who has played is either stale or an exit mid-game, and
the read cannot tell which.

WHAT THIS DOES NOT KNOW: a player who has left with an injury or been ejected still has
minutes left by this rule, so his remainder is drawn until the game ends.
"""
from __future__ import annotations

import json
import threading
import time as _time
import urllib.request
from dataclasses import dataclass
from datetime import date
from typing import Callable, Mapping

from .matchups import RAW_STAT_IDS

SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"

#: How long one scoreboard answer is reused. A page polling every minute costs one
#: request a minute however many tabs are open.
CLOCK_SECONDS = 60

# STRUCTURAL -- the NBA's rules.
QUARTERS = 4
QUARTER_MINUTES = 12.0
OVERTIME_MINUTES = 5.0
REGULATION_MINUTES = QUARTERS * QUARTER_MINUTES

#: ESPN's stat id for minutes played.
MINUTES_STAT = 40


@dataclass(frozen=True)
class GameClock:
    """One ESPN event's state. `seconds` is the time on the clock in `period`."""

    event_id: int
    state: str                         # "pre", "in" or "post"
    period: int
    seconds: float
    #: ESPN pro team ids and abbreviations of the two sides.
    team_ids: tuple[int, ...]
    abbrevs: tuple[str, ...]
    #: ESPN's short description, e.g. "6:00 - 3rd", "Halftime", "Final".
    detail: str = ""

    @property
    def started(self) -> bool:
        return self.state in ("in", "post")

    def length(self) -> float:
        """Minutes in the game as far as it has gone: 48, plus 5 per overtime reached."""
        return REGULATION_MINUTES + OVERTIME_MINUTES * max(0, self.period - QUARTERS)

    def game_left(self) -> float:
        """Minutes of game clock still to run. A tie at the end of regulation reads 0
        until overtime starts."""
        if self.state == "post":
            return 0.0
        if self.state == "pre" or self.period < 1:
            return REGULATION_MINUTES
        on_clock = max(self.seconds, 0.0) / 60.0
        if self.period <= QUARTERS:
            return (QUARTERS - self.period) * QUARTER_MINUTES + on_clock
        return on_clock


def minutes_left(mpg: float, played: float, clock: GameClock) -> float:
    """Expected minutes a player still plays: his projected minutes, scaled to the
    game's length, less what he has played, capped at what the game has left."""
    expected = mpg * clock.length() / REGULATION_MINUTES
    return float(min(max(expected - played, 0.0), clock.game_left()))


def parse_scoreboard(raw: Mapping) -> dict[int, GameClock]:
    """ESPN event id -> its clock, from the public scoreboard's JSON."""
    out = {}
    for event in raw.get("events") or []:
        competition = (event.get("competitions") or [{}])[0]
        status = competition.get("status") or event.get("status") or {}
        kind = status.get("type") or {}
        teams = [c.get("team") or {} for c in competition.get("competitors") or []]
        out[int(event["id"])] = GameClock(
            event_id=int(event["id"]),
            state=str(kind.get("state", "pre")),
            period=int(status.get("period") or 0),
            seconds=float(status.get("clock") or 0.0),
            team_ids=tuple(int(t["id"]) for t in teams if "id" in t),
            abbrevs=tuple(str(t["abbreviation"]) for t in teams if "abbreviation" in t),
            detail=str(kind.get("shortDetail") or kind.get("detail") or ""),
        )
    return out


def fetch_scoreboard(day: date, *, timeout: float = 15.0) -> dict:
    """ESPN's public NBA scoreboard for one date. NETWORK CALL."""
    request = urllib.request.Request(
        f"{SCOREBOARD_URL}?dates={day:%Y%m%d}",
        headers={"Accept": "application/json", "User-Agent": "fantasy-bball-app"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


_clocks: dict[str, tuple[float, dict[int, GameClock]]] = {}
_clock_lock = threading.Lock()


def load_clocks(day: date, *, fetch: Callable[[date], dict] | None = None,
                clock: Callable[[], float] | None = None) -> dict[int, GameClock]:
    """`parse_scoreboard` for `day`, at most one request per `CLOCK_SECONDS`. Raises
    whatever `fetch` raises."""
    fetch = fetch or fetch_scoreboard
    clock = clock or _time.monotonic
    key = day.isoformat()
    with _clock_lock:
        hit = _clocks.get(key)
        if hit is not None and clock() - hit[0] < CLOCK_SECONDS:
            return hit[1]
    out = parse_scoreboard(fetch(day))
    with _clock_lock:
        _clocks.clear()               # only the cutoff day is ever asked for
        _clocks[key] = (clock(), out)
    return out


@dataclass(frozen=True)
class LiveLine:
    """A rostered player's line so far tonight, from the fantasy roster read."""

    espn_id: int
    name: str
    pro_team: int | None
    #: The ESPN event the line is from, or None for a player with no line yet.
    event_id: int | None
    minutes: float
    #: 12 stats, `variance.RAW_STATS` order. Zeros for a player with no line yet.
    line: tuple[int, ...]
    #: ESPN's `injuryStatus`, e.g. "ACTIVE", "DAY_TO_DAY", "OUT".
    injury: str | None = None

    @property
    def out_tonight(self) -> bool:
        """Ruled out and has not played: nothing of his game is left to draw."""
        return self.injury == "OUT" and self.minutes <= 0


def parse_live_lines(raw: Mapping, scoring_period: int) -> dict[int, LiveLine]:
    """ESPN player id -> his line so far on `scoring_period`, for EVERY rostered player,
    bench and IR too. One with no split for the day gets zeros and no event."""
    out = {}
    for team in raw.get("teams") or []:
        for entry in (team.get("roster") or {}).get("entries") or []:
            player = (entry.get("playerPoolEntry") or {}).get("player") or {}
            espn_id = int(entry["playerId"])
            line, minutes, event = (0,) * len(RAW_STAT_IDS), 0.0, None
            for split in player.get("stats") or []:
                if (split.get("scoringPeriodId") == scoring_period
                        and split.get("statSourceId") == 0
                        and split.get("statSplitTypeId") == 5 and split.get("stats")):
                    stats = split["stats"]
                    line = tuple(int(round(stats.get(str(i), 0))) for i in RAW_STAT_IDS.values())
                    minutes = float(stats.get(str(MINUTES_STAT), 0.0))
                    event = _event_of(split.get("id"))
            pro_team = player.get("proTeamId")
            out[espn_id] = LiveLine(
                espn_id=espn_id,
                name=" ".join(str(player.get("fullName", "")).split()),
                pro_team=int(pro_team) if pro_team is not None else None,
                event_id=event, minutes=minutes, line=line,
                injury=player.get("injuryStatus"),
            )
    return out


def _event_of(split_id) -> int | None:
    """The ESPN event id inside a single-game split's id, "05" + event id."""
    text = str(split_id or "")
    if len(text) > 2 and text.startswith("05") and text[2:].isdigit():
        return int(text[2:])
    return None


def clock_for(line: LiveLine, clocks: Mapping[int, GameClock]) -> GameClock | None:
    """The game a player's line belongs to, by its event id, else by his pro team."""
    if line.event_id is not None and line.event_id in clocks:
        return clocks[line.event_id]
    if line.pro_team is None:
        return None
    return next((c for c in clocks.values() if line.pro_team in c.team_ids), None)
