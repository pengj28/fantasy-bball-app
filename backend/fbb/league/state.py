"""Draft state, derived by replay, plus the rules a purchase must satisfy.

FULL RE-DERIVATION ON EVERY MUTATION. Section 9.1 is explicit: do not build
incremental-update machinery. A whole draft is `teams * roster_spots` purchases -- 140 at
the live 20x7; folding
that list is free next to the valuation pass that follows it, and incremental updates
are exactly where event-sourced systems grow bugs that only appear after an edit to an
old event.

WHAT IS ENFORCED are physical facts of the real league -- you cannot buy a player someone
else already owns, spend money you do not have, or park three players in two IR slots.
Everything else is advice.

NO POSITION RULE IS ENFORCED ANY MORE. Position minimums were always advice -- a roster
with no centre yet is mid-draft, not illegal, and blocking a legal real-world purchase
because the model dislikes the shape of the roster would make the tool unusable at the
exact moment it matters. They still surface as gaps through `positions.py` and never as a
refusal. The position MAXIMUMS used to be the exception, refusing a fourth centre under a
`C: 3` cap, and they are gone: that cap was this project's own anti-hoarding guess rather
than a league rule, it was strictly stricter than legality, and the draft it was meant to
protect is over. `validate_purchase` therefore no longer takes a position resolver at all.

IR SLOTS ARE ENFORCED, and they are the one roster-shape rule that survived, because they
are a real count in the real league: two slots, and a third body cannot go in them. The
enforcement lives in `check_state` rather than `validate_purchase` because IR is reached
by editing an existing roster entry, not by buying a player.

WHAT IR DOES TO THE ARITHMETIC, in one place, because it touches three numbers that look
alike. A player on IR is OWNED (nobody else can buy him) and PAID FOR (his price is still
spent), but he does not occupy an active roster spot and he contributes to nothing. So a
team holding seven players with one on IR has six active bodies, one open active slot, and
zero dollars of new commitment -- which is why `unfilled` counts active vacancies while the
budget check below counts UNBOUGHT ones. With nobody on IR the two are the same number and
every formula here reduces to what it was before IR existed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Collection, Mapping, Sequence

from ..settings import LeagueSettings, get_settings
from .events import DraftLog, Purchase, get_draft_log, replay


class DraftError(Exception):
    """A purchase the real auction could not have produced."""


@dataclass(frozen=True)
class TeamState:
    """One team's roster, split into who plays and who is parked on IR.

    `purchases` is every body the team owns. `active` is the subset that occupies an
    active roster spot and contributes to a weekly total; `injured` is the rest. Callers
    doing OWNERSHIP arithmetic (who is drafted, what was spent) want `purchases`; callers
    doing CONTRIBUTION arithmetic (lineups, projections, category totals) want `active`.
    Picking the wrong one is the single easiest way to get IR wrong, so the two are named
    rather than left as a filter each caller writes for itself.
    """

    name: str
    purchases: tuple[Purchase, ...]
    roster_spots: int
    budget: int
    min_bid: int

    #: Defaulted only so a hand-built TeamState cannot fail to construct. `derive` -- the
    #: one place that builds these -- always passes the real setting. Zero is the safe
    #: direction for a caller that does not know about IR: it refuses IR rather than
    #: silently allowing an unbounded amount of it.
    ir_slots: int = 0

    # -- who is on the roster ---------------------------------------------------

    @property
    def active(self) -> tuple[Purchase, ...]:
        """Players occupying an active roster spot. The only ones that contribute."""
        return tuple(p for p in self.purchases if not p.ir)

    @property
    def injured(self) -> tuple[Purchase, ...]:
        """Players parked on IR. Owned and paid for; contribute nothing."""
        return tuple(p for p in self.purchases if p.ir)

    @property
    def ir_used(self) -> int:
        return len(self.injured)

    @property
    def ir_free(self) -> int:
        return self.ir_slots - self.ir_used

    # -- money ------------------------------------------------------------------

    @property
    def spent(self) -> int:
        """Every purchase, IR included. Parking a player on IR refunds nothing."""
        return sum(p.price for p in self.purchases)

    @property
    def budget_remaining(self) -> int:
        return self.budget - self.spent

    # -- slots ------------------------------------------------------------------

    @property
    def filled(self) -> int:
        """ACTIVE spots occupied. An IR'd player is not in one."""
        return len(self.active)

    @property
    def unfilled(self) -> int:
        """Open ACTIVE spots -- what the season model fills with a stand-in."""
        return self.roster_spots - self.filled

    @property
    def unbought(self) -> int:
        """Active spots nobody has ever been PAID for, floored at zero.

        Not the same as `unfilled` the moment anyone is on IR, and the difference is what
        keeps an IR move from failing a budget check. `unfilled` asks "how many bodies is
        this team short?", which an IR move increases; this asks "how many more players
        does this team still have to buy?", which an IR move does not -- the money for the
        injured man is already spent. It floors at zero because a team carrying seven
        players with two on IR has bought more bodies than it has active spots, and a
        negative reservation would hand it money it does not have.
        """
        return max(0, self.roster_spots - len(self.purchases))

    @property
    def is_full(self) -> bool:
        """No open ACTIVE spot. A team that IRs somebody stops being full, which is
        correct: it has a hole in its lineup and may add a body to fill it."""
        return self.unfilled <= 0

    @property
    def max_bid(self) -> int:
        """The most this team could spend on ONE more player.

        Every OTHER slot it still has to BUY has the minimum bid reserved against it, so
        that money is committed. A full roster cannot bid at all. With nobody on IR
        `unbought == unfilled` and this is the pre-IR formula unchanged.
        """
        if self.is_full:
            return 0
        return self.budget_remaining - self.min_bid * max(0, self.unbought - 1)

    @property
    def person_ids(self) -> tuple[int, ...]:
        """Everyone owned, IR included -- this answers "can somebody else buy him"."""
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


