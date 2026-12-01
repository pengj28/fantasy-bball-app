"""The H2H Matchup Simulator: play one week between two teams, as box scores.

The League Board answers "how often does A beat B" in closed form, for an AVERAGE week:
3.28 games of each player, thinned by gp/82. This tab answers the live-week version --
THIS week, these games, this player sitting Thursday -- and it answers it by playing the
week out: `sim/week.py` draws every player's games as real box scores, the two teams'
totals are scored category by category, and the matchup goes to whoever takes more.

TIES ARE SCORED AS ESPN SCORES THEM. A real week is counted in whole blocks and threes,
so a category can tie (4 BLK each), and Most Categories gives the matchup to the side that
WINS more categories -- 4-3-2 is a win. The closed form is continuous and has no ties, so
"take at least 5 of 9" and "win more than the other side" are the same event there and
not quite here. Both are reported, side by side, and they should differ by roughly the
tie mass.

THE CLOSED FORM RIDES ALONG AS A CHECK. With the games fixed, the live layer's weekly
moments are `G r` and `G S + G^2 Omega`; `closed_form` scores exactly that week by the
board's own maths. A simulation that drifts from it by more than its own Monte Carlo error
is a bug in one of the two, and showing both is how anyone would notice.

DISPLAY ONLY, like `matchups.py`: nothing in `pricing/` or `model/` imports it, and it
writes nothing.

WITH AN ESPN LEAGUE LINKED, A WEEK IS A REAL MATCHUP PERIOD (`LiveWeek`). Its pairings come
from ESPN's schedule, its days from the inferred matchup calendar (one period can be two
weeks long, which is why `MAX_GAMES` is fourteen), and its FINISHED days are facts. Each
team's finished box scores are summed into a constant `base` that is added to every
simulated total, and to the closed form's mean, so a week three days old is played
from its real score with only the days left drawn at random. Without a link, nothing here
changes: Monday-Sunday weeks, every day simulated.

A GAME UNDER WAY IS PART FACT, PART DRAW (`LiveGame`). A started player's line so far is
banked in his team's `base` like a final's, and the rest of his game is simulated as a
shorter game: his expected minutes left over his projected minutes (`espn.live_games`,
`sim.week`). His team's whole game that day is no longer drawn. A player whose game has
tipped while he sits on the bench, or in no ESPN slot at all, gets nothing that day:
ESPN locked his slot at the tip.

A PLAYER'S GAMES COUNT FOR THE TEAM HE IS ON THAT DAY. An accepted trade does not move
anyone until ESPN processes it a day later, and a move made after today's lock counts
from tomorrow. `LiveWeek.moves` dates each such switch, and `week_lineups` builds each
remaining day's rosters from them, so a traded player sits on his old team's lineup up to
the switch and on his new team's from it -- one row on each, each row playable only on
its own days.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Mapping, Sequence

import numpy as np

from ..league.events import Purchase
from ..league.state import DraftError, DraftState, derive
from ..model.imputation import project_rosters
from ..model.marginal import live_contributions
from ..model.variance import (
    RAW_STATS, load_covariance_fit, per_game_covariance, projection_errors, raw_rates,
)
from ..model.winprob import Contributions, category_moments, matchup_grid, negated_mask
from ..settings import CATEGORY_LABELS, PERCENTAGE_COMPONENTS, get_settings
from ..sim.schedule import ScheduleUnavailable, load_schedule
from ..sim.week import sample_weeks

#: The run sizes the page offers. Anything else is refused rather than clamped.
RUN_SIZES: tuple[int, ...] = (1, 10, 100, 1000, 10000)

#: How many simulated weeks come back as full box scores. The rest are only counted.
SAMPLE_WEEKS = 20

#: Most games an NBA team can play in a Monday-Sunday week is 5, but the page lets a
#: human type a day in; seven days is the physical ceiling. A longer ESPN matchup (the
#: two weeks around the All-Star break) raises it to that matchup's own length.
MAX_GAMES = 7

#: When a player's schedule is unknown (no cache, or an unrecognised team), the page
#: starts him on these weekdays -- three games, the nearest whole number to 3.28.
FALLBACK_DAYS: tuple[int, ...] = (0, 2, 4)

_TRIU = np.triu_indices(len(RAW_STATS))
_COL = {stat: i for i, stat in enumerate(RAW_STATS)}
_DERIVED_COUNTING = {"fgmi": ("fga", "fgm")}


# -- an ESPN matchup period, in this tool's terms ----------------------------------------

@dataclass(frozen=True)
class Move:
    """One player switching team (or IR status) from `effective` on. A team of None is
    "on no roster". Built from `EspnConfig.moves`; see `espn.sync.dated_moves`."""

    person_id: int
    name: str
    kind: str                          # "trade" (pending) or "processed"
    effective: date
    before: tuple[str | None, bool]    # (team, on IR) on days before `effective`
    after: tuple[str | None, bool]     # ... and from it on


@dataclass(frozen=True)
class LiveGame:
    """One player's game under way on the cutoff day, for the team that has him in an
    active ESPN slot. Built by `api/espn.live_week` from `espn.live_games`."""

    person_id: int | None
    name: str
    team: str
    #: His line so far, 12 stats over RAW_STATS. Banked in `LiveWeek.base`.
    line: tuple[int, ...]
    minutes: float
    #: Expected minutes he still plays (`live_games.minutes_left`).
    minutes_left: float
    #: Those minutes as a share of his projected game: the length the sim draws.
    rest: float
    #: ESPN's clock, e.g. "6:00 - 3rd".
    status: str


@dataclass(frozen=True)
class LiveWeek:
    """One ESPN matchup period: its days, pairings, and what has already been played.

    Built by `api/espn.live_week` from `espn.matchups.WeekData`. Team names are ours;
    `lines` holds, per team, every counted box score of a finished day, each tagged with
    the person id it resolved to (or None) so a lineup row can show its own games.
    """

    number: int
    days: tuple[date, ...]
    finished: frozenset[date]
    inferred: bool
    pairs: tuple[tuple[str, str], ...]
    #: team -> [(iso day, person_id or None, name, 12-stat line)]
    lines: Mapping[str, tuple[tuple[str, int | None, str, tuple[int, ...]], ...]]
    #: Every period, as (number, start, end, inferred), for the week picker.
    periods: tuple[tuple[int, date, date, bool], ...]
    cutoff: date
    moves: tuple[Move, ...] = ()
    #: NBA tricodes whose game on the cutoff day is already final and logged. A player of
    #: theirs with no line that day did not play: his day is over, not simulated.
    done_today: frozenset[str] = frozenset()
    #: NBA tricodes whose game on the cutoff day has tipped, by ESPN's clock. A player of
    #: theirs is not drawn a whole game that day: he is a `LiveGame`, or nothing.
    tipped_today: frozenset[str] = frozenset()
    #: Games under way on the cutoff day, one per started player.
    live_games: tuple[LiveGame, ...] = ()
    #: How many NBA games are in progress right now, for the page's refresh.
    games_on: int = 0

    def over(self, team: str | None, day: date) -> bool:
        """Whether `team`'s game on `day` is over though the day has not finished."""
        from ..sim.schedule import TRICODE_ALIASES

        return (day == self.cutoff and day not in self.finished and team is not None
                and TRICODE_ALIASES.get(team, team) in self.done_today)

    def started(self, team: str | None, day: date) -> bool:
        """Whether `team`'s game on `day` has tipped though the day has not finished:
        over, or under way. That day is never a whole game to draw."""
        from ..sim.schedule import TRICODE_ALIASES

        if self.over(team, day):
            return True
        return (day == self.cutoff and day not in self.finished and team is not None
                and TRICODE_ALIASES.get(team, team) in self.tipped_today)

    def rest(self, team: str, person_id: int) -> float:
        """The share of a game `person_id` still plays tonight for `team`, or 0."""
        return sum(g.rest for g in self.live_games
                   if g.team == team and g.person_id == person_id)

    def live_game(self, team: str, person_id: int) -> LiveGame | None:
        return next((g for g in self.live_games
                     if g.team == team and g.person_id == person_id), None)

    def played(self) -> frozenset[tuple[int, str]]:
        """(person_id, iso day) for every game already in `lines`: a finished day's, or a
        final game on today's unfinished one. Those games are fixed, never simulated."""
        return frozenset(
            (pid, iso) for rows in self.lines.values() for iso, pid, _, _ in rows
            if pid is not None
        )

    def base(self, team: str) -> np.ndarray:
        """(12,) the team's fixed totals over RAW_STATS: finished days, today's final
        games, and the lines so far of today's games under way."""
        out = np.zeros(len(RAW_STATS), dtype=np.int64)
        for _, _, _, line in self.lines.get(team, ()):
            out += np.asarray(line, dtype=np.int64)
        for game in self.live_games:
            if game.team == team:
                out += np.asarray(game.line, dtype=np.int64)
        return out

    def opponent(self, team: str) -> str | None:
        for a, b in self.pairs:
            if team in (a, b):
                return b if team == a else a
        return None


