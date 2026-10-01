"""Model B: what a player is actually worth to YOUR roster, right now.

    marginal(T, C) = objective( T's projected roster + C ) - objective( T's projected roster )
    objective(R)   = sum_O weight(O) * P(>=6 categories | R vs O)

Context-awareness, diminishing returns, punting and opponent-awareness are not features
bolted on here -- they all fall out of maximising a threshold objective against
top-weighted opponents. The static G-score layer is the linearised approximation of this
same quantity; Model B is that quantity computed exactly at a particular draft state.

BOTH SIDES ARE IMPUTED. Your own base is the PROJECTED roster, not actual-picks-only.
See `imputation.py` for why -- it was fixed twice and both fixes matter. The consequence
worth stating up front is that `live == baseline` at pick 0, so fit delta starts at
exactly 0 and grows only as real picks differentiate you.

WHAT "ADDING C" MEANS. The roster is already full at 9 (real picks plus stand-ins), and
only `settings.contributors` contribute. So buying C means C joins and the weakest current
contributor drops out of the lineup: C's value is what they add OVER THE STAND-IN THEY
DISPLACE, not over nothing. If C would not crack the lineup, their marginal value is
legitimately ~0.

Since phase 12's S3 set `contributors = roster_spots`, the lineup is now the whole roster
and there is no "would not crack it" case: C always displaces the weakest body. The
displacement gate that zeroed 368 of 428 candidates was a consequence of the old 7-of-9
rule, not of this reasoning.

THE ONE CHEAP TRICK. Per-`(team, candidate)` lineup stats and every Phi evaluation are
independent of which categories a strategy punts -- only the post-Phi mask and the DP
depend on that. So the punt ensemble in phase 4 is one full pass plus one cheap DP re-run
per build, not one pass per build. `marginal_values` takes a LIST of exclusion sets for exactly
this reason.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import Sequence

import numpy as np

from ..league.state import DraftState, derive
from ..settings import get_settings, settings_version
from .imputation import (
    Projection, live_contributions, opponent_weights, project_rosters,
)
from .winprob import (
    category_moments, category_win_probability, matchup_win_probability, negated_mask,
)


@dataclass(frozen=True)
class MarginalResult:
    """Marginal values for a batch of candidates under one or more strategies."""

    #: Pool indices the columns correspond to.
    candidates: tuple[int, ...]

    #: (n_strategies, n_candidates) marginal value in win-units.
    values: np.ndarray

    #: (n_strategies,) the objective at the unchanged base roster.
    base_objective: np.ndarray

    #: Which categories each strategy concedes.
    excluded: tuple[tuple[str, ...], ...]

    #: (n_candidates,) WHY a marginal is zero, which the number itself cannot say.
    #: `already_there` is "we already assumed you get him -- the projected lineup is
    #: identical either way"; `displaces` False is "he does not improve your lineup at
    #: any price". They render identically as 0.00 and mean completely different things,
    #: which is phase 12's S6. Both are diagnostics: nothing prices off them.
    already_there: np.ndarray = field(
        default_factory=lambda: np.zeros(0, dtype=bool)
    )
    displaces: np.ndarray = field(
        default_factory=lambda: np.zeros(0, dtype=bool)
    )

    def for_strategy(self, index: int = 0) -> np.ndarray:
        return self.values[index]


def undrafted_candidates(board, state: DraftState) -> tuple[int, ...]:
    """Pool indices still buyable, best first by baseline value.

    Callers should pass THIS to `marginal_values`. The de-dupe inside only zeroes
    candidates already on YOUR OWN roster, because that is the case where the question
    is genuinely meaningless -- the projected lineup is identical either way. A player
    another team already owns still has a perfectly well-defined "what would they add to
    my roster" value; it is simply not actionable, so they must be filtered out here
    rather than silently zeroed, which would hide the caller's mistake.
    """
    index_by_id = board.scored.index_by_id()
    drafted = {index_by_id[pid] for pid in state.drafted_ids if pid in index_by_id}
    order = np.argsort(-board.scored.baseline_value, kind="stable")
    return tuple(int(i) for i in order if int(i) not in drafted)


def objective_for(
    board,
    projection: Projection,
    team: str,
    *,
    excluded: Sequence[Sequence[str]] = ((),),
) -> np.ndarray:
    """(n_strategies,) top-weighted P(>=6) for one team's current projected lineup."""
    layout = live_contributions(board)
    opponents = projection.opponents_of(team)
    if not opponents:
        return np.zeros(len(excluded))

    mine = layout.totals(projection.teams[team].lineup)
    theirs = np.stack([layout.totals(o.lineup) for o in opponents])

    mu_a, var_a = category_moments(mine, layout)
    mu_b, var_b = category_moments(theirs, layout)
    p = category_win_probability(
        mu_a, var_a, mu_b, var_b, negated_mask(layout.categories)
    )

    weights = opponent_weights(np.array([o.strength for o in opponents]))
    masks = exclusion_masks(excluded, layout.categories)
    return np.array([
        float((matchup_win_probability(p, mask) * weights).sum()) for mask in masks
    ])


