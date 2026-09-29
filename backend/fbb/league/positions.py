"""Position coverage, as a matching problem rather than a count.

NOTHING HERE REFUSES ANYTHING. Every function in this module is advice. The position
MAXIMUMS that used to be enforced -- a `C: 3` cap that blocked a purchase outright -- were
removed once the draft concluded and the tool became a season-long H2H model: they were a
GUESS-tier anti-hoarding guard this project invented, never a league rule, and they were
strictly stricter than legality (a roster of C, C, PF/C, PF/C, PG, SG, SF matches all five
minimums, is perfectly legal, and that cap refused it). What is left is the real league
rule -- one eligible body at each main position -- and it is surfaced, never imposed.

COVERAGE IS BIPARTITE MATCHING, NOT COUNTING (section 10). "At least one of each main
position" is true if and only if a valid assignment of DISTINCT roster players to the
five position slots exists. The naive check -- "does at least one eligible player exist
for each position?" -- over-credits a roster, because a dual-eligible swingman can only
fill one slot. A roster of five PG/SG players passes the naive check at both guard spots
and still cannot field a centre.

The problem is tiny (5 slots x <=9 players), so this uses Kuhn's algorithm and gets an
EXACT verdict rather than an approximation. The same matching, run partially, answers
"which positions do I still need" -- the unmatched slots are exactly the gaps.

Two different jobs, two different tools, and section 10 is explicit about the split:
use the exact matching wherever a verdict is shown (coverage lights, roster advice), and
the cheap sequential heuristic at the bottom of this file inside imputation search, where
running an exact match per candidate per slot is needless overhead for an exercise that
converges to a covered roster in practice.

COVERAGE IS COMPUTED OVER ACTIVE PLAYERS ONLY. A player on IR cannot fill a slot, so
callers pass `TeamState.active` rather than `TeamState.purchases`; this module takes the
roster it is given and does not know the difference.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from ..settings import MAIN_POSITIONS, get_settings

#: Coarse position letters some legacy sources emit instead of real PG/SG/SF/PF/C
#: tokens. A pure letter is eligible at both its main positions; a swing combo at the
#: two positions it bridges. Hashtag's ESPN view gives real tokens, which is what makes
#: the rest of this module work -- this table exists only so a legacy source can be
#: dropped in behind the same interface.
LEGACY_POSITION_MAP: Mapping[str, tuple[str, ...]] = {
    "G": ("PG", "SG"),
    "F": ("SF", "PF"),
    "GF": ("SG", "SF"),
    "FG": ("SG", "SF"),
    "FC": ("PF", "C"),
    "CF": ("PF", "C"),
}


def expand_positions(tokens: Sequence[str]) -> tuple[str, ...]:
    """Normalise position tokens to main positions, expanding legacy letters.

    Real tokens pass through untouched. Order follows MAIN_POSITIONS so two rosters
    built from differently-ordered sources compare equal.
    """
    out: set[str] = set()
    for raw in tokens:
        token = raw.strip().upper()
        if token in MAIN_POSITIONS:
            out.add(token)
        elif token in LEGACY_POSITION_MAP:
            out.update(LEGACY_POSITION_MAP[token])
    return tuple(p for p in MAIN_POSITIONS if p in out)


@dataclass(frozen=True)
class Coverage:
    """An exact verdict on a roster's position legality."""

    #: Required slots, expanded by the configured minimums. Two required centres
    #: produce two "C" entries, because they need two distinct players.
    slots: tuple[str, ...]

    #: slot index -> roster index. Only covered slots appear.
    assignment: Mapping[int, int]

    #: Slots no player was assigned to. The COUNT here is invariant across maximum
    #: matchings; the specific identities are one valid answer among possibly several
    #: (a lone PG/SG player leaves either PG or SG open, and both readings are true).
    uncovered: tuple[str, ...]

    #: Every position minimum met.
    satisfied: bool

    @property
    def legal(self) -> bool:
        """The same claim as `satisfied`, kept as its own name for the payload.

        It used to be a STRICTER claim -- minimums met AND under the centre cap -- and the
        cap is gone, so the two now coincide. The name survives because "legal" is what the
        snapshot field and `sim/scorer.py` are asking about, and renaming a column to say
        `satisfied` would not make either read better.
        """
        return self.satisfied


