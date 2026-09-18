"""Manual per-player projection overrides.

Applied LAST -- after any multi-source blend and after GP shrinkage. An explicit
override is the operator's final word and must not be shrunk back toward a mean or
diluted by a blend weight.

UNKNOWN FIELD NAMES RAISE. They are never ignored. A typo'd field that silently does
nothing is the worst possible failure mode here: the operator believes they corrected a
projection, the board shows the uncorrected number, and nothing anywhere says so.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from .schema import PlayerProjection

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
OVERRIDES_PATH = DATA_DIR / "overrides.json"

#: Fields an override may set. Excludes person_id (the join key) and the derived
#: percentage properties, which are computed from makes/attempts and never stored.
#: `pf` is here for a specific reason: it is the one category with no projection source,
#: so for a genuine rookie the model can only offer a positional average. Overriding it
#: is the intended fix, and doing so re-tags `pf_source` so the board stops flagging the
#: row as a guess. `fgmi` is deliberately ABSENT -- it is `fga - fgm`, so correcting it
#: means correcting one of those.
OVERRIDABLE_FIELDS = frozenset({
    "name", "positions", "gp", "mpg", "fgm", "fga", "ftm", "fta",
    "fg3m", "pts", "reb", "ast", "stl", "blk", "tov", "pf", "team",
})


class OverrideError(Exception):
    pass


def load_overrides(path: Path | None = None) -> dict[int, dict]:
    """Load overrides keyed by person_id. JSON object keys are strings, so coerce."""
    path = path or OVERRIDES_PATH
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: dict[int, dict] = {}
    for key, fields in raw.items():
        try:
            pid = int(key)
        except (TypeError, ValueError):
            raise OverrideError(f"override key {key!r} is not a person_id")
        _check_fields(pid, fields)
        out[pid] = dict(fields)
    return out


def _check_fields(pid: int, fields: dict) -> None:
    """Reject anything not in `OVERRIDABLE_FIELDS`, by name.

    Lives in its own function because there are TWO ways in -- the file, and a dict passed
    straight to `apply_overrides` -- and only the file path used to check. The direct path
    fell through to `dataclasses.replace`, which raises a bare TypeError naming neither
    the player nor the valid fields. Worse, it was silent about the one case this list
    exists to catch: `fgmi` is derived from `fga - fgm` and must be corrected through one
    of those, which is a sentence the TypeError cannot say.
    """
    unknown = set(fields) - OVERRIDABLE_FIELDS
    if unknown:
        hint = ""
        if "fgmi" in unknown:
            hint = (" `fgmi` is derived as `fga - fgm` and is never stored; "
                    "override `fga` or `fgm` instead.")
        raise OverrideError(
            f"override for person_id {pid} sets unknown field(s) {sorted(unknown)}; "
            f"valid fields: {sorted(OVERRIDABLE_FIELDS)}.{hint}"
        )


def apply_overrides(
    players: list[PlayerProjection], overrides: dict[int, dict] | None = None
) -> list[PlayerProjection]:
    """Return a new list with overrides applied. Raises on an override for an
    unknown player, which almost always means a stale person_id in the file."""
    overrides = load_overrides() if overrides is None else overrides
    if not overrides:
        return players
    for pid, fields in overrides.items():
        _check_fields(pid, fields)

    by_id = {p.person_id: p for p in players}
    missing = set(overrides) - set(by_id)
    if missing:
        raise OverrideError(
            f"override(s) reference person_id(s) not in the pool: {sorted(missing)}. "
            f"The projections file may have changed; re-check these ids."
        )

    out = []
    for player in players:
        fields = overrides.get(player.person_id)
        if not fields:
            out.append(player)
            continue
        coerced = dict(fields)
        if "positions" in coerced:
            coerced["positions"] = tuple(str(p).upper() for p in coerced["positions"])
        if "gp" in coerced:
            coerced["gp"] = int(coerced["gp"])
        if "pf" in coerced:
            coerced["pf_source"] = "override"
        out.append(replace(player, **coerced))
    return out
