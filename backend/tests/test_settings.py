"""Settings must be read at call time. A value captured at import silently ignores
every later edit, and the failure only surfaces mid-draft."""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.fbb.settings import (
    LeagueSettings, get_settings, reset_settings, settings_version, update_settings,
)


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


def test_defaults_match_the_league():
    s = get_settings()
    assert (s.teams, s.budget, s.roster_spots, s.contributors) == (16, 200, 9, 7)
    assert s.total_roster_spots == 144
    assert s.total_budget == 3200
    assert s.kappa == pytest.approx(14 / 13, abs=1e-9)


def test_edit_propagates_without_restart():
    """The whole point of the call-time rule."""
    assert get_settings().teams == 16
    update_settings(teams=12)
    assert get_settings().teams == 12
    assert get_settings().total_roster_spots == 108


def test_resizing_teams_keeps_team_names_consistent():
    update_settings(teams=12)
    assert len(get_settings().team_names) == 12
    update_settings(teams=18)
    assert len(get_settings().team_names) == 18


def test_version_bumps_on_every_edit():
    before = settings_version()
    update_settings(budget=250)
    assert settings_version() > before


def test_unknown_field_raises_rather_than_being_ignored():
    with pytest.raises(ValueError, match="unknown settings field"):
        update_settings(teemz=16)


def test_position_constraints_are_editable():
    update_settings(position_maximums={"C": 2}, position_minimums={"PG": 2, "C": 1})
    s = get_settings()
    assert s.position_maximums["C"] == 2
    assert s.position_minimums["PG"] == 2


def test_contributors_cannot_exceed_roster_spots():
    with pytest.raises(ValueError, match="cannot exceed roster_spots"):
        update_settings(contributors=12)


def test_budget_must_cover_the_roster_at_minimum_bid():
    with pytest.raises(ValueError, match="cannot fill"):
        update_settings(budget=5)


def test_kappa_tracks_contributors():
    update_settings(contributors=13, roster_spots=13)
    assert get_settings().kappa == pytest.approx(26 / 25, abs=1e-9)


def test_settings_snapshot_is_frozen():
    with pytest.raises(Exception):
        get_settings().teams = 99


def test_from_dict_rejects_unknown_fields():
    with pytest.raises(ValueError, match="unknown settings field"):
        LeagueSettings.from_dict({"teams": 16, "bogus": 1})


def test_tests_never_write_to_the_real_settings_file():
    """Regression: a prior run of this suite left roster_spots=13 in the live config.

    reset_settings() restored memory but not disk, so the file and the process
    disagreed -- and the next real run silently loaded a 13-spot league. Settings now
    persist on reset, and the suite is redirected to a temp path via FBB_SETTINGS_PATH.
    """
    import os
    from pathlib import Path
    from backend.fbb.settings import DATA_DIR, settings_path

    assert os.environ.get("FBB_SETTINGS_PATH"), "conftest must redirect settings"
    assert settings_path() != DATA_DIR / "settings.json"
    update_settings(roster_spots=13, contributors=13)
    assert not (DATA_DIR / "settings.json").exists() or \
        __import__("json").loads((DATA_DIR / "settings.json").read_text())["roster_spots"] != 13


def test_reset_persists_so_disk_and_memory_agree():
    import json
    from backend.fbb.settings import settings_path

    update_settings(roster_spots=13, contributors=13)
    reset_settings()
    on_disk = json.loads(Path(settings_path()).read_text())
    assert on_disk["roster_spots"] == get_settings().roster_spots == 9
