"""Generation 2: what the ROOM will pay. Additive lambda, pooled globally.

    bid(T) = max(0, market + lambda * (mv(T) - max(mv_avg, 0)))   capped by T's budget
    lambda = sum(market) / sum(positive mv_avg)      over the relevant board, ONE global

GENERATION 1 IS FORBIDDEN, and this module exists because of how it failed. Scaling the
market price by a RATIO, `market * mv_you / mv_avg`, is ill-conditioned exactly where the
board is densest: around the imputation stand-in tier, both marginals sit near zero, so
the ratio is 0/0 and a sign flip in the noise swings the bid between single digits and
full market. The app's own board once priced Steph Curry's max bid at $5 against a $45
market. The fix is not a better-conditioned ratio; it is to stop dividing by a
per-player quantity at all.

WHAT POOLING LAMBDA BUYS. lambda is a single board-wide exchange rate from win-units to
dollars, so the bid is "market, plus or minus dollars for how unusually well this player
fits this team". The semantics then come out right in all three regimes:

  * substitutable (mv ~ mv_avg): bids ~ market, no matter how small both numbers are;
  * genuine premium: adds dollars in proportion to the premium, not in proportion to
    some accident of the denominator;
  * genuinely negative own-marginal (a fragile star this team does not need): collapses
    the bid, which is the behaviour you want.

LANDMINE 5 REACHES THIS LAYER TOO. An opponent inferred to be punting free throws has
its marginals computed on a flatter `P(>=6)` tail, so they are on a systematically
smaller scale than a Balanced team's. Left raw, every punting team would look like a
passive bidder for structural reasons that have nothing to do with their roster. Each
team's marginals are therefore slope-normalised against Balanced at that team's OWN
projected roster -- the same correction phase 4 applies to the blend, applied per team.

WHAT THIS IS FOR. Opponent bids estimate an expected clearing price, not your valuation:
your own number comes from the price-aware curve in `wtp.py`. Running the expensive
lookahead for all 15 opponents would multiply the per-refresh cost ~16x; a same-order
estimate is enough to answer what the room may make you pay.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from ..league.state import DraftState
from ..model.imputation import Projection, project_rosters
from ..model.marginal import marginal_values
from ..model.punt import BALANCED, STRATEGIES, Strategy, infer_opponent_strategy, slope_normalization
from ..settings import get_settings


@dataclass(frozen=True)
class OpponentBids:
    """Every team's generation-2 bid for every candidate, plus the terms behind it."""

    #: Pool indices the columns correspond to.
    candidates: tuple[int, ...]

    #: Team names, in league order. Rows of every matrix below follow this order.
    teams: tuple[str, ...]

    #: The build each team was priced as, inferred from their real picks only.
    strategies: tuple[Strategy, ...]

    #: (n_teams, n_candidates) slope-normalised marginal value in win-units.
    marginals: np.ndarray

    #: (n_candidates,) mean marginal across all teams -- the "typical" fit.
    average_marginal: np.ndarray

    #: (n_teams, n_candidates) dollars, floored at 0 and capped by each team's own
    #: budget feasibility.
    bids: np.ndarray

    #: Dollars per win-unit. One number for the whole board (that is the whole fix).
    exchange: float

    def by_team(self) -> Mapping[str, np.ndarray]:
        return {name: self.bids[i] for i, name in enumerate(self.teams)}

    def expected_clearing(self, team: str) -> np.ndarray:
        """(n_candidates,) estimated price for `team` to beat the strongest rival.

        One minimum bid above the best any SINGLE opponent could rationally do. Not the
        second-highest and not a sum: an ascending auction ends one increment above the
        last rival still in it, so the binding constraint is the single strongest
        opponent bid, each already capped by that opponent's own feasibility.

        This used to cap the walk-away price. That mixed an acquisition-cost estimate
        into intrinsic value and mechanically turned market + $1 into the displayed
        max bid. Phase 12 keeps the estimate but displays it under its honest name.
        """
        min_bid = get_settings().min_bid
        others = [i for i, name in enumerate(self.teams) if name != team]
        if not others:
            return np.zeros(len(self.candidates))
        return self.bids[others].max(axis=0) + min_bid


