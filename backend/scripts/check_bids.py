"""Eyeball the live board: prices, max bids, highlights, and the WTP noise floor.

Section 13.4 insists on this step for every structural change, and phase 5 is the change
most in need of it: three of this system's worst bugs were invisible to unit tests and
obvious within thirty seconds of looking at real output.

What this checks that a unit test cannot:

  * the reference shape -- fit delta exactly 0 at pick 0, the ticker at exactly 0%, the
    opponent ceiling sitting one dollar over market when every team is symmetric;
  * the `+$1` bargain artifact, counted rather than assumed, so the $3 threshold can be
    seen doing its job;
  * THE NOISE FLOOR OF THE WTP CURVE, which Phase 12's completion frontier should have
    collapsed. It is measured on candidates who cannot affect the lineup at all: their
    true curve is whatever having one fewer slot to fill is worth, identical for all of
    them, so any spread between them is completion-composition noise.

Run it after a re-saved projections file or any change to phases 3-5:

    .venv/bin/python backend/scripts/check_bids.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.league.state import derive                      # noqa: E402
from backend.fbb.model.marginal import marginal_values  # noqa: E402
from backend.fbb.pricing.board import static_board               # noqa: E402
from backend.fbb.pricing.live import live_board                  # noqa: E402
from backend.fbb.settings import get_settings                    # noqa: E402


def main() -> int:
    board = static_board()
    state = derive(())
    settings = get_settings()

    live = live_board(board, state)
    priced = [r for r in live.rows if r["max_bid"] is not None]

    print("=" * 78)
    print("LIVE BOARD AT PICK 0")
    print("=" * 78)
    print(f"  pool                 {len(board.scored)} players, {len(priced)} above replacement")
    print(f"  exchange rate        live ${live.rate.dollars_per_unit:.3f}/unit  "
          f"frozen ${live.frozen_rate.dollars_per_unit:.3f}/unit  "
          f"ticker {live.inflation:+.1%}")
    print(f"  lambda (gen 2)       ${live.opponents.exchange:,.0f} per win-unit")
    print(f"  leading build        {live.leader()} "
          f"(temperature {live.ensemble.temperature:.2f})")
    print(f"  feasibility cap      ${live.curves.feasibility_cap:.0f}")

    failures: list[str] = []

    # -- reference shape -------------------------------------------------------
    worst_fit = max(abs(r["fit_delta"]) for r in live.rows)
    _check(failures, "fit delta is exactly 0 at pick 0", worst_fit == 0.0,
           f"max |fit delta| = {worst_fit:.3e}")
    _check(failures, "ticker reads exactly 0% at pick 0", live.inflation == 0.0,
           f"ticker = {live.inflation:+.4%}")
    _check(failures, "nothing is starred when no fit delta is positive",
           not any(r["star"] for r in live.rows),
           f"{sum(r['star'] for r in live.rows)} starred")

    # -- the +$1 artifact ------------------------------------------------------
    market = np.array([r["market_price"] for r in priced])
    bid = np.array([r["max_bid"] for r in priced])
    gap = bid - market
    at_one = int((np.abs(gap - settings.min_bid) < 1e-9).sum())
    print()
    print(f"  max_bid - market     mean {gap.mean():+.1f}  median {np.median(gap):+.1f}"
          f"  min {gap.min():+.1f}  max {gap.max():+.1f}")
    print(f"  exactly +${settings.min_bid} (artifact)  {at_one} of {len(priced)} rows"
          f"  -- highlighted as bargains: {sum(r['bargain'] for r in priced)}")
    _check(failures, "the +$1 ceiling artifact is never a bargain",
           not any(r["bargain"] and abs(r["max_bid"] - r["market_price"] - 1) < 1e-9
                   for r in priced),
           "a +$1 row was tinted green")
    _check(failures, "no max bid exceeds its opponent ceiling",
           all(r["max_bid"] <= r["opponent_ceiling"] + 1e-9 for r in priced),
           "a bid broke the ceiling")

    # -- the noise floor -------------------------------------------------------
    curves = live.curves
    top = curves.candidates
    mv = marginal_values(board, state, settings.my_team, top).values[0]
    position = {c: i for i, c in enumerate(curves.candidates)}
    projected = set(live.projection.teams[settings.my_team].roster)
    inert = [
        position[c] for c, m in zip(top, mv)
        if m == 0.0 and c not in projected and c in position
        and not curves.contributes[position[c]]
    ]
    active = [position[c] for c, m in zip(top, mv) if m > 0.0 and c in position]

    print()
    print("  WTP CURVE DIAGNOSTICS")
    monotone = int(sum(np.any(np.diff(row) > 1e-12) for row in curves.raw))
    print(f"    frontier curves with an inversion: {monotone} of "
          f"{len(curves.candidates)}")
    _check(failures, "every WTP curve is structurally non-increasing", monotone == 0,
           f"{monotone} curves inverted")
    if inert and active:
        floor = curves.raw[inert, 0]
        signal = curves.raw[active, 0]
        print(f"    noise floor  wtp($0) over {len(inert)} candidates who cannot crack "
              f"the lineup: sd {floor.std():.4f}, range [{floor.min():+.4f}, {floor.max():+.4f}]")
        print(f"    signal       wtp($0) over {len(active)} who can: "
              f"median {np.median(signal):+.4f}, max {signal.max():+.4f}")
        ratio = signal.max() / floor.std() if floor.std() > 1e-12 else float("inf")
        print(f"    best-case signal-to-noise: {ratio:.1f}x "
              f"(only the very top of the board clears the floor)")
        _check(failures, "lineup-inert candidates share one continuation value",
               np.ptp(floor) < 1e-12, f"range width = {np.ptp(floor):.3e}")

    # -- the board -------------------------------------------------------------
    print()
    print(f"{'#':>3} {'player':24} {'pos':9} {'$mkt':>5} {'maxbid':>7} {'ceil':>5} "
          f"{'fit':>9} {'':2} {'builds'}")
    print("-" * 92)
    for row in live.rows[:30]:
        flags = ("*" if row["star"] else " ") + ("$" if row["bargain"] else " ")
        print(f"{row['rank']:>3} {row['name'][:24]:24} {'/'.join(row['positions']):9} "
              f"{row['market_price']:>5.0f} "
              f"{(row['max_bid'] if row['max_bid'] is not None else 0):>7.1f} "
              f"{(row['opponent_ceiling'] if row['opponent_ceiling'] is not None else 0):>5.0f} "
              f"{row['fit_delta']:>+9.4f} {flags:2} "
              f"{','.join(row['strategies'][:2])}")

    print()
    print("=" * 78)
    if failures:
        print(f"FAILED {len(failures)} check(s):")
        for line in failures:
            print(f"  - {line}")
        return 1
    print("PASS -- reference shape holds, the frontier is monotone, and the old")
    print("lineup-inert completion noise floor has collapsed.")
    return 0


def _check(failures: list[str], label: str, ok: bool, detail: str) -> None:
    print(f"  [{'ok' if ok else 'FAIL'}] {label}" + ("" if ok else f" -- {detail}"))
    if not ok:
        failures.append(f"{label}: {detail}")


if __name__ == "__main__":
    raise SystemExit(main())
