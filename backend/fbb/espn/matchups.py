"""ESPN's head-to-head schedule and the days already played, for the Matchup sim.

Two things the simulator could not know on its own:

  * WHO PLAYS WHOM. ESPN's `schedule` lists every matchup period's pairings.
  * WHAT HAS ALREADY HAPPENED. A matchup that is half over is not a fresh week: the box
    scores of its finished days are facts. The sim adds them to both teams' totals and
    plays only the days that are left.

WHICH DAYS A MATCHUP PERIOD COVERS IS NOT PUBLISHED, and this is the one inference in this
module. ESPN numbers days exactly (scoring period k is the season's first game day plus
k-1 days, checked against every game of 2026-27), but `scheduleSettings.matchupPeriods`
only maps each period to a "week" id. So the calendar is built from Monday-Sunday weeks,
the first one running from opening night to its Sunday, and the last ending on
`status.finalScoringPeriod`. If there are more weeks than matchup periods, the extra week
must belong to a two-week matchup. ESPN makes the All-Star break one, so the two weeks the
break straddles are merged, the break being the longest run of no-game days in February.

The guess is CHECKED, not trusted. Every matchup in progress or finished reports the days
ESPN has credited to it (`pointsByScoringPeriod`), and a calendar those contradict is
thrown away for the first single merge that agrees with them. A two-week period that no
observed day has confirmed yet is marked `inferred` so the page can say so.

FINISHED MEANS FINISHED BY 8 AM. A day's games end after midnight on the West Coast, and
ESPN corrects stats overnight, so a day counts as played only once the local clock has
passed 8 AM the following morning. Each finished day is fetched once and cached for
good, which keeps the read path to at most one ESPN request per new day.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from .client import BENCH_SLOT, IR_SLOT, fetch_raw


#: The morning hour after which yesterday's games count as finished.
REFRESH_HOUR = 8

#: ESPN stat id for each of the simulator's raw stats (`variance.RAW_STATS` order).
RAW_STAT_IDS: Mapping[str, int] = {
    "fgm": 13, "fga": 14, "ftm": 15, "fta": 16, "fg3m": 17, "pts": 0,
    "reb": 6, "ast": 3, "stl": 2, "blk": 1, "tov": 11, "pf": 9,
}

SCHEDULE_VIEWS = ("mMatchupScore", "mStatus", "mSettings")


def cache_path() -> Path:
    from .. import workspace
    return workspace.path("espn_matchups.json", "FBB_ESPN_MATCHUPS_PATH")


@dataclass(frozen=True)
class Period:
    number: int
    start: date
    end: date
    #: ESPN team id pairs, (home, away).
    pairs: tuple[tuple[int, int], ...]
    #: A two-week period no played day has confirmed yet.
    inferred: bool = False

    @property
    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]


# -- the calendar ------------------------------------------------------------------------

def _weeks(opener: date, last: date) -> list[tuple[date, date]]:
    out, start = [], opener
    while start <= last:
        end = min(start + timedelta(days=6 - start.weekday()), last)
        out.append((start, end))
        start = end + timedelta(days=1)
    return out


def _all_star_gap(game_days: Iterable[date], opener: date,
                  last: date) -> tuple[date, date] | None:
    """(first, last) day of the longest run of no-game days in February, or None."""
    played = set(game_days)
    best: list[date] = []
    run: list[date] = []
    day = opener
    while day <= last:
        if day not in played and day.month == 2:
            run.append(day)
            if len(run) > len(best):
                best = list(run)
        else:
            run = []
        day += timedelta(days=1)
    return (best[0], best[-1]) if best else None


def calendar(opener: date, final_period: int, count: int, game_days: Iterable[date],
             observed: Mapping[int, set[int]] | None = None
             ) -> list[tuple[date, date, bool]] | None:
    """(start, end, merged) for each of `count` matchup periods, or None if no calendar
    with at most one two-week period is consistent with what ESPN has reported.

    `observed` maps a period number to the scoring-period ids ESPN has credited to it.
    """
    last = opener + timedelta(days=final_period - 1)
    weeks = _weeks(opener, last)
    observed = observed or {}

    def day_id(d: date) -> int:
        return (d - opener).days + 1

    def consistent(cal) -> bool:
        for number, ids in observed.items():
            if not 1 <= number <= len(cal):
                return False
            start, end, _ = cal[number - 1]
            if any(not day_id(start) <= i <= day_id(end) for i in ids):
                return False
        return True

    if len(weeks) == count:
        cal = [(s, e, False) for s, e in weeks]
        return cal if consistent(cal) else None
    if len(weeks) != count + 1:
        return None

    def merged_at(i: int):
        out = [(s, e, False) for s, e in weeks[:i]]
        out.append((weeks[i][0], weeks[i + 1][1], True))
        out += [(s, e, False) for s, e in weeks[i + 2:]]
        return out

    order = list(range(len(weeks) - 1))
    gap = _all_star_gap(game_days, opener, last)
    if gap is not None:
        # The pair the break sits in, first. A break straddling a Sunday (2026-27's runs
        # Friday to Wednesday) names its two weeks outright; one inside a single week
        # tries that week with the next, then with the previous.
        first, final = (next(i for i, (s, e) in enumerate(weeks) if s <= d <= e) for d in gap)
        preferred = [first] if final == first + 1 else [first, first - 1]
        order = [i for i in preferred if 0 <= i < len(weeks) - 1] + \
                [i for i in order if i not in preferred]
    for i in order:
        cal = merged_at(i)
        if consistent(cal):
            return cal
    return None


# -- parsing ESPN ------------------------------------------------------------------------

@dataclass(frozen=True)
class Schedule:
    periods: tuple[Period, ...]
    #: ESPN's last scoring period that has started, for the "finished" guard.
    latest_period: int

    def period_for(self, day: date) -> Period | None:
        return next((p for p in self.periods if p.start <= day <= p.end), None)


def parse_schedule(raw: Mapping, opener: date, game_days: Iterable[date]) -> Schedule | None:
    settings = raw.get("settings") or {}
    status = raw.get("status") or {}
    final = status.get("finalScoringPeriod")
    count = len((settings.get("scheduleSettings") or {}).get("matchupPeriods") or {})
    if not final or not count:
        return None

    pairs: dict[int, list[tuple[int, int]]] = {}
    observed: dict[int, set[int]] = {}
    for matchup in raw.get("schedule") or []:
        number = int(matchup["matchupPeriodId"])
        home = (matchup.get("home") or {}).get("teamId")
        away = (matchup.get("away") or {}).get("teamId")
        if home is not None and away is not None:
            pairs.setdefault(number, []).append((int(home), int(away)))
        for side in ("home", "away"):
            for k in ((matchup.get(side) or {}).get("pointsByScoringPeriod") or {}):
                observed.setdefault(number, set()).add(int(k))

    cal = calendar(opener, int(final), count, game_days, observed)
    if cal is None:
        return None
    periods = []
    for number, (start, end, merged) in enumerate(cal, start=1):
        # A two-week period is confirmed once ESPN credits it a day of its SECOND week.
        second_week = {(start - opener).days + 1 + d for d in range(7, (end - start).days + 1)}
        seen = observed.get(number, set())
        periods.append(Period(
            number=number, start=start, end=end,
            pairs=tuple(pairs.get(number, ())),
            inferred=merged and not (seen & second_week),
        ))
    return Schedule(periods=tuple(periods),
                    latest_period=int(status.get("latestScoringPeriod") or 0))


def parse_day(raw: Mapping, scoring_period: int) -> dict[int, list[dict]]:
    """ESPN team id -> the players whose stats COUNTED that day, with their lines.

    Counted means in an active lineup slot that day: not IR and not bench. That is ESPN's
    own accounting, and it includes players since traded or dropped, whose games still
    belong to the team that started them.
    """
    out: dict[int, list[dict]] = {}
    for team in raw.get("teams") or []:
        rows = []
        for entry in _counted_entries(team):
            player = (entry.get("playerPoolEntry") or {}).get("player") or {}
            for split in player.get("stats") or []:
                if (split.get("scoringPeriodId") == scoring_period
                        and split.get("statSourceId") == 0
                        and split.get("statSplitTypeId") == 5 and split.get("stats")):
                    stats = split["stats"]
                    rows.append({
                        "espn_id": int(entry["playerId"]),
                        "name": " ".join(str(player.get("fullName", "")).split()),
                        "line": [int(round(stats.get(str(i), 0))) for i in RAW_STAT_IDS.values()],
                    })
        out[int(team["id"])] = rows
    return out


def _counted_entries(team: Mapping) -> list[Mapping]:
    """A team's roster entries in an active lineup slot: not IR, not bench."""
    return [e for e in (team.get("roster") or {}).get("entries") or []
            if e.get("lineupSlotId") not in (IR_SLOT, BENCH_SLOT)]