def marginal_values(
    board,
    state: DraftState,
    team: str,
    candidates: Sequence[int],
    *,
    excluded: Sequence[Sequence[str]] = ((),),
    projection: Projection | None = None,
) -> MarginalResult:
    """Marginal value of each candidate to `team`, under each exclusion set.

    One vectorised pass: candidate lineups are built by a subtract-and-add on the base
    totals, every `(candidate, opponent, category)` win probability goes through Phi at
    once, and the DP runs over the whole grid. The Python loop that remains is over
    STRATEGIES, which is one cheap DP re-run per build on an already-computed Phi grid.
    """
    layout = live_contributions(board)
    projection = projection or project_rosters(board, state)
    candidates = tuple(candidates)
    masks = exclusion_masks(excluded, layout.categories)

    opponents = projection.opponents_of(team)
    # An empty candidate list is NOT short-circuited: the base objective is a real
    # quantity that callers ask for on its own (phase 4 needs it per strategy), and the
    # vectorised path below handles a zero-length candidate axis without special-casing.
    # Only a league with no opponents at all is genuinely undefined.
    if not opponents:
        return MarginalResult(
            candidates=candidates,
            values=np.zeros((len(masks), len(candidates))),
            base_objective=np.zeros(len(masks)),
            excluded=tuple(tuple(e) for e in excluded),
            already_there=np.zeros(len(candidates), dtype=bool),
            displaces=np.zeros(len(candidates), dtype=bool),
        )

    me = projection.teams[team]
    baseline = board.scored.baseline_value
    weights = opponent_weights(np.array([o.strength for o in opponents]))

    base_totals = layout.totals(me.lineup)
    opponent_totals = np.stack([layout.totals(o.lineup) for o in opponents])
    mu_b, var_b = category_moments(opponent_totals, layout)
    negated = negated_mask(layout.categories)

    # -- candidate lineups ----------------------------------------------------
    # Only the weakest current contributor can be displaced, and only by a candidate who
    # out-values them. Everyone else leaves the lineup untouched, which is the correct
    # answer rather than an approximation: a player who cannot crack the lineup adds
    # nothing to a weekly total.
    weakest = min(me.lineup, key=lambda i: (baseline[i], i)) if me.lineup else None
    candidate_idx = np.asarray(candidates, dtype=int)

    if weakest is None:
        displaces = np.ones(len(candidates), dtype=bool)
        delta = layout.values[candidate_idx]
    else:
        displaces = baseline[candidate_idx] > baseline[weakest]
        delta = np.where(
            displaces[:, None],
            layout.values[candidate_idx] - layout.values[weakest],
            0.0,
        )

    # A candidate already sitting in the projected roster as a stand-in changes nothing
    # by being bought -- the projected lineup is identical either way, so their marginal
    # value is legitimately zero, not a number worth computing.
    already_there = np.isin(candidate_idx, np.asarray(me.roster, dtype=int))
    delta = np.where(already_there[:, None], 0.0, delta)

    # Row 0 is the UNCHANGED base, carried through as a zero delta so that it travels
    # the identical code path as every candidate. That is not tidiness: computing the
    # base separately meant `sum(win * weights)` for one and `win @ weights` for the
    # other, which accumulate in different orders and disagree by an ULP. A candidate
    # who displaces nobody then scored 5.6e-17 instead of 0, so "cannot crack the
    # lineup implies exactly zero" was only approximately true -- and fit delta was
    # exactly zero at pick 0 only because the same error happened to cancel on both
    # sides. Sharing the path makes both facts structural.
    stacked = np.concatenate([np.zeros((1, delta.shape[1])), delta], axis=0)
    mu_c, var_c = category_moments(base_totals[None, :] + stacked, layout)

    # (1 + candidates, opponents, categories) in one Phi call.
    p = category_win_probability(
        mu_c[:, None, :], var_c[:, None, :], mu_b[None, :, :], var_b[None, :, :], negated
    )

    values = np.empty((len(masks), len(candidates)))
    base_objective = np.empty(len(masks))
    for s, mask in enumerate(masks):
        weighted = matchup_win_probability(p, mask) @ weights   # (1 + candidates,)
        base_objective[s] = weighted[0]
        values[s] = weighted[1:] - weighted[0]
    values[:, already_there] = 0.0

    return MarginalResult(
        candidates=candidates,
        values=values,
        base_objective=base_objective,
        excluded=tuple(tuple(e) for e in excluded),
        already_there=already_there,
        displaces=displaces,
    )


