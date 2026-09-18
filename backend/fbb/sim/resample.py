"""The independent scorer: real player-weeks, counted rather than modelled.

THIS IS THE ONLY THING THAT BREAKS THE CIRCULARITY. The engine maximises P(win >=6 of 11)
under a parametric weekly variance model of its own construction. Scoring it with that
same model cannot detect a miscalibration IN that model -- section 13.3 says so, and the
harness is worth very little without this file.

Four assumptions the engine makes, and this scorer does not:

  1. weekly totals are Normal          -- here they are whatever the real weeks were,
                                          skew, zeros, 50-point nights and all;
  2. the eleven categories are independent -- here a big week lifts PTS, REB, AST and TO
                                          together, because they came from ONE real week
                                          of ONE real player;
  3. variance is `phi_c * mu + Var[G] * r^2` with fitted dispersion -- here it is the
                                          observed spread, dispersion never enters;
  4. availability is `gp/82`, spread evenly -- here games-per-week comes from a real
                                          week, so absences arrive in blocks the way
                                          injuries actually do.

WHAT IS STILL SHARED, AND WHY IT HAS TO BE. The PROJECTIONS. A scorer that used last
season's raw production would be grading the projections, not the draft: the engine and
the bots both buy against the same Hashtag forecast, and a player whose real season
diverged from it would swing the score for reasons no seat could have known. So a
sampled week is used for its SHAPE and rescaled to the projected level:

    production_c = projected_rate_c * (gp/82) * games_per_week * deviation_c

where `deviation` is the donor week's production divided by what an average week for
that donor would have been. By construction the deviations average to exactly 1 per
category, so expected production is exactly the projection and everything the resample
contributes is variation. Games-per-week is measured from the logs themselves rather
than imported from `constants.py`, because a shared constant is a shared assumption.

DONORS. A player is their own donor whenever they have `MIN_DONOR_WEEKS` real weeks,
which covers most of the pool. Rookies and players who missed most of last season get the
nearest donor by PROJECTED profile -- projection matched to projection, then that other
player's real weeks used. The alternative, inventing a synthetic week, would put the
parametric model back into the independent scorer through the side door.

THE ONE PLACE A RATIO CAN BLOW UP is a category the donor barely recorded: dividing by a
season rate near zero turns one stray block into a deviation of 40. Any category where
the donor's season total is under `MIN_DONOR_TOTAL` is therefore held flat at 1.0 -- no
variation rather than absurd variation -- and the count of flattened columns is reported
rather than buried, because it is a real (if small) understatement of variance.

WHAT THIS STILL DOES NOT MODEL: players on the same fantasy roster are sampled
independently, so a league-wide light schedule week is not reproduced. Section 12
measured the correlation effect at ~+/-0.02-0.03 and ranked it below fixing marginal
distributions; the same judgement applies here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from ..league.state import DraftState
from ..settings import NEGATED_CATEGORIES, PERCENTAGE_COMPONENTS, get_settings
from .gamelogs import CATEGORY_COLUMNS, DEFAULT_SEASON, WeeklyLogs, load_weekly_logs

#: Categories the scorer derives from other columns rather than reading: `left - right`.
DERIVED_CATEGORIES: dict[str, tuple[str, str]] = {"fgmi": ("fga", "fgm")}
from .scorer import LeagueScores, lineups

#: Real weeks a player needs before they can be their own donor.
MIN_DONOR_WEEKS = 10

#: Season total below which a donor's category is held flat instead of ratio'd.
MIN_DONOR_TOTAL = 5.0

#: RNG stream id for week draws. Keyed per PLAYER, never per roster, so the same player
#: lives the same season in both arms of a paired trial no matter who drafted them.
_WEEK_STREAM = 0x33C0


@dataclass(frozen=True)
class Donors:
    """Per-pool-player resampling material, built once per board."""

    season: str

    #: pool index -> (n_weeks, len(CATEGORY_COLUMNS)) deviations averaging 1.0.
    deviations: tuple[np.ndarray, ...]

    #: (n_players, len(CATEGORY_COLUMNS)) expected weekly totals under the projection.
    expected: np.ndarray

    #: pool index -> the person_id whose weeks were used.
    donor_id: tuple[int, ...]

    #: How many players are their own donor. The rest are profile matches.
    self_donors: int

    #: (player, category) pairs held flat by the MIN_DONOR_TOTAL guard.
    flat_columns: int

    games_per_week: float


def build_donors(board, logs: WeeklyLogs | None = None) -> Donors:
    """Assign every pool player a donor and precompute their deviation matrix."""
    logs = logs or load_weekly_logs()
    players = board.pool.players
    n_cols = len(CATEGORY_COLUMNS)

    # -- who can donate --------------------------------------------------------
    eligible: dict[int, np.ndarray] = {}
    for i, player in enumerate(players):
        rows = logs.weeks.get(player.person_id)
        if rows is not None and len(rows) >= MIN_DONOR_WEEKS:
            eligible[i] = rows
    if not eligible:
        raise RuntimeError(
            f"no pool player has {MIN_DONOR_WEEKS}+ weeks in the {logs.season} logs; "
            "the cache and the projections are probably for different eras"
        )

    profiles = _profiles(players)
    donor_pool = np.array(sorted(eligible))
    donor_profiles = profiles[donor_pool]

    deviations: list[np.ndarray] = []
    donor_id: list[int] = []
    self_donors = 0
    flat_columns = 0

    cache: dict[int, tuple[np.ndarray, int]] = {}
    for i, player in enumerate(players):
        if i in eligible:
            source = i
            self_donors += 1
        else:
            distance = np.linalg.norm(donor_profiles - profiles[i], axis=1)
            source = int(donor_pool[int(np.argmin(distance))])

        if source not in cache:
            cache[source] = _deviations(eligible[source])
        matrix, flattened = cache[source]
        deviations.append(matrix)
        donor_id.append(players[source].person_id)
        flat_columns += flattened

    expected = np.zeros((len(players), n_cols))
    for i, player in enumerate(players):
        rate = np.array([getattr(player, c) for c in CATEGORY_COLUMNS], dtype=float)
        expected[i] = rate * player.availability * logs.games_per_week

    return Donors(
        season=logs.season,
        deviations=tuple(deviations),
        expected=expected,
        donor_id=tuple(donor_id),
        self_donors=self_donors,
        flat_columns=flat_columns,
        games_per_week=logs.games_per_week,
    )


def _deviations(weeks: np.ndarray) -> tuple[np.ndarray, int]:
    """One donor's weeks as multiplicative deviations that average to exactly 1.

    `weeks[:, 0]` is games; the rest are totals. The reference a week is divided by is
    `season per-game rate * mean games per week`, which is what an ordinary week for
    this donor looked like. Dividing by that makes the column mean exactly 1:

        mean_w( x_w ) / (sum_w x_w / sum_w g_w * mean_w g_w) = 1

    so availability variation rides along inside the deviation -- a donor who missed
    three weeks contributes three near-zero weeks -- while the LEVEL is set entirely by
    whoever the deviations get applied to.
    """
    games = weeks[:, 0]
    totals = weeks[:, 1:]
    season_totals = totals.sum(axis=0)
    total_games = games.sum()
    mean_games = games.mean()

    reference = np.zeros_like(season_totals)
    usable = (season_totals >= MIN_DONOR_TOTAL) & (total_games > 0) & (mean_games > 0)
    reference[usable] = season_totals[usable] / total_games * mean_games

    out = np.ones_like(totals)
    out[:, usable] = totals[:, usable] / reference[usable]
    return out, int((~usable).sum())


def _profiles(players: Sequence) -> np.ndarray:
    """(n_players, n_cols) projected weekly production, standardised per category.

    Only used to find a stand-in donor for someone with no usable history, so the metric
    just has to put a high-usage big next to another high-usage big rather than next to a
    three-point specialist. Standardising stops PTS, which is an order of magnitude
    larger than STL, from being the only thing the distance sees.
    """
    raw = np.array([
        [getattr(p, c) * p.availability for c in CATEGORY_COLUMNS] for p in players
    ], dtype=float)
    spread = raw.std(axis=0)
    spread[spread <= 0] = 1.0
    return raw / spread


def resample_scores(
    board,
    state: DraftState,
    donors: Donors,
    *,
    weeks: int = 2000,
    seed: int = 0,
) -> LeagueScores:
    """Simulate `weeks` seasons-worth of weeks and count who wins the matchups.

    Every team's weekly line is drawn once per week and reused against all fifteen
    opponents that week, which is both cheaper and more faithful than redrawing per
    matchup: in a real week a team has one stat line, and everyone plays it.
    """
    settings = get_settings()
    teams = tuple(state.teams)
    chosen = lineups(board, state)

    totals = np.zeros((weeks, len(teams), len(CATEGORY_COLUMNS)))
    drawn: dict[int, np.ndarray] = {}
    for t, name in enumerate(teams):
        for index in chosen[name]:
            sample = drawn.get(index)
            if sample is None:
                sample = drawn[index] = _player_weeks(board, donors, index, weeks, seed)
            totals[:, t, :] += sample

    values = _category_values(totals, settings.categories)
    negated = np.array(
        [c in NEGATED_CATEGORIES for c in settings.categories], dtype=bool
    )

    n = len(teams)
    won = np.zeros((weeks, n, n))
    for c in range(values.shape[-1]):
        column = values[:, :, c]
        diff = column[:, :, None] - column[:, None, :]
        if negated[c]:
            diff = -diff
        won += (diff > 0) + 0.5 * (diff == 0)

    threshold = settings_threshold()
    outcome = (won > threshold).astype(float) + 0.5 * (won == threshold)
    matrix = outcome.mean(axis=0)

    off_diagonal = matrix.sum(axis=1) - np.diagonal(matrix)
    win_rate = off_diagonal / max(n - 1, 1)
    return LeagueScores(
        win_rate={name: float(win_rate[i]) for i, name in enumerate(teams)},
        matrix=matrix,
        teams=teams,
    )


def settings_threshold() -> float:
    """Categories-won boundary for a matchup win, as a midpoint.

    `>= 6 of 11` becomes `> 5.5` so that a tied category, which contributes 0.5, lands on
    the right side of the line without a special case.

    Reads the live settings rather than a constant, for the same reason `winprob` does:
    the threshold is a majority of the ACTIVE categories, and the scorer must not grade
    the engine against a different rule than the engine optimised for.
    """
    from ..settings import get_settings

    return get_settings().categories_to_win - 0.5


def _player_weeks(board, donors: Donors, index: int, weeks: int, seed: int) -> np.ndarray:
    """(weeks, n_cols) one player's simulated season, reproducible from (seed, player).

    Keyed on the PERSON, not on the roster slot, which is what makes this scorer paired:
    if both arms roster Jokic, both arms give him the same 2,000 weeks, and the delta
    between the arms comes from who else is on the roster.
    """
    person_id = int(board.pool.players[index].person_id)
    rng = np.random.default_rng([seed, _WEEK_STREAM, person_id])
    matrix = donors.deviations[index]
    picks = rng.integers(0, len(matrix), size=weeks)
    return donors.expected[index] * matrix[picks]


def _category_values(totals: np.ndarray, categories: Sequence[str]) -> np.ndarray:
    """(weeks, teams, n_categories) from summed makes/attempts/counting totals.

    Percentages are ratios of sums, exactly as everywhere else in this codebase: a team's
    FG% for the week is its made shots over its attempts, so a high-volume 45% shooter
    outweighs a low-volume 60% one without anyone having to weight anything by hand.

    FGMI is a difference of sums for the same reason, and taking it here rather than
    caching it is what keeps the scorer self-consistent: a week's misses are that week's
    simulated attempts minus that week's simulated makes, so FGMI can never disagree with
    the FG% computed from the very same two numbers.
    """
    column = {name: i for i, name in enumerate(CATEGORY_COLUMNS)}
    out = np.empty(totals.shape[:2] + (len(categories),))
    for i, category in enumerate(categories):
        if category in DERIVED_CATEGORIES:
            left, right = DERIVED_CATEGORIES[category]
            out[..., i] = totals[..., column[left]] - totals[..., column[right]]
        elif category in PERCENTAGE_COMPONENTS:
            makes, attempts = PERCENTAGE_COMPONENTS[category]
            numerator = totals[..., column[makes]]
            denominator = totals[..., column[attempts]]
            out[..., i] = np.divide(
                numerator, denominator,
                out=np.zeros_like(numerator), where=denominator > 0,
            )
        else:
            out[..., i] = totals[..., column[category]]
    return out


def describe(donors: Donors, board) -> Mapping[str, float]:
    """Coverage numbers for the run header. Report them; do not assert on them."""
    n = len(board.pool.players)
    return {
        "season": donors.season,
        "players": n,
        "self_donors": donors.self_donors,
        "matched_donors": n - donors.self_donors,
        "flat_category_columns": donors.flat_columns,
        "games_per_week": donors.games_per_week,
    }
