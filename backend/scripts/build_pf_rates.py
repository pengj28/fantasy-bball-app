#!/usr/bin/env python3
"""Fit the per-minute foul rates the PF category is priced from. NETWORK, run rarely.

    .venv/bin/python backend/scripts/build_pf_rates.py

Writes `backend/data/pf_rates.json`, which IS COMMITTED. That is the one architectural
decision in this script and it is deliberate. The cascade below needs TWO full seasons of
game logs -- several megabytes, gitignored, regenerable only with a network call -- and
making draft day depend on that is the same mistake the ESPN feed rule exists to prevent.
So the fit happens here, once, ahead of time, and the draft-day path reads a ~600-entry
table out of the repo and nothing else.

WHY THIS EXISTS AT ALL. No public projection system forecasts fouls. Hashtag does not,
DARKO does not, and -- checked because it is the league's own provider, so it would be
the likeliest place -- neither does ESPN: their 2026-27 API projects PTS/REB/AST/STL/BLK/
TO/FGM/FGA/FTM/FTA/3PM/3PA/percentages/MIN/GP, and stat id 9 is absent from every one of
348 projected blocks. PF is a scored category with no source, so it has to be modelled.

FOULS ARE A PER-MINUTE TRAIT, which is the whole reason the model works. Measured on
these two seasons: PF/36 carries year to year at r = 0.76, PF/GAME at only r = 0.67 --
the per-game number moves whenever MINUTES move, so carrying it forward carries a
minutes forecast disguised as a foul forecast. Predict the rate, then multiply by the
minutes someone else has already projected.

THE CASCADE, in priority order. Each rung is a worse answer than the one above it, and
every player carries a tag saying which one produced their number:

  1. `logs_<season>`   the most recent season with enough minutes
  2. `logs_<prior>`    for players who missed that season entirely -- this rung is not
                       decoration, it rescues returning stars whose absence would
                       otherwise drop them to a positional guess
  3. `bbref_sps`       optional, only if a saved file is present; see `--bbref`
  4. `prior`           positional mean, applied by `pf.py` rather than stored here

BBREF IS OPTIONAL ON PURPOSE. Their SPS projections do publish per-36 fouls, but they
agree with this construction at r = 0.965 -- it is the same model, independently built,
so it is mutual validation rather than new capability, and it covers a handful of extra
players. A live scrape on the critical path would cost more than it buys.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np  # noqa: E402

from backend.fbb.constants import PF_RATE_SHRINKAGE  # noqa: E402
from backend.fbb.projections.pf import PF_RATES_PATH  # noqa: E402
from backend.fbb.projections.pool import identified_players  # noqa: E402
from backend.fbb.settings import MAIN_POSITIONS  # noqa: E402

#: Season-long minutes a player needs before their own rate beats a positional guess.
#: Below this the rate is mostly sampling noise -- a 40-minute cameo with three fouls
#: reads as 2.7 PF/36 on nothing.
MIN_MINUTES = 200.0

#: Newest first. The second entry only ever fills players absent from the first.
DEFAULT_SEASONS = ("2025-26", "2024-25")


def season_totals(season: str, *, timeout: int = 120) -> dict[int, list[float]]:
    """person_id -> [minutes, fouls, games] for one season. ONE request."""
    from nba_api.stats.endpoints import playergamelogs

    response = playergamelogs.PlayerGameLogs(
        season_nullable=season, season_type_nullable="Regular Season", timeout=timeout
    )
    raw = response.get_dict()["resultSets"][0]
    headers = {name: i for i, name in enumerate(raw["headers"])}
    if not raw["rowSet"]:
        raise RuntimeError(f"no game logs returned for season {season!r}")

    totals: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for row in raw["rowSet"]:
        entry = totals[int(row[headers["PLAYER_ID"]])]
        entry[0] += float(row[headers["MIN"]] or 0.0)
        entry[1] += float(row[headers["PF"]] or 0.0)
        entry[2] += 1.0
    return dict(totals)


def per_36(totals: dict[int, list[float]], min_minutes: float) -> dict[int, float]:
    return {
        pid: fouls / minutes * 36.0
        for pid, (minutes, fouls, _games) in totals.items()
        if minutes >= min_minutes
    }


def read_bbref(path: Path) -> dict[int, float]:
    """Optional saved BBRef SPS file: columns `person_id,pf36`. Absent is normal."""
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as handle:
        return {
            int(row["person_id"]): float(row["pf36"])
            for row in csv.DictReader(handle)
            if row.get("person_id") and row.get("pf36")
        }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seasons", nargs="+", default=list(DEFAULT_SEASONS),
                        help="newest first; later seasons only fill earlier gaps")
    parser.add_argument("--min-minutes", type=float, default=MIN_MINUTES)
    parser.add_argument("--bbref", type=Path,
                        default=Path("backend/data/bbref_sps.csv"),
                        help="optional saved SPS file (person_id,pf36); skipped if absent")
    parser.add_argument("--out", type=Path, default=PF_RATES_PATH)
    args = parser.parse_args(argv[1:])

    print(f"\nfitting PF/36 from {', '.join(args.seasons)}\n" + "=" * 72)

    raw_by_season: dict[str, dict[int, float]] = {}
    for season in args.seasons:
        totals = season_totals(season)
        rates = per_36(totals, args.min_minutes)
        raw_by_season[season] = rates
        print(f"  {season}: {len(totals)} players, {len(rates)} over "
              f"{args.min_minutes:.0f} minutes")

    newest = raw_by_season[args.seasons[0]]
    values = np.array(list(newest.values()))
    league_mean = float(values.mean())
    league_sd = float(values.std(ddof=1))
    print(f"\n  league PF/36: mean {league_mean:.3f}, sd {league_sd:.3f}")

    # -- the shrinkage this uses is FITTED; re-measure it, never silently re-fit it ---
    shared = sorted(set(raw_by_season[args.seasons[0]]) & set(raw_by_season[args.seasons[-1]]))
    if len(args.seasons) > 1 and len(shared) > 50:
        prior = np.array([raw_by_season[args.seasons[-1]][p] for p in shared])
        current = np.array([raw_by_season[args.seasons[0]][p] for p in shared])
        slope = float(np.polyfit(prior - prior.mean(), current - current.mean(), 1)[0])
        r = float(np.corrcoef(prior, current)[0, 1])
        print(f"  year-over-year carry (n={len(shared)}): r = {r:.3f}, "
              f"slope = {slope:.3f} against constants.PF_RATE_SHRINKAGE = "
              f"{PF_RATE_SHRINKAGE}")
        if abs(slope - PF_RATE_SHRINKAGE) > 0.05:
            print(f"  WARN  the fitted slope has moved more than 0.05 from the constant. "
                  f"That is a refit, not a tweak -- update constants.py deliberately.")

    def shrink(rate: float) -> float:
        """Regress a player's deviation from the league mean toward it."""
        return league_mean + PF_RATE_SHRINKAGE * (rate - league_mean)

    # -- the cascade ------------------------------------------------------------
    rates: dict[int, dict] = {}
    for season in args.seasons:
        tag = f"logs_{season}"
        for pid, rate in raw_by_season[season].items():
            if pid not in rates:
                rates[pid] = {"pf36": round(shrink(rate), 4), "source": tag}

    bbref = read_bbref(args.bbref)
    added = 0
    for pid, rate in bbref.items():
        if pid not in rates:
            # Already a shrunk projection in its own right -- do not shrink it twice.
            rates[pid] = {"pf36": round(rate, 4), "source": "bbref_sps"}
            added += 1
    if bbref:
        print(f"  bbref: {len(bbref)} rows, {added} of them new")
    else:
        print(f"  bbref: no file at {args.bbref} -- skipped (optional, see docstring)")

    # -- positional prior, measured on the pool's own eligibility ----------------
    # Parsed and identity-resolved only. The full pool cannot load here: it now attaches
    # PF, which is the file this script is writing.
    players, _unresolved = identified_players()
    buckets: dict[str, list[float]] = {pos: [] for pos in MAIN_POSITIONS}
    for player in players:
        entry = rates.get(player.person_id)
        if entry is None:
            continue
        for pos in player.positions:
            if pos in buckets:
                buckets[pos].append(entry["pf36"])
    positional = {
        pos: round(float(np.mean(vals)), 4) if vals else round(league_mean, 4)
        for pos, vals in buckets.items()
    }
    print("\n  positional PF/36 prior: "
          + "  ".join(f"{pos} {positional[pos]:.2f}" for pos in MAIN_POSITIONS))

    # -- coverage against the pool that will actually use it --------------------
    covered = sum(1 for p in players if p.person_id in rates)
    by_source: dict[str, int] = defaultdict(int)
    for player in players:
        entry = rates.get(player.person_id)
        by_source["prior" if entry is None else entry["source"]] += 1
    print(f"\n  pool coverage: {covered}/{len(players)} "
          f"({100 * covered / len(players):.0f}%) have a real rate")
    for source, count in sorted(by_source.items()):
        print(f"      {source:18} {count:>4}")

    payload = {
        "generated": date.today().isoformat(),
        "seasons": list(args.seasons),
        "min_minutes": args.min_minutes,
        "shrinkage": PF_RATE_SHRINKAGE,
        "league_mean_pf36": round(league_mean, 4),
        "league_sd_pf36": round(league_sd, 4),
        "positional_prior": positional,
        "rates": {str(pid): entry for pid, entry in sorted(rates.items())},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=1, sort_keys=False) + "\n")
    print(f"\n  wrote {args.out} ({args.out.stat().st_size / 1e3:.0f} kB, "
          f"{len(rates)} players)\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
