#!/usr/bin/env python3
"""Report on a saved projections file before you trust it.

A wrong filter setting mostly still PARSES -- that is the whole danger. A Top-30 table,
a totals table, or a Yahoo-eligibility table all produce clean-looking records and then
silently wreck replacement level, prices, or position coverage. This script is what
turns a quiet wrong answer into a visible one.

    python backend/scripts/check_import.py [path-to-saved-page]
"""
from __future__ import annotations

import os
import sys

# This script exists to SHOW every problem at once, so it disables the parser's
# hard truncation guard and reports truncation as one finding among many. The guard
# still protects the engine itself -- only this diagnostic opts out.
os.environ.setdefault("PROJECTIONS_ALLOW_TRUNCATED", "1")
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.fbb.projections.hashtag import (  # noqa: E402
    MAX_PLAUSIBLE_PPG, MIN_PLAYERS, SHOW_FILTER_SIZES, ProjectionSourceError,
    parse_projections,
)
from backend.fbb.projections.identity import IdentityResolver  # noqa: E402
from backend.fbb.projections.pool import _default_path  # noqa: E402
from backend.fbb.settings import MAIN_POSITIONS, get_settings  # noqa: E402

OK, WARN, BAD = "  ok ", " WARN", " FAIL"


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else _default_path()
    print(f"\nprojections: {path}\n" + "=" * 72)

    skipped: list[str] = []
    try:
        players = parse_projections(path, skipped=skipped)
    except ProjectionSourceError as exc:
        print(f"{BAD}  {exc}")
        return 1

    settings = get_settings()
    problems = 0

    # -- depth ---------------------------------------------------------------
    n = len(players)
    needed = settings.total_roster_spots
    if n in SHOW_FILTER_SIZES:
        print(f"{BAD}  {n} players -- exactly a Show-dropdown size. TRUNCATED.")
        print(f"        Set Show to All and re-save. Replacement level is wrong until you do.")
        problems += 1
    elif n < MIN_PLAYERS:
        print(f"{BAD}  {n} players, need >= {MIN_PLAYERS}")
        problems += 1
    else:
        print(f"{OK}  {n} players ({needed} get rostered; "
              f"{n - needed} spare below replacement)")

    if n < needed * 1.5:
        print(f"{WARN}  pool is thin: {n} players for {needed} roster spots. "
              f"Replacement level lands in sparse territory.")
        problems += 1

    # -- per-game vs totals --------------------------------------------------
    peak = max(players, key=lambda p: p.pts)
    if peak.pts > MAX_PLAUSIBLE_PPG:
        print(f"{BAD}  top scorer {peak.name} at {peak.pts} PTS -- this is a TOTALS "
              f"table. Set Based On to Averages.")
        problems += 1
    else:
        print(f"{OK}  per-game averages confirmed (top scorer {peak.name} "
              f"{peak.pts} PPG)")

    if skipped:
        print(f"{OK}  dropped {len(skipped)} player(s) with no position eligibility "
              f"(unrosterable): {', '.join(skipped)}")

    # -- positions -----------------------------------------------------------
    depth = Counter()
    for p in players:
        for pos in p.positions:
            depth[pos] += 1
    unknown = set(depth) - set(MAIN_POSITIONS)
    if unknown:
        print(f"{BAD}  unknown position tokens {sorted(unknown)} -- set Pos & ADP "
              f"to ESPN and re-save.")
        problems += 1
    else:
        print(f"{OK}  position tokens are real main positions")

    print("\n  per-position eligible depth:")
    for pos in MAIN_POSITIONS:
        want = settings.position_minimums.get(pos, 0) * settings.teams
        flag = " <-- thin" if depth[pos] < want else ""
        print(f"        {pos:3s} {depth[pos]:4d} eligible   (league needs >= {want}){flag}")

    cap = settings.position_maximums.get("C")
    if cap:
        print(f"        centers available {depth['C']}, league can roster at most "
              f"{cap * settings.teams}")

    # -- identity ------------------------------------------------------------
    resolver = IdentityResolver()
    rookies, variants = [], []
    for p in players:
        _, is_real = resolver.resolve(p.name)
        if not is_real:
            suggestions = resolver.suggest_alias(p.name)
            (variants if suggestions else rookies).append((p.name, suggestions))

    print(f"\n  identity: {len(players) - len(rookies) - len(variants)} matched, "
          f"{len(rookies)} rookies, {len(variants)} probable spelling variants")

    if variants:
        print(f"\n{WARN}  these look like spelling variants of established players.")
        print(f"        Add them to backend/data/name_aliases.json:")
        for name, suggestions in variants:
            print(f'          "{name}": "{suggestions[0]}"'
                  + (f"   (also: {suggestions[1:]})" if len(suggestions) > 1 else ""))
        problems += 1

    if rookies:
        print(f"\n{OK}  carried with synthetic ids (expected for an incoming class):")
        for name, _ in rookies:
            print(f"          {name}")

    # -- gp ------------------------------------------------------------------
    gps = [p.gp for p in players]
    print(f"\n  GP forecast: min {min(gps)}, mean {sum(gps)/len(gps):.1f}, max {max(gps)}")
    if max(gps) > 82:
        print(f"{BAD}  GP above 82 -- not a per-season forecast")
        problems += 1

    print("=" * 72)
    print("PASS -- file is usable\n" if problems == 0
          else f"{problems} problem(s) above -- fix before drafting\n")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
