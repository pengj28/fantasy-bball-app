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
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Mapping, Sequence

import numpy as np

from ..league.state import DraftError, DraftState
from ..model.imputation import project_rosters
from ..model.marginal import live_contributions
from ..model.variance import (
    RAW_STATS, load_covariance_fit, per_game_covariance, raw_rates,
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
#: human type a day in; seven days is the physical ceiling.
MAX_GAMES = 7

#: When a player's schedule is unknown (no cache, or an unrecognised team), the page
#: starts him on these weekdays -- three games, the nearest whole number to 3.28.
FALLBACK_DAYS: tuple[int, ...] = (0, 2, 4)

_TRIU = np.triu_indices(len(RAW_STATS))
_COL = {stat: i for i, stat in enumerate(RAW_STATS)}
_DERIVED_COUNTING = {"fgmi": ("fga", "fgm")}


# -- setup: who plays, and on which days ------------------------------------------------

def simulator_setup(
    board, state: DraftState, *, week: date | None = None, today: date | None = None
) -> dict:
    """Every team's projected lineup, and each player's games in one Monday-Sunday week.

    The lineup is the same object the League Board scores -- real active players plus
    stand-ins for open slots -- so a team here is the team on the board, with stand-ins
    flagged rather than hidden.
    """
    settings = get_settings()
    projection = project_rosters(board, state)
    players = board.pool.players

    try:
        schedule = load_schedule()
    except ScheduleUnavailable:
        schedule = None

    weeks = _weeks(schedule)
    if week is None:
        week = _default_week(weeks, today or date.today())
    else:
        week = week - timedelta(days=week.weekday())
    days = [week + timedelta(days=d) for d in range(7)]

    teams = []
    for name, team in projection.teams.items():
        standins = set(team.standins)
        rows = []
        for index in team.lineup:
            player = players[index]
            scheduled = _scheduled_days(schedule, player.team, days)
            rows.append({
                "person_id": player.person_id,
                "name": player.name,
                "nba_team": player.team,
                "positions": list(player.positions),
                "imputed": index in standins,
                # Null when the schedule cannot say: the page then lets every day be
                # toggled and starts from FALLBACK_DAYS.
                "scheduled": scheduled,
                "per_game": _per_game(player),
            })
        teams.append({"name": name, "is_me": name == settings.my_team, "players": rows})

    return {
        "week": week.isoformat(),
        "days": [d.isoformat() for d in days],
        "weeks": [w.isoformat() for w in weeks],
        "schedule_available": schedule is not None,
        "fallback_days": list(FALLBACK_DAYS),
        "teams": teams,
        "categories": _category_meta(),
        "run_sizes": list(RUN_SIZES),
        "stats": list(RAW_STATS),
    }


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
    games: Mapping[int, int]          # person_id -> games this week
    runs: int
    seed: int | None = None


def simulate_payload(board, state: DraftState, request: SimRequest) -> dict:
    """Play `runs` weeks of A against B and report what happened."""
    if request.runs not in RUN_SIZES:
        raise DraftError(f"runs must be one of {', '.join(map(str, RUN_SIZES))}")
    if request.team_a == request.team_b:
        raise DraftError("pick two different teams")

    projection = project_rosters(board, state)
    for name in (request.team_a, request.team_b):
        if name not in projection.teams:
            raise DraftError(f"unknown team {name!r}")

    players = board.pool.players
    lineups = {
        side: list(projection.teams[name].lineup)
        for side, name in (("a", request.team_a), ("b", request.team_b))
    }
    played = {side: _games_for(board, lineup, request.games) for side, lineup in lineups.items()}

    seed = request.seed if request.seed is not None else secrets.randbits(32)
    rng = np.random.default_rng(seed)
    fit = load_covariance_fit()

    # One draw for both teams, so a run is one stream from one seed.
    order = lineups["a"] + lineups["b"]
    sampled = sample_weeks(
        raw_rates([players[i] for i in order]),
        np.concatenate([played["a"], played["b"]]),
        request.runs, rng, fit=fit,
    )
    split = len(lineups["a"])
    week = sampled.week                                        # (n, p, 12)
    totals_a = week[:, :split].sum(axis=1)
    totals_b = week[:, split:].sum(axis=1)

    categories = _categories()
    outcome = _score(totals_a, totals_b, categories)          # (n, C) +1 / 0 / -1
    won_a = (outcome > 0).sum(axis=1)
    won_b = (outcome < 0).sum(axis=1)

    closed = closed_form(board, lineups, played, categories)
    board_week = board_pair(board, projection, request.team_a, request.team_b, categories)

    return {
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
            _sample(players, lineups, played, sampled.games, totals_a, totals_b,
                    outcome, won_a, won_b, run, split)
            for run in range(min(SAMPLE_WEEKS, request.runs))
        ],
    }


def _games_for(board, lineup: Sequence[int], games: Mapping[int, int]) -> np.ndarray:
    players = board.pool.players
    out = []
    for index in lineup:
        player = players[index]
        if player.person_id not in games:
            raise DraftError(f"no game count for {player.name}")
        count = games[player.person_id]
        if not 0 <= count <= MAX_GAMES:
            raise DraftError(
                f"{player.name}: {count} games is not a week (0 to {MAX_GAMES})"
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


def _sample(players, lineups, played, games, totals_a, totals_b, outcome,
            won_a, won_b, run, split) -> dict:
    """One simulated week in full: every player's games, both teams' totals."""
    def side(lineup, offset, totals):
        rows = []
        for j, index in enumerate(lineup):
            g = int(played["a" if offset == 0 else "b"][j])
            lines = games[run, offset + j, :g]
            rows.append({
                "person_id": players[index].person_id,
                "games": lines.tolist(),
                "week": lines.sum(axis=0).tolist(),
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

def closed_form(board, lineups, played, categories) -> dict:
    """The board's own maths on THIS week: games fixed, so `G r` and `G S + G^2 Omega`.

    No schedule variance and no absence mixture -- the human has said who plays how
    often -- which is exactly the week the simulation plays.
    """
    fit = load_covariance_fit()
    players = board.pool.players
    totals = {}
    for side, lineup in lineups.items():
        rates = raw_rates([players[i] for i in lineup])
        g = played[side].astype(float)[:, None, None]
        mean = (g[:, :, 0] * rates).sum(axis=0)
        cov = (g * per_game_covariance(rates, fit) + g**2 * fit.projection_error).sum(axis=0)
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
