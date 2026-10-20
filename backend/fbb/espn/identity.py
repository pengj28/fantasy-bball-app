"""ESPN player -> our person id, and the two ways that join can lie (section 4).

The log keys on NBA person ids, resolved from Hashtag's spelling. ESPN has its own ids and
its own spelling. Every ESPN roster entry gets exactly one of four readings, tried in
this order:

  manual   -- a human already decided, and `EspnConfig.player_map` remembers it.
  pool     -- the name matches exactly one projected player, after the same folding the
              projections use (accents, suffixes, punctuation).
  nba      -- the name resolves to a REAL NBA person id that is in the projections, which
              catches the spellings the name match misses ('Herb' / 'Herbert') through
              nba_api's static list and `name_aliases.json`.
  offpool  -- nobody in the projections, and nobody who could plausibly be him. He is
              rostered under his real NBA id (or, failing that, an id derived from his
              ESPN id) and modelled as a waiver-wire stand-in until a projections refresh
              includes him -- reported, never silently imputed (section 4.2).

And one that blocks the sync:

  ambiguous -- not matched, but the projections hold someone with the same surname. That
              is either a spelling the join missed or a genuinely different player, and
              the two look identical from here: "Caleb Wilson" against "Jalen Wilson".
              Guessing wrong grafts one player's projection onto another's roster slot and
              produces a plausible number, so a human picks once and it is remembered.

A REAL NBA ID NARROWS THE DOUBT. When ESPN's spelling resolves to a real NBA person id that
is not in the projections, every same-surname projected player who also has a real id is
provably someone else -- one person, one id. The only ones he could still be are projected
players carrying a SYNTHETIC id, i.e. a Hashtag spelling nba_api did not know. Measured on
a real 2019 ESPN league against the 2026-27 projections, this took the blocked names from
29 to 4 -- all four of them 2026 rookies with synthetic ids -- without letting a single unresolvable spelling through.

WHY SURNAME AND NOT A PREFIX RULE. `IdentityResolver.suggest_alias` only offers a
candidate when the given names are prefixes of each other, which is right for SUGGESTING
and wrong for deciding a player is off-pool: "Moe" / "Moritz" Wagner is not a prefix pair,
so the prefix rule would wave him through as a stranger and impute his slot. Any surname
collision stops the sync instead. That costs one click for each genuinely new player who
shares a surname with a projected one -- a handful a season.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from ..projections.identity import SYNTHETIC_ID_BASE, normalize_name

#: Ids for an off-pool player with no NBA person id either -- a two-way contract signed
#: this week, say. Real NBA ids are seven digits, Hashtag's synthetic rookie ids start at
#: 900,000,000, and ESPN ids are under ten million, so this range collides with neither.
ESPN_ID_BASE = 800_000_000

MANUAL, POOL, NBA, OFFPOOL, AMBIGUOUS = "manual", "pool", "nba", "offpool", "ambiguous"


@dataclass(frozen=True)
class Match:
    espn_id: int
    name: str
    kind: str
    person_id: int | None
    #: For `ambiguous`: the projected players he might be, as (person_id, name).
    candidates: tuple[tuple[int, str], ...] = ()

    @property
    def projected(self) -> bool:
        return self.kind in (MANUAL, POOL, NBA) and self.person_id is not None


class PlayerMatcher:
    """Matches against the projections pool's EXISTING ids only (section 4.1)."""

    def __init__(
        self,
        pool: Sequence[tuple[int, str]],
        manual: Mapping[int, int | None] | None = None,
        nba_lookup: Callable[[str], int | None] | None = None,
    ) -> None:
        self._pool_ids = {pid for pid, _ in pool}
        self._names = dict(pool)
        self._by_name: dict[str, list[int]] = {}
        self._by_surname: dict[str, list[int]] = {}
        for pid, name in pool:
            key = normalize_name(name)
            self._by_name.setdefault(key, []).append(pid)
            tokens = key.split()
            if tokens:
                self._by_surname.setdefault(tokens[-1], []).append(pid)
        self._manual = dict(manual or {})
        self._nba = nba_lookup or (lambda name: None)

    def match(self, espn_id: int, name: str) -> Match:
        if espn_id in self._manual:
            decided = self._manual[espn_id]
            if decided is None:
                return Match(espn_id, name, OFFPOOL, self._offpool_id(espn_id, name))
            # A decision naming a player a later projections file dropped falls through to
            # an ordinary off-pool reading rather than pointing at a ghost.
            if decided in self._pool_ids:
                return Match(espn_id, name, MANUAL, decided)

        key = normalize_name(name)
        exact = self._by_name.get(key, [])
        if len(exact) == 1:
            return Match(espn_id, name, POOL, exact[0])
        if len(exact) > 1:
            return self._ambiguous(espn_id, name, exact)

        real = self._nba(name)
        if real is not None and real in self._pool_ids:
            return Match(espn_id, name, NBA, real)

        tokens = key.split()
        same_surname = self._by_surname.get(tokens[-1], []) if tokens else []
        if real is not None:
            same_surname = [pid for pid in same_surname if pid >= SYNTHETIC_ID_BASE]
        if same_surname:
            return self._ambiguous(espn_id, name, same_surname)

        return Match(espn_id, name, OFFPOOL, self._offpool_id(espn_id, name, real))

    def _ambiguous(self, espn_id: int, name: str, pids: Sequence[int]) -> Match:
        return Match(espn_id, name, AMBIGUOUS, None, tuple(
            sorted(((pid, self._names[pid]) for pid in pids), key=lambda c: c[1])
        ))

    def _offpool_id(self, espn_id: int, name: str, real: int | None = None) -> int:
        """His real NBA id when he has one, so a later projections file that includes him
        under that same id makes the next sync a no-op rather than a swap."""
        if real is None:
            real = self._nba(name)
        return real if real is not None else ESPN_ID_BASE + int(espn_id)


def nba_lookup() -> Callable[[str], int | None]:
    """`IdentityResolver.find` over nba_api's bundled static list, built once."""
    global _resolver
    if _resolver is None:
        from ..projections.identity import IdentityResolver
        _resolver = IdentityResolver()
    return _resolver.find


_resolver = None
