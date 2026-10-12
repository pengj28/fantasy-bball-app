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
stand-in in any slot an IR move opened -- so picking someone up means somebody leaves. His
value is what he adds OVER THE PLAYER HE DISPLACES: with an open slot, the free agent the
slot would otherwise have got; with a full roster, the player you drop, who is NAMED on
the page (suggested, or chosen) so every row is one concrete swap rather than a swap for
an unstated "weakest body". Measured against an empty slot every waiver pickup looks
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

from ..league.state import DraftError, DraftState
from ..model.imputation import (
    Projection, opponent_weights, project_rosters, top_contributors,
)
from ..model.marginal import live_contributions, undrafted_candidates
from ..model.winprob import category_moments, matchup_grid, negated_mask
from ..settings import CATEGORY_LABELS, get_settings


def waiver_payload(
    board,
    state: DraftState,
    *,
    team: str | None = None,
    limit: int | None = None,
    projection: Projection | None = None,
    drop: int | None = None,
) -> dict:
    """Every undrafted player, scored against ONE team's projected roster.

    `team` matters here in a way it does not on the League board: this is explicitly a
    "what would he do for ME" page, and the same free agent is worth different amounts to
    two different rosters. That is the whole point of the page.

    A FULL ROSTER SCORES EVERY ROW AS A SWAP FOR ONE NAMED PLAYER. Signing anybody onto a
    full roster means dropping somebody, so each row is "drop `drop`, sign him" -- the
    exact move the Pickup Analyzer would record. `drop` is a person id; left out, the page
    suggests one (see `_suggest_drop`). An open slot drops nobody, so `drop` is refused
    there rather than silently ignored.
    """
    settings = get_settings()
    me = team or settings.my_team
    roster = state.team(me)              # raises on an unknown team, naming it

    projection = projection or project_rosters(board, state)
    layout = live_contributions(board)
    candidates = undrafted_candidates(board, state)
    if limit is not None:
        candidates = candidates[:limit]

    players = board.pool.players
    static = {row["person_id"]: row for row in board.rows()}
    mine = projection.teams[me]
    roster_ids = set(mine.roster)

    swapping = roster.unfilled == 0 and not mine.standins and bool(mine.real)
    if drop is not None and not swapping:
        raise DraftError(
            f"{me} has an open roster spot, so signing a free agent drops nobody"
        )

    drops: list[dict] = []
    if swapping:
        # Every rostered player is a possible drop; each gets its own full scoring, and
        # the suggestion is read off them. Seven Phi grids instead of one is still a few
        # milliseconds -- the grid is vectorised over the candidates, not looped.
        by_drop = {
            index: _score(board, projection, me, candidates, layout, drop=index)
            for index in mine.real
        }
        suggested = _suggest_drop(board, by_drop)
        if drop is None:
            chosen = suggested
        else:
            index_by_id = board.scored.index_by_id()
            chosen = index_by_id.get(drop)
            if chosen not in by_drop:
                raise DraftError(
                    f"{_name(board, drop)} is not on {me}'s active roster, "
                    f"so they cannot be the drop"
                )
        scored = by_drop[chosen]
        drops = sorted(
            (_drop_option(board, index, by_drop[index], candidates) for index in by_drop),
            key=lambda d: -d["best_objective"],
        )
    else:
        scored = _score(board, projection, me, candidates, layout)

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
            "value_note": _value_note(scored, position, index in roster_ids, swapping),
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
        # The player every row is swapped for, on a full roster; None with an open slot.
        # `drops` is every alternative with the best swap it allows, which is both the
        # page's drop picker and the reason the suggestion was suggested.
        "drop": (
            {
                "person_id": players[chosen].person_id,
                "name": players[chosen].name,
                "suggested": chosen == suggested,
            }
            if swapping else None
        ),
        "suggested_drop": players[suggested].person_id if swapping else None,
        "drops": drops,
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


def _suggest_drop(board, by_drop: dict[int, dict]) -> int:
    """The drop that makes room for the best single pickup, by the engine's objective.

    NOT "the lowest-value player". Baseline value is a fit to the whole league; who you
    can spare depends on YOUR categories -- a weak body who is your only shot-blocker is
    not the drop, and the old implicit rule (weakest by baseline) would have picked him.
    Asking "which drop allows the best swap" scores every pairing through the same grid
    the rows use, so the top row under the suggestion is, by construction, the best move
    on the wire. The objective rather than the plain mean because a team's own pickup
    does not change its opponents' weights, so here it is the clean number the engine
    maximises (the trade page is where it gets slippery, not this one).

    Ties go to the lower-baseline player, so an empty wire still suggests the obvious
    body rather than an arbitrary one.
    """
    baseline = board.scored.baseline_value
    return max(
        by_drop,
        key=lambda i: (_best(by_drop[i]["objective"]), -baseline[i], -i),
    )


