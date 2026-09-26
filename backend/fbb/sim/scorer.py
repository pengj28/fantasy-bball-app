"""Scoring a finished draft: who would actually win matchups.

Two scorers live in this package and they answer the same question differently on
purpose. This is the PARAMETRIC one -- it is the engine's own weekly variance model,
grading the engine's own homework. Section 13.3 is blunt about the limit: "a shared
miscalibration between optimizer and evaluator is invisible". So this scorer is here to
be cheap, to be exact, and to be CHECKED AGAINST `resample.py`, never to be believed on
its own. Two scorers agreeing in sign and magnitude is the finding; either alone is not.

TWO DELIBERATE DEPARTURES FROM THE ENGINE'S OBJECTIVE, both in the direction of scoring
the league rather than scoring the model:

  * NO TOP-TEAM WEIGHTING. The engine maximises a softmax-weighted win rate against the
    strongest projected opponents, because a season's payout goes to finishing high.
    The scorer averages over all fifteen opponents flat. Weighting here would score the
    engine on its own objective, which is precisely the circularity the second scorer
    exists to break -- and a weighted scorer would reward a roster built to beat the top
    of the league even if it lost to everyone else.
  * NO IMPUTATION, because there is nothing left to impute. Every roster is nine real
    players by the time this runs.

WHAT IS SHARED WITH THE ENGINE, AND HAS TO BE. The contributing lineup comes from
`top_contributors(..., settings.contributors)` -- the engine's own rule, applied to every
team in the league so the comparison stays symmetric. This sharing is why the harness CANNOT
adjudicate the lineup rule itself: moving `contributors` moves the scorer for both arms.
Phase 12's S3 settled it against the real NBA calendar instead, and set
`contributors = roster_spots`, which makes this call the identity. Positional legality is
not scored at all; `legal_lineups` reports it as a diagnostic instead, because the moment
a scorer starts rewarding coverage it stops measuring what it says it measures.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import numpy as np

from ..league.positions import coverage
from ..league.state import DraftState
from ..model.imputation import top_contributors
from ..model.marginal import live_contributions
from ..model.winprob import (
    category_moments, category_win_probability, poisson_binomial_tail, negated_mask,
)
from ..settings import get_settings


@dataclass(frozen=True)
class LeagueScores:
    """Every team's average matchup win probability, plus where that ranks them."""

    #: team -> mean P(win a matchup) against the other fifteen, flat-weighted.
    win_rate: Mapping[str, float]

    #: (n_teams, n_teams) P(row beats column). The diagonal is meaningless and excluded
    #: from `win_rate`; it is kept because a team playing itself must score exactly 0.5
    #: and that is a free invariant to assert on.
    matrix: np.ndarray

    teams: tuple[str, ...]

    def rank(self, team: str) -> int:
        """1 = best. Ties broken by the win rate itself, so this is a strict order."""
        order = sorted(self.win_rate, key=lambda t: -self.win_rate[t])
        return order.index(team) + 1

    def of(self, team: str) -> float:
        return self.win_rate[team]


def lineups(board, state: DraftState) -> dict[str, tuple[int, ...]]:
    """Each team's contributing seven, as pool indices."""
    settings = get_settings()
    index_by_id = board.scored.index_by_id()
    baseline = board.scored.baseline_value

    out: dict[str, tuple[int, ...]] = {}
    for name, roster in state.teams.items():
        indices = tuple(
            index_by_id[p.person_id] for p in roster.purchases
            if p.person_id in index_by_id
        )
        out[name] = top_contributors(indices, baseline, settings.contributors)
    return out


def parametric_scores(board, state: DraftState) -> LeagueScores:
    """Score a completed draft under the engine's own weekly variance model."""
    layout = live_contributions(board)
    teams = tuple(state.teams)
    chosen = lineups(board, state)

    totals = np.stack([layout.totals(chosen[name]) for name in teams])
    mu, var = category_moments(totals, layout)

    p = category_win_probability(
        mu[:, None, :], var[:, None, :],
        mu[None, :, :], var[None, :, :],
        negated_mask(layout.categories),
    )
    matrix = poisson_binomial_tail(p)

    n = len(teams)
    off_diagonal = matrix.sum(axis=1) - np.diagonal(matrix)
    win_rate = off_diagonal / max(n - 1, 1)

    return LeagueScores(
        win_rate={name: float(win_rate[i]) for i, name in enumerate(teams)},
        matrix=matrix,
        teams=teams,
    )


def legal_lineups(board, state: DraftState) -> dict[str, bool]:
    """Diagnostic: could each team field a legal starting five out of its nine?

    NOT part of any score, and that asymmetry is worth stating plainly. The engine steers
    toward coverage -- imputation's `slot_guidance` and the punt end-state fills both
    respect position rules -- while the bots only ever pay an 8% premium for an open
    slot. If the engine spends real value covering positions that nothing in the scoring
    rewards, that is a cost it pays in this harness and not in the user's actual league,
    and it belongs in the phase 9 notes rather than silently inside a number.
    """
    index_by_id = board.scored.index_by_id()
    out: dict[str, bool] = {}
    for name, roster in state.teams.items():
        held = [
            board.pool.players[index_by_id[p.person_id]].positions
            for p in roster.purchases
            if p.person_id in index_by_id
        ]
        out[name] = coverage(held).legal
    return out


def roster_names(board, state: DraftState, team: str) -> tuple[str, ...]:
    """Readable roster, for the per-draft log."""
    by_id = board.pool.by_id()
    return tuple(
        by_id[p.person_id].name
        for p in state.team(team).purchases if p.person_id in by_id
    )


def category_profile(
    board, state: DraftState, team: str
) -> Mapping[str, float]:
    """The team's weekly total per category, for diagnosing WHAT a bad draft got wrong.

    Section 12's lead is a bimodal rank distribution -- "occasionally drafts a genuinely
    bad roster" -- and the first question about any such roster is which categories it
    abandoned. Raw weekly totals answer that without going through a win probability.
    """
    layout = live_contributions(board)
    totals = layout.totals(lineups(board, state)[team])
    mu, _ = category_moments(totals, layout)
    return {c: float(mu[i]) for i, c in enumerate(layout.categories)}
