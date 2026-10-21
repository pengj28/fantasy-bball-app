"""The localhost API. One read endpoint, and mutations that all return the same thing.

Single user, one client, one machine (section 15) -- so there are NO WebSockets and no
realtime infrastructure anywhere in here. "Live update" is: submit a purchase, the
backend re-derives, the one screen re-renders. Every mutation therefore returns the FULL
snapshot rather than an acknowledgement, which collapses the round trip that matters most
(the one you make while the room is still bidding) from two to one.

ERRORS ARE THE UI. `DraftError` already says things like "Team 2 cannot bid $28: $25 left
with 3 spots to fill, so the most they can spend on one player is $23". That sentence is
more useful on screen than any code the API could invent, so domain errors are passed
through verbatim as 400s and the frontend just displays the string.

WHAT IS DELIBERATELY NOT ENFORCED HERE. Position eligibility is advice, never a refusal
(section 9.1) -- the real auction lets you buy whoever you want and sort the lineup out
later. Gaps are surfaced in the snapshot's `uncovered_positions`; they never block a POST.
That now holds for position MAXIMUMS too: the `C: 3` cap that used to refuse a purchase is
gone, and with it the per-row `blocked_by` field and the resolver this module passed down
to `validate_purchase`.

INJURED RESERVE HAS NO ENDPOINT OF ITS OWN, and that is deliberate rather than lazy.
Parking a player on IR is an amendment to a roster entry, so it rides `POST /api/edit` as
`{event_id, ir}` and inherits edit-any's full replay-and-recheck, the undo stack and the
export/import path. A dedicated route would have had to reimplement each of those to say
the same thing.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Sequence

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..espn import config as espn_config
from ..espn.client import EspnError
from ..espn.sync import adopt_league, run_sync
from ..league.events import DraftLogError, get_draft_log
from ..league.state import Draft, DraftError, check_state, derive
from ..model.imputation import project_rosters
from ..projections.overrides import OverrideError
from ..pricing.board import static_board
from ..settings import get_settings, reset_settings, update_settings
from . import snapshot as snapshot_module
from .espn import (
    fetch_configured, league_payload, live_week, save_config_payload, status_payload,
)
from .matchups import league_board_payload
from .pickups import Pickup, pickup_payload
from .predraft import SnapshotMissing, load_snapshot
from .simulator import SimRequest, simulate_payload, simulate_week_payload, simulator_setup
from .snapshot import snapshot
from .trades import Trade, trade_payload, validate_trade
from .waivers import waiver_payload

app = FastAPI(title="Fantasy Basketball Auction Engine", version="0.5.0")

# The frontend is served by Vite on another port during development. This is a
# single-user tool bound to localhost; there is no cross-origin threat model here
# because there is no remote origin and no auth to steal.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# -- request bodies ------------------------------------------------------------

class PurchaseBody(BaseModel):
    person_id: int
    team: str
    price: int = Field(ge=0)


class EditBody(BaseModel):
    """An amendment to one roster entry. Every field is optional; None means "leave it".

    `ir` is how a player is moved to injured reserve (`true`) and activated again
    (`false`). `None` leaves their current status alone, which is what makes a plain price
    correction on an IR'd player keep him there.
    """

    event_id: int
    person_id: int | None = None
    team: str | None = None
    price: int | None = None
    ir: bool | None = None


class EditsBody(BaseModel):
    """Several amendments applied as one: checked together, written together."""

    edits: list[EditBody]


class SettingsBody(BaseModel):
    """Partial settings edit. Unknown fields are rejected by `update_settings`, not
    silently ignored -- a typo'd setting that quietly no-ops is exactly the bug that
    only shows itself under draft pressure."""

    model_config = {"extra": "allow"}


class RenameBody(BaseModel):
    """Rename one team. `team` is its CURRENT name, which is also its key in the log."""

    team: str
    name: str


class ImportBody(BaseModel):
    text: str


class TradeBody(BaseModel):
    """A proposed trade. Person ids, because that is what the board hands the UI."""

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
    #: Any ISO day of the week being played. With an ESPN league linked it picks the
    #: matchup period whose finished days are the starting score.
    week: str | None = None


class SimulateWeekBody(BaseModel):
    """Every pairing of one ESPN matchup period, on default lineups."""

    week: str | None = None
    runs: int = 1000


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


class PickupBody(BaseModel):
    """A proposed waiver pickup. `drop` is required only when the roster is full."""

    team: str
    add: int
    drop: int | None = None


# -- helpers -------------------------------------------------------------------

def _draft() -> Draft:
    return Draft(get_draft_log())


def _view(state, *, team: str | None = None, locked: Sequence[str] = (),
          use_cache: bool = True) -> dict:
    return snapshot(
        static_board(), state, team=team, locked=tuple(locked), use_cache=use_cache
    )


def _guard(fn, *args, **kwargs):
    """Domain errors become 400s carrying their own message. Everything else is a bug
    and should keep its 500, because swallowing it would hide it mid-draft.

    CALL THIS WITH A LAMBDA, not with an already-computed value. `_guard(_view,
    _draft().state())` evaluates the state BEFORE `_guard` is ever entered, so a
    `DraftError` raised while deriving it sails straight past this try/except and
    becomes an opaque 500. That mattered most on `/api/snapshot`: a log the league
    settings no longer fit -- a renamed team, say -- blanked the whole screen with no
    message instead of printing the domain error's own sentence, which already explains
    exactly what is wrong.
    """
    try:
        return fn(*args, **kwargs)
    except (DraftError, DraftLogError, OverrideError, EspnError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


# -- the one read endpoint -----------------------------------------------------

@app.get("/api/snapshot")
def read_snapshot(team: str | None = None, locked: str = "") -> dict:
    """Board, teams, standings, strengths, history and both rates, in one payload.

    `locked` is a comma-separated punt lock ("ft_pct,tov"). It filters the strategy menu
    to builds whose punt set is a SUPERSET of the lock, which is the same mechanism the
    ensemble uses rather than an override layered on top.
    """
    keys = tuple(c.strip() for c in locked.split(",") if c.strip())
    return _guard(lambda: _view(_draft().state(), team=team, locked=keys))


@app.post("/api/preview")
def preview(body: PurchaseBody, team: str | None = None) -> dict:
    """What-if: the whole view as it WOULD be, without touching the log (section 9.3).

    Because every downstream piece reads a `DraftState`, overlaying one answers the
    question for the board, the standings, the strengths panel and the budgets at once,
    with no preview-specific code path anywhere. This is also the natural UI face of the
    willingness-to-pay curve: type a price, see what it costs you.
    """
    state = _guard(
        lambda: _draft().preview(body.person_id, body.team, body.price)
    )
    # Never cached: an overlaid state carries the REAL log's version, so a memo entry
    # would serve this hypothetical board to the next genuine read.
    return _guard(lambda: _view(state, team=team, use_cache=False))


# -- post-draft analysis -------------------------------------------------------
# SEPARATE ENDPOINTS, DELIBERATELY. Section 9.2's "one snapshot" rule is about the
# draft-day screen, where splitting the panels meant running the ensemble twice and the
# pool pipeline three times per refresh. These are post-draft tools on their own tab,
# and folding them into the snapshot would put code that nobody needs during the auction
# on the critical path of the one request that has to work on the night. They also cost
# a fraction of a snapshot: the projection is a loop over the league's teams and the
# contributions matrix is already cached, so there is no pipeline here to run twice.


@app.get("/api/matchups")
def read_matchups(team: str | None = None) -> dict:
    """The league board: all-pairs weekly matchup win probabilities.

    Mid-draft this is a forecast -- every team is filled to nine by imputation -- so the
    payload carries its own real/imputed counts rather than presenting a projection as a
    standing.
    """
    board = static_board()
    return _guard(lambda: league_board_payload(
        board, project_rosters(board, _draft().state()), team=team
    ))


@app.get("/api/waivers")
def read_waivers(
    team: str | None = None, limit: int | None = None, drop: int | None = None,
) -> dict:
    """Every undrafted player, scored as what he would add to ONE roster.

    Its own endpoint for the same reason `/api/matchups` is: this is a post-draft tool on
    its own tab, and folding it into the snapshot would put work nobody needs during an
    auction on the critical path of the one request that has to work on the night.

    NOT GATED ON `draft_locked`. The lock changes what the UI leads with, not what the
    backend will answer -- "who is left and what would they do for me" is a legitimate
    question mid-draft too, and refusing it would make the tab break rather than inform.

    `drop` (a person id) overrides the suggested drop on a full roster; see
    `waiver_payload`.
    """
    board = static_board()
    return _guard(lambda: waiver_payload(
        board, _draft().state(), team=team, limit=limit, drop=drop
    ))


@app.get("/api/predraft")
def read_predraft() -> dict:
    """The frozen pre-draft board, read from disk -- never recomputed. See `predraft.py`.

    A missing file is a 404 carrying the command that makes one, so the tab can say how
    to fix itself rather than show a bare error.
    """
    try:
        return load_snapshot()
    except SnapshotMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/trade")
def analyse_trade(body: TradeBody, team: str | None = None) -> dict:
    """Score a proposed trade as a move of the whole league board.

    A POST because the proposal is a body, not because anything is written: like the
    what-if preview, this leaves no trace in the log and never touches the snapshot memo.
    """
    board = static_board()
    trade = Trade(
        team_a=body.team_a,
        team_b=body.team_b,
        a_sends=tuple(body.a_sends),
        b_sends=tuple(body.b_sends),
    )
    return _guard(lambda: trade_payload(board, _draft().state(), trade, team=team))


@app.get("/api/simulator")
def read_simulator(week: str | None = None) -> dict:
    """Every team's lineup and each player's games in one week.

    `week` is any ISO date in the week; absent, the week containing today (or the next
    one with games). Without a schedule cache the days come back unknown and the page
    falls back to hand-set games rather than failing.

    With an ESPN league linked, the week is that ESPN matchup period: its real pairings,
    its real length, and its finished days as box scores. `espn_note` says why not when
    that could not be had, and the page falls back to plain weeks.
    """
    board = static_board()

    def go():
        day = date.fromisoformat(week) if week else None
        live, note = live_week(board, day)
        out = simulator_setup(board, _draft().state(), week=day, live=live)
        out["espn_note"] = note
        return out

    return _guard(go)


@app.post("/api/simulate")
def simulate(body: SimulateBody) -> dict:
    """Play one week of A against B, `runs` times, as box scores. Writes nothing.

    With an ESPN league linked, both sides start from their finished-day totals and
    `games` counts only the days left."""
    board = static_board()
    request = SimRequest(
        team_a=body.team_a, team_b=body.team_b, games=body.games,
        runs=body.runs, seed=body.seed,
    )
    def go():
        live, _ = live_week(board, date.fromisoformat(body.week) if body.week else None)
        return simulate_payload(board, _draft().state(), request, live)

    return _guard(go)


@app.post("/api/simulate/week")
def simulate_week(body: SimulateWeekBody) -> dict:
    """Every real pairing of one ESPN matchup period, from its current score. Needs a
    linked league; writes nothing."""
    board = static_board()

    def go():
        live, note = live_week(board, date.fromisoformat(body.week) if body.week else None)
        if live is None:
            raise ValueError(note or "link an ESPN league to simulate its real matchups")
        return simulate_week_payload(board, _draft().state(), live, body.runs)

    return _guard(go)


# -- mutations -----------------------------------------------------------------

@app.post("/api/pickup")
def analyse_pickup(body: PickupBody, team: str | None = None) -> dict:
    """Score a proposed waiver pickup as a move of the whole league board.

    Writes nothing, like `/api/trade`. Recording it is the ordinary `/api/purchase` at $0
    into an open slot, or `/api/edit` with `person_id` on the dropped player's entry --
    the same state this analysis built, so the two cannot disagree.
    """
    board = static_board()
    pickup = Pickup(team=body.team, add=body.add, drop=body.drop)
    return _guard(lambda: pickup_payload(board, _draft().state(), pickup, team=team))


@app.post("/api/trade/execute")
def execute_trade(body: TradeBody, team: str | None = None) -> dict:
    """Record a trade on the real rosters. The analysis above it never writes; this does.

    Validated by the analyzer's own `validate_trade` first, so a refusal reads the same
    sentence -- with player names -- whichever button was pressed. `Draft.trade` then owns
    how the trade becomes log edits and the league-rule check of the result; see its
    docstring for why paired legs swap players between slots rather than moving slots.
    """
    board = static_board()
    draft = _draft()
    trade = Trade(
        team_a=body.team_a,
        team_b=body.team_b,
        a_sends=tuple(body.a_sends),
        b_sends=tuple(body.b_sends),
    )

    def go():
        validate_trade(board, draft.state(), trade)
        state = draft.trade(trade.team_a, trade.team_b, trade.a_sends, trade.b_sends)
        return _view(state, team=team)

    return _guard(go)



@app.post("/api/purchase")
def record_purchase(body: PurchaseBody, team: str | None = None) -> dict:
    draft = _draft()
    return _guard(
        lambda: _view(
            draft.record(body.person_id, body.team, body.price),
            team=team,
        )
    )


@app.post("/api/rename")
def rename_team(body: RenameBody, team: str | None = None) -> dict:
    """Rename a team and move its recorded picks with it.

    NOT a settings edit, though it changes a setting. `update_settings(team_names=...)`
    on its own orphans every purchase the team already owns -- the log keys rosters by
    name -- so the rename and the log rewrite are one operation in `Draft.rename_team`.

    The view is returned for the RENAMED team when the caller was looking at the old
    name, so the page does not jump back to another roster on a rename.
    """
    draft = _draft()

    def go():
        state = draft.rename_team(body.team, body.name)
        # The ESPN link keys on our team name too, so it moves with the rename.
        espn_config.rename_team(body.team, body.name.strip())
        viewing = body.name.strip() if team == body.team else team
        return _view(state, team=viewing)

    return _guard(go)


@app.post("/api/undo")
def undo(team: str | None = None) -> dict:
    draft = _draft()
    return _guard(lambda: _view(draft.undo(), team=team))


@app.post("/api/edit")
def edit(body: EditBody, team: str | None = None) -> dict:
    """Amend ANY past purchase, not just the last one -- including its IR status.

    Without this the only way to fix a mis-typed price three picks back is to undo the
    three good entries after it, mid-auction, while the room keeps bidding. Post-draft it
    is also the injured-reserve toggle; see `EditBody`.
    """
    draft = _draft()
    return _guard(lambda: _view(
        draft.edit(
            body.event_id,
            person_id=body.person_id, team=body.team, price=body.price, ir=body.ir,
        ),
        team=team,
    ))


@app.post("/api/edits")
def edit_many(body: EditsBody, team: str | None = None) -> dict:
    """Amend several purchases ATOMICALLY: the whole result is checked once, then all of
    it is written in one append.

    This is what reverses a recorded trade. Restoring its legs one `/api/edit` at a time
    would be refused at the first step, because halfway back the same player is on two
    rosters -- the same reason the trade itself is one operation.
    """
    draft = _draft()
    edits = [
        {k: v for k, v in e.model_dump().items() if v is not None or k == "event_id"}
        for e in body.edits
    ]
    return _guard(lambda: _view(draft.edit_many(edits), team=team))


@app.post("/api/delete")
def delete(body: EditBody, team: str | None = None) -> dict:
    draft = _draft()
    return _guard(lambda: _view(draft.delete(body.event_id), team=team))


# -- the ESPN sync ---------------------------------------------------------------
# Mirrors a real ESPN league's rosters into the log. See docs/espn-integration.md and
# `espn/sync.py`. The poll that drives it lives in the frontend, and nothing on the read
# path calls ESPN, so a dead cookie costs the sync and nothing else.


def _pool() -> list[tuple[int, str]]:
    return [(p.person_id, p.name) for p in static_board().scored.players]


@app.get("/api/espn")
def read_espn() -> dict:
    """The link, the last sync result and recent history. Never calls ESPN."""
    return status_payload()


@app.post("/api/espn/config")
def write_espn(body: EspnConfigBody) -> dict:
    return _guard(lambda: save_config_payload(body.model_dump(exclude_unset=True)))


@app.post("/api/espn/league")
def read_espn_league() -> dict:
    """Fetch the linked league's teams for the link table. Writes nothing here."""
    return _guard(lambda: league_payload(fetch_configured()))


