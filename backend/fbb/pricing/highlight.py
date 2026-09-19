"""Two signals, never blended -- and the thresholds that keep them honest.

    fit delta (star)     = live personal value - neutral-state baseline value
    expected surplus (green) = your walk-away - expected clearing price

They answer different questions and a player can be either, both or neither. Fit delta
says "your build has made this player worth more to you than their raw ranking"; expected
surplus says "the room may let you get them for less than they are worth to you". The
strongest signal on the board is a row that is both, and collapsing them into one number
destroys exactly that information.

BOTH ARGUMENTS OF FIT DELTA MUST BE MODEL-B WIN-UNITS. Subtracting the G-score-based
`baseline_value` from a Model-B marginal is a category error -- different model,
different units -- and it produces a number that looks plausible and means nothing.

EVERY THRESHOLD HERE IS DISPLAY-SIDE AND DELIBERATE:

  * The star cutoff is a PERCENTILE of the positive fit deltas among VISIBLE rows, not a
    fixed number. Fit delta is a signed float whose scale moves through the draft, so
    "high" is inherently relative to what is on the board in front of you right now.
  * Expected surplus must cover one legal auction increment. This threshold is derived
    from the league's minimum bid at call time, not tuned against one board snapshot.
  * A per-strategy chip must clear Balanced by a margin, so float noise cannot produce
    one.
"""
from __future__ import annotations

from typing import Sequence

import numpy as np

from ..constants import FIT_DELTA_STAR_PERCENTILE, STRATEGY_FIT_THRESHOLD
from ..settings import get_settings


def star_threshold(
    fit_delta: np.ndarray, percentile: float = FIT_DELTA_STAR_PERCENTILE
) -> float:
    """The cutoff for a star: a percentile of the POSITIVE fit deltas on screen.

    Negatives are excluded before the percentile is taken, not clipped to zero. A board
    where most rows are negative -- normal once a build is committed -- would otherwise
    put the 90th percentile down among the near-zeros and star half the screen.

    Returns infinity when nothing is positive, so no row is starred. That is the correct
    answer for "no player fits your build better than their raw ranking", and it is a
    real state rather than an error.
    """
    values = np.asarray(fit_delta, dtype=float)
    positive = values[values > 0]
    if positive.size == 0:
        return float("inf")
    return float(np.quantile(positive, percentile))


def stars(fit_delta: np.ndarray, threshold: float | None = None) -> np.ndarray:
    """(n,) bool. A star needs a positive fit delta AND to clear the cutoff."""
    values = np.asarray(fit_delta, dtype=float)
    if threshold is None:
        threshold = star_threshold(values)
    return (values > 0) & (values >= threshold)


def bargains(
    walk_away: np.ndarray,
    expected_clearing: np.ndarray,
    minimum: float | None = None,
) -> np.ndarray:
    """(n,) bool. Expected surplus covers at least one auction increment."""
    if minimum is None:
        minimum = float(get_settings().min_bid)
    return (np.asarray(walk_away, dtype=float)
            - np.asarray(expected_clearing, dtype=float)) >= minimum


def strategy_chips(
    normalized: np.ndarray,
    names: Sequence[str],
    balanced_index: int = 0,
    threshold: float = STRATEGY_FIT_THRESHOLD,
) -> list[tuple[str, ...]]:
    """Per-player: which builds value this player materially above Balanced.

    `normalized` is the ensemble's (n_strategies, n_candidates) SLOPE-NORMALISED
    marginals. Raw marginals would rank a punt build below Balanced almost everywhere
    for the structural reason phase 4 exists (a conceded category flattens the tail), so
    the chips would be a readout of the scale bug rather than of player fit.

    Balanced itself never gets a chip -- it is the comparison, so it would always clear
    itself by exactly zero.
    """
    values = np.asarray(normalized, dtype=float)
    if values.size == 0:
        return [() for _ in range(values.shape[1] if values.ndim == 2 else 0)]

    margin = values - values[balanced_index]
    return [
        tuple(
            names[s] for s in range(values.shape[0])
            if s != balanced_index and margin[s, c] >= threshold
        )
        for c in range(values.shape[1])
    ]
