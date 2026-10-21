"""The frozen pre-draft board.

It is the Draft tab's own snapshot at pick 0, written to disk once. The properties that
matter: it IS the pick-0 board (the whole pool, not the leftovers), it cannot be frozen
under the post-draft lock (which zeroes every stand-in's budget and would freeze wrong
walk-aways), and the page reads the file rather than recomputing.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.fbb.api import predraft
from backend.fbb.api.season_app import app
from backend.fbb.api.snapshot import snapshot
from backend.fbb.league.state import derive
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import reset_settings, update_settings


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


def test_the_frozen_board_is_the_draft_tabs_board_at_pick_zero():
    board = static_board()
    frozen = predraft.build_snapshot(board, source="t.html")
    live = snapshot(board, derive(()), use_cache=False)

    assert frozen["board"] == live["board"]
    assert len(frozen["board"]) == len(board.pool.players), "the whole pool, not leftovers"
    assert frozen["categories"] == live["league"]["categories"]


def test_a_concluded_league_is_refused():
    update_settings(draft_locked=True)
    with pytest.raises(ValueError, match="concluded"):
        predraft.build_snapshot(static_board(), source="t.html")


def test_the_page_reads_the_file_and_says_how_to_make_one(tmp_path, monkeypatch):
    client = TestClient(app)
    monkeypatch.setenv("FBB_PREDRAFT_PATH", str(tmp_path / "predraft_snapshot.json"))

    missing = client.get("/api/predraft")
    assert missing.status_code == 404
    assert "freeze_predraft.py" in missing.json()["detail"]

    payload = {"source": "t.html", "board": [{"person_id": 1, "market_price": 40.0}]}
    predraft.write_snapshot(payload)
    assert client.get("/api/predraft").json() == payload
