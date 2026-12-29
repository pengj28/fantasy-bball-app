"""The ESPN roster sync: parse, match, diff, apply. Offline throughout.

The two ways a sync can lie without looking wrong are each pinned here, because they are
the ones docs/espn-integration.md was written around:

  1. Running the same sync twice must change nothing the second time. A sync that is not
     idempotent double-applies a trade, and a doubled trade leg looks like a plausible
     roster. `test_a_second_sync_is_a_no_op`.
  2. A name that might be a projected player must never be guessed at. Matching "Moe
     Wagner" to nobody would impute his slot; matching "Caleb Wilson" to Jalen Wilson
     would graft one man's projection onto another's slot. Both look like ordinary
     numbers. `test_a_surname_collision_blocks_rather_than_guessing`.

Everything runs on a hand-built league in the response shape ESPN really returns, plus
one scrubbed real response (`fixtures/espn_league_2019.json`) for the parser.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.fbb.espn import config as espn_config
from backend.fbb.espn.client import EspnUnavailable, parse_league
from backend.fbb.espn.config import EspnConfig, default_season, get_config, update_config
from backend.fbb.espn.identity import (
    AMBIGUOUS, ESPN_ID_BASE, NBA, OFFPOOL, POOL, PlayerMatcher,
)
from backend.fbb.espn.sync import adopt_league, run_sync, suggest_links
from backend.fbb.league.events import DraftLogError, get_draft_log
from backend.fbb.league.state import Draft, DraftError
from backend.fbb.settings import DEFAULT_CATEGORIES, LeagueSettings, get_settings, reset_settings

FIXTURE = Path(__file__).parent / "fixtures" / "espn_league_2019.json"

POOL_PLAYERS = [
    (101, "Nikola Jokić"), (102, "Jalen Williams"), (103, "Jalen Wilson"),
    (104, "Herbert Jones"), (105, "Moritz Wagner"), (106, "Jaren Jackson Jr."),
    (107, "Stephen Curry"), (108, "LeBron James"), (109, "Kevin Durant"),
    (110, "Tyrese Haliburton"), (111, "Anthony Edwards"), (112, "Devin Booker"),
]
NAMES = dict(POOL_PLAYERS)
#: nba_api stand-in: the spellings its static list (plus aliases) would resolve.
NBA_IDS = {"herb jones": 104, "fresh rookie": 1_642_000}


def nba(name: str):
    from backend.fbb.projections.identity import normalize_name
    return NBA_IDS.get(normalize_name(name))


def espn_id(pid: int) -> int:
    return 5000 + pid


# -- building ESPN-shaped responses ----------------------------------------------

def entry(pid: int | None = None, *, name: str | None = None, ir: bool = False,
          espn: int | None = None, acquired: str = "ADD") -> dict:
    player_id = espn if espn is not None else espn_id(pid)
    return {
        "playerId": player_id,
        "lineupSlotId": 13 if ir else 0,
        "acquisitionType": acquired,
        "playerPoolEntry": {"id": player_id, "player": {
            "id": player_id, "fullName": name or NAMES[pid],
        }},
    }


def pending_trade(*moves: tuple[int, int, int | None], status: str = "PENDING",
                  kind: str = "TRADE_ACCEPT") -> dict:
    """One `pendingTransactions` entry, in the shape ESPN returned for the live league.
    Each move is (pid, from team, to team or None for a required drop)."""
    return {
        "id": "tx-" + "-".join(str(m[0]) for m in moves), "type": kind, "status": status,
        "isPending": True, "processDate": 1792599256791,
        "teamActions": {str(m[1]): "ACCEPTED" for m in moves},
        "items": [
            {"playerId": espn_id(pid), "fromTeamId": src, "toTeamId": dst or -1,
             "type": "TRADE" if dst else "DROP", "toLineupSlotId": -1}
            for pid, src, dst in moves
        ],
    }


def raw_league(rosters: dict[int, list[dict]], *, names: dict[int, str] | None = None,
               draft: list[tuple[int, int, int]] = (), pending: list[dict] = ()) -> dict:
    """`rosters` is ESPN team id -> entries; `draft` is (pid, team id, bid)."""
    names = names or {}
    return {
        "id": 777, "seasonId": 2027,
        "settings": {
            "name": "Test League", "size": len(rosters),
            "rosterSettings": {"lineupSlotCounts": {"0": 3, "12": 0, "13": 1}},
            "draftSettings": {"type": "AUCTION", "auctionBudget": 200},
            "scoringSettings": {"scoringType": "H2H_MOST_CATEGORIES", "scoringItems": [
                {"statId": s} for s in (19, 20, 17, 0, 6, 3, 2, 1, 11)
            ]},
        },
        "teams": [
            {"id": tid, "name": names.get(tid, f"ESPN {tid}"), "abbrev": f"E{tid}",
             "owners": [f"{{OWNER-{tid}}}"], "roster": {"entries": entries}}
            for tid, entries in rosters.items()
        ],
        "pendingTransactions": list(pending),
        "draftDetail": {"drafted": bool(draft), "picks": [
            {"playerId": espn_id(pid), "teamId": tid, "bidAmount": bid}
            for pid, tid, bid in draft
        ]},
    }


class FakeEspn:
    """Stands in for `fetch_league`: returns whatever league the test last set."""

    def __init__(self, raw: dict | None = None):
        self.raw = raw
        self.calls = 0

    def __call__(self, league_id, season, credentials):
        self.calls += 1
        if isinstance(self.raw, Exception):
            raise self.raw
        return parse_league(self.raw)


# -- fixtures --------------------------------------------------------------------

TEAMS = ("A", "B", "C")
LINKS = {1: "A", 2: "B", 3: "C"}


@pytest.fixture(autouse=True)
def clean_state():
    reset_settings(LeagueSettings(
        teams=3, team_names=TEAMS, my_team="A", roster_spots=3, contributors=3,
        ir_slots=1, position_minimums={}, draft_locked=True,
    ))
    get_draft_log().clear()
    espn_config.save_config(EspnConfig(league_id=777, season=2027, team_map=LINKS))
    espn_config.save_credentials(None, None)
    yield
    get_draft_log().clear()
    reset_settings()
    espn_config.save_config(EspnConfig())


def draft() -> Draft:
    return Draft(get_draft_log())


def seed(rosters: dict[str, list[tuple[int, int]]]) -> None:
    """Our side: team -> [(pid, price)], written straight to the log."""
    log = get_draft_log()
    for team, players in rosters.items():
        for pid, price in players:
            log.record(pid, team, price)


def roster(team: str) -> dict[int, tuple[int, bool]]:
    """pid -> (price, ir) for one team, from the replayed log."""
    return {p.person_id: (p.price, p.ir) for p in draft().state().team(team).purchases}


def sync(fake: FakeEspn, **kw) -> dict:
    return run_sync(draft(), POOL_PLAYERS, fetch=fake, nba=nba, **kw)


BASE = {"A": [(101, 60), (102, 30), (103, 10)],
        "B": [(104, 50), (105, 20), (106, 5)],
        "C": [(107, 40), (108, 40), (109, 1)]}


def espn_base() -> dict[int, list[dict]]:
    return {1: [entry(101), entry(102), entry(103)],
            2: [entry(104), entry(105), entry(106)],
            3: [entry(107), entry(108), entry(109)]}


# -- the parser, on a real response ------------------------------------------------

def test_the_parser_reads_a_real_espn_response():
    league = parse_league(json.loads(FIXTURE.read_text()))

    assert [t.name for t in league.teams] == ["Team A", "Team B", "Team C"]
    first = {e.name: e for e in league.teams[0].roster}
    assert first["Jrue Holiday"].on_ir and not first["Andre Drummond"].on_ir
    assert first["Andre Drummond"].acquisition == "DRAFT"
    # Slots 0-7 and PF/C once each, UT twice, five bench: 16 non-IR, 11 of them starters.
    assert (league.info.roster_spots, league.info.starters, league.info.ir_slots) == (16, 11, 2)
    assert (league.info.draft_type, league.info.budget) == ("AUCTION", 250)
    assert league.info.scoring_type == "H2H_POINTS"
    assert len(league.draft) == 48 and all(bid >= 0 for _, bid in league.draft.values())


def test_rosters_are_read_as_of_the_transaction_period():
    """A trade ESPN processed overnight only shows in the NEXT scoring period's rosters,
    and it has already left the pending list -- so today's rosters would undo it."""
    from backend.fbb.espn.client import fetch_league
    today = espn_base()
    tomorrow = espn_base()
    tomorrow[1][0], tomorrow[2][0] = entry(104), entry(101)
    calls = []

    def fake(league_id, season, credentials, scoring_period=None):
        calls.append(scoring_period)
        raw = raw_league(tomorrow if scoring_period == 2 else today)
        raw.update(scoringPeriodId=scoring_period or 1,
                   status={"transactionScoringPeriod": 2})
        return raw

    league = fetch_league(777, 2027, {}, fetch=fake)
    assert calls == [None, 2]
    assert {e.name for e in league.team(1).roster} == {"Herbert Jones", "Jalen Williams",
                                                       "Jalen Wilson"}


