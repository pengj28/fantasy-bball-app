#!/usr/bin/env python3
"""What does a NEW projections file change for the players already on rosters?

check_import.py says whether a file is usable. This says what swapping it in would do to
the league you have already recorded -- the question that matters once the draft is over:

  * a rostered player ABSENT from the new file renders as `unknown (id)` and, worse, his
    slot silently gets an imputed stand-in (imputation.py filters him out), so the board
    shows a plausible number computed from nobody;
  * a changed position changes lineup matching;
  * a changed GP forecast is how Hashtag says "injured" -- it is the only injury signal
    the model gets besides your own IR flag.

    python backend/scripts/check_roster_vs_projections.py NEW_FILE [OLD_FILE]

OLD_FILE defaults to the projections the app is using now. Read-only: it never writes the
draft log, settings, or either file.
"""
from __future__ import annotations

import os
import sys
from dataclasses import fields, replace
from pathlib import Path

# Like check_import.py: report every problem rather than stop at the first, so the
# parser's hard truncation guard is opted out of here (it still protects the engine).
os.environ.setdefault("PROJECTIONS_ALLOW_TRUNCATED", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.fbb.league.events import get_draft_log  # noqa: E402
from backend.fbb.projections.hashtag import parse_projections  # noqa: E402
from backend.fbb.projections.identity import IdentityResolver  # noqa: E402
from backend.fbb.projections.pool import _default_path  # noqa: E402

#: A rostered player whose GP forecast moved by at least this many games is worth a look.
GP_NOTICE = 5


def load(path: Path) -> dict:
    """person_id -> projection, resolved exactly as the real pool resolves it."""
    resolver = IdentityResolver()
    return {
        p.person_id: p
        for p in (replace(q, person_id=resolver.resolve(q.name)[0]) for q in parse_projections(path))
    }


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    new_path = Path(argv[1])
    old_path = Path(argv[2]) if len(argv) > 2 else _default_path()
    old, new = load(old_path), load(new_path)
    print(f"\nold: {old_path}  ({len(old)} players)\nnew: {new_path}  ({len(new)} players)\n" + "=" * 72)

    problems = 0
    gone = [old[i].name for i in old if i not in new]
    added = [new[i].name for i in new if i not in old]
    print(f"left the page: {len(gone)}  {gone[:10]}\nnew on page:   {len(added)}  {added[:10]}")

    purchases = get_draft_log().purchases()
    print(f"\nrostered players checked: {len(purchases)}")

    missing = [p for p in purchases if p.person_id not in new]
    if missing:
        problems += 1
        print(" FAIL  rostered but ABSENT from the new file -- their slots would be silently imputed:")
        for p in missing:
            was = old[p.person_id].name if p.person_id in old else f"id {p.person_id}"
            print(f"         {was:26s} on {p.team}")
    else:
        print("  ok   every rostered player is in the new file")

    moved = [
        (new[p.person_id].name, p.team, old[p.person_id].positions, new[p.person_id].positions)
        for p in purchases
        if p.person_id in old and p.person_id in new
        and tuple(old[p.person_id].positions) != tuple(new[p.person_id].positions)
    ]
    if moved:
        print(" WARN  position eligibility changed on rostered players:")
        for name, team, a, b in moved:
            print(f"         {name:26s} {team}: {'/'.join(a)} -> {'/'.join(b)}")
    else:
        print("  ok   no position changes on rostered players")

    gp = sorted(
        (new[p.person_id].gp - old[p.person_id].gp, new[p.person_id].name, p.team, p.ir,
         old[p.person_id].gp, new[p.person_id].gp)
        for p in purchases
        if p.person_id in old and p.person_id in new
        and abs(new[p.person_id].gp - old[p.person_id].gp) >= GP_NOTICE
    )
    if gp:
        print(f" WARN  GP forecast moved >= {GP_NOTICE} games (the model's only injury signal besides IR):")
        for delta, name, team, ir, a, b in gp:
            print(f"         {name:26s} {team:28s} {a:>3} -> {b:>3} ({delta:+d}){'  [on IR]' if ir else ''}")
    else:
        print(f"  ok   no rostered GP forecast moved >= {GP_NOTICE} games")

    stat_fields = [f.name for f in fields(next(iter(new.values()))) if f.name not in ("person_id", "name")]
    changed = {f: 0 for f in stat_fields}
    for i in new:
        if i in old:
            for f in stat_fields:
                if getattr(old[i], f) != getattr(new[i], f):
                    changed[f] += 1
    print("\nplayers whose field changed: " + ", ".join(f"{f}={n}" for f, n in changed.items() if n))
    print("=" * 72 + ("\nFAIL -- do not swap this file in until the missing players are resolved"
                      if problems else "\nPASS -- safe to swap; review the WARN lines"))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