# -- setup: who plays, and on which days ------------------------------------------------

def simulator_setup(
    board, state: DraftState, *, week: date | None = None, today: date | None = None,
    live: LiveWeek | None = None,
) -> dict:
    """Every team's projected lineup, and each player's games in one week.

    The lineup is the same object the League Board scores -- real active players plus
    stand-ins for open slots -- so a team here is the team on the board, with stand-ins
    flagged rather than hidden. With `live`, the week is that ESPN matchup period, and
    its finished days come back as box scores rather than toggles.
    """
    settings = get_settings()
    projection = project_rosters(board, state)
    players = board.pool.players

    try:
        schedule = load_schedule()
    except ScheduleUnavailable:
        schedule = None

    if live is not None:
        weeks = [start for _, start, _, _ in live.periods]
        days = list(live.days)
        week = days[0]
    else:
        weeks = _weeks(schedule)
        if week is None:
            week = _default_week(weeks, today or date.today())
        else:
            week = week - timedelta(days=week.weekday())
        days = [week + timedelta(days=d) for d in range(7)]
    finished = [d in live.finished for d in days] if live else [False] * len(days)
    played = live.played() if live else frozenset()
    index_of = {d.isoformat(): i for i, d in enumerate(days)}
    lineups = week_lineups(board, state, days, live, projection=projection)

    teams = []
    for name in projection.teams:
        lines = live.lines.get(name, ()) if live else ()
        lineup_ids = {players[i].person_id for i, _, _ in lineups[name]}
        rows = []
        for index, on_team, imputed in lineups[name]:
            player = players[index]
            scheduled = _scheduled_days(schedule, player.team, days)
            actual = {
                index_of[iso]: list(line)
                for iso, pid, _, line in lines if pid == player.person_id and iso in index_of
            }
            rows.append({
                "person_id": player.person_id,
                "name": player.name,
                "nba_team": player.team,
                "positions": list(player.positions),
                "imputed": imputed,
                # Null when he is on this lineup every day left. Otherwise False on the
                # days he is not -- before a trade lands, or after he leaves.
                "on_team": None if all(on_team) else on_team,
                # Null when the schedule cannot say: the page then lets every day be
                # toggled and starts from FALLBACK_DAYS.
                "scheduled": scheduled,
                "per_game": _per_game(player),
                # Day index -> his real box score, for finished days he played.
                "actual": actual,
                # Null, or True on today's unfinished day once his team's game has tipped:
                # final, or under way. Either way that day is never a whole game to draw.
                "over": ([live.started(player.team, d) for d in days]
                         if live and any(live.started(player.team, d) for d in days)
                         else None),
                # His game under way tonight for THIS team, or null: the line so far and
                # how much is left to draw. Null with `over` set is a benched player.
                "live": _live_row(live, name, player.person_id, index_of),
            })
        teams.append({
            "name": name, "is_me": name == settings.my_team, "players": rows,
            # Finished-day totals, and the counted games of players no longer in this
            # lineup -- traded, dropped, or IR'd since -- whose stats still count.
            "actual": {
                "totals": live.base(name).tolist() if live else [0] * len(RAW_STATS),
                "others": [
                    {"day": iso, "name": n, "line": list(line)}
                    for iso, pid, n, line in lines if pid not in lineup_ids
                ] + [
                    # A started player the pool has no projection for: his line so far
                    # counts, and the rest of his game cannot be drawn.
                    {"day": live.cutoff.isoformat(), "name": g.name, "line": list(g.line),
                     "status": g.status}
                    for g in (live.live_games if live else ())
                    if g.team == name and g.person_id not in lineup_ids
                ],
            },
            "moves": _move_notes(live, name, days, finished),
        })

    matchup = None
    if live is not None:
        matchup = {
            "period": live.number,
            "inferred": live.inferred,
            "pairs": [list(p) for p in live.pairs],
            "opponent": live.opponent(settings.my_team),
            "finished_days": sum(finished),
            "cutoff": live.cutoff.isoformat(),
            # Games final today, before 8 AM hands the day to ESPN's own lines.
            "final_today": sum(1 for _, iso in played
                               if iso in index_of and not finished[index_of[iso]]),
            # Started players whose games are under way, and NBA games in progress: the
            # page refreshes itself while there are any.
            "live_today": len(live.live_games),
            "games_on": live.games_on,
        }

    return {
        "week": week.isoformat(),
        "days": [d.isoformat() for d in days],
        "finished": finished,
        "matchup": matchup,
        "week_labels": (
            [f"Matchup {n} · {_span(s, e)}" + (" (inferred)" if inf else "")
             for n, s, e, inf in live.periods] if live else None
        ),
        "weeks": [w.isoformat() for w in weeks],
        "schedule_available": schedule is not None,
        "fallback_days": list(FALLBACK_DAYS),
        "teams": teams,
        "categories": _category_meta(),
        "run_sizes": list(RUN_SIZES),
        "stats": list(RAW_STATS),
    }