def parse_lineups(raw: Mapping) -> dict[int, list[tuple[int, str]]]:
    """ESPN team id -> (espn id, name) of every player in an active slot that day."""
    return {
        int(team["id"]): [
            (int(e["playerId"]), " ".join(str(
                ((e.get("playerPoolEntry") or {}).get("player") or {}).get("fullName", "")
            ).split()))
            for e in _counted_entries(team)
        ]
        for team in raw.get("teams") or []
    }


#: How long one answer about the cutoff day's roster is reused. It carries the live lines
#: of games under way (`live_games`), so it is short: a page polling every minute sees
#: tonight's score at most a minute old.
LINEUP_SECONDS = 60

_lineups: dict[tuple, tuple[float, dict]] = {}


def load_day_roster(league_id: int, season: int, credentials: Mapping[str, str], *,
                    opener: date, day: date, fetch: Callable[..., dict] | None = None,
                    clock: Callable[[], float] | None = None) -> dict:
    """ESPN's raw roster read for `day`, an unfinished day: every team's lineup slots,
    and each player's line so far. NETWORK CALL, at most once per `LINEUP_SECONDS`.
    Raises whatever `fetch` raises."""
    import time as _time

    fetch = fetch or fetch_raw
    clock = clock or _time.monotonic
    key = (league_id, season, day.isoformat())
    hit = _lineups.get(key)
    if hit is not None and clock() - hit[0] < LINEUP_SECONDS:
        return hit[1]
    raw = fetch(league_id, season, credentials, scoring_period=(day - opener).days + 1,
                views=("mRoster",))
    _lineups.clear()                  # only the cutoff day is ever asked for
    _lineups[key] = (clock(), raw)
    return raw


