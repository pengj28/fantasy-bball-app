"""The Waiver Pickup Analyzer: what signing one free agent does to the whole league.

The same question the Trade Analyzer answers, for the other in-season move. The waiver
page already ranks free agents by what they would add to ONE roster; this answers the
follow-up you ask before pressing Sign -- "and what does it do to everyone else?" -- with
the same before/after league board, every team's delta vs field and top-weighted, and the
per-category swing.

THE HYPOTHETICAL IS BUILT THE WAY THE WRITE WILL LAND, so the analysis is exactly what
signing does rather than an approximation of it:

  * Into an OPEN active slot, it is a $0 purchase -- what Sign records.
  * With a DROP, it is docs/espn-integration.md section 3.1's paired add/drop: the dropped
    player's roster slot now holds the free agent, at the slot's price. One edit,
    `person_id=`, which is how the page records it too. Money does not move, exactly as in
    a trade (`Draft.trade` swaps players between slots for the same reason).

Then the ordinary `project_rosters` runs on that state, so everything the real board does
happens here too: the signed player leaves the wire, and since stand-ins are exclusive
after the draft (`complete_teams`), any team that was imputing him as a stand-in now gets
its next-best free agent. That is why bystanders move on a pickup at all, and it is a real
effect -- you are taking him off the wire for everyone.

DISPLAY ONLY, like `trades.py`: nothing in `pricing/` or `model/` imports it, and it writes
nothing. Recording goes through the ordinary purchase and edit endpoints.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from ..league.events import Purchase
from ..league.state import DraftError, DraftState, check_state, derive
from ..model.imputation import project_rosters
from ..settings import CATEGORY_LABELS, NEGATED_CATEGORIES, get_settings
from .matchups import league_board, league_board_payload
from .trades import league_deltas


@dataclass(frozen=True)
class Pickup:
    """One team signs one free agent, optionally dropping one of its active players."""

    team: str
    add: int
    drop: int | None = None


def validate_pickup(board, state: DraftState, pickup: Pickup) -> None:
    """Raise `DraftError` with a sentence the UI can print verbatim."""
    roster = state.team(pickup.team)            # raises on an unknown team, naming it
    if pickup.add not in board.scored.index_by_id():
        raise DraftError(f"player {pickup.add} is not in the projections")
    owner = state.owners.get(pickup.add)
    if owner is not None:
        raise DraftError(
            f"{_name(board, pickup.add)} is already on {owner.team}, not on the wire"
        )

    if pickup.drop is None:
        if roster.unfilled <= 0:
            raise DraftError(
                f"{pickup.team} has no open active spot; choose a player to drop"
            )
        return

    dropped = state.owners.get(pickup.drop)
    if dropped is None or dropped.team != pickup.team:
        raise DraftError(f"{_name(board, pickup.drop)} is not on {pickup.team}")
    if dropped.ir:
        # Dropping an IR'd player frees an IR slot, not an active one, so the free agent
        # would still have nowhere to play. The real league refuses this the same way.
        raise DraftError(
            f"{_name(board, pickup.drop)} is on IR; dropping him does not open an active "
            f"spot. Drop an active player instead."
        )


def picked_up_state(state: DraftState, pickup: Pickup) -> DraftState:
    """The league as it would be with the pickup recorded -- checked, never written."""
    if pickup.drop is None:
        next_id = max((p.event_id for p in state.purchases), default=0) + 1
        purchases = (*state.purchases, Purchase(
            event_id=next_id, person_id=pickup.add, team=pickup.team, price=0,
        ))
    else:
        purchases = tuple(
            replace(p, person_id=pickup.add) if p.person_id == pickup.drop else p
            for p in state.purchases
        )
    after = derive(purchases, version=state.version)
    check_state(after)
    return after


def pickup_payload(
    board, state: DraftState, pickup: Pickup, *, team: str | None = None
) -> dict:
    """Before, after, every team's delta, and the stat line that changes hands."""
    validate_pickup(board, state, pickup)
    me = team or get_settings().my_team

    base = project_rosters(board, state)
    after = project_rosters(board, picked_up_state(state, pickup))
    before_scored = league_board(board, base)
    after_scored = league_board(board, after)

    # The stand-in(s) the projection had been assuming for this team's open slot. Signing
    # into an open slot replaces one of them, not an empty slot, which is why the delta is
    # smaller than "how good is he" -- the same counterfactual the waiver page uses.
    players = board.pool.players
    was = set(base.teams[pickup.team].standins)
    now = set(after.teams[pickup.team].standins)

    return {
        "moves": {
            "team": pickup.team,
            "add": _player(board, pickup.add),
            "drop": _player(board, pickup.drop) if pickup.drop is not None else None,
            "replaces_standins": [players[i].name for i in sorted(was - now)],
        },
        "stat_swing": _stat_swing(board, pickup),
        "before": league_board_payload(board, base, team=me, scored=before_scored),
        "after": league_board_payload(board, after, team=me, scored=after_scored),
        "deltas": league_deltas(before_scored, after_scored, {pickup.team}, me),
    }


def _stat_swing(board, pickup: Pickup) -> list[dict]:
    """Per-game line of the player coming in against the one going out, per category.

    Raw projections, not win probabilities -- the "what actually changes hands" view. With
    no drop the comparison is against nobody, so `drop` is null and `swing` is the whole
    line; the league table below is where the open slot's stand-in is accounted for.
    """
    rows = {row["person_id"]: row for row in board.rows()}
    added = rows[pickup.add]["stats"]
    dropped = rows[pickup.drop]["stats"] if pickup.drop in rows else None
    out = []
    for category in get_settings().categories:
        a = added.get(category)
        d = dropped.get(category) if dropped else None
        out.append({
            "category": category,
            "label": CATEGORY_LABELS.get(category, category.upper()),
            "lower_is_better": category in NEGATED_CATEGORIES,
            "add": a,
            "drop": d,
            "swing": (a - d) if (a is not None and d is not None) else None,
        })
    return out


def _player(board, person_id: int) -> dict:
    index = board.scored.index_by_id().get(person_id)
    player = board.pool.players[index] if index is not None else None
    return {
        "person_id": person_id,
        "name": player.name if player else f"player {person_id}",
        "positions": list(player.positions) if player else [],
        "team": player.team if player else None,
        "gp": player.gp if player else None,
    }


def _name(board, person_id: int | None) -> str:
    return _player(board, person_id)["name"]
