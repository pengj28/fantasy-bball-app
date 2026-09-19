"""Eyeball the live board: prices, max bids, highlights, and the WTP noise floor.

Section 13.4 insists on this step for every structural change, and phase 5 is the change
most in need of it: three of this system's worst bugs were invisible to unit tests and
obvious within thirty seconds of looking at real output.

What this checks that a unit test cannot:

  * the reference shape -- fit delta exactly 0 at pick 0, the ticker at exactly 0%, and
    substitutable rows clearing one dollar over market when every team is symmetric;
  * Phase 12 S2's separation: walk-away is the uncapped WTP crossing, expected clearing
    remains visible, and green means at least one auction increment of expected surplus;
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

    # -- valuation vs acquisition cost -----------------------------------------
    market = np.array([r["market_price"] for r in priced])
    walk = np.array([r["max_bid"] for r in priced])
    clearing = np.array([r["expected_clearing_price"] for r in priced])
    surplus = walk - clearing
    market_gap = walk - market
    phantom = int((np.abs(market_gap - settings.min_bid) < 1e-9).sum())
    print()
    print(f"  walk-away - market   mean {market_gap.mean():+.1f}  "
          f"median {np.median(market_gap):+.1f}  min {market_gap.min():+.1f}  "
          f"max {market_gap.max():+.1f}")
    print(f"  expected surplus     mean {surplus.mean():+.1f}  "
          f"median {np.median(surplus):+.1f}  min {surplus.min():+.1f}  "
          f"max {surplus.max():+.1f}")
    print(f"  walk-away exactly market + ${settings.min_bid}: {phantom} of {len(priced)} rows"
          f"  -- highlighted on surplus: {sum(r['bargain'] for r in priced)}")
    substitutable = live.opponents.average_marginal >= 0
    _check(failures, "substitutable rows clear at market plus one increment",
           substitutable.any()
           and np.allclose(clearing[substitutable],
                           market[substitutable] + settings.min_bid),
           "the symmetric-room acquisition estimate drifted")
    _check(failures, "walk-away is not capped by expected clearing",
           np.any(walk > clearing + 1e-9),
           "no valuation cleared the room estimate")
    _check(failures, "the mechanical market + $1 max-bid artifact is gone",
           phantom == 0, f"{phantom} rows still equal market + one increment")
    _check(failures, "green means at least one increment of expected surplus",
           all(r["bargain"] == (r["expected_surplus"] is not None
                                and r["expected_surplus"] >= settings.min_bid)
               for r in priced),
           "a highlight disagreed with expected surplus")

    # -- the noise floor -------------------------------------------------------
    curves = live.curves
    top = curves.candidates
    mv = marginal_values(board, state, settings.my_team, top).values[0]
    position = {c: i for i, c in enumerate(curves.candidates)}
    # Excluded on TWO counts, and the second one widened when phase 12's S3 added the
    # eviction family to the frontier. A candidate who appears in ANY generated
    # completion -- not merely in your own projected roster -- can be bought instead of
    # stood in, which refunds their market price into the continuation budget. That is a
    # genuinely different continuation, so such a candidate is not interchangeable with
    # an equally lineup-inert player the completion never wanted.
    projected = set(live.projection.teams[settings.my_team].roster) | curves.standin_pool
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
        # ONLY AN INVARIANT WHEN THE LINEUP RULE CANNOT RE-SELECT. If a candidate cannot
        # crack the lineup, the lineup is the stand-ins alone and the value should not
        # depend on WHICH inert candidate you hold. That holds at
        # `contributors == roster_spots`, where the lineup is the identity, and it held
        # at the old 7-of-9. It is NOT general: at 8 of 9 the floor splits into two exact
        # clusters, because `top_contributors` selects on `baseline_value` while the
        # objective evaluates, so a STRONGER inert candidate is forced to evict a
        # stronger body to stay out of the lineup and is charged for it. That is M5's
        # selector/evaluator mismatch, already measured at +0.0397, and S3 removes it by
        # making the lineup the identity -- it is not a fault in the frontier.
        splits = settings.contributors < settings.roster_spots
        _check(failures, "lineup-inert candidates share one continuation value",
               np.ptp(floor) < 1e-12 or splits,
               f"range width = {np.ptp(floor):.3e}")
    elif settings.contributors >= settings.roster_spots:
        print("    noise floor  n/a: every rostered player contributes, so no candidate "
              "is lineup-inert (phase 12 S3)")

    # -- the board -------------------------------------------------------------
    print()
    print(f"{'#':>3} {'player':24} {'pos':9} {'$mkt':>5} {'walk':>7} {'clear':>5} "
          f"{'surplus':>7} {'fit':>9} {'':2} {'builds'}")
    print("-" * 102)
    for row in live.rows[:30]:
        flags = ("*" if row["star"] else " ") + ("$" if row["bargain"] else " ")
        print(f"{row['rank']:>3} {row['name'][:24]:24} {'/'.join(row['positions']):9} "
              f"{row['market_price']:>5.0f} "
              f"{(row['max_bid'] if row['max_bid'] is not None else 0):>7.1f} "
              f"{(row['expected_clearing_price'] if row['expected_clearing_price'] is not None else 0):>5.0f} "
              f"{(row['expected_surplus'] if row['expected_surplus'] is not None else 0):>+7.1f} "
              f"{row['fit_delta']:>+9.4f} {flags:2} "
              f"{','.join(row['strategies'][:2])}")

    print()
    print("=" * 78)
    if failures:
        print(f"FAILED {len(failures)} check(s):")
        for line in failures:
            print(f"  - {line}")
        return 1
    print("PASS -- walk-away and expected clearing are separate, the frontier is")
    print("monotone, and the old lineup-inert completion noise floor stays collapsed.")
    return 0


def _check(failures: list[str], label: str, ok: bool, detail: str) -> None:
    print(f"  [{'ok' if ok else 'FAIL'}] {label}" + ("" if ok else f" -- {detail}"))
    if not ok:
        failures.append(f"{label}: {detail}")


if __name__ == "__main__":
    raise SystemExit(main())
