"""The season helper's daily projections refresh, and the status line the page shows.

SEASON HELPER ONLY. `projections/live.py` does the maths; this keeps its input fresh.

A BACKGROUND THREAD, NOT A CRON JOB. The app is a local process the operator starts with
`./reload.sh`; a thread inside it needs no second thing installed or kept running, and it
stops when the app does. Every 15 minutes it asks `live.refresh` whether the game-log cache
predates the latest 8 AM (`live.refresh_boundary`), and if so fetches the season (one
request). So the stats turn over once a day, shortly after 8 AM, together with the Waivers
tab's games-left column and the Matchup sim's finished days. The new file's
mtime is part of the pool's cache key, so the next request after a fetch builds a new
board; the thread builds it right away instead, so no page load waits on it.

A FAILED FETCH COSTS FRESHNESS, NOTHING ELSE. The old cache stays in place, the error is
logged and shown in the status, and the next check (15 minutes) tries again. stats.nba.com is slow or
refuses now and then; that must never take the app down.

`FBB_LIVE_REFRESH=0` turns the thread off. The test suite sets it: a test must never
reach the network.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime

import numpy as np

from ..projections import live

#: How often the thread checks whether the cache is stale: a file's mtime, so cheap. It
#: bounds how long after 8 AM the day's fetch happens. The fetch itself is once a day.
CHECK_SECONDS = 900

_status: dict = {"last_check": None, "last_fetch": None, "error": None}
_lock = threading.Lock()
_started = False


def start() -> None:
    """Start the refresh thread, once per process, unless the environment turned it off."""
    global _started
    if os.environ.get("FBB_LIVE_REFRESH", "1") == "0":
        return
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_run, name="live-projections", daemon=True).start()


def _run() -> None:
    while True:
        refresh_now()
        time.sleep(CHECK_SECONDS)


def refresh_now() -> bool:
    """One check: fetch if stale, then build the board. Returns whether it fetched."""
    from ..pricing.board import static_board

    _status["last_check"] = _now()
    try:
        fetched = live.refresh()
        if fetched:
            _status["last_fetch"] = _now()
            print(f"live projections: fetched {live.current_season()} game logs")
        static_board()
        _status["error"] = None
        return fetched
    except Exception as exc:  # noqa: BLE001 -- any failure here must leave the app up
        _status["error"] = f"{type(exc).__name__}: {exc}"
        print(f"live projections: refresh failed, keeping the last logs ({_status['error']})")
        return False


def status_payload(board) -> dict:
    """What the page says about the projections it is showing."""
    path = live.logs_path()
    rows = live.load_rows() if path.exists() else None
    through = None
    if rows is not None and len(rows.date):
        d = int(np.max(rows.date))
        through = f"{d // 10000:04d}-{d // 100 % 100:02d}-{d % 100:02d}"
    updated = sum(1 for p in board.pool.players if p.live_games > 0)
    return {
        "live": live.live_enabled(),
        "season": live.current_season(),
        "games_through": through,
        "players_updated": updated,
        "players": len(board.pool.players),
        "logs_fetched": (datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="minutes")
                         if path.exists() else None),
        "last_check": _status["last_check"],
        "error": _status["error"],
    }


def _now() -> str:
    return datetime.now().isoformat(timespec="minutes")