def opponent_bids(
    board,
    state: DraftState,
    candidates: Sequence[int],
    market_price: np.ndarray,
    *,
    projection: Projection | None = None,
    menu: Sequence[Strategy] = STRATEGIES,
) -> OpponentBids:
    """Price every team's willingness to pay for every candidate.

    `market_price` is the LIVE price for each candidate, in candidate order -- not
    `board.market_price`, which is frozen at the pre-draft rate for imputation's sake.
    The room bids against the money that is actually left in the room.
    """
    projection = projection or project_rosters(board, state)
    candidates = tuple(candidates)
    market_price = np.asarray(market_price, dtype=float)
    teams = tuple(state.teams)

    strategies = tuple(
        infer_opponent_strategy(board, state, name, menu=menu) for name in teams
    )
    marginals = np.stack([
        _team_marginals(board, state, name, candidates, strategy, projection)
        for name, strategy in zip(teams, strategies)
    ]) if candidates else np.zeros((len(teams), 0))

    average = marginals.mean(axis=0) if len(teams) else np.zeros(len(candidates))
    premium = marginals - np.clip(average, 0.0, None)

    rate = bid_exchange_rate(market_price, average)
    raw = market_price[None, :] + rate * premium

    # Each team's own feasibility, from the same rule that governs a real purchase: a
    # team must keep a minimum bid for every OTHER unfilled slot, and a full roster
    # cannot bid at all.
    caps = np.array([float(state.team(name).max_bid) for name in teams])
    bids = np.clip(raw, 0.0, caps[:, None])

    return OpponentBids(
        candidates=candidates,
        teams=teams,
        strategies=strategies,
        marginals=marginals,
        average_marginal=average,
        bids=bids,
        exchange=rate,
    )


def bid_exchange_rate(market_price: np.ndarray, average_marginal: np.ndarray) -> float:
    """lambda: dollars per win-unit, pooled over the whole board.

    Restricted to rows the model actually priced. Sub-replacement players are floored at
    the minimum bid rather than valued, so the ~280-player $1 tail would contribute
    a few hundred dollars of "market" against ~zero marginal value and inflate lambda
    for everyone above it.

    Returns 0 when there is no positive fit left to price -- late in a draft every
    remaining marginal can legitimately be zero, and the right answer there is "bid
    market", not "divide by nothing".
    """
    min_bid = get_settings().min_bid
    priced = market_price > min_bid
    positive = float(np.clip(average_marginal[priced], 0.0, None).sum())
    if positive <= 0:
        return 0.0
    return float(market_price[priced].sum()) / positive


def _team_marginals(
    board,
    state: DraftState,
    team: str,
    candidates: Sequence[int],
    strategy: Strategy,
    projection: Projection,
) -> np.ndarray:
    """One team's marginals under its inferred build, rescaled to the Balanced scale.

    The rescaling is landmine 5 at the team level. A punt build's marginals are smaller
    for a structural reason -- conceding categories flattens the tail the derivative is
    taken on -- so comparing a punting team's raw marginals against a Balanced team's
    would read every punter as a soft bidder. `slope_normalization` measures the two
    slopes at THIS team's projected roster and divides the difference out.
    """
    result = marginal_values(
        board, state, team, candidates,
        excluded=[strategy.punts], projection=projection,
    )
    if strategy is BALANCED or not strategy.punts:
        return result.values[0]

    # Index 1: the menu handed in is (Balanced, this strategy), so the factor returned
    # in slot 1 is exactly Balanced-slope / this-strategy-slope.
    factor = slope_normalization(board, projection, team, (BALANCED, strategy))[1]
    return result.values[0] * factor