def derive(purchases: Sequence[Purchase], version: int = 0, *,
           settings: LeagueSettings | None = None) -> DraftState:
    """Fold purchases into per-team state. Reads league config at call time.

    `settings` checks purchases against a league that is not the live one yet -- a draft
    handoff being imported (`handoff.py`), validated before anything is written.
    """
    settings = settings or get_settings()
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
            ir_slots=settings.ir_slots,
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
) -> None:
    """The hard constraints of section 9.1: the price rule, ownership, budget, an open spot.

    `draft_locked` IS A MODE SWITCH FOR THE PRICE, and it only guards RECORDING A NEW
    PURCHASE. Editing, moving, deleting and IRing an existing pick all go through
    `check_state` instead and stay available while locked -- the whole point of concluding
    a draft is to stop adding to it, not to stop fixing it.

      * Unlocked, this is the auction: a price must be at least `min_bid`, and $0 is a
        typo.
      * Locked, this is the season: the only way onto a roster is off the wire, which in
        a league with no FAAB is free, so a price must be exactly $0. A priced entry is an
        auction lot arriving after the auction and is refused.

    The $1 floor is a rule of the AUCTION, not of the league -- this module enforces the
    league's physical facts, and in-season pickups cost nothing. Everything after the
    price rule is the same in both modes, and the open-spot check is the one that bites a
    $0 pickup: a full roster must IR or drop somebody first. `max_bid` never refuses one,
    because `check_state` keeps it at zero or above.

    NO POSITION RULE RUNS HERE. It used to take a `positions_of` resolver so it could
    enforce `position_maximums`, and both are gone -- see this module's docstring. Position
    shape is surfaced through `positions.py` and never refused, which is section 9.1's
    original reading restored.
    """
    settings = get_settings()

    if settings.draft_locked and price != 0:
        raise DraftError(
            "the draft is marked concluded, so no more auction purchases can be "
            "recorded; sign free agents from the Waivers tab, or reopen the draft if a "
            "pick still needs correcting"
        )
    if team not in state.teams:
        raise DraftError(
            f"unknown team {team!r}; known teams: {sorted(state.teams)}"
        )
    if not settings.draft_locked and price < settings.min_bid:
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
            f"{roster.unbought} spots to pay for, so the most they can spend on one "
            f"player is ${roster.max_bid}"
        )


