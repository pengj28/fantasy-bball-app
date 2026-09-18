"""Build the game-log cache the independent scorer needs. One network call.

    .venv/bin/python backend/scripts/fetch_game_logs.py [--season 2025-26]

`PlayerGameLogs` returns a whole season of every player's games in one request, so this
takes a second or two and never needs to run again until a new season ends. The cache is
gitignored: it is derived public NBA data, several megabytes of it, and regenerable by
this command.

Nothing in the draft tool reads it. Only `backend/fbb/sim/resample.py` does, and if it is
missing the harness says so and falls back to its parametric scorer alone -- which
section 13.3 warns is not enough on its own, so build it before trusting a number.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.sim.gamelogs import (  # noqa: E402
    DEFAULT_SEASON, fetch_game_logs, load_weekly_logs,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", default=DEFAULT_SEASON,
                        help=f"NBA season in API form, e.g. {DEFAULT_SEASON}")
    args = parser.parse_args()

    print(f"fetching {args.season} regular-season game logs ...")
    path = fetch_game_logs(args.season)
    logs = load_weekly_logs(args.season)

    weeks = sum(len(rows) for rows in logs.weeks.values())
    counts = [len(rows) for rows in logs.weeks.values()]
    print(f"  wrote {path} ({path.stat().st_size / 1e6:.1f} MB)")
    print(f"  {len(logs)} players, {weeks} player-weeks")
    print(f"  weeks per player: median {sorted(counts)[len(counts) // 2]}, "
          f"max {max(counts)}")
    print(f"  team games per ISO week: mean {logs.games_per_week:.3f} over "
          f"{logs.team_week_games.size} team-weeks")
    print()
    print("  constants.py has GAMES_PER_WEEK = 3.28 fitted from a real season. The "
          "number above")
    print("  is measured independently here; a large disagreement means one of them is "
          "wrong.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
