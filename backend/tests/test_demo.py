"""The free projections page, and the switch that keeps the demo off the real stores."""
from __future__ import annotations

import pytest

from backend.fbb import workspace
from backend.fbb.projections.hashtag import parse_projections
from backend.scripts import build_free_projections as free


def test_the_free_page_reads_back_through_the_ordinary_parser(tmp_path):
    players = free.project("2025-26", "2024-25")
    page = tmp_path / "free.html"
    page.write_text(free.render(players, "test"), encoding="utf-8")

    parsed = {p.name: p for p in parse_projections(page)}
    assert len(parsed) == len(players)
    top = players[0]
    assert parsed[top["name"]].pts == pytest.approx(top["pts"], abs=0.01)
    assert parsed[top["name"]].fga == pytest.approx(top["fga"], abs=0.01)
    assert "/".join(parsed[top["name"]].positions) == top["pos"].replace(",", "/")


def test_it_will_not_replace_a_page_already_there(tmp_path, monkeypatch):
    page = tmp_path / "hashtag_projections.html"
    page.write_text("the paid page")
    monkeypatch.setattr("sys.argv", ["build_free_projections.py", "--out", str(page)])
    assert free.main() == 1
    assert page.read_text() == "the paid page"


def test_stores_dir_moves_both_stores_and_the_legacy_lookup(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    (real / "settings.json").write_text("{}")       # a real league's pre-split file
    monkeypatch.setattr(workspace, "DATA_DIR", real)
    monkeypatch.setenv("FBB_STORES_DIR", str(tmp_path / "demo"))

    for name in workspace.WORKSPACES:
        assert workspace.workspace_dir(name) == tmp_path / "demo" / name
        assert workspace.migrate_legacy(name) == []  # and it is not copied into the demo
    assert not (tmp_path / "demo").exists()
