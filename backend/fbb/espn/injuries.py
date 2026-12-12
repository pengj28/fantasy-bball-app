"""ESPN's injury designation for every player, rostered or not: OUT, DAY_TO_DAY, ...

DISPLAY ONLY, WITH ONE NARROW EXCEPTION. The tags this feeds are a label beside a name;
the model does not price them. Who is hurt already reaches the model through IR slots and
the live game logs, and ESPN's designation is too coarse to price (day-to-day covers both
"probable tonight" and "missing the week"). The exception is the Trade Analyzer, which
reads only the ABSENCE of a tag: a player stashed in his owner's IR slot with no
designation at all plays for whoever trades for him (`api/trades.healthy_stashes`).

ONE REQUEST FOR THE WHOLE POOL. The roster view only covers rostered players, and the
Waivers tab needs free agents too. ESPN's `kona_player_info` view with an
`x-fantasy-filter` header returns everyone at once, each with `player.injuryStatus`:

    players[].player.id / .fullName / .injuryStatus   ACTIVE, OUT, DAY_TO_DAY, SUSPENSION
    players[].status                                   ONTEAM, FREEAGENT, WAIVERS

Measured on the live league on 2026-11-02: 1,099 players, 118 not ACTIVE, about 0.5 s.
ESPN's `filterInjured` filter looked like the obvious cut, but it returns OUT only and
drops day-to-day, so the whole pool is fetched and filtered here. `filterStatsForSourceIds`
narrows the stat lines ESPN attaches to each player (unused here) to one source, which
cut the response from 5 MB to about 1.3 MB with the same players and statuses. A limit must come with a sort, or ESPN
refuses the filter.

THE SAME MATCHER AS THE SYNC (`identity.PlayerMatcher`), with the same manual decisions,
so a name the sync placed in a roster slot gets its tag on that slot. A name the matcher
calls ambiguous gets no tag rather than a guess: a wrong tag on the wrong man is worse
than a missing one.

CACHED IN THE PROCESS, and a failure keeps the last answer. Every tab asks; ESPN is
asked at most once per `CACHE_SECONDS`.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Callable, Mapping, Sequence

from .client import EspnError, fetch_raw
from .config import get_config, get_credentials
from .identity import PlayerMatcher, nba_lookup

#: How long one fetch is reused. ESPN moves a designation a few times a day, mostly in the
#: hours before tip-off; the page polls every 5 minutes, so this keeps each poll fresh
#: while letting several tabs share one request.
CACHE_SECONDS = 240

FILTER = json.dumps({"players": {
    "filterStatus": {"value": ["FREEAGENT", "WAIVERS", "ONTEAM"]},
    "filterStatsForSourceIds": {"value": [9]},
    "limit": 2000,
    "sortPercOwned": {"sortPriority": 1, "sortAsc": False},
}})


def parse_statuses(raw: Mapping) -> list[tuple[int, str, str]]:
    """(ESPN player id, name, status) for every player ESPN marks as anything but ACTIVE.
    A missing status (retired or unsigned players) counts as nothing to show."""
    out = []
    for row in raw.get("players") or []:
        player = row.get("player") or {}
        status = player.get("injuryStatus")
        if not status or status == "ACTIVE" or not player.get("id"):
            continue
        out.append((int(player["id"]), " ".join(str(player.get("fullName", "")).split()),
                    str(status)))
    return out


def fetch_statuses(league_id: int, season: int, credentials: Mapping[str, str] | None = None,
                   *, fetch=None) -> list[tuple[int, str, str]]:
    fetch = fetch or fetch_raw
    raw = fetch(league_id, season, credentials, views=("kona_player_info",),
                headers={"x-fantasy-filter": FILTER})
    return parse_statuses(raw)


def by_person(statuses: Sequence[tuple[int, str, str]], matcher: PlayerMatcher) -> dict[int, str]:
    """person id -> status, skipping every name the matcher would not commit to."""
    out = {}
    for espn_id, name, status in statuses:
        match = matcher.match(espn_id, name)
        if match.person_id is not None:
            out[match.person_id] = status
    return out


_cache: dict = {"at": 0.0, "key": None, "players": {}, "fetched": None, "error": None}
_lock = threading.Lock()


def injuries_payload(pool: Sequence[tuple[int, str]], *, fetch=None,
                     clock: Callable[[], float] = time.monotonic) -> dict:
    """{players: {person_id: status}, fetched, error}. Never raises for anything ESPN did:
    a failure keeps the last answer and says why, and no link means no tags."""
    config = get_config()
    if not config.configured:
        return {"players": {}, "fetched": None, "error": None}
    key = (config.league_id, config.effective_season)
    with _lock:
        fresh = _cache["key"] == key and clock() - _cache["at"] < CACHE_SECONDS
        if not fresh:
            if _cache["key"] != key:
                _cache.update(players={}, fetched=None)
            try:
                statuses = fetch_statuses(config.league_id, config.effective_season,
                                          get_credentials(), fetch=fetch)
                matcher = PlayerMatcher(pool, config.player_map, nba_lookup())
                _cache.update(players=by_person(statuses, matcher),
                              fetched=datetime.now().isoformat(timespec="minutes"),
                              error=None)
            except (EspnError, OSError, ValueError) as exc:
                _cache["error"] = str(exc)
            # A failure also waits out the window, so a dead ESPN is not asked on every
            # page load.
            _cache.update(at=clock(), key=key)
        return {
            "players": {str(pid): s for pid, s in _cache["players"].items()},
            "fetched": _cache["fetched"],
            "error": _cache["error"],
        }


def clear_cache() -> None:
    with _lock:
        _cache.update(at=0.0, key=None, players={}, fetched=None, error=None)
