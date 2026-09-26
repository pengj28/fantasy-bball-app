"""Small numerical helpers shared by the model layer.

`safe_zscore` exists because of a real bug, not out of caution.

At the start of a draft every team is the same fully-imputed roster, so every projected
team statistic is BITWISE IDENTICAL across every team in the league. The spread is
therefore zero and
every z-score should be zero. But `values.std(axis=0)` on a 2-D array does not return
exactly zero on identical data -- NumPy reduces along a strided axis with a different
(blocked) accumulation than the contiguous 1-D path, and the internal mean is not bitwise
exact, leaving residuals around 1e-14:

    mu.std(axis=0)      -> [0, 1.1e-16, 1.4e-14, 0, 1.4e-14, ...]
    mu[:, j].std()      -> 0.0        # same column, same data

A `spread > 0` guard passes on that dust, the division turns 1e-14 residuals into
z-scores of +/-1, and those flow straight into the punt viability score with weight 0.15.
The failure is invisible -- plausible-looking numbers, wrong for a structural reason --
and it appears at exactly the state every draft starts from.

The fix is to ask whether the spread is meaningful RELATIVE TO THE SCALE of the data
rather than whether it is greater than zero.
"""
from __future__ import annotations

import numpy as np

#: Spread below this fraction of the data's magnitude counts as no spread at all.
#: Well above float dust (~1e-16 relative) and far below any real signal.
SPREAD_RTOL = 1e-9


def safe_zscore(values: np.ndarray, axis: int | None = None) -> np.ndarray:
    """Z-score, returning exactly zero where the data has no meaningful spread."""
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return values.copy()

    mean = values.mean(axis=axis, keepdims=True)
    spread = values.std(axis=axis, keepdims=True)
    scale = np.maximum(np.abs(mean), np.abs(values).max(axis=axis, keepdims=True))

    meaningful = spread > SPREAD_RTOL * scale
    return np.where(meaningful, (values - mean) / np.where(meaningful, spread, 1.0), 0.0)


def softmax(scores: np.ndarray, axis: int = -1) -> np.ndarray:
    """Softmax, shifted by the max for numerical stability."""
    scores = np.asarray(scores, dtype=float)
    if scores.size == 0:
        return scores.copy()
    shifted = scores - scores.max(axis=axis, keepdims=True)
    exp = np.exp(shifted)
    return exp / exp.sum(axis=axis, keepdims=True)
