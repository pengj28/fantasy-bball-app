"""The season helper's daily projections refresh, and the status line the page shows.

SEASON HELPER ONLY. `projections/live.py` does the maths; this keeps its input fresh.

A BACKGROUND THREAD, NOT A CRON JOB. The app is a local process the operator starts with
`./reload.sh`; a thread inside it needs no second thing installed or kept running, and it
stops when the app does. Every 5 minutes it does two things:

  * THE 8 AM REFRESH. `live.refresh` refetches the season's logs once they predate the
    latest 8 AM (`live.refresh_boundary`), when every game of the night before is final
    and ESPN rolls its day over.
  * GAME BY GAME IN BETWEEN. `live.poll_games` looks at the cutoff day's scoreboard once a
    game has tipped, and when one goes Final refetches the logs and records it as logged.
    That game is then fixed in the Matchup sim, gone from the Waivers tab's games left,
    and folded into the projections, within about five minutes of the NBA logging it.
    Before the first tip, and once every game is logged, the poll makes no request. The new file's
mtime is part of the pool's cache key, so the next request after a fetch builds a new
board; the thread builds it right away instead, so no page load waits on it.

A FAILED FETCH COSTS FRESHNESS, NOTHING ELSE. The old cache stays in place, the error is
logged and shown in the status, and the next check (5 minutes) tries again. stats.nba.com is slow or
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

#: How often the thread looks. Each look is free unless a game has tipped and is not yet
#: logged; then it is one scoreboard request (0.2 s), and a logs refetch only when a game
#: has gone Final. It bounds how long after the final buzzer a game takes to count.
CHECK_SECONDS = 300

#: After a FAILED look, the next one comes this soon instead. The usual failure is the
#: Mac waking from sleep with the network not back yet (2026-11-02: a DNS failure;
#: 2026-11-05: a read timeout, with four finals waiting), and the network is back within
#: a minute, not five.
RETRY_SECONDS = 60

#: The wait is slept in steps this long, measured against the wall clock. On macOS a
#: relative sleep does not count the time the machine spends asleep, so one long sleep
#: interrupted by a closed lid resumes its remainder after waking. Stepping means the
#: first look after a wake comes within a step of it.
STEP_SECONDS = 15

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
        _wait(RETRY_SECONDS if _status["error"] else CHECK_SECONDS)


def _wait(seconds: float, *, clock=time.time, sleep=time.sleep) -> None:
    """Until `seconds` of WALL-clock time have passed (see `STEP_SECONDS`)."""
    end = clock() + seconds
    while (left := end - clock()) > 0:
        sleep(min(STEP_SECONDS, left))


def refresh_now() -> bool:
    """One check: the 8 AM refresh, then today's finals, then build the board. Returns
    whether anything new came in."""
    from ..pricing.board import static_board

    _status["last_check"] = _now()
    try:
        fetched = live.refresh()
        if fetched:
            _status["last_fetch"] = _now()
            _log(f"fetched {live.current_season()} game logs")
        newly = live.poll_games()
        if newly:
            _status["last_fetch"] = _now()
            _log(f"{len(newly)} game(s) final and logged: {newly}")
            fetched = True
        static_board()
        _status["error"] = None
        return fetched
    except Exception as exc:  # noqa: BLE001 -- any failure here must leave the app up
        _status["error"] = f"{type(exc).__name__}: {exc}"
        _log(f"refresh failed, keeping the last logs ({_status['error']})")
        return False


def _log(message: str) -> None:
    """A timestamped line in the server log, flushed at once. `./reload.sh` sends stdout
    to a file, where Python buffers it: unflushed, these lines arrived late or not at all,
    and without a time on them nobody could tell how long a final took to come in."""
    print(f"{_now()} live projections: {message}", flush=True)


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
        # Today's games (the cutoff day's, by the 8 AM rule): how many are final and in.
        "today": _today(),
    }


def _now() -> str:
    return datetime.now().isoformat(timespec="minutes")


def _today() -> dict | None:
    state = live.read_finals()
    if not state.get("fetched"):
        return None
    return {"date": state["date"], "games": len(state["games"]), "final": len(state["logged"])}
