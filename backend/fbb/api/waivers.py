"""The Waiver Wire: every undrafted player, priced in win probability rather than dollars.

THE DRAFT BOARD ANSWERS A QUESTION THIS PAGE DOES NOT ASK. Mid-auction the question is
"what should I pay", so the board is built around market price, walk-away price and
expected surplus. Once the draft is concluded none of those mean anything -- there is no
auction, the budget is spent, and a free agent costs a roster spot rather than money. So
this page drops the dollar columns entirely and reports the only currency left: what
adding this player would do to your chance of winning a week.

WHAT "ADDING HIM" MEANS, AND WHY IT IS NOT "ADDING HIM TO NOTHING". The counterfactual is
the same one `imputation.py` argues for at length, and it is the reason these numbers are
small rather than flattering. Your roster is already projected full -- real players plus a
stand-in in any slot an IR move opened -- so picking someone up means he joins and the
weakest body in your lineup drops out. His value is what he adds OVER THE PLAYER HE
DISPLACES, which post-draft is either your own worst starter or the best free agent the
slot would otherwise have got. Measured against an empty slot every waiver pickup looks
like a windfall, which is landmine 2 from `imputation.py` restated on a different page.

TWO SUMMARY NUMBERS, AND THEY ARE THE SAME PAIR THE LEAGUE BOARD SHOWS.

  * `win_delta` -- the change in the plain mean over your opponents. "How many more weeks
    out of a hundred do I win with him?", which is what a human means by win percentage.
  * `objective_delta` -- the same change under `opponent_weights`. This is the quantity
    the engine actually maximises (section 4.2: beat the TOP teams, not the average one),
    so it is the one to trust when the two disagree, and they disagree exactly when a
    player helps you farm the weak teams.

Both come out of ONE Phi grid, so showing both costs nothing over showing either.

PER-CATEGORY DELTAS ARE THE REAL "FIT", and they fall out of the same grid for free.
A single number cannot say WHY a pickup helps; nine of them can, and post-draft "who
patches my blocks without wrecking my turnovers" is the actual decision. These are changes
in P(win the category) against the average opponent, so they are in the same unit as the
League board's category cells and read the same way.

A NOTE ON ZEROES, inherited from `marginal.py` because the causes are inherited too.
`already_there` means the projection ALREADY assumed you pick this player up -- he is the
stand-in filling your open slot, so buying him changes nothing about the projected lineup
and his delta is legitimately 0. `no_lineup_gain` means he would not crack your lineup at
all. They render identically and mean opposite things.

DISPLAY ONLY, like `matchups.py`, `strengths.py` and `trades.py`, and enforced the same
structural way: this module lives in `api/` and nothing in `pricing/` or `model/` may
import it. SIGNING a player from the page writes nothing here: it is an ordinary
`POST /api/purchase` at $0, which `validate_purchase` accepts only once the draft is
concluded and only into an open active spot.
"""
from __future__ import annotations

import numpy as np

from ..league.state import DraftState
from ..model.imputation import Projection, opponent_weights, project_rosters
from ..model.marginal import live_contributions, undrafted_candidates
from ..model.winprob import (
    category_moments, category_win_probability, matchup_win_probability, negated_mask,
)
from ..settings import CATEGORY_LABELS, get_settings


def waiver_payload(
    board,
    state: DraftState,
    *,
    team: str | None = None,
    limit: int | None = None,
    projection: Projection | None = None,
) -> dict:
    """Every undrafted player, scored against ONE team's projected roster.

    `team` matters here in a way it does not on the League board: this is explicitly a
    "what would he do for ME" page, and the same free agent is worth different amounts to
    two different rosters. That is the whole point of the page.
    """
    settings = get_settings()
    me = team or settings.my_team
    roster = state.team(me)              # raises on an unknown team, naming it

    projection = projection or project_rosters(board, state)
    layout = live_contributions(board)
    candidates = undrafted_candidates(board, state)
    if limit is not None:
        candidates = candidates[:limit]

    scored = _score(board, projection, me, candidates, layout)
    players = board.pool.players
    static = {row["person_id"]: row for row in board.rows()}
    mine = projection.teams[me]
    roster_ids = set(mine.roster)

    rows = []
    for position, index in enumerate(candidates):
        player = players[index]
        base = static.get(player.person_id, {})
        rows.append({
            "person_id": player.person_id,
            "name": player.name,
            "team": player.team,
            "positions": list(player.positions),
            "gp": player.gp,
            # Pool rank by baseline value -- the "how good is he in the abstract" column,
            # kept so a row that is valuable to everyone is distinguishable from one that
            # is valuable only to this roster.
            "rank": base.get("rank"),
            "baseline_value": base.get("baseline_value"),
            "stats": base.get("stats", {}),
            "win_delta": float(scored["win"][position]),
            "objective_delta": float(scored["objective"][position]),
            "categories": [float(v) for v in scored["categories"][position]],
            "displaces": bool(scored["displaces"][position]),
            "value_note": (
                "already_there" if index in roster_ids
                else None if scored["displaces"][position] else "no_lineup_gain"
            ),
        })

    rows.sort(key=lambda r: -r["win_delta"])
    return {
        "team": me,
        "locked": settings.draft_locked,
        # Open ACTIVE spots, from the roster rather than the projection. It is what gates
        # the page's Add button, and it must be the same number `validate_purchase` checks
        # or the button offers a signing the backend then refuses. IR slots do not count:
        # a free agent cannot be signed straight onto IR.
        "open_slots": roster.unfilled,
        "available": len(candidates),
        # What the deltas are measured AGAINST, so the page can say so rather than
        # leaving the reader to assume it is zero.
        "base": {
            "win": float(scored["base_win"]),
            "objective": float(scored["base_objective"]),
            "real": len(mine.real),
            "imputed": len(mine.standins),
            "lineup": [players[i].name for i in mine.lineup],
        },
        "categories": [
            {
                "category": category,
                "label": CATEGORY_LABELS.get(category, category.upper()),
                "lower_is_better": bool(negated_mask(layout.categories)[c]),
            }
            for c, category in enumerate(layout.categories)
        ],
        "rows": rows,
    }


