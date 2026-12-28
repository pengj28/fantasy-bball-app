"""Shared fixtures. Builds synthetic GridView tables so parser tests never depend on
the real (paywalled, gitignored) saved page."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

# Redirect settings persistence BEFORE anything imports the settings module, so the
# suite can never write to the real league config. A prior run left roster_spots=13
# in backend/data/settings.json and nothing surfaced it.
os.environ["FBB_SETTINGS_PATH"] = str(
    Path(tempfile.mkdtemp(prefix="fbb-test-settings-")) / "settings.json"
)

# Same rule for the draft log, and for the same reason. A test that appends to the real
# log corrupts a live draft, which is strictly worse than a stale setting.
os.environ["FBB_DRAFT_LOG_PATH"] = str(
    Path(tempfile.mkdtemp(prefix="fbb-test-draft-")) / "draft_log.jsonl"
)

# And for the ESPN link and its cookies. The sync's own tests write both files constantly.
_espn_dir = Path(tempfile.mkdtemp(prefix="fbb-test-espn-"))
os.environ["FBB_ESPN_PATH"] = str(_espn_dir / "espn.json")
os.environ["FBB_ESPN_CREDENTIALS_PATH"] = str(_espn_dir / "espn_credentials.json")
os.environ["FBB_ESPN_MATCHUPS_PATH"] = str(_espn_dir / "espn_matchups.json")
os.environ["FBB_PREDRAFT_PATH"] = str(_espn_dir / "predraft_snapshot.json")
# The live projections layer (season helper only) reads this season's game logs and
# refetches them in a background thread. Point it at a file that does not exist, so the
# suite's pools are the saved projections exactly, and never start the thread: a test
# must not reach the network. Tests of the live layer pass their own rows in.
os.environ["FBB_LIVE_LOGS_PATH"] = str(_espn_dir / "game_logs_live.npz")
os.environ["FBB_LIVE_FINALS_PATH"] = str(_espn_dir / "live_finals.json")
os.environ["FBB_LIVE_REFRESH"] = "0"
os.environ.pop("ESPN_S2", None)
os.environ.pop("ESPN_SWID", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

# AND THE STORES THEMSELVES. The per-file overrides above only work while they are set;
# a test that takes one off (to check where a store resolves) and a fixture teardown
# that writes before it is put back reach whatever is underneath. On 2026-12-01 that
# was the real season store: its log was cleared and its settings reset mid-season. With
# the root of both stores in a temp directory, a missed override lands there instead.
from backend.fbb import workspace as _workspace  # noqa: E402

# It wins over DATA_DIR, so a shell left pointing at the demo league would undo the above.
os.environ.pop("FBB_STORES_DIR", None)
_workspace.DATA_DIR = Path(tempfile.mkdtemp(prefix="fbb-test-stores-"))

@pytest.fixture(autouse=True)
def _no_espn_scoreboard(monkeypatch):
    """ESPN's public scoreboard (`espn.live_games`) is read with no cookies, so nothing
    else stops a test reaching it. Every test sees an empty slate unless it passes its
    own `scoreboard`."""
    from backend.fbb.espn import live_games

    live_games._clocks.clear()
    monkeypatch.setattr(live_games, "fetch_scoreboard", lambda day, **kw: {"events": []})
    yield
    live_games._clocks.clear()


HEADERS = ["R#", "PLAYER", "ADP", "POS", "TEAM", "GP", "MPG", "FG%", "FT%",
           "3PM", "PTS", "TREB", "AST", "STL", "BLK", "TO", "TOTAL"]


def player_row(rank: int, name: str, pos: str = "PG", *, pts: float = 20.0,
               gp: int = 70, fg: str = "0.500(8.0/16.0)",
               ft: str = "0.800(4.0/5.0)") -> str:
    """One GridView data row, including the real two-anchor PLAYER cell shape."""
    abbrev = f"{name[0]}.{name.split()[-1]}"
    cells = [
        str(rank),
        f'<a href="#">{name}</a><a href="#" class="d-md-none">{abbrev}</a>',
        "12.3", pos, "DEN", str(gp), "33.0", fg, ft,
        "2.0", str(pts), "5.0", "4.0", "1.0", "0.5", "2.0", "5.00",
    ]
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def header_row(as_td: bool = False) -> str:
    """The GridView repeats its header every 12 rows as ordinary bold <td>s."""
    tag = "td" if as_td else "th"
    return "<tr>" + "".join(f"<{tag}><b>{h}</b></{tag}>" for h in HEADERS) + "</tr>"


def build_table(rows: list[str], table_id: str = "ContentPlaceHolder1_GridView1") -> str:
    return (f'<html><body><table id="{table_id}">'
            + header_row() + "".join(rows) + "</table></body></html>")


def write_table(tmp_path: Path, rows: list[str], name: str = "proj.html") -> Path:
    path = tmp_path / name
    path.write_text(build_table(rows), encoding="utf-8")
    return path


def full_pool_rows(count: int = 220, **kw) -> list[str]:
    """Enough rows to clear MIN_PLAYERS and dodge the truncation sizes."""
    return [player_row(i, f"Player {i:03d}", **kw) for i in range(1, count + 1)]


@pytest.fixture
def make_table(tmp_path):
    def _make(rows, name="proj.html"):
        return write_table(tmp_path, rows, name)
    return _make


# -- synthetic players for the model layer ------------------------------------
# The model tests need PlayerProjection objects with hand-chosen stat lines, not
# parsed HTML. Building them directly keeps each test's intent visible: when a test
# says "same player, one more turnover", the diff is right there in the call.

from backend.fbb.projections.schema import PlayerProjection  # noqa: E402

_NEXT_ID = [1000]


def make_player(name: str | None = None, *, positions: tuple[str, ...] = ("PG",),
                gp: int = 82, fgm: float = 8.0, fga: float = 16.0,
                ftm: float = 4.0, fta: float = 5.0, fg3m: float = 2.0,
                pts: float = 20.0, reb: float = 5.0, ast: float = 4.0,
                stl: float = 1.0, blk: float = 0.5, tov: float = 2.0,
                pf: float = 2.2, mpg: float = 28.0,
                pf_source: str = "logs_test",
                person_id: int | None = None) -> PlayerProjection:
    """One projection record. Every stat defaults to a plausible mid-pool line so a
    test only has to state the field it actually cares about.

    `pf` defaults to a real number rather than the schema's 0.0 for a reason worth
    keeping: the schema default is deliberately a VISIBLE wrong answer, so a pool of
    zero-foul players has no spread in PF at all, and a category with zero spread divides
    by zero on its way to a nan. That is correct behaviour on real data -- it would mean
    the PF table never got attached -- but in a fixture it is just an unset field, and it
    should not look like a modelling failure."""
    if person_id is None:
        _NEXT_ID[0] += 1
        person_id = _NEXT_ID[0]
    return PlayerProjection(
        person_id=person_id, name=name or f"Player {person_id}", positions=positions,
        gp=gp, fgm=fgm, fga=fga, ftm=ftm, fta=fta, fg3m=fg3m, pts=pts, reb=reb,
        ast=ast, stl=stl, blk=blk, tov=tov, pf=pf, mpg=mpg, pf_source=pf_source,
    )


def spread_pool(n: int = 250, positions: tuple[str, ...] = ("PG", "SG", "SF", "PF", "C")):
    """A synthetic pool with a realistic monotone talent gradient.

    Stats decline smoothly from a star line to a fringe line so that reference-pool
    statistics, replacement ranks and VOR all have something real to bite on. Positions
    cycle so every position has depth.
    """
    players = []
    for i in range(n):
        t = 1.0 - i / max(n - 1, 1)          # 1.0 at the top, 0.0 at the tail
        players.append(make_player(
            f"Player {i:03d}",
            positions=(positions[i % len(positions)],),
            gp=int(55 + 25 * t),
            fgm=3.0 + 7.0 * t, fga=7.0 + 12.0 * t,
            ftm=1.0 + 5.0 * t, fta=1.3 + 6.0 * t,
            fg3m=0.5 + 3.0 * t, pts=6.0 + 22.0 * t, reb=2.0 + 8.0 * t,
            ast=1.0 + 7.0 * t, stl=0.4 + 1.2 * t, blk=0.2 + 1.3 * t,
            tov=0.8 + 2.8 * t,
            # Fouls do NOT track talent -- a fringe big fouls more than a star guard --
            # so this gradient runs the other way on purpose. A PF column that rose with
            # every other stat would let a test pass by accident on a pool where "good at
            # everything" and "good at fouls" were the same thing.
            mpg=12.0 + 24.0 * t, pf=2.9 - 0.8 * t,
        ))
    return players


# -- the two apps -----------------------------------------------------------------
# In the suite both apps resolve to the same temp store (the per-file overrides above
# win over `workspace.py`), so a test can do what a real league does: draft in the draft
# helper, then analyse the result in the season helper.

def draft_client():
    """A client for the draft helper: where season tests do their drafting. Its purchase
    responses are full draft snapshots, board included."""
    from fastapi.testclient import TestClient
    from backend.fbb.api.draft_app import app as draft_app
    return TestClient(draft_app)


def draft_snapshot(**params) -> dict:
    """The draft helper's full snapshot. Its `board` is who is still undrafted, in board
    order -- what season tests use to stock rosters with real players."""
    response = draft_client().get("/api/snapshot", params=params)
    assert response.status_code == 200, response.json()
    return response.json()
