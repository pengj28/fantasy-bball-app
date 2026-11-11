"""Payloads for the ESPN sync panel on the Rosters tab. Routes live in `app.py`.

NOTHING IN THE READ PATH DEPENDS ON THIS. `/api/snapshot` never calls ESPN; a sync is its
own request, made by a poll the frontend runs, and every ESPN failure comes back as a
result with `status: "error"` and a sentence rather than as an HTTP error. So when ESPN is
down or a cookie has expired the tool works exactly as it did before the sync existed,
and manual entry is untouched (docs/espn-integration.md section 0).
"""
from __future__ import annotations

from datetime import date

from ..espn.client import EspnLeague, fetch_league
from ..espn.config import (
    default_season, get_config, get_credentials, save_credentials, update_config,
)
from ..espn.sync import my_espn_team, suggest_links
from ..settings import get_settings


def status_payload() -> dict:
    config = get_config()
    creds = get_credentials()
    return {
        "configured": config.configured,
        "league_id": config.league_id,
        "season": config.season,
        "effective_season": config.effective_season,
        "default_season": default_season(),
        "auto_apply": config.auto_apply,
        # Whether cookies are stored -- never the cookies themselves. The page has no
        # reason to hold them once they are saved.
        "has_credentials": bool(creds.get("espn_s2") and creds.get("SWID")),
        "team_map": {str(k): v for k, v in config.team_map.items()},
        "decided_players": len(config.player_map),
        "last": config.last,
        "history": list(config.history),
    }


def save_config_payload(body: dict) -> dict:
    """Partial edit. A changed league or season drops the team links and player
    decisions, because ESPN team ids are only unique within one league-season."""
    config = get_config()
    changes: dict = {}
    if "league_id" in body:
        league_id = body["league_id"]
        changes["league_id"] = int(league_id) if league_id not in (None, "") else None
    if "season" in body:
        season = body["season"]
        changes["season"] = int(season) if season not in (None, "") else None
    if "auto_apply" in body and body["auto_apply"] is not None:
        changes["auto_apply"] = bool(body["auto_apply"])
    if "team_map" in body and body["team_map"] is not None:
        names = set(get_settings().team_names)
        changes["team_map"] = {
            int(k): v for k, v in body["team_map"].items() if v and v in names
        }

    moved = (
        changes.get("league_id", config.league_id) != config.league_id
        or changes.get("season", config.season) != config.season
    )
    if moved and "team_map" not in changes:
        changes["team_map"] = {}
    if moved:
        changes.update(player_map={}, last=None, history=(), moves=())
    if changes:
        update_config(**changes)

    if body.get("clear_credentials"):
        save_credentials(None, None)
    elif body.get("espn_s2") or body.get("swid"):
        current = get_credentials()
        save_credentials(body.get("espn_s2") or current.get("espn_s2"),
                         body.get("swid") or current.get("SWID"))
    return status_payload()


def fetch_configured() -> EspnLeague:
    config = get_config()
    if not config.configured:
        raise ValueError("no ESPN league is linked yet; enter its league id first")
    return fetch_league(config.league_id, config.effective_season, get_credentials())


def league_payload(league: EspnLeague) -> dict:
    """ESPN's teams beside ours, with suggested links, for the link table."""
    config = get_config()
    settings = get_settings()
    links = suggest_links(league, settings.team_names, config.team_map)
    mine = my_espn_team(league, get_credentials())
    info = league.info
    return {
        "name": league.name,
        "league_id": league.league_id,
        "season": league.season,
        "teams": [
            {
                "espn_team_id": t.team_id,
                "name": t.name,
                "abbrev": t.abbrev,
                "players": len(t.roster),
                "linked": config.team_map.get(t.team_id),
                "suggested": links.get(t.team_id),
                "mine": t.team_id == mine,
            }
            for t in league.teams
        ],
        "info": {
            "teams": len(league.teams),
            "roster_spots": info.roster_spots,
            "starters": info.starters,
            "ir_slots": info.ir_slots,
            "draft_type": info.draft_type,
            "budget": info.budget,
            "scoring_type": info.scoring_type,
            "categories": list(info.categories),
            "unsupported": list(info.unsupported),
            "drafted": bool(league.draft),
        },
        # What would block a straight mirror under the settings here, said up front so a
        # different league's shape is visible before the first sync refuses it.
        "mismatches": _mismatches(league),
    }


def _mismatches(league: EspnLeague) -> list[str]:
    settings = get_settings()
    info = league.info
    out = []
    if len(league.teams) != settings.teams:
        out.append(f"ESPN has {len(league.teams)} teams; this league has {settings.teams}.")
    if info.roster_spots and info.roster_spots != settings.roster_spots:
        out.append(f"ESPN rosters {info.roster_spots} non-IR players; this league is set "
                   f"to {settings.roster_spots}.")
    if info.ir_slots != settings.ir_slots:
        out.append(f"ESPN gives {info.ir_slots} IR slots; this league is set to "
                   f"{settings.ir_slots}.")
    if info.categories and not info.unsupported and \
            set(info.categories) != set(settings.categories):
        out.append("ESPN scores a different set of categories than this league is set to.")
    return out


# -- the Matchup sim's live week ---------------------------------------------------------

