"""Two harness runs, differenced seed by seed. Phase 12's S5, question 3.

    .venv/bin/python backend/scripts/compare_harness.py \\
        out/summary_walk_away.json out/summary_no_schedule_term.json

S4 added a variance term whose own falsification moved beta 0.003 the wrong way and
correlation 0.0004 the right way -- both far below what a calibration statistic can
settle. The harness measures the quantity that actually matters, so the A/B is: run the
same 200 seeds with the term and without it, and difference them.

THE COMPARISON IS PAIRED TWICE OVER, and that is what makes it sharp. Within a run, each
trial is already engine-minus-control on one seed. ACROSS runs, seed s deals the same
room to both arms, and -- for the resample scorer -- the control arm is bitwise identical
between them, because a term in the engine's variance model cannot reach a draft the
engine is not sitting in, nor the real player-weeks the resample scorer draws. So the
cross-arm difference on a seed is a difference of two drafts that share everything except
the term under test, and its standard error is a fraction of either run's own.

WHICH NUMBERS ARE COMPARABLE ACROSS THE ARMS, stated because one of them is not:

  * RESAMPLE -- comparable. It shares no variance model with the engine, so it is the
    same ruler in both arms. This is the A/B.
  * PARAMETRIC -- NOT comparable. Zeroing the term changes the parametric scorer itself,
    so the ablation arm's parametric score is measured with a different instrument. It is
    printed for context and must not be read as the effect.

A paired-t interval on the resample difference is the verdict, and the rule this repo has
held since phase 8 applies: an interval that straddles zero says the effect is not
resolved at this N, not that the term is worthless.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from scipy import stats


def _by_seed(path: Path) -> tuple[dict, dict[int, dict]]:
    payload = json.loads(path.read_text())
    return payload, {t["seed"]: t for t in payload["trials"]}


def _paired(values: np.ndarray) -> tuple[float, float, float, float]:
    n = len(values)
    mean = float(values.mean())
    sem = float(values.std(ddof=1) / np.sqrt(n)) if n > 1 else 0.0
    half = float(stats.t.ppf(0.975, n - 1)) * sem if n > 1 else 0.0
    return mean, sem, mean - half, mean + half


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("baseline", type=Path, help="summary_<label>.json, the arm WITH")
    ap.add_argument("variant", type=Path, help="summary_<label>.json, the arm WITHOUT")
    ap.add_argument("--scorer", default="resample", choices=("resample", "parametric"))
    args = ap.parse_args()

    base_payload, base = _by_seed(args.baseline)
    var_payload, variant = _by_seed(args.variant)
    seeds = sorted(set(base) & set(variant))
    if not seeds:
        print("the two runs share no seeds; there is nothing paired to difference")
        return 1
    print(f"{len(seeds)} shared seeds "
          f"({len(base)} and {len(variant)} trials in the two runs)")
    print(f"  A  {args.baseline.name}  policy {base_payload['policy']!r}")
    print(f"  B  {args.variant.name}  policy {var_payload['policy']!r}")
    print()

    for scorer in ("resample", "parametric"):
        if scorer not in base[seeds[0]]["engine"]:
            continue
        engine = np.array([variant[s]["engine"][scorer] - base[s]["engine"][scorer]
                           for s in seeds])
        control = np.array([variant[s]["control"][scorer] - base[s]["control"][scorer]
                            for s in seeds])
        delta = np.array([(variant[s]["engine"][scorer] - variant[s]["control"][scorer])
                          - (base[s]["engine"][scorer] - base[s]["control"][scorer])
                          for s in seeds])
        note = ("THE A/B" if scorer == "resample"
                else "NOT comparable across arms -- different ruler, context only")
        mean, sem, low, high = _paired(engine)
        verdict = "significant" if low > 0 or high < 0 else "straddles zero"
        print(f"{scorer}  ({note})")
        print(f"  B minus A, engine seat : {mean:+.4f}  SEM {sem:.4f}  "
              f"95% CI [{low:+.4f}, {high:+.4f}]  ({verdict})")
        print(f"  B minus A, control seat: {control.mean():+.4f}  "
              f"(must be ~0 for resample: the control draft cannot see the term)")
        print(f"  B minus A, own delta   : {delta.mean():+.4f}")
        print(f"  arm means: A {np.mean([base[s]['engine'][scorer] for s in seeds]):.4f}"
              f"   B {np.mean([variant[s]['engine'][scorer] for s in seeds]):.4f}")
        print(f"  seeds where B beat A: "
              f"{100 * float(np.mean(engine > 0)):.0f}%")
        print()

    spend = np.array([variant[s]["engine_spent"] - base[s]["engine_spent"]
                      for s in seeds], dtype=float)
    print(f"  spend: A ${np.mean([base[s]['engine_spent'] for s in seeds]):.0f}, "
          f"B ${np.mean([variant[s]['engine_spent'] for s in seeds]):.0f} "
          f"({spend.mean():+.1f})")
    print(f"  drafts where the two arms bought an identically-priced roster: "
          f"{int((spend == 0).sum())} of {len(seeds)}")
    print()
    print("=" * 78)
    print("Read the resample interval. A straddle at this N means the term's effect on "
          "outcomes\nis smaller than the harness can resolve -- which is itself the "
          "answer to 'is this\nworth keeping for the win rate', and not an argument "
          "either way about its physics.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
