"""The draft handoff: a finished auction, exported by the draft helper, that starts a league
in the season helper.

ONE FILE CROSSES BETWEEN THE APPS, and this is its format. Each app keeps its own state
(`workspace.py`), so this bundle is the only thing the season helper ever learns about an
auction. It carries what the season genuinely needs and nothing else:

  * `settings` -- the league's shape, team names and your seat, so the season league is the
    league that was drafted rather than a default one with the right players in it.
  * `rosters` -- every purchase in draft order: player, team, price, IR flag. Names ride
    along so the file can be read by a human and so a player the season app's projections
    do not cover still shows by name.
  * `predraft` -- the draft board as it stood at pick 0, frozen. It is what the season
    app's Pre-draft tab and the Rosters tab's "board $" read, and it can only be built
    honestly by the draft helper, mid-auction mode, from the projections it auctioned on.

NOT THE DRAFT LOG. The season ledger starts from the auction's RESULT -- one `record` per
purchase -- not from its keystrokes. Corrections made mid-auction are history of the draft,
and the draft helper still has them.

IMPORTING REPLACES THE SEASON LEAGUE, and it is guarded three ways because it is the one
operation that can throw a live league away: it refuses a league that already has rosters
unless asked to replace it, it validates the whole result against the bundle's own league
before anything is written, and it copies whatever it replaces into `backups/` first.
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from .league.events import RECORD, DraftEvent, DraftLog, replay
from .league.state import DraftState, check_state, derive
from .settings import LeagueSettings, get_settings, reset_settings, settings_path

FORMAT = "fbb-draft-handoff"
VERSION = 1


class HandoffError(ValueError):
    """A bundle that cannot start a league, or an import that would lose one unasked.

    A ValueError so the API's guard turns it into a 400 carrying this sentence.
    """


@dataclass(frozen=True)
class Bundle:
    """A parsed, validated bundle. Nothing about the season league has been touched."""

    settings: LeagueSettings
    rosters: tuple[dict, ...]
    predraft: dict | None
    exported_at: str
    projections: str | None


# -- export: the draft helper ---------------------------------------------------------

def build_bundle(board, state: DraftState) -> dict:
    """The bundle for the draft as it stands. Called by the draft helper's export.

    Works at any fill, deliberately: a real auction can end with a team a man short, and
    the season model fills an open slot from the wire. The summary says how full it is so
    the screen can say so before anyone imports it.
    """
    from .api.predraft import build_snapshot
    from .projections.pool import _default_path

    settings = get_settings()
    players = board.scored.players
    index_by_id = board.scored.index_by_id()

    def name(person_id: int) -> str:
        index = index_by_id.get(person_id)
        return players[index].name if index is not None else f"unknown ({person_id})"

    path = _default_path()
    # Which save the auction priced from. The live file is always the same name, so the
    # date it was saved is the part that identifies it.
    saved = (
        datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
        if path.exists() else "missing"
    )
    projections = f"{path.name} (saved {saved})"
    slots = settings.teams * settings.roster_spots
    return {
        "format": FORMAT,
        "version": VERSION,
        "exported_at": _now(),
        "projections": projections,
        # The season helper pins its own mode; a draft-mode flag has no business in it.
        "settings": {k: v for k, v in settings.to_dict().items() if k != "draft_locked"},
        "rosters": [
            {
                "person_id": p.person_id, "name": name(p.person_id),
                "team": p.team, "price": p.price, "ir": p.ir,
            }
            for p in state.purchases
        ],
        "summary": {
            "picks": len(state.purchases),
            "slots": slots,
            "complete": state.is_complete,
            "spent": state.total_spent,
            "my_team": settings.my_team,
        },
        "predraft": build_snapshot(board, source=projections),
    }


# -- import: the season helper --------------------------------------------------------

def read_bundle(raw: Mapping) -> Bundle:
    """Parse and validate a bundle against ITS OWN league. Writes nothing.

    The rosters are checked with every rule `check_state` applies to a live league --
    budgets, roster spots, IR slots, nobody owned twice -- under the bundle's settings, not
    the season app's current ones. Those are about to be replaced, so checking against
    them would refuse a perfectly good 12-team draft for not fitting a 20-team league.
    """
    if not isinstance(raw, Mapping) or raw.get("format") != FORMAT:
        raise HandoffError(
            "this is not a draft handoff file; export one from the draft helper's "
            "Export button"
        )
    if raw.get("version") != VERSION:
        raise HandoffError(
            f"handoff format version {raw.get('version')!r} is not one this app reads "
            f"(expected {VERSION})"
        )
    try:
        settings = LeagueSettings.from_dict(
            {**raw["settings"], "draft_locked": True}
        )
        settings.validate()
    except (KeyError, TypeError, ValueError) as exc:
        raise HandoffError(f"the bundle's league settings are not usable: {exc}") from exc

    rosters = raw.get("rosters")
    if not isinstance(rosters, list):
        raise HandoffError("the bundle has no rosters list")
    for i, entry in enumerate(rosters, start=1):
        missing = {"person_id", "team", "price"} - set(entry)
        if missing:
            raise HandoffError(f"roster entry {i} is missing {sorted(missing)}")

    events = _events(rosters)
    try:
        check_state(derive(replay(events), settings=settings), settings=settings)
    except Exception as exc:  # DraftError, DraftLogError: both say what is wrong
        raise HandoffError(f"the bundle's rosters are not a legal league: {exc}") from exc

    return Bundle(
        settings=settings,
        rosters=tuple(dict(e) for e in rosters),
        predraft=raw.get("predraft"),
        exported_at=str(raw.get("exported_at", "")),
        projections=raw.get("projections"),
    )


def preview(bundle: Bundle, log: DraftLog, pool_ids: set[int]) -> dict:
    """What importing would do, for the confirmation screen. Writes nothing."""
    settings = bundle.settings
    by_team: dict[str, int] = {name: 0 for name in settings.team_names}
    for entry in bundle.rosters:
        by_team[entry["team"]] += 1
    current = log.purchases()
    return {
        "teams": settings.teams,
        "roster_spots": settings.roster_spots,
        "budget": settings.budget,
        "categories": list(settings.categories),
        "my_team": settings.my_team,
        "picks": len(bundle.rosters),
        "slots": settings.teams * settings.roster_spots,
        "spent": sum(int(e["price"]) for e in bundle.rosters),
        "short_teams": [
            name for name, n in by_team.items() if n < settings.roster_spots
        ],
        "exported_at": bundle.exported_at,
        "projections": bundle.projections,
        "has_predraft": bundle.predraft is not None,
        "replaces": len(current),
        "notes": _notes(bundle, pool_ids),
    }


def apply(bundle: Bundle, log: DraftLog, *, replace_existing: bool,
          pool_ids: set[int], predraft_path: Path) -> dict:
    """Start the season league from the bundle. Returns `preview`'s summary plus the backup.

    ORDER MATTERS. Everything that can refuse has refused before the first write
    (`read_bundle` validated the rosters against the bundle's league). Then the current
    league is copied aside, then settings, then the log, then the frozen board. Settings and
    the log are two files and this is not a transaction, so a failure writing the log puts
    the old settings back -- the same stated window `Draft.rename_team` has.
    """
    summary = preview(bundle, log, pool_ids)
    if log.purchases() and not replace_existing:
        raise HandoffError(
            f"the season league already has {summary['replaces']} roster entries; "
            f"importing a draft replaces all of them (a backup is kept). Confirm to replace."
        )

    backup = _backup(log, predraft_path)
    old_settings = get_settings()
    reset_settings(bundle.settings)
    try:
        log.import_text(
            "".join(json.dumps(e.to_dict()) + "\n" for e in _events(bundle.rosters)),
        )
    except Exception:
        reset_settings(old_settings)
        raise

    if bundle.predraft is not None:
        predraft_path.parent.mkdir(parents=True, exist_ok=True)
        predraft_path.write_text(json.dumps(bundle.predraft, indent=1))
    elif predraft_path.exists():
        # A frozen board from the PREVIOUS league would price this one's rosters. It is in
        # the backup; here it would only mislead.
        predraft_path.unlink()

    _remember_names(bundle, pool_ids)
    return {**summary, "backup": str(backup) if backup else None}


# -- internals ------------------------------------------------------------------------

def _events(rosters: Sequence[Mapping]) -> list[DraftEvent]:
    """One `record` per purchase, in draft order. A record may carry `ir` (events.py)."""
    stamp = _now()
    return [
        DraftEvent(
            kind=RECORD, event_id=i, person_id=int(e["person_id"]), team=str(e["team"]),
            price=int(e["price"]), ir=True if e.get("ir") else None, ts=stamp,
        )
        for i, e in enumerate(rosters, start=1)
    ]


def _notes(bundle: Bundle, pool_ids: set[int]) -> list[str]:
    notes = []
    unprojected = [e for e in bundle.rosters if int(e["person_id"]) not in pool_ids]
    if unprojected:
        names = ", ".join(e.get("name") or str(e["person_id"]) for e in unprojected)
        notes.append(
            f"{len(unprojected)} rostered player(s) are not in this app's projections "
            f"({names}); their slots are modelled as waiver stand-ins until a projections "
            f"refresh includes them"
        )
    if bundle.predraft is None:
        notes.append("the bundle carries no pre-draft board, so 'board $' will not show")

    from .espn.config import get_config
    linked = {n for n in get_config().team_map.values() if n}
    stale = sorted(linked - set(bundle.settings.team_names))
    if stale:
        notes.append(
            f"the ESPN link names {len(stale)} team(s) this league does not have "
            f"({', '.join(stale)}); relink them on the Rosters tab before the next sync"
        )
    return notes


def _remember_names(bundle: Bundle, pool_ids: set[int]) -> None:
    """Name the unprojected players where the Rosters tab looks for such names."""
    from .espn import config as espn_config
    missing = {
        int(e["person_id"]): e["name"] for e in bundle.rosters
        if int(e["person_id"]) not in pool_ids and e.get("name")
    }
    if missing:
        current = espn_config.get_config()
        espn_config.update_config(offpool_names={**current.offpool_names, **missing})


def _backup(log: DraftLog, predraft_path: Path) -> Path | None:
    """Copy the season league aside before an import replaces it. None if nothing exists.

    Settings count even with an empty log: a league adopted from ESPN has its team names
    and links and no rosters yet, and that is worth keeping too.
    """
    sources = [p for p in (settings_path(), log.path, predraft_path) if p.exists()]
    if not sources:
        return None
    target = log.path.parent / "backups" / f"pre-import-{_stamp()}"
    target.mkdir(parents=True, exist_ok=True)
    for source in sources:
        shutil.copy2(source, target / source.name)
    return target


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")
