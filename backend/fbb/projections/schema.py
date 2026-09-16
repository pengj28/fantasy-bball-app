"""The canonical projection record every source must produce.

One frozen record per player. Every stat is a PER-GAME rate except `gp`, which is a
season total (and, for Hashtag, already a forecast rather than a historical count).

THERE IS DELIBERATELY NO FG%/FT% FIELD. Percentages are always derived downstream from
makes and attempts, never stored, blended, or valued directly. The reason is that a
player's effect on a team's AGGREGATE percentage depends on their attempt volume, so
the model needs volumes to attempt-weight correctly. Storing a bare percentage throws
away exactly the information that makes the percentage categories tractable, and a
source that cannot supply makes/attempts is disqualified from this system entirely.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PlayerProjection:
    person_id: int
    name: str

    #: Main-position tokens the player is eligible at, e.g. ("PG", "SG").
    positions: tuple[str, ...]

    #: Projected games played this season (a season total, not a rate).
    gp: int

    # -- per-game rates ---------------------------------------------------------
    fgm: float
    fga: float
    ftm: float
    fta: float
    fg3m: float
    pts: float
    reb: float
    ast: float
    stl: float
    blk: float
    tov: float

    #: Source-provided ADP, purely informational -- never an input to valuation.
    adp: float | None = None

    #: NBA team abbreviation, for display.
    team: str | None = None

    @property
    def fg_pct(self) -> float:
        """Derived on read, never stored. Zero attempts is a real case (deep bench)."""
        return self.fgm / self.fga if self.fga > 0 else 0.0

    @property
    def ft_pct(self) -> float:
        return self.ftm / self.fta if self.fta > 0 else 0.0

    @property
    def availability(self) -> float:
        """Fraction of scheduled games expected to be played, a = gp/82, clamped.

        Enters expectation math LINEARLY in both the static and live layers. An
        earlier build used sqrt() in one layer and linear in the other, which made the
        layers disagree exactly at fragile stars and produced a phantom positive
        fit-delta on injury-prone players.
        """
        from ..constants import GAMES_IN_SEASON
        return min(1.0, max(0.0, self.gp / GAMES_IN_SEASON))

    def counting_stat(self, category: str) -> float:
        """Per-game rate for a counting category, by the model's internal name."""
        try:
            return getattr(self, category)
        except AttributeError:
            raise ValueError(f"{category!r} is not a counting stat on PlayerProjection")
