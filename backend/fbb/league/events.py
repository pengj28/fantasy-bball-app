"""The append-only draft log. The only source of truth in the system.

Rosters, budgets, the board and every valuation are DERIVED BY REPLAY from this file.
Nothing else holds draft state, and that single decision buys most of the live-draft
requirements for free:

  * undo          -- append a delete for the last live purchase, re-derive
  * edit-any      -- amend or delete ANY past event and re-derive. A mis-entered price
                     three picks back does not cost you three good entries
  * crash recovery-- replay the file on restart, exactly where you were
  * audit         -- a steppable draft history
  * backup        -- export/import the log as one button

IT OUTLIVED THE DRAFT. With the auction concluded the same log is the season's roster
ledger, and an injured-reserve move is recorded as an ordinary `edit` carrying `ir` --
see `DraftEvent` for why that is a field rather than an event kind of its own.

An EDIT UPDATES A PURCHASE IN PLACE, so draft order is preserved: the log is ordered by
when things were typed, but a purchase keeps the position it was first recorded at.
`event_id` identifies the PURCHASE, not the line -- a record creates it, and later edits
or deletes name the same id to act on it.

This module deliberately knows nothing about league rules. It appends what it is told
and replays what it has. Validation lives in `state.py`, which is where the rules are.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Sequence


RECORD, EDIT, DELETE = "record", "edit", "delete"
KINDS = (RECORD, EDIT, DELETE)


def draft_log_path() -> Path:
    """Where the log lives. Resolved at CALL time, like every other path in this repo.

    `FBB_DRAFT_LOG_PATH` redirects it, which is what keeps the test suite from writing
    to the real draft. The settings module learned this lesson the hard way -- a test
    run left its own value in the live config and nothing surfaced it.

    Without the override it is the active app's store; see `workspace.py`. The draft
    helper's log is the auction; the season helper's is the roster ledger it grew into.
    """
    from .. import workspace
    return workspace.path("draft_log.jsonl", "FBB_DRAFT_LOG_PATH")


class DraftLogError(Exception):
    """A malformed or impossible log operation."""


@dataclass(frozen=True, slots=True)
class DraftEvent:
    """One line of the log.

    On an `edit`, the None fields mean "leave this alone" -- an edit that only corrects
    a price carries only a price.

    `ir` IS A FIELD ON AN EDIT, NOT AN EVENT KIND OF ITS OWN, and that is the whole reason
    injured reserve needed no new machinery. Moving a player to IR and back is an amendment
    to a roster entry, exactly like correcting a price or moving a lot to the team that
    actually won it -- so it inherits `Draft.edit`'s full re-derive-and-check, the undo
    stack, the audit trail and export/import for free. A new kind would have had to
    reimplement each of those.

    Note `False` is a real value here, not an absence: `to_dict` writes `ir: false`,
    because "take this player off IR" has to survive a reload.
    """

    kind: str
    event_id: int
    person_id: int | None = None
    team: str | None = None
    price: int | None = None
    ir: bool | None = None
    ts: str | None = None

    def to_dict(self) -> dict:
        out: dict = {"kind": self.kind, "event_id": self.event_id}
        for field in ("person_id", "team", "price", "ir", "ts"):
            value = getattr(self, field)
            if value is not None:
                out[field] = value
        return out

    @classmethod
    def from_dict(cls, raw: dict) -> "DraftEvent":
        kind = raw.get("kind")
        if kind not in KINDS:
            raise DraftLogError(f"unknown event kind {kind!r}; expected one of {KINDS}")
        if "event_id" not in raw:
            raise DraftLogError(f"event is missing event_id: {raw}")
        unknown = set(raw) - {
            "kind", "event_id", "person_id", "team", "price", "ir", "ts",
        }
        if unknown:
            # Same rule as settings and overrides: a silently ignored field is the worst
            # possible failure mode on draft day.
            raise DraftLogError(f"unknown field(s) in draft event: {sorted(unknown)}")
        return cls(
            kind=kind,
            event_id=int(raw["event_id"]),
            person_id=raw.get("person_id"),
            team=raw.get("team"),
            price=raw.get("price"),
            ir=None if raw.get("ir") is None else bool(raw["ir"]),
            ts=raw.get("ts"),
        )


@dataclass(frozen=True, slots=True)
class Purchase:
    """A live purchase, after replay. Ordered by when it was first recorded."""

    event_id: int
    person_id: int
    team: str
    price: int

    #: On injured reserve. Still owned and still paid for; contributes nothing.
    ir: bool = False


def replay(events: Iterable[DraftEvent]) -> tuple[Purchase, ...]:
    """Fold the log into the purchases that currently stand.

    Insertion order is draft order. An edit mutates the value and leaves the key where
    it was, which is what keeps "that was $34, not $43" from reordering the draft.
    """
    live: dict[int, Purchase] = {}
    for event in events:
        if event.kind == RECORD:
            if event.person_id is None or event.team is None or event.price is None:
                raise DraftLogError(
                    f"record event {event.event_id} is missing player, team or price"
                )
            live[event.event_id] = Purchase(
                event_id=event.event_id,
                person_id=int(event.person_id),
                team=event.team,
                price=int(event.price),
                # A record MAY arrive on IR: the ESPN sync importing a roster whose
                # injured man is already parked there. Absent -- every hand-entered
                # record -- means active, so older logs replay exactly as before.
                ir=bool(event.ir),
            )
        elif event.kind == EDIT:
            current = live.get(event.event_id)
            if current is None:
                raise DraftLogError(
                    f"edit targets event {event.event_id}, which is not a live purchase"
                )
            live[event.event_id] = replace(
                current,
                person_id=int(event.person_id) if event.person_id is not None
                else current.person_id,
                team=event.team if event.team is not None else current.team,
                price=int(event.price) if event.price is not None else current.price,
                ir=bool(event.ir) if event.ir is not None else current.ir,
            )
        elif event.kind == DELETE:
            if event.event_id not in live:
                raise DraftLogError(
                    f"delete targets event {event.event_id}, which is not a live purchase"
                )
            del live[event.event_id]
    return tuple(live.values())


class DraftLog:
    """An append-only JSON-lines log, with its events held in memory.

    Every mutation appends one line and flushes. The file is the durable copy; the list
    is the working one. They are written in that order so a crash mid-write cannot leave
    memory ahead of disk.
    """

    def __init__(self, path: str | Path | None = None, *, load: bool = True):
        self._explicit_path = Path(path) if path is not None else None
        self._events: list[DraftEvent] = []
        self._lock = threading.RLock()
        self._version = 0
        if load:
            self.reload()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else draft_log_path()

    @property
    def events(self) -> tuple[DraftEvent, ...]:
        with self._lock:
            return tuple(self._events)

    @property
    def version(self) -> int:
        """Bumped on every mutation. Section 9.2 keys draft-dependent caches on this."""
        with self._lock:
            return self._version

    def purchases(self) -> tuple[Purchase, ...]:
        with self._lock:
            return replay(self._events)

    # -- reading ---------------------------------------------------------------

    def reload(self) -> None:
        """Re-read the file from disk. This is also crash recovery: there is no separate
        recovery path, because replaying the log IS the normal way state is built."""
        with self._lock:
            self._events = list(_read(self.path))
            self._version += 1

    # -- mutation --------------------------------------------------------------

    def append(self, event: DraftEvent) -> DraftEvent:
        with self._lock:
            stamped = event if event.ts else replace(event, ts=_now())
            _append_line(self.path, stamped)
            self._events.append(stamped)
            self._version += 1
            return stamped

    def next_event_id(self) -> int:
        """Ids are never reused, so a deleted purchase's id stays retired."""
        with self._lock:
            return max((e.event_id for e in self._events), default=0) + 1

    def record(self, person_id: int, team: str, price: int) -> DraftEvent:
        with self._lock:
            return self.append(DraftEvent(
                kind=RECORD, event_id=self.next_event_id(),
                person_id=int(person_id), team=team, price=int(price),
            ))

    def edit(self, event_id: int, *, person_id: int | None = None,
             team: str | None = None, price: int | None = None,
             ir: bool | None = None) -> DraftEvent:
        if person_id is None and team is None and price is None and ir is None:
            raise DraftLogError(
                "edit must change at least one of player, team, price or IR status"
            )
        with self._lock:
            self._require_live(event_id)
            return self.append(DraftEvent(
                kind=EDIT, event_id=event_id,
                person_id=person_id, team=team, price=price, ir=ir,
            ))

    def edit_many(self, edits: Sequence[dict]) -> tuple[DraftEvent, ...]:
        """Several edits as ONE write -- a trade, or the reversal of one.

        One `write` and one `fsync` for all the lines, not one per edit. A trade's legs
        are only legal together: halfway through a swap the same player sits on two
        rosters. Writing them separately would leave that half-state on disk if the
        process died between lines, and the next replay would show it as the league.
        """
        if not edits:
            raise DraftLogError("no edits to apply")
        with self._lock:
            live = {p.event_id for p in self.purchases()}
            stamp = _now()
            events = []
            for change in edits:
                event = DraftEvent(kind=EDIT, ts=stamp, **change)
                if event.event_id not in live:
                    raise DraftLogError(f"no live purchase with event_id {event.event_id}")
                if (event.person_id, event.team, event.price, event.ir) == (None,) * 4:
                    raise DraftLogError(
                        "edit must change at least one of player, team, price or IR status"
                    )
                events.append(event)
            _append_lines(self.path, events)
            self._events.extend(events)
            self._version += 1
            return tuple(events)

    def append_many(self, events: Sequence[DraftEvent], *,
                    expected_version: int | None = None) -> tuple[DraftEvent, ...]:
        """Any mix of records, edits and deletes as ONE write -- an ESPN sync.

        `edit_many`'s reasoning, widened: a sync that brings in a trade, a waiver claim
        and a drop is only a legal league once all of it is on disk, so it is one
        `write` and one `fsync`. The caller checks the league rules on the candidate first
        (`Draft.apply_batch`); this checks only that the log has not moved underneath that
        check. `expected_version` is the version the candidate was built from, and a
        mismatch means another write landed in between, so the batch is refused rather
        than appended on top of a state nobody checked.
        """
        if not events:
            raise DraftLogError("nothing to apply")
        with self._lock:
            if expected_version is not None and expected_version != self._version:
                raise DraftLogError(
                    "the rosters changed while this was being prepared; run it again"
                )
            replay((*self._events, *events))        # structural check before writing
            stamp = _now()
            stamped = [e if e.ts else replace(e, ts=stamp) for e in events]
            _append_lines(self.path, stamped)
            self._events.extend(stamped)
            self._version += 1
            return tuple(stamped)

    def delete(self, event_id: int) -> DraftEvent:
        with self._lock:
            self._require_live(event_id)
            return self.append(DraftEvent(kind=DELETE, event_id=event_id))

    def undo(self) -> DraftEvent:
        """Drop the most recent live purchase.

        Appends a delete rather than truncating the file: the log stays append-only, so
        the undo itself is part of the audit trail.
        """
        with self._lock:
            live = self.purchases()
            if not live:
                raise DraftLogError("nothing to undo")
            return self.delete(live[-1].event_id)

    def _require_live(self, event_id: int) -> None:
        if event_id not in {p.event_id for p in self.purchases()}:
            raise DraftLogError(f"no live purchase with event_id {event_id}")

    # -- backup ----------------------------------------------------------------

    def export_text(self) -> str:
        """The log as JSON lines. Crash insurance beyond the append-only file itself."""
        return "".join(json.dumps(e.to_dict()) + "\n" for e in self.events)

    def import_text(self, text: str, validate=None) -> None:
        """Replace the log wholesale from an export, validated before anything is
        written, so a corrupt backup cannot destroy a working draft.

        `replay` alone is NOT enough validation, and believing it was is how this
        method once bricked a draft. Replay checks the log's own structure -- that an
        edit names a live purchase, that a record carries its fields -- and this module
        deliberately knows nothing about league rules, so an import whose purchases
        name a team that no longer exists replayed happily, got written to disk, and
        left every subsequent request unable to derive a state at all. That is the
        worst possible failure on the one button you press when something has already
        gone wrong.

        So the caller passes `validate`, a callback taking the replayed purchases and
        raising if they are not a legal draft. It runs while still holding the lock and
        before the file is touched, which keeps the layering intact -- rules stay in
        `state.py` -- without giving up atomicity.
        """
        events = [DraftEvent.from_dict(json.loads(line))
                  for line in text.splitlines() if line.strip()]
        purchases = replay(events)          # raises before we touch the file
        if validate is not None:
            validate(purchases)             # ditto, and for league rules this time
        with self._lock:
            path = self.path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(e.to_dict()) + "\n" for e in events))
            self._events = events
            self._version += 1

    def clear(self) -> None:
        """Wipe the draft. Used by tests and by a 'new draft' button."""
        with self._lock:
            path = self.path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
            self._events = []
            self._version += 1


def _read(path: Path) -> Iterator[DraftEvent]:
    if not path.exists():
        return
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            yield DraftEvent.from_dict(json.loads(line))
        except (json.JSONDecodeError, DraftLogError) as exc:
            raise DraftLogError(f"{path}:{number}: {exc}") from exc


def _append_line(path: Path, event: DraftEvent) -> None:
    _append_lines(path, (event,))


def _append_lines(path: Path, events: Sequence[DraftEvent]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(e.to_dict()) + "\n" for e in events))
        handle.flush()
        os.fsync(handle.fileno())


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# -- the process-wide log ---------------------------------------------------------
# Same reasoning as the settings singleton: one user, one local draft. Threading a log
# object through every call signature would add ceremony without buying isolation.

_lock = threading.RLock()
_current: DraftLog | None = None


def get_draft_log() -> DraftLog:
    global _current
    with _lock:
        if _current is None:
            _current = DraftLog()
        return _current


def reset_draft_log(log: DraftLog | None = None) -> DraftLog:
    global _current
    with _lock:
        _current = log if log is not None else DraftLog()
        return _current
