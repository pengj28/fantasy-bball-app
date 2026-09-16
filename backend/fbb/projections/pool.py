"""Load the projection pool: parse -> resolve identity -> apply overrides.

Cached on the projections file's mtime and the overrides file's mtime, because this
whole pipeline is draft-state-independent: nothing here changes when a player is
bought, so recomputing it on every purchase would be pure waste.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from .hashtag import parse_projections
from .identity import IdentityResolver
from .overrides import OVERRIDES_PATH, apply_overrides
from .schema import PlayerProjection

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
DEFAULT_PROJECTIONS = DATA_DIR / "hashtag_projections.html"


@dataclass(frozen=True)
class Pool:
    players: tuple[PlayerProjection, ...]

    #: Names that matched no NBA player and were given synthetic ids.
    unresolved: tuple[str, ...]

    source_path: Path

    def __len__(self) -> int:
        return len(self.players)

    def by_id(self) -> dict[int, PlayerProjection]:
        return {p.person_id: p for p in self.players}


def load_pool(path: str | Path | None = None) -> Pool:
    """Load and cache the pool. Pass an explicit path to bypass the default location."""
    resolved = Path(path) if path else _default_path()
    proj_mtime = resolved.stat().st_mtime_ns if resolved.exists() else 0
    ovr_mtime = OVERRIDES_PATH.stat().st_mtime_ns if OVERRIDES_PATH.exists() else 0
    return _load_cached(str(resolved), proj_mtime, ovr_mtime)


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


@lru_cache(maxsize=4)
def _load_cached(path_str: str, _proj_mtime: int, _ovr_mtime: int) -> Pool:
    path = Path(path_str)
    parsed = parse_projections(path)

    resolver = IdentityResolver()
    identified = [
        replace(p, person_id=resolver.resolve(p.name)[0]) for p in parsed
    ]
    # GP shrinkage sits between identity and overrides in the pipeline, but is OFF for
    # this source: Hashtag's GP column is already a forecast, so shrinking it again
    # double-counts the regression and flattens the durability spread we pay for.
    final = apply_overrides(identified)

    return Pool(
        players=tuple(final),
        unresolved=tuple(resolver.unresolved),
        source_path=path,
    )
