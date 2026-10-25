"""What the draft helper and the season helper share: the roster ledger's routes, settings,
backup, and the plumbing that turns domain errors into sentences on screen.

TWO APPS, ONE LEDGER MODEL. Both apps keep rosters in the same append-only log
(`league/events.py`) in their own store (`workspace.py`), and fixing a roster is the same
operation in both: a mis-typed auction price and a mis-recorded waiver pickup are both an
`edit` that replays the log and re-checks the league. So the routes live here once, and
each app passes the view its mutations return -- the full draft snapshot for the draft
helper, the cheap league view for the season helper.

ERRORS ARE THE UI. `DraftError` already says things like "Team 2 cannot bid $28: $25 left
with 3 spots to fill, so the most they can spend on one player is $23". That sentence is
more useful on screen than any code the API could invent, so domain errors are passed
through verbatim as 400s and the frontend just displays the string.

NO WEBSOCKETS. Single user, one client, one machine (section 15): submit, re-derive,
re-render. Every mutation returns the whole view, so a purchase is one round trip.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import workspace
from ..espn.client import EspnError
from ..league.events import DraftLogError, get_draft_log
from ..league.state import Draft, DraftError, check_state, derive
from ..projections.hashtag import ProjectionSourceError
from ..projections.overrides import OverrideError
from ..pricing.board import static_board
from ..settings import get_settings, update_settings
from . import snapshot as snapshot_module

#: A view: (state, team) -> the payload every mutation returns.
View = Callable[..., dict]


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


# -- helpers -------------------------------------------------------------------

def draft() -> Draft:
    return Draft(get_draft_log())


def guard(fn, *args, **kwargs):
    """Domain errors become 400s carrying their own message. Everything else is a bug
    and should keep its 500, because swallowing it would hide it mid-draft.

    CALL THIS WITH A LAMBDA, not with an already-computed value. `guard(view,
    draft().state())` evaluates the state BEFORE `guard` is ever entered, so a
    `DraftError` raised while deriving it sails straight past this try/except and
    becomes an opaque 500. That mattered most on the one read endpoint: a log the league
    settings no longer fit -- a renamed team, say -- blanked the whole screen with no
    message instead of printing the domain error's own sentence.

    A MISSING OR UNUSABLE PROJECTIONS PAGE is a 503, not a bug: every analysis needs it,
    a fresh clone does not have it (the repo never ships it), and its message says what
    to save where.
    """
    try:
        return fn(*args, **kwargs)
    except (DraftError, DraftLogError, OverrideError, EspnError, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except ProjectionSourceError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


def new_app(title: str, mode: str, *, dev_port: int,
            on_startup: Callable[[], None] | None = None) -> FastAPI:
    """A FastAPI app bound to one store, which it pins to its own mode on startup.

    PINNING, NOT A BUTTON. `draft_locked` was a latch the operator set in the single
    shared app. Now the auction and the season are separate apps, so the value is a fact
    about which app is running (`workspace.LOCKED`), set once at startup -- which is also
    what migrates a store copied from the pre-split app, whose latch was set.

    `on_startup` runs after that, once per process start: the season helper starts its
    daily projections refresh there.
    """
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app):
        for line in workspace.migrate_legacy(mode):
            print(f"workspace: {line}")
        wanted = workspace.LOCKED[mode]
        if get_settings().draft_locked != wanted:
            update_settings(draft_locked=wanted)
        print(f"{title}: store {workspace.workspace_dir(mode)}")
        if on_startup is not None:
            on_startup()
        yield

    app = FastAPI(title=title, version="0.6.0", lifespan=lifespan)
    # Vite's dev server runs on its own port and proxies /api here. A single-user tool
    # bound to localhost; there is no remote origin and no auth to steal.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[f"http://localhost:{dev_port}", f"http://127.0.0.1:{dev_port}"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    return app


# -- the ledger: the routes both apps share --------------------------------------

def add_ledger_routes(app: FastAPI, view: View, *,
                      on_rename: Callable[[str, str], None] | None = None) -> None:
    """Purchases, corrections, IR, rename, settings, backup and health.

    `view(state, team=...)` is what every mutation returns. `on_rename(old, new)` runs
    after a rename, for state outside the log keyed on team names (the ESPN link).
    """

    @app.post("/api/purchase")
    def record_purchase(body: PurchaseBody, team: str | None = None) -> dict:
        """An auction purchase in the draft helper; a $0 free-agent signing in the season
        helper. Same route, because `validate_purchase` reads the app's mode."""
        d = draft()
        return guard(lambda: view(d.record(body.person_id, body.team, body.price), team=team))

    @app.post("/api/undo")
    def undo(team: str | None = None) -> dict:
        d = draft()
        return guard(lambda: view(d.undo(), team=team))

    @app.post("/api/edit")
    def edit(body: EditBody, team: str | None = None) -> dict:
        """Amend ANY past purchase, not just the last one -- including its IR status.

        Without this the only way to fix a mis-typed price three picks back is to undo
        the three good entries after it, mid-auction, while the room keeps bidding.
        IR has no route of its own: parking a player is an amendment to a roster entry,
        so it rides this one and inherits the full replay-and-recheck.
        """
        d = draft()
        return guard(lambda: view(
            d.edit(body.event_id, person_id=body.person_id, team=body.team,
                   price=body.price, ir=body.ir),
            team=team,
        ))

    @app.post("/api/edits")
    def edit_many(body: EditsBody, team: str | None = None) -> dict:
        """Amend several purchases ATOMICALLY: checked once, written in one append.

        This is what reverses a recorded trade. Restoring its legs one at a time would be
        refused at the first step, because halfway back the same player is on two rosters.
        """
        d = draft()
        edits = [
            {k: v for k, v in e.model_dump().items() if v is not None or k == "event_id"}
            for e in body.edits
        ]
        return guard(lambda: view(d.edit_many(edits), team=team))

    @app.post("/api/delete")
    def delete(body: EditBody, team: str | None = None) -> dict:
        d = draft()
        return guard(lambda: view(d.delete(body.event_id), team=team))

    @app.post("/api/rename")
    def rename_team(body: RenameBody, team: str | None = None) -> dict:
        """Rename a team and move its recorded picks with it, in one operation.

        NOT a settings edit, though it changes a setting: the log keys rosters by name,
        so `update_settings(team_names=...)` alone would orphan every pick the team owns.
        The view comes back for the RENAMED team when the caller was looking at the old
        name, so the page does not jump to another roster.
        """
        d = draft()

        def go():
            state = d.rename_team(body.team, body.name)
            if on_rename is not None:
                on_rename(body.team, body.name.strip())
            viewing = body.name.strip() if team == body.team else team
            return view(state, team=viewing)

        return guard(go)

    @app.get("/api/settings")
    def read_settings() -> dict:
        return get_settings().to_dict()

    @app.post("/api/settings")
    def write_settings(body: SettingsBody, team: str | None = None) -> dict:
        """Edit league config, then re-derive everything.

        A settings change bumps the settings version, which invalidates the static board,
        the replacement levels and the snapshot memo without anyone busting a cache.
        `draft_locked` is refused: it is which app this is, not a preference.
        """
        changes = body.model_dump()
        if "draft_locked" in changes:
            raise HTTPException(
                status_code=400,
                detail="draft_locked is fixed by which app this is: the draft helper is "
                       "always mid-auction and the season helper always post-draft",
            )
        guard(update_settings, **changes)
        snapshot_module.invalidate()
        return guard(lambda: view(draft().state(), team=team))

    @app.get("/api/export")
    def export_log() -> dict:
        """This app's log as text. One-button backup, beyond the append-only file itself.
        A backup of THIS app's ledger -- the draft-to-season handoff is a different file."""
        return {"text": get_draft_log().export_text()}

    @app.post("/api/import")
    def import_log(body: ImportBody, team: str | None = None) -> dict:
        """Replace the log wholesale. Validated against the LEAGUE, not just the log, so a
        backup taken under different settings cannot be written and brick the app."""
        guard(get_draft_log().import_text, body.text, validate=legal_draft)
        snapshot_module.invalidate()
        return guard(lambda: view(draft().state(), team=team))

    @app.get("/api/health")
    def health() -> dict:
        board = static_board()
        return {"ok": True, "players": len(board.scored), "workspace": workspace.active()}


def legal_draft(purchases) -> None:
    """Raise unless these purchases form a league this app's settings could hold."""
    check_state(derive(purchases))


# -- the built frontend --------------------------------------------------------

DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def mount_frontend(app: FastAPI, page: str) -> None:
    """Serve `frontend/dist/<page>/index.html` at `/`, and the shared bundle beside it.

    Mounted LAST so it can never shadow an /api route. When `frontend/dist` exists, each
    app is one process and one URL. The two pages are one Vite multi-page build sharing
    `assets/`, so both apps mount the whole of `dist/` and differ only in which page `/`
    answers with.
    """
    if not DIST.is_dir():
        return
    index = DIST / page / "index.html"

    @app.get("/", include_in_schema=False)
    def root():
        return FileResponse(index)

    app.mount("/", StaticFiles(directory=DIST, html=True), name="frontend")
