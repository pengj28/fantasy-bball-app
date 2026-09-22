"""Real per-game logs, aggregated into real player-WEEKS.

This is the raw material for the independent scorer. Section 13.3 asks for "real player-
weeks resampled from game logs", and a week -- not a game -- is the right unit because a
fantasy matchup is a week: the number of games a player gets, the correlation between
their own categories inside one week, and the hot/cold streaks that make a 4-game week
land where it does are all properties of the week, and all three are exactly what the
parametric model approximates rather than observes.

ONE REQUEST, NOT FOUR HUNDRED. `PlayerGameLogs` returns every player's every game for a
season in a single call (~27k rows in about a second). The per-player `PlayerGameLog`
endpoint would be ~450 rate-limited requests for the same data, which is why the empirical
tau work in phase 1 was deferred as needing "a network and caching layer" -- it does not,
if you ask for the season rather than the player.

THE CACHE IS A FILE, AND IT IS NOT COMMITTED. It is derived public NBA data, regenerable
in one command, and several megabytes of it; `.gitignore` has the pattern. Nothing in the
app reads it -- only the harness does -- so a missing cache degrades the harness to its
parametric scorer with a loud message, and never breaks the draft tool.

WEEKS ARE ISO WEEKS, which is the same convention the fitted `GAMES_PER_WEEK = 3.28`
came from, and this module recomputes that number from the logs instead of importing it.
That is not duplication for its own sake: the resample scorer exists to share as little
as possible with the model it is checking, and a constant is a thing to share.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Mapping

import numpy as np

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"

#: Most recently completed regular season. A harness flag overrides it.
DEFAULT_SEASON = "2025-26"

#: Column order of a weekly total row, after the three key columns. Deliberately the
#: makes/attempts form -- percentages are never stored, here or anywhere else.
#:
#: `pf` joined this list when the league added it, and that edit is load-bearing rather
#: than cosmetic: a category missing here is a category the independent scorer cannot
#: see, so it would quietly grade 9 of 11 and report the result as if it had graded all
#: of them. FGMI is deliberately NOT here -- it is `fga - fgm`, derived in
#: `resample._category_values` from this row's own totals, for the same reason the schema
#: refuses to store it.
#:
#: `pf` STAYS although the league dropped fouls on 2026-09-22. This list is what the
#: on-disk cache is validated against by NAME -- `load_weekly_logs` refuses a cache whose
#: columns disagree, a guard that caught a real stale cache the first time it ran. Leaving
#: `pf` in keeps one cache valid under both category sets; taking it out would force a
#: network refetch on every flip, and the league has flipped twice. The scorer selects the
#: columns it needs from `settings.categories`, so an unscored column costs a few bytes
#: and grades nothing.
CATEGORY_COLUMNS: tuple[str, ...] = (
    "fgm", "fga", "ftm", "fta", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov", "pf",
)

#: Source column per entry of CATEGORY_COLUMNS, in the NBA stats API's own names.
_SOURCE_COLUMNS: tuple[str, ...] = (
    "FGM", "FGA", "FTM", "FTA", "FG3M", "PTS", "REB", "AST", "STL", "BLK", "TOV", "PF",
)


class GameLogsUnavailable(RuntimeError):
    """The cache is missing. Carries the command that builds it."""


@dataclass(frozen=True)
class WeeklyLogs:
    """Every player's real weekly totals for one season."""

    season: str

    #: person_id -> (n_weeks, 1 + len(CATEGORY_COLUMNS)). Column 0 is GAMES that week.
    weeks: Mapping[int, np.ndarray]

    #: Games each (team, ISO week) actually held. The empirical distribution behind
    #: `games_per_week`, kept so the harness can report it rather than assert it.
    team_week_games: np.ndarray

    @property
    def games_per_week(self) -> float:
        """Mean games a team plays in an ISO week, measured, not imported."""
        return float(self.team_week_games.mean()) if self.team_week_games.size else 0.0

    def __len__(self) -> int:
        return len(self.weeks)


def cache_path(season: str = DEFAULT_SEASON) -> Path:
    return DATA_DIR / f"game_logs_{season.replace('/', '-')}.npz"


