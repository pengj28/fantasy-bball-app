"""How much longer is that harness run going to take? Read its heartbeat and say.

    .venv/bin/python backend/scripts/watch_harness.py out/            # live, refreshing
    .venv/bin/python backend/scripts/watch_harness.py out/ --once     # one snapshot
    .venv/bin/python backend/scripts/watch_harness.py out/ --expect 2 # two runs queued

`run_harness.py --progress out/` rewrites `out/progress_<label>.json` after every
finished trial. This reads every such file in a directory and prints, per run, a bar, the
measured seconds per trial, and the wall-clock time it expects to finish at -- plus, if
more than one run is going or queued, a TOTAL line for the whole batch.

IT ALSO PRINTS THE RUNNING RESULT, which matters more than it looks. A harness run is
hours long and the first question at trial 60 is never "how far in" on its own -- it is
"is this going anywhere". So the delta, its 95% interval and the sign test are here, with
the same health warning the final report carries: an interval that straddles zero is not
a result, and a partial run's interval straddles zero for a while by construction.

The heartbeat is written atomically, so a read during a write gets the previous trial's
state rather than half a file. A file whose `updated_at` has gone quiet for longer than
a few trials is flagged STALLED -- the run died, and the heartbeat is the only place that
shows it without hunting for the terminal it was started in.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

BAR_WIDTH = 34


def _bar(fraction: float) -> str:
    filled = int(round(BAR_WIDTH * max(0.0, min(1.0, fraction))))
    return "#" * filled + "." * (BAR_WIDTH - filled)


def _hms(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def _throughput(run: dict) -> tuple[float, float, bool]:
    """Wall seconds per trial, and the seconds left. Returns (rate, eta, warming).

    THE FIRST BATCH IS A TRANSIENT AND IT HAS TO BE HANDLED, or the first ETA a watcher
    ever prints is wrong by the job count. `jobs` workers all start on the same second,
    so nothing finishes for a whole trial and then eight land together: at the first
    completion `elapsed / done` reads one trial (five minutes) as the cost of one trial,
    and multiplies it by 199. Until the pipeline has drained once, the honest estimate is
    `elapsed / jobs` -- the batch that is about to land is the throughput. After that,
    `elapsed / done` is right and carries the startup cost with it, slightly pessimistic
    and self-correcting.
    """
    done, jobs, total = run["done"], max(1, run.get("jobs", 1)), run["total"]
    warming = done < jobs
    effective = min(jobs, total) if warming else done
    rate = run["elapsed_s"] / effective
    return rate, max(0.0, (total - done) * rate), warming


def _render(runs: list[dict], expect: int) -> str:
    now = time.time()
    lines: list[str] = [
        f"harness runs  ({datetime.now().strftime('%H:%M:%S')})",
        "",
    ]
    done_trials = sum(r["done"] for r in runs)
    total_trials = sum(r["total"] for r in runs)
    slowest_eta = 0.0
    rates: list[float] = []

    for run in runs:
        quiet = now - run["updated_at"]
        rate, eta, warming = _throughput(run)

        # A CLOSED LID IS NOT A STALL, and the two look identical from the file. The
        # heartbeat measures work with `perf_counter`, which does not advance while the
        # machine is asleep, and stamps the wall clock with `time.time()`, which does.
        # The gap between them is time the run spent suspended -- on a laptop running a
        # four-hour batch overnight that is most of the night, and without this line the
        # watcher reports an elapsed time three hours short of the clock and looks
        # broken. Every rate and ETA below is in COMPUTE time, so the finishing clock
        # time assumes the lid stays open from here.
        suspended = (now - run["started_at"]) - run["elapsed_s"]
        stalled = run["status"] == "running" and quiet > 6 * rate * run.get("jobs", 1) + 180
        if run["status"] == "done":
            state = "DONE"
        elif stalled:
            state = f"STALLED? nothing for {_hms(quiet)}"
        else:
            finish = datetime.fromtimestamp(now + eta).strftime("%a %H:%M")
            state = (f"eta {_hms(eta)}  finishes ~{finish}"
                     + ("  (first batch still landing)" if warming else ""))
            slowest_eta = max(slowest_eta, eta)
        rates.append(rate)

        ablation = f"  [{run['ablation']} ZEROED]" if run.get("ablation") else ""
        lines += [
            f"{run['label']}  policy {run['policy']}  {run['jobs']} jobs{ablation}",
            f"  [{_bar(run['done'] / run['total'])}] {run['done']:4}/{run['total']}"
            f"  {100 * run['done'] / run['total']:3.0f}%",
            f"  elapsed {_hms(run['elapsed_s'])}   {rate:.1f}s/trial"
            f"   {state}",
        ]
        if suspended > 300:
            lines.append(
                f"  ({_hms(suspended)} of that wall clock was spent ASLEEP -- no work "
                f"lost, nothing to restart)")
        for scorer, stats in run["scorers"].items():
            delta = stats["delta"]
            verdict = ("significant" if delta["low"] > 0 or delta["high"] < 0
                       else "straddles zero")
            lines.append(
                f"    {scorer:10s} delta {delta['mean']:+.4f}  "
                f"CI [{delta['low']:+.4f}, {delta['high']:+.4f}]  {verdict}   "
                f"rank {stats['rank_mean']:.1f}/{run.get('teams', '?')}  "
                f"won {100 * stats['win_fraction']:.0f}%"
            )
        lines.append(
            f"    spend ${run['spend_mean']:.0f}   legal five "
            f"{100 * run['legal_fraction']:.0f}%   last seed {run['last_seed']}"
        )
        lines.append("")

    # The batch view. A queued run has no file yet, so its cost is estimated from the
    # runs that HAVE started -- stated as an assumption rather than folded in silently.
    queued = max(0, expect - len(runs))
    if len(runs) > 1 or queued:
        rate = sum(rates) / len(rates) if rates else 0.0
        typical = max((r["total"] for r in runs), default=0)
        remaining = slowest_eta + queued * typical * rate
        lines += [
            f"TOTAL  {done_trials}/{total_trials + queued * typical} trials"
            f"  across {len(runs)} started"
            + (f" + {queued} queued (assumed {typical} trials each)" if queued else ""),
            f"       all done in ~{_hms(remaining)}, about "
            f"{datetime.fromtimestamp(now + remaining).strftime('%a %H:%M')}",
            "",
        ]

    lines.append("An interval that straddles zero is not a result -- and a partial run's")
    lines.append("interval straddles zero for a while by construction. Read the end.")
    return "\n".join(lines)


def _load(directory: Path) -> list[dict]:
    paths = sorted(directory.glob("progress_*.json")) if directory.is_dir() else [directory]
    runs = []
    for path in paths:
        try:
            runs.append(json.loads(path.read_text()))
        except (json.JSONDecodeError, FileNotFoundError):
            continue  # mid-write, or just deleted; the next tick will have it
    return runs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path", type=Path, nargs="?", default=Path("out"),
                    help="directory holding progress_*.json, or one such file")
    ap.add_argument("--interval", type=float, default=10.0, help="seconds between reads")
    ap.add_argument("--once", action="store_true", help="print one snapshot and exit")
    ap.add_argument("--expect", type=int, default=0,
                    help="how many runs the batch will have in total, including ones "
                         "that have not started yet")
    args = ap.parse_args()

    while True:
        runs = _load(args.path)
        if not runs:
            print(f"no heartbeat in {args.path} yet "
                  f"(run_harness.py --progress {args.path})")
        else:
            text = _render(runs, args.expect)
            if args.once:
                print(text)
            else:
                print("\033[2J\033[H" + text, flush=True)
        if args.once:
            return 0
        if runs and all(r["status"] == "done" for r in runs) and len(runs) >= args.expect:
            print("\nall runs finished.")
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
