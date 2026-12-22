"""The SEASON HELPER: the league after the auction -- rosters, waivers, the league board,
trades, the matchup sim, and the ESPN sync.

    .venv/bin/python -m uvicorn backend.fbb.api.season_app:app --port 8000

Its own process and its own store (`backend/data/season/`, see `workspace.py`), always
post-draft: a signing costs $0, trades are recorded, and an open slot is filled from the
wire in waiver order. A league starts one of two ways:

  * IMPORT A DRAFT from the draft helper (`POST /api/handoff`, `handoff.py`), or
  * SET IT UP FROM ESPN (`POST /api/espn/adopt`), and let the sync bring the rosters in.

LIVE PROJECTIONS. The projections here are the saved page updated with every game played
this season (`projections/live.py`), refetched in the background daily
(`api/live_projections.py`). The draft helper never does this.

NO AUCTION CODE ON THE READ PATH. `/api/league` is the rosters without the board -- no
punt ensemble, no walk-away curves -- and every tab with real analysis has its own endpoint
and its own error state, so one failing never blanks another.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .. import workspace

workspace.activate(workspace.SEASON)

from .. import handoff  # noqa: E402
from ..espn import config as espn_config  # noqa: E402
from ..espn.injuries import injuries_payload  # noqa: E402
from ..espn.sync import adopt_league, run_sync  # noqa: E402
from ..league.events import get_draft_log  # noqa: E402
from ..model.imputation import project_rosters  # noqa: E402
from ..pricing.board import static_board  # noqa: E402
from . import live_projections  # noqa: E402
from .games_left import games_left_by_player  # noqa: E402
from .players import actual_lines, actual_values, players_payload  # noqa: E402
from . import snapshot as snapshot_module  # noqa: E402
from .common import add_ledger_routes, draft, guard, mount_frontend, new_app  # noqa: E402
from .espn import (  # noqa: E402
    fetch_configured, league_payload, live_week, save_config_payload, standings_payload,
    status_payload,
)
from .full_strength import full_strength_payload  # noqa: E402
from .matchups import league_board_payload  # noqa: E402
from .pickups import Pickup, pickup_payload  # noqa: E402
from .predraft import SnapshotMissing, load_snapshot, snapshot_path  # noqa: E402
from .simulator import (  # noqa: E402
    SimRequest, simulate_payload, simulate_week_payload, simulator_setup,
)
from .snapshot import league_view  # noqa: E402
from .trades import Trade, healthy_stashes, trade_payload, validate_trade  # noqa: E402
from .waivers import waiver_payload  # noqa: E402
from .waivers_week import selectable_weeks, week_waiver_payload  # noqa: E402

app = new_app("Season Helper", workspace.SEASON, dev_port=5173,
              on_startup=live_projections.start)


# -- request bodies ------------------------------------------------------------

class TradeBody(BaseModel):
    """A proposed trade. Person ids, because that is what the rosters hand the UI."""

    team_a: str
    team_b: str
    a_sends: list[int] = Field(default_factory=list)
    b_sends: list[int] = Field(default_factory=list)


class SimulateBody(BaseModel):
    """One simulator run. `games` maps person_id (as a string, JSON keys are) to games."""

    team_a: str
    team_b: str
    games: dict[int, int]
    runs: int
    seed: int | None = None
    #: Team B's games, when the page sends each side's apart (a player can be on both
    #: lineups in a week a trade between them lands). Defaults to `games`.
    games_b: dict[int, int] | None = None
    #: Any ISO day of the week being played. With an ESPN league linked it picks the
    #: matchup period whose finished days are the starting score.
    week: str | None = None


class SimulateWeekBody(BaseModel):
    """Every pairing of one ESPN matchup period, on default lineups."""

    week: str | None = None
    runs: int = 1000


class PickupBody(BaseModel):
    """A proposed waiver pickup. `drop` is required only when the roster is full."""

    team: str
    add: int
    drop: int | None = None


class EspnConfigBody(BaseModel):
    """A partial edit of the ESPN link. Unset fields are left alone; `season: null`
    means "follow the current season"."""

    league_id: int | None = None
    season: int | None = None
    auto_apply: bool | None = None
    espn_s2: str | None = None
    swid: str | None = None
    clear_credentials: bool = False
    #: ESPN team id (a string, as JSON keys are) -> our team name, or null to unlink.
    team_map: dict[str, str | None] | None = None


class EspnSyncBody(BaseModel):
    """`apply: null` follows the saved auto-apply setting; the Apply button sends true."""

    apply: bool | None = None


class EspnResolveBody(BaseModel):
    """A human's answer for one ESPN name: this projected player, or `null` for "he is
    not in the projections"."""

    espn_player_id: int
    person_id: int | None = None