def fetch_game_logs(season: str = DEFAULT_SEASON, *, timeout: int = 120) -> Path:
    """Download one season of game logs and write the weekly cache. NETWORK CALL.

    Kept out of `load_weekly_logs` on purpose: a scorer that silently reaches the
    internet in the middle of a 200-trial run is a scorer that fails halfway through an
    overnight job. Fetching is an explicit, separate command.
    """
    from nba_api.stats.endpoints import playergamelogs

    response = playergamelogs.PlayerGameLogs(
        season_nullable=season,
        season_type_nullable="Regular Season",
        timeout=timeout,
    )
    raw = response.get_dict()["resultSets"][0]
    headers = {name: i for i, name in enumerate(raw["headers"])}
    rows = raw["rowSet"]
    if not rows:
        raise RuntimeError(f"no game logs returned for season {season!r}")

    weeks, team_weeks = _aggregate(rows, headers)
    path = cache_path(season)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        path,
        season=np.array(season),
        weeks=weeks,
        team_week_games=team_weeks,
        columns=np.array(("person_id", "games", *CATEGORY_COLUMNS)),
    )
    return path


def load_weekly_logs(season: str = DEFAULT_SEASON) -> WeeklyLogs:
    """Read the cache. Raises `GameLogsUnavailable` with the fix if it is not there."""
    path = cache_path(season)
    if not path.exists():
        raise GameLogsUnavailable(
            f"no game-log cache at {path}. The independent scorer needs real "
            f"player-weeks; build the cache once with:\n\n"
            f"    .venv/bin/python backend/scripts/fetch_game_logs.py --season {season}\n"
        )
    with np.load(path, allow_pickle=False) as data:
        rows = data["weeks"]
        team_weeks = data["team_week_games"]
        stored = str(data["season"])
        cached_columns = tuple(str(c) for c in data["columns"])

    # A cache written before a category was added has the right SHAPE for its own era and
    # the wrong one for this code. The stored column names are the only thing that can
    # tell the difference, so they are checked rather than trusted -- this is precisely
    # how a scorer ends up silently grading ten of eleven categories.
    expected_columns = ("person_id", "games", *CATEGORY_COLUMNS)
    if cached_columns != expected_columns:
        missing = [c for c in expected_columns if c not in cached_columns]
        raise GameLogsUnavailable(
            f"the cache at {path} was built for a different category set "
            f"({len(cached_columns)} columns, missing {missing or 'nothing'}). Rebuild "
            f"it:\n\n"
            f"    .venv/bin/python backend/scripts/fetch_game_logs.py "
            f"--season {stored}\n"
        )

    weeks: dict[int, np.ndarray] = {}
    person_ids = rows[:, 0].astype(np.int64)
    order = np.argsort(person_ids, kind="stable")
    rows, person_ids = rows[order], person_ids[order]
    boundaries = np.flatnonzero(np.diff(person_ids)) + 1
    for chunk in np.split(np.arange(len(rows)), boundaries):
        if chunk.size:
            weeks[int(person_ids[chunk[0]])] = rows[chunk, 1:]

    return WeeklyLogs(season=stored, weeks=weeks, team_week_games=team_weeks)


def _aggregate(rows, headers: Mapping[str, int]) -> tuple[np.ndarray, np.ndarray]:
    """Fold per-game rows into per-(player, ISO week) totals, plus team schedule density.

    A player traded mid-season appears under two TEAM_IDs; their weeks are keyed on the
    PLAYER only, so the week is the union of whatever they played -- which is what a
    fantasy manager experienced. Team weeks are keyed on the team, since that is what
    schedule density means.
    """
    player_totals: dict[tuple[int, int, int], np.ndarray] = {}
    team_games: dict[tuple[int, int, int], set] = {}

    player_col = headers["PLAYER_ID"]
    date_col = headers["GAME_DATE"]
    team_col = headers["TEAM_ID"]
    game_col = headers["GAME_ID"]
    stat_cols = [headers[name] for name in _SOURCE_COLUMNS]

    for row in rows:
        played = date.fromisoformat(str(row[date_col])[:10])
        iso = played.isocalendar()
        key = (int(row[player_col]), iso.year, iso.week)

        entry = player_totals.get(key)
        if entry is None:
            entry = player_totals[key] = np.zeros(1 + len(CATEGORY_COLUMNS))
        entry[0] += 1.0
        for slot, col in enumerate(stat_cols, start=1):
            value = row[col]
            entry[slot] += float(value) if value is not None else 0.0

        team_games.setdefault(
            (int(row[team_col]), iso.year, iso.week), set()
        ).add(row[game_col])

    weeks = np.array([
        [float(person), *values]
        for (person, _, _), values in sorted(player_totals.items())
    ])
    team_week_games = np.array(
        [len(games) for games in team_games.values()], dtype=float
    )
    return weeks, team_week_games