def coverage(roster: Sequence[Sequence[str]]) -> Coverage:
    """Exact position coverage for a roster, given as each player's eligible positions."""
    minimums = get_settings().position_minimums

    slots: list[str] = []
    for pos in MAIN_POSITIONS:
        slots.extend([pos] * int(minimums.get(pos, 0)))

    eligible = [expand_positions(p) for p in roster]
    # Adjacency: which roster players can fill each slot.
    adjacency = [
        [i for i, positions in enumerate(eligible) if slots[s] in positions]
        for s in range(len(slots))
    ]

    matched_player: dict[int, int] = {}   # roster index -> slot index
    for slot in range(len(slots)):
        _augment(slot, adjacency, matched_player, set())

    assignment = {slot: player for player, slot in matched_player.items()}
    uncovered = tuple(slots[s] for s in range(len(slots)) if s not in assignment)

    return Coverage(
        slots=tuple(slots),
        assignment=assignment,
        uncovered=uncovered,
        satisfied=not uncovered,
    )


def _augment(
    slot: int,
    adjacency: Sequence[Sequence[int]],
    matched_player: dict[int, int],
    visited: set[int],
) -> bool:
    """One step of Kuhn's algorithm: find an augmenting path for `slot`.

    Either an unused player can take the slot, or a player already assigned elsewhere
    can be bumped along to a different slot, freeing themselves for this one. Recursion
    depth is bounded by the roster size, so no iterative rewrite is warranted.
    """
    for player in adjacency[slot]:
        if player in visited:
            continue
        visited.add(player)
        if player not in matched_player or _augment(
            matched_player[player], adjacency, matched_player, visited
        ):
            matched_player[player] = slot
            return True
    return False


def improves_coverage(
    roster: Sequence[Sequence[str]], candidate: Sequence[str]
) -> bool:
    """Would adding this player fill a slot the roster cannot currently fill?

    Exact, and not the same question as "is the candidate eligible at an uncovered
    position" -- adding a player can free up an existing one by taking over their slot.
    """
    before = len(coverage(roster).assignment)
    after = len(coverage([*roster, tuple(candidate)]).assignment)
    return after > before


@dataclass(frozen=True)
class SlotGuidance:
    """Cheap steering for imputation and end-state fills (section 10).

    Deliberately NOT an exact legality check. A stand-in exercise does not need to be
    legal at every intermediate step -- it needs to converge to a legal roster without
    running a bipartite match per candidate per slot.
    """

    #: If non-empty, the next pick should be eligible at one of these. Set only when
    #: there are no longer enough slots left to cover the gaps casually.
    require: tuple[str, ...]

    def accepts(self, positions: Sequence[str]) -> bool:
        if not self.require:
            return True
        return bool(set(expand_positions(positions)) & set(self.require))


def slot_guidance(
    roster: Sequence[Sequence[str]], remaining_slots: int
) -> SlotGuidance:
    """The sequential heuristic: force the issue only when the roster is running out.

    While there is slack, picks are unconstrained and the roster fills naturally. Once
    remaining slots have dropped to the number of uncovered positions, every remaining
    pick must close a gap or the roster cannot become legal.

    Callers must fall back to an unconstrained search if nothing acceptable is left --
    a thin late pool genuinely may not contain an eligible option, and refusing to impute
    anything at all is worse than imputing an awkward stand-in.

    THERE IS NOTHING TO EXCLUDE ANY MORE. This used to also push centres away once the
    `C` maximum was reached, and carried a tie-break rule for the case where the two
    halves contradicted each other -- a required centre against a centre cap, which
    rejected every candidate and imputed nobody at all. Removing the maximums removed
    both the exclusion and that contradiction.
    """
    state = coverage(roster)

    require: tuple[str, ...] = ()
    if state.uncovered and remaining_slots <= len(state.uncovered):
        require = tuple(dict.fromkeys(state.uncovered))

    return SlotGuidance(require=require)