def test_a_finished_season_is_read_in_one_request():
    from backend.fbb.espn.client import fetch_league
    calls = []

    def fake(league_id, season, credentials, scoring_period=None):
        calls.append(scoring_period)
        raw = raw_league(espn_base())
        raw.update(scoringPeriodId=178, status={"transactionScoringPeriod": 178})
        return raw

    fetch_league(777, 2019, {}, fetch=fake)
    assert calls == [None]


def test_the_season_is_numbered_by_the_year_it_ends():
    from datetime import date
    assert default_season(date(2026, 10, 20)) == 2027
    assert default_season(date(2027, 3, 1)) == 2027
    assert default_season(date(2027, 8, 1)) == 2028


# -- matching ------------------------------------------------------------------------

def test_the_matcher_folds_accents_and_suffixes_and_uses_nba_ids():
    matcher = PlayerMatcher(POOL_PLAYERS, nba_lookup=nba)
    assert matcher.match(1, "Nikola Jokic").person_id == 101
    assert matcher.match(2, "Jaren Jackson").kind == POOL
    herb = matcher.match(3, "Herb Jones")
    assert (herb.kind, herb.person_id) == (NBA, 104)


def test_a_surname_collision_blocks_rather_than_guessing():
    """'Moe' is not a prefix of 'Moritz', so a prefix rule would call him a stranger and
    impute his slot; 'Caleb' against 'Jalen' Wilson is a different man. Neither may be
    decided by the matcher."""
    matcher = PlayerMatcher(POOL_PLAYERS, nba_lookup=nba)
    moe = matcher.match(1, "Moe Wagner")
    caleb = matcher.match(2, "Caleb Wilson")
    assert moe.kind == caleb.kind == AMBIGUOUS
    assert [n for _, n in moe.candidates] == ["Moritz Wagner"]
    assert moe.person_id is None


