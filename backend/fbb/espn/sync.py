"""Diff ESPN's rosters against ours, and turn the difference into ordinary log events.

RECONCILE ROSTERS, DO NOT PARSE THE TRANSACTION FEED (docs/espn-integration.md section 2).
The diff is a function of ESPN's current rosters against the current replayed state, so:

  * it is IDEMPOTENT -- run it twice and the second run finds nothing, which is the one
    property that stops a trade being applied twice;
  * it SELF-HEALS -- miss a week and the next sync catches up in one batch; fix a wrong
    player link and the next sync moves the slot to the right man;
  * it does not care HOW a player moved. ESPN's `mTransactions2` feed even omits the
    player lists on other teams' trades. Roster membership is a set of ids.

HOW A DIFFERENCE BECOMES LOG EVENTS, per team, and it is one rule rather than one per
transaction type. A team's DEPARTURES are local roster entries whose player is no longer
on that ESPN team; its ARRIVALS are ESPN players not yet on it locally.

  * Departures and arrivals are PAIRED, dearest slot first, and each pair is one `edit`
    of that roster slot's `person_id`. That is a paired add/drop (section 3.1) and a trade
    leg (`Draft.trade`) at once: the slot keeps what it cost at the auction, so no team's
    `spent` moves for money nobody paid.
  * A departure left over is a `delete` -- an unpaired drop.
  * An arrival left over is a `record` at $0 -- an unpaired pickup, e.g. into a slot an IR
    move opened. The one exception is a player ESPN says is still with the team that
    DRAFTED him and who is simply missing here, who comes in at his real auction price;
    that is what lets a league be imported from scratch with its money intact.
  * Someone on both rosters whose IR status differs gets an `edit` of `ir`.

The pairing is a heuristic and is labelled one: a pair is strictly better when right (one
event, money preserved) and harmless when wrong (it is a delete plus a $0 add under
another name). Nothing downstream values a slot by who used to be in it.

ACCEPTED TRADES COUNT AS DONE. ESPN holds an accepted trade for a review window before it
moves anyone, so its rosters show the pre-trade teams in the meantime. The sync mirrors
the rosters ESPN WILL have (`EspnLeague.with_pending_trades`), not the ones it shows,
because mirroring the old ones reverts a trade both teams agreed to -- which the first
real sync did. A vetoed trade leaves the pending list and the next sync reverses it.
Unaccepted offers are ignored; they never reach ESPN's pending list.

APPLY ONLY WHEN CLEAN. Any unlinked team, any player who might be a mis-spelt projected
player, or a result `check_state` refuses makes the whole sync unappliable. All of it, or
none of it -- a half-applied three-team trade is a corrupt league with no single event to
undo.
"""
from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Mapping, Sequence

from ..league.events import DELETE, EDIT, RECORD, DraftLogError, Purchase
from ..league.state import Draft, DraftError, DraftState
from ..settings import get_settings, update_settings
from .client import EspnError, EspnLeague, RosterEntry, fetch_league
from .config import (
    EspnConfig, get_config, get_credentials, record_result, update_config,
)
from .identity import AMBIGUOUS, OFFPOOL, Match, PlayerMatcher, nba_lookup


@dataclass
class Proposal:
    ops: list[dict] = field(default_factory=list)
    changes: list[dict] = field(default_factory=list)
    problems: list[dict] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    #: person id -> ESPN name, for every rostered player with no projection.
    offpool: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Target:
    team: str
    espn_team_id: int
    entry: RosterEntry
    match: Match


