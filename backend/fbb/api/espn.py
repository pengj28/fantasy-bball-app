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

def live_week(board, day=None, *, state=None, now=None, fetch=None, scoreboard=None):
    """(LiveWeek or None, a sentence for the page or None).

    With `state` (the league log), games already FINAL on today's unfinished day join the
    finished days' lines (`live.edge_day_lines`), credited to the team that has the player
    in an active lineup slot today, by ESPN's own lineups (`started_by`): what ESPN will
    count for that day at 8 AM. A benched player's final is not counted.

    Games UNDER WAY become `LiveGame`s (`_live_games`), from the same roster read and
    ESPN's public scoreboard (`scoreboard` stands in for it in tests). If either read
    fails, nothing is marked tipped, and tonight is drawn as whole games, as it was before
    live games were read.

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
    live_games: tuple = ()
    tipped: frozenset[str] = frozenset()
    games_on = 0
    if state is not None and edge in data.period.days and edge not in data.finished:
        from ..espn.live_games import load_clocks
        from ..espn.matchups import load_day_roster, parse_lineups
        from ..projections import live as live_module
        from ..sim.schedule import TRICODE_ALIASES
        from .simulator import _placed

        edge_lines = live_module.edge_day_lines(now, board.pool.players)
        clocks = {}
        try:
            clocks = load_clocks(edge, fetch=scoreboard)
        except (OSError, ValueError) as exc:
            note = (f"ESPN's scoreboard could not be read ({exc}), so tonight's games "
                    f"under way are drawn as whole games.")
        started_clocks = [c for c in clocks.values() if c.started]
        games_on = sum(c.state == "in" for c in clocks.values())
        raw = None
        if edge_lines or started_clocks:
            try:
                raw = load_day_roster(config.league_id, config.effective_season,
                                      get_credentials(), opener=nba.dates[0], day=edge,
                                      fetch=fetch)
                starters = started_by(parse_lineups(raw), matcher, names)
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
        if raw is not None and started_clocks:
            tipped = frozenset(TRICODE_ALIASES.get(a, a) for c in started_clocks
                               for a in c.abbrevs)
            live_games = _live_games(board, raw, (edge - nba.dates[0]).days + 1, clocks,
                                     matcher, names, logged=set(edge_lines))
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
        tipped_today=tipped,
        live_games=live_games,
        games_on=games_on,
    ), note


def _live_games(board, raw, scoring_period: int, clocks, matcher,
                team_names: dict[int, str], *, logged: set[int]) -> tuple:
    """One `LiveGame` per player in an active ESPN slot tonight whose game has started
    and is not yet in the NBA's logs (`logged` holds those: their finals are already
    lines). A game ESPN calls over but the NBA has not logged is banked with nothing
    left to draw."""
    from ..espn.live_games import clock_for, minutes_left, parse_live_lines
    from ..espn.matchups import parse_lineups
    from .simulator import LiveGame

    lines = parse_live_lines(raw, scoring_period)
    pool = {p.person_id: p for p in board.pool.players}
    out = []
    for team_id, players in parse_lineups(raw).items():
        if team_id not in team_names:
            continue
        for espn_id, name in players:
            line = lines.get(espn_id)
            clock = clock_for(line, clocks) if line is not None else None
            if clock is None or not clock.started:
                continue
            pid = matcher.match(espn_id, name).person_id
            if pid in logged:
                continue
            player = pool.get(pid)
            mpg = player.mpg if player is not None else 0.0
            left = 0.0 if line.out_tonight else minutes_left(mpg, line.minutes, clock)
            status = "Final" if clock.state == "post" else clock.detail
            out.append(LiveGame(
                person_id=pid, name=name, team=team_names[team_id], line=line.line,
                minutes=line.minutes, minutes_left=left,
                rest=left / mpg if mpg > 0 else 0.0,
                status=f"{status} · out" if line.out_tonight else status,
            ))
    return tuple(out)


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


# -- the League Board's standings and playoff bracket ------------------------------------

def standings_payload(*, fetch=None, nba_dates=None) -> dict:
    """ESPN's divisions and records, and the playoff bracket today's seeds project.

    ESPN team ids are put beside OUR team names (`team` on every row; None if unlinked),
    because the bracket's win probabilities come from the League Board's grid, which the
    page indexes by our names. The probabilities themselves are worked out on the page,
    from whichever board it is showing, so picking winners costs no request.

    `nba_dates` (the NBA schedule's game days) dates each round; without them the rounds
    are numbered only. Raises `EspnError`/`ValueError` with a sentence for the screen.
    """
    from ..espn.matchups import parse_schedule
    from ..espn.standings import bracket_rounds, load_standings_raw, parse_standings, \
        round_periods

    config = get_config()
    if not config.configured:
        return {"configured": False}
    raw, note = load_standings_raw(config.league_id, config.effective_season,
                                   get_credentials(), fetch=fetch)
    standings = parse_standings(raw)
    names = config.team_map
    me = get_settings().my_team

    def row(t) -> dict:
        o, d = t.overall, t.division
        return {
            "espn_team_id": t.team_id,
            "name": t.name,
            "abbrev": t.abbrev,
            "team": names.get(t.team_id),
            "is_me": names.get(t.team_id) == me,
            "seed": t.seed if t.seed != 999 else None,
            "wins": o.wins, "losses": o.losses, "ties": o.ties,
            "pct": o.percentage,
            "games_back": o.games_back,
            "streak": f"{o.streak_type[:1]}{o.streak_length}" if o.streak_type else "",
            "division_record": f"{d.wins}-{d.losses}-{d.ties}",
            "in_playoffs": t.seed <= standings.playoff_teams,
        }

    by_division = {d: [] for d, _ in standings.divisions}
    for t in standings.teams:
        by_division[t.division_id].append(row(t))

    field = standings.seeded()
    seed_team = {t.seed: t.team_id for t in field}

    # Round dates, best effort: the same ESPN calendar the Matchup sim uses.
    periods = {}
    if nba_dates is None:
        from ..sim.schedule import ScheduleUnavailable, load_schedule
        try:
            nba_dates = load_schedule().dates
        except ScheduleUnavailable:
            nba_dates = None
    if nba_dates:
        schedule = parse_schedule(raw, nba_dates[0], nba_dates)
        if schedule is not None:
            periods = {p.number: p for p in schedule.periods}

    rounds = bracket_rounds(len(field))
    winners: dict[str, int] = {}          # match id -> winning seed, where ESPN says
    out_rounds = []
    for number, matches in enumerate(rounds, start=1):
        label = ("Final" if number == len(rounds)
                 else "Semifinals" if number == len(rounds) - 1 else f"Round {number}")
        spans = [periods[p] for p in round_periods(standings, number) if p in periods]
        out_matches = []
        for match in matches:
            seeds = [s.get("seed") or winners.get(s.get("from")) for s in match["slots"]]
            winner = None
            if all(seeds):
                won = standings.decided.get(frozenset(seed_team[s] for s in seeds))
                winner = next((s for s in seeds if seed_team[s] == won), None)
            if winner is not None:
                winners[match["id"]] = winner
            out_matches.append({**match, "winner": winner})
        out_rounds.append({
            "round": number,
            "label": label,
            "periods": list(round_periods(standings, number)),
            "start": spans[0].start.isoformat() if spans else None,
            "end": spans[-1].end.isoformat() if spans else None,
            "matches": out_matches,
        })

    return {
        "configured": True,
        "note": note,
        "divisions": [
            {"id": d, "name": name, "teams": by_division[d]}
            for d, name in standings.divisions if by_division[d]
        ],
        "playoffs": {
            "teams": len(field),
            "started": standings.current_period > standings.regular_periods,
            "regular_periods": standings.regular_periods,
            "current_period": standings.current_period,
            "reseed": standings.reseed,
            "seeding_rule": standings.seeding_rule,
            "seeds": [row(t) for t in field],
            "rounds": out_rounds,
        },
    }