def test_a_real_nba_id_clears_namesakes_who_have_their_own():
    """Lou Williams resolves to his own NBA id, so the Jalen Williams in the projections
    -- who has a different real id -- cannot be him. Only a projected namesake on a
    SYNTHETIC id (a spelling nba_api did not know) is still a doubt."""
    pool = POOL_PLAYERS + [(900_000_123, "Karim Wilson")]
    ids = {"lou williams": 200_000, "caleb wilson": 200_001}
    lookup = lambda name: ids.get(" ".join(name.lower().split()))   # noqa: E731
    matcher = PlayerMatcher(pool, nba_lookup=lookup)

    lou = matcher.match(1, "Lou Williams")
    assert (lou.kind, lou.person_id) == (OFFPOOL, 200_000)
    caleb = matcher.match(2, "Caleb Wilson")
    assert caleb.kind == AMBIGUOUS
    assert [n for _, n in caleb.candidates] == ["Karim Wilson"]


def test_an_off_pool_player_never_gets_a_minted_id():
    """Real NBA id when there is one, else the ESPN-derived range -- never a synthetic
    projections id that could collide with a real rookie's row."""
    matcher = PlayerMatcher(POOL_PLAYERS, nba_lookup=nba)
    known = matcher.match(42, "Fresh Rookie")
    unknown = matcher.match(43, "Nobody Atall")
    assert (known.kind, known.person_id) == (OFFPOOL, 1_642_000)
    assert (unknown.kind, unknown.person_id) == (OFFPOOL, ESPN_ID_BASE + 43)
    assert unknown.person_id < 900_000_000


