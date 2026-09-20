"""Turn one modelled term off, so the harness can measure what it is worth.

Phase 12's S4 added the schedule-composition variance term on the percentage
categories. Its own falsification did not pass -- beta moved 0.003 the WRONG way -- and
S5 owns the question that a calibration statistic cannot settle: does the term help or
hurt the thing that actually matters, which is how often the seat wins.

TURNED OFF BY ZEROING, NOT BY REVERTING, for exactly the reason `check_pct_variance.py`
gives: the pre-S4 model is the post-S4 model with the three schedule accumulators set to
zero, because `category_moments` reads them out of the totals and adds a quadratic form
in them. One code path, one roster set, one difference. Reverting the commit would also
re-introduce everything else that moved since.

PROCESS-WIDE AND DELIBERATELY BLUNT. `live_contributions` is the single source of the
layout for the engine's valuation (`marginal`, `punt`, `imputation`) AND for the
parametric scorer, and every caller reaches it through one function object that looks
`_cached_contributions` up in `imputation`'s globals at call time. Replacing that one
name therefore turns the term off everywhere at once, which is what the A/B wants: an
engine that never knew about the term, graded by a scorer that never knew about it
either.

WHICH SCORER IS COMPARABLE ACROSS THE ARMS. The resample scorer draws real player-weeks
and shares no variance model, so it is untouched by this and its delta means the same
thing in both arms. The PARAMETRIC delta does not: zeroing the term changes the
parametric scorer too, so `delta_parametric` in the ablation arm is measured with a
different ruler. Read the resample number for the A/B; the parametric one only within
its own arm.
"""
from __future__ import annotations

from dataclasses import replace

import numpy as np

from ..model import imputation
from ..model.winprob import Contributions


def zero_schedule_term(board) -> Contributions:
    """Zero S4's three accumulators and pin the result process-wide. Not reversible."""
    layout = imputation.live_contributions(board)
    n_c, n_p = layout.n_counting, layout.n_percentage
    values = np.array(layout.values, copy=True)
    values[:, 2 * n_c + 3 * n_p: 2 * n_c + 6 * n_p] = 0.0
    zeroed = replace(layout, values=values)

    imputation._cached_contributions = lambda _board, _pinned=zeroed: _pinned
    return zeroed