def diff(state: DraftState, league: EspnLeague, config: EspnConfig,
         matcher: PlayerMatcher, *, name_of: Callable[[int], str] | None = None,
         min_bid: int = 1) -> Proposal:
    """What it would take to make our rosters equal ESPN's. Writes nothing."""
    out = Proposal()
    name_of = name_of or (lambda pid: f"player {pid}")
    team_names = list(state.teams)

    # -- teams: every ESPN team linked to exactly one of ours, and vice versa ---------
    local_of: dict[int, str] = {}
    for team in league.teams:
        name = config.team_map.get(team.team_id)
        if name is None:
            out.problems.append({
                "kind": "unlinked_team", "espn_team_id": team.team_id,
                "text": f"ESPN team “{team.name}” is not linked to a team here.",
            })
        elif name not in team_names:
            out.problems.append({
                "kind": "unlinked_team", "espn_team_id": team.team_id,
                "text": f"ESPN team “{team.name}” is linked to “{name}”, which is no "
                        f"longer a team here.",
            })
        else:
            local_of[team.team_id] = name
    seen: dict[str, int] = {}
    for team_id, name in local_of.items():
        if name in seen:
            out.problems.append({
                "kind": "unlinked_team", "espn_team_id": team_id,
                "text": f"Two ESPN teams are linked to “{name}”.",
            })
        seen[name] = team_id
    # Only when every ESPN team is linked: otherwise the same gap is reported twice, once
    # from each side.
    unlinked_here = [] if out.problems else [n for n in team_names if n not in seen]
    for name in unlinked_here:
        out.problems.append({
                "kind": "unlinked_team", "espn_team_id": None,
                "text": f"“{name}” is not linked to any ESPN team, so its roster cannot "
                        f"be mirrored.",
            })
    if out.problems:
        return out

    # -- players: every ESPN roster entry resolved to one of our ids ------------------
    target: dict[int, _Target] = {}
    for team in league.teams:
        for entry in team.roster:
            match = matcher.match(entry.player_id, entry.name)
            if match.kind == AMBIGUOUS:
                out.problems.append({
                    "kind": "ambiguous_player", "espn_player_id": entry.player_id,
                    "name": entry.name, "team": local_of[team.team_id],
                    "candidates": [
                        {"person_id": pid, "name": n} for pid, n in match.candidates
                    ],
                    "text": f"{entry.name} ({local_of[team.team_id]}) is not in the "
                            f"projections under that name, but "
                            + ", ".join(n for _, n in match.candidates)
                            + " is. Say whether it is the same player.",
                })
                continue
            if match.person_id in target:
                other = target[match.person_id]
                out.problems.append({
                    "kind": "duplicate_player", "espn_player_id": entry.player_id,
                    "text": f"{entry.name} and {other.entry.name} both resolve to the "
                            f"same projected player; one of them is linked wrongly.",
                })
                continue
            target[match.person_id] = _Target(
                local_of[team.team_id], team.team_id, entry, match,
            )
            if match.kind == OFFPOOL:
                out.offpool[match.person_id] = entry.name
                out.notes.append({
                    "kind": "offpool", "name": entry.name,
                    "team": local_of[team.team_id], "person_id": match.person_id,
                })
    if out.problems:
        return out

    # -- the roster moves ------------------------------------------------------------
    current: dict[int, Purchase] = {p.person_id: p for p in state.purchases}

    def display(pid: int) -> str:
        return target[pid].entry.name if pid in target else name_of(pid)

    for team in team_names:
        local = state.teams[team].purchases
        departures = sorted(
            (p for p in local
             if p.person_id not in target or target[p.person_id].team != team),
            key=lambda p: (-p.price, p.event_id),
        )
        arrivals = sorted(
            (pid for pid, t in target.items()
             if t.team == team and (pid not in current or current[pid].team != team)),
            # Traded-in players first, dearest first -- the same dearest-to-dearest
            # pairing `Draft.trade` uses -- then free agents in name order.
            key=lambda pid: (
                (0, -current[pid].price, display(pid)) if pid in current
                else (1, 0, display(pid))
            ),
        )
        for slot, pid in zip(departures, arrivals):
            out.ops.append({
                "kind": EDIT, "event_id": slot.event_id,
                "person_id": pid, "ir": target[pid].entry.on_ir,
            })
        for slot in departures[len(arrivals):]:
            out.ops.append({"kind": DELETE, "event_id": slot.event_id})
        for pid in arrivals[len(departures):]:
            op = {"kind": RECORD, "person_id": pid, "team": team,
                  "price": _price_for(target[pid], league, min_bid)}
            if target[pid].entry.on_ir:
                op["ir"] = True
            out.ops.append(op)
        for p in local:
            t = target.get(p.person_id)
            if t is not None and t.team == team and p.ir != t.entry.on_ir:
                out.ops.append({"kind": EDIT, "event_id": p.event_id, "ir": t.entry.on_ir})

    out.changes = _describe(current, target, display)
    return out