def test_a_human_decision_is_remembered_both_ways():
    matcher = PlayerMatcher(POOL_PLAYERS, manual={1: 105, 2: None}, nba_lookup=nba)
    assert matcher.match(1, "Moe Wagner").person_id == 105
    assert matcher.match(2, "Caleb Wilson").kind == OFFPOOL


# -- the diff, transaction by transaction --------------------------------------------

def test_matching_rosters_produce_an_empty_sync():
    seed(BASE)
    before = len(get_draft_log().events)
    result = sync(FakeEspn(raw_league(espn_base())))
    assert result["status"] == "clean" and result["changes"] == []
    assert len(get_draft_log().events) == before


def test_a_trade_swaps_players_between_slots_and_moves_no_money():
    seed(BASE)
    league = espn_base()
    league[1][0], league[2][0] = entry(104), entry(101)   # Jokić <-> Jones
    result = sync(FakeEspn(raw_league(league)))

    assert result["status"] == "applied"
    assert [c["kind"] for c in result["changes"]] == ["trade"]
    # Each slot keeps its auction price; only the player in it changed.
    assert roster("A")[104] == (60, False) and roster("B")[101] == (50, False)
    state = draft().state()
    assert (state.team("A").spent, state.team("B").spent) == (100, 75)


def test_a_second_sync_is_a_no_op():
    """Idempotence, the property that stops a trade being applied twice."""
    seed(BASE)
    league = espn_base()
    league[1][0], league[2][0] = entry(104), entry(101)
    league[3][2] = entry(110)                              # and a waiver swap
    fake = FakeEspn(raw_league(league))
    assert sync(fake)["status"] == "applied"
    events = len(get_draft_log().events)

    again = sync(fake)
    assert again["status"] == "clean" and again["changes"] == []
    assert len(get_draft_log().events) == events


def test_an_add_paired_with_a_drop_is_one_edit_of_the_slot():
    seed(BASE)
    league = espn_base()
    league[3][2] = entry(110)                              # Durant out, Haliburton in
    events = len(get_draft_log().events)
    result = sync(FakeEspn(raw_league(league)))

    assert sorted(c["kind"] for c in result["changes"]) == ["add", "drop"]
    assert len(get_draft_log().events) == events + 1
    assert roster("C") == {107: (40, False), 108: (40, False), 110: (1, False)}


def test_an_ir_move_and_a_pickup_into_the_opened_slot():
    seed(BASE)
    league = espn_base()
    league[1] = [entry(101, ir=True), entry(102), entry(103), entry(111)]
    result = sync(FakeEspn(raw_league(league)))

    assert result["status"] == "applied"
    assert sorted(c["kind"] for c in result["changes"]) == ["add", "ir"]
    assert roster("A") == {101: (60, True), 102: (30, False), 103: (10, False),
                           111: (0, False)}


def test_an_unpaired_drop_is_a_delete():
    seed(BASE)
    league = espn_base()
    league[2] = league[2][:2]
    sync(FakeEspn(raw_league(league)))
    assert 106 not in roster("B")
    assert 106 not in draft().state().drafted_ids


def test_an_espn_team_rename_changes_nothing():
    """Links key on ESPN's stable team id, never its display name."""
    seed(BASE)
    result = sync(FakeEspn(raw_league(espn_base(), names={1: "Brand New Name"})))
    assert result["status"] == "clean"