class HandoffBody(BaseModel):
    """A draft handoff bundle from the draft helper's Export.

    `dry_run` validates and summarises without writing -- the confirmation screen.
    `replace` must be true to import over a league that already has rosters.
    """

    bundle: dict
    dry_run: bool = False
    replace: bool = False


# -- the league ------------------------------------------------------------------

def _view(state, *, team: str | None = None) -> dict:
    return league_view(static_board(), state, team=team)


def _pool_ids() -> set[int]:
    return {p.person_id for p in static_board().scored.players}


@app.get("/api/league")
def read_league(team: str | None = None) -> dict:
    """Every roster, the league's settings and the history. The rosters tab's whole input,
    and what every roster mutation returns."""
    return guard(lambda: _view(draft().state(), team=team))


@app.post("/api/handoff")
def import_handoff(body: HandoffBody, team: str | None = None) -> dict:
    """Start this league from a finished draft. See `handoff.py` for what is checked.

    Dry run first, always, from the UI: the summary says how many teams and picks are
    coming and how many roster entries they replace, before anything is written.
    """
    def go():
        bundle = handoff.read_bundle(body.bundle)
        if body.dry_run:
            return {"preview": handoff.preview(bundle, get_draft_log(), _pool_ids())}
        result = handoff.apply(
            bundle, get_draft_log(), replace_existing=body.replace,
            pool_ids=_pool_ids(), predraft_path=snapshot_path(),
        )
        snapshot_module.invalidate()
        return {"imported": result, "league": _view(draft().state(), team=team)}

    return guard(go)


# -- analysis: each tab its own endpoint -------------------------------------------

@app.get("/api/matchups")
def read_matchups(team: str | None = None, full_strength: bool = False) -> dict:
    """The league board: all-pairs weekly matchup win probabilities. `full_strength`
    scores it with every IR player back (`full_strength.py`)."""
    board = static_board()
    if full_strength:
        return guard(lambda: full_strength_payload(board, draft().state(), team=team))
    return guard(lambda: league_board_payload(
        board, project_rosters(board, draft().state()), team=team
    ))


@app.get("/api/standings")
def read_standings() -> dict:
    """ESPN's divisions and records, and the playoff bracket today's seeds project, for
    the bottom of the League Board. Its own endpoint: ESPN down costs this panel only."""
    return guard(standings_payload)


@app.get("/api/waivers")
def read_waivers(
    team: str | None = None, limit: int | None = None, drop: int | None = None,
) -> dict:
    """Every free agent, scored as what he would add to ONE roster. `drop` (a person id)
    overrides the suggested drop on a full roster; see `waiver_payload`."""
    board = static_board()

    def go():
        out = waiver_payload(board, draft().state(), team=team, limit=limit, drop=drop)
        by_id = board.pool.by_id()
        games, week = games_left_by_player([by_id[r["person_id"]] for r in out["rows"]])
        for row in out["rows"]:
            row["games_left"] = games[row["person_id"]]
        out["week"] = week
        return out

    return guard(go)


@app.get("/api/waivers/week")
def read_week_waivers(team: str | None = None, drop: int | None = None,
                      week: str | None = None) -> dict:
    """Every free agent, scored as what he would do to ONE team's matchup in one ESPN
    period: its real opponent, its banked score and everybody's games left. `week` is any
    ISO date in the period, this one or a later one; omitted, the current one. See
    `waivers_week.py`. Needs an ESPN league linked, since that is where the matchup is."""
    board = static_board()

    def go():
        state = draft().state()
        day = date.fromisoformat(week) if week else None
        live, note = live_week(board, day, state=state)
        if live is None:
            raise ValueError(note or "link an ESPN league to score a week's matchup")
        return week_waiver_payload(board, state, live, team=team, drop=drop)

    return guard(go)