@app.post("/api/espn/sync")
def sync_espn(body: EspnSyncBody) -> dict:
    """Fetch ESPN's rosters, diff them against the log, and apply the difference when it
    is clean and applying was asked for.

    Returns `changed` rather than a snapshot. The frontend's snapshot carries its own punt
    lock, which this request does not know, so it refetches through its usual path -- and
    only when something was written, so a no-op poll costs a snapshot nothing."""
    def go():
        result = run_sync(_draft(), _pool(), apply=body.apply)
        return {
            "result": result,
            "status": status_payload(),
            "changed": result.get("status") == "applied",
        }

    return _guard(go)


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

    return _guard(go)


@app.post("/api/espn/adopt")
def adopt_espn_league() -> dict:
    """Set an EMPTY league up from ESPN: teams, names, roster shape, budget, categories
    and links. The next sync then brings the rosters in. The frontend refetches its
    snapshot afterwards; every team name it held is gone."""
    draft = _draft()

    def go():
        notes = adopt_league(draft, fetch_configured(), espn_config.get_credentials())
        snapshot_module.invalidate()
        return {"notes": notes, "status": status_payload()}

    return _guard(go)


# -- settings, overrides, backup -----------------------------------------------

@app.get("/api/settings")
def read_settings() -> dict:
    return get_settings().to_dict()