def test_an_off_pool_signing_is_reported_and_named():
    seed(BASE)
    league = espn_base()
    league[3][2] = entry(espn=9999, name="Nobody Atall")
    result = sync(FakeEspn(raw_league(league)))

    assert result["status"] == "applied"
    assert [n["name"] for n in result["notes"]] == ["Nobody Atall"]
    assert ESPN_ID_BASE + 9999 in roster("C")
    assert get_config().offpool_names[ESPN_ID_BASE + 9999] == "Nobody Atall"


# -- accepted trades ESPN has not processed yet -----------------------------------
# ESPN holds an accepted trade for a 24-hour review, and nobody moves until it processes:
# until then the players' games count for the teams they are leaving. So the log mirrors
# the rosters ESPN shows, and the trade is kept aside as dated moves for the Matchup sim.

HELD = pending_trade((101, 1, 2), (104, 2, 1))


def test_an_accepted_trade_moves_nobody_until_espn_processes_it():
    seed(BASE)
    before = len(get_draft_log().events)

    result = sync(FakeEspn(raw_league(espn_base(), pending=[HELD])))
    assert result["status"] == "clean", result
    assert len(get_draft_log().events) == before
    assert 101 in roster("A") and 104 in roster("B")
    [note] = result["notes"]
    assert note["kind"] == "pending_trade" and note["text"].startswith("Not moved yet")
    assert "A gets Herbert Jones" in note["text"]


def test_the_held_trade_is_kept_as_dated_moves_for_the_matchup_sim():
    seed(BASE)
    sync(FakeEspn(raw_league(espn_base(), pending=[HELD])))
    moves = {m["person_id"]: m for m in get_config().moves}
    assert set(moves) == {101, 104}
    jokic = moves[101]
    assert jokic["kind"] == "trade"
    assert jokic["before"] == {"team": "A", "ir": False}
    assert jokic["after"] == {"team": "B", "ir": False}
    # processDate 2026-10-21 16:14 UTC is 12:14 PM Eastern: before the lock, same day.
    assert jokic["effective"] == "2026-10-21"


def test_a_trade_recorded_here_early_is_reverted_until_it_goes_through():
    """The opposite of the first live sync's fix, on purpose: a trade recorded the moment
    it is accepted would put a player's games on his new team a day early."""
    seed(BASE)
    draft().trade("A", "B", [101], [104])
    result = sync(FakeEspn(raw_league(espn_base(), pending=[HELD])))
    assert result["status"] == "applied"
    assert 101 in roster("A") and 104 in roster("B")


def test_a_processed_trade_comes_in_and_leaves_the_dated_moves():
    seed(BASE)
    fake = FakeEspn(raw_league(espn_base(), pending=[HELD]))
    sync(fake)
    done = espn_base()
    done[1][0], done[2][0] = entry(104), entry(101)
    fake.raw = raw_league(done)
    assert sync(fake)["status"] == "applied"
    assert 104 in roster("A") and 101 in roster("B")
    assert get_config().moves == ()


def test_a_vetoed_trade_simply_drops_out():
    seed(BASE)
    fake = FakeEspn(raw_league(espn_base(), pending=[HELD]))
    sync(fake)
    fake.raw = raw_league(espn_base())
    assert sync(fake)["status"] == "clean"
    assert get_config().moves == ()


def test_an_unaccepted_offer_moves_nobody():
    seed(BASE)
    offer = pending_trade((101, 1, 2), (104, 2, 1), kind="TRADE_PROPOSAL")
    assert sync(FakeEspn(raw_league(espn_base(), pending=[offer])))["status"] == "clean"
    assert get_config().moves == ()


def test_a_trade_that_needs_a_drop_dates_the_drop_too():
    """Two for one into a full roster: ESPN puts the receiver's drop in the trade."""
    seed(BASE)
    trade = pending_trade((101, 1, 2), (102, 1, 2), (104, 2, 1), (106, 2, None))
    assert sync(FakeEspn(raw_league(espn_base(), pending=[trade])))["status"] == "clean"
    moves = {m["person_id"]: m for m in get_config().moves}
    assert moves[106]["before"] == {"team": "B", "ir": False}
    assert moves[106]["after"] == {"team": None, "ir": False}
    assert moves[102]["after"]["team"] == "B"


