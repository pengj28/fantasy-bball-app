"""Draft state, derived by replay, plus the rules a purchase must satisfy.

FULL RE-DERIVATION ON EVERY MUTATION. Section 9.1 is explicit: do not build
incremental-update machinery. A whole draft is `teams * roster_spots` purchases -- 140 at
the live 20x7; folding
that list is free next to the valuation pass that follows it, and incremental updates
are exactly where event-sourced systems grow bugs that only appear after an edit to an
old event.

WHAT IS AND IS NOT ENFORCED, and the line runs between minimums and maximums rather
than around positions as a whole. The hard constraints here are physical facts of the
real auction -- you cannot buy a player someone else already owns, or spend money you do
not have.

POSITION MINIMUMS ARE ADVICE. A roster with no centre yet is mid-draft, not illegal, and
blocking a legal real-world purchase because the model dislikes the shape of the roster
would make the tool unusable at the exact moment it matters. They surface as gaps
through `positions.py` and never as a refusal.

POSITION MAXIMUMS ARE ENFORCED, and they are the opposite kind of rule. A fourth centre
in a `C: 3` league is not a shape a later pick can fix -- it is a roster the league will
not accept, and recording it silently is the tool getting the draft wrong rather than
the user. The all-engine simulation made the case concretely: with the cap advisory,
seats finished with five and six eligible centres and nine of sixteen rosters could not
field a legal five.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from ..settings import get_settings
from .events import DraftLog, Purchase, get_draft_log, replay
from .positions import blocks_addition

#: person_id -> that player's eligible positions. Supplied by callers that hold the
#: player pool, because this module deliberately does not.
PositionsOf = Callable[[int], Sequence[str]]


class DraftError(Exception):
    """A purchase the real auction could not have produced."""


@dataclass(frozen=True)
class TeamState:
    name: str
    purchases: tuple[Purchase, ...]
    roster_spots: int
    budget: int
    min_bid: int

    @property
    def spent(self) -> int:
        return sum(p.price for p in self.purchases)

    @property
    def budget_remaining(self) -> int:
        return self.budget - self.spent

    @property
    def filled(self) -> int:
        return len(self.purchases)

    @property
    def unfilled(self) -> int:
        return self.roster_spots - self.filled

    @property
    def is_full(self) -> bool:
        return self.unfilled <= 0

    @property
    def max_bid(self) -> int:
        """The most this team could spend on ONE more player.

        Every OTHER unfilled slot still has to be filled at the minimum bid, so that
        money is committed. A full roster cannot bid at all.
        """
        if self.is_full:
            return 0
        return self.budget_remaining - self.min_bid * (self.unfilled - 1)

    @property
    def person_ids(self) -> tuple[int, ...]:
        return tuple(p.person_id for p in self.purchases)


@dataclass(frozen=True)
class DraftState:
    """Everything derivable from the log, at one moment."""

    teams: Mapping[str, TeamState]
    purchases: tuple[Purchase, ...]

    #: person_id -> the purchase that owns them. The "already drafted" index.
    owners: Mapping[int, Purchase]

    #: The log version this was derived from. Draft-dependent caches key on it.
    version: int

    @property
    def drafted_ids(self) -> frozenset[int]:
        return frozenset(self.owners)

    @property
    def total_spent(self) -> int:
        return sum(t.spent for t in self.teams.values())

    @property
    def total_budget_remaining(self) -> int:
        return sum(t.budget_remaining for t in self.teams.values())

    @property
    def unfilled_slots(self) -> int:
        return sum(t.unfilled for t in self.teams.values())

    @property
    def is_complete(self) -> bool:
        return self.unfilled_slots == 0

    def team(self, name: str) -> TeamState:
        try:
            return self.teams[name]
        except KeyError:
            raise DraftError(f"unknown team {name!r}") from None

    def my_team(self) -> TeamState:
        return self.team(get_settings().my_team)

    def fill_fraction(self) -> float:
        """League-wide roster fill, 0 to 1. The punt ensemble anneals on this."""
        total = sum(t.roster_spots for t in self.teams.values())
        return (total - self.unfilled_slots) / total if total else 0.0


def derive(purchases: Sequence[Purchase], version: int = 0) -> DraftState:
    """Fold purchases into per-team state. Reads league config at call time."""
    settings = get_settings()
    by_team: dict[str, list[Purchase]] = {name: [] for name in settings.team_names}
    owners: dict[int, Purchase] = {}

    for purchase in purchases:
        if purchase.team not in by_team:
            # Reachable by renaming a team in settings while a draft is live. Better to
            # say so than to silently drop somebody's roster.
            raise DraftError(
                f"purchase {purchase.event_id} belongs to unknown team "
                f"{purchase.team!r}; known teams: {sorted(by_team)}"
            )
        by_team[purchase.team].append(purchase)
        owners[purchase.person_id] = purchase

    teams = {
        name: TeamState(
            name=name,
            purchases=tuple(items),
            roster_spots=settings.roster_spots,
            budget=settings.budget,
            min_bid=settings.min_bid,
        )
        for name, items in by_team.items()
    }
    return DraftState(
        teams=teams,
        purchases=tuple(purchases),
        owners=owners,
        version=version,
    )


def validate_purchase(
    state: DraftState,
    person_id: int,
    team: str,
    price: int,
    *,
    positions_of: PositionsOf | None = None,
) -> None:
    """The five hard constraints of section 9.1, plus position MAXIMUMS when known.

    Section 9.1 kept position rules out of validation on the grounds that they are
    advice. That reading is right for the MINIMUMS -- a roster with no centre yet is
    mid-draft, not illegal -- and wrong for the MAXIMUMS, which are the opposite kind of
    rule: a fourth centre under a `C: 3` league cannot be unwound by a later pick, and
    recording one produces a roster the league would refuse. So the minimums stay
    advisory (`coverage`, the uncovered lights, `slot_guidance`) and the maximums are
    enforced here.

    `positions_of` maps a person_id to their eligible positions, and the rule is only
    checked when a caller supplies it. That is a real hole and it is deliberate: this
    module knows about events and budgets and nothing about the player pool, so the two
    callers that HAVE the pool -- the API and the auction -- pass the resolver, and a
    test or a tool that does not have one keeps working. The hole is visible rather than
    hidden behind an import that would make `state.py` depend on the data layer.
    """
    settings = get_settings()

    if team not in state.teams:
        raise DraftError(
            f"unknown team {team!r}; known teams: {sorted(state.teams)}"
        )
    if price < settings.min_bid:
        raise DraftError(
            f"price ${price} is below the ${settings.min_bid} minimum bid"
        )
    owner = state.owners.get(person_id)
    if owner is not None:
        raise DraftError(
            f"player {person_id} was already bought by {owner.team} for ${owner.price}"
        )

    roster = state.teams[team]
    if roster.is_full:
        raise DraftError(
            f"{team} already has all {roster.roster_spots} roster spots filled"
        )
    if price > roster.max_bid:
        raise DraftError(
            f"{team} cannot bid ${price}: ${roster.budget_remaining} left with "
            f"{roster.unfilled} spots to fill, so the most they can spend on one "
            f"player is ${roster.max_bid}"
        )

    if positions_of is not None:
        broken = blocks_addition(
            [positions_of(p.person_id) for p in roster.purchases],
            positions_of(person_id),
        )
        if broken:
            maximums = settings.position_maximums
            detail = ", ".join(f"{p} (max {maximums[p]})" for p in broken)
            raise DraftError(
                f"{team} is already at the roster limit for {detail}; "
                f"this player is eligible there, so the pick would leave a roster "
                f"the league does not allow"
            )


def check_state(state: DraftState) -> None:
    """Assert the whole state is legal. Used after an edit, where a single changed
    price can push a team over budget in a way an incremental check would not see."""
    settings = get_settings()
    for roster in state.teams.values():
        if roster.filled > roster.roster_spots:
            raise DraftError(
                f"{roster.name} has {roster.filled} players, more than the "
                f"{roster.roster_spots} roster spots available"
            )
        committed = roster.spent + settings.min_bid * roster.unfilled
        if committed > roster.budget:
            raise DraftError(
                f"{roster.name} has spent ${roster.spent} and still needs "
                f"{roster.unfilled} players at the ${settings.min_bid} minimum, "
                f"which exceeds the ${roster.budget} budget"
            )
        for purchase in roster.purchases:
            if purchase.price < settings.min_bid:
                raise DraftError(
                    f"purchase {purchase.event_id} is ${purchase.price}, below the "
                    f"${settings.min_bid} minimum bid"
                )

    seen: dict[int, Purchase] = {}
    for purchase in state.purchases:
        if purchase.person_id in seen:
            raise DraftError(
                f"player {purchase.person_id} is owned twice: by "
                f"{seen[purchase.person_id].team} and by {purchase.team}"
            )
        seen[purchase.person_id] = purchase


class Draft:
    """The facade: validate, then append, then re-derive.

    Holds no derived state of its own. `state()` folds the log every time it is called,
    which is the point -- there is exactly one place draft state can come from, so it
    cannot go stale or disagree with the file.
    """

    def __init__(self, log: DraftLog | None = None):
        self._log = log if log is not None else get_draft_log()

    @property
    def log(self) -> DraftLog:
        return self._log

    def state(self) -> DraftState:
        return derive(self._log.purchases(), version=self._log.version)

    def record(self, person_id: int, team: str, price: int,
               *, positions_of: PositionsOf | None = None) -> DraftState:
        validate_purchase(self.state(), person_id, team, price,
                          positions_of=positions_of)
        self._log.record(person_id, team, price)
        return self.state()

    def edit(self, event_id: int, *, person_id: int | None = None,
             team: str | None = None, price: int | None = None) -> DraftState:
        """Amend any past purchase, then check the WHOLE resulting state.

        An edit is not an incremental change -- raising a price three picks back can
        break a budget that was fine at the time and fine now only by accident. So the
        candidate state is derived and checked in full before the event is kept.
        """
        candidate = self._candidate_events(
            event_id, person_id=person_id, team=team, price=price
        )
        check_state(derive(replay(candidate)))
        self._log.edit(event_id, person_id=person_id, team=team, price=price)
        return self.state()

    def rename_team(self, old: str, new: str) -> DraftState:
        """Rename a team AND move its picks with it, as one operation.

        THE LOG STORES TEAM NAMES, NOT TEAM IDS, so renaming a team in settings alone
        orphans every purchase it already owns: `derive` raises "purchase belongs to
        unknown team" and the whole screen goes blank mid-draft. That failure is one
        `update_settings(team_names=...)` call away and is the reason renaming has an
        operation of its own rather than being a field in the settings modal.

        Names were the right choice for the log -- a draft log you can read and correct
        by hand is worth more than one with surrogate keys in it -- so the cost is paid
        here, once, in the one place that changes a name.

        THE WINDOW, STATED RATHER THAN HIDDEN. Settings and the log are two files and
        this is not a transaction. Settings are updated first, then each affected
        purchase is edited to the new name; if an edit throws, both are rolled back. A
        crash between the two leaves purchases naming a team the settings no longer
        list, which `derive` reports in its own sentence -- and which the next rename,
        or a hand edit of a readable log, can fix.
        """
        settings = get_settings()
        new = (new or "").strip()
        if not new:
            raise DraftError("a team needs a name")
        if old not in settings.team_names:
            raise DraftError(
                f"unknown team {old!r}; known teams: {list(settings.team_names)}"
            )
        if new == old:
            return self.state()
        if new in settings.team_names:
            raise DraftError(f"{new!r} is already the name of another team")

        # Captured BEFORE the settings change: afterwards `self.state()` cannot be
        # derived at all, because these very purchases name a team that no longer
        # exists.
        affected = [p.event_id for p in self._log.purchases() if p.team == old]

        from ..settings import update_settings
        changes: dict = {
            "team_names": tuple(n if n != old else new for n in settings.team_names)
        }
        if settings.my_team == old:
            changes["my_team"] = new
        update_settings(**changes)

        done: list[int] = []
        try:
            for event_id in affected:
                self._log.edit(event_id, team=new)
                done.append(event_id)
            return self.state()
        except Exception:
            for event_id in done:
                self._log.edit(event_id, team=old)
            update_settings(
                team_names=settings.team_names, my_team=settings.my_team
            )
            raise

    def delete(self, event_id: int) -> DraftState:
        """Removing a purchase only frees resources, so it needs no legality check."""
        self._log.delete(event_id)
        return self.state()

    def undo(self) -> DraftState:
        self._log.undo()
        return self.state()

    def preview(self, person_id: int, team: str, price: int,
                *, positions_of: PositionsOf | None = None) -> DraftState:
        """What-if: the state as it WOULD be, without touching the log (section 9.3).

        Because every downstream consumer reads a DraftState, overlaying one here makes
        the whole view answer "what would everything look like after this purchase" with
        no preview-specific code path anywhere else.
        """
        current = self.state()
        validate_purchase(current, person_id, team, price,
                          positions_of=positions_of)
        overlaid = (*current.purchases, Purchase(
            event_id=self._log.next_event_id(),
            person_id=person_id, team=team, price=price,
        ))
        return derive(overlaid, version=current.version)

    def _candidate_events(self, event_id: int, **changes):
        from .events import EDIT, DraftEvent
        live = {p.event_id for p in self._log.purchases()}
        if event_id not in live:
            from .events import DraftLogError
            raise DraftLogError(f"no live purchase with event_id {event_id}")
        return (*self._log.events, DraftEvent(kind=EDIT, event_id=event_id, **changes))
