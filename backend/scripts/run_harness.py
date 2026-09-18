"""The self-play harness. Section 13.2-13.3, section 16.4.

    .venv/bin/python backend/scripts/run_harness.py --n 200
    .venv/bin/python backend/scripts/run_harness.py --n 200 --policy crossing
    .venv/bin/python backend/scripts/run_harness.py --n 50 --policy additive --log out/

Runs N PAIRED trials: the same seed drives one draft with the engine in your seat and one
with a bot there, and the difference between the two is the measurement. Every number
comes back with a SEM and a 95% confidence interval, because section 12 records an
informal N=4 result that did not survive and an N=50 that straddled zero.

`--policy` chooses how the engine's board becomes a bid, and it is the first thing to
vary rather than any constant -- see `backend/fbb/sim/seats.py`. `walk_away` is the
number the app puts on screen.

THIS SCRIPT NEVER WRITES TO YOUR DRAFT. The harness holds state in memory and never
constructs a `DraftLog`; the environment override below is belt and braces, so that even
a future accidental `get_draft_log()` lands in a temp directory instead of the live log.
Settings are READ but never written -- the harness measures the league you configured.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault(
    "FBB_DRAFT_LOG_PATH",
    str(Path(tempfile.mkdtemp(prefix="fbb-harness-")) / "draft_log.jsonl"),
)

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.pricing.board import static_board              # noqa: E402
from backend.fbb.settings import get_settings                   # noqa: E402
from backend.fbb.sim.gamelogs import (                          # noqa: E402
    DEFAULT_SEASON, GameLogsUnavailable, load_weekly_logs,
)
from backend.fbb.sim.harness import (                           # noqa: E402
    as_dict, format_result, run_harness,
)
from backend.fbb.sim.resample import build_donors, describe     # noqa: E402
from backend.fbb.sim.seats import POLICIES                      # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=50,
                        help="paired trials (section 13.2 wants >=50, prefers >=200)")
    parser.add_argument("--policy", default="walk_away", choices=POLICIES,
                        help="how the engine's board becomes a bid")
    parser.add_argument("--weeks", type=int, default=2000,
                        help="simulated weeks per draft in the resample scorer")
    parser.add_argument("--season", default=DEFAULT_SEASON,
                        help="game-log season backing the resample scorer")
    parser.add_argument("--seed", type=int, default=0, help="first seed")
    parser.add_argument("--team", default=None, help="seat under test")
    parser.add_argument("--log", type=Path, default=None,
                        help="directory for the per-draft JSONL log")
    parser.add_argument("--no-resample", action="store_true",
                        help="parametric scorer only -- FASTER AND NOT SUFFICIENT")
    args = parser.parse_args()

    settings = get_settings()
    team = args.team or settings.my_team
    board = static_board()
    print(f"pool: {len(board.pool.players)} players from {board.pool.source_path.name}")
    print(f"league: {settings.teams} teams, ${settings.budget}, "
          f"{settings.roster_spots} spots, seat {team!r}")

    donors = None
    if not args.no_resample:
        try:
            logs = load_weekly_logs(args.season)
        except GameLogsUnavailable as exc:
            print(f"\n{exc}")
            print("running with the PARAMETRIC scorer only. Section 13.3: a shared")
            print("miscalibration between optimiser and evaluator is invisible, so do")
            print("not read this run as a verdict.\n")
        else:
            donors = build_donors(board, logs)
            facts = describe(donors, board)
            print(f"resample scorer: {args.season} logs, "
                  f"{facts['self_donors']} self-donors + "
                  f"{facts['matched_donors']} profile-matched, "
                  f"{facts['games_per_week']:.2f} games/week measured")

    print(f"\nrunning {args.n} paired trials, policy {args.policy!r} ...")
    started = time.perf_counter()

    def progress(done: int, total: int, trial) -> None:
        if done == 1 or done % 10 == 0 or done == total:
            rate = (time.perf_counter() - started) / done
            print(f"  {done:4}/{total}  {rate:.1f}s/trial  "
                  f"eta {(total - done) * rate / 60:.0f}m", flush=True)

    log_path = (args.log / f"drafts_{args.policy}.jsonl") if args.log else None
    result = run_harness(
        board, n=args.n, policy=args.policy, donors=donors, weeks=args.weeks,
        team=team, first_seed=args.seed, log_path=log_path, progress=progress,
    )

    print()
    print("=" * 78)
    print(format_result(result))
    print("=" * 78)

    if args.log:
        summary = args.log / f"summary_{args.policy}.json"
        summary.parent.mkdir(parents=True, exist_ok=True)
        summary.write_text(json.dumps(as_dict(result), indent=2))
        print(f"per-draft log: {log_path}")
        print(f"summary:       {summary}")

    print()
    print("Read the CI, not the mean. A single run is noise, and section 12's hard rule")
    print("still stands: nothing in constants.py moves on a result whose interval")
    print("straddles zero.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
