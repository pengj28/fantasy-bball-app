"""Phase 6: the one snapshot endpoint, the mutations, and the preview.

The tests that carry this phase are the ones about what the API must NOT do:

`test_a_preview_never_touches_the_log` and `test_a_preview_does_not_poison_the_memo`
are section 9.3's whole point -- the what-if overlays a state for one computation and
leaves no trace. A preview that leaked into either the log or the cache would hand back
a hypothetical board the next time anyone looked, mid-draft, with nothing on screen to
say so.

`test_two_different_drafts_do_not_share_a_memo_entry` pins the reason the memo keys on
draft CONTENT rather than the log's version counter: version numbers are only unique
within one log, and two drafts both sitting at version 0 are the normal case.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.draft_app import app
from backend.fbb.api.snapshot import snapshot
from backend.fbb.league.events import Purchase, get_draft_log
from backend.fbb.league.state import derive
from backend.fbb.pricing.board import static_board
from backend.fbb.model.punt import active_menu
from backend.fbb.settings import get_settings, reset_settings


@pytest.fixture(autouse=True)
def clean_state():
    """Every test starts from an empty draft, default settings and a cold memo.

    The memo is module-global by design -- one client, one draft -- so it has to be
    dropped between tests or a stale board survives into the next one.

    `clear()`, not `reset_draft_log()`: the log path comes from conftest's
    `FBB_DRAFT_LOG_PATH` and is one file for the whole session, so a fresh `DraftLog`
    object simply re-reads the previous test's purchases off disk.
    """
    reset_settings()
    get_draft_log().clear()
    snapshot_module.invalidate()
    yield
    get_draft_log().clear()
    reset_settings()
    snapshot_module.invalidate()


@pytest.fixture
def client():
    return TestClient(app)


def _buy(client, snap, index, team, price=None):
    row = snap["board"][index]
    body = {
        "person_id": row["person_id"],
        "team": team,
        "price": price if price is not None else min(20, int(row["market_price"])),
    }
    response = client.post("/api/purchase", json=body)
    assert response.status_code == 200, response.json()
    return response.json()


# -- the snapshot --------------------------------------------------------------

def test_the_snapshot_carries_every_panel(client):
    """One endpoint, every panel. A per-endpoint split previously ran the ensemble
    twice and the pool pipeline three times per refresh."""
    snap = client.get("/api/snapshot").json()

    assert set(snap) == {
        "draft", "league", "me", "teams", "board", "standings",
        "strengths", "history", "rates", "signals",
    }
    assert len(snap["teams"]) == get_settings().teams
    # The ACTIVE menu, not the superset: builds conceding an unscored category
    # are filtered out before the ensemble runs.
    assert len(snap["standings"]) == len(active_menu())
    assert len(snap["strengths"]) == len(get_settings().categories)


def test_the_board_is_json_safe(client):
    """No numpy escapes the snapshot module. A numpy scalar serialises differently
    depending on which encoder reaches it, which is not a thing to find out mid-draft."""
    row = client.get("/api/snapshot").json()["board"][0]

    assert isinstance(row["market_price"], float)
    assert isinstance(row["fit_delta"], float)
    assert isinstance(row["star"], bool)
    assert isinstance(row["person_id"], int)


def test_at_pick_zero_every_bar_is_an_exact_coin_flip(client):
    """Section 9.4's reason for imputing both sides. An actual-picks-only panel reads
    ~0% everywhere and ~100% in turnovers, which looks exactly like a sign bug."""
    snap = client.get("/api/snapshot").json()

    assert all(bar["probability"] == pytest.approx(0.5) for bar in snap["strengths"])
    assert snap["rates"]["inflation"] == pytest.approx(0.0)
    assert snap["signals"]["star_cutoff"] is None
    assert max(abs(row["fit_delta"]) for row in snap["board"]) == 0.0


def test_turnovers_are_flagged_as_lower_is_better(client):
    """A bar that does not say so reads backwards at a glance."""
    bars = {bar["category"]: bar for bar in client.get("/api/snapshot").json()["strengths"]}

    assert bars["tov"]["lower_is_better"] is True
    assert bars["pts"]["lower_is_better"] is False


def test_a_purchase_moves_the_panel_off_the_coin_flip(client):
    snap = client.get("/api/snapshot").json()
    after = _buy(client, snap, 0, "Me", price=40)

    assert any(bar["probability"] != pytest.approx(0.5) for bar in after["strengths"])
    assert max(abs(row["fit_delta"]) for row in after["board"]) > 0


# -- mutations -----------------------------------------------------------------

def test_a_purchase_returns_the_whole_new_view(client):
    """Mutations return the full snapshot, not an acknowledgement. That collapses the
    round trip you make while the room is still bidding from two to one."""
    snap = client.get("/api/snapshot").json()
    after = _buy(client, snap, 0, "Me", price=40)

    assert after["me"]["spent"] == 40
    assert after["me"]["budget_remaining"] == 160
    assert after["me"]["unfilled"] == get_settings().roster_spots - 1
    assert after["draft"]["picks_made"] == 1
    assert [h["price"] for h in after["history"]] == [40]
    assert len(after["board"]) == len(snap["board"]) - 1


def test_domain_errors_come_back_as_their_own_sentence(client):
    """The DraftError message is better UI copy than anything the API could invent."""
    snap = client.get("/api/snapshot").json()
    row = snap["board"][0]

    response = client.post("/api/purchase", json={
        "person_id": row["person_id"], "team": "Me", "price": 500,
    })

    assert response.status_code == 400
    assert "cannot bid $500" in response.json()["detail"]
    assert "most they can spend on one player" in response.json()["detail"]


def test_buying_a_drafted_player_is_refused(client):
    snap = client.get("/api/snapshot").json()
    _buy(client, snap, 0, "Me")

    response = client.post("/api/purchase", json={
        "person_id": snap["board"][0]["person_id"], "team": "Team 2", "price": 5,
    })

    assert response.status_code == 400
    assert "already bought" in response.json()["detail"]


def test_an_unknown_team_is_refused(client):
    snap = client.get("/api/snapshot").json()
    response = client.post("/api/purchase", json={
        "person_id": snap["board"][0]["person_id"], "team": "Nobody", "price": 5,
    })

    assert response.status_code == 400
    assert "unknown team" in response.json()["detail"]


def test_no_position_rule_refuses_a_purchase(client):
    """Section 9.1's original reading, restored: eligibility is advice, never a refusal.

    This test has now been written both ways, which is worth recording rather than
    overwriting. It once asserted exactly this; then the `C: 3` maximum was made a
    refusal and it was inverted to assert that a fourth centre was rejected; and the
    maximum is now gone, so it is back. The cap was this project's own GUESS-tier
    anti-hoarding guard rather than a league rule, it was strictly stricter than legality
    -- C, C, PF/C, PF/C, PG, SG, SF matches every minimum and the cap still refused it --
    and the draft it was protecting is over.

    So the assertion is that stacking centres past the old cap goes through, and that the
    minimums still surface as gaps without ever blocking anything.
    """
    snap = client.get("/api/snapshot").json()
    # By person_id, not board index: a purchase removes its row, so indices captured
    # from an earlier snapshot point at different players afterwards.
    centers = [r["person_id"] for r in snap["board"] if "C" in r["positions"]][:4]
    assert len(centers) == 4, "pool has too few centres to test the retired cap"

    for person_id in centers:
        response = client.post("/api/purchase", json={
            "person_id": person_id, "team": "Me", "price": 1,
        })
        assert response.status_code == 200, response.json()
        snap = response.json()

    assert snap["me"]["filled"] == 4
    # The board no longer carries a per-row block verdict, because there is no rule left
    # for it to report.
    assert all("blocked_by" not in row for row in snap["board"])

    # The MINIMUMS remain advice: a roster of four centres has gaps and is not refused.
    assert snap["me"]["uncovered_positions"]
    assert snap["me"]["legal"] is False


def test_undo_takes_back_the_last_pick(client):
    snap = client.get("/api/snapshot").json()
    snap = _buy(client, snap, 0, "Me")
    snap = _buy(client, snap, 0, "Team 2")

    after = client.post("/api/undo").json()

    assert after["draft"]["picks_made"] == 1
    assert after["teams"][1]["filled"] == 0


def test_edit_can_amend_any_past_purchase_not_just_the_last(client):
    """Without edit-any, fixing a mis-typed price three picks back costs the three good
    entries after it -- mid-auction, while the room keeps bidding."""
    snap = client.get("/api/snapshot").json()
    snap = _buy(client, snap, 0, "Me", price=30)
    first = snap["history"][0]["event_id"]
    snap = _buy(client, snap, 0, "Team 2")
    snap = _buy(client, snap, 0, "Team 3")

    after = client.post("/api/edit", json={"event_id": first, "price": 12}).json()

    assert after["me"]["spent"] == 12
    assert after["draft"]["picks_made"] == 3
    # Draft order is preserved: an edit updates the purchase in place.
    assert after["history"][0]["event_id"] == first


def test_an_edit_that_breaks_a_budget_is_refused_whole(client):
    """An edit is checked against the WHOLE resulting state, because raising a price
    three picks back can break a budget that was fine at the time."""
    snap = client.get("/api/snapshot").json()
    snap = _buy(client, snap, 0, "Me", price=30)
    first = snap["history"][0]["event_id"]
    snap = _buy(client, snap, 1, "Me", price=100)

    response = client.post("/api/edit", json={"event_id": first, "price": 195})

    assert response.status_code == 400
    assert client.get("/api/snapshot").json()["me"]["spent"] == 130


def test_delete_removes_one_purchase_and_keeps_the_rest(client):
    snap = client.get("/api/snapshot").json()
    snap = _buy(client, snap, 0, "Me")
    first = snap["history"][0]["event_id"]
    snap = _buy(client, snap, 0, "Me")

    after = client.post("/api/delete", json={"event_id": first}).json()

    assert after["draft"]["picks_made"] == 1
    assert first not in [h["event_id"] for h in after["history"]]


# -- the what-if preview -------------------------------------------------------

def test_a_preview_never_touches_the_log(client):
    snap = client.get("/api/snapshot").json()
    row = snap["board"][0]

    preview = client.post("/api/preview", json={
        "person_id": row["person_id"], "team": "Me", "price": 40,
    }).json()

    assert preview["me"]["budget_remaining"] == 160
    assert preview["draft"]["picks_made"] == 1
    # ...and none of it was written down.
    assert client.get("/api/snapshot").json()["draft"]["picks_made"] == 0
    assert get_draft_log().purchases() == ()


def test_a_preview_does_not_poison_the_memo(client):
    """The one-slot memo must never serve a hypothetical board to a real read."""
    real = client.get("/api/snapshot").json()
    client.post("/api/preview", json={
        "person_id": real["board"][0]["person_id"], "team": "Me", "price": 40,
    })

    assert client.get("/api/snapshot").json()["me"]["budget_remaining"] == 200


def test_a_preview_is_validated_like_a_real_purchase(client):
    snap = client.get("/api/snapshot").json()
    response = client.post("/api/preview", json={
        "person_id": snap["board"][0]["person_id"], "team": "Me", "price": 500,
    })

    assert response.status_code == 400


# -- caching -------------------------------------------------------------------

def test_repeat_reads_are_served_from_the_memo(client):
    first = client.get("/api/snapshot").json()
    second = client.get("/api/snapshot").json()

    assert first == second


def test_two_different_drafts_do_not_share_a_memo_entry():
    """Why the key is draft CONTENT, not the log's version counter.

    A version number is only unique within one log, and two different drafts sitting at
    the same counter is the normal case, not a contrived one. Constructed directly here
    rather than through HTTP so the collision is exact: same version, same board, same
    settings, different purchase. A version-keyed memo returns the first draft's roster
    for the second -- wrong roster, wrong budgets, wrong board, nothing on screen
    saying so.
    """
    board = static_board()
    first, second = board.scored.players[0], board.scored.players[1]

    one = snapshot(board, derive(
        (Purchase(event_id=1, person_id=first.person_id, team="Me", price=5),),
        version=7,
    ))
    two = snapshot(board, derive(
        (Purchase(event_id=1, person_id=second.person_id, team="Me", price=5),),
        version=7,
    ))

    assert one["draft"]["version"] == two["draft"]["version"] == 7
    assert one["me"]["roster"][0]["person_id"] == first.person_id
    assert two["me"]["roster"][0]["person_id"] == second.person_id


# -- settings, punt lock, backup -----------------------------------------------

def test_editing_settings_re_derives_the_whole_board(client):
    before = client.get("/api/snapshot").json()
    after = client.post("/api/settings", json={"teams": 12}).json()

    assert after["league"]["teams"] == 12
    assert len(after["teams"]) == 12
    # Replacement level depends on league size, so the board really must move.
    assert after["board"][0]["market_price"] != before["board"][0]["market_price"]


def test_an_unknown_setting_is_refused_not_ignored(client):
    """A silent no-op on a typo'd setting is exactly the bug that only reveals itself
    under draft pressure."""
    response = client.post("/api/settings", json={"tems": 12})

    assert response.status_code == 400
    assert "unknown settings field" in response.json()["detail"]


def test_a_punt_lock_filters_the_menu_to_supersets(client):
    """Locking {TO} keeps Punt TO and Punt FT%+TO, and drops everything else."""
    snap = client.get("/api/snapshot?locked=tov").json()
    names = {standing["name"] for standing in snap["standings"]}

    # Derived from the live menu: a lock keeps every build that concedes turnovers, and
    # adding one to the menu (Punt TO+PF, at eleven categories) must not fail this test.
    assert names == {s.name for s in active_menu() if "tov" in s.punts}
    assert {"Punt TO", "Punt FT%+TO"} <= names
    assert sum(s["weight"] for s in snap["standings"]) == pytest.approx(1.0)


def test_an_impossible_lock_says_so(client):
    response = client.get("/api/snapshot?locked=pts,reb,ast")

    assert response.status_code == 400
    assert "no strategy in the menu" in response.json()["detail"]


def test_export_and_import_round_trip_the_draft(client):
    snap = client.get("/api/snapshot").json()
    snap = _buy(client, snap, 0, "Me", price=25)
    exported = client.get("/api/export").json()["text"]

    get_draft_log().clear()
    snapshot_module.invalidate()
    assert client.get("/api/snapshot").json()["draft"]["picks_made"] == 0

    restored = client.post("/api/import", json={"text": exported}).json()

    assert restored["draft"]["picks_made"] == 1
    assert restored["me"]["spent"] == 25


def test_a_corrupt_backup_is_refused_and_the_draft_survives(client):
    """The one button you press when something has already gone wrong must not brick it.

    `import_text` validated with `replay`, which checks the LOG's structure and knows
    nothing about league rules -- so a backup naming a team that no longer exists (a
    rename, a resize, a file from another league) replayed happily, was written to
    disk, and left every later request unable to derive a state at all. The draft was
    gone. Validation now runs the real league rules before the file is touched.
    """
    snap = client.get("/api/snapshot").json()
    snap = _buy(client, snap, 0, "Me", price=25)
    good = client.get("/api/export").json()["text"]

    bad = '{"kind": "record", "event_id": 1, "person_id": 1, "team": "Nobody", "price": 5}'
    refused = client.post("/api/import", json={"text": bad})
    assert refused.status_code == 400
    assert "Nobody" in refused.json()["detail"]

    # The working draft is untouched, and still exportable byte for byte.
    still = client.get("/api/snapshot").json()
    assert still["draft"]["picks_made"] == 1
    assert still["me"]["spent"] == 25
    assert client.get("/api/export").json()["text"] == good


def test_a_backup_that_breaks_a_budget_is_refused_too(client):
    """Structurally valid, league-illegal: nine purchases that overrun the budget.

    Replay has no opinion about money, so this is the same hole as the unknown team and
    it is the more likely one in practice -- a backup taken before the budget was
    lowered in the settings tab.
    """
    board = static_board()
    ids = [p.person_id for p in board.pool.players[:3]]
    over = "\n".join(
        '{"kind": "record", "event_id": %d, "person_id": %d, "team": "Me", "price": 150}'
        % (i + 1, pid) for i, pid in enumerate(ids)
    )
    refused = client.post("/api/import", json={"text": over})
    assert refused.status_code == 400
    assert "budget" in refused.json()["detail"].lower()
    assert client.get("/api/snapshot").json()["draft"]["picks_made"] == 0


def test_a_log_the_settings_no_longer_fit_explains_itself(client):
    """A 400 carrying the domain sentence, not an opaque 500 on the main read endpoint.

    `_guard(_view, _draft().state())` evaluated the state BEFORE `_guard` was entered,
    so a `DraftError` from `derive()` sailed past the try/except. The screen went blank
    with no message at exactly the moment the message was the whole point -- and the
    error itself already names the team and lists the ones that exist.
    """
    snap = client.get("/api/snapshot").json()
    _buy(client, snap, 0, "Team 2", price=15)

    # Rename the team out from under the live draft, which is a real thing to do by
    # accident in the settings tab mid-draft.
    names = list(get_settings().team_names)
    names[names.index("Team 2")] = "Renamed"
    client.post("/api/settings", json={"team_names": names})

    broken = client.get("/api/snapshot")
    assert broken.status_code == 400
    assert "Team 2" in broken.json()["detail"]


def test_health_reports_the_pool_loaded(client):
    body = client.get("/api/health").json()

    assert body["ok"] is True
    assert body["players"] > 200


def test_a_clone_without_the_projections_page_gets_told_what_to_save(tmp_path, monkeypatch):
    """The repo never ships the paid page, so a fresh clone has none. That must read as
    an instruction (503, with the path), not as an opaque 500."""
    from backend.fbb.api.season_app import app as season_app

    monkeypatch.setenv("PROJECTIONS_PATH", str(tmp_path / "hashtag_projections.html"))
    response = TestClient(season_app).get("/api/league")
    assert response.status_code == 503
    assert "hashtag_projections.html" in response.json()["detail"]
    assert "Getting the projections" in response.json()["detail"]


def test_player_stats_rows_carry_owner_live_line_and_preseason_rank():
    """The Player Stats tab: every projected player, ranked, with who owns him and where
    he stood a week ago and preseason. With no live logs (conftest), all three agree."""
    from backend.fbb.api.season_app import app as season_app

    response = TestClient(season_app).get("/api/players")
    assert response.status_code == 200, response.json()
    data = response.json()
    rows = data["rows"]
    assert [r["rank"] for r in rows] == list(range(1, len(rows) + 1))
    assert {c["key"] for c in data["categories"]} == set(get_settings().categories)
    top = rows[0]
    assert top["preseason"]["rank"] == top["rank"]
    assert top["last_week_rank"] == top["rank"]
    assert data["week_ago"] is not None
    assert top["live_games"] == 0
    assert {"fga", "fta", "mpg", "owner", "value", "stats"} <= set(top)


def test_the_trade_search_pool_is_every_projected_player_best_first():
    """The Trades tab's player search: the whole board, in the board's own order, so a
    search lists the players worth trading for first. No owner -- the page reads that off
    its rosters."""
    from backend.fbb.api.season_app import app as season_app

    response = TestClient(season_app).get("/api/pool")
    assert response.status_code == 200, response.json()
    players = response.json()["players"]
    board = static_board()
    assert [p["person_id"] for p in players] == [
        board.scored.players[i].person_id for i in board.order
    ]
    assert set(players[0]) == {"person_id", "name", "team", "positions"}