def _price_for(target: _Target, league: EspnLeague, min_bid: int) -> int:
    """$0 for anything acquired in season; the real auction price for a draftee who has
    never left the team that bought him and is merely missing from our log."""
    if target.entry.acquisition != "DRAFT" or league.info.draft_type != "AUCTION":
        return 0
    pick = league.draft.get(target.entry.player_id)
    if pick is None or pick[0] != target.espn_team_id:
        return 0
    return pick[1] if pick[1] >= min_bid else 0


def _describe(current: Mapping[int, Purchase], target: Mapping[int, _Target],
              display: Callable[[int], str]) -> list[dict]:
    """Player movements as the screen should say them, trades grouped by team pair."""
    trades: dict[tuple[str, str], dict[str, list[str]]] = {}
    out: list[dict] = []
    for pid, t in target.items():
        cur = current.get(pid)
        name = display(pid)
        if cur is None:
            out.append({"kind": "add", "team": t.team, "players": [name],
                        "text": f"{t.team} added {name}"
                                + (" (to IR)" if t.entry.on_ir else "")})
        elif cur.team != t.team:
            pair = tuple(sorted((cur.team, t.team)))
            trades.setdefault(pair, {pair[0]: [], pair[1]: []})[t.team].append(name)
        elif cur.ir != t.entry.on_ir:
            verb = "moved {} to IR" if t.entry.on_ir else "activated {} from IR"
            out.append({"kind": "ir" if t.entry.on_ir else "activate", "team": t.team,
                        "players": [name], "text": f"{t.team} " + verb.format(name)})
    for pid, cur in current.items():
        if pid not in target:
            name = display(pid)
            out.append({"kind": "drop", "team": cur.team, "players": [name],
                        "text": f"{cur.team} dropped {name}"})
    for (a, b), gets in trades.items():
        sides = [f"{team} gets {', '.join(players)}" for team, players in gets.items()
                 if players]
        out.append({"kind": "trade", "teams": [a, b],
                    "players": gets[a] + gets[b],
                    "text": f"Trade {a} ↔ {b}: " + "; ".join(sides)})
    order = {"trade": 0, "drop": 1, "add": 2, "ir": 3, "activate": 3}
    return sorted(out, key=lambda c: (order[c["kind"]], c["text"]))


# -- the sync --------------------------------------------------------------------------