def check_state(state: DraftState, *, settings: LeagueSettings | None = None) -> None:
    """Assert the whole state is legal. Used after an edit, where a single changed
    price can push a team over budget in a way an incremental check would not see.

    THIS IS ALSO WHERE IR IS ENFORCED, because an IR move arrives as an `edit` and every
    edit lands here after a full replay. Two consequences worth naming:

      * The budget commitment counts `unbought` slots, not `unfilled` ones. A team that
        spent its whole $200 on seven players and then IRs one has an open active slot and
        no obligation to fill it -- the money is gone. Reserving another minimum bid
        against that slot would make an IR move fail with "has spent $200 and still needs
        1 player", which is both wrong and unfixable, and it would hit every team that
        used its budget properly.
      * The active-spot check uses `filled`, so seven active plus two on IR is legal at
        seven spots. That is the point of IR slots sitting outside `roster_spots`.

    `settings` as in `derive`: pass the same league to both.
    """
    settings = settings or get_settings()
    for roster in state.teams.values():
        if roster.filled > roster.roster_spots:
            raise DraftError(
                f"{roster.name} has {roster.filled} active players, more than the "
                f"{roster.roster_spots} roster spots available"
            )
        if roster.ir_used > roster.ir_slots:
            raise DraftError(
                f"{roster.name} has {roster.ir_used} players on injured reserve, more "
                f"than the {roster.ir_slots} IR "
                f"{'slot' if roster.ir_slots == 1 else 'slots'} available"
            )
        committed = roster.spent + settings.min_bid * roster.unbought
        if committed > roster.budget:
            raise DraftError(
                f"{roster.name} has spent ${roster.spent} and still needs "
                f"{roster.unbought} players at the ${settings.min_bid} minimum, "
                f"which exceeds the ${roster.budget} budget"
            )
        # $0 IS LEGAL IN EITHER MODE, deliberately unlike `validate_purchase`. That
        # function gates NEW entries, so it may depend on the mode; this one re-checks the
        # whole log after every edit. Make it mode-dependent and reopening the draft to fix
        # one auction price would make every free-agent pickup already on the books
        # illegal, and every edit after that would fail. A $0 pickup is history.
        for purchase in roster.purchases:
            if purchase.price != 0 and purchase.price < settings.min_bid:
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

    def record(self, person_id: int, team: str, price: int) -> DraftState:
        validate_purchase(self.state(), person_id, team, price)
        self._log.record(person_id, team, price)
        return self.state()

    def edit(self, event_id: int, *, person_id: int | None = None,
             team: str | None = None, price: int | None = None,
             ir: bool | None = None) -> DraftState:
        """Amend any past purchase, then check the WHOLE resulting state.

        An edit is not an incremental change -- raising a price three picks back can
        break a budget that was fine at the time and fine now only by accident. So the
        candidate state is derived and checked in full before the event is kept.

        MOVING A PLAYER TO OR FROM IR COMES THROUGH HERE, as `ir=True` / `ir=False`, and
        gets that same full check: the IR-slot cap, and both teams' budgets if the edit
        also moved the player. There is no separate IR operation because there is no
        separate rule to apply -- see `events.DraftEvent` on why `ir` is a field.
        """
        candidate = self._candidate_events(
            event_id, person_id=person_id, team=team, price=price, ir=ir
        )
        check_state(derive(replay(candidate)))
        self._log.edit(
            event_id, person_id=person_id, team=team, price=price, ir=ir
        )
        return self.state()

    def edit_many(self, edits: Sequence[dict]) -> DraftState:
        """Several edits, checked as ONE candidate state and written as one append.

        Each dict is the keyword form of `edit` plus its `event_id`. The check runs on the
        state after ALL of them, never in between: the legs of a trade are only legal
        together, and checking each one alone would refuse a perfectly good swap because
        halfway through it the same player is on two rosters.
        """
        candidate = list(self._log.events)
        live = {p.event_id for p in self._log.purchases()}
        from .events import EDIT, DraftEvent, DraftLogError
        for change in edits:
            if change["event_id"] not in live:
                raise DraftLogError(f"no live purchase with event_id {change['event_id']}")
            candidate.append(DraftEvent(kind=EDIT, **change))
        check_state(derive(replay(candidate)))
        self._log.edit_many(edits)
        return self.state()

    def apply_batch(self, ops: Sequence[dict], *,
                    expected_version: int | None = None) -> DraftState:
        """Records, edits and deletes, checked as ONE candidate state and written as one.

        This is how an ESPN sync lands. Each op is `{"kind": "record", person_id, team,
        price}`, `{"kind": "edit", event_id, ...fields}` or `{"kind": "delete",
        event_id}`. It goes through `check_state` on the whole result -- every league rule
        the manual buttons are held to -- and never through `validate_purchase`, for the
        reason `edit_many` gives: the legs of a trade are only legal together.

        Nothing is written unless all of it is legal. Partial application of a multi-leg
        trade is a corrupt league with no single event to undo (section 6).
        """
        version = self._log.version if expected_version is None else expected_version
        events = self.check_batch(ops)
        self._log.append_many(events, expected_version=version)
        return self.state()

    def check_batch(self, ops: Sequence[dict]) -> list:
        """`apply_batch` without the write: the events it would append, or the refusal."""
        from .events import DELETE, EDIT, RECORD, DraftEvent
        next_id = self._log.next_event_id()
        events = []
        for op in ops:
            fields = {k: v for k, v in op.items() if k != "kind"}
            if op["kind"] == RECORD:
                events.append(DraftEvent(kind=RECORD, event_id=next_id, **fields))
                next_id += 1
            elif op["kind"] in (EDIT, DELETE):
                events.append(DraftEvent(kind=op["kind"], **fields))
            else:
                raise DraftError(f"unknown operation {op['kind']!r}")
        check_state(derive(replay((*self._log.events, *events))))
        return events

    def trade(self, team_a: str, team_b: str,
              a_sends: Sequence[int], b_sends: Sequence[int],
              activate: Collection[int] = ()) -> DraftState:
        """Record a trade between two rosters, as one atomic set of edits.

        PAIRED LEGS SWAP THE PLAYER IN A SLOT, they do not move the slot. If A's $60 man
        goes for B's $20 man, A's $60 roster entry now holds B's player and B's $20 entry
        holds A's -- one `person_id` edit each, the same reading as a paired add/drop in
        docs/espn-integration.md section 3.1. Moving each purchase with `team=` instead
        would carry its auction price along, and a fully-spent team receiving the dearer
        player would read as $240 of $200 spent and be refused by `check_state` for money
        nobody pays: post-draft, no salary moves in this league. Swapping keeps every
        team's `spent` exactly where it was. The visible cost is that a roster entry's
        price is what that SLOT cost at the auction, not what the player in it went for.
        Pairs are matched dearest to dearest so the labels stay roughly honest.

        INJURY TRAVELS WITH THE PLAYER, as the Trade Analyzer assumes: each swapped-in
        player carries his own `ir` flag rather than inheriting the slot's -- except a
        player in `activate`, a healthy one the sender had stashed on IR, who arrives
        active (`api/trades.healthy_stashes` decides who that is).

        UNPAIRED LEGS -- the extra bodies in an uneven trade -- move at $0. The sender's
        side is a drop (its money comes back, as a delete's does) and the receiver's is a
        pickup, which costs nothing in season. The receiver needs an open active slot or
        a free IR slot for each, exactly as it would to sign a free agent; `check_state`
        refuses otherwise, in its own sentence about roster spots.

        ONLY AFTER THE DRAFT. Mid-auction, a lot on the wrong team is a correction, and
        the Rosters tab moves it with its price intact.
        """
        if not get_settings().draft_locked:
            raise DraftError(
                "trades are recorded once the draft is marked concluded; mid-auction, "
                "move a mis-recorded lot from the Rosters tab instead"
            )
        state = self.state()
        if team_a == team_b:
            raise DraftError(f"a trade needs two different teams; both sides say {team_a!r}")
        if not a_sends and not b_sends:
            raise DraftError("a trade has to move at least one player")

        def owned(team: str, person_ids: Sequence[int]) -> list[Purchase]:
            state.team(team)
            out = []
            for person_id in person_ids:
                purchase = state.owners.get(person_id)
                if purchase is None or purchase.team != team:
                    raise DraftError(f"player {person_id} is not on {team}")
                out.append(purchase)
            if len({p.person_id for p in out}) != len(out):
                raise DraftError(f"a player appears twice on {team}'s side")
            return sorted(out, key=lambda p: (-p.price, p.event_id))

        sent_a, sent_b = owned(team_a, a_sends), owned(team_b, b_sends)
        edits: list[dict] = []
        activate = set(activate)

        def ir(p: Purchase) -> bool:
            return p.ir and p.person_id not in activate

        for pa, pb in zip(sent_a, sent_b):
            edits.append({"event_id": pa.event_id, "person_id": pb.person_id, "ir": ir(pb)})
            edits.append({"event_id": pb.event_id, "person_id": pa.person_id, "ir": ir(pa)})
        paired = min(len(sent_a), len(sent_b))
        for extra in sent_a[paired:]:
            edits.append({"event_id": extra.event_id, "team": team_b, "price": 0,
                          "ir": ir(extra)})
        for extra in sent_b[paired:]:
            edits.append({"event_id": extra.event_id, "team": team_a, "price": 0,
                          "ir": ir(extra)})
        return self.edit_many(edits)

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

    def preview(self, person_id: int, team: str, price: int) -> DraftState:
        """What-if: the state as it WOULD be, without touching the log (section 9.3).

        Because every downstream consumer reads a DraftState, overlaying one here makes
        the whole view answer "what would everything look like after this purchase" with
        no preview-specific code path anywhere else.
        """
        current = self.state()
        validate_purchase(current, person_id, team, price)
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
