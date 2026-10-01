"""The frozen pre-draft board.

The property that matters is that it is FROZEN: the auction result it shows is the room
as the hammer left it, not the current rosters. A trade keeps a slot's price and changes
its occupant, so reading prices off today's rosters would credit an auction price to a
player who was traded in. These tests pin the cut.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from backend.fbb.api import predraft
from backend.fbb.api.app import app
from backend.fbb.league.events import DraftEvent


class _Board:
    """Just enough of a StaticBoard: `build_snapshot` only reads `rows()`."""

    def __init__(self, ids):
        self._ids = ids

    def rows(self):
        return [
            {
                "rank": k + 1, "person_id": pid, "name": f"P{pid}", "team": "XXX",
                "positions": ["PG"], "gp": 70, "baseline_value": 1.0 - k, "vor": 0.5 - k,
                "replacement_position": "PG", "market_price": 30.0 - k,
                "stats": {"pts": 20.0}, "gscores": {"pts": 1.0},
                "pf_source": "x", "aggregate_gscore": 1.0,
            }
            for k, pid in enumerate(self._ids)
        ]


def _rec(event_id, pid, team, price, ts="2026-09-29T00:00:00+00:00"):
    return DraftEvent(kind="record", event_id=event_id, person_id=pid, team=team,
                      price=price, ts=ts)


def test_the_auction_is_cut_at_the_last_priced_purchase():
    events = [
        _rec(1, 101, "Me", 40),
        _rec(2, 102, "Team 2", 25, ts="2026-09-29T01:00:00+00:00"),
        # After the auction: a trade swaps who sits in Me's $40 slot, and a free pickup.
        DraftEvent(kind="edit", event_id=1, person_id=103, ts="2026-10-01T00:00:00+00:00"),
        _rec(3, 104, "Team 2", 0, ts="2026-10-01T01:00:00+00:00"),
    ]
    snap = predraft.build_snapshot(_Board([101, 102, 103, 104]), events, source="t.html")
    by_id = {p["person_id"]: p for p in snap["players"]}

    assert (by_id[101]["drafted_by"], by_id[101]["paid"]) == ("Me", 40)
    assert (by_id[102]["drafted_by"], by_id[102]["paid"]) == ("Team 2", 25)
    # The traded-in player did not go for $40, and the pickup was not an auction lot.
    assert by_id[103]["drafted_by"] is None and by_id[103]["paid"] is None
    assert by_id[104]["drafted_by"] is None
    assert snap["auction_end"] == "2026-09-29T01:00:00+00:00"


def test_a_correction_during_the_auction_is_kept():
    """Edits before the last paid lot are the auction's own bookkeeping, not season moves."""
    events = [
        _rec(1, 101, "Me", 40),
        DraftEvent(kind="edit", event_id=1, price=45),
        _rec(2, 102, "Team 2", 25),
    ]
    snap = predraft.build_snapshot(_Board([101, 102]), events, source="t.html")
    assert {p["person_id"]: p["paid"] for p in snap["players"]}[101] == 45


def test_the_page_reads_the_file_and_says_how_to_make_one(tmp_path, monkeypatch):
    client = TestClient(app)
    monkeypatch.setattr(predraft, "SNAPSHOT_PATH", tmp_path / "predraft_snapshot.json")

    missing = client.get("/api/predraft")
    assert missing.status_code == 404
    assert "freeze_predraft.py" in missing.json()["detail"]

    predraft.write_snapshot(
        predraft.build_snapshot(_Board([101]), [_rec(1, 101, "Me", 40)], source="t.html")
    )
    body = client.get("/api/predraft").json()
    assert body["players"][0]["paid"] == 40
    assert body["source"] == "t.html"
