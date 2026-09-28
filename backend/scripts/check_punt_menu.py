#!/usr/bin/env python3
"""How much is punting worth under the CURRENT category set? Phase 13's gate.

    .venv/bin/python backend/scripts/check_punt_menu.py
    .venv/bin/python backend/scripts/check_punt_menu.py --rotations 8 --weeks 4000

THE QUESTION, and why it has to be re-asked rather than remembered. A punt build is a
subset of the categories you contest, so its value depends on how many there are. Phase
10 measured that directly: the best single punt moved from +0.010 (spread 0.137) at nine
categories to +0.072 (spread 0.278) at eleven, roughly SEVEN TIMES stronger, because two
conceded of eleven is a far weaker commitment than two of nine. The league then went back
to nine on 2026-09-22, which makes every eleven-category punt number stale in the same way
and for the same reason.

`model/punt.py`'s menu is a named tuning knob, and this is the instrument behind it.

THE METHOD: ONE PUNT SEAT IN AN OTHERWISE BALANCED ROOM, per build, per draft position.
Every seat in the league snake-drafts the real pool; all but one rank players by the
ordinary balanced value and one ranks by the build under test -- summed G-score over the categories
that build contests, times availability. Every seat obeys the league's position maximums,
so rosters are DISJOINT and the comparison carries a real opportunity cost: a build that
wants the same players as everyone else cannot have them. The finished league is scored by
`sim/resample.py`, which draws real joint weekly outcomes from donor game logs instead of
trusting the engine's own variance model, so a build cannot score well merely by being
what the engine already believes. The reported number is the punt seat's win rate minus
the mean of the balanced seats IN THE SAME LEAGUE, which differences out the draft
and the pool.

THE ISOLATION IS THE POINT, and a first cut of this script got it wrong in a way worth
recording. Seating every build at once and comparing them to each other answers "which
build wins a room full of punters", which is not the question the menu asks. It also
flatters punting enormously -- in a room where every other seat has conceded something,
contesting everything wins nothing decisively, and Balanced finished LAST at +0.000 while
a single punt read +0.145. Against a balanced room the same build is worth a fraction of
that. A menu tuned on the first number would commit the seat to a build on the strength of
an opponent model nobody is playing.

WHAT IS DELIBERATELY NOT MEASURED HERE: price. Every seat drafts by value and none of
them pays, so this answers "what is this build's stat profile worth" and not "can you
afford it". Those separated on purpose -- phase 12's S2 exists because valuation and
expected clearing were tangled, and re-tangling them in the instrument that sets the menu
would hide exactly the effect being measured. The harness is where budgets are tested.

DRAFT POSITION IS ROTATED, not fixed. First pick in a snake is worth real value, so each
build is measured at several seats and averaged; with one rotation the table mostly ranks
draft slots. `--rotations` is the knob and the default is FOUR, evenly spaced through the
snake -- seats 0, 4, 8 and 12 in a sixteen-team league, and `teams // rotations` apart at
any size. PASS `--rotations <teams>` to sample every seat exactly once. (An earlier version of this
paragraph claimed the default was the number of builds. It never was; the code has always
read `args.rotations or 4`, and the claim is corrected here rather than quietly deleted
because a menu was curated against it.)

SD IS NOT A STANDARD ERROR, and the difference decides menu entries. `sd` is the spread
ACROSS DRAFT POSITIONS: how much this build's value depends on where you sit. `sem` is
sd/sqrt(rotations), the precision of the mean. The menu rule below is stated on sd on
purpose -- a build whose value swings with draft slot is not one to commit a seat to
sight-unseen -- but at four rotations sd is itself estimated from four numbers, so a
verdict taken there is a verdict on noise. Pass `--rotations 16` before removing anything.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.fbb.league.events import Purchase  # noqa: E402
from backend.fbb.league.positions import blocks_addition  # noqa: E402
from backend.fbb.league.state import derive  # noqa: E402
from backend.fbb.model.punt import BALANCED, Strategy, active_menu  # noqa: E402
from backend.fbb.pricing.board import static_board  # noqa: E402
from backend.fbb.settings import CATEGORY_LABELS, get_settings  # noqa: E402
from backend.fbb.sim.resample import build_donors, resample_scores  # noqa: E402


def candidate_builds(menu_only: bool) -> tuple[Strategy, ...]:
    """What to put on the table.

    By default every SINGLE punt of an active category plus whatever doubles the menu
    carries -- the menu cannot be judged against itself, so the builds it left out have
    to be measured too. `--menu-only` restricts to what is actually shipping.
    """
    settings = get_settings()
    menu = active_menu()
    if menu_only:
        return menu

    singles = {s.punts: s for s in menu if len(s.punts) == 1}
    for category in settings.categories:
        if (category,) not in singles:
            # Named off the UI's own label table, so an entry that earns its way onto
            # the menu can be copied across without renaming -- and so a relabelled
            # category cannot leave this script printing a name nothing else uses.
            label = CATEGORY_LABELS.get(category, category.upper())
            singles[(category,)] = Strategy(f"Punt {label}", (category,))
    doubles = [s for s in menu if len(s.punts) == 2]
    balanced = [s for s in menu if not s.punts]
    return tuple(balanced + [singles[k] for k in sorted(singles)] + doubles)


def build_values(board, build: Strategy) -> np.ndarray:
    """(n_players,) how much this build wants each player.

    Summed G-score over CONTESTED categories only, times availability -- the same
    linearised value `baseline_value` uses, with the conceded columns dropped. It is a
    sort key, not a valuation: the live engine's objective is a threshold probability and
    this is deliberately the cheap seed, because the question here is which players a
    build chases, not what it should pay.
    """
    scored = board.scored
    keep = [i for i, c in enumerate(scored.categories) if c not in build.punts]
    return scored.gscores[:, keep].sum(axis=1) * scored.availability


def snake_draft(board, build, punt_seat, seats):
    """One snake draft: `punt_seat` plays `build`, every other seat plays Balanced.

    Returns (team names, seat -> drafted pool indices). Draft position is a parameter
    rather than fixed because first pick in a snake is worth real value, and a build
    measured only from seat 0 is measured together with that advantage.
    """
    settings = get_settings()
    names = list(settings.team_names[:seats])
    balanced_value = build_values(board, BALANCED)
    punt_value = build_values(board, build)
    positions = [p.positions for p in board.scored.players]

    taken = np.zeros(len(board.scored.players), dtype=bool)
    rosters: dict[str, list[int]] = {n: [] for n in names}

    order = list(range(seats))
    for rnd in range(settings.roster_spots):
        for seat in (order if rnd % 2 == 0 else order[::-1]):
            name = names[seat]
            want = (punt_value if seat == punt_seat else balanced_value).copy()
            want[taken] = -np.inf
            held = [positions[i] for i in rosters[name]]
            for index in np.argsort(-want):
                if not np.isfinite(want[index]):
                    break
                # The position maximums are a REFUSAL in the live engine, so a build that
                # only looks good by hoarding five centres must not look good here either.
                if blocks_addition(held, positions[index]):
                    continue
                rosters[name].append(int(index))
                taken[index] = True
                break
    return names, rosters


def score_build(board, donors, build, seats, rotations, weeks, seed):
    """(delta, sd) for one build: punt seat minus the balanced field, averaged over seats.

    Differencing INSIDE each league is what makes this cheap and stable -- the pool, the
    draft order and the resampled weeks are common to both sides of the subtraction, so
    what is left is the build.
    """
    deltas = []
    for r in range(rotations):
        punt_seat = (r * max(seats // max(rotations, 1), 1)) % seats
        names, rosters = snake_draft(board, build, punt_seat, seats)
        purchases = []
        event = 0
        for name in names:
            for index in rosters[name]:
                event += 1
                purchases.append(Purchase(
                    event_id=event,
                    person_id=board.scored.players[index].person_id,
                    team=name,
                    # Price is not part of this measurement -- see the module docstring.
                    # A flat $1 keeps every roster inside the budget so nothing downstream
                    # rejects the state as impossible.
                    price=1,
                ))
        scores = resample_scores(
            board, derive(tuple(purchases)), donors, weeks=weeks, seed=seed + r
        )
        mine = scores.win_rate[names[punt_seat]]
        field = np.mean([scores.win_rate[n] for i, n in enumerate(names)
                         if i != punt_seat])
        deltas.append(mine - field)
    return float(np.mean(deltas)), float(np.std(deltas)), deltas


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--weeks", type=int, default=2000,
                        help="resampled weeks per scored league")
    parser.add_argument("--rotations", type=int, default=0,
                        help="draft-position rotations to average (0 = one per build)")
    parser.add_argument("--menu-only", action="store_true",
                        help="score only the shipping menu, not every single punt")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv[1:])

    settings = get_settings()
    board = static_board()
    builds = candidate_builds(args.menu_only)
    builds = tuple(b for b in builds if b.punts)  # Balanced IS the baseline, not a row
    seats = settings.teams
    rotations = args.rotations or 4

    print(f"\ncategories ({len(settings.categories)}): "
          f"{', '.join(settings.categories)}")
    print(f"matchup threshold: >= {settings.categories_to_win} of "
          f"{len(settings.categories)}")
    print(f"{len(builds)} builds x {rotations} draft positions x {args.weeks} weeks, "
          f"{seats} seats")
    print(f"shipping menu: {', '.join(s.name for s in active_menu())}\n" + "=" * 72)

    donors = build_donors(board)
    results = {}
    for build in builds:
        mean, sd, deltas = score_build(
            board, donors, build, seats, rotations, args.weeks, args.seed
        )
        # sem uses the n-1 denominator because these rotations are a SAMPLE of draft
        # positions, not the population -- at --rotations == teams in any league
        # they happen to be the population, and the difference is then a conservative
        # rounding rather than a wrong number.
        sem = (
            float(np.std(deltas, ddof=1)) / np.sqrt(len(deltas))
            if len(deltas) > 1 else float("nan")
        )
        results[build.name] = (mean, sd, sem)
        print(f"  {build.name:<14} {mean:+.4f}  (sd {sd:.4f}, sem {sem:.4f})")

    shipping = {s.name for s in active_menu()}
    print("\n" + "=" * 72)
    print(f"{'build':<16} {'vs balanced field':>18} {'sd':>8} {'sem':>8} "
          f"{'95% CI':>19}  {'>sd':>4} {'CI>0':>5}  on menu")
    for name, (mean, sd, sem) in sorted(results.items(), key=lambda kv: -kv[1][0]):
        low, high = mean - 1.96 * sem, mean + 1.96 * sem
        print(f"  {name:<14} {mean:>+18.4f} {sd:>8.4f} {sem:>8.4f} "
              f"[{low:>+7.4f},{high:>+7.4f}] {'yes' if mean > sd else 'no':>4} "
              f"{'yes' if low > 0 else 'no':>5}  "
              f"{'yes' if name in shipping else '-'}")

    best = max(m for m, _, _ in results.values())
    worst = min(m for m, _, _ in results.values())
    print("\n" + "-" * 72)
    print(f"best build   : {best:+.4f}")
    print(f"spread       : {best - worst:.4f}")
    print(
        f"\nEach row is one punt seat against {seats - 1} balanced ones, differenced\n"
        "inside its own league. Phase 10 measured the best single punt at +0.010 (nine\n"
        "categories) and +0.072 (eleven) by a different construction, so read the\n"
        "ORDERING and the magnitude CLASS rather than equality with those numbers.\n"
        "\nA build only earns a menu slot if it beats the field by more than its own sd\n"
        "(the `>sd` column). `CI>0` is the weaker, more familiar question -- whether the\n"
        "build beats the field at all -- and the two disagree for exactly the builds worth\n"
        "arguing about: robust-but-small beats fragile-but-large on the sd rule and loses\n"
        "on the CI rule. Decide which question the menu is asking before reading either."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