@pytest.mark.parametrize("utc, day", [
    ("2026-10-21T04:32:00+00:00", "2026-10-21"),   # 12:32 AM ET, the live league's trade
    ("2026-10-24T17:49:48+00:00", "2026-10-24"),   # 1:49 PM ET, before the night's games
    ("2026-10-24T23:30:00+00:00", "2026-10-25"),   # 7:30 PM ET, past the lock: tomorrow
])
def test_a_held_trade_counts_from_the_day_it_processes_until_the_lock(utc, day):
    from datetime import date
    from backend.fbb.espn.client import PendingTrade
    assert PendingTrade("t", utc, ()).effective_day == date.fromisoformat(day)


def test_a_move_espn_made_after_the_lock_counts_from_tomorrow():
    """ESPN has processed it, so the log takes it now; tonight's games are still the old
    team's, which the dated move says."""
    from dataclasses import replace
    from datetime import date
    seed(BASE)
    today = parse_league(raw_league(espn_base())).teams
    tomorrow = espn_base()
    tomorrow[1][0], tomorrow[2][0] = entry(104), entry(101)
    tomorrow[3][2] = entry(109, ir=True)
    league = replace(parse_league(raw_league(tomorrow)), today=today, transaction_period=5)

    result = run_sync(draft(), POOL_PLAYERS, fetch=lambda *a: league, nba=nba,
                      opener=date(2026, 10, 20))
    assert result["status"] == "applied"
    assert 104 in roster("A")
    moves = {m["person_id"]: m for m in get_config().moves}
    assert set(moves) == {101, 104, 109}
    assert {m["kind"] for m in moves.values()} == {"processed"}
    assert moves[101]["effective"] == "2026-10-24"                 # period 5
    assert moves[101]["before"]["team"] == "A" and moves[101]["after"]["team"] == "B"
    assert moves[109]["before"] == {"team": "C", "ir": False}
    assert moves[109]["after"] == {"team": "C", "ir": True}


def test_the_parser_reads_espn_s_pending_trade_shape():
    league = parse_league(raw_league(espn_base(), pending=[
        pending_trade((101, 1, 2), (104, 2, 1)),
        pending_trade((107, 3, 1), status="CANCELED"),
    ]))
    assert len(league.pending) == 1
    assert league.pending[0].moves == ((espn_id(101), 1, 2), (espn_id(104), 2, 1))
    assert league.pending[0].process_date.startswith("2026-10-")


# -- what blocks a sync, and that a block writes nothing ---------------------------

def _blocked(result: dict, kind: str, events_before: int) -> None:
    assert result["status"] == "blocked", result
    assert kind in {p["kind"] for p in result["problems"]}
    assert len(get_draft_log().events) == events_before


def test_an_ambiguous_name_blocks_the_whole_sync_until_answered():
    seed(BASE)
    league = espn_base()
    league[1][0], league[2][0] = entry(104), entry(101)          # a clean trade...
    league[2][1] = entry(espn=espn_id(105), name="Moe Wagner")   # ...and one doubt
    before = len(get_draft_log().events)
    fake = FakeEspn(raw_league(league))
    _blocked(sync(fake), "ambiguous_player", before)

    update_config(player_map={espn_id(105): 105})
    assert sync(fake)["status"] == "applied"
    assert 105 in roster("B") and 101 in roster("B")


def test_an_unlinked_team_blocks():
    seed(BASE)
    update_config(team_map={1: "A", 2: "B"})
    _blocked(sync(FakeEspn(raw_league(espn_base()))), "unlinked_team",
             len(get_draft_log().events))


def test_an_open_draft_blocks_so_the_auction_never_depends_on_espn():
    seed(BASE)
    from backend.fbb.settings import update_settings
    update_settings(draft_locked=False)
    league = espn_base()
    league[3][2] = entry(110)
    result = sync(FakeEspn(raw_league(league)))
    _blocked(result, "draft_open", len(get_draft_log().events))
    assert result["changes"], "the changes are still shown, just not written"


