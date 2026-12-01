"""Load the projection pool: parse -> resolve identity -> attach PF -> live update ->
apply overrides.

Cached on the mtime of every file that feeds it -- projections, overrides, the fitted PF
rate table, and in the season helper this season's game logs -- because this whole
pipeline is draft-state-independent: nothing here changes when a player is bought, so
recomputing it on every purchase would be pure waste. Every input has to be in the key or
an edit to one of them goes unnoticed until the next restart.

THE LIVE UPDATE RUNS IN THE SEASON HELPER ONLY (`live.py`): the saved projections,
updated with every game played so far. The draft helper and every offline script see the
projections exactly as saved. A refetched log file has a new mtime, so the next request
after the season helper's daily refresh builds a new pool, and with it a new board.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
from pathlib import Path

from ..settings import get_settings
from . import live as live_module
from .hashtag import parse_projections, updated_on
from .identity import IdentityResolver
from .overrides import OVERRIDES_PATH, apply_overrides
from .pf import PF_RATES_PATH, PFRatesUnavailable, attach_pf
from .schema import PlayerProjection

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
DEFAULT_PROJECTIONS = DATA_DIR / "hashtag_projections.html"


@dataclass(frozen=True, eq=False)
class Pool:
    """`eq=False`, so a pool hashes by IDENTITY, like `StaticBoard`. `load_pool` returns
    the same instance for the same inputs, so the board can key its cache on the pool
    itself -- and so pick up every input the pool is keyed on, not just the page."""

    players: tuple[PlayerProjection, ...]

    #: Names that matched no NBA player and were given synthetic ids.
    unresolved: tuple[str, ...]

    source_path: Path

    def __len__(self) -> int:
        return len(self.players)

    def by_id(self) -> dict[int, PlayerProjection]:
        return {p.person_id: p for p in self.players}


def load_pool(
    path: str | Path | None = None, *, live: bool = True, before: date | None = None,
) -> Pool:
    """Load and cache the pool. Pass an explicit path to bypass the default location.

    `live=False` is the projections exactly as saved even in the season helper -- the
    preseason baseline the Player Stats tab compares the live line against. `before`
    folds in only games played before that day (`live.load_rows`)."""
    resolved = Path(path) if path else _default_path()
    proj_mtime = resolved.stat().st_mtime_ns if resolved.exists() else 0
    ovr_mtime = OVERRIDES_PATH.stat().st_mtime_ns if OVERRIDES_PATH.exists() else 0
    pf_mtime = PF_RATES_PATH.stat().st_mtime_ns if PF_RATES_PATH.exists() else 0
    # Whether PF is SCORED is the one settings bit this pipeline depends on, and it is in
    # the key rather than read inside: it decides whether a missing rate table is fatal,
    # so a pool cached while PF was unscored must not be served after PF is switched back
    # on. That is the same class of bug the call-time settings rule exists to prevent --
    # here the cache, not an import, is what would freeze the stale answer.
    # The live layer is in the key as the game-log file, the record of today's logged
    # finals, the cutoff day that decides which of the logs' rows are finished, and the
    # NBA's listed positions (which name the slots an unlisted player fills) and rosters
    # (which put everyone on his team today) -- or None when it is off: in the draft
    # helper, in scripts, or before the first fetch.
    logs = live_module.logs_path() if live and live_module.live_enabled() else None
    live_key = None
    if logs and logs.exists():
        from ..espn.matchups import cutoff

        finals = live_module.finals_path()
        positions = live_module.positions_path()
        rosters = live_module.rosters_path()
        live_key = (
            str(logs), logs.stat().st_mtime_ns,
            finals.stat().st_mtime_ns if finals.exists() else 0, cutoff().isoformat(),
            before.isoformat() if before else None,
            positions.stat().st_mtime_ns if positions.exists() else 0,
            rosters.stat().st_mtime_ns if rosters.exists() else 0,
        )
    return _load_cached(
        str(resolved), proj_mtime, ovr_mtime, pf_mtime, "pf" in get_settings().categories,
        live_key,
    )


def _default_path() -> Path:
    env = os.environ.get("PROJECTIONS_PATH")
    if env:
        return Path(env)
    if DEFAULT_PROJECTIONS.exists():
        return DEFAULT_PROJECTIONS
    # Fall back to any saved Hashtag page sitting in the project root.
    root = Path(__file__).resolve().parent.parent.parent.parent
    for candidate in sorted(root.glob("*Hashtag*.html")):
        return candidate
    return DEFAULT_PROJECTIONS


def identified_players(
    path: str | Path | None = None,
) -> tuple[list[PlayerProjection], tuple[str, ...]]:
    """Parse and resolve identity, and stop there -- no PF, no overrides.

    This exists to break a bootstrap cycle rather than for tidiness. `build_pf_rates.py`
    needs person ids and position eligibility to fit the positional prior, but the full
    pool cannot load until the table it is fitting already exists. The prefix of the
    pipeline that does not depend on PF is therefore a named step both callers share,
    which is better than the script keeping its own copy of the parse that could drift.
    """
    resolved = Path(path) if path else _default_path()
    parsed = parse_projections(resolved)
    resolver = IdentityResolver()
    identified = [replace(p, person_id=resolver.resolve(p.name)[0]) for p in parsed]
    return identified, tuple(resolver.unresolved)


@lru_cache(maxsize=4)
def _load_cached(
    path_str: str, _proj_mtime: int, _ovr_mtime: int, _pf_mtime: int, pf_scored: bool,
    live_key: tuple | None = None,
) -> Pool:
    path = Path(path_str)
    identified, unresolved = identified_players(path)

    # PF is modelled rather than sourced, and it has to happen AFTER identity resolution
    # because the fitted rate table is keyed on person_id -- the whole point of that key.
    # It happens BEFORE overrides for the usual reason: an override is the operator's
    # final word, including on a foul rate the model guessed at.
    #
    # A MISSING RATE TABLE IS FATAL ONLY IF FOULS ARE SCORED. The league dropped PF on
    # 2026-09-22, so on the current config this whole step is a courtesy: it fills a
    # column the board can show and an override can correct, and nothing prices off it.
    # Refusing to boot over an absent table for an unscored category would be the exact
    # failure the "never depend on an optional input" rule exists to prevent -- and the
    # table needs two seasons of gitignored logs plus a network call to rebuild, which is
    # not a thing to discover at the draft table. If PF IS scored, it stays fatal, because
    # then a silently zero-foul board is a real mispricing.
    try:
        fouled = attach_pf(identified)
    except PFRatesUnavailable:
        if pf_scored:
            raise
        fouled = identified
    # GP shrinkage sits between identity and overrides in the pipeline, but is OFF for
    # this source: Hashtag's GP column is already a forecast, so shrinking it again
    # double-counts the regression and flattens the durability spread we pay for.
    #
    # The live update comes AFTER PF, so the modelled foul rate is the prior that real
    # fouls update, and BEFORE overrides, which stay the operator's final word.
    #
    # ONLY GAMES THE PROJECTIONS CANNOT ALREADY KNOW. A page saved mid-season (an injury
    # re-save, say) has this season's games in it, and folding them in again would count
    # each one twice: as the evidence behind Hashtag's new line and again as an update
    # to it. So games before the page's own "Updated:" date are left out. A preseason
    # page predates every game and loses none. Hashtag's in-season error is smaller than
    # the preseason Omega, so after a re-save the update leans on new games a little more
    # than it should -- far smaller than counting the season twice.
    #
    # A PLAYER THE PAGE DOES NOT LIST IS ADDED from his games (`live.unprojected_players`),
    # after the listed ones so their order is the page's. With EVERY game: the page cannot
    # know anything about a man it does not list, so its date excludes nothing of his.
    #
    # LAST, EVERYONE GOES ON THE TEAM THE NBA LISTS HIM ON TODAY (`live.current_teams`):
    # a signing, trade or release the day it happens, not once he plays for someone new.
    if live_key is not None:
        before = date.fromisoformat(live_key[4]) if live_key[4] else None
        rows = live_module.load_rows(before=before, since=updated_on(path))
        if rows is not None:
            fouled = live_module.apply_live(fouled, rows)
            every = live_module.load_rows(before=before)
            fouled = [*fouled, *live_module.unprojected_players(fouled, every)]
            fouled = live_module.current_teams(fouled, every)
    final = apply_overrides(fouled)

    return Pool(
        players=tuple(final),
        unresolved=unresolved,
        source_path=path,
    )