_sync_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_sync(draft: Draft, pool: Sequence[tuple[int, str]], *,
             apply: bool | None = None,
             fetch: Callable[..., EspnLeague] | None = None,
             nba: Callable[[str], int | None] | None = None) -> dict:
    """Fetch, diff, and -- when clean and asked to -- apply. Always returns a result dict
    for the screen, and never raises for anything ESPN did: the sync is an accelerator,
    and the rest of the tool must keep working when ESPN is down or a cookie expired.

    `apply=None` means "whatever the config's auto_apply says", which is what the
    background poll sends; the Apply button sends True.
    """
    config = get_config()
    if not config.configured:
        return {"status": "unconfigured"}

    with _sync_lock:
        result: dict = {
            "at": _now(),
            "league": {"id": config.league_id, "season": config.effective_season},
            "changes": [], "problems": [], "notes": [],
        }
        try:
            league = (fetch or fetch_league)(
                config.league_id, config.effective_season, get_credentials(),
            )
        except EspnError as exc:
            result.update(status="error", message=str(exc))
            record_result(result)
            return result
        result["league"]["name"] = league.name
        pending_notes = _pending_notes(league, config)
        league = league.with_pending_trades()

        names = dict(pool)
        offpool_names = config.offpool_names
        state = draft.state()
        matcher = PlayerMatcher(pool, config.player_map, nba or nba_lookup())
        settings = get_settings()
        proposal = diff(
            state, league, config, matcher,
            name_of=lambda pid: names.get(pid) or offpool_names.get(pid)
            or f"player {pid}",
            min_bid=settings.min_bid,
        )
        result.update(changes=proposal.changes, problems=proposal.problems,
                      notes=pending_notes + proposal.notes)

        if not proposal.problems and proposal.ops and not settings.draft_locked:
            proposal.problems.append({
                "kind": "draft_open",
                "text": "This league is in auction mode. A sync writes season "
                        "transactions, so it runs only in the season helper -- that keeps "
                        "the auction itself from ever depending on ESPN.",
            })
        if not proposal.problems and proposal.ops:
            try:
                draft.check_batch(proposal.ops)
            except (DraftError, DraftLogError) as exc:
                proposal.problems.append({
                    "kind": "illegal",
                    "text": f"ESPN's rosters are not a legal league under the settings "
                            f"here: {exc}. Check roster spots and IR slots in Settings.",
                })

        should_apply = config.auto_apply if apply is None else apply
        if proposal.problems:
            status = "blocked"
        elif not proposal.ops:
            status = "clean"
        elif not should_apply:
            status = "pending"
        else:
            _backup_once(draft)
            try:
                draft.apply_batch(proposal.ops, expected_version=state.version)
                status = "applied"
            except (DraftError, DraftLogError) as exc:
                proposal.problems.append({"kind": "illegal", "text": str(exc)})
                status = "blocked"

        # Kept even when nothing applied: a name we already roster is still a name. Only
        # written when it adds something, so a quiet poll does not rewrite the file.
        merged = {**config.offpool_names, **proposal.offpool}
        if merged != dict(config.offpool_names):
            update_config(offpool_names=merged)
        result.update(status=status, problems=proposal.problems,
                      applied=len(proposal.ops) if status == "applied" else 0)
        record_result(result)
        return result


def _pending_notes(league: EspnLeague, config: EspnConfig) -> list[dict]:
    """One line per accepted trade ESPN has not processed, for the panel to show."""
    names = {e.player_id: e.name for t in league.teams for e in t.roster}
    out = []
    for trade in league.pending:
        gets: dict[str, list[str]] = {}
        for player_id, source, dest in trade.moves:
            if dest is None:
                continue
            team = config.team_map.get(dest) or (league.team(dest).name
                                                 if league.team(dest) else str(dest))
            gets.setdefault(team, []).append(names.get(player_id, f"player {player_id}"))
        when = trade.process_date
        out.append({
            "kind": "pending_trade", "process_date": when,
            "text": "Counted as done: an accepted trade ESPN has not processed yet"
                    + (f" (due {when[:16].replace('T', ' ')} UTC)" if when else "")
                    + " -- " + "; ".join(f"{t} gets {', '.join(p)}" for t, p in gets.items()),
        })
    return out


def _backup_once(draft: Draft) -> None:
    """Copy the log aside before the FIRST sync ever writes to it.

    The log is append-only, so every later sync is recoverable by reading it; the one
    moment worth a copy is before an automated writer first touches the file everything
    derives from (section 3, "Before the first apply").
    """
    path = draft.log.path
    backup = path.with_name(path.stem + ".pre-espn-sync" + path.suffix)
    if path.exists() and not backup.exists():
        shutil.copyfile(path, backup)


# -- linking and setting up ----------------------------------------------------------

def _team_key(name: str) -> str:
    return " ".join(name.lower().split())