@app.get("/api/waivers/weeks")
def read_waiver_weeks() -> dict:
    """The matchups the waiver wire can be scored on: this week's and every later one.
    Empty, with ESPN's reason, when no league is linked."""
    board = static_board()

    def go():
        live, note = live_week(board, None)
        return {"weeks": selectable_weeks(live) if live else [], "note": note}

    return guard(go)


@app.get("/api/players")
def read_players() -> dict:
    """The Player Stats tab: every player's live per-game line, ranked, with his owner,
    his rank a week ago and his preseason line."""
    def go():
        from ..espn.matchups import cutoff

        from ..projections import live

        # A week before today's 8 AM day: the board as it stood that morning.
        week_ago = cutoff() - timedelta(days=7)
        board = static_board()
        rows = live.load_rows()
        actual = actual_lines(rows, board.pool.players)
        for pid, (rank, value) in actual_values(board.pool.players, actual).items():
            actual[pid].update(rank=rank, value=value)
        return players_payload(
            board, static_board(live=False), draft().state(),
            static_board(before=week_ago), week_ago=week_ago,
            actual=actual, season=live.current_season(),
        )

    return guard(go)


@app.get("/api/pool")
def read_pool() -> dict:
    """Every projected player's name, NBA team and positions, best first: the Trades tab's
    player search. No owner -- that comes from the rosters the page already holds, which
    every roster write refreshes, so a search can never show a stale owner. Cheap: the
    board is cached, and none of `/api/players`' three boards and live lines are built."""
    def go():
        board = static_board()
        return {"players": [
            {
                "person_id": player.person_id,
                "name": player.name,
                "team": player.team,
                "positions": list(player.positions),
            }
            for player in (board.scored.players[i] for i in board.order)
        ]}

    return guard(go)


@app.get("/api/projections")
def read_projections() -> dict:
    """Whether the projections are live-updated, and through which day's games."""
    return guard(lambda: live_projections.status_payload(static_board()))


@app.get("/api/predraft")
def read_predraft() -> dict:
    """The frozen pre-draft board, read from disk -- never recomputed. See `predraft.py`.
    A missing file is a 404 saying how to get one."""
    try:
        return load_snapshot()
    except SnapshotMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _trade(body: TradeBody, state) -> Trade:
    """The trade, with any healthy player stashed on the sender's IR marked to play for
    the receiver (`healthy_stashes`). ESPN is asked only when the trade moves someone on
    IR, so an ordinary trade never waits on it."""
    trade = Trade(team_a=body.team_a, team_b=body.team_b,
                  a_sends=tuple(body.a_sends), b_sends=tuple(body.b_sends))
    if any((o := state.owners.get(pid)) is not None and o.ir
           for pid in (*trade.a_sends, *trade.b_sends)):
        trade = replace(trade, activate=healthy_stashes(state, trade,
                                                        injuries_payload(_pool())))
    return trade


@app.post("/api/trade")
def analyse_trade(body: TradeBody, team: str | None = None) -> dict:
    """Score a proposed trade as a move of the whole league board. Writes nothing."""
    def go():
        state = draft().state()
        return trade_payload(static_board(), state, _trade(body, state), team=team)

    return guard(go)


@app.post("/api/trade/execute")
def execute_trade(body: TradeBody, team: str | None = None) -> dict:
    """Record a trade on the real rosters. Validated by the analyzer's own
    `validate_trade` first, so a refusal reads the same sentence whichever button was
    pressed; `Draft.trade` owns how the trade becomes log edits."""
    d = draft()

    def go():
        trade = _trade(body, d.state())
        validate_trade(static_board(), d.state(), trade)
        state = d.trade(trade.team_a, trade.team_b, trade.a_sends, trade.b_sends,
                        activate=trade.activate)
        return _view(state, team=team)

    return guard(go)


@app.post("/api/pickup")
def analyse_pickup(body: PickupBody, team: str | None = None) -> dict:
    """Score a proposed waiver pickup as a move of the whole league board. Writes nothing.
    Recording it is `/api/purchase` at $0, or `/api/edit` on the dropped player's entry."""
    pickup = Pickup(team=body.team, add=body.add, drop=body.drop)
    return guard(lambda: pickup_payload(static_board(), draft().state(), pickup, team=team))


