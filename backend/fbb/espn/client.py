"""Read one ESPN fantasy basketball league: teams, rosters, settings and draft prices.

READ-ONLY BY CONSTRUCTION. One GET, no POST, no write path to ESPN anywhere in this
package -- proposing a claim or accepting a trade from here is out of scope by design,
not unfinished (docs/espn-integration.md, "Deliberately not in scope").

HAND-ROLLED ON `urllib`, NOT `espn-api`. We need four views of one endpoint. That package
pulls `requests` and carries football, hockey and baseball to give us a roster list this
module gets in a page. Its `basketball/` code was the reference for the response shape,
and the shape was then checked against a real public auction league's response.

THE RESPONSE SHAPE, as far as this module depends on it:

    teams[].id / .name (older leagues: .location + .nickname) / .abbrev / .owners
    teams[].roster.entries[].playerId / .lineupSlotId / .acquisitionType
    teams[].roster.entries[].playerPoolEntry.player.fullName
    settings.size / .name
    settings.rosterSettings.lineupSlotCounts   {slot id: count}; 12 = bench, 13 = IR
    settings.draftSettings.type / .auctionBudget
    settings.scoringSettings.scoringType / .scoringItems[].statId
    draftDetail.drafted / .picks[].playerId / .teamId / .bidAmount
    scoringPeriodId / status.transactionScoringPeriod   see `fetch_league`
    pendingTransactions[]  type TRADE_ACCEPT, status PENDING: a trade both sides accepted
                           that ESPN has not processed yet. .processDate, .items[] with
                           .playerId / .fromTeamId / .toTeamId / .type (TRADE or DROP)

ACCEPTED IS NOT DONE. ESPN holds an accepted trade for a review window (24 hours in the
live league) and nobody moves until it processes: until then the players' games count for
the teams they are leaving. So the sync mirrors the rosters ESPN shows, and a pending trade
is kept aside with the day it is expected to take effect (`PendingTrade.effective_day`),
for the Matchup sim to switch those players over on.

Parsing is separate from fetching so the tests run on a saved response, offline.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba"
VIEWS = ("mTeam", "mRoster", "mSettings", "mDraftDetail", "mPendingTransactions")

#: ESPN's lineup slot ids that are not starting positions.
BENCH_SLOT, IR_SLOT = 12, 13

#: ESPN's fantasy day runs on US Eastern time.
ESPN_TZ = ZoneInfo("America/New_York")

#: GUESS. The Eastern hour after which a transaction ESPN processes lands in TOMORROW's
#: scoring day instead of today's. Measured bounds only: `status.transactionScoringPeriod`
#: equalled today's period at 2:25 PM on 2026-10-23 and on the morning of 2026-10-22, and
#: was the next day's at 12:45 AM on 2026-10-21, after the night's games. The flip is most
#: likely the day's first tip-off, which is 7 PM on a typical night and earlier on some
#: weekends; it only matters for a trade due between this hour and midnight. Once ESPN has
#: processed the trade, its own transaction period says the day, and that is what is used.
TRANSACTION_CUTOFF_HOUR = 19

#: ESPN stat id -> this model's category name, for the categories the model can score.
#: From espn-api's STATS_MAP. A league scoring anything outside this set (double-doubles,
#: offensive rebounds, ...) cannot be modelled faithfully, and `LeagueInfo` says so rather
#: than dropping the category on the floor.
STAT_CATEGORIES: Mapping[int, str] = {
    19: "fg_pct", 20: "ft_pct", 17: "fg3m", 0: "pts", 6: "reb", 3: "ast",
    2: "stl", 1: "blk", 11: "tov", 9: "pf", 23: "fgmi",
}
STAT_LABELS: Mapping[int, str] = {
    4: "OREB", 5: "DREB", 7: "EJ", 10: "TF", 12: "DQ", 13: "FGM", 14: "FGA", 15: "FTM", 16: "FTA", 18: "3PA",
    21: "3P%", 22: "AFG%", 24: "FTMI", 25: "3PMI", 35: "A/TO", 37: "DD", 38: "TD",
    39: "QD", 40: "MIN", 41: "GS", 42: "GP",
}


class EspnError(Exception):
    """Anything that stops a sync. The message is written for the screen."""


class EspnAuthError(EspnError):
    pass


class EspnNotFound(EspnError):
    pass


class EspnUnavailable(EspnError):
    pass


@dataclass(frozen=True)
class RosterEntry:
    player_id: int
    name: str
    on_ir: bool
    #: "DRAFT", "ADD", "TRADE", ... -- only DRAFT matters here; see `sync._price_for`.
    acquisition: str


@dataclass(frozen=True)
class EspnTeam:
    team_id: int
    name: str
    abbrev: str
    owners: tuple[str, ...]
    roster: tuple[RosterEntry, ...]


@dataclass(frozen=True)
class PendingTrade:
    """A trade every team in it has ACCEPTED that ESPN has not processed yet.

    ESPN holds an accepted trade for a review window (24 hours here, with league vetoes)
    before moving anyone, and its rosters show the PRE-trade teams until then -- which is
    also who the players' games count for. An unaccepted offer is not one of these: it
    never reaches `pendingTransactions`, though its players do carry
    `pendingTransactionIds` on their roster entries.
    """

    transaction_id: str
    #: When ESPN says it will process, ISO 8601 UTC, or None if it does not say.
    process_date: str | None
    #: (ESPN player id, from team id, to team id or None for a drop the trade requires).
    moves: tuple[tuple[int, int, int | None], ...]

    @property
    def effective_day(self) -> date | None:
        """The first scoring day the players count for their new teams, predicted.

        The day ESPN processes it, if that is before `TRANSACTION_CUTOFF_HOUR` Eastern, else
        the next. A trade processed at 12:32 AM landed in that same calendar day, which
        this rule gets right without knowing when ESPN's day rolls over.
        """
        if self.process_date is None:
            return None
        local = datetime.fromisoformat(self.process_date).astimezone(ESPN_TZ)
        day = local.date()
        return day + timedelta(days=1) if local.hour >= TRANSACTION_CUTOFF_HOUR else day


@dataclass(frozen=True)
class LeagueInfo:
    """The league's shape, as ESPN states it. Used to set up a fresh league here."""

    size: int
    roster_spots: int          # every non-IR slot, bench included
    starters: int              # non-IR, non-bench slots
    ir_slots: int
    #: ESPN's `isBenchUnlimited`: a team may carry more bench bodies than the slot counts
    #: say, so `roster_spots` is a floor rather than a cap.
    bench_unlimited: bool
    draft_type: str            # "AUCTION", "SNAKE", ...
    budget: int | None         # auction budget, when there is one
    scoring_type: str          # "H2H_MOST_CATEGORIES", "H2H_POINTS", "ROTO", ...
    categories: tuple[str, ...]
    #: Scored stats this model cannot represent, by ESPN label.
    unsupported: tuple[str, ...]


