"""What kind of market does each opponent room make? Section 22 item 4, instrumented.

THE QUESTION THIS ANSWERS. Section 18 reports the engine beating its control by +0.0879
and then lists, as a limitation, that "the bots are a market, not adversaries". That
limitation has never had a number attached to it. `profiles.py` adds rooms of
differentiated opponents; this script asks what those rooms DO before any harness run
spends an hour finding out what the engine scores against them.

The point is to separate two things that a harness delta cannot:

  * HOW HARD the room is -- does it price players correctly, or does it leave a spread
    on the table that any correct valuation would collect?
  * WHAT KIND of wrong it is -- a room that overpays for stars and a room that overpays
    for the middle are both "wrong", and they reward completely different engines.

WHAT IT MEASURES, all from all-bot auctions with no engine seat, so these are properties
of the market alone:

  clearing / market      the 1.41x figure section 18 quotes, by tier. Above 1.0 means the
                         room pays more than the model says a player is worth. This is
                         the spread an engine that knows the true price gets to collect,
                         and it is reported by tier because WHERE the mispricing sits
                         decides which engine collects it.
  top-heaviness          share of all money spent on the top 10% of the pool by value.
  gini                   concentration of spend across seats. A room where one archetype
                         hoards and another starves is a different market from a room
                         where everyone ends level, even at the same average price.
  unspent                dollars left on the table at the end, per seat. A room that
                         cannot spend its budget is a room with cheap players in it.
  legal five             how often a completed bot roster can actually field a lineup.
                         Not scored anywhere, and it is how section 20.12 shows up here.

HOW TO READ IT. The row that matters most is `clearing / market` on the top tier. If a
room's number is near 1.0 the room is paying the model's own prices, and an engine whose
edge survives there is not living off star mispricing. If it is 1.4 the room is handing
out a 40% discount everywhere else, and beating it proves much less than it looks.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.sim.scorer import legal_lineups
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import get_settings, settings_path
from backend.fbb.sim.auction import run_auction
from backend.fbb.sim.profiles import ROOMS, room_profiles

#: Pool-rank boundaries, as fractions, for the tier breakdown of clearing prices.
TIERS = ((0.00, 0.05, "top 5%"), (0.05, 0.20, "next 15%"),
         (0.20, 0.50, "middle"), (0.50, 1.01, "tail"))


def gini(values: np.ndarray) -> float:
    """Concentration of spend across seats. 0 = everyone spent the same, 1 = one seat."""
    v = np.sort(np.asarray(values, dtype=float))
    n = len(v)
    if n == 0 or v.sum() <= 0:
        return 0.0
    return float((2.0 * np.arange(1, n + 1) - n - 1).dot(v) / (n * v.sum()))


def measure(board, room: str, seeds: list[int]) -> dict:
    """Run all-bot auctions and describe the market they make."""
    n = len(board.pool.players)
    rank = np.empty(n, dtype=float)
    rank[board.order] = np.arange(n, dtype=float)
    frac = rank / max(1, n - 1)

    ratios: dict[str, list[float]] = defaultdict(list)
    top_share, ginis, unspent, legal, sold = [], [], [], [], []
    by_profile: dict[str, list[float]] = defaultdict(list)

    settings = get_settings()
    teams = tuple(settings.team_names)
    profiles = room_profiles(room, teams)

    for seed in seeds:
        result = run_auction(board, seed=seed, room=room)
        state = result.state
        sold.append(len(result.lots))

        paid = np.zeros(n)
        index_by_id = board.scored.index_by_id()
        for lot in result.lots:
            index = index_by_id[lot.person_id]
            paid[index] += lot.price
            if lot.market > 0:
                for lo, hi, name in TIERS:
                    if lo <= frac[index] < hi:
                        ratios[name].append(lot.price / lot.market)
                        break

        total = paid.sum()
        top_share.append(paid[frac < 0.10].sum() / total if total else 0.0)
        spend = np.array([state.team(t).spent for t in teams], dtype=float)
        ginis.append(gini(spend))
        unspent.append(float(settings.budget * len(teams) - spend.sum()))
        legality = legal_lineups(board, state)
        legal.append(float(np.mean([legality[t] for t in teams])))
        for team, profile in zip(teams, profiles):
            by_profile[profile].append(float(state.team(team).spent))

    return {
        "room": room,
        "ratios": {name: float(np.median(ratios[name])) if ratios[name] else float("nan")
                   for _, _, name in TIERS},
        "top_share": float(np.mean(top_share)),
        "gini": float(np.mean(ginis)),
        "unspent": float(np.mean(unspent)),
        "legal": float(np.mean(legal)),
        "sold": float(np.mean(sold)),
        "by_profile": {k: float(np.mean(v)) for k, v in by_profile.items()},
    }


def engine_deltas(directory: Path, rooms: list[str], seeds: int | None) -> dict:
    """Each room's harness delta, read from `summary_room_<name>.json` if it is there.

    Restricting to a common seed prefix is what makes rooms comparable to each other:
    a trial is a pure function of its seed, so the first `seeds` trials of a 200-trial
    run are exactly the run that a 100-trial one would have produced. Without it a room
    measured at N=200 would be compared to one at N=100 on a different set of drafts.
    """
    out: dict[str, dict] = {}
    for room in rooms:
        path = directory / f"summary_room_{room}.json"
        if not path.exists():
            # The default room's run predates this script and is labelled by its change,
            # not by its room. Accept it under its own name so the baseline is in-table.
            path = directory / "summary_menu7_7spot.json"
            if room != "price_takers" or not path.exists():
                continue
        payload = json.loads(path.read_text())
        if payload.get("room", "price_takers") != room:
            continue
        trials = payload["trials"]
        if seeds is not None:
            trials = [t for t in trials if t["seed"] < seeds]
        deltas = np.array(
            [t["engine"]["resample"] - t["control"]["resample"] for t in trials
             if "resample" in t["engine"]], dtype=float,
        )
        if deltas.size < 2:
            continue
        sem = float(deltas.std(ddof=1) / np.sqrt(deltas.size))
        half = float(stats.t.ppf(0.975, deltas.size - 1)) * sem
        ranks = np.array(
            [t["engine_rank"]["resample"] for t in trials
             if "resample" in t["engine_rank"]], dtype=float)
        out[room] = {
            "n": int(deltas.size),
            "delta": float(deltas.mean()),
            "lo": float(deltas.mean() - half),
            "hi": float(deltas.mean() + half),
            "won": float((deltas > 0).mean()),
            "rank": float(ranks.mean()) if ranks.size else float("nan"),
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rooms", nargs="*", default=None,
                    help=f"which rooms to measure (default all: {sorted(ROOMS)})")
    ap.add_argument("--seeds", type=int, default=8,
                    help="all-bot auctions per room")
    ap.add_argument("--deltas", type=Path, default=None, metavar="DIR",
                    help="also read summary_room_<name>.json from DIR and print the "
                         "engine's harness delta beside each market")
    ap.add_argument("--delta-seeds", type=int, default=None, metavar="N",
                    help="restrict harness deltas to seeds < N, so rooms measured at "
                         "different trial counts are compared on the same drafts")
    args = ap.parse_args()

    settings = get_settings()
    board = static_board()
    rooms = args.rooms or list(ROOMS)
    seeds = list(range(args.seeds))

    print(f"\nWHAT KIND OF MARKET IS EACH ROOM -- {len(seeds)} all-bot auctions each")
    print(f"league: {settings.teams} teams, ${settings.budget}, "
          f"{settings.roster_spots} spots, {len(settings.categories)} categories, "
          f"{len(board.pool.players)} in pool, config {settings_path()}")

    rows = [measure(board, room, seeds) for room in rooms]

    print("\nclearing price / market price, by pool tier (median over every lot sold)")
    print("  above 1.00 = the room pays more than the model says the player is worth\n")
    header = f"  {'room':<18}" + "".join(f"{name:>11}" for _, _, name in TIERS)
    print(header)
    for r in rows:
        # A tier with no sales prints as a dash, not as nan. At seven spots only 112 of
        # 428 players are bought, so the bottom half of the pool never clears at all --
        # that is the pool being deeper than the league, not a missing measurement.
        print(f"  {r['room']:<18}" + "".join(
            f"{'--' if np.isnan(r['ratios'][name]) else format(r['ratios'][name], '.2f'):>11}"
            for _, _, name in TIERS))

    print("\nmarket shape")
    print(f"  {'room':<18}{'top-10% $':>11}{'gini':>8}{'unspent':>9}"
          f"{'legal 5':>9}{'lots':>7}")
    for r in rows:
        print(f"  {r['room']:<18}{r['top_share']:>10.1%}{r['gini']:>8.3f}"
              f"{r['unspent']:>9.0f}{r['legal']:>9.0%}{r['sold']:>7.0f}")

    if args.deltas is not None:
        found = engine_deltas(args.deltas, rooms, args.delta_seeds)
        print("\nWHAT THE ENGINE SCORES IN EACH MARKET -- paired, resample scorer")
        print("  delta is engine minus the control seat WITHIN that room, so it already "
              "nets out\n  how hard the room is for everybody. What is left is what the "
              "pricing model adds.\n")
        print(f"  {'room':<18}{'N':>5}{'delta':>9}{'95% CI':>20}{'won':>7}"
              f"{'rank':>7}{'top-5% clr':>12}")
        for r in rows:
            d = found.get(r["room"])
            clr = r["ratios"]["top 5%"]
            if d is None:
                print(f"  {r['room']:<18}{'--':>5}{'not measured':>9}")
                continue
            interval = "[{:+.4f}, {:+.4f}]".format(d["lo"], d["hi"])
            print(f"  {r['room']:<18}{d['n']:>5}{d['delta']:>+9.4f}{interval:>20}"
                  f"{d['won']:>7.0%}{d['rank']:>7.1f}{clr:>12.2f}")

    mixed = [r for r in rows if len(set(room_profiles(r["room"], settings.team_names))) > 1]
    if mixed:
        print("\nspend by archetype, in rooms that hold more than one")
        for r in mixed:
            parts = "  ".join(f"{k} ${v:.0f}" for k, v in sorted(r["by_profile"].items()))
            print(f"  {r['room']:<18}{parts}")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
