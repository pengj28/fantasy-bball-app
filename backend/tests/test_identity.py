"""Identity tests. Every case here was a real bug that silently produced a plausible
but wrong stat line rather than an error."""
from __future__ import annotations

from backend.fbb.projections.identity import (
    SYNTHETIC_ID_BASE, IdentityResolver, fold_accents, normalize_name,
    synthetic_person_id,
)

RETIRED_JACKSON = {"id": 1114, "full_name": "Jaren Jackson", "is_active": False}
ACTIVE_JACKSON = {"id": 1628991, "full_name": "Jaren Jackson Jr.", "is_active": True}
JOKIC = {"id": 203999, "full_name": "Nikola Jokić", "is_active": True}
CLAXTON = {"id": 1629651, "full_name": "Nic Claxton", "is_active": True}
JALEN_WILSON = {"id": 1630592, "full_name": "Jalen Wilson", "is_active": True}


def test_accent_folding():
    assert fold_accents("Nikola Jokić") == "Nikola Jokic"
    assert fold_accents("Kristaps Porziņģis") == "Kristaps Porzingis"
    assert fold_accents("Alperen Şengün") == "Alperen Sengun"


def test_normalize_is_stable_across_spellings():
    assert normalize_name("Nikola Jokić") == normalize_name("Nikola Jokic")
    assert normalize_name("De'Aaron Fox") == "deaaron fox"
    assert normalize_name("Karl-Anthony Towns") == "karl anthony towns"
    assert normalize_name("Jaren Jackson Jr.") == "jaren jackson"


def test_active_player_wins_suffix_collision():
    """Whoever landed last used to win, which is arbitrary -- and a projection for
    Jaren Jackson Jr. resolving to a guard who retired in 2002 then matches nothing in
    any current-season data. Order must not matter."""
    for order in ([RETIRED_JACKSON, ACTIVE_JACKSON], [ACTIVE_JACKSON, RETIRED_JACKSON]):
        resolver = IdentityResolver(nba_players=order, aliases={})
        pid, is_real = resolver.resolve("Jaren Jackson Jr.")
        assert (pid, is_real) == (1628991, True)


def test_unaccented_source_name_matches_accented_nba_name():
    resolver = IdentityResolver(nba_players=[JOKIC], aliases={})
    assert resolver.resolve("Nikola Jokic") == (203999, True)


def test_alias_table_resolves_spelling_variants():
    resolver = IdentityResolver(
        nba_players=[CLAXTON], aliases={"Nicolas Claxton": "Nic Claxton"}
    )
    assert resolver.resolve("Nicolas Claxton") == (1629651, True)


def test_alias_suggestions_are_conservative():
    """Plain string similarity is unsafe: 'Caleb Wilson' scores ~0.85 against 'Jalen
    Wilson', a real and different player. Taking that suggestion grafts one player's
    projections onto another's identity."""
    resolver = IdentityResolver(nba_players=[JALEN_WILSON, CLAXTON], aliases={})
    assert resolver.suggest_alias("Caleb Wilson") == []
    assert resolver.suggest_alias("Nicolas Claxton") == ["Nic Claxton"]


def test_rookies_get_synthetic_ids_above_every_real_id():
    resolver = IdentityResolver(nba_players=[JOKIC], aliases={})
    pid, is_real = resolver.resolve("Cameron Boozer")
    assert is_real is False
    assert pid >= SYNTHETIC_ID_BASE
    assert resolver.unresolved == ["Cameron Boozer"]


def test_synthetic_ids_are_name_derived_not_positional():
    """The draft log persists ids, so re-saving the page mid-draft with one extra
    rookie inserted earlier in the list must not renumber everyone after them."""
    first = IdentityResolver(nba_players=[JOKIC], aliases={})
    a_before = first.resolve("Caleb Wilson")[0]

    second = IdentityResolver(nba_players=[JOKIC], aliases={})
    second.resolve("Brand New Rookie")          # inserted ahead of Caleb this time
    a_after = second.resolve("Caleb Wilson")[0]

    assert a_before == a_after


def test_synthetic_ids_are_deterministic_across_processes():
    assert synthetic_person_id("Caleb Wilson") == synthetic_person_id("Caleb Wilson")


def test_synthetic_id_collision_is_probed_not_duplicated():
    taken = {synthetic_person_id("Caleb Wilson")}
    assert synthetic_person_id("Caleb Wilson", taken=taken) not in taken


def test_with_nobody_active_the_suffix_decides():
    """nba_api 1.12 lists Kevin Porter Jr. as inactive mid-season. Stripping the suffix
    then made him the 1970s Kevin Porter."""
    players = [
        {"id": 77876, "full_name": "Kevin Porter", "is_active": False},
        {"id": 1629645, "full_name": "Kevin Porter Jr.", "is_active": False},
    ]
    resolver = IdentityResolver(players, aliases={"KPJ": "Kevin Porter Jr."})
    assert resolver.find("Kevin Porter Jr.") == 1629645
    assert resolver.resolve("KPJ") == (1629645, True)
    assert resolver.find("Kevin Porter") == 77876

    # A source that drops the suffix still finds the one who plays.
    players[1]["is_active"] = True
    assert IdentityResolver(players, aliases={}).find("Kevin Porter") == 1629645
