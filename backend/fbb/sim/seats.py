"""The seat under test: how the engine turns its board into one number per lot.

THIS IS THE HARNESS'S MOST CONSEQUENTIAL DESIGN DECISION, and section 12 flags it before
the first trial is run: suspect #2 is that "the bots' price-taking behavior plus
second-price settlement may interact with the engine's walk-away semantics in a way that
punishes it structurally". The engine does not emit a bid. It emits a WALK-AWAY PRICE,
and `wtp.py` says so in as many words -- "the output is a walk-away price, not a bidding
policy ... fine for a human in an ascending auction and fatal as a sealed bid".

So the translation from what the app shows to what a seat submits is a CHOICE, and
pretending otherwise would bury the most likely explanation for whatever this harness
reports. Three policies are therefore first-class and named, all three built out of code
the app already ships:

  walk_away  min(WTP crossing, opponent-budget ceiling) -- literally the `max_bid`
             column on screen. This is the default because it is the number the tool
             puts in front of a human, and measuring anything else would be measuring a
             policy nobody is being offered.
  crossing   the WTP crossing alone, without the opponent-budget ceiling. Isolates the
             cap: the ceiling is an estimate of what OTHERS will pay, and capping your
             own truthful value by your model of others is exactly the move that loses
             a second-price auction whenever that model is low.
  additive   the generation-2 additive-lambda bid from `bids.py`, applied to your own
             seat instead of an opponent's: market price plus dollars for how unusually
             well the player fits you. Never collapses to zero, so it isolates the
             price-aware lookahead from everything else the engine knows.

WHY A SECOND-PRICE AUCTION MAKES `walk_away` COHERENT AT ALL. Submitting your true
walk-away is the dominant strategy under second-price settlement, so this is not a
category error -- an ascending auction where you drop out at your walk-away has the same
outcome. The suspect part is not the semantics, it is the CEILING: `walk_away` is capped
at modelled-others + $1, which makes the submitted number depend on the opponent model
rather than on value alone. `crossing` exists to measure exactly that difference.

NOTHING HERE TUNES ANYTHING. These are alternative readings of an output the engine
already produces, not new constants; no value in `constants.py` is touched.

ONE LOT, BUT A WHOLE BOARD. A seat only ever bids on the player being auctioned, so the
obvious implementation prices one candidate. That is correct for the punt ensemble, whose
standings do not depend on the candidate set, and correct for the willingness-to-pay
curve, whose rows are independent. IT IS WRONG FOR `opponent_bids`, and wrong in the
specific way section 7.3 spent a generation of the bid model escaping: lambda is pooled
over the board, `sum(market) / sum(positive mv_avg)`, and with a single candidate that
collapses to `market_c / mv_avg_c` -- the per-player ratio, which makes the bid
`market * mv_you / mv_avg`. That is generation 1, exactly, including its 0/0 blow-up
where the board is densest. Measured on one mid-draft state, the pooled lambda was 7,180
and the single-candidate lambda for the same player was 1,002, with a median of 0.00
across 25 rows. So the opponent model is always run over the rosterable tier and the
nominated player's column is read out of it.
"""
from __future__ import annotations

import numpy as np

from ..league.state import DraftState
from ..model.imputation import project_rosters
from ..model.marginal import undrafted_candidates
from ..model.punt import punt_ensemble
from ..pricing.bids import opponent_bids
from ..pricing.wtp import max_bids, willingness_to_pay

POLICIES: tuple[str, ...] = ("walk_away", "crossing", "additive")


class EngineSeat:
    """One seat played by the valuation engine.

    Deliberately stateless between lots: every call re-derives from the draft state it
    is handed, exactly as the API does after each purchase. A seat that carried its own
    notion of "my build" between lots would be testing something the app does not do.
    """

    def __init__(self, policy: str = "walk_away"):
        if policy not in POLICIES:
            raise ValueError(f"unknown engine policy {policy!r}; expected {POLICIES}")
        self.policy = policy

        #: Per-lot diagnostics, appended as the draft runs. Section 16.4 asks for
        #: per-draft logging of punt standings; this is where it comes from.
        self.log: list[dict] = []

    def __call__(
        self, board, state: DraftState, team: str, index: int, prices: np.ndarray
    ) -> int:
        """`prices` is the LIVE price of the whole pool, not just this lot.

        The opponent model needs a board to pool its exchange rate over, and taking the
        array from the auction rather than recomputing it here guarantees the seat is
        bidding against the same market the auction is settling at.
        """
        roster = state.team(team)
        if roster.is_full:
            return 0

        live_price = float(prices[index])
        projection = project_rosters(board, state)

        # The punt standings -- viability, weights and slope normalisations -- do not
        # depend on the candidate set, so one candidate buys the same blend the full
        # board would. `test_the_ensemble_does_not_depend_on_the_candidate_set` pins it.
        ensemble = punt_ensemble(
            board, state, team, (index,), projection=projection
        )
        blend = np.array([s.weight * s.normalization for s in ensemble.standings])
        punts = [s.strategy.punts for s in ensemble.standings]

        tier = priced_tier(board, state, index)
        opponents = opponent_bids(
            board, state, tier, prices[np.asarray(tier, dtype=int)],
            projection=projection,
        )
        column = tier.index(index)
        ceiling = float(opponents.ceiling(team)[column])

        if self.policy == "additive":
            row = opponents.teams.index(team)
            bid = float(opponents.bids[row, column])
            crossing = float("nan")
        else:
            curves = willingness_to_pay(
                board, state, team, (index,),
                excluded=punts, blend=blend, projection=projection,
            )
            crossing = float(curves.crossing[0])
            capped = max_bids(
                curves, np.array([ceiling]) if self.policy == "walk_away" else None
            )
            bid = float(capped[0])

        dollars = int(min(max(bid, 0.0), float(roster.max_bid)))
        # `lot` is the auction's lot number, not just a counter: the auction asks this
        # seat for a bid on every lot until the roster fills and never again, so the
        # entries are a contiguous prefix. `diagnose_harness.py` joins purchases to bids
        # positionally on that fact.
        self.log.append({
            "lot": len(self.log),
            "person_id": int(board.pool.players[index].person_id),
            "market": live_price,
            "crossing": crossing,
            "ceiling": ceiling,
            "bid": dollars,
            "leader": ensemble.leader().strategy.name,
            "budget": roster.budget_remaining,
            "unfilled": roster.unfilled,
        })
        return dollars


def priced_tier(board, state: DraftState, index: int) -> tuple[int, ...]:
    """The undrafted rosterable tier, with the nominated player guaranteed present.

    `live.py` runs the opponent model over exactly this set -- VOR > 0, about 145 of 430
    before the first pick. Sub-replacement players are floored at the minimum bid rather
    than valued, so including one cannot move lambda: `bid_exchange_rate` only pools rows
    priced above the floor. Adding the nominated player back in is therefore free, and it
    means a lot on a $1 player still produces a ceiling instead of a missing column.
    """
    tier = tuple(
        c for c in undrafted_candidates(board, state) if board.replacement.vor[c] > 0
    )
    return tier if index in tier else (index, *tier)


def strategy_weights(board, state: DraftState, team: str) -> dict[str, float]:
    """Every build's blend weight for one seat. Section 16.4's per-draft punt standings.

    Logged at the END of a draft, where it is a readout of what the engine believes it
    built rather than what it was aiming at. A full roster has no picks left for a build
    to exploit, so read these as a description, not a plan.
    """
    candidates = undrafted_candidates(board, state)
    ensemble = punt_ensemble(board, state, team, candidates[:1])
    return {s.strategy.name: float(s.weight) for s in ensemble.standings}
