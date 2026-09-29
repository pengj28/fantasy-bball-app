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
    assert (s.teams, s.budget, s.roster_spots, s.contributors) == (16, 200, 7, 7)
    assert s.total_roster_spots == 112
    assert s.total_budget == 3200
    # 14/13: kappa is 2N/(2N-1) over CONTRIBUTING players. The league now rosters seven
    # with no bench, so every rostered player contributes and N is exactly 7. This read
    # 18/17 while the league rostered nine -- the constant tracks the rules, and the
    # assertion exists so a roster-size change cannot move it silently.
    assert s.kappa == pytest.approx(14 / 13, abs=1e-9)


def test_edit_propagates_without_restart():
    """The whole point of the call-time rule."""
    assert get_settings().teams == 16
    update_settings(teams=12)
    assert get_settings().teams == 12
    assert get_settings().total_roster_spots == 12 * get_settings().roster_spots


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


def test_position_minimums_are_editable():
    """The minimums are the only position setting left; the maximums were retired."""
    update_settings(position_minimums={"PG": 2, "C": 1})
    assert get_settings().position_minimums["PG"] == 2


def test_a_retired_settings_field_on_disk_is_dropped_rather_than_rejected():
    """`position_maximums` sat in the live config when it was removed.

    The strict unknown-field check is there to catch TYPOS, and rejecting the whole file
    over a key this codebase itself wrote would have booted a default 16-team league over
    a real 20-team one, behind a single printed WARNING. So a retired field loads as a
    no-op -- and `to_dict` never writes it back, so the next save cleans the file up.
    """
    loaded = LeagueSettings.from_dict({"teams": 4, "position_maximums": {"C": 3}})
    assert loaded.teams == 4
    assert "position_maximums" not in loaded.to_dict()

    with pytest.raises(ValueError, match="unknown settings field"):
        LeagueSettings.from_dict({"position_maximumz": {"C": 3}})


def test_ir_slots_default_to_two_and_are_editable():
    assert get_settings().ir_slots == 2
    update_settings(ir_slots=1)
    assert get_settings().ir_slots == 1
    with pytest.raises(ValueError, match="ir_slots must be >= 0"):
        update_settings(ir_slots=-1)


def test_contributors_cannot_exceed_roster_spots():
    with pytest.raises(ValueError, match="cannot exceed roster_spots"):
        update_settings(contributors=12)


def test_budget_must_cover_the_roster_at_minimum_bid():
    with pytest.raises(ValueError, match="cannot fill"):
        update_settings(budget=5)


def test_categories_to_win_is_a_majority_of_the_active_set():
    """The league rule is "most categories", not a stored number.

    A hardcoded 5 was correct for exactly as long as the league had 9 categories; at 11
    it silently asks for a plurality instead of a majority and nothing errors. Deriving
    it is what makes the two impossible to disagree.
    """
    from backend.fbb.settings import ALL_CATEGORIES

    nine = ("fg_pct", "ft_pct", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov")
    assert LeagueSettings(categories=nine).categories_to_win == 5
    # Whatever ALL_CATEGORIES currently holds, the threshold tracks it.
    live = LeagueSettings()
    assert live.categories_to_win == len(live.categories) // 2 + 1
    assert len(ALL_CATEGORIES) % 2 == 1


def test_an_even_category_count_is_refused():
    """An even set makes a drawn matchup real, which every complementarity invariant in
    this codebase assumes away -- the league board asserts all 240 ordered pairs sum to
    1.0 to 1e-12. Refusing the config is honest; scoring half a tie as a win is not."""
    with pytest.raises(ValueError, match="even count"):
        LeagueSettings(categories=("pts", "reb", "ast", "stl")).validate()


def test_an_empty_category_set_is_refused():
    with pytest.raises(ValueError, match="at least one category"):
        LeagueSettings(categories=()).validate()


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
    assert on_disk["roster_spots"] == get_settings().roster_spots == 7


# -- the category set is a setting, and the league has proved it twice ----------

def test_the_league_scores_nine_categories_by_default():
    """The default is the league's real rule, not the union of everything supported.

    `ALL_CATEGORIES` is the VALIDATION universe -- it carries `pf` and `fgmi` so a config
    naming them is accepted -- and using it as the default is what made a fresh install
    price an eleven-category league after the 2026-09-22 revert.
    """
    from backend.fbb.settings import ALL_CATEGORIES, DEFAULT_CATEGORIES

    settings = LeagueSettings()
    assert settings.categories == DEFAULT_CATEGORIES
    assert len(settings.categories) == 9
    assert "pf" not in settings.categories
    assert "fgmi" not in settings.categories
    # Still supported, just not scored -- that distinction is the whole design.
    assert set(DEFAULT_CATEGORIES) < set(ALL_CATEGORIES)


def test_re_adding_fouls_is_a_settings_edit_and_moves_the_threshold():
    """The 9 -> 11 -> 9 round trip has to cost one edit, not a release.

    This is the property the whole category-set design exists for: the league changed its
    scoring twice in five days, and the matchup threshold, the punt menu and the board's
    columns all have to follow without anyone remembering to update them.
    """
    from backend.fbb.model.punt import active_menu

    assert get_settings().categories_to_win == 5
    nine_menu = {s.name for s in active_menu()}

    update_settings(categories=[*get_settings().categories, "pf", "fgmi"])

    assert get_settings().categories_to_win == 6
    eleven_menu = {s.name for s in active_menu()}
    # Builds that concede fouls only mean something once fouls are scored.
    assert "Punt PF" not in nine_menu and "Punt PF" in eleven_menu
    # And the reverse: PTS stops being a coherent punt once FGMI cancels most of it.
    assert "Punt PTS" in nine_menu and "Punt PTS" not in eleven_menu
