"""The real NBA daily schedule, as a team x calendar-day play matrix.

WHY THIS EXISTS. The engine models a fantasy week as a bag of games and takes the top
`contributors` players of a roster. The real league is DAILY: 7 slots open every day, and
a player only occupies one on a day their NBA team plays. Those are different rules, and
the difference can only be measured against a real slate -- an NBA week is not 3.28
uniformly-spread games, it is clustered, and clustering is the entire question.

IT CANNOT BE MEASURED AGAINST THE HARNESS. `sim/scorer.py` shares `top_contributors` with
the engine, deliberately and with a docstring saying so, so moving `contributors` moves
the scoring rule for both arms and measures nothing. Section 13.3's shared-miscalibration
trap is live for this one assumption, which is why the adjudicating data has to come from
outside the model entirely. That is this module.

ONE REQUEST, CACHED, NOT COMMITTED -- the same contract as `gamelogs.py`. Public NBA data,
derived, regenerable in one command, and nothing in the draft tool reads it.

THE SCHEDULE IS PUBLISHED INCOMPLETE, ON PURPOSE. The NBA Cup leaves a handful of slots
with a TBD opponent until the knockout bracket resolves, so a freshly published season
carries ~80 of 82 games per team. `placeholder_games` records how many, so a caller
reports the coverage rather than quietly measuring a 97.6% slate as if it were the whole
one. It does not bias clustering: the missing games are a near-uniform two per team.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"

#: The season the draft is for.
DEFAULT_SEASON = "2026-27"

#: Hashtag's tricodes against the NBA stats API's. Only the disagreements are listed;
#: everything else matches, and `team_rows` raises on anything it cannot resolve rather
#: than silently dropping a player's schedule and under-counting their games.
TRICODE_ALIASES: dict[str, str] = {
    "SA": "SAS", "GS": "GSW", "NO": "NOP", "NY": "NYK", "PHO": "PHX", "UTAH": "UTA",
    "WSH": "WAS", "CHA": "CHA", "BKN": "BKN",
}

#: The team of a player on no NBA roster: waived, or unsigned this season
#: (`projections.live.current_teams`). He plays no games. Distinct from no team at all
#: (None), which means the schedule cannot say and the Matchup sim falls back to a
#: typical week; a free agent's week is known, and it is empty.
FREE_AGENT = "FA"


class ScheduleUnavailable(RuntimeError):
    """The cache is missing. Carries the command that builds it."""


@dataclass(frozen=True)
class LeagueSchedule:
    """Which teams play on which calendar days."""

    season: str

    #: NBA tricodes, the row order of `plays`.
    tricodes: tuple[str, ...]

    #: Calendar days with at least one game, the column order of `plays`.
    dates: tuple[date, ...]

    #: (n_teams, n_days) 1 where that team plays that day. A team never plays twice in
    #: one calendar day, so this is genuinely boolean rather than a count.
    plays: np.ndarray

    #: Scheduled games still carrying a TBD opponent when this was fetched.
    placeholder_games: int

    def __len__(self) -> int:
        return len(self.dates)

    @property
    def games_per_team(self) -> np.ndarray:
        return self.plays.sum(axis=1)

    def team_rows(self, tricodes: list[str]) -> np.ndarray:
        """Row index per requested tricode, resolving Hashtag's spellings."""
        index = {code: i for i, code in enumerate(self.tricodes)}
        rows = []
        for code in tricodes:
            resolved = TRICODE_ALIASES.get(code, code)
            if resolved not in index:
                raise KeyError(
                    f"tricode {code!r} (resolved {resolved!r}) is not in the "
                    f"{self.season} schedule. Add it to TRICODE_ALIASES -- a silently "
                    f"dropped team would under-count that player's games."
                )
            rows.append(index[resolved])
        return np.array(rows, dtype=int)

    def iso_weeks(self) -> np.ndarray:
        """(n_days,) an index that is constant within an ISO week.

        Fantasy matchups run Monday-Sunday, which is what an ISO week is, and it is the
        same convention `GAMES_PER_WEEK = 3.28` was fitted under.
        """
        keys = [d.isocalendar()[:2] for d in self.dates]
        unique = {k: i for i, k in enumerate(sorted(set(keys)))}
        return np.array([unique[k] for k in keys], dtype=int)


