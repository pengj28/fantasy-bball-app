"""The canonical projection record every source must produce.

One frozen record per player. Every stat is a PER-GAME rate except `gp`, which is a
season total (and, for Hashtag, already a forecast rather than a historical count).

THERE IS DELIBERATELY NO FG%/FT% FIELD. Percentages are always derived downstream from
makes and attempts, never stored, blended, or valued directly. The reason is that a
player's effect on a team's AGGREGATE percentage depends on their attempt volume, so
the model needs volumes to attempt-weight correctly. Storing a bare percentage throws
away exactly the information that makes the percentage categories tractable, and a
source that cannot supply makes/attempts is disqualified from this system entirely.

FGMI IS A PROPERTY FOR THE SAME REASON, one step further. Field goals missed is exactly
`fga - fgm`; storing it as a field would create a second copy that an override, a blend
or a hand-edited fixture could put out of step with the two numbers it is defined by. A
derived property cannot disagree with its own definition.

PF IS THE ONE FIELD NO SOURCE FILLS IN. Hashtag, ESPN and DARKO were all checked and
none projects fouls, so `pf` arrives from `pf.py`'s own model rather than from the
parser, and `pf_source` records which rung of that cascade produced it. The default of
0.0 is deliberately a visible wrong answer rather than a plausible one: a player whose
PF never got attached scores as a zero-foul saint, which shows up immediately on the
board instead of hiding inside a league-average guess.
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

    #: Personal fouls per game. Modelled rather than sourced -- see the module docstring.
    pf: float = 0.0

    #: Projected minutes per game. Not a category -- it is the INPUT to the PF model,
    #: which predicts a per-MINUTE foul rate and multiplies by minutes. See `pf.py`.
    mpg: float = 0.0

    #: Which rung of the PF cascade produced `pf`. Carried to the board so a positional
    #: prior -- a guess, on the category with the least data behind it -- is visible on
    #: screen rather than indistinguishable from a real projection.
    pf_source: str = "none"

    #: Source-provided ADP, purely informational -- never an input to valuation.
    adp: float | None = None

    #: NBA team abbreviation, for display.
    team: str | None = None

    #: This player's own projection error covariance, 12x12 over `variance.RAW_STATS`
    #: flattened row-major, or None for the preseason Omega every player starts with. Set
    #: only by the live layer (`live.py`), whose posterior is tighter than the preseason
    #: projection it started from.
    projection_error: tuple[float, ...] | None = None

    #: Games this season the live layer has folded into the rates above. 0 = the
    #: projection exactly as the source published it.
    live_games: int = 0

    @property
    def fg_pct(self) -> float:
        """Derived on read, never stored. Zero attempts is a real case (deep bench)."""
        return self.fgm / self.fga if self.fga > 0 else 0.0

    @property
    def ft_pct(self) -> float:
        return self.ftm / self.fta if self.fta > 0 else 0.0

    @property
    def fgmi(self) -> float:
        """Field goals MISSED per game, derived on read. A scored category since the
        league went to 11, and never stored -- see the module docstring."""
        return self.fga - self.fgm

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