def live_week(board, day=None, *, state=None, now=None, fetch=None):
    """(LiveWeek or None, a sentence for the page or None).

    With `state` (the league log), games already FINAL on today's unfinished day join the
    finished days' lines (`live.edge_day_lines`), credited to the team that has the player
    in an active lineup slot today, by ESPN's own lineups (`started_by`): what ESPN will
    count for that day at 8 AM. A benched player's final is not counted.

    None whenever there is no link, no NBA schedule cache to date the days with, or ESPN
    cannot be reached with nothing cached -- and then the simulator works exactly as it
    did without ESPN. Never raises for anything ESPN did.
    """
    from ..espn.client import EspnError
    from ..espn.identity import PlayerMatcher
    from ..espn.matchups import load_week
    from ..espn import sync as sync_module
    from ..sim.schedule import ScheduleUnavailable, load_schedule
    from .simulator import LiveWeek, Move

    config = get_config()
    if not config.configured:
        return None, None
    try:
        nba = load_schedule()
    except ScheduleUnavailable:
        return None, ("ESPN matchups need the NBA schedule cache to date their days: "
                      "run backend/scripts/fetch_schedule.py.")
    try:
        data = load_week(
            config.league_id, config.effective_season, get_credentials(),
            opener=nba.dates[0], game_days=nba.dates, day=day, now=now, fetch=fetch,
        )
    except (EspnError, OSError, ValueError) as exc:
        return None, f"ESPN matchups unavailable: {exc}"
    if data is None:
        return None, ("ESPN's matchup calendar could not be worked out for this league, "
                      "so weeks are plain Monday-Sunday.")

    names = config.team_map
    pairs = tuple(
        (names[h], names[a]) for h, a in data.period.pairs if h in names and a in names
    )
    pool = [(p.person_id, p.name) for p in board.scored.players]
    matcher = PlayerMatcher(pool, config.player_map, sync_module.nba_lookup())
    lines: dict[str, list] = {}
    for iso, teams in data.lines.items():
        for team_id, rows in teams.items():
            if team_id not in names:
                continue
            for row in rows:
                match = matcher.match(row["espn_id"], row["name"])
                lines.setdefault(names[team_id], []).append(
                    (iso, match.person_id, row["name"], tuple(row["line"]))
                )
    from ..espn.matchups import cutoff
    edge = cutoff(now)
    moves = []
    for m in config.moves:
        try:
            moves.append(Move(
                person_id=int(m["person_id"]), name=str(m["name"]), kind=str(m["kind"]),
                effective=date.fromisoformat(m["effective"]),
                before=(m["before"]["team"], bool(m["before"]["ir"])),
                after=(m["after"]["team"], bool(m["after"]["ir"])),
            ))
        except (KeyError, TypeError, ValueError):
            continue          # a hand-edited or older file: the sim runs without that move
    note = None
    if state is not None and edge in data.period.days and edge not in data.finished:
        from ..espn.matchups import load_lineups
        from ..projections import live as live_module
        from .simulator import _placed

        edge_lines = live_module.edge_day_lines(now, board.pool.players)
        if edge_lines:
            try:
                active = load_lineups(config.league_id, config.effective_season,
                                      get_credentials(), opener=nba.dates[0], day=edge,
                                      fetch=fetch)
                starters = started_by(active, matcher, names)
            except (EspnError, OSError, ValueError) as exc:
                # Every rostered man off IR, benched or not: an overcount of the bench
                # beats dropping every starter's final until 8 AM.
                placed = _placed(state, moves, edge)
                starters = {pid: o.team for pid, o in placed.owners.items() if not o.ir}
                note = (f"ESPN's lineups for today could not be read ({exc}), so tonight's "
                        f"finals count for benched players too until 8 AM.")
            names_by_id = {p.person_id: p.name for p in board.pool.players}
            for pid, line in edge_lines.items():
                team = starters.get(pid)
                if team is not None:
                    lines.setdefault(team, []).append(
                        (edge.isoformat(), pid, names_by_id.get(pid, str(pid)), line)
                    )
    done_today: frozenset[str] = frozenset()
    if edge in data.period.days and edge not in data.finished:
        from ..projections import live as live_module
        from ..sim.schedule import TRICODE_ALIASES

        done_today = frozenset(TRICODE_ALIASES.get(t, t) for t in live_module.teams_done(edge))
    return LiveWeek(
        number=data.period.number,
        days=tuple(data.period.days),
        finished=frozenset(data.finished),
        inferred=data.period.inferred,
        pairs=pairs,
        lines={k: tuple(v) for k, v in lines.items()},
        periods=tuple((p.number, p.start, p.end, p.inferred) for p in data.schedule.periods),
        cutoff=edge,
        moves=tuple(moves),
        done_today=done_today,
    ), note


def started_by(active: dict[int, list[tuple[int, str]]], matcher,
               team_names: dict[int, str]) -> dict[int, str]:
    """person_id -> the team that has him in an ACTIVE slot today, from ESPN's lineups
    (`matchups.load_lineups`). A benched or IR man is not in it, so his final does not
    count, as ESPN will not count it. Keyed on ESPN's slot rather than the league log's
    owner, so it is also right for a player ESPN has moved today."""
    out = {}
    for team_id, players in active.items():
        if team_id not in team_names:
            continue
        for espn_id, name in players:
            pid = matcher.match(espn_id, name).person_id
            if pid is not None:
                out[pid] = team_names[team_id]
    return out
