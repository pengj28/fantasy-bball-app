"""The static board: pool -> G-scores -> replacement -> VOR -> market price.

This is the whole draft-state-independent half of the system, assembled once and cached.
Nothing in here changes when a player is bought: the projections do not change, the
G-scores do not change, and replacement levels are deliberately static (see
`replacement.py`). Only the exchange rate's numerator and denominator move during a
draft, and that is computed live on top of this.

The cache key is the pool plus the settings version. The pool is itself cached on every
file that feeds it (`pool.py`), so a new pool -- a re-saved page, an override, or in the
season helper the day's game logs -- is a new board. `settings.py` bumps a counter on
every mutation, so editing the league size in the settings tab invalidates every derived
artifact here without anyone remembering to bust it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..model.gscore import ScoredPool, score_pool
from ..projections.pool import Pool, load_pool
from ..settings import (
    CATEGORY_LABELS,
    PERCENTAGE_COMPONENTS,
    get_settings,
    settings_version,
)
from .market import ExchangeRate, predraft_rate
from .replacement import Replacement, compute_replacement


@dataclass(frozen=True, eq=False)
class StaticBoard:
    """`eq=False` so the board hashes by IDENTITY. It holds numpy arrays, which are
    unhashable, and field-wise equality would be meaningless for a cached artifact
    anyway. Identity is the right key: `static_board()` already returns the same
    instance for the same inputs, so downstream `lru_cache`s keyed on a board get hits
    exactly when they should and miss when the board is rebuilt."""

    pool: Pool
    scored: ScoredPool
    replacement: Replacement

    #: The pre-draft exchange rate. Frozen: imputation converts with this one forever,
    #: because using the live rate there would be circular.
    frozen_rate: ExchangeRate

    #: (n_players,) pre-draft market price in dollars.
    market_price: np.ndarray

    #: Player indices sorted by baseline value, best first.
    order: np.ndarray

    def __len__(self) -> int:
        return len(self.scored)

    def rows(self, limit: int | None = None) -> list[dict]:
        """Display rows, best first.

        Raw per-game stats and volume-weighted percentages -- NOT z-scores. A G-score
        means nothing to a human scanning the board mid-auction; the valuation columns
        stay backend-only and what shows up is the stat line the number came from.
        """
        scored = self.scored
        out = []
        for rank, i in enumerate(self.order[: limit or len(self.order)], start=1):
            player = scored.players[i]
            row = {
                "rank": rank,
                "person_id": player.person_id,
                "name": player.name,
                "team": player.team,
                "positions": list(player.positions),
                "gp": player.gp,
                "mpg": player.mpg,
                # Games this season already folded into the line (season helper only).
                "live_games": player.live_games,
                # The volumes behind the two percentages: a 90% shooter on 2 attempts and
                # on 9 are different players for a team's FT%.
                "fgm": player.fgm, "fga": player.fga,
                "ftm": player.ftm, "fta": player.fta,
                "baseline_value": float(scored.baseline_value[i]),
                "aggregate_gscore": float(scored.aggregate[i]),
                "vor": float(self.replacement.vor[i]),
                "replacement_position": self.replacement.player_position[i],
                "market_price": float(self.market_price[i]),
                # Which rung of the PF cascade this row's fouls came from. On the board
                # so a positional guess is visibly a guess: PF is the one category with
                # no projection source, and a row running on the positional prior is a
                # different kind of number from the ten beside it.
                "pf_source": player.pf_source,
                "stats": {
                    "fg_pct": player.fg_pct,
                    "ft_pct": player.ft_pct,
                    **{c: player.counting_stat(c)
                       for c in scored.weekly.counting_categories},
                },
                "gscores": {
                    c: float(scored.gscores[i, j])
                    for j, c in enumerate(scored.categories)
                },
            }
            out.append(row)
        return out


def static_board(
    path: str | Path | None = None, *, live: bool = True, before: date | None = None,
) -> StaticBoard:
    """Build (or return the cached) static board. `live=False`: the board over the
    projections as saved, even in the season helper (see `load_pool`). `before`: the
    live board as it stood that morning, from only the games played before it."""
    return _cached_board(load_pool(path, live=live, before=before), settings_version())


#: Four, for the season helper's live, preseason and week-ago boards plus one spare.
@lru_cache(maxsize=4)
def _cached_board(pool: Pool, _settings_version: int) -> StaticBoard:
    scored = score_pool(pool.players)
    replacement = compute_replacement(pool.players, scored.baseline_value)
    rate = predraft_rate(replacement.vor)

    return StaticBoard(
        pool=pool,
        scored=scored,
        replacement=replacement,
        frozen_rate=rate,
        market_price=np.asarray(rate.price(replacement.vor), dtype=float),
        order=np.argsort(-scored.baseline_value, kind="stable"),
    )


def format_board(board: StaticBoard, limit: int = 25) -> str:
    """A fixed-width dump for eyeballing. Section 13.4 insists on this step: three of
    this system's worst bugs were invisible to unit tests and obvious within thirty
    seconds of looking at an actual board."""
    counting = board.scored.weekly.counting_categories
    header = (
        f"{'#':>3} {'player':24} {'pos':9} {'gp':>3} "
        f"{'FG%':>5} {'FT%':>5} " + " ".join(f"{CATEGORY_LABELS[c]:>5}" for c in counting)
        + f" {'base':>6} {'VOR':>6} {'$':>6}"
    )
    lines = [header, "-" * len(header)]
    for row in board.rows(limit):
        stats = row["stats"]
        lines.append(
            f"{row['rank']:>3} {row['name'][:24]:24} "
            f"{'/'.join(row['positions']):9} {row['gp']:>3} "
            f"{stats['fg_pct']:>5.3f} {stats['ft_pct']:>5.3f} "
            + " ".join(f"{stats[c]:>5.1f}" for c in counting)
            + f" {row['baseline_value']:>6.2f} {row['vor']:>6.2f} "
              f"{row['market_price']:>6.0f}"
        )
    return "\n".join(lines)