def _live_row(live: LiveWeek | None, team: str, person_id: int,
              index_of: Mapping[str, int]) -> dict | None:
    game = live.live_game(team, person_id) if live else None
    if game is None:
        return None
    return {
        "day": index_of.get(live.cutoff.isoformat()),
        "line": list(game.line),
        "minutes": game.minutes,
        "minutes_left": round(game.minutes_left, 1),
        "rest": round(game.rest, 3),
        "status": game.status,
    }


def week_lineups(board, state: DraftState, days: Sequence[date], live: LiveWeek | None,
                 *, projection=None) -> dict[str, list[tuple[int, list[bool], bool]]]:
    """team -> [(pool index, on this lineup on each of `days`, is a stand-in)].

    Each day left to play gets the rosters in effect THAT day: the log, with every dated
    move placed on its before or after side. Days that share a placement share one
    `project_rosters`, so a week with no move is exactly one, the same lineup as before.
    Finished days are not placed -- their real box scores already say who counted -- and
    read as on-team for whoever is in the lineup at all.
    """
    moves = live.moves if live else ()
    finished = live.finished if live else frozenset()
    left = [d for d in days if d not in finished]
    projections: dict[tuple, object] = {}
    per_day = {}
    for d in left:
        key = tuple(d >= m.effective for m in moves)
        if key not in projections:
            placed = _placed(state, moves, d)
            projections[key] = (
                projection if projection is not None and placed.purchases == state.purchases
                else project_rosters(board, placed)
            )
        per_day[d] = projections[key]
    if not per_day:                      # a finished week: its last lineup, for display
        per_day = {None: projection or project_rosters(board, state)}

    out: dict[str, list[tuple[int, list[bool], bool]]] = {}
    for name in state.teams:
        order: list[int] = []
        on: dict[int, set] = {}
        standin: set[int] = set()
        for d, proj in per_day.items():
            team = proj.teams[name]
            for index in team.lineup:
                if index not in on:
                    order.append(index)
                    on[index] = set()
                on[index].add(d)
            standin.update(team.standins)
        out[name] = [
            (i, [d in on[i] if d in per_day else True for d in days], i in standin)
            for i in order
        ]
        # ESPN's slots tonight, not the projection's lineup: a player started tonight
        # whose game is under way counts for this team even if the projection would sit
        # him. He is on the lineup for tonight only.
        if live is not None:
            index_of = {p.person_id: i for i, p in enumerate(board.pool.players)}
            rows = {i for i, _, _ in out[name]}
            for game in live.live_games:
                i = index_of.get(game.person_id)
                if game.team == name and i is not None and i not in rows:
                    rows.add(i)
                    out[name].append((i, [d == live.cutoff for d in days], False))
    return out


