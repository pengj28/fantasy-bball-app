"""The live board: every draft-dependent number for one team, in one pass.

This is the assembly point for phases 1-5 and the thing phase 6's snapshot endpoint will
serialise. It exists so there is exactly ONE place the pieces are wired together: an
earlier build split them across endpoints and ended up running the punt ensemble
twice and the pool pipeline three times per refresh.

WHAT IS EXPENSIVE AND WHAT IS NOT. Fit delta and the punt ensemble are single vectorised
passes over the whole undrafted pool, so they are computed for every row. The
willingness-to-pay frontier builds ~9 objective-greedy completions and evaluates the
whole candidate grid in one batch, but remains the expensive half. It is therefore run
only over the ROSTERABLE tier (VOR > 0, 142 of 428 at the live 20x7), which is also the
board's default
view. Rows below replacement report `max_bid = None`, which is honest -- their walk-away
price was not computed.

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

#: A blended value this close to zero is "no signal" as far as the display is concerned.
#: Both of these are presentation thresholds on a diagnostic that nothing prices off, so
#: they are not model constants and deliberately do not live in `constants.py`.
BUILDS_DISAGREE_VALUE = 1e-3

#: ...unless the builds disagree by more than this, in which case the mean is cancelling
#: rather than reporting. Phase 10's audit found OG Anunoby at -0.00004 against a
#: cross-build SD of 0.053, which is 50x this threshold.
BUILDS_DISAGREE_SPREAD = 1e-2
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
    expected_clearing = opponents.expected_clearing(team)
    curves = willingness_to_pay(
        board, state, team, bid_candidates,
        excluded=punts, blend=blend, projection=projection,
    )
    bids = max_bids(curves)
    expected_surplus = bids - expected_clearing

    max_bid = np.full(len(candidates), np.nan)
    clearing = np.full(len(candidates), np.nan)
    surplus = np.full(len(candidates), np.nan)
    max_bid[bid_rows] = bids
    clearing[bid_rows] = expected_clearing
    # A zero crossing means "no signal", not an intrinsic value of zero. Subtracting a
    # clearing estimate from it would manufacture a negative-surplus claim the model did
    # not make, so those rows stay blank just like walk-away does in the UI.
    surplus[bid_rows] = np.where(bids > 0, expected_surplus, np.nan)

    # -- flags ------------------------------------------------------------------
    cutoff = star_threshold(fit)
    starred = stars(fit, cutoff)
    green = np.zeros(len(candidates), dtype=bool)
    green[bid_rows] = bargains(bids, expected_clearing)
    chips = strategy_chips(
        ensemble.normalized, [s.strategy.name for s in ensemble.standings]
    )

    # -- S6: why a zero is a zero -------------------------------------------------
    # Three causes render identically as 0.00 and mean completely different things. The
    # number cannot distinguish them, so the row carries the reason alongside it.
    sensitivity = ensemble.strategy_sensitivity()
    marginals = ensemble.marginals
    notes: list[str | None] = []
    for position in range(len(candidates)):
        value = float(ensemble.blended[position])
        if marginals is not None and marginals.already_there[position]:
            notes.append("already_there")
        elif marginals is not None and not marginals.displaces[position]:
            notes.append("no_lineup_gain")
        elif abs(value) < BUILDS_DISAGREE_VALUE and (
            sensitivity[position] > BUILDS_DISAGREE_SPREAD
        ):
            notes.append("builds_disagree")
        else:
            notes.append(None)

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
            expected_clearing_price=(
                None if np.isnan(clearing[position]) else float(clearing[position])
            ),
            expected_surplus=(
                None if np.isnan(surplus[position]) else float(surplus[position])
            ),
            star=bool(starred[position]),
            bargain=bool(green[position]),
            strategies=list(chips[position]),
            strategy_sensitivity=float(sensitivity[position]),
            value_note=notes[position],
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