@app.get("/api/simulator")
def read_simulator(week: str | None = None) -> dict:
    """Every team's lineup and each player's games in one week. With an ESPN league
    linked, the week is that ESPN matchup period, its pairings and its finished days."""
    board = static_board()

    def go():
        day = date.fromisoformat(week) if week else None
        state = draft().state()
        live, note = live_week(board, day, state=state)
        out = simulator_setup(board, state, week=day, live=live)
        out["espn_note"] = note
        return out

    return guard(go)


@app.post("/api/simulate")
def simulate(body: SimulateBody) -> dict:
    """Play one week of A against B, `runs` times, as box scores. Writes nothing."""
    board = static_board()
    request = SimRequest(team_a=body.team_a, team_b=body.team_b, games=body.games,
                         games_b=body.games_b, runs=body.runs, seed=body.seed)

    def go():
        state = draft().state()
        live, _ = live_week(board, date.fromisoformat(body.week) if body.week else None,
                            state=state)
        return simulate_payload(board, state, request, live)

    return guard(go)


@app.post("/api/simulate/week")
def simulate_week(body: SimulateWeekBody) -> dict:
    """Every real pairing of one ESPN matchup period, from its current score."""
    board = static_board()

    def go():
        state = draft().state()
        live, note = live_week(board, date.fromisoformat(body.week) if body.week else None,
                               state=state)
        if live is None:
            raise ValueError(note or "link an ESPN league to simulate its real matchups")
        return simulate_week_payload(board, state, live, body.runs)

    return guard(go)


# -- the ESPN sync ---------------------------------------------------------------
# Mirrors a real ESPN league's rosters into the log. See docs/espn-integration.md. The
# poll lives in the frontend, and nothing on the read path calls ESPN, so a dead cookie
# costs the sync and nothing else.

def _pool() -> list[tuple[int, str]]:
    return [(p.person_id, p.name) for p in static_board().scored.players]


@app.get("/api/espn")
def read_espn() -> dict:
    """The link, the last sync result and recent history. Never calls ESPN."""
    return status_payload()


@app.post("/api/espn/config")
def write_espn(body: EspnConfigBody) -> dict:
    return guard(lambda: save_config_payload(body.model_dump(exclude_unset=True)))


@app.post("/api/espn/league")
def read_espn_league() -> dict:
    """Fetch the linked league's teams for the link table. Writes nothing here."""
    return guard(lambda: league_payload(fetch_configured()))


@app.post("/api/espn/sync")
def sync_espn(body: EspnSyncBody) -> dict:
    """Fetch ESPN's rosters, diff them against the log, and apply the difference when it
    is clean and applying was asked for. Returns `changed` rather than a view; the
    frontend refetches only when something was written."""
    def go():
        result = run_sync(draft(), _pool(), apply=body.apply)
        return {
            "result": result,
            "status": status_payload(),
            "changed": result.get("status") == "applied",
        }

    return guard(go)


@app.post("/api/espn/resolve")
def resolve_espn_player(body: EspnResolveBody) -> dict:
    """Remember a human's answer for one name, so the sync stops asking."""
    def go():
        if body.person_id is not None and body.person_id not in dict(_pool()):
            raise ValueError(f"player {body.person_id} is not in the projections")
        config = espn_config.get_config()
        espn_config.update_config(player_map={
            **config.player_map, body.espn_player_id: body.person_id,
        })
        return status_payload()

    return guard(go)


@app.post("/api/espn/adopt")
def adopt_espn_league() -> dict:
    """Set an EMPTY league up from ESPN: teams, names, roster shape, budget, categories
    and links. The next sync then brings the rosters in."""
    d = draft()

    def go():
        notes = adopt_league(d, fetch_configured(), espn_config.get_credentials())
        snapshot_module.invalidate()
        return {"notes": notes, "status": status_payload()}

    return guard(go)


@app.get("/api/injuries")
def read_injuries() -> dict:
    """ESPN's OUT / DAY_TO_DAY / ... designation for every player that has one, by person
    id, for the tags beside player names. Its own call, cached for a few minutes, and an
    ESPN failure comes back as `error` with the last answer kept (`espn/injuries.py`)."""
    return guard(lambda: injuries_payload(_pool()))


# The ESPN link keys on our team names too, so it moves with a rename.
add_ledger_routes(app, _view, on_rename=espn_config.rename_team)
mount_frontend(app, "season")