def _placed(state: DraftState, moves: Sequence[Move], day: date) -> DraftState:
    """`state` with every move put on the side it is on for `day`.

    Simple placement, not `Draft.trade`'s slot swap: a moved player keeps his own
    purchase and its price. Only the sim's open-slot stand-ins read prices, and only as a
    budget; nobody's games depend on it. Someone placed who is not in the log at all (a
    free agent signed tonight) comes in at $0.
    """
    if not moves:
        return state
    where = {}
    for move in sorted(moves, key=lambda m: m.effective):
        # A player with two moves this week: the latest one in effect, else the first's
        # before side.
        if day >= move.effective:
            where[move.person_id] = move.after
        else:
            where.setdefault(move.person_id, move.before)
    purchases = []
    for p in state.purchases:
        if p.person_id not in where:
            purchases.append(p)
            continue
        team, ir = where.pop(p.person_id)
        if team is not None and team in state.teams:
            purchases.append(replace(p, team=team, ir=ir))
    next_id = -1
    for person_id, (team, ir) in where.items():
        if team is not None and team in state.teams:
            purchases.append(Purchase(event_id=next_id, person_id=person_id, team=team,
                                      price=0, ir=ir))
            next_id -= 1
    return derive(tuple(purchases), state.version)


def _move_notes(live: LiveWeek | None, team: str, days: Sequence[date],
                finished: Sequence[bool]) -> list[str]:
    """One sentence per move touching `team` on a day still to play."""
    if live is None:
        return []
    left = [d for d, done in zip(days, finished) if not done]
    out = []
    for m in live.moves:
        if team not in (m.before[0], m.after[0]) or not left:
            continue
        if not left[0] < m.effective <= left[-1]:
            continue
        first, last = m.effective, m.effective - timedelta(days=1)
        why = "trade pending ESPN's review" if m.kind == "trade" else "made after today's lock"
        if m.before[0] == m.after[0]:
            what = f"goes {'to' if m.after[1] else 'off'} IR from {_day(first)}"
        elif m.after[0] == team:
            what = f"counts for {team} from {_day(first)}" + (
                f", for {m.before[0]} before that" if m.before[0] else "")
        else:
            what = f"counts for {team} through {_day(last)}" + (
                f", then for {m.after[0]}" if m.after[0] else ", then is dropped")
        out.append(f"{m.name} {what} ({why}).")
    return out