@dataclass(frozen=True)
class EspnLeague:
    league_id: int
    season: int
    name: str
    teams: tuple[EspnTeam, ...]
    info: LeagueInfo
    #: ESPN player id -> (drafting team id, winning bid). Empty before the draft.
    draft: Mapping[int, tuple[int, int]]
    pending: tuple[PendingTrade, ...] = ()
    #: When ESPN's transaction day is already tomorrow: the rosters that count TODAY,
    #: before the moves `teams` already shows take effect, and the scoring period `teams`
    #: is for. None when the two are the same day. See `fetch_league`.
    today: tuple[EspnTeam, ...] | None = None
    transaction_period: int | None = None

    def team(self, team_id: int) -> EspnTeam | None:
        return next((t for t in self.teams if t.team_id == team_id), None)


def league_url(league_id: int, season: int, scoring_period: int | None = None,
               views: Sequence[str] = VIEWS) -> str:
    params = [("view", v) for v in views]
    if scoring_period is not None:
        params.append(("scoringPeriodId", int(scoring_period)))
    query = urllib.parse.urlencode(params)
    return f"{BASE}/seasons/{int(season)}/segments/0/leagues/{int(league_id)}?{query}"


def fetch_raw(league_id: int, season: int, credentials: Mapping[str, str] | None = None,
              *, scoring_period: int | None = None, views: Sequence[str] = VIEWS,
              headers: Mapping[str, str] | None = None, timeout: float = 20.0) -> dict:
    """GET the league. Every failure becomes an `EspnError` with a sentence for the screen.

    ESPN answers a private league without cookies with 401, and an unknown league or a
    season the league did not exist in with 404. Those are told apart here because the
    fixes are different: one is "paste fresh cookies", the other "check the id and season".

    `headers` is for ESPN's `x-fantasy-filter`, which the player-pool view needs
    (`injuries.py`).
    """
    request = urllib.request.Request(league_url(league_id, season, scoring_period, views), headers={
        "Accept": "application/json",
        "User-Agent": "fantasy-bball-app (read-only roster sync)",
        **(headers or {}),
    })
    creds = {k: v for k, v in (credentials or {}).items() if v}
    if creds:
        request.add_header("Cookie", "; ".join(f"{k}={v}" for k, v in creds.items()))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            if creds:
                raise EspnAuthError(
                    f"ESPN refused the cookies for league {league_id}. They expire -- "
                    "copy fresh espn_s2 and SWID values from a logged-in browser."
                ) from exc
            raise EspnAuthError(
                f"League {league_id} is private. Paste your espn_s2 and SWID cookies "
                "from a logged-in browser to read it."
            ) from exc
        if exc.code == 404:
            raise EspnNotFound(
                f"ESPN has no league {league_id} in season {season}. Check the id, and "
                f"note ESPN numbers a season by the year it ends (2026-27 is 2027)."
            ) from exc
        raise EspnUnavailable(f"ESPN answered HTTP {exc.code}; try again later.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise EspnUnavailable(f"Could not reach ESPN: {exc}") from exc
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        # A login page served with a 200 instead of JSON is how an expired cookie
        # sometimes presents.
        raise EspnAuthError(
            "ESPN returned a page instead of league data -- usually expired cookies."
        ) from exc
    return data[0] if isinstance(data, list) and data else data


def fetch_league(league_id: int, season: int,
                 credentials: Mapping[str, str] | None = None, *,
                 fetch=None) -> EspnLeague:
    """The league with rosters as of ESPN's TRANSACTION period, not today's.

    ESPN applies a processed transaction from the NEXT scoring day. The default roster
    view is today's lineup, so a trade ESPN processed at 12:32 am does not appear in it
    until the day rolls over -- measured on the live league, where `scoringPeriodId` was 1,
    `status.transactionScoringPeriod` was 2, and only period 2 showed the processed trade.
    The trade had also left `pendingTransactions` by then, so for most of a day it was
    in neither place the sync looked. So: read the status, and when the transaction
    period is ahead of today's, ask again for that period.

    The first answer is kept as `today`: a move in the gap has been made but does not
    count until tomorrow, and the Matchup sim needs to know who plays for whom tonight.
    """
    fetch = fetch or fetch_raw
    raw = fetch(league_id, season, credentials)
    upcoming = (raw.get("status") or {}).get("transactionScoringPeriod")
    if upcoming and upcoming != raw.get("scoringPeriodId"):
        today = parse_league(raw).teams
        raw = fetch(league_id, season, credentials, scoring_period=int(upcoming))
        return replace(parse_league(raw), today=today, transaction_period=int(upcoming))
    return parse_league(raw)


def _clean(text: str) -> str:
    """ESPN team names arrive padded and double-spaced ('Flight  9 ')."""
    return " ".join(str(text).split())


def parse_league(raw: Mapping) -> EspnLeague:
    if not isinstance(raw, Mapping) or "teams" not in raw:
        raise EspnError("ESPN's response had no teams in it; is the league id right?")
    settings = raw.get("settings") or {}

    teams = []
    for team in raw["teams"]:
        name = team.get("name") or (
            f"{team.get('location', '')} {team.get('nickname', '')}"
        )
        entries = []
        for entry in (team.get("roster") or {}).get("entries") or []:
            pool = entry.get("playerPoolEntry") or {}
            player = pool.get("player") or {}
            player_id = entry.get("playerId") or pool.get("id") or player.get("id")
            if not player_id:
                continue
            entries.append(RosterEntry(
                player_id=int(player_id),
                name=_clean(player.get("fullName") or f"ESPN player {player_id}"),
                on_ir=entry.get("lineupSlotId") == IR_SLOT,
                acquisition=str(entry.get("acquisitionType") or ""),
            ))
        teams.append(EspnTeam(
            team_id=int(team["id"]),
            name=_clean(name) or f"Team {team['id']}",
            abbrev=_clean(team.get("abbrev") or ""),
            owners=tuple(team.get("owners") or ()),
            roster=tuple(entries),
        ))

    draft: dict[int, tuple[int, int]] = {}
    detail = raw.get("draftDetail") or {}
    if detail.get("drafted"):
        for pick in detail.get("picks") or []:
            if pick.get("playerId") and pick.get("teamId") is not None:
                draft[int(pick["playerId"])] = (
                    int(pick["teamId"]), int(pick.get("bidAmount") or 0),
                )

    pending = []
    for tx in raw.get("pendingTransactions") or []:
        if tx.get("type") != "TRADE_ACCEPT" or tx.get("status") != "PENDING":
            continue
        moves = tuple(
            (int(item["playerId"]), int(item["fromTeamId"]),
             int(item["toTeamId"]) if item.get("type") == "TRADE" and item.get("toTeamId")
             else None)
            for item in tx.get("items") or []
            if item.get("type") in ("TRADE", "DROP") and item.get("playerId")
            and item.get("fromTeamId") is not None
        )
        when = tx.get("processDate")
        pending.append(PendingTrade(
            transaction_id=str(tx.get("id")),
            process_date=datetime.fromtimestamp(when / 1000, timezone.utc)
            .isoformat(timespec="seconds") if when else None,
            moves=moves,
        ))

    return EspnLeague(
        league_id=int(raw.get("id") or 0),
        season=int(raw.get("seasonId") or 0),
        name=_clean(settings.get("name") or f"League {raw.get('id')}"),
        teams=tuple(sorted(teams, key=lambda t: t.team_id)),
        info=_parse_info(settings, len(teams)),
        draft=draft,
        pending=tuple(pending),
    )


def _parse_info(settings: Mapping, team_count: int) -> LeagueInfo:
    roster_settings = settings.get("rosterSettings") or {}
    counts = {
        int(k): int(v) for k, v in (roster_settings.get("lineupSlotCounts") or {}).items()
    }
    ir_slots = counts.get(IR_SLOT, 0)
    roster_spots = sum(v for k, v in counts.items() if k != IR_SLOT)
    starters = sum(v for k, v in counts.items() if k not in (IR_SLOT, BENCH_SLOT))

    draft_settings = settings.get("draftSettings") or {}
    scoring = settings.get("scoringSettings") or {}
    categories, unsupported = [], []
    for item in scoring.get("scoringItems") or []:
        stat = int(item.get("statId", -1))
        if stat in STAT_CATEGORIES:
            categories.append(STAT_CATEGORIES[stat])
        else:
            unsupported.append(STAT_LABELS.get(stat, f"stat {stat}"))

    budget = draft_settings.get("auctionBudget")
    return LeagueInfo(
        size=int(settings.get("size") or team_count),
        roster_spots=roster_spots,
        starters=starters,
        ir_slots=ir_slots,
        bench_unlimited=bool(roster_settings.get("isBenchUnlimited")),
        draft_type=str(draft_settings.get("type") or ""),
        budget=int(budget) if budget else None,
        scoring_type=str(scoring.get("scoringType") or ""),
        categories=tuple(categories),
        unsupported=tuple(unsupported),
    )
