"""Projected personal fouls, the one scored category with no source to read.

PF became a category on 2026-09-18 and nobody projects it. Hashtag does not publish it,
DARKO does not offer it, and ESPN -- the league's own provider, so the likeliest place to
find it -- projects fifteen quantities for 2026-27 and fouls is not among them. A
category the league scores and no source forecasts has to be modelled here or guessed at
the table.

THE MODEL IS ONE LINE:  pf/game = shrunk PF/36 * projected MPG / 36.

Fouls are a per-MINUTE trait. PF/36 carries year to year at r = 0.76 while PF/game
carries at 0.67, because the per-game number moves whenever minutes move -- so carrying
PF/game forward smuggles in a stale minutes forecast. Splitting the two lets each come
from whoever knows it best: the rate from the player's own history, the minutes from the
projection source that is already being paid for them. Measured against the following
season (n = 305) that combination lands at RMSE 0.335 / r = 0.859, against 0.447 for a
shrunk per-game carry-forward and 0.598 for guessing the league mean.

That r = 0.859 is better than TOV's own year-over-year carry (0.810), a category with a
real projection source -- so PF being unsourced costs less than it sounds like. And PF is
the category least sensitive to projection error anyway: what decides whether a category
is winnable is the share of player spread that survives weekly noise, and PF ranks second
worst of the eleven at 0.612. Being slightly wrong about someone's fouls barely moves
their value.

THE TABLE IS PRECOMPUTED AND COMMITTED, which is the decision worth knowing about. The
fit needs two full seasons of game logs -- megabytes, gitignored, and only obtainable
over the network. Depending on that on draft night would repeat exactly the mistake the
"ESPN feed is an accelerator, never a dependency" rule exists to prevent. So
`backend/scripts/build_pf_rates.py` does the fitting ahead of time and this module reads
a small JSON file out of the repo. The draft-day path touches no network and no cache.

THE FALLBACK IS FLAGGED, NOT HIDDEN. A player with no usable history falls back to the
mean PF/36 of the positions they are eligible at, and `pf_source` says so all the way
through to the board. That matters most for genuine rookies, where no public source
projects fouls at all, and it matters most of all for a rookie BIG: centres are the
position group fouls actually move (C 3.61 PF/36 against PG 2.73), so a positional guess
for one is a guess on the axis where guessing costs the most. Those rows want a hand
correction through `overrides.py` rather than quiet acceptance.
"""
from __future__ import annotations

import json
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Sequence

from .schema import PlayerProjection

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
PF_RATES_PATH = DATA_DIR / "pf_rates.json"

#: Minutes one per-36 rate is quoted against. Structural, not a knob.
MINUTES_PER_36 = 36.0

#: `pf_source` values, worst last. The board sorts its footer count by this order.
SOURCE_PRIOR = "prior"
SOURCE_MISSING = "none"


class PFRatesUnavailable(RuntimeError):
    """The committed table is missing. Carries the command that rebuilds it."""


class PFRates:
    """The fitted table: a per-player PF/36, plus the positional prior behind it."""

    __slots__ = ("rates", "positional_prior", "league_mean", "seasons", "generated")

    def __init__(self, payload: dict) -> None:
        self.rates: dict[int, tuple[float, str]] = {
            int(pid): (float(entry["pf36"]), str(entry["source"]))
            for pid, entry in payload["rates"].items()
        }
        self.positional_prior: dict[str, float] = {
            pos: float(v) for pos, v in payload["positional_prior"].items()
        }
        self.league_mean: float = float(payload["league_mean_pf36"])
        self.seasons: tuple[str, ...] = tuple(payload.get("seasons", ()))
        self.generated: str = str(payload.get("generated", ""))

    def per_36(self, player: PlayerProjection) -> tuple[float, str]:
        """This player's PF/36 and the rung of the cascade it came from."""
        hit = self.rates.get(player.person_id)
        if hit is not None:
            return hit

        # Average the priors of every position they are eligible at rather than picking
        # one. A PF/C is genuinely somewhere between the two, and choosing the first
        # token would make the guess depend on the order the source happened to print.
        priors = [
            self.positional_prior[pos]
            for pos in player.positions
            if pos in self.positional_prior
        ]
        if not priors:
            return self.league_mean, SOURCE_PRIOR
        return sum(priors) / len(priors), SOURCE_PRIOR


def load_pf_rates(path: Path | None = None) -> PFRates:
    """Read the committed table, cached on its mtime."""
    path = path or PF_RATES_PATH
    if not path.exists():
        raise PFRatesUnavailable(
            f"no PF rate table at {path}. PF is a scored category with no projection "
            f"source, so it is fitted ahead of time and committed. Rebuild it with:\n\n"
            f"    .venv/bin/python backend/scripts/build_pf_rates.py\n"
        )
    return _load_cached(str(path), path.stat().st_mtime_ns)


@lru_cache(maxsize=2)
def _load_cached(path_str: str, _mtime: int) -> PFRates:
    return PFRates(json.loads(Path(path_str).read_text(encoding="utf-8")))


def attach_pf(
    players: Sequence[PlayerProjection], rates: PFRates | None = None
) -> list[PlayerProjection]:
    """Fill `pf` and `pf_source` on every player. Runs BEFORE overrides, so a hand
    correction still gets the last word."""
    rates = rates if rates is not None else load_pf_rates()
    out = []
    for player in players:
        per36, source = rates.per_36(player)
        out.append(replace(
            player,
            pf=per36 * player.mpg / MINUTES_PER_36,
            pf_source=source,
        ))
    return out


def coverage(players: Sequence[PlayerProjection]) -> dict[str, int]:
    """How many players came off each rung. Reported, never asserted on."""
    counts: dict[str, int] = {}
    for player in players:
        counts[player.pf_source] = counts.get(player.pf_source, 0) + 1
    return counts