@app.post("/api/settings")
def write_settings(body: SettingsBody, team: str | None = None) -> dict:
    """Edit league config, then re-derive everything.

    A settings change bumps the settings version, which invalidates the static board,
    the replacement levels, the neutral Model-B pass and this module's memo -- all
    without anyone having to remember to bust a cache. That is the whole point of
    reading settings at call time.
    """
    _guard(update_settings, **body.model_dump())
    snapshot_module.invalidate()
    return _guard(lambda: _view(_draft().state(), team=team))


@app.post("/api/settings/reset")
def reset(team: str | None = None) -> dict:
    reset_settings()
    snapshot_module.invalidate()
    return _guard(lambda: _view(_draft().state(), team=team))


@app.get("/api/export")
def export_log() -> dict:
    """The draft log as text. One-button backup, beyond the append-only file itself."""
    return {"text": get_draft_log().export_text()}


@app.post("/api/import")
def import_log(body: ImportBody, team: str | None = None) -> dict:
    """Replace the log wholesale. Validated against the LEAGUE, not just the log.

    The validator is what stops a backup taken under different settings -- a renamed
    team, a resized league -- from being written and leaving the draft unloadable.
    """
    _guard(get_draft_log().import_text, body.text, validate=_legal_draft)
    snapshot_module.invalidate()
    return _guard(lambda: _view(_draft().state(), team=team))


def _legal_draft(purchases) -> None:
    """Raise unless these purchases form a draft this league could actually be in."""
    check_state(derive(purchases))


@app.get("/api/health")
def health() -> dict:
    board = static_board()
    return {"ok": True, "players": len(board.scored)}


# -- the built frontend --------------------------------------------------------
# Mounted LAST so it can never shadow an /api route. When `frontend/dist` exists,
# draft day is one process and one URL: `uvicorn backend.fbb.api.app:app`, then open
# the port. A dev server that has to be started alongside the backend is one more
# thing that can be broken at the moment it matters, and the spec's own rule about
# the ESPN feed -- an accelerator, never a dependency -- applies to build steps too.
#
# During development `npm run dev` proxies /api here instead, and this mount is simply
# absent until someone runs `npm run build`.
_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"

if _DIST.is_dir():
    app.mount("/", StaticFiles(directory=_DIST, html=True), name="frontend")