def _drop_option(board, index: int, scored: dict, candidates) -> dict:
    player = board.pool.players[index]
    objective = scored["objective"]
    best = int(np.argmax(objective)) if len(objective) else None
    return {
        "person_id": player.person_id,
        "name": player.name,
        "best_objective": _best(objective),
        "best_win": float(scored["win"][best]) if best is not None else 0.0,
        "best_add": board.pool.players[candidates[best]].name if best is not None else None,
    }


def _best(values: np.ndarray) -> float:
    return float(values.max()) if len(values) else 0.0


def _value_note(scored: dict, position: int, already: bool, swapping: bool) -> str | None:
    """Why a row reads zero or worse, or None when it is a real gain.

    On a full roster the row is a forced swap, so "does not help" is the honest fold: a
    negative number there means "worse than the man you would drop", which is real
    information the old `no_lineup_gain` zero used to hide.
    """
    if already:
        return "already_there"
    if swapping:
        gains = scored["win"][position] > 0 or scored["objective"][position] > 0
        return None if gains else "not_an_upgrade"
    return None if scored["displaces"][position] else "no_lineup_gain"


def _name(board, person_id: int) -> str:
    index = board.scored.index_by_id().get(person_id)
    return board.pool.players[index].name if index is not None else f"player {person_id}"


def _score(
    board, projection: Projection, team: str, candidates, layout, *, drop: int | None = None,
) -> dict:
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
    mu_b, cov_b = category_moments(opponent_totals, layout)

    candidate_idx = np.asarray(candidates, dtype=int)
    if drop is not None:
        delta, displaces = _swap_delta(board, me, drop, candidate_idx, layout, base_totals)
        return _grid(delta, displaces, base_totals, mu_b, cov_b, weights, negated, layout)
    # WITH AN OPEN SLOT, THE SIGNING REPLACES THE STAND-IN, not your weakest starter.
    # Signing somebody into an open spot drops nobody -- he takes the place of the free
    # agent the projection had already assumed you would get. Taking the min over the
    # whole lineup instead was wrong whenever a real starter ranked below the stand-in:
    # it scored "sign him AND drop your worst player AND still get the stand-in", which
    # is two moves. On the live league it put +6.6% on a signing that actually added
    # +0.9%. A full roster never reaches this line: `waiver_payload` scores it as an
    # explicit swap for a named drop instead (`drop=` above). What is left is the
    # open-slot case, and the no-stand-in fallback for a roster with nobody to swap.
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
    return _grid(delta, displaces, base_totals, mu_b, cov_b, weights, negated, layout)


def _swap_delta(board, me, drop: int, candidate_idx: np.ndarray, layout, base_totals):
    """Total-space change from "drop `drop`, sign the candidate", for every candidate.

    Rebuilt from the roster rather than written as `values[c] - values[drop]`, because
    that shortcut is only right when every rostered player contributes. With
    `contributors < roster_spots` a dropped BENCH player changes nothing, and a dropped
    starter is replaced by the best bench man, whom the candidate then has to outrank.
    So: the lineup without `drop` is `kept`; if `kept` is short a contributor the
    candidate walks in, otherwise he displaces `kept`'s weakest only if he outranks him
    -- the same (-baseline, index) order `top_contributors` uses, so this reproduces the
    projected lineup of the post-swap roster exactly.
    """
    baseline = board.scored.baseline_value
    rest = [i for i in me.roster if i != drop]
    kept = top_contributors(rest, baseline, get_settings().contributors)
    shift = layout.totals(kept) - base_totals
    if len(kept) < get_settings().contributors:
        displaces = np.ones(len(candidate_idx), dtype=bool)
        incoming = layout.values[candidate_idx]
    else:
        weakest = kept[-1]
        displaces = (baseline[candidate_idx] > baseline[weakest]) | (
            (baseline[candidate_idx] == baseline[weakest]) & (candidate_idx < weakest)
        )
        incoming = np.where(
            displaces[:, None],
            layout.values[candidate_idx] - layout.values[weakest],
            0.0,
        )
    return shift[None, :] + incoming, displaces


def _grid(delta, displaces, base_totals, mu_b, cov_b, weights, negated, layout) -> dict:
    """Score the base (row 0) and every candidate's total-space delta in one batch."""
    stacked = np.concatenate([np.zeros((1, delta.shape[1])), delta], axis=0)
    mu_c, cov_c = category_moments(base_totals[None, :] + stacked, layout)

    # (1 + candidates, opponents) in one batch.
    grid = matchup_grid(mu_c[:, None], cov_c[:, None], mu_b[None], cov_b[None], negated)
    matchup = grid.matchup()                          # (1 + candidates, opponents)

    win = matchup.mean(axis=1)
    objective = matchup @ weights
    per_category = grid.category.mean(axis=1)         # (1 + candidates, categories)

    return {
        "win": win[1:] - win[0],
        "objective": objective[1:] - objective[0],
        "categories": per_category[1:] - per_category[0],
        "displaces": displaces,
        "base_win": win[0],
        "base_objective": objective[0],
    }