def test_a_roster_this_league_cannot_hold_blocks_and_writes_nothing():
    seed(BASE)
    league = espn_base()
    league[1].append(entry(111))                       # four active at three spots
    _blocked(sync(FakeEspn(raw_league(league))), "illegal", len(get_draft_log().events))


def test_espn_being_down_is_a_result_not_an_exception():
    seed(BASE)
    result = sync(FakeEspn(EspnUnavailable("Could not reach ESPN")))
    assert result["status"] == "error" and "reach ESPN" in result["message"]
    assert get_config().last["status"] == "error"


def test_with_auto_apply_off_a_sync_waits_for_the_button():
    seed(BASE)
    update_config(auto_apply=False)
    league = espn_base()
    league[3][2] = entry(110)
    fake = FakeEspn(raw_league(league))
    before = len(get_draft_log().events)

    assert sync(fake)["status"] == "pending"
    assert len(get_draft_log().events) == before
    assert sync(fake, apply=True)["status"] == "applied"


def test_a_batch_built_on_a_stale_log_is_refused():
    seed(BASE)
    d = draft()
    version = d.state().version
    get_draft_log().edit(1, price=59)
    with pytest.raises(DraftLogError, match="changed"):
        d.apply_batch([{"kind": "delete", "event_id": 2}], expected_version=version)


def test_the_first_applied_sync_backs_the_log_up_once():
    seed(BASE)
    league = espn_base()
    league[3][2] = entry(110)
    sync(FakeEspn(raw_league(league)))
    path = get_draft_log().path
    backup = path.with_name(path.stem + ".pre-espn-sync" + path.suffix)
    assert backup.exists()
    assert 110 not in {json.loads(l).get("person_id") for l in backup.read_text().splitlines()}
    backup.unlink()


# -- a league from scratch ---------------------------------------------------------

def test_an_empty_log_imports_draftees_at_their_auction_price():
    """Bootstrapping a league the tool never drafted: draftees still with the team that
    bought them come in at the real price, everyone else at $0."""
    league = espn_base()
    league[1] = [entry(101, acquired="DRAFT"), entry(102, acquired="DRAFT"),
                 entry(112, acquired="TRADE")]
    fake = FakeEspn(raw_league(league, draft=[(101, 1, 55), (102, 1, 25), (112, 2, 9)]))
    assert sync(fake)["status"] == "applied"
    assert roster("A") == {101: (55, False), 102: (25, False), 112: (0, False)}
    assert sync(fake)["status"] == "clean"


def test_a_player_who_arrives_on_ir_is_recorded_on_ir():
    """An unpaired arrival has no slot to inherit an IR flag from, so the record itself
    has to carry it -- or an injured import lands active and overfills the roster."""
    seed({"A": [(101, 60), (102, 30)]})
    league = espn_base()
    league[1] = [entry(101), entry(102), entry(111, ir=True)]
    league[2], league[3] = [], []
    seed_teams = sync(FakeEspn(raw_league(league)))
    assert seed_teams["status"] == "applied", seed_teams
    assert roster("A")[111] == (0, True)


def test_adopting_a_league_sets_this_one_up_from_espn():
    get_draft_log().clear()
    league = parse_league(json.loads(FIXTURE.read_text()))
    notes = adopt_league(draft(), league, {})

    s = get_settings()
    assert s.team_names == ("Team A", "Team B", "Team C")
    assert (s.roster_spots, s.contributors, s.ir_slots, s.budget) == (16, 11, 2, 250)
    assert s.draft_locked
    assert any("H2H_POINTS" in n for n in notes)       # a points league: cats untouched
    assert dict(get_config().team_map) == {t.team_id: t.name for t in league.teams}


def test_adopted_categories_keep_this_tools_order():
    """ESPN lists them in its own order, and that order is every stat table's columns."""
    get_draft_log().clear()
    adopt_league(draft(), parse_league(raw_league({1: [], 2: [], 3: []})), {})
    assert get_settings().categories == DEFAULT_CATEGORIES


def test_adopting_refuses_a_league_with_purchases():
    seed(BASE)
    with pytest.raises(DraftError, match="empty league"):
        adopt_league(draft(), parse_league(json.loads(FIXTURE.read_text())), {})