def load_lineups(league_id: int, season: int, credentials: Mapping[str, str], *,
                 opener: date, day: date, fetch: Callable[..., dict] | None = None,
                 clock: Callable[[], float] | None = None) -> dict[int, list[tuple[int, str]]]:
    """Who is in an active lineup slot on `day`, an unfinished day (`parse_lineups`), from
    `load_day_roster`.

    WHY: the cutoff day's finals reach the Matchup sim from the NBA's logs, hours before
    ESPN's own line for the day (`api.espn.live_week`), and a log has no lineup slot in
    it. Without this, a benched player's final counted for his manager until 8 AM:
    2026-11-10, Paul George on Albert's bench.

    THE CACHE CANNOT GO STALE FOR A FINAL. ESPN locks a player's slot when his game tips,
    so an answer fetched after the tip is his slot for good; one fetched before it is
    at most `LINEUP_SECONDS` old, far less than a game lasts. A game final now tipped
    hours ago, so every answer that can be in the cache when it goes final has its slot.
    """
    return parse_lineups(load_day_roster(league_id, season, credentials, opener=opener,
                                         day=day, fetch=fetch, clock=clock))


# -- the cache, and the 8 AM rule --------------------------------------------------------

def cutoff(now: datetime | None = None) -> date:
    """Days strictly before this have finished. Today from 8 AM, yesterday before it."""
    now = now or datetime.now()
    return now.date() if now.time() >= time(REFRESH_HOUR) else now.date() - timedelta(days=1)