def _day(d: date) -> str:
    return f"{d:%a %b} {d.day}"


def _span(start: date, end: date) -> str:
    return f"{start:%b} {start.day} – {end:%b} {end.day}"


def _weeks(schedule) -> list[date]:
    if schedule is None:
        return []
    return sorted({d - timedelta(days=d.weekday()) for d in schedule.dates})


def _default_week(weeks: Sequence[date], today: date) -> date:
    """The week containing today, else the next one with games, else the last."""
    monday = today - timedelta(days=today.weekday())
    for week in weeks:
        if week >= monday:
            return week
    return weeks[-1] if weeks else monday


def _scheduled_days(schedule, tricode: str | None, days: Sequence[date]) -> list[bool] | None:
    from ..sim.schedule import FREE_AGENT

    if tricode == FREE_AGENT:
        return [False] * len(days)
    if schedule is None or not tricode:
        return None
    try:
        row = schedule.team_rows([tricode])[0]
    except KeyError:
        return None
    column = {d: i for i, d in enumerate(schedule.dates)}
    return [bool(schedule.plays[row, column[d]]) if d in column else False for d in days]


def _per_game(player) -> dict:
    return {
        "pts": player.pts, "reb": player.reb, "ast": player.ast, "fg3m": player.fg3m,
        "stl": player.stl, "blk": player.blk, "tov": player.tov,
        "fg_pct": player.fg_pct, "ft_pct": player.ft_pct,
    }


def _category_meta() -> list[dict]:
    layout_categories = _categories()
    negated = negated_mask(layout_categories)
    return [
        {
            "category": c,
            "label": CATEGORY_LABELS.get(c, c.upper()),
            "lower_is_better": bool(negated[i]),
            "percentage": c in PERCENTAGE_COMPONENTS,
        }
        for i, c in enumerate(layout_categories)
    ]


def _categories() -> tuple[str, ...]:
    """Active categories, percentage first -- the live layer's own order."""
    settings = get_settings()
    pct = tuple(c for c in settings.categories if c in PERCENTAGE_COMPONENTS)
    counting = tuple(c for c in settings.categories if c not in PERCENTAGE_COMPONENTS)
    return pct + counting


# -- the simulation ---------------------------------------------------------------------

@dataclass(frozen=True)
class SimRequest:
    team_a: str
    team_b: str
    games: Mapping[int, int]          # person_id -> games LEFT to play this week
    runs: int
    seed: int | None = None
    #: Team B's counts, when they are sent apart from A's. Only needed when one player
    #: is on BOTH lineups, for a trade between these two teams landing mid-week; by
    #: default `games` covers both sides.
    games_b: Mapping[int, int] | None = None