def neutral_projection(board) -> Projection:
    """Every team fully imputed at full budget -- the fit-delta anchor (section 5.4).

    NOT an empty room. A team with no players nets ~0 win probability against a full
    opponent no matter who is added, which made fit delta useless (landmine 1). At this
    state every team is symmetric, so one team's row is valid for all, and it is
    draft-independent, so it caches.

    Deliberately built by running the ordinary machinery on an EMPTY DRAFT rather than by
    a special-cased path. That is what makes the phase checkpoint -- fit delta exactly 0
    at pick 0 -- true by construction instead of true by coincidence.
    """
    return _cached_neutral(board, settings_version())


@lru_cache(maxsize=4)
def _cached_neutral(board, _settings_version: int) -> Projection:
    # Never exclusive: twenty empty teams claiming the wire in turn would stop being
    # identical, and the symmetry is the whole point of this state.
    return project_rosters(board, derive(()), exclusive_standins=False)


def neutral_marginals(
    board, candidates: Sequence[int], *, excluded: Sequence[Sequence[str]] = ((),)
) -> MarginalResult:
    """Model-B value of each candidate at the neutral state. Fit delta subtracts this.

    Both sides of fit delta must be Model-B win-units. Subtracting the G-score-based
    `baseline_value` here would be meaningless -- different model, different units.
    """
    return marginal_values(
        board,
        derive(()),
        get_settings().my_team,
        candidates,
        excluded=excluded,
        projection=neutral_projection(board),
    )


def fit_delta(
    board,
    state: DraftState,
    team: str,
    candidates: Sequence[int],
    *,
    excluded: Sequence[Sequence[str]] = ((),),
) -> np.ndarray:
    """live personal value - neutral-state baseline value (section 8).

    Positive means your build has made this player worth more to you than their raw
    ranking suggests: a target. Negative means redundant, or a trap for your build.
    """
    live = marginal_values(board, state, team, candidates, excluded=excluded)
    neutral = neutral_marginals(board, candidates, excluded=excluded)
    return live.values - neutral.values


def exclusion_masks(
    excluded: Sequence[Sequence[str]], categories: Sequence[str]
) -> list[np.ndarray | None]:
    masks: list[np.ndarray | None] = []
    for group in excluded:
        if not group:
            masks.append(None)
            continue
        unknown = set(group) - set(categories)
        if unknown:
            # A typo'd category name that silently punts nothing would be invisible.
            raise ValueError(
                f"unknown category/categories to exclude: {sorted(unknown)}; "
                f"active categories are {list(categories)}"
            )
        masks.append(np.array([c in set(group) for c in categories], dtype=bool))
    return masks
