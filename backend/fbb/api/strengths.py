"""The category-strengths panel: eleven bars, and one deliberate inconsistency.

Section 9.4 breaks the marginal-value layer's rules here ON PURPOSE, and the reason is
readability rather than modelling. An actual-picks-only roster makes the panel useless
early: one drafted star against a full 9-man opponent reads ~0% in every counting
category and ~100% in turnovers -- because fewer players commit fewer turnovers, which
looks exactly like a sign bug and is not one. Filling both sides by imputation starts
every bar near 50% and lets each real pick pull its categories off the coin flip, which
is the thing a human actually wants to see mid-draft.

The opponent here is ONE synthetic team: the top-weighted average of the fifteen
projected opponent lineups. That is a simplification the pricing layer would never
accept -- averaging opponents before the win probability is not the same as averaging
win probabilities after, and the threshold objective is sharply non-linear -- but eleven
bars against fifteen opponents is not a readable panel.

DISPLAY ONLY. Nothing in this module may be fed back into pricing, and nothing in
pricing imports it. Keeping it in `api/` rather than `model/` is the structural
enforcement of that: the layer that is allowed to be loose about the maths sits above
the layer that is not.
"""
from __future__ import annotations

import numpy as np

from ..model.imputation import Projection, opponent_weights
from ..model.marginal import live_contributions
from ..model.winprob import category_moments, category_win_probability, negated_mask
from ..settings import CATEGORY_LABELS


def category_strengths(board, projection: Projection, team: str) -> list[dict]:
    """One bar per active category: P(win it) against the synthetic average opponent.

    Percentage categories come back as rates (`.583`) and counting categories as weekly
    totals, which is what the numbers mean -- a week's worth of production, not a
    per-game rate, because that is the unit the matchup is settled in.
    """
    layout = live_contributions(board)
    opponents = projection.opponents_of(team)
    if not opponents:
        return []

    mine = layout.totals(projection.teams[team].lineup)
    theirs = np.stack([layout.totals(o.lineup) for o in opponents])

    # One synthetic opponent, weighted the same way the objective weights them, so the
    # panel at least agrees with pricing about WHICH teams matter even though it
    # collapses them.
    weights = opponent_weights(np.array([o.strength for o in opponents]))
    synthetic = weights @ theirs

    # Averaging the opponents' TOTALS averages their covariances too, so the synthetic
    # opponent carries a typical opponent's variance -- which is what the bars need.
    mu_a, cov_a = category_moments(mine, layout)
    mu_b, cov_b = category_moments(synthetic, layout)
    negated = negated_mask(layout.categories)
    p = category_win_probability(mu_a, cov_a, mu_b, cov_b, negated)

    return [
        {
            "category": category,
            "label": CATEGORY_LABELS.get(category, category.upper()),
            "probability": float(p[i]),
            "mine": float(mu_a[i]),
            "opponent": float(mu_b[i]),
            # Lower is better for turnovers, and a bar that does not say so reads
            # backwards at a glance.
            "lower_is_better": bool(negated[i]),
        }
        for i, category in enumerate(layout.categories)
    ]
