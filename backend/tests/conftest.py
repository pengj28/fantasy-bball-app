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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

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
