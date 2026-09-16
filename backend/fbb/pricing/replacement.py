"""Position-aware replacement level, and value over replacement.

Replacement level must be computed PER POSITION, because the league enforces position
constraints: the 40th-best center is scarcer than the 40th-best guard, and a pricing
model that ignores that will systematically underpay for bigs.

THE RANK IS CALIBRATED, NOT ASSUMED (landmine 8). The naive reading of "at least one
starter per position" says the replacement rank is `teams * 1` = 16. That is wrong, and
expensively so: it cleared only ~45 of 582 players when the league actually rosters 144.
The position rule is a MINIMUM, not real demand -- teams roster nine players and most of
them are not filling a positional requirement. So instead of hand-picking a rank, binary
search the smallest per-position rank threshold that puts `teams * roster_spots` players
over replacement at any eligible position. The count of qualifying players is monotone
non-decreasing in the rank (a deeper rank can only lower every level, which can only let
more players clear), so binary search is valid. It also self-calibrates: change the
league size, the pool depth, or the eligibility mapping and the rank follows.

REPLACEMENT LEVELS ARE STATIC. They are computed once from the full pool and never
recomputed from a shrinking undrafted pool. Recomputing them live would make the
positional floor gyrate with the arbitrary order players happen to get bought in, which
is not what "replacement level" means -- it is a property of the player population, not
of who is left.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from ..projections.schema import PlayerProjection
from ..settings import MAIN_POSITIONS, get_settings


@dataclass(frozen=True)
class Replacement:
    """Calibrated replacement levels and the VOR they imply."""

    #: The calibrated per-position rank. Read as "the Nth best player eligible at a
    #: position defines replacement level there".
    rank: int

    #: Replacement level per position, in baseline-value units.
    levels: Mapping[str, float]

    #: (n_players,) the level each player was actually measured against -- the LOWEST
    #: among their eligible positions.
    player_level: np.ndarray

    #: (n_players,) position name that supplied that level.
    player_position: tuple[str, ...]

    #: (n_players,) baseline_value - player_level. The quantity dollars are bought with.
    vor: np.ndarray

    #: How many players clear replacement, and how many the calibration targeted.
    qualifying: int
    target: int


def compute_replacement(
    players: Sequence[PlayerProjection],
    baseline_value: np.ndarray,
    *,
    target: int | None = None,
) -> Replacement:
    """Calibrate the replacement rank by binary search, then compute VOR."""
    settings = get_settings()
    target = settings.total_roster_spots if target is None else target

    eligible = _eligibility(players)
    # Per position, the baseline values of eligible players sorted best first. The
    # search then just indexes into these.
    ranked = {
        pos: np.sort(baseline_value[idx])[::-1] if len(idx) else np.array([])
        for pos, idx in eligible.items()
    }

    deepest = max((len(v) for v in ranked.values()), default=0)
    if deepest == 0:
        raise ValueError("no player in the pool is eligible at any main position")

    rank = _search_rank(baseline_value, eligible, ranked, target, deepest)
    levels = {pos: _level_at(ranked[pos], rank) for pos in ranked}
    player_level, player_position = _best_level(eligible, levels, len(players))

    vor = baseline_value - player_level
    return Replacement(
        rank=rank,
        levels=levels,
        player_level=player_level,
        player_position=player_position,
        vor=vor,
        qualifying=int((vor > 0).sum()),
        target=target,
    )


def _eligibility(players: Sequence[PlayerProjection]) -> dict[str, np.ndarray]:
    """Player indices eligible at each main position."""
    buckets: dict[str, list[int]] = {pos: [] for pos in MAIN_POSITIONS}
    for i, player in enumerate(players):
        for pos in player.positions:
            if pos in buckets:
                buckets[pos].append(i)
    return {pos: np.array(idx, dtype=int) for pos, idx in buckets.items()}


def _level_at(ranked: np.ndarray, rank: int) -> float:
    """Replacement level for one position at a given rank.

    A position thinner than the rank clamps to its worst eligible player: you cannot
    replace with someone who does not exist, so the floor is the last real body. An
    empty position returns +inf, which makes it never the minimum for anybody -- and
    since no player is eligible there, it is never consulted anyway.
    """
    if len(ranked) == 0:
        return float("inf")
    return float(ranked[min(rank, len(ranked)) - 1])


def _best_level(
    eligible: Mapping[str, np.ndarray], levels: Mapping[str, float], n_players: int
) -> tuple[np.ndarray, tuple[str, ...]]:
    """Each player's LOWEST eligible replacement level -- the flex convention.

    A multi-position-eligible player is measured against the easiest position they
    qualify for. A player is never penalized for being eligible at more spots.
    """
    best = np.full(n_players, np.inf)
    where = ["" for _ in range(n_players)]
    for pos, idx in eligible.items():
        if len(idx) == 0:
            continue
        level = levels[pos]
        improves = idx[level < best[idx]]
        best[improves] = level
        for i in improves:
            where[i] = pos
    return best, tuple(where)


def _count_qualifying(
    baseline_value: np.ndarray,
    eligible: Mapping[str, np.ndarray],
    ranked: Mapping[str, np.ndarray],
    rank: int,
) -> int:
    """Players strictly above replacement at ANY eligible position.

    Counting distinct players rather than summing per-position counts is what "accounting
    for multi-position overlap" means: a dual-eligible player who clears at both PG and
    SG is one rostered body, not two.
    """
    levels = {pos: _level_at(ranked[pos], rank) for pos in ranked}
    level, _ = _best_level(eligible, levels, len(baseline_value))
    return int((baseline_value > level).sum())


def _search_rank(
    baseline_value: np.ndarray,
    eligible: Mapping[str, np.ndarray],
    ranked: Mapping[str, np.ndarray],
    target: int,
    deepest: int,
) -> int:
    """Smallest rank whose qualifying count reaches `target`.

    Monotone in rank, so this is a clean binary search. If even the deepest possible
    rank cannot reach the target the pool is genuinely too shallow for the league, and
    the deepest rank is the best available answer -- the loud complaint about a
    truncated pool belongs to the parser's MIN_PLAYERS guard, which has already run.
    """
    lo, hi = 1, deepest
    if _count_qualifying(baseline_value, eligible, ranked, hi) < target:
        return hi
    while lo < hi:
        mid = (lo + hi) // 2
        if _count_qualifying(baseline_value, eligible, ranked, mid) >= target:
            hi = mid
        else:
            lo = mid + 1
    return lo
