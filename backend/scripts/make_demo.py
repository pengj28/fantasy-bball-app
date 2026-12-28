#!/usr/bin/env python3
"""Fill the demo league's two stores. Run by ./demo.sh, which sets the environment.

One simulated auction (the self-play harness's bots, `sim/auction.py`), used twice: the
draft helper gets it stopped partway, so there is a live board to look at, and the season
helper gets the finished league through the ordinary draft handoff.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

TEAM_NAMES = (
    "My Team", "Glass Cleaners", "Pick and Troll", "Corner Threes", "Airball Academy",
    "Bench Mob", "Triple Doubles", "Lob City Council", "Full Court Mess", "Hook Shots",
)
ROSTER_SPOTS = 10
#: Picks already made when the draft helper opens.
PICKS_MADE = 34
SEED = 7


def main() -> int:
    if not os.environ.get("FBB_STORES_DIR") or not os.environ.get("PROJECTIONS_PATH"):
        # Without them every write below would land in the real league.
        print("make_demo.py is run by ./demo.sh, not on its own", file=sys.stderr)
        return 2

    from backend.fbb import handoff, workspace
    from backend.fbb.league.events import DraftLog
    from backend.fbb.pricing.board import static_board
    from backend.fbb.settings import LeagueSettings, reset_settings
    from backend.fbb.sim.auction import run_auction

    workspace.activate(workspace.DRAFT)
    reset_settings(LeagueSettings(
        teams=len(TEAM_NAMES), team_names=TEAM_NAMES, my_team=TEAM_NAMES[0],
        roster_spots=ROSTER_SPOTS, contributors=ROSTER_SPOTS,
    ))
    board = static_board()
    auction = run_auction(board, seed=SEED)
    bundle = handoff.build_bundle(board, auction.state)

    drafted = bundle["rosters"][:PICKS_MADE]
    DraftLog().import_text("".join(
        json.dumps(event.to_dict()) + "\n" for event in handoff._events(drafted)
    ))

    workspace.activate(workspace.SEASON)
    handoff.apply(
        handoff.read_bundle(bundle), DraftLog(), replace_existing=True,
        pool_ids={p.person_id for p in board.pool.players},
        predraft_path=workspace.path("predraft_snapshot.json"),
    )
    print(f"demo league: {len(TEAM_NAMES)} teams, {len(bundle['rosters'])} players rostered; "
          f"draft helper stopped at pick {PICKS_MADE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
