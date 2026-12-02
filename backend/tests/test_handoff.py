"""The draft -> season handoff: what the draft helper exports is what the season helper
starts from, and an import can never lose a live league by accident.

In the suite both apps share one temp store (conftest), so a test drafts through the draft
helper, exports, and imports into the season helper the same way a real league does --
the import REPLACES that store's league with the bundle's, which is the point.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend.fbb import handoff, workspace
from backend.fbb.api import snapshot as snapshot_module
from backend.fbb.api.draft_app import app as draft_app
from backend.fbb.api.season_app import app as season_app
from backend.fbb.league.events import get_draft_log
from backend.fbb.settings import get_settings, reset_settings, update_settings


@pytest.fixture(autouse=True)
def clean():
    get_draft_log().clear()
    reset_settings()
    snapshot_module.invalidate()
    yield
    get_draft_log().clear()
    reset_settings()
    snapshot_module.invalidate()


@pytest.fixture
def draft():
    return TestClient(draft_app)


@pytest.fixture
def season():
    return TestClient(season_app)


def _small_league():
    update_settings(teams=4, team_names=("Me", "Ann", "Bo", "Cy"), roster_spots=3,
                    contributors=3, position_minimums={}, my_team="Ann")


def _run_auction(draft, picks: int = 12) -> list[dict]:
    """Buy the top of the board round-robin. Returns what was bought, in order."""
    board = draft.get("/api/snapshot").json()["board"]
    names = get_settings().team_names
    bought = []
    for i in range(picks):
        row, team = board[i], names[i % len(names)]
        price = 10 + i
        response = draft.post("/api/purchase",
                              json={"person_id": row["person_id"], "team": team, "price": price})
        assert response.status_code == 200, response.json()
        bought.append({"person_id": row["person_id"], "team": team, "price": price})
    return bought


def _export(draft) -> dict:
    response = draft.get("/api/handoff")
    assert response.status_code == 200, response.json()
    # Through JSON and back, exactly as the browser downloads and re-uploads it.
    return json.loads(json.dumps(response.json()))


# -- the round trip ------------------------------------------------------------------

def test_the_season_starts_from_exactly_what_was_drafted(draft, season):
    _small_league()
    bought = _run_auction(draft)
    # A correction mid-auction: the season gets the corrected price, not the keystrokes.
    first = get_draft_log().purchases()[0]
    draft.post("/api/edit", json={"event_id": first.event_id, "price": 33})
    bought[0]["price"] = 33

    bundle = _export(draft)
    assert bundle["format"] == handoff.FORMAT
    assert bundle["summary"]["picks"] == 12 and bundle["summary"]["complete"]
    assert "draft_locked" not in bundle["settings"]
    assert len(bundle["predraft"]["board"]) > 12, "the frozen board is the whole pool"

    # The season app is somewhere else entirely before the import.
    get_draft_log().clear()
    reset_settings()

    dry = season.post("/api/handoff", json={"bundle": bundle, "dry_run": True}).json()
    assert dry["preview"]["teams"] == 4 and dry["preview"]["picks"] == 12
    assert dry["preview"]["my_team"] == "Ann"
    assert not get_draft_log().purchases(), "a dry run writes nothing"

    done = season.post("/api/handoff", json={"bundle": bundle})
    assert done.status_code == 200, done.json()

    settings = get_settings()
    assert settings.team_names == ("Me", "Ann", "Bo", "Cy")
    assert settings.my_team == "Ann" and settings.roster_spots == 3
    assert settings.draft_locked is True, "the season league is post-draft"
    got = [{"person_id": p.person_id, "team": p.team, "price": p.price}
           for p in get_draft_log().purchases()]
    assert got == bought, "same players, same teams, same prices, same order"

    league = done.json()["league"]
    assert league["me"]["name"] == "Ann"
    assert sum(t["spent"] for t in league["teams"]) == sum(b["price"] for b in bought)
    assert season.get("/api/predraft").json()["board"] == bundle["predraft"]["board"]


def test_ir_travels_with_the_player(draft, season):
    _small_league()
    _run_auction(draft)
    bundle = _export(draft)
    bundle["rosters"][0]["ir"] = True
    done = season.post("/api/handoff", json={"bundle": bundle, "replace": True})
    assert done.status_code == 200, done.json()
    assert get_draft_log().purchases()[0].ir is True
    assert not any(p.ir for p in get_draft_log().purchases()[1:])


def test_a_short_draft_imports_and_says_who_is_short(draft, season):
    _small_league()
    _run_auction(draft, picks=10)
    bundle = _export(draft)
    assert bundle["summary"]["complete"] is False
    preview = season.post("/api/handoff", json={"bundle": bundle, "dry_run": True}).json()
    assert preview["preview"]["short_teams"] == ["Bo", "Cy"]


# -- it cannot lose a league -----------------------------------------------------------

def test_a_live_league_is_not_replaced_unasked_and_is_backed_up_when_it_is(
    draft, season, tmp_path,
):
    _small_league()
    _run_auction(draft)
    bundle = _export(draft)

    # The season store already holds a league with rosters.
    before = get_draft_log().export_text()
    refused = season.post("/api/handoff", json={"bundle": bundle})
    assert refused.status_code == 400
    assert "replaces all of them" in refused.json()["detail"]
    assert get_draft_log().export_text() == before, "a refusal writes nothing"

    done = season.post("/api/handoff", json={"bundle": bundle, "replace": True}).json()
    backup = done["imported"]["backup"]
    assert backup, "replacing a league keeps a copy of it"
    from pathlib import Path
    saved = Path(backup) / get_draft_log().path.name
    assert saved.read_text() == before


def test_an_illegal_bundle_is_refused_before_anything_is_written(draft, season):
    _small_league()
    _run_auction(draft)
    bundle = _export(draft)
    bundle["rosters"][1]["person_id"] = bundle["rosters"][0]["person_id"]   # owned twice
    get_draft_log().clear()
    names = get_settings().team_names

    refused = season.post("/api/handoff", json={"bundle": bundle})
    assert refused.status_code == 400
    assert "owned twice" in refused.json()["detail"]
    assert not get_draft_log().purchases()
    assert get_settings().team_names == names


def test_the_bundle_is_checked_against_its_own_league_not_the_current_one(draft, season):
    """A 4-team draft imports into a store currently set up as a 16-team league."""
    _small_league()
    _run_auction(draft)
    bundle = _export(draft)
    get_draft_log().clear()
    reset_settings()                                     # 16 teams, Team 2..16
    assert season.post("/api/handoff", json={"bundle": bundle}).status_code == 200
    assert get_settings().teams == 4


def test_something_that_is_not_a_bundle_says_so(season):
    response = season.post("/api/handoff", json={"bundle": {"text": "a draft log"}})
    assert response.status_code == 400
    assert "not a draft handoff file" in response.json()["detail"]


# -- the two apps are two apps ----------------------------------------------------------

def test_each_app_has_only_its_own_routes(draft, season):
    assert draft.get("/api/waivers").status_code == 404
    # A POST to a route this app lacks falls through to the static mount: 405, not 404.
    assert draft.post("/api/espn/sync", json={}).status_code in (404, 405)
    assert season.get("/api/snapshot").status_code == 404
    assert season.post("/api/preview", json={}).status_code in (404, 405)


def test_the_mode_is_the_app_not_a_setting(draft, season):
    for client in (draft, season):
        response = client.post("/api/settings", json={"draft_locked": True})
        assert response.status_code == 400


def test_the_stores_are_separate_directories(monkeypatch):
    """The redirects come off INSIDE a context, and are back on when it exits.

    Plain `monkeypatch.delenv` here wiped the live league on 2026-12-01: the redirects
    stay off until monkeypatch's own teardown, and that runs AFTER this module's `clean`
    teardown (conftest's autouse fixture asked for monkeypatch first), so `clean` cleared
    the REAL season log and reset the REAL season settings to defaults."""
    from backend.fbb.league.events import draft_log_path
    from backend.fbb.settings import settings_path

    seen = {}
    with monkeypatch.context() as m:
        m.delenv("FBB_SETTINGS_PATH")
        m.delenv("FBB_DRAFT_LOG_PATH")
        for name in workspace.WORKSPACES:
            m.setattr(workspace, "_active", name)
            seen[name] = (settings_path(), draft_log_path())
            assert seen[name][0].parent == workspace.DATA_DIR / name
    assert seen["draft"] != seen["season"]


def test_legacy_files_migrate_by_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "DATA_DIR", tmp_path)
    (tmp_path / "settings.json").write_text(json.dumps({"teams": 2, "draft_locked": True}))
    (tmp_path / "draft_log.jsonl").write_text('{"kind": "record"}\n')
    (tmp_path / "espn.json").write_text("{}")

    assert workspace.migrate_legacy("season")
    assert (tmp_path / "season" / "draft_log.jsonl").exists()
    assert (tmp_path / "season" / "espn.json").exists()
    assert (tmp_path / "draft_log.jsonl").exists(), "copied, never moved"

    assert workspace.migrate_legacy("draft")
    draft_settings = json.loads((tmp_path / "draft" / "settings.json").read_text())
    assert draft_settings["draft_locked"] is False
    assert not (tmp_path / "draft" / "draft_log.jsonl").exists(), "the next draft starts empty"

    assert workspace.migrate_legacy("season") == [], "an existing store is left alone"
