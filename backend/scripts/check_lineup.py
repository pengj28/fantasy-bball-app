"""How much production does the 7-slot daily cap actually cost? Phase 12's S3 gate.

THE QUESTION. `settings.contributors = 7` reads "7 active daily slots of a 9-man roster"
as "the bottom 2 of your roster sit all week and contribute nothing". Those are not the
same rule. The real one is daily: every day, up to 7 of your players who have a game can
be started, and the cap only bites on days when MORE THAN SEVEN of your nine play. Phase
11 measured the engine's reading discarding 16.2% of roster value. This script measures
what the real rule discards.

THE HARNESS CANNOT ANSWER THIS. `sim/scorer.py` calls `top_contributors(...,
settings.contributors)` -- the independent scorer shares the lineup rule with the engine,
on purpose and with a docstring saying so. Moving `contributors` moves the scoring rule
for BOTH arms and measures nothing at all. Section 13.3's shared-miscalibration trap is
live for exactly this assumption, so the adjudicating evidence has to come from outside
the model: the real 2026-27 NBA calendar.

WHY A REAL CALENDAR AND NOT A BINOMIAL. The back-of-envelope is 9 players each with
P(game today) = 3.28/7 = 0.469, which puts E[overflow] near 0.3% of player-games. That
assumes every player's game days are independent and uniformly spread, and BOTH are
false. The league schedules heavy nights and dark nights, and two players on the same NBA
team have identical, perfectly correlated schedules. Both effects push overflow UP, and
neither is estimable from a constant. The open question the plan states is whether the
true figure is nearer 1% or nearer 10%, and only the slate can say.

WHAT IT REPORTS, AND WHY THREE NUMBERS AND NOT ONE.

  daily-cap loss       the real rule: games that could not be started because more than
                       7 of the roster played that day. This is the only number that
                       describes the league.
  value-weighted loss  the same days, but counting what you actually bench. You sit your
                       WORST available player, never an average one, so the value lost is
                       strictly below the game share -- and value is what the model cares
                       about.
  current-rule loss    what `contributors = 7` discards today: the bottom two players of
                       every roster, entirely, every week. The gap between this and the
                       first number is the size of the modelling error.

SAMPLING. Rosters are drawn from the tier that actually gets rostered -- the top
`teams * roster_spots` by baseline value -- rather than from all 428, because a roster of
deep-bench players has a different team distribution and a different injury profile, and
would answer a question nobody is asking. `--pool all` runs the wider draw for comparison.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.fbb.pricing.board import static_board  # noqa: E402
from backend.fbb.settings import get_settings  # noqa: E402
from backend.fbb.sim.schedule import (  # noqa: E402
    DEFAULT_SEASON, ScheduleUnavailable, load_schedule,
)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--season", default=DEFAULT_SEASON)
    ap.add_argument("--rosters", type=int, default=4000, help="rosters to sample")
    ap.add_argument("--seed", type=int, default=12)
    ap.add_argument("--pool", choices=("rosterable", "all"), default="rosterable")
    ap.add_argument("--healthy", action="store_true",
                    help="ignore gp/82 and let every player play every scheduled game. "
                         "The pure schedule-clustering upper bound, independent of this "
                         "season's injury forecast")
    ap.add_argument("--verbose", action="store_true",
                    help="print the per-day overflow distribution")
    args = ap.parse_args()

    settings = get_settings()
    board = static_board()
    try:
        schedule = load_schedule(args.season)
    except ScheduleUnavailable as exc:
        print(exc)
        return 1

    players = board.scored.players
    rosterable = settings.teams * settings.roster_spots
    candidates = (board.order[:rosterable] if args.pool == "rosterable"
                  else np.arange(len(players)))

    rows = schedule.team_rows([players[i].team for i in candidates])
    plays = schedule.plays[rows].astype(bool)          # (n_candidates, n_days)
    avail = board.scored.availability[candidates]      # gp/82, the model's own number
    if args.healthy:
        avail = np.ones_like(avail)

    # TWO value arrays, because ordering and units are different questions.
    #
    # `produce` orders the bench decision: on a day a player is active their durability
    # has already been realised, so what separates two available players is their
    # per-playing-week production. That is `aggregate`, before the gp/82 discount.
    #
    # `worth` carries the units, and it has to be VOR rather than `aggregate` for a
    # reason that is easy to miss: a G-score aggregate is centred on a reference pool,
    # so 66 of the 144 rosterable players carry a NEGATIVE one and a "share of total"
    # built from it divides by a number with no meaning. VOR has a real zero -- it is
    # what the pricing layer buys with -- so a share of it is a share of something.
    # Divided back out by availability to make it the same per-playing-week quantity,
    # and clipped, since a player below replacement costs you nothing to sit.
    produce = board.scored.aggregate[candidates]
    worth = np.clip(board.replacement.vor[candidates], 0.0, None)
    worth = np.divide(worth, avail, out=np.zeros_like(worth), where=avail > 0)

    n_days = plays.shape[1]
    rng = np.random.default_rng(args.seed)
    cap = settings.contributors
    size = settings.roster_spots

    scheduled = played = overflow = 0.0
    value_played = value_lost = 0.0
    current_rule_lost = current_rule_total = 0.0
    overflow_hist = np.zeros(size + 1)
    active_hist = np.zeros(size + 1)

    for _ in range(args.rosters):
        who = rng.choice(len(candidates), size=size, replace=False)
        on = plays[who]                                       # (size, n_days)
        # Availability is independent per scheduled game: the model's own assumption,
        # and the only one consistent with `games_played_moments`.
        healthy = rng.random((size, n_days)) < avail[who][:, None]
        active = on & healthy                                 # (size, n_days)

        per_day = active.sum(axis=0)
        over = np.maximum(0, per_day - cap)

        scheduled += float(on.sum())
        played += float(per_day.sum())
        overflow += float(over.sum())
        np.add.at(overflow_hist, np.minimum(over, size), 1.0)
        np.add.at(active_hist, np.minimum(per_day, size), 1.0)

        # Value-weighted: on an overflow day you bench the weakest ACTIVE players.
        w = worth[who]
        if over.any():
            order = np.argsort(-produce[who])                 # best producer first
            ranked = active[order]                            # (size, n_days)
            # Rank of each active player within that day, best = 0.
            rank = np.cumsum(ranked, axis=0) - 1
            benched = ranked & (rank >= cap)
            value_lost += float((benched * w[order][:, None]).sum())
        value_played += float((active * w[:, None]).sum())

        # The current rule, priced the same way: the bottom `size - cap` by
        # baseline_value sit every day of the season, whoever else happens to play.
        base = board.scored.baseline_value[candidates][who]
        sitting = np.argsort(-base)[cap:]
        current_rule_lost += float((active[sitting] * w[sitting][:, None]).sum())
        current_rule_total += float((active * w[:, None]).sum())

    weeks = n_days / 7.0
    print(f"{args.season} schedule: {len(schedule.tricodes)} teams, {n_days} game days, "
          f"{schedule.games_per_team.mean():.0f} games per team")
    if schedule.placeholder_games:
        print(f"  ({schedule.placeholder_games} TBD NBA Cup slots not yet scheduled, "
              f"so ~{schedule.games_per_team.mean():.0f} of 82 -- uniform across teams, "
              f"so clustering is unaffected)")
    print(f"pool: {args.pool} ({len(candidates)} players), "
          f"{args.rosters} random {size}-man rosters, cap {cap} per day\n")

    print(f"  mean games scheduled per roster-week : "
          f"{scheduled / args.rosters / weeks:7.3f}")
    print(f"  mean games PLAYED per roster-week    : "
          f"{played / args.rosters / weeks:7.3f}  (after gp/82 availability)")
    print()
    print(f"  DAILY-CAP LOSS      : {overflow / played:7.3%} of player-games")
    print(f"  value-weighted loss : {value_lost / value_played:7.3%} "
          f"(you bench your worst, not an average player)")
    print(f"  current rule loss   : {current_rule_lost / current_rule_total:7.3%} "
          f"(contributors = {cap}: bottom {size - cap} sit all season)")
    print()

    days_with_overflow = overflow_hist[1:].sum() / overflow_hist.sum()
    print(f"  days the cap binds at all : {days_with_overflow:7.3%} of roster-days")
    if args.verbose:
        print("\n  active players on a day:")
        for k, count in enumerate(active_hist):
            if count:
                print(f"    {k}: {count / active_hist.sum():7.3%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
