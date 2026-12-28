"""Resolve projection-source names to stable player IDs.

The canonical key is the NBA `PERSON_ID`, joined from the source's names. Three things
make that join harder than it looks, and all three were real bugs:

1. ACCENTS. The NBA's static list spells names natively (`Jokić`, `Porziņģis`); English
   fantasy sites almost never do. Dozens of active names carry diacritics and several
   are first-rounders, so an unfolded comparison drops stars off the board entirely.
   Folding must happen on BOTH sides of every comparison.

2. COLLISIONS. The static list spans league history, and stripping generational
   suffixes collides retired players with active ones -- `Tim Hardaway` / `Tim Hardaway
   Jr.`, `Jaren Jackson` / `Jaren Jackson Jr.`. Whoever landed last used to win, which
   is arbitrary: a projection for Jaren Jackson Jr. resolving to a guard who retired in
   2002 then matches nothing in any current-season data. ACTIVE PLAYERS WIN.

3. ROOKIES. An incoming draft class is absent from the static list at every version.
   Dropping a projected top-30 rookie is far worse than carrying them without a league
   id, since the id is only a join key and the one thing it joins to -- the historical
   game log -- has no rows for a rookie anyway. They get a synthetic id derived from
   the NAME, never from row position: the draft log persists ids, so re-saving the
   projections page mid-draft with one extra rookie must not renumber everyone after it.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from zlib import crc32

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
ALIAS_PATH = DATA_DIR / "name_aliases.json"

#: Synthetic ids start above every real NBA person id (real ones are 7 digits).
SYNTHETIC_ID_BASE = 900_000_000
SYNTHETIC_ID_RANGE = 90_000_000

_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
_PUNCT = re.compile(r"[.'’`]")


def fold_accents(text: str) -> str:
    """NFKD-decompose and drop combining marks: `Jokić` -> `Jokic`."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _name_tokens(name: str) -> list[str]:
    text = _PUNCT.sub("", fold_accents(name).lower())
    return text.replace("-", " ").split()


def normalize_name(name: str) -> str:
    """Canonical comparison form, applied to BOTH sides of every name comparison.

    Folds accents, lowercases, drops periods/apostrophes, turns hyphens into spaces,
    strips generational suffixes, and collapses whitespace.
    """
    tokens = _name_tokens(name)
    while len(tokens) > 1 and tokens[-1] in _SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def synthetic_person_id(name: str, *, taken: set[int] | None = None) -> int:
    """Stable id for a player absent from the NBA static list.

    Derived from the NORMALIZED NAME, so it is identical across runs and across
    re-saves of the projections file. Collisions (~0.2%) are probed deterministically
    so the result stays a pure function of the name.
    """
    taken = taken or set()
    base = crc32(normalize_name(name).encode("utf-8")) % SYNTHETIC_ID_RANGE
    for probe in range(1024):
        candidate = SYNTHETIC_ID_BASE + (base + probe) % SYNTHETIC_ID_RANGE
        if candidate not in taken:
            return candidate
    raise RuntimeError(f"could not find a free synthetic id for {name!r}")


class IdentityResolver:
    """Maps source names to NBA person ids, with aliases and synthetic rookie ids."""

    def __init__(self, nba_players: list[dict] | None = None,
                 aliases: dict[str, str] | None = None) -> None:
        self._aliases = {
            normalize_name(k): v for k, v in (aliases or _load_aliases()).items()
        }
        self._by_norm: dict[str, dict] = {}
        #: The same players keyed with the suffix KEPT. See `_lookup`.
        self._by_full: dict[str, dict] = {}
        self._assigned: set[int] = set()
        self.unresolved: list[str] = []

        for player in nba_players if nba_players is not None else _load_nba_players():
            key = normalize_name(player["full_name"])
            existing = self._by_norm.get(key)
            # Active players win every collision; among two actives or two inactives,
            # first-seen wins, which is stable because the static list order is stable.
            if existing is None or (player.get("is_active") and not existing.get("is_active")):
                self._by_norm[key] = player
            full = " ".join(_name_tokens(player["full_name"]))
            existing = self._by_full.get(full)
            if existing is None or (player.get("is_active") and not existing.get("is_active")):
                self._by_full[full] = player

    def _lookup(self, name: str) -> dict | None:
        """The NBA player `name` means, or None.

        An ACTIVE player under the suffix-free name wins, because sources drop suffixes.
        With nobody active, the suffix decides. That is not only about retired players:
        nba_api 1.12 lists Kevin Porter Jr. as inactive in a season he is playing, and
        without this he became the Kevin Porter who retired in 1983, beside a second,
        real copy of himself built from his games.
        """
        name = self._aliases.get(normalize_name(name), name)
        found = self._by_norm.get(normalize_name(name))
        if found is not None and not found.get("is_active"):
            return self._by_full.get(" ".join(_name_tokens(name)), found)
        return found

    def resolve(self, name: str) -> tuple[int, bool]:
        """Return (person_id, is_real). `is_real=False` means a synthetic rookie id."""
        found = self._lookup(name)
        if found is not None:
            pid = int(found["id"])
            self._assigned.add(pid)
            return pid, True

        self.unresolved.append(name)
        pid = synthetic_person_id(name, taken=self._assigned)
        self._assigned.add(pid)
        return pid, False

    def find(self, name: str) -> int | None:
        """The real NBA person id for `name`, or None. NEVER mints a synthetic id.

        `resolve` invents an id for anything it cannot match, which is right for a
        projections row (a rookie must not vanish) and wrong for a roster sync, where an
        invented id is a phantom player that looks like a normal roster entry. The ESPN
        sync uses this instead.
        """
        found = self._lookup(name)
        return int(found["id"]) if found is not None else None

    def suggest_alias(self, name: str, *, active_only: bool = True) -> list[str]:
        """Conservative alias candidates for an unresolved name.

        Suggests ONLY when the surname matches exactly AND the given names are
        prefixes of one another (`Nic`/`Nicolas`, `Alex`/`Alexandre`).

        Plain string similarity is unsafe here and the failure is silent: "Caleb
        Wilson" scores ~0.85 against "Jalen Wilson", a real and different player, and
        accepting that suggestion grafts one player's projections onto another's
        identity -- which then looks like a plausible stat line rather than an error.
        """
        tokens = normalize_name(name).split()
        if len(tokens) < 2:
            return []
        given, surname = tokens[0], tokens[-1]

        out = []
        for key, player in self._by_norm.items():
            if active_only and not player.get("is_active"):
                continue
            other = key.split()
            if len(other) < 2 or other[-1] != surname:
                continue
            a, b = given, other[0]
            if a == b or a.startswith(b) or b.startswith(a):
                out.append(player["full_name"])
        return sorted(out)


def _load_nba_players() -> list[dict]:
    """The bundled NBA static list. No network call -- this ships as JSON in the package."""
    try:
        from nba_api.stats.static import players
    except ImportError:
        raise RuntimeError(
            "nba_api is required for identity resolution. `pip install nba_api`, or "
            "construct IdentityResolver with an explicit nba_players list."
        )
    return players.get_players()


def _load_aliases() -> dict[str, str]:
    """Manual alias table: alternate spelling -> canonical NBA full name."""
    if ALIAS_PATH.exists():
        return json.loads(ALIAS_PATH.read_text(encoding="utf-8"))
    return {}
