"""Win-units to dollars: the exchange rate, and market price.

    $/unit = (remaining budget across all teams - $1 per still-required slot)
             / (remaining value-over-replacement in the undrafted pool)

    market_price(p) = max($1, VOR(p) * $/unit)

The `- $1 per still-required slot` term is what makes the arithmetic honest: every team
must leave a dollar on the table for each roster spot it has not filled, so that money
was never available to bid with. Without it the board prices a budget the room does not
actually have.

INFLATION IS EMERGENT, NOT A MODULE. Only the numerator and the denominator are live;
replacement levels are static. So the rate re-solves itself after every purchase, with no
separate inflation model to keep calibrated, and the live-vs-frozen ratio is a directly
actionable buy-now-or-wait signal that falls out for free.

NOTE ON DIRECTION -- section 7.2's prose contradicts section 7.2's formula, and the
formula is the one that is right. The prose says "if the room overpays early, $/unit
rises". It does not, and it must not: overpaying drains the numerator faster than it
drains the denominator, so the rate FALLS and the players still on the board get cheaper.
Inflation is the UNDERPAYING case -- a thrifty room leaves more money chasing less
remaining talent. That is also the standard fantasy-auction meaning of the term, and it
is self-consistent here: a room that pays exactly par leaves the rate unchanged at 0.0%,
which `test_pricing.py` pins down. Read a rising ticker as "the room is being cheap, talent
is about to get expensive", not as "the room is overpaying".

TWO RATES, AND THEY ARE NOT INTERCHANGEABLE. The FROZEN pre-draft rate is what all
roster imputation converts with; the LIVE rate is what prices the board. Imputation must
use the frozen one or the computation is circular -- the live rate needs remaining VOR,
which needs to know who is imputed onto which roster, which needs a rate.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..settings import get_settings


@dataclass(frozen=True)
class ExchangeRate:
    """Dollars per unit of value-over-replacement, plus the terms behind it."""

    dollars_per_unit: float
    spendable_budget: float
    remaining_vor: float
    unfilled_slots: int

    def price(self, vor: np.ndarray | float) -> np.ndarray:
        """Market price for a VOR, floored at the league minimum bid.

        Sub-replacement players price at exactly the minimum: they are worth a dollar
        because a dollar is the least you are allowed to pay, not because the model
        thinks they are worth a dollar.
        """
        min_bid = get_settings().min_bid
        return np.maximum(float(min_bid), np.asarray(vor, dtype=float) * self.dollars_per_unit)

    def inflation_vs(self, frozen: "ExchangeRate") -> float:
        """Fractional gap to the pre-draft rate. +0.14 means the room is running +14%."""
        if frozen.dollars_per_unit <= 0:
            return 0.0
        return self.dollars_per_unit / frozen.dollars_per_unit - 1.0


def exchange_rate(
    remaining_budget: float, unfilled_slots: int, remaining_vor: float
) -> ExchangeRate:
    """Build a rate from live draft quantities. Phase 1 only calls it at pre-draft
    state, but the signature is the live one so there is exactly one implementation."""
    settings = get_settings()
    spendable = remaining_budget - settings.min_bid * unfilled_slots

    # A board with no value left on it cannot set a price. Returning 0 makes every
    # remaining player price at the minimum bid, which is the correct answer: if
    # nobody left is above replacement, nobody left is worth more than a dollar.
    rate = spendable / remaining_vor if remaining_vor > 0 and spendable > 0 else 0.0
    return ExchangeRate(
        dollars_per_unit=rate,
        spendable_budget=spendable,
        remaining_vor=remaining_vor,
        unfilled_slots=unfilled_slots,
    )


def positive_vor_total(vor: np.ndarray) -> float:
    """Denominator of the exchange rate: only POSITIVE VOR is purchasing power.

    Summing signed VOR would let the long sub-replacement tail cancel out real value
    and inflate the rate. Nobody spends above the minimum on a negative-VOR player, so
    that value is not competing for the budget.
    """
    return float(np.clip(vor, 0.0, None).sum())


def predraft_rate(vor: np.ndarray) -> ExchangeRate:
    """The frozen pre-draft rate: full budgets, every roster spot unfilled."""
    settings = get_settings()
    return exchange_rate(
        remaining_budget=float(settings.total_budget),
        unfilled_slots=settings.total_roster_spots,
        remaining_vor=positive_vor_total(vor),
    )


def live_rate(board, state) -> ExchangeRate:
    """The rate the board is priced with RIGHT NOW: what the room has left, over what
    is left to buy.

    Only the numerator and the denominator move. Replacement levels -- and therefore
    every player's VOR -- are static, so this is the whole of the inflation model: after
    each purchase the money and the talent both shrink, and the rate re-solves itself.

    `board.frozen_rate` is the other half of section 7.2's pair and is NOT
    interchangeable with this one. Imputation converts with the frozen rate forever,
    because using this one there would be circular: this rate needs remaining VOR, which
    needs to know who is imputed onto which roster, which needs a rate.
    """
    index_by_id = board.scored.index_by_id()
    drafted = [
        index_by_id[pid] for pid in state.drafted_ids if pid in index_by_id
    ]
    undrafted = np.ones(len(board.scored), dtype=bool)
    undrafted[drafted] = False

    return exchange_rate(
        remaining_budget=float(state.total_budget_remaining),
        unfilled_slots=state.unfilled_slots,
        remaining_vor=positive_vor_total(board.replacement.vor[undrafted]),
    )
