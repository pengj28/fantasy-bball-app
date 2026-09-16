"""Accent handling against the REAL NBA static list.

These assert on NBA person ids rather than on spellings, because ids are permanent
while the static list's own spelling of a name can change between package versions
(it currently ships "Alperen Sengun" unaccented, for instance).

Why this file exists: Hashtag transliterates INCONSISTENTLY. It keeps umlauts, acutes
and circumflexes but strips carons -- it writes "Alperen Sengün" (umlaut kept, S-cedilla
lost), "Vít Krejcí" (both acutes kept, haceks lost) and plain "Nikola Jokic" (everything
lost). So neither side can be trusted to be the accented one, and folding has to happen
on BOTH sides of every comparison. Several of these players are first-round picks; a
silent miss drops them off the board entirely.
"""
from __future__ import annotations

import pytest

from backend.fbb.projections.identity import IdentityResolver, fold_accents, normalize_name

#: Source spelling as Hashtag writes it -> permanent NBA person id.
MARQUEE = {
    "Nikola Jokic": 203999,
    "Luka Doncic": 1629029,
    "Kristaps Porzingis": 204001,
    "Nikola Vucevic": 202696,
    "Jusuf Nurkic": 203994,
    "Bogdan Bogdanovic": 203992,
    "Nikola Jovic": 1631107,
    "Dennis Schröder": 203471,
    "Giannis Antetokounmpo": 203507,
}


@pytest.fixture(scope="module")
def resolver():
    return IdentityResolver(aliases={})


@pytest.mark.parametrize("source_name,expected_id", sorted(MARQUEE.items()))
def test_marquee_accented_players_resolve(resolver, source_name, expected_id):
    person_id, is_real = resolver.resolve(source_name)
    assert is_real, f"{source_name} fell through to a synthetic rookie id"
    assert person_id == expected_id


def test_fold_handles_every_mark_that_appears_in_the_pool():
    """Carons, cedillas, ogoneks, macrons, umlauts, acutes, circumflexes."""
    cases = {
        "Nikola Jokić": "Nikola Jokic",
        "Luka Dončić": "Luka Doncic",
        "Kristaps Porziņģis": "Kristaps Porzingis",
        "Alperen Şengün": "Alperen Sengun",
        "Vít Krejčí": "Vit Krejci",
        "Dennis Schröder": "Dennis Schroder",
        "Pacôme Dadiet": "Pacome Dadiet",
        "Tidjane Salaün": "Tidjane Salaun",
        "Hugo González": "Hugo Gonzalez",
    }
    for accented, plain in cases.items():
        assert fold_accents(accented) == plain


def test_partial_transliteration_still_matches():
    """The real trap: Hashtag keeps SOME marks and drops others, so a source name can
    be neither fully accented nor fully plain."""
    assert normalize_name("Alperen Sengün") == normalize_name("Alperen Şengün")
    assert normalize_name("Vít Krejcí") == normalize_name("Vít Krejčí")


def test_folding_is_symmetric():
    """Folding must be applied to both sides; folding a folded name is a no-op."""
    for name in ["Nikola Jokić", "Vít Krejčí", "Kristaps Porziņģis"]:
        assert normalize_name(name) == normalize_name(fold_accents(name))


def test_no_two_pool_players_share_an_id(resolver):
    """A folding rule that is too aggressive would silently merge two real players,
    grafting one man's projections onto another's identity."""
    names = list(MARQUEE) + ["Nikola Topic", "Deni Avdija", "Lauri Markkanen"]
    ids = [resolver.resolve(n)[0] for n in names]
    assert len(set(ids)) == len(ids)
