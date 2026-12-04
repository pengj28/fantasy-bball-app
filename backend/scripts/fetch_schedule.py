"""Build the daily-schedule cache the lineup measurement needs. One network call.

    .venv/bin/python backend/scripts/fetch_schedule.py [--season 2026-27]

Separate from `fetch_game_logs.py` because it answers a different question from different
data: the game logs are last season's RESULTS, this is next season's SLATE. Phase 12's S3
needs the slate, because "how often do more than 7 of your 9 players play on the same
day" is a property of the calendar, not of anybody's box scores.

The cache is gitignored: derived public NBA data, regenerable by this command.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.sim.schedule import (  # noqa: E402
    DEFAULT_SEASON, cache_path, fetch_schedule, load_schedule,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", default=DEFAULT_SEASON,
                        help=f"NBA season in API form, e.g. {DEFAULT_SEASON}")
    args = parser.parse_args()

    print(f"fetching the {args.season} regular-season schedule ...")
    changed = fetch_schedule(args.season)
    schedule = load_schedule(args.season)

    games = schedule.games_per_team
    weeks = schedule.iso_weeks()
    per_week = [int(schedule.plays[:, weeks == w].sum(axis=1).mean())
                for w in range(weeks.max() + 1)]

    print(f"{'wrote' if changed else 'unchanged:'} {cache_path(args.season)}")
    print(f"  {len(schedule.tricodes)} teams over {len(schedule)} game days "
          f"({schedule.dates[0]} to {schedule.dates[-1]})")
    print(f"  games per team: min {games.min():.0f}, max {games.max():.0f}, "
          f"mean {games.mean():.1f}")
    print(f"  mean games per team-week: "
          f"{schedule.plays.sum() / len(schedule.tricodes) / len(per_week):.2f} "
          f"over {len(per_week)} ISO weeks")
    if schedule.placeholder_games:
        print(f"  NOTE: {schedule.placeholder_games} scheduled slots still carry a TBD "
              f"opponent (NBA Cup), so this is ~{games.mean():.0f} of 82 per team")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
