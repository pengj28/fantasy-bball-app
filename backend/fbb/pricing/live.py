"""The live board: every draft-dependent number for one team, in one pass.

This is the assembly point for phases 1-5 and the thing phase 6's snapshot endpoint will
serialise. It exists so there is exactly ONE place the pieces are wired together: an
earlier build split them across endpoints and ended up running the 9-strategy ensemble
twice and the pool pipeline three times per refresh.

WHAT IS EXPENSIVE AND WHAT IS NOT. Fit delta and the punt ensemble are single vectorised
passes over the whole undrafted pool, so they are computed for every row. The
willingness-to-pay curve is not: it re-imputes your roster once per (candidate, price)
and costs ~9 imputations per player. It is therefore run only over the ROSTERABLE tier
(VOR > 0, ~145 of ~430), which is also the board's default view. Rows below replacement
report `max_bid = None`, which is honest -- their walk-away price is the minimum bid by
definition of being priced at the floor, and pretending to have run a lookahead on them
would be a lie about where the number came from.

TWO PRICES, TWO RATES. Every dollar figure on the board is at the LIVE rate. The frozen
pre-draft rate stays behind imputation, where using the live one would be circular. Both
are returned, because their ratio is the inflation ticker.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from ..league.state import DraftState
from ..model.imputation import Projection, project_rosters
from ..model.marginal import neutral_marginals, undrafted_candidates
from ..model.punt import PuntEnsemble, punt_ensemble
from ..settings import get_settings
from .bids import OpponentBids, opponent_bids
from .highlight import bargains, stars, star_threshold, strategy_chips
from .market import ExchangeRate, live_rate
from .wtp import WtpCurves, max_bids, willingness_to_pay


@dataclass(frozen=True)
class LiveBoard:
    """Everything the draft helper shows, for one team, at one draft state."""

    #: Display rows, best first by baseline value. Undrafted players only.
    rows: tuple[dict, ...]

    team: str
    ensemble: PuntEnsemble
    opponents: OpponentBids
    curves: WtpCurves

    #: The projected rosters everything above was computed against. Exposed so the API
    #: layer can build the category-strengths panel without a second imputation pass --
    #: section 9.2 is explicit that an earlier split ran the pool pipeline three times
    #: per refresh.
    projection: Projection

    #: Section 7.2's pair. `inflation` is the ticker: +0.14 means the room has been
    #: thrifty and the talent left is running 14% expensive.
    rate: ExchangeRate
    frozen_rate: ExchangeRate
    inflation: float

    #: The fit-delta cutoff used for the stars in `rows`. Display-side and relative to
    #: what is on screen: a frontend that filters rows further should recompute it over
    #: its own visible set with `highlight.star_threshold`.
    star_cutoff: float

    def leader(self) -> str:
        return self.ensemble.leader().strategy.name


def live_board(
    board,
    state: DraftState,
    *,
    team: str | None = None,
    locked: Sequence[str] = (),
) -> LiveBoard:
    """Price the board for `team` at `state`."""
    team = team or get_settings().my_team
    projection = project_rosters(board, state)
    candidates = undrafted_candidates(board, state)

    rate = live_rate(board, state)
    price = np.asarray(rate.price(board.replacement.vor), dtype=float)

    ensemble = punt_ensemble(
        board, state, team, candidates, locked=locked, projection=projection
    )
    blend = np.array([s.weight * s.normalization for s in ensemble.standings])
    punts = [s.strategy.punts for s in ensemble.standings]
    fit = blended_fit_delta(board, candidates, ensemble)

    # -- the expensive half, over the rosterable tier only ----------------------
    bid_rows = np.array(
        [i for i, c in enumerate(candidates) if board.replacement.vor[c] > 0], dtype=int
    )
    bid_candidates = tuple(candidates[i] for i in bid_rows)
    bid_prices = price[np.asarray(bid_candidates, dtype=int)]

    opponents = opponent_bids(
        board, state, bid_candidates, bid_prices, projection=projection,
    )
    ceilings = opponents.ceiling(team)
    curves = willingness_to_pay(
        board, state, team, bid_candidates,
        excluded=punts, blend=blend, projection=projection,
    )
    bids = max_bids(curves, ceilings)

    max_bid = np.full(len(candidates), np.nan)
    ceiling = np.full(len(candidates), np.nan)
    max_bid[bid_rows] = bids
    ceiling[bid_rows] = ceilings

    # -- flags ------------------------------------------------------------------
    cutoff = star_threshold(fit)
    starred = stars(fit, cutoff)
    green = np.zeros(len(candidates), dtype=bool)
    green[bid_rows] = bargains(bids, bid_prices)
    chips = strategy_chips(
        ensemble.normalized, [s.strategy.name for s in ensemble.standings]
    )

    static = {row["person_id"]: row for row in board.rows()}
    rows = []
    for position, index in enumerate(candidates):
        player = board.scored.players[index]
        row = dict(static[player.person_id])
        row.update(
            rank=position + 1,
            market_price=float(price[index]),
            frozen_price=float(board.market_price[index]),
            personal_value=float(ensemble.blended[position]),
            fit_delta=float(fit[position]),
            max_bid=None if np.isnan(max_bid[position]) else float(max_bid[position]),
            opponent_ceiling=(
                None if np.isnan(ceiling[position]) else float(ceiling[position])
            ),
            star=bool(starred[position]),
            bargain=bool(green[position]),
            strategies=list(chips[position]),
        )
        rows.append(row)

    return LiveBoard(
        rows=tuple(rows),
        team=team,
        ensemble=ensemble,
        opponents=opponents,
        curves=curves,
        projection=projection,
        rate=rate,
        frozen_rate=board.frozen_rate,
        inflation=rate.inflation_vs(board.frozen_rate),
        star_cutoff=cutoff,
    )


def blended_fit_delta(
    board, candidates: Sequence[int], ensemble: PuntEnsemble
) -> np.ndarray:
    """live personal value - neutral-state baseline value, in the ensemble's mixture.

    Both sides go through the SAME strategy weights and the same slope normalisation, so
    the subtraction is between two numbers on one scale. Using the live blend against a
    Balanced-only neutral would make fit delta partly a readout of which build is
    currently leading -- it would move when your strategy standings moved, with no pick
    having been made.

    Keeping the weights identical on both sides also preserves the phase 3 checkpoint:
    at pick 0 live and neutral marginals are the same array, so this is exactly 0 for
    every candidate under any weights at all.
    """
    weights = np.array([s.weight for s in ensemble.standings])
    normalization = np.array([s.normalization for s in ensemble.standings])
    neutral = neutral_marginals(
        board, candidates, excluded=[s.strategy.punts for s in ensemble.standings]
    )
    return ensemble.blended - weights @ (neutral.values * normalization[:, None])