def suggest_links(league: EspnLeague, team_names: Sequence[str],
                  current: Mapping[int, str]) -> dict[int, str | None]:
    """A starting point for the link table: kept links, then exact names, then a unique
    prefix either way (the local names here were typed from ESPN's and some were cut
    short). A SUGGESTION -- nothing is stored until the operator saves it."""
    out: dict[int, str | None] = {}
    taken: set[str] = set()
    for team in league.teams:
        kept = current.get(team.team_id)
        if kept in team_names:
            out[team.team_id] = kept
            taken.add(kept)
    by_key = {_team_key(n): n for n in team_names}
    for team in league.teams:
        if team.team_id in out:
            continue
        key = _team_key(team.name)
        exact = by_key.get(key)
        if exact and exact not in taken:
            out[team.team_id] = exact
            taken.add(exact)
            continue
        prefix = [n for k, n in by_key.items() if n not in taken and len(min(k, key)) >= 6
                  and (k.startswith(key) or key.startswith(k))]
        out[team.team_id] = prefix[0] if len(prefix) == 1 else None
        if out[team.team_id]:
            taken.add(out[team.team_id])
    return out


def my_espn_team(league: EspnLeague, credentials: Mapping[str, str]) -> int | None:
    """The team the SWID cookie owns, when there is a cookie to ask with."""
    swid = (credentials.get("SWID") or "").strip().upper()
    if not swid:
        return None
    for team in league.teams:
        if swid in (o.upper() for o in team.owners):
            return team.team_id
    return None


def adopt_league(draft: Draft, league: EspnLeague,
                 credentials: Mapping[str, str]) -> list[str]:
    """Set this tool's league up FROM the ESPN league: team count, names, roster shape,
    budget, categories, and the links. Returns notes for the screen.

    Only on an EMPTY log. The log keys rosters by team name, so replacing the names of a
    league with purchases in it would orphan every one of them -- that is what renaming
    from the Rosters tab is for. A new season or a different league starts empty.
    """
    if draft.state().purchases:
        raise DraftError(
            "setting a league up from ESPN replaces every team name, so it only runs on "
            "an empty league; link the existing teams instead"
        )
    info = league.info
    names: list[str] = []
    for team in league.teams:
        name, n = team.name, 2
        while name in names:
            name, n = f"{team.name} ({n})", n + 1
        names.append(name)
    mine = my_espn_team(league, credentials)
    my_name = names[[t.team_id for t in league.teams].index(mine)] if mine else names[0]

    settings = get_settings()
    roster_spots = info.roster_spots or settings.roster_spots
    if info.bench_unlimited:
        # An unlimited bench makes the slot count a floor: size the league to the biggest
        # roster ESPN actually holds, or the first sync is refused as illegal.
        roster_spots = max([roster_spots] + [
            sum(not e.on_ir for e in t.roster) for t in league.teams
        ])
    changes: dict = {
        "teams": len(names), "team_names": names, "my_team": my_name,
        "roster_spots": roster_spots,
        "ir_slots": info.ir_slots,
        "contributors": min(info.starters or roster_spots, roster_spots),
        # Adopting is a SEASON-helper operation, and the season helper is always
        # post-draft (workspace.LOCKED). Before ESPN's draft the rosters are simply empty
        # and the sync brings them in once it has happened; an auction run in this tool
        # happens in the draft helper and arrives as a handoff instead.
        "draft_locked": True,
    }
    notes = []
    if info.budget:
        changes["budget"] = info.budget
    if "POINTS" in info.scoring_type.upper():
        notes.append(f"ESPN scores this league as {info.scoring_type}; this model is "
                     f"built for category leagues, so categories were left alone.")
    elif info.unsupported:
        notes.append("ESPN scores " + ", ".join(info.unsupported) + ", which this model "
                     "cannot; categories were left alone.")
    elif info.categories and len(info.categories) % 2 == 1:
        changes["categories"] = list(info.categories)
    elif info.categories:
        notes.append(f"ESPN scores {len(info.categories)} categories, an even count "
                     f"this model does not support; categories were left alone.")
    if sum(settings.position_minimums.values()) > changes["roster_spots"]:
        changes["position_minimums"] = {}
    if not mine:
        notes.append(f"Could not tell which team is yours without a SWID cookie; set "
                     f"“My team” in Settings (it is “{my_name}” for now).")
    update_settings(**changes)
    update_config(team_map={t.team_id: n for t, n in zip(league.teams, names)},
                  league_id=league.league_id or get_config().league_id)
    return notes
