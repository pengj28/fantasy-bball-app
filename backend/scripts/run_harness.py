"""The self-play harness. Section 13.2-13.3, section 16.4.

    .venv/bin/python backend/scripts/run_harness.py --n 200
    .venv/bin/python backend/scripts/run_harness.py --n 200 --policy crossing
    .venv/bin/python backend/scripts/run_harness.py --n 50 --policy additive --log out/
    .venv/bin/python backend/scripts/run_harness.py --n 200 --jobs 8 --progress out/

A paired trial costs about four minutes after phase 12's S1, so N=200 is thirteen hours
on one core. `--jobs` spreads the seeds over worker processes and changes no number --
every RNG stream is keyed on the seed, so a trial is a pure function of it. `--progress`
writes a heartbeat file after every finished trial; watch it with

    .venv/bin/python backend/scripts/watch_harness.py out/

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
from datetime import datetime
from pathlib import Path

# One BLAS thread per process. The workload is already single-threaded -- a serial run
# measures 99% of one core -- so this costs nothing, and without it `--jobs 8` would
# start eight processes that each try to use every core.
for _var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
             "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

os.environ.setdefault(
    "FBB_DRAFT_LOG_PATH",
    str(Path(tempfile.mkdtemp(prefix="fbb-harness-")) / "draft_log.jsonl"),
)

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.pricing.board import static_board              # noqa: E402
from backend.fbb.settings import get_settings                   # noqa: E402
from backend.fbb.sim.ablation import zero_schedule_term        # noqa: E402
from backend.fbb.sim.gamelogs import (                          # noqa: E402
    DEFAULT_SEASON, GameLogsUnavailable, load_weekly_logs,
)
from backend.fbb.sim.harness import (                           # noqa: E402
    SCORERS, as_dict, estimate, format_result, run_harness,
)
from backend.fbb.sim.profiles import DEFAULT_ROOM, ROOMS, room_profiles  # noqa: E402
from backend.fbb.sim.resample import build_donors, describe     # noqa: E402
from backend.fbb.sim.seats import POLICIES                      # noqa: E402


def _write_heartbeat(path: Path, label, args, team, seen, done, total,
                     started_wall, elapsed, rate) -> None:
    """One small JSON file, rewritten after every finished trial.

    WHY A FILE AND NOT JUST STDOUT. A thirteen-hour run is started in the background and
    read hours later from some other terminal, and stdout by then is a wall of text whose
    last ETA line may be nine trials old. This is the run's current state, in a fixed
    place, atomically replaced -- so a reader either sees the previous trial's state or
    this one's, never half a file.

    The running delta is in here too, with its interval, because the honest answer to
    "how is it going" at trial 60 of 200 is a mean and a CI, not a mean.
    """
    remaining = (total - done) * rate
    payload = {
        "label": label,
        "status": "running",
        "pid": os.getpid(),
        "policy": args.policy,
        "team": team,
        "teams": get_settings().teams,
        "jobs": args.jobs,
        "ablation": "schedule_term" if args.no_schedule_term else None,
        "done": done,
        "total": total,
        "started_at": started_wall,
        "updated_at": time.time(),
        "elapsed_s": elapsed,
        "per_trial_s": rate,
        "eta_s": remaining,
        "eta_at": time.time() + remaining,
        "eta_clock": datetime.fromtimestamp(time.time() + remaining).strftime("%H:%M"),
        "scorers": {
            scorer: {
                "delta": estimate([t.delta(scorer) for t in seen]).__dict__,
                "engine": estimate([t.engine[scorer] for t in seen]).mean,
                "control": estimate([t.control[scorer] for t in seen]).mean,
                "rank_mean": sum(t.engine_rank[scorer] for t in seen) / done,
                "win_fraction": sum(t.delta(scorer) > 0 for t in seen) / done,
            }
            for scorer in SCORERS if scorer in seen[0].engine
        },
        "spend_mean": sum(t.engine_spent for t in seen) / done,
        "legal_fraction": sum(t.engine_legal for t in seen) / done,
        "last_seed": seen[-1].seed,
        "last_trial_s": seen[-1].seconds,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    os.replace(tmp, path)


def _finish_heartbeat(path: Path) -> None:
    """Mark the run finished, so a watcher stops predicting a future for it."""
    if not path.exists():
        return
    payload = json.loads(path.read_text())
    payload["status"] = "done"
    payload["eta_s"] = 0.0
    payload["updated_at"] = time.time()
    path.write_text(json.dumps(payload, indent=2))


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
    parser.add_argument("--jobs", type=int, default=1,
                        help="worker processes; trials are seed-pure, so this changes "
                             "no number, only how long you wait")
    parser.add_argument("--progress", type=Path, default=None,
                        help="directory for the heartbeat file watch_harness.py reads")
    parser.add_argument("--label", default=None,
                        help="name for this run in the log and heartbeat filenames")
    parser.add_argument("--room", default=DEFAULT_ROOM, choices=sorted(ROOMS),
                        help="which mix of opponent archetypes to draft against "
                             f"(default {DEFAULT_ROOM}, the price-taking market every "
                             "earlier measurement was taken in)")
    parser.add_argument("--no-schedule-term", action="store_true",
                        help="ABLATION: run the engine and the parametric scorer with "
                             "S4's schedule-composition variance zeroed")
    args = parser.parse_args()
    label = args.label or args.policy

    settings = get_settings()
    started_wall = time.time()
    team = args.team or settings.my_team
    board = static_board()
    if args.no_schedule_term:
        zero_schedule_term(board)
    print(f"pool: {len(board.pool.players)} players from {board.pool.source_path.name}")
    print(f"league: {settings.teams} teams, ${settings.budget}, "
          f"{settings.roster_spots} spots, {len(settings.categories)} categories, "
          f"{settings.contributors} contributors, seat {team!r}")
    # NAME THE ROOM, for invariant 14's reason. The delta depends on who the opponents
    # are at least as much as on the league shape, and two rooms' numbers sitting in one
    # table with no record of which is which is the failure that rule exists to prevent.
    counts: dict[str, int] = {}
    for profile in room_profiles(args.room, settings.team_names):
        counts[profile] = counts.get(profile, 0) + 1
    print(f"room:   {args.room} -- "
          + ", ".join(f"{n}x {k}" for k, n in sorted(counts.items()))
          + f"; the control seat plays {room_profiles(args.room, settings.team_names)[0]}")
    if args.no_schedule_term:
        print("ABLATION: S4's schedule-composition variance term is ZEROED, in the "
              "engine\n          and in the parametric scorer. Compare arms on the "
              "RESAMPLE delta only.")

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

    print(f"\nrunning {args.n} paired trials, policy {args.policy!r}, "
          f"{args.jobs} job(s) ...")
    started = time.perf_counter()
    heartbeat = (args.progress / f"progress_{label}.json") if args.progress else None
    if heartbeat is not None:
        heartbeat.parent.mkdir(parents=True, exist_ok=True)
    seen: list = []

    def progress(done: int, total: int, trial) -> None:
        seen.append(trial)
        elapsed = time.perf_counter() - started
        rate = elapsed / done
        if done == 1 or done % 10 == 0 or done == total:
            print(f"  {done:4}/{total}  {rate:.1f}s/trial  "
                  f"eta {(total - done) * rate / 60:.0f}m", flush=True)
        if heartbeat is not None:
            _write_heartbeat(heartbeat, label, args, team, seen, done, total,
                             started_wall, elapsed, rate)

    log_path = (args.log / f"drafts_{label}.jsonl") if args.log else None
    result = run_harness(
        board, n=args.n, policy=args.policy, donors=donors, weeks=args.weeks,
        team=team, first_seed=args.seed, log_path=log_path, progress=progress,
        jobs=args.jobs, season=(args.season if donors is not None else None),
        ablation=("schedule_term" if args.no_schedule_term else None),
        room=args.room,
    )
    if heartbeat is not None:
        _finish_heartbeat(heartbeat)

    print()
    print("=" * 78)
    print(format_result(result))
    print("=" * 78)

    if args.log:
        summary = args.log / f"summary_{label}.json"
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
