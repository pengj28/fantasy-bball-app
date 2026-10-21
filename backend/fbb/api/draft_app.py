"""The DRAFT HELPER: live auction pricing, and nothing that happens after the auction.

    .venv/bin/python -m uvicorn backend.fbb.api.draft_app:app --port 8001

Its own process and its own store (`backend/data/draft/`, see `workspace.py`), always in
auction mode. When the auction is over, `GET /api/handoff` exports the result as one file
the season helper imports to start the league (`handoff.py`). Nothing here reads or writes
the season's state, so running next year's draft cannot touch this year's league.

ONE READ ENDPOINT. `/api/snapshot` returns everything the screen needs -- board, teams,
strategy standings, category strengths, history and both exchange rates -- because
splitting it per panel ran the punt ensemble twice and the pool pipeline three times per
refresh (section 9.2). Every mutation returns that same snapshot.

WHAT IS DELIBERATELY NOT ENFORCED. Position eligibility is advice, never a refusal
(section 9.1) -- the real auction lets you buy whoever you want and sort the lineup out
later. Gaps surface in the snapshot's `uncovered_positions`; they never block a POST.
"""
from __future__ import annotations

from typing import Sequence

from .. import workspace

workspace.activate(workspace.DRAFT)

from .. import handoff  # noqa: E402
from ..pricing.board import static_board  # noqa: E402
from .common import (  # noqa: E402
    PurchaseBody, add_ledger_routes, draft, guard, mount_frontend, new_app,
)
from .snapshot import snapshot  # noqa: E402

app = new_app("Draft Helper", workspace.DRAFT, dev_port=5174)


def _view(state, *, team: str | None = None, locked: Sequence[str] = (),
          use_cache: bool = True) -> dict:
    return snapshot(
        static_board(), state, team=team, locked=tuple(locked), use_cache=use_cache
    )


@app.get("/api/snapshot")
def read_snapshot(team: str | None = None, locked: str = "") -> dict:
    """Board, teams, standings, strengths, history and both rates, in one payload.

    `locked` is a comma-separated punt lock ("ft_pct,tov"). It filters the strategy menu
    to builds whose punt set is a SUPERSET of the lock, which is the same mechanism the
    ensemble uses rather than an override layered on top.
    """
    keys = tuple(c.strip() for c in locked.split(",") if c.strip())
    return guard(lambda: _view(draft().state(), team=team, locked=keys))


@app.post("/api/preview")
def preview(body: PurchaseBody, team: str | None = None) -> dict:
    """What-if: the whole view as it WOULD be, without touching the log (section 9.3).

    Because every downstream piece reads a `DraftState`, overlaying one answers the
    question for the board, the standings, the strengths panel and the budgets at once,
    with no preview-specific code path anywhere.
    """
    state = guard(lambda: draft().preview(body.person_id, body.team, body.price))
    # Never cached: an overlaid state carries the REAL log's version, so a memo entry
    # would serve this hypothetical board to the next genuine read.
    return guard(lambda: _view(state, team=team, use_cache=False))


@app.get("/api/handoff")
def export_handoff() -> dict:
    """The draft as it stands, as the bundle that starts a season league. Writes nothing.

    Available at any fill: a real auction can end a man short, and the summary says how
    full it is so the screen can say so before the file leaves.
    """
    return guard(lambda: handoff.build_bundle(static_board(), draft().state()))


add_ledger_routes(app, _view)
mount_frontend(app, "draft")