def simulate_payload(board, state: DraftState, request: SimRequest,
                     live: LiveWeek | None = None) -> dict:
    """Play `runs` weeks of A against B and report what happened.

    With `live`, each side starts from its finished-day totals and `games` counts only
    the days left.
    """
    if request.runs not in RUN_SIZES:
        raise DraftError(f"runs must be one of {', '.join(map(str, RUN_SIZES))}")
    if request.team_a == request.team_b:
        raise DraftError("pick two different teams")

    projection = project_rosters(board, state)
    for name in (request.team_a, request.team_b):
        if name not in projection.teams:
            raise DraftError(f"unknown team {name!r}")

    players = board.pool.players
    # Without a link there are no dated moves, and the page has counted every game.
    week = week_lineups(board, state, live.days, live, projection=projection) if live else None
    lineups = {
        side: ([i for i, _, _ in week[name]] if week
               else list(projection.teams[name].lineup))
        for side, name in (("a", request.team_a), ("b", request.team_b))
    }
    limit = max(MAX_GAMES, len(live.days)) if live else MAX_GAMES
    games = {"a": request.games,
             "b": request.games_b if request.games_b is not None else request.games}
    played = {side: _games_for(board, lineup, games[side], limit)
              for side, lineup in lineups.items()}
    base = {
        side: live.base(name) if live else np.zeros(len(RAW_STATS), dtype=np.int64)
        for side, name in (("a", request.team_a), ("b", request.team_b))
    }
    rest = {side: _rest(board, lineups[side], live, name)
            for side, name in (("a", request.team_a), ("b", request.team_b))}

    seed = request.seed if request.seed is not None else secrets.randbits(32)
    rng = np.random.default_rng(seed)
    played_out = _play(board, lineups, played, base, request.runs, rng, rest)
    sampled, totals_a, totals_b = played_out["sampled"], played_out["a"], played_out["b"]
    split = len(lineups["a"])

    categories = _categories()
    outcome = _score(totals_a, totals_b, categories)          # (n, C) +1 / 0 / -1
    won_a = (outcome > 0).sum(axis=1)
    won_b = (outcome < 0).sum(axis=1)

    closed = closed_form(board, lineups, played, categories, base, rest)
    board_week = board_pair(board, projection, request.team_a, request.team_b, categories)

    return {
        # What both sides had already banked when the simulation started.
        "actual": {"a": base["a"].tolist(), "b": base["b"].tolist()},
        "seed": seed,
        "runs": request.runs,
        "teams": [request.team_a, request.team_b],
        "matchup": {
            "a": float((won_a > won_b).mean()),
            "tie": float((won_a == won_b).mean()),
            "b": float((won_a < won_b).mean()),
            "closed_form_a": closed["matchup"],
            "board_a": board_week["matchup"],
            "margin": _margin(request.runs),
        },
        "categories": [
            {
                **meta,
                "a": float((outcome[:, c] > 0).mean()),
                "tie": float((outcome[:, c] == 0).mean()),
                "b": float((outcome[:, c] < 0).mean()),
                "mean_a": float(_category_value(totals_a, meta["category"]).mean()),
                "mean_b": float(_category_value(totals_b, meta["category"]).mean()),
                "closed_form_a": closed["category"][c],
                "board_a": board_week["category"][c],
            }
            for c, meta in enumerate(_category_meta())
        ],
        "scores": _score_histogram(won_a, won_b, len(categories)),
        "samples": [
            _sample(players, lineups, sampled, totals_a, totals_b,
                    outcome, won_a, won_b, run, split)
            for run in range(min(SAMPLE_WEEKS, request.runs))
        ],
    }


def _rest(board, lineup: Sequence[int], live: LiveWeek | None, team: str) -> np.ndarray:
    """(len(lineup),) the share of a game each lineup player still plays tonight for
    `team` (`LiveWeek.rest`); zeros without a live week."""
    if live is None:
        return np.zeros(len(lineup))
    players = board.pool.players
    return np.array([live.rest(team, players[i].person_id) for i in lineup], dtype=float)


def _play(board, lineups, played, base, runs, rng, rest=None) -> dict:
    """One draw for both teams, so a run is one stream from one seed. Totals include the
    banked `base`; the sampled box scores are only the simulated games, tonight's
    remainders (`rest`) among them."""
    players = board.pool.players
    order = lineups["a"] + lineups["b"]
    fit = load_covariance_fit()
    chosen = [players[i] for i in order]
    rest = rest or {side: np.zeros(len(lineups[side])) for side in ("a", "b")}
    sampled = sample_weeks(
        raw_rates(chosen),
        np.concatenate([played["a"], played["b"]]),
        runs, rng, fit=fit, omega=projection_errors(chosen, fit),
        partial=np.concatenate([rest["a"], rest["b"]]),
    )
    split = len(lineups["a"])
    week = sampled.week                                        # (n, p, 12)
    return {
        "sampled": sampled,
        "a": week[:, :split].sum(axis=1) + base["a"],
        "b": week[:, split:].sum(axis=1) + base["b"],
    }


def default_games(board, lineup: Sequence[tuple[int, list[bool], bool]],
                  live: LiveWeek, *, since: date | None = None) -> dict[int, int]:
    """WHOLE games left for each lineup player: his scheduled days that have not
    finished, on which he is on this lineup, less today if his game has tipped (its rest
    is `LiveWeek.rest`). A player with no known schedule gets FALLBACK_DAYS' share
    of those days. `lineup` is one team's `week_lineups` entry. `since` counts only days
    from then on -- the games a transaction made now would move."""
    try:
        schedule = load_schedule()
    except ScheduleUnavailable:
        schedule = None
    out = {}
    played = live.played()
    for index, on_team, _ in lineup:
        player = board.pool.players[index]
        left = [d for d, on in zip(live.days, on_team)
                if on and d not in live.finished and (since is None or d >= since)
                and (player.person_id, d.isoformat()) not in played
                and not live.started(player.team, d)]
        scheduled = _scheduled_days(schedule, player.team, left)
        out[player.person_id] = (
            sum(scheduled) if scheduled is not None
            else sum(1 for d in left if d.weekday() in FALLBACK_DAYS)
        )
    return out