def cache_path(season: str = DEFAULT_SEASON) -> Path:
    return DATA_DIR / f"schedule_{season.replace('/', '-')}.npz"


def fetch_schedule(season: str = DEFAULT_SEASON, *, timeout: int = 120) -> bool:
    """Download one season's schedule and write the cache if it changed. NETWORK CALL.
    Returns whether the file was written.

    Regular-season games only. `gameId` prefixes are the league's own partition -- `001`
    preseason, `002` regular season, `006` the NBA Cup championship, which is an 83rd
    game for two teams and is not a fantasy week anybody drafts for.

    THE SEASON HELPER REFETCHES IT EVERY MORNING (`projections.live.refresh`). The
    published schedule moves: the NBA fills the Cup's TBD slots in December and moves
    games around them. The cache fetched on 2026-09-19 still had Toronto, Indiana,
    Atlanta and San Antonio playing on 2026-12-03 after the NBA moved those games to the
    2nd, and lacked 52 team-games between the 4th and the 10th, so the Matchup sim
    drew phantom games and the games-left counts missed real ones. The file is
    committed, so it is rewritten only when the schedule itself changed, and an answer
    without all 30 teams is refused, leaving the old one in place.
    """
    from nba_api.stats.endpoints import scheduleleaguev2

    payload = scheduleleaguev2.ScheduleLeagueV2(
        season=season, league_id="00", timeout=timeout
    ).get_dict()

    played: dict[str, set[date]] = {}
    placeholders = 0
    for day in payload["leagueSchedule"]["gameDates"]:
        for game in day["games"]:
            if not str(game["gameId"]).startswith("002"):
                continue
            when = date.fromisoformat(str(game["gameDateEst"])[:10])
            for side in ("homeTeam", "awayTeam"):
                code = game[side]["teamTricode"]
                if not code:
                    placeholders += 1
                    continue
                played.setdefault(code, set()).add(when)

    if len(played) < 30:
        raise RuntimeError(
            f"the {season} schedule came back with {len(played)} teams, not 30"
        )

    tricodes = sorted(played)
    dates = sorted({d for days in played.values() for d in days})
    column = {d: i for i, d in enumerate(dates)}
    plays = np.zeros((len(tricodes), len(dates)), dtype=np.uint8)
    for row, code in enumerate(tricodes):
        for when in played[code]:
            plays[row, column[when]] = 1

    fresh = LeagueSchedule(season=season, tricodes=tuple(tricodes), dates=tuple(dates),
                           plays=plays, placeholder_games=placeholders)
    try:
        if _same(load_schedule(season), fresh):
            return False
    except ScheduleUnavailable:
        pass
    path = cache_path(season)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    # A file object, so numpy does not append its own ".npz" to the partial's name.
    with open(partial, "wb") as handle:
        np.savez_compressed(
            handle,
            season=np.array(season),
            tricodes=np.array(tricodes),
            dates=np.array([d.isoformat() for d in dates]),
            plays=plays,
            placeholder_games=np.array(placeholders),
        )
    partial.replace(path)
    return True


def _same(a: LeagueSchedule, b: LeagueSchedule) -> bool:
    return (a.tricodes == b.tricodes and a.dates == b.dates
            and a.placeholder_games == b.placeholder_games
            and np.array_equal(a.plays, b.plays))


def load_schedule(season: str = DEFAULT_SEASON) -> LeagueSchedule:
    """Read the cache. Raises `ScheduleUnavailable` with the fix if it is not there."""
    path = cache_path(season)
    if not path.exists():
        raise ScheduleUnavailable(
            f"no schedule cache at {path}. The lineup measurement needs the real daily "
            f"slate; build the cache once with:\n\n"
            f"    .venv/bin/python backend/scripts/fetch_schedule.py --season {season}\n"
        )
    with np.load(path, allow_pickle=False) as data:
        return LeagueSchedule(
            season=str(data["season"]),
            tricodes=tuple(str(c) for c in data["tricodes"]),
            dates=tuple(date.fromisoformat(str(d)) for d in data["dates"]),
            plays=np.asarray(data["plays"], dtype=np.uint8),
            placeholder_games=int(data["placeholder_games"]),
        )
