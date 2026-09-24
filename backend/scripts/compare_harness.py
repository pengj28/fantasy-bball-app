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

BOTH PRECONDITIONS FAIL ACROSS A RULE CHANGE, so this script now refuses one. If the two
runs scored different CATEGORY SETS, the resample scorer is not the same ruler (its
category columns and its matchup threshold both move) and the control arm is not identical
(the bots price off `market_price`, and the board is rebuilt from scratch). Seeds still
line up perfectly, which is exactly what makes it dangerous: the comparison runs, and
prints a number with no meaning. `--across-leagues` forces it anyway and says why that is
almost never what you want.

Runs recorded before the summary carried its league have no `league` block at all. Those
cannot be checked, so they are reported as unverifiable rather than assumed compatible.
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


def _rosters(baseline: Path, variant: Path, seeds: list[int]) -> None:
    """How often the two arms bought the SAME ROSTER.

    Equal total spend is nearly automatic once the seat spends $200 in every draft, and
    reading it as "the arms drafted the same team" is wrong by an order of magnitude --
    on S5's pair it is 185 of 200 against 25 of 200. Roster identity is the number that
    says whether the term under test changes BEHAVIOUR, which is a different question
    from whether it changes outcomes, and the interesting case is a term that changes
    the first and not the second.

    The rosters live in the per-draft log rather than the summary, so this reads the
    sibling `drafts_<label>.jsonl` beside each summary and says nothing if either is
    missing.
    """
    logs = []
    for path in (baseline, variant):
        sibling = path.with_name(path.name.replace("summary_", "drafts_")
                                 ).with_suffix(".jsonl")
        if not sibling.exists():
            return
        logs.append({json.loads(line)["seed"]: json.loads(line)
                     for line in sibling.read_text().splitlines() if line})
    shared = [s for s in seeds if s in logs[0] and s in logs[1]]
    same = sum(sorted(logs[0][s]["roster"]) == sorted(logs[1][s]["roster"])
               for s in shared)
    # Read the roster size off the log rather than writing it down. This line said "NINE
    # PLAYERS" while the league rostered seven, which is the stale-literal bug commit
    # 7439ce0 removed from 24 tests and missed here because no assertion depends on it.
    size = len(logs[0][shared[0]]["roster"]) if shared else 0
    print(f"  drafts where the two arms bought the SAME {size} PLAYERS: "
          f"{same} of {len(shared)}")


def _refuse_cross_room(base: dict, variant: dict, forced: bool) -> bool:
    """True if the two runs faced different opponents and the user did not insist.

    Same failure as the category check and the same reason it needs a refusal rather than
    a reader's attention: the control-seat check will NOT catch it. Both arms of a trial
    share the room, so the control differences to exactly 0.0000 across two different
    rooms and the safety check reads as a pass. What the difference would conflate is how
    much better the engine got against how much easier its opponents are -- and rooms
    differ enormously on that, from a market paying 1.38x for stars to one paying 1.14x.
    """
    left, right = base.get("room"), variant.get("room")
    if left is None or right is None:
        print("NOTE: one or both runs predate the `room` field, so they were run in "
              "the default\n      price-taking market. Confirm that is true of both.")
        return False
    if left == right:
        return False
    print(f"REFUSING: these runs drafted against different opponents.\n"
          f"  baseline: room {left!r}\n"
          f"  variant:  room {right!r}\n\n"
          f"The control-seat check below CANNOT catch this. Both arms of a trial share\n"
          f"the room, so the control differences to exactly 0.0000 across two rooms and\n"
          f"the check reads as a clean pass while the comparison is meaningless.\n\n"
          f"A room's delta is 'the engine minus the manager it replaced, in THIS market'.\n"
          f"Differencing two of them mixes a change in the engine with a change in how\n"
          f"hard the opponents are. To compare rooms, read each room's own delta side by\n"
          f"side -- that is what `check_rooms.py` and section 18's table are for.\n\n"
          f"Pass --across-leagues to override.")
    return not forced


def _refuse_cross_league(base: dict, variant: dict, forced: bool) -> bool:
    """True if the two runs are not comparable and the user did not insist.

    Checks the CATEGORY SET specifically, rather than the whole league block. Teams and
    budget change what a win rate means too, but the category set is the one that changes
    the SCORER -- and a difference measured with two rulers is not a difference.
    """
    left = (base.get("league") or {}).get("categories")
    right = (variant.get("league") or {}).get("categories")

    if left is None or right is None:
        print("NOTE: one or both runs predate the league block in the summary, so the "
              "category sets\n      cannot be checked. Confirm by hand that both were "
              "run under the same rules.")
        return False

    if left == right:
        return False

    print(f"REFUSING: these runs scored different categories.\n"
          f"  baseline: {len(left)} -- {', '.join(left)}\n"
          f"  variant:  {len(right)} -- {', '.join(right)}\n\n"
          f"AND THIS SCRIPT'S OWN SAFETY CHECK WILL NOT CATCH IT, which is why the\n"
          f"refusal is here rather than left to the reader. The check above is 'the\n"
          f"control seat must difference to ~0', and across a category change it reads\n"
          f"-0.0005 and looks like a pass. It is vacuous: the control arm is a\n"
          f"price-taking bot in a room of price-taking bots, so the field is symmetric\n"
          f"and its win rate is pinned near 0.50 under ANY category set. A statistic that\n"
          f"is 0.50 by construction in both arms cannot detect that the ruler changed.\n\n"
          f"What the difference would actually conflate: how much better the ENGINE got,\n"
          f"and how much more there is to win. Phase 10's Finding 4 measured\n"
          f"win-probability spread at sd 0.221 over nine categories against 0.155 over\n"
          f"eleven, so the same raw delta is worth much less in the wider league. Compare\n"
          f"each run's engine-vs-its-own-control delta as a SHARE of its own spread.\n\n"
          f"--across-leagues forces this if you know what you are reading.")
    if forced:
        print("\n--across-leagues given; continuing anyway.\n")
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("baseline", type=Path, help="summary_<label>.json, the arm WITH")
    ap.add_argument("variant", type=Path, help="summary_<label>.json, the arm WITHOUT")
    ap.add_argument("--scorer", default="resample", choices=("resample", "parametric"))
    ap.add_argument("--across-leagues", action="store_true",
                    help="difference two runs scored under DIFFERENT league rules; "
                         "almost never valid -- see the module docstring")
    args = ap.parse_args()

    base_payload, base = _by_seed(args.baseline)
    var_payload, variant = _by_seed(args.variant)
    if _refuse_cross_league(base_payload, var_payload, args.across_leagues):
        return 1
    if _refuse_cross_room(base_payload, var_payload, args.across_leagues):
        return 1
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
    print(f"  drafts where the two arms spent the same TOTAL: "
          f"{int((spend == 0).sum())} of {len(seeds)}")
    _rosters(args.baseline, args.variant, seeds)
    print()
    print("=" * 78)
    print("Read the resample interval. A straddle at this N means the term's effect on "
          "outcomes\nis smaller than the harness can resolve -- which is itself the "
          "answer to 'is this\nworth keeping for the win rate', and not an argument "
          "either way about its physics.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