def _score(board, projection: Projection, team: str, candidates, layout) -> dict:
    """One Phi grid, four answers.

    Deliberately a near-copy of `marginal_values`' vectorised core rather than a call to
    it: that function returns the top-weighted objective only, and this page needs the
    plain mean and the per-category means off the SAME grid. Recomputing them by calling
    it twice would double the cost and, worse, let the two numbers drift apart if the
    displacement rule ever changed in one place and not the other.

    Row 0 is the unchanged base, carried through as a zero delta so it travels the
    identical code path as every candidate -- `marginal.py` documents why that matters
    down to the ULP, and the same argument applies here.
    """
    opponents = projection.opponents_of(team)
    n = len(candidates)
    # TWO DIFFERENT WIDTHS, and conflating them is a shape error waiting to happen.
    # A team TOTAL is wider than the category count -- `Contributions` carries makes and
    # attempts separately for every percentage category, so nine scored categories are
    # twenty-six columns of totals. Deltas live in total-space; the Phi grid that comes
    # out the far end lives in category-space.
    width = layout.values.shape[1]
    if not opponents or not candidates:
        return {
            "win": np.zeros(n), "objective": np.zeros(n),
            "categories": np.zeros((n, len(layout.categories))),
            "displaces": np.zeros(n, dtype=bool),
            "base_win": 0.5, "base_objective": 0.5,
        }

    me = projection.teams[team]
    baseline = board.scored.baseline_value
    weights = opponent_weights(np.array([o.strength for o in opponents]))
    negated = negated_mask(layout.categories)

    base_totals = layout.totals(me.lineup)
    opponent_totals = np.stack([layout.totals(o.lineup) for o in opponents])
    mu_b, var_b = category_moments(opponent_totals, layout)

    candidate_idx = np.asarray(candidates, dtype=int)
    # WITH AN OPEN SLOT, THE SIGNING REPLACES THE STAND-IN, not your weakest starter.
    # Signing somebody into an open spot drops nobody -- he takes the place of the free
    # agent the projection had already assumed you would get. Taking the min over the
    # whole lineup instead was wrong whenever a real starter ranked below the stand-in:
    # it scored "sign him AND drop your worst player AND still get the stand-in", which
    # is two moves. On the live league it put +6.6% on a signing that actually added
    # +0.9%. With no open slot, nobody is a stand-in and a pickup means a drop, so the
    # weakest starter is the right comparison again.
    pool = me.standins or me.lineup
    weakest = min(pool, key=lambda i: (baseline[i], i)) if pool else None
    if weakest is None:
        displaces = np.ones(n, dtype=bool)
        delta = layout.values[candidate_idx]
    else:
        displaces = baseline[candidate_idx] > baseline[weakest]
        delta = np.where(
            displaces[:, None],
            layout.values[candidate_idx] - layout.values[weakest],
            0.0,
        )
    already = np.isin(candidate_idx, np.asarray(me.roster, dtype=int))
    delta = np.where(already[:, None], 0.0, delta)

    stacked = np.concatenate([np.zeros((1, delta.shape[1])), delta], axis=0)
    mu_c, var_c = category_moments(base_totals[None, :] + stacked, layout)

    # (1 + candidates, opponents, categories) in one call.
    p = category_win_probability(
        mu_c[:, None, :], var_c[:, None, :], mu_b[None, :, :], var_b[None, :, :], negated
    )
    matchup = matchup_win_probability(p)              # (1 + candidates, opponents)

    win = matchup.mean(axis=1)
    objective = matchup @ weights
    per_category = p.mean(axis=1)                     # (1 + candidates, categories)

    return {
        "win": win[1:] - win[0],
        "objective": objective[1:] - objective[0],
        "categories": per_category[1:] - per_category[0],
        "displaces": displaces,
        "base_win": win[0],
        "base_objective": objective[0],
    }
