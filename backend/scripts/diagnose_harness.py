"""Read a harness run's per-draft log and say WHY the seat did what it did.

    .venv/bin/python backend/scripts/run_harness.py --n 200 --log out/
    .venv/bin/python backend/scripts/diagnose_harness.py out/drafts_walk_away.jsonl

Section 12's mandate is "diagnose the mechanism before changing pricing", and a mean
delta with a confidence interval says nothing about mechanism -- it says only that there
is one. This script is the other half of the harness: it takes the per-draft log and
prints the handful of cuts that have actually distinguished hypotheses.

  * SPEND vs OUTCOME. If a bid policy leaves money on the table, this is where it shows,
    and the correlation is the difference between "prices the right players wrong" and
    "never gets to the auction at all".
  * THE BID ITSELF. How often the submitted number is $0, and whether the WTP crossing
    or the opponent-budget ceiling is what put it there. Those are two different bugs
    with two different fixes.
  * THE TAIL. Section 12's strongest lead is a bimodal rank distribution -- "occasionally
    drafts a genuinely bad roster". An average hides a tail by construction, so the worst
    and best drafts are printed whole, with the prices paid, to be read rather than
    summarised.

Nothing here asserts. It prints, and the reader judges -- the same discipline as
`check_board.py` and `check_bids.py`.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SPEND_BANDS = ((0, 100), (100, 150), (150, 180), (180, 10_000))
TOP3_BANDS = ((0, 140), (140, 160), (160, 175), (175, 10_000))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="drafts_<policy>.jsonl from --log")
    parser.add_argument("--scorer", default="resample",
                        choices=("resample", "parametric"),
                        help="which scorer's delta to cut on")
    parser.add_argument("--tail", type=int, default=10,
                        help="how many worst/best drafts to print whole")
    args = parser.parse_args()

    rows = [json.loads(line) for line in args.log.read_text().splitlines() if line]
    if not rows:
        print(f"no drafts in {args.log}")
        return 1

    scorer = args.scorer
    delta = np.array([r["delta"][scorer] for r in rows])
    rank = np.array([r["rank"][scorer] for r in rows])
    spent = np.array([r["spent"] for r in rows], dtype=float)

    # Read off the log, never written down here: a run at any team count other than
    # sixteen printed its rank against a literal 16 until 2026-09-24. Logs written
    # before that do not carry the field, so fall back to the seats that appear in
    # the purchase list rather than guessing.
    seats = rows[0].get("teams") or len({p["team"] for p in rows[0]["purchases"]})
    print(f"{len(rows)} drafts, policy {rows[0]['policy']!r}, scored by {scorer}")
    print(f"delta {delta.mean():+.4f}   rank {rank.mean():.1f}/{seats}   "
          f"spend ${spent.mean():.0f}")

    _budget(spent, delta, rank)
    _concentration(rows, delta, rank)
    _bids(rows)
    _market(rows)
    _builds(rows, scorer)
    _tail(rows, rank, scorer, args.tail)
    return 0


def _budget(spent: np.ndarray, delta: np.ndarray, rank: np.ndarray) -> None:
    print()
    print("-- spend vs outcome " + "-" * 58)
    print(f"  spend: mean ${spent.mean():.0f}, sd ${spent.std():.0f}, "
          f"min ${spent.min():.0f}, max ${spent.max():.0f}")
    print(f"  correlation(spend, delta) = {np.corrcoef(spent, delta)[0, 1]:+.3f}")
    print()
    print(f"  {'band':>14}  {'n':>4}  {'delta':>8}  {'rank':>5}")
    for low, high in SPEND_BANDS:
        mask = (spent >= low) & (spent < high)
        if not mask.any():
            continue
        label = f"${low}-{min(high, 999)}"
        print(f"  {label:>14}  {mask.sum():>4}  {delta[mask].mean():>+8.4f}  "
              f"{rank[mask].mean():>5.1f}")
    print()
    print("  A strong positive correlation here means the seat's problem is that it is")
    print("  not IN the auction, not that it is buying the wrong players.")


def _concentration(rows: list[dict], delta: np.ndarray, rank: np.ndarray) -> None:
    """HOW the budget was spread, which is the cut that matters once it is all spent.

    Phase 8's strongest correlate was spend itself -- the seat left $56 on the table and
    `corr(spend, delta) = +0.535` said the problem was not being in the auction at all.
    After Phase 12's S1-S3 the seat spends $200 of $200 in effectively every draft, which
    makes that cut degenerate: one band, no variance, a correlation of nothing against
    nothing. The question it answered has moved rather than gone away. The seat is in the
    auction now, so what varies is HOW it spreads the same $200, and the shapes it
    produces are visibly different -- five or six players in the forties, against three in
    the sixties and a row of minimum-bid bodies.

    Nothing here is normative. A concentrated roster is not wrong by construction; §12's
    own recipe has the room overpaying for stars, so paying up can be right. This prints
    what the tail actually correlates with and leaves the reading to the reader.
    """
    prices = [sorted(r["prices"], reverse=True) for r in rows]
    top3 = np.array([sum(p[:3]) for p in prices], dtype=float)
    fills = np.array([sum(1 for x in p if x <= 1) for p in prices], dtype=float)
    legal = np.array([bool(r["legal_lineup"]) for r in rows])

    print()
    print("-- how the budget was SPREAD " + "-" * 49)
    print(f"  correlation(top-3 spend, delta)     = "
          f"{np.corrcoef(top3, delta)[0, 1]:+.3f}")
    print(f"  correlation($1 fills, delta)        = "
          f"{np.corrcoef(fills, delta)[0, 1]:+.3f}")
    print()
    print(f"  {'top-3 spend':>14}  {'n':>4}  {'delta':>8}  {'rank':>5}  {'legal':>6}")
    for low, high in TOP3_BANDS:
        mask = (top3 >= low) & (top3 < high)
        if not mask.any():
            continue
        print(f"  {f'${low}-{min(high, 999)}':>14}  {mask.sum():>4}  "
              f"{delta[mask].mean():>+8.4f}  {rank[mask].mean():>5.1f}  "
              f"{legal[mask].mean() * 100:>5.0f}%")
    print()
    print("  Positional legality is NOT scored here, and this is where that shows: if")
    print("  the illegal rosters score BETTER, the seat is buying its delta partly with")
    print("  coverage the harness does not charge it for and the real league does.")
    print(f"  legal five   delta {delta[legal].mean():+.4f} (n={int(legal.sum())})")
    print(f"  illegal five delta {delta[~legal].mean():+.4f} "
          f"(n={int((~legal).sum())})")


def _bids(rows: list[dict]) -> None:
    bids = [b for r in rows for b in r["engine_bids"]]
    if not bids:
        return
    bid = np.array([b["bid"] for b in bids], dtype=float)
    market = np.array([b["market"] for b in bids], dtype=float)
    crossing = np.array([b["crossing"] for b in bids], dtype=float)
    # Older saved runs used `ceiling`; keep them diagnosable after the signal was
    # renamed to describe what it actually estimates.
    clearing = np.array([
        b.get("expected_clearing", b.get("ceiling")) for b in bids
    ], dtype=float)

    print()
    print("-- the bid itself " + "-" * 60)
    print(f"  {len(bids)} bids submitted across every lot the seat was alive for")
    print(f"  submitted $0:                 {(bid == 0).mean() * 100:5.1f}%")
    if not np.isnan(crossing).all():
        print(f"  WTP crossing was $0:          {np.nanmean(crossing == 0) * 100:5.1f}%")
        print(f"  expected clearing below WTP:  "
              f"{np.nanmean(crossing > clearing) * 100:5.1f}%")
        print("    (the first number is the lookahead collapsing; the second is the")
        print("     opponent model capping a valuation it had. Different bugs.)")

    priced = market > 1.5
    if priced.any():
        ratio = bid[priced] / market[priced]
        print(f"  on the {priced.sum()} lots priced above the $1 floor:")
        print(f"    submitted $0:               {(bid[priced] == 0).mean() * 100:5.1f}%")
        print(f"    bid/market  median {np.median(ratio):.2f}  "
              f"mean {ratio.mean():.2f}  90th pct {np.quantile(ratio, 0.9):.2f}")


def _market(rows: list[dict]) -> None:
    """What the simulated room actually PAID, against what the board said things cost.

    Suspect #2 in section 12 is harness bot realism, and this is the cut that makes it
    checkable rather than rhetorical. Sixteen bots each draw a taste with sd 0.15 and the
    lot clears at the SECOND-highest willingness, so the clearing price is an order
    statistic, not a mean -- it sits well above the modelled market price on contested
    lots by construction. A seat that prices at market and stops there never wins one.

    The join is positional: the engine is asked for a bid on every lot until its roster
    fills and never again, so its i-th logged bid is the i-th lot of the auction.
    """
    ratios: list[tuple[int, float]] = []
    for row in rows:
        purchases = row["purchases"]
        for i, bid in enumerate(row["engine_bids"]):
            if i >= len(purchases):
                break
            market = bid["market"]
            if market > 1.5:
                ratios.append((i, purchases[i]["price"] / market))
    if not ratios:
        return

    print()
    print("-- what the simulated room paid " + "-" * 46)
    lot = np.array([r[0] for r in ratios])
    ratio = np.array([r[1] for r in ratios])
    print(f"  clearing price / market price over {len(ratio)} lots above the $1 floor:")
    print(f"    median {np.median(ratio):.2f}   mean {ratio.mean():.2f}   "
          f"90th pct {np.quantile(ratio, 0.9):.2f}")
    for low, high in ((0, 10), (10, 30), (30, 70), (70, 999)):
        mask = (lot >= low) & (lot < high)
        if mask.any():
            print(f"    lots {low:>3}-{min(high, 144):<3}  n={mask.sum():>6}  "
                  f"median {np.median(ratio[mask]):.2f}")
    print("  A median well above 1.0 on the early lots means the room overpays for")
    print("  stars relative to the board -- read any 'the engine won't buy stars'")
    print("  finding against this number, not against the board's own prices.")


def _builds(rows: list[dict], scorer: str) -> None:
    print()
    print("-- final leading build " + "-" * 55)
    groups: dict[str, list[float]] = {}
    for row in rows:
        leader = max(row["punt_standings"], key=row["punt_standings"].get)
        groups.setdefault(leader, []).append(row["delta"][scorer])
    for name, values in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        print(f"  {name:16} n={len(values):>4}   delta {np.mean(values):+.4f}")
    print("  A build that appears rarely AND loses badly is a tail pathology worth")
    print("  chasing; one that appears often is just what the engine does.")


def _tail(rows: list[dict], rank: np.ndarray, scorer: str, n: int) -> None:
    order = np.argsort(rank)
    for label, indices in (("worst", order[::-1][:n]), ("best", order[:n])):
        print()
        print(f"-- the {n} {label} drafts " + "-" * (55 - len(label)))
        for i in indices:
            row = rows[int(i)]
            prices = ",".join(str(p) for p in row["prices"])
            print(f"  seed {row['seed']:>4}  rank {row['rank'][scorer]:>2}  "
                  f"${row['spent']:>3}  delta {row['delta'][scorer]:>+.3f}  [{prices}]")
            print(f"        {', '.join(row['roster'][:5])}")


if __name__ == "__main__":
    raise SystemExit(main())