def simulate_week_payload(board, state: DraftState, live: LiveWeek, runs: int) -> dict:
    """Every pairing of one matchup period, from its real score, on default lineups."""
    if runs not in RUN_SIZES:
        raise DraftError(f"runs must be one of {', '.join(map(str, RUN_SIZES))}")
    projection = project_rosters(board, state)
    week = week_lineups(board, state, live.days, live, projection=projection)
    categories = _categories()
    rng = np.random.default_rng(secrets.randbits(32))
    # Anything real counted yet: a finished day, or a final game on today's open one. Not
    # `live.finished` alone, which kept the score hidden all through a matchup's first
    # night, when tonight's finals are the whole score.
    counted = bool(live.finished or live.played() or live.live_games)
    rows = []
    for team_a, team_b in live.pairs:
        if team_a not in projection.teams or team_b not in projection.teams:
            continue
        sides = {"a": week[team_a], "b": week[team_b]}
        lineups = {side: [i for i, _, _ in entries] for side, entries in sides.items()}
        limit = max(MAX_GAMES, len(live.days))
        played = {side: _games_for(board, lineups[side],
                                   default_games(board, sides[side], live), limit)
                  for side in sides}
        base = {"a": live.base(team_a), "b": live.base(team_b)}
        rest = {"a": _rest(board, lineups["a"], live, team_a),
                "b": _rest(board, lineups["b"], live, team_b)}
        out = _play(board, lineups, played, base, runs, rng, rest)
        outcome = _score(out["a"], out["b"], categories)
        won_a, won_b = (outcome > 0).sum(axis=1), (outcome < 0).sum(axis=1)
        so_far = _score(base["a"][None, :], base["b"][None, :], categories)[0]
        rows.append({
            "teams": [team_a, team_b],
            "a": float((won_a > won_b).mean()),
            "tie": float((won_a == won_b).mean()),
            "b": float((won_a < won_b).mean()),
            "closed_form_a": closed_form(board, lineups, played, categories, base,
                                         rest)["matchup"],
            # Category score from what is counted so far, e.g. 5-3-1: finished days plus
            # today's finals. None before any game of the matchup is final.
            "so_far": ([int((so_far > 0).sum()), int((so_far < 0).sum()),
                        int((so_far == 0).sum())] if counted else None),
            "games_left": [int(played["a"].sum()), int(played["b"].sum())],
            # Started players still mid-game tonight, each side.
            "live": [int((rest["a"] > 0).sum()), int((rest["b"] > 0).sum())],
        })
    return {"period": live.number, "runs": runs, "margin": _margin(runs), "matchups": rows}


def _games_for(board, lineup: Sequence[int], games: Mapping[int, int],
               limit: int = MAX_GAMES) -> np.ndarray:
    players = board.pool.players
    out = []
    for index in lineup:
        player = players[index]
        if player.person_id not in games:
            raise DraftError(f"no game count for {player.name}")
        count = games[player.person_id]
        if not 0 <= count <= limit:
            raise DraftError(
                f"{player.name}: {count} games is not a week (0 to {limit})"
            )
        out.append(int(count))
    return np.array(out, dtype=int)


def _category_value(totals: np.ndarray, category: str) -> np.ndarray:
    """(n,) a team's weekly figure: a percentage as made/attempted, else a count."""
    if category in PERCENTAGE_COMPONENTS:
        makes, attempts = (_COL[s] for s in PERCENTAGE_COMPONENTS[category])
        a = totals[:, attempts].astype(float)
        return np.divide(totals[:, makes], a, out=np.zeros_like(a), where=a > 0)
    if category in _DERIVED_COUNTING:
        plus, minus = (_COL[s] for s in _DERIVED_COUNTING[category])
        return totals[:, plus] - totals[:, minus]
    return totals[:, _COL[category]]


def _score(totals_a: np.ndarray, totals_b: np.ndarray, categories) -> np.ndarray:
    """(n, C): +1 where A takes the category, -1 where B does, 0 for a tie.

    Percentages are compared EXACTLY, by cross-multiplying the integer makes and
    attempts, so two equal fractions tie instead of losing to float rounding. A team that
    attempted nothing shoots 0/1.
    """
    negated = negated_mask(categories)
    out = np.zeros((totals_a.shape[0], len(categories)), dtype=int)
    for c, category in enumerate(categories):
        if category in PERCENTAGE_COMPONENTS:
            makes, attempts = (_COL[s] for s in PERCENTAGE_COMPONENTS[category])
            ma, mb = totals_a[:, makes].astype(np.int64), totals_b[:, makes].astype(np.int64)
            aa = np.maximum(totals_a[:, attempts], 1).astype(np.int64)
            ab = np.maximum(totals_b[:, attempts], 1).astype(np.int64)
            diff = np.sign(ma * ab - mb * aa)
        else:
            diff = np.sign(
                _category_value(totals_a, category) - _category_value(totals_b, category)
            )
        out[:, c] = -diff if negated[c] else diff
    return out