_lock = threading.Lock()


def _read_cache() -> dict:
    path = cache_path()
    try:
        return json.loads(path.read_text()) if path.exists() else {}
    except (ValueError, OSError):
        return {}


def _write_cache(cache: dict) -> None:
    path = cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache))


def cached_period(league_id: int, season: int, *, opener: date, game_days: Sequence[date],
                  day: date) -> Period | None:
    """The matchup period holding `day`, from the cached ESPN schedule only. NO NETWORK.

    For pages that only need the week's dates (Waivers' games-left column): the period
    calendar does not move within a season, so a schedule cached by any earlier
    `load_week` is good for it, and a page must not wait on ESPN for dates it already has.
    None when nothing is cached for this league yet.
    """
    with _lock:
        cache = _read_cache()
    if cache.get("key") != f"{league_id}/{season}" or "schedule" not in cache:
        return None
    schedule = parse_schedule(cache["schedule"], opener, game_days)
    return schedule.period_for(day) if schedule is not None else None


@dataclass(frozen=True)
class WeekData:
    schedule: Schedule
    period: Period
    #: Days of `period` before the cutoff, in order.
    finished: tuple[date, ...]
    #: ISO day -> ESPN team id -> counted lines, for every finished day.
    lines: Mapping[str, Mapping[int, list[dict]]]


def load_week(league_id: int, season: int, credentials: Mapping[str, str], *,
              opener: date, game_days: Sequence[date], day: date | None = None,
              now: datetime | None = None, fetch: Callable[..., dict] | None = None,
              ) -> WeekData | None:
    """The matchup period holding `day` (default: today's), with its finished days.

    The schedule is refetched at most once per cutoff day; each finished day once ever.
    Raises `EspnError` only when nothing is cached to fall back on.
    """
    fetch = fetch or fetch_raw
    edge = cutoff(now)
    key = f"{league_id}/{season}"
    with _lock:
        cache = _read_cache()
        if cache.get("key") != key:
            cache = {"key": key, "days": {}}
        if cache.get("schedule_for") != edge.isoformat() or "schedule" not in cache:
            try:
                cache["schedule"] = fetch(league_id, season, credentials, views=SCHEDULE_VIEWS)
                cache["schedule_for"] = edge.isoformat()
            except Exception:
                if "schedule" not in cache:
                    raise
        schedule = parse_schedule(cache["schedule"], opener, game_days)
        if schedule is None:
            _write_cache(cache)
            return None
        target = day or edge
        period = schedule.period_for(target) or (
            schedule.periods[0] if target < schedule.periods[0].start else schedule.periods[-1]
        )
        # Before the clock's cutoff, and never a day ESPN has not even started.
        finished = tuple(
            d for d in period.days
            if d < edge and (d - opener).days + 1 <= schedule.latest_period
        )
        for d in finished:
            iso = d.isoformat()
            if iso in cache["days"]:
                continue
            number = (d - opener).days + 1
            raw = fetch(league_id, season, credentials, scoring_period=number,
                        views=("mRoster",))
            cache["days"][iso] = {str(k): v for k, v in parse_day(raw, number).items()}
        _write_cache(cache)
        lines = {
            d.isoformat(): {int(k): v for k, v in cache["days"][d.isoformat()].items()}
            for d in finished
        }
    return WeekData(schedule=schedule, period=period, finished=finished, lines=lines)