def test_links_are_suggested_by_exact_and_truncated_names():
    league = parse_league(raw_league(
        {1: [], 2: [], 3: []},
        names={1: "B", 2: "a team name well over the limit's end", 3: "Zed"},
    ))
    links = suggest_links(league, ["A", "B", "a team name well over the limit"], {})
    assert links == {1: "B", 2: "a team name well over the limit", 3: None}


def test_a_local_rename_carries_the_link_with_it():
    espn_config.rename_team("B", "Bee")
    assert get_config().team_map[2] == "Bee"


# -- the API, on the real board ----------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.fbb.api import snapshot as snapshot_module
    from backend.fbb.api.season_app import app
    from backend.fbb.espn import sync as sync_module
    monkeypatch.setattr(sync_module, "nba_lookup", lambda: nba)
    snapshot_module.invalidate()
    yield TestClient(app)
    snapshot_module.invalidate()


def _real_espn(monkeypatch, rosters_by_team: dict[int, list[dict]]) -> FakeEspn:
    from backend.fbb.espn import sync as sync_module
    fake = FakeEspn(raw_league(rosters_by_team))
    monkeypatch.setattr(sync_module, "fetch_league", fake)
    return fake


def test_the_api_syncs_and_returns_the_new_view(client, monkeypatch):
    from backend.fbb.pricing.board import static_board
    rows = static_board().rows()[:9]
    real = [(r["person_id"], r["name"]) for r in rows]
    league = {
        tid: [entry(espn=pid, name=name) for pid, name in real[i * 3:(i + 1) * 3]]
        for i, tid in enumerate((1, 2, 3))
    }
    league[3][2] = entry(espn=424242, name="Nobody Atall")
    _real_espn(monkeypatch, league)

    body = client.post("/api/espn/sync", json={}).json()
    assert body["result"]["status"] == "applied", body["result"]
    assert body["changed"] is True
    teams = {t["name"]: t for t in client.get("/api/league").json()["teams"]}
    names = {p["name"] for p in teams["A"]["roster"]}
    assert names == {n for _, n in real[:3]}
    stranger = next(p for p in teams["C"]["roster"] if p["name"] == "Nobody Atall")
    assert stranger["projected"] is False
    assert all(p["projected"] for p in teams["A"]["roster"])

    again = client.post("/api/espn/sync", json={}).json()
    assert again["result"]["status"] == "clean" and again["changed"] is False
    assert client.get("/api/espn").json()["history"][0]["status"] == "applied"


def test_a_rename_through_the_api_keeps_the_link(client):
    response = client.post("/api/rename", json={"team": "B", "name": "Bee"})
    assert response.status_code == 200, response.json()
    assert client.get("/api/espn").json()["team_map"]["2"] == "Bee"


def test_changing_league_drops_the_old_links_and_decisions(client):
    update_config(player_map={1: 101})
    status = client.post("/api/espn/config", json={"league_id": 888}).json()
    assert status["league_id"] == 888 and status["team_map"] == {}
    assert status["decided_players"] == 0
    # Same league, new cookies: links survive, and the cookies are never echoed back.
    status = client.post("/api/espn/config", json={
        "team_map": {"1": "A"}, "espn_s2": "secret", "swid": "{ME}",
    }).json()
    assert status["team_map"] == {"1": "A"} and status["has_credentials"]
    assert "secret" not in json.dumps(status)


def test_a_resolve_must_name_a_projected_player(client):
    bad = client.post("/api/espn/resolve", json={"espn_player_id": 1, "person_id": 3})
    assert bad.status_code == 400
    ok = client.post("/api/espn/resolve", json={"espn_player_id": 1, "person_id": None})
    assert ok.status_code == 200 and ok.json()["decided_players"] == 1


def test_an_unconfigured_sync_says_so_without_calling_espn(client, monkeypatch):
    fake = _real_espn(monkeypatch, {})
    espn_config.save_config(EspnConfig())
    body = client.post("/api/espn/sync", json={}).json()
    assert body["result"]["status"] == "unconfigured" and fake.calls == 0
