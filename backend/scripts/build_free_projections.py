#!/usr/bin/env python3
"""Write a projections page from public NBA game logs, for anyone without the paid one.

    .venv/bin/python backend/scripts/build_free_projections.py            # demo file
    .venv/bin/python backend/scripts/build_free_projections.py \\
        --out backend/data/hashtag_projections.html                      # use it for real

The output has the same table layout as a saved Hashtag Basketball page, so the ordinary
parser reads it and nothing downstream knows the difference.

THIS IS A STARTING POINT, NOT A FORECAST. Each player's line is his last two seasons
averaged per game, the older one counting for less. So it knows nothing about rookies,
aging, trades, role changes or injuries, and positions are the NBA's own coarse listing
("G" becomes PG/SG) rather than ESPN's eligibility. The season helper's live updates
correct the stats as games are played; a draft has no such correction.

It never overwrites an existing file unless you pass --force: the default projections
path is where a paid page lives.
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.fbb.projections.hashtag import TABLE_ID  # noqa: E402
from backend.fbb.sim.gamelogs import CATEGORY_COLUMNS, load_game_rows  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

#: Public NBA listing, committed so this needs no network: id -> [name, position, team].
PLAYERS_PATH = DATA_DIR / "nba_players.json"
DEFAULT_OUT = DATA_DIR / "demo" / "last_season_projections.html"

#: A game two seasons ago counts for this much of a game last season.
OLDER_WEIGHT = 0.4
#: Fewer games than this last season is too little to average.
MIN_GAMES = 10
#: How much of a player's games-played gap to the average carries into next season. The
#: measured slope behind this is in `constants.py` (2025-26 GP on 2024-25 GP).
GP_CARRY = 0.49

#: The NBA's listing -> the slots ESPN most often gives such a player.
ELIGIBILITY = {
    "G": "PG,SG", "G-F": "SG,SF", "F-G": "SG,SF", "F": "SF,PF", "F-C": "PF,C",
    "C-F": "PF,C", "C": "C",
}
HEADERS = ("R#", "PLAYER", "POS", "TEAM", "GP", "MPG", "FG%", "FT%", "3PM", "PTS",
           "TREB", "AST", "STL", "BLK", "TO")


def season_totals(season: str) -> dict[int, tuple[int, np.ndarray, float]]:
    """person_id -> (games, summed stats, summed minutes)."""
    rows = load_game_rows(season)
    ids, at = np.unique(rows.person_id, return_inverse=True)
    games = np.bincount(at)
    minutes = np.bincount(at, weights=rows.minutes)
    stats = np.zeros((len(ids), rows.stats.shape[1]))
    np.add.at(stats, at, rows.stats)      # sum each game's row into its player's row
    return {int(p): (int(games[i]), stats[i], float(minutes[i])) for i, p in enumerate(ids)}


def project(last: str, older: str) -> list[dict]:
    listed = json.loads(PLAYERS_PATH.read_text())["players"]
    recent, previous = season_totals(last), season_totals(older)
    regular = {p: v for p, v in recent.items() if v[0] >= MIN_GAMES and str(p) in listed}
    typical_gp = float(np.mean([games for games, _, _ in regular.values()]))

    out = []
    for person_id, (games, stats, minutes) in regular.items():
        name, position, team = listed[str(person_id)]
        if position not in ELIGIBILITY:
            continue
        old_games, old_stats, old_minutes = previous.get(person_id, (0, 0.0, 0.0))
        weight = games + OLDER_WEIGHT * old_games
        line = (stats + OLDER_WEIGHT * old_stats) / weight
        out.append({
            "name": name, "pos": ELIGIBILITY[position], "team": team or "",
            "gp": round(typical_gp + GP_CARRY * (games - typical_gp)),
            "mpg": (minutes + OLDER_WEIGHT * old_minutes) / weight,
            **dict(zip(CATEGORY_COLUMNS, line)),
        })
    return sorted(out, key=lambda p: -p["pts"])


def render(players: list[dict], source: str) -> str:
    def shooting(made: float, tried: float) -> str:
        return f"{made / tried if tried else 0:.3f}({made:.2f}/{tried:.2f})"

    def row(rank: int, p: dict) -> str:
        cells = [
            rank, f'<a href="#">{html.escape(p["name"])}</a>', p["pos"], p["team"], p["gp"],
            f"{p['mpg']:.1f}", shooting(p["fgm"], p["fga"]), shooting(p["ftm"], p["fta"]),
            *(f"{p[c]:.2f}" for c in ("fg3m", "pts", "reb", "ast", "stl", "blk", "tov")),
        ]
        return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"

    head = "<tr>" + "".join(f"<th>{h}</th>" for h in HEADERS) + "</tr>"
    body = "\n".join(row(i, p) for i, p in enumerate(players, start=1))
    return (f"<!DOCTYPE html><html><body><p>{html.escape(source)}</p>\n"
            f'<table id="{TABLE_ID}">\n{head}\n{body}\n</table></body></html>\n')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--last", default="2025-26", help="the season just finished")
    parser.add_argument("--older", default="2024-25", help="the season before it")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--force", action="store_true", help="replace an existing file")
    args = parser.parse_args()

    if args.out.exists() and not args.force:
        print(f"{args.out} already exists; pass --force to replace it", file=sys.stderr)
        return 1
    players = project(args.last, args.older)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        render(players, f"Averages of {args.last} and {args.older}, from public game logs"),
        encoding="utf-8",
    )
    print(f"wrote {len(players)} players to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
