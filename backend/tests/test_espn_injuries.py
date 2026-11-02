"""ESPN injury designations -> person ids, for the tags beside player names.

Offline: every test hands `injuries_payload` a fake fetch. The response shape is the one
measured on the live league (`espn/injuries.py` docstring).
"""
from __future__ import annotations

import json

import pytest

from backend.fbb.espn import config as espn_config
from backend.fbb.espn import injuries
from backend.fbb.espn.client import EspnUnavailable
from backend.fbb.espn.config import EspnConfig

POOL = [(1, "Joel Embiid"), (2, "Jalen Williams"), (3, "Grant Williams"),
        (4, "Stephen Curry"), (5, "Jalen Johnson")]


def player(espn_id: int, name: str, status: str | None, where: str = "ONTEAM") -> dict:
    body = {"id": espn_id, "fullName": name}
    if status is not None:
        body["injuryStatus"] = status
    return {"id": espn_id, "status": where, "player": body}


RAW = {"players": [
    player(10, "Joel Embiid", "DAY_TO_DAY"),
    player(20, "Jalen Williams", "OUT"),
    player(30, "Grant Williams", "OUT", "FREEAGENT"),
    player(40, "Stephen Curry", "ACTIVE"),
    player(50, "Jalen Johnson", None),
    player(60, "Kingston Flemings", "SUSPENSION", "FREEAGENT"),
]}


class FakeFetch:
    def __init__(self, raw=RAW, error: Exception | None = None):
        self.raw, self.error, self.calls = raw, error, []

    def __call__(self, league_id, season, credentials, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return self.raw


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def linked():
    injuries.clear_cache()
    espn_config.save_config(EspnConfig(league_id=777, season=2027))
    yield
    injuries.clear_cache()
    espn_config.save_config(EspnConfig())


def test_only_designated_players_come_back_keyed_by_person_id():
    out = injuries.injuries_payload(POOL, fetch=FakeFetch(), clock=Clock())
    # ACTIVE and a missing status are both "nothing to show". The suspended rookie is
    # nobody in this pool, so he lands under an off-pool id that no roster here holds.
    assert {k: v for k, v in out["players"].items() if int(k) < 100} == {
        "1": "DAY_TO_DAY", "2": "OUT", "3": "OUT",
    }
    assert out["error"] is None and out["fetched"]


def test_the_request_asks_for_the_whole_pool_with_a_sort():
    fetch = FakeFetch()
    injuries.injuries_payload(POOL, fetch=fetch, clock=Clock())
    (kw,) = fetch.calls
    assert kw["views"] == ("kona_player_info",)
    players = json.loads(kw["headers"]["x-fantasy-filter"])["players"]
    # Free agents for the wire, rostered players for every roster, and ESPN refuses a
    # limit without a sort.
    assert set(players["filterStatus"]["value"]) == {"FREEAGENT", "WAIVERS", "ONTEAM"}
    assert "sortPercOwned" in players


def test_a_manual_decision_from_the_sync_is_honoured():
    # The sync was told ESPN 20 is person 3; the tag must follow that slot, not the name.
    espn_config.update_config(player_map={20: 3})
    raw = {"players": [player(20, "Jalen Williams", "OUT")]}
    out = injuries.injuries_payload(POOL, fetch=FakeFetch(raw), clock=Clock())
    assert out["players"] == {"3": "OUT"}


def test_an_ambiguous_name_gets_no_tag_rather_than_a_guess():
    # A made-up Williams nba_api cannot place: neither Williams in the pool, but might
    # be a misspelling of either.
    raw = {"players": [player(70, "Zebulon Williams", "OUT")]}
    out = injuries.injuries_payload(POOL, fetch=FakeFetch(raw), clock=Clock())
    assert out["players"] == {}


def test_espn_is_asked_once_per_window_and_a_failure_keeps_the_last_tags():
    clock, good = Clock(), FakeFetch()
    first = injuries.injuries_payload(POOL, fetch=good, clock=clock)
    clock.now += 10
    injuries.injuries_payload(POOL, fetch=good, clock=clock)
    assert len(good.calls) == 1

    clock.now += injuries.CACHE_SECONDS
    bad = FakeFetch(error=EspnUnavailable("Could not reach ESPN"))
    out = injuries.injuries_payload(POOL, fetch=bad, clock=clock)
    assert out["players"] == first["players"]
    assert out["error"] == "Could not reach ESPN"

    # The failure waits out its window too, rather than hitting a dead ESPN every load.
    clock.now += 10
    injuries.injuries_payload(POOL, fetch=bad, clock=clock)
    assert len(bad.calls) == 1


def test_no_link_means_no_request_and_no_tags():
    espn_config.save_config(EspnConfig())
    fetch = FakeFetch()
    assert injuries.injuries_payload(POOL, fetch=fetch, clock=Clock())["players"] == {}
    assert fetch.calls == []