def _margin(runs: int) -> float:
    """Half-width of a 95% interval on a simulated probability near 50%.

    The worst case, 1.96 * sqrt(0.25 / n): what ten runs can and cannot tell you, stated
    in the page's own units.
    """
    return float(1.96 * np.sqrt(0.25 / runs))


def _score_histogram(won_a: np.ndarray, won_b: np.ndarray, n_categories: int) -> list[dict]:
    """How the weeks finished, e.g. 5-4 or 4-3-2, most frequent first."""
    tied = n_categories - won_a - won_b
    keys, counts = np.unique(np.stack([won_a, won_b, tied], axis=1), axis=0, return_counts=True)
    rows = [
        {"a": int(k[0]), "b": int(k[1]), "tie": int(k[2]),
         "share": float(c / len(won_a))}
        for k, c in zip(keys, counts)
    ]
    return sorted(rows, key=lambda r: (-r["share"], -r["a"]))


def _sample(players, lineups, sampled, totals_a, totals_b, outcome,
            won_a, won_b, run, split) -> dict:
    """One simulated week in full: every player's games, both teams' totals. A player
    with a game under way has the rest of it first, flagged `rest_of_today`."""
    def side(lineup, offset, totals):
        rows = []
        for j, index in enumerate(lineup):
            tonight = bool(sampled.partial[offset + j] > 0)
            g = int(sampled.played[offset + j]) + tonight
            lines = sampled.games[run, offset + j, :g]
            rows.append({
                "person_id": players[index].person_id,
                "games": lines.tolist(),
                "week": lines.sum(axis=0).tolist(),
                "rest_of_today": tonight,
            })
        return {"players": rows, "totals": totals[run].tolist()}

    return {
        "a": side(lineups["a"], 0, totals_a),
        "b": side(lineups["b"], split, totals_b),
        "outcome": outcome[run].tolist(),
        "won_a": int(won_a[run]),
        "won_b": int(won_b[run]),
    }


# -- the closed form, for comparison -----------------------------------------------------

def closed_form(board, lineups, played, categories, base=None, rest=None) -> dict:
    """The board's own maths on THIS week: games fixed, so `G r` and `G S + G^2 Omega`.

    No schedule variance and no absence mixture -- the human has said who plays how
    often -- which is exactly the week the simulation plays. Finished days and lines so
    far (`base`) are known, so they move the mean and add no variance. A game under way
    adds its `rest` to G: noise is linear in game length, projection error quadratic in
    the total (`sim.week`, "A GAME UNDER WAY").
    """
    fit = load_covariance_fit()
    players = board.pool.players
    totals = {}
    for side, lineup in lineups.items():
        rates = raw_rates([players[i] for i in lineup])
        g = played[side].astype(float)
        if rest is not None:
            g = g + np.asarray(rest[side], dtype=float)
        g = g[:, None, None]
        mean = (g[:, :, 0] * rates).sum(axis=0)
        if base is not None:
            mean = mean + np.asarray(base[side], dtype=float)
        omega = projection_errors([players[i] for i in lineup], fit)
        cov = (g * per_game_covariance(rates, fit) + g**2 * omega).sum(axis=0)
        totals[side] = np.concatenate([mean, cov[_TRIU]])
    return _pair(totals["a"], totals["b"], categories)


def board_pair(board, projection, team_a: str, team_b: str, categories) -> dict:
    """The League Board's number for this pair: an average week, not this one."""
    layout = live_contributions(board)
    return _pair(
        layout.totals(projection.teams[team_a].lineup),
        layout.totals(projection.teams[team_b].lineup),
        categories,
    )


def _pair(totals_a: np.ndarray, totals_b: np.ndarray, categories) -> dict:
    pct = tuple(c for c in categories if c in PERCENTAGE_COMPONENTS)
    layout = Contributions(
        values=np.zeros((0, totals_a.shape[0])),
        counting_categories=tuple(c for c in categories if c not in pct),
        percentage_categories=pct,
    )
    mu_a, cov_a = category_moments(totals_a, layout)
    mu_b, cov_b = category_moments(totals_b, layout)
    grid = matchup_grid(mu_a, cov_a, mu_b, cov_b, negated_mask(layout.categories))
    return {
        "category": [float(p) for p in grid.category],
        "matchup": float(grid.matchup()),
    }
