"""The League Board: every team against every other, with nothing collapsed.

This is the post-draft view. `strengths.py` answers "how do I look?" in eleven bars and
pays for that readability with a synthetic average opponent; this module answers "who is
actually good?" and has no reason to approximate, because a 16x16 grid IS the readable
form of all-pairs. So the two will disagree slightly and they are both right: averaging
fifteen opponents BEFORE the threshold objective is not the same as averaging fifteen
win probabilities after it, and the objective is sharply non-linear by design (section
4.2). The grid is the honest one. The bars are the legible one.

TWO SUMMARY NUMBERS PER TEAM, AND THEY ARE NOT THE SAME QUESTION.

  * `vs_field` -- the plain mean over the other fifteen. "What fraction of weeks does
    this roster win?", which is what a human means by "who is best".
  * `top_weighted` -- the same fifteen numbers under `opponent_weights`. This is the
    objective the pricing layer maximises verbatim (section 4.2: beat the TOP teams, not
    the average one), and `test_matchups.py` pins it against `objective_for` to floating
    point. If those two ever diverge, the board is lying about what the engine wants.

An average-opponent win rate can be inflated by farming the weak teams, which is why the
engine does not optimise it -- but it is still the number that answers the question the
tab is for, so both are shown rather than one being chosen.

THE DIAGONAL IS NOT A READING. A team against itself comes out at exactly 0.5 -- eleven
categories at exactly even money, then P(>=6 of 11 fair coins) = 0.5 -- which is an
artefact of the construction and not a fact about the team. It is emitted as `null` so
the UI cannot paint it as a genuine coin flip, the same discipline the collapsed
walk-away price gets on the draft board.

NO PUNT MASKS HERE. Conceding categories is a VALUATION device -- it decides what to pay
for a player whose profile only helps a build that gives up turnovers. A real weekly
matchup has no such option: every category is contested and the loser of one loses it.
Applying an exclusion mask here would be scoring a game nobody plays.

MOST OF THIS GRID IS PROJECTION UNTIL THE DRAFT IS OVER. Every team is filled to nine by
imputation (see `imputation.py` for why the alternative is degenerate), so mid-draft this
is a forecast of where the league lands, not a table of what exists. Each row therefore
carries its own real/imputed split and the payload carries the league-wide count, so the
reader can see how much of the picture they are being shown is real.

DISPLAY ONLY, like `strengths.py`, and enforced the same structural way: this module
lives in `api/` and nothing in `pricing/` or `model/` may import it.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..model.imputation import Projection, opponent_weights
from ..model.marginal import live_contributions
from ..model.winprob import category_moments, matchup_grid, negated_mask
from ..settings import CATEGORY_LABELS, get_settings


@dataclass(frozen=True)
class LeagueBoard:
    """All-pairs matchup probabilities and the per-team summaries drawn from them."""

    teams: tuple[str, ...]
    categories: tuple[str, ...]

    #: (n, n) P(row team takes >=6 categories off column team). Diagonal is 0.5 by
    #: construction and means nothing; callers must not render it.
    matchup: np.ndarray

    #: (n, n, n_categories) P(row team wins this category off column team).
    category: np.ndarray

    #: (n,) mean of each row over the OTHER teams. Expected weekly win rate.
    vs_field: np.ndarray

    #: (n,) the same row under top-team weighting -- pricing's actual objective.
    top_weighted: np.ndarray

    #: (n, n_categories) mean per-category win probability over the other teams.
    category_vs_field: np.ndarray

    #: (n_categories,) True where lower is better.
    negated: np.ndarray


def league_board(board, projection: Projection, *, layout=None) -> LeagueBoard:
    """Score every ordered pair of projected lineups.

    One vectorised pass, the same shape the marginal layer uses: stack the sixteen
    lineup totals into `(n, width)`, split into per-category mean and variance, then
    broadcast rows against columns to get every `(A, B, category)` win probability in a
    single `Phi` call and every matchup in one 11-step DP over the whole grid. Sixteen
    teams is 256 matchups and the whole thing is smaller than one candidate batch on the
    draft board -- the vectorisation is for consistency with the layer it must agree
    with, not for speed.

    `layout` overrides the per-player weekly contributions; the full-strength view
    passes one with every player at 82 games (`full_strength.py`).
    """
    layout = layout if layout is not None else live_contributions(board)
    names = tuple(projection.teams)
    n = len(names)

    totals = np.stack([layout.totals(projection.teams[name].lineup) for name in names])
    mu, cov = category_moments(totals, layout)
    negated = negated_mask(layout.categories)

    # (n, 1, ...) against (1, n, ...): row A, column B, the whole league in one batch.
    grid = matchup_grid(mu[:, None], cov[:, None], mu[None], cov[None], negated)
    category = grid.category
    matchup = grid.matchup()

    off_diagonal = ~np.eye(n, dtype=bool)
    vs_field = np.zeros(n)
    top_weighted = np.zeros(n)
    category_vs_field = np.zeros((n, category.shape[-1]))

    strengths = np.array([projection.teams[name].strength for name in names])
    for i in range(n):
        others = off_diagonal[i]
        if not others.any():          # a one-team league has no matchups at all
            vs_field[i] = top_weighted[i] = 0.5
            category_vs_field[i] = 0.5
            continue
        row = matchup[i, others]
        vs_field[i] = row.mean()
        # The same weights `objective_for` uses, over the same opponents in the same
        # order -- which is what makes this column reproduce pricing's objective exactly
        # rather than approximately.
        top_weighted[i] = float((row * opponent_weights(strengths[others])).sum())
        category_vs_field[i] = category[i, others].mean(axis=0)

    return LeagueBoard(
        teams=names,
        categories=layout.categories,
        matchup=matchup,
        category=category,
        vs_field=vs_field,
        top_weighted=top_weighted,
        category_vs_field=category_vs_field,
        negated=negated,
    )


def league_board_payload(
    board,
    projection: Projection,
    *,
    team: str | None = None,
    scored: LeagueBoard | None = None,
) -> dict:
    """JSON-ready league board. Plain floats, no numpy -- see `snapshot.py`.

    `scored` is an escape hatch for the trade analyser, which needs the grid itself to
    diff two of them and would otherwise pay for the same computation twice.
    """
    settings = get_settings()
    me = team or settings.my_team
    scored = scored if scored is not None else league_board(board, projection)
    players = board.pool.players
    n = len(scored.teams)

    order = sorted(range(n), key=lambda i: (-scored.vs_field[i], scored.teams[i]))
    rank_of = {index: rank for rank, index in enumerate(order, start=1)}

    rows = []
    for i, name in enumerate(scored.teams):
        projected = projection.teams[name]
        standins = set(projected.standins)
        rows.append({
            "name": name,
            "is_me": name == me,
            "rank": rank_of[i],
            "vs_field": float(scored.vs_field[i]),
            "top_weighted": float(scored.top_weighted[i]),
            # How much of this row is a forecast rather than a fact.
            "real": len(projected.real),
            "imputed": len(projected.standins),
            "categories": [float(p) for p in scored.category_vs_field[i]],
            # The top N of the roster. The rest sit, so a 9th man's stat line is not
            # part of any number on this page and the panel should not imply it is.
            "lineup": [
                {
                    "name": players[index].name,
                    "imputed": index in standins,
                }
                for index in projected.lineup
            ],
        })

    return {
        "teams": rows,
        # Row beats column. `null` on the diagonal: see this module's docstring.
        "grid": [
            [None if i == j else float(value) for j, value in enumerate(row)]
            for i, row in enumerate(scored.matchup)
        ],
        "categories": [
            {
                "category": category,
                "label": CATEGORY_LABELS.get(category, category.upper()),
                "lower_is_better": bool(scored.negated[c]),
            }
            for c, category in enumerate(scored.categories)
        ],
        "projection": {
            "real": sum(row["real"] for row in rows),
            "imputed": sum(row["imputed"] for row in rows),
            "complete": all(row["imputed"] == 0 for row in rows),
        },
    }
