"""Projected rosters: what every team will look like when the draft finishes.

EVERY TEAM IS PROJECTED TO A FULL ROSTER, INCLUDING YOURS. This is the fix for landmines
1 and 2, and it is the single most important structural decision in the live layer.

  * Landmine 2 -- marginal value against an EMPTY SLOT is the wrong counterfactual. With
    actual-picks-only rosters, one pick into the draft every marginal value came out
    around 1e-5 and fit delta was uniformly negative junk. The alternative to buying
    player C is not "nothing"; it is the budget-appropriate stand-in that slot would
    otherwise get. Measuring against that stand-in is what makes the number mean
    something.
  * Landmine 1 -- an all-empty room is degenerate. A team with 0 real players nets ~0 win
    probability against a full 9-man opponent no matter who is added, so fit delta
    collapsed to roughly "live value" for every player, which is not a signal at all.

Using the projected roster as your own base also makes `live == baseline` at pick 0, so
fit delta starts at exactly 0 and grows only as real picks differentiate you. That
identity is the phase checkpoint, and it is why the neutral baseline state in
`marginal.py` runs this same code at an empty draft rather than a special-cased path.

THE STAND-IN IS A REAL UNDRAFTED PLAYER, not a synthetic average stat line. Reusing a
real player's category profile is simpler than inventing one, and it gets replaced by
real picks as the draft proceeds. It is a statistical "what a player at this price looks
like", NOT a reservation -- imputation is per-team independent and two teams may impute
the same player. That independence is what makes re-imputing a single team cheap, which
the willingness-to-pay lookahead in phase 5 depends on.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from ..constants import TOP_TEAM_WEIGHT_BETA
from ..league.positions import slot_guidance
from ..league.state import DraftState
from ..settings import get_settings
from .numerics import safe_zscore, softmax


@dataclass(frozen=True)
class ProjectedTeam:
    """One team's completed 9-man roster, real picks plus stand-ins."""

    name: str

    #: Pool indices actually bought.
    real: tuple[int, ...]

    #: Pool indices imputed into unfilled slots.
    standins: tuple[int, ...]

    #: The contributing lineup: top N of the roster by baseline value. Section 5.2 --
    #: no real starter/bench slot data exists, so the bottom two of a 9-man roster sit.
    #: A consequence worth stating: once a team's top 7 are locked in, an 8th or 9th
    #: player's marginal value is genuinely ~0. That is not a bug.
    lineup: tuple[int, ...]

    #: Sum of baseline value over the FULL roster, not just the lineup. Used only to
    #: rank opponents for top-team weighting.
    strength: float

    @property
    def roster(self) -> tuple[int, ...]:
        return self.real + self.standins


@dataclass(frozen=True)
class Projection:
    teams: Mapping[str, ProjectedTeam]

    def opponents_of(self, team: str) -> tuple[ProjectedTeam, ...]:
        return tuple(t for name, t in self.teams.items() if name != team)


@dataclass(frozen=True)
class AvailablePool:
    """Undrafted players, sorted ascending by FROZEN price, for the bisect search.

    Built once per draft state and handed to every `project_team` call. The
    willingness-to-pay lookahead re-imputes one team ~1,300 times per refresh (a
    candidate x price grid), and re-sorting the pool inside each of those would be the
    whole cost of the phase.
    """

    indices: tuple[int, ...]
    prices: tuple[float, ...]


def available_pool(board, state: DraftState) -> AvailablePool:
    index_by_id = board.scored.index_by_id()
    price = board.market_price
    drafted = {index_by_id[pid] for pid in state.drafted_ids if pid in index_by_id}
    order = sorted(
        (i for i in range(len(board.pool.players)) if i not in drafted),
        key=lambda i: (price[i], i),
    )
    return AvailablePool(
        indices=tuple(order), prices=tuple(float(price[i]) for i in order)
    )


def project_team(
    board,
    *,
    name: str,
    real: Sequence[int],
    unfilled: int,
    budget_remaining: float,
    pool: AvailablePool,
) -> ProjectedTeam:
    """Complete ONE team's roster. The unit of work; `project_rosters` is a loop.

    Exposed because imputation is per-team independent, which is what lets the
    willingness-to-pay curve ask "what would my roster look like if I bought C at $P"
    by re-imputing a single team at `budget - P` while every opponent stays put. That
    independence is stated in this module's docstring as a property of the design; this
    function is where phase 5 spends it.

    `real` is taken as given, so a caller can hand in "my actual picks plus the
    candidate". Anyone in `real` is automatically excluded from being drawn as their own
    stand-in, because `_impute_slots` treats the existing roster as taken.
    """
    settings = get_settings()
    standins = _impute_slots(
        real=real,
        unfilled=unfilled,
        budget_remaining=budget_remaining,
        min_bid=settings.min_bid,
        players=board.pool.players,
        price=board.market_price,
        available=pool.indices,
        available_prices=pool.prices,
    )
    baseline = board.scored.baseline_value
    full = tuple(real) + standins
    return ProjectedTeam(
        name=name,
        real=tuple(real),
        standins=standins,
        lineup=top_contributors(full, baseline, settings.contributors),
        strength=float(baseline[list(full)].sum()) if full else 0.0,
    )


def project_rosters(board, state: DraftState) -> Projection:
    """Fill every team's empty slots with budget-appropriate real undrafted players."""
    index_by_id = board.scored.index_by_id()
    pool = available_pool(board, state)

    teams: dict[str, ProjectedTeam] = {}
    for name, roster in state.teams.items():
        real = tuple(
            index_by_id[p.person_id] for p in roster.purchases
            if p.person_id in index_by_id
        )
        teams[name] = project_team(
            board,
            name=name,
            real=real,
            unfilled=roster.unfilled,
            budget_remaining=roster.budget_remaining,
            pool=pool,
        )
    return Projection(teams=teams)


def _impute_slots(
    *,
    real: Sequence[int],
    unfilled: int,
    budget_remaining: float,
    min_bid: int,
    players,
    price: np.ndarray,
    available: Sequence[int],
    available_prices: Sequence[float],
) -> tuple[int, ...]:
    """Fill one team's slots, sequentially, spending down a notional budget.

    The target for each slot is section 5.2's formula: the money available for this pick,
    after reserving the minimum bid for every OTHER unfilled slot, spread over the slots
    that remain. Working sequentially and subtracting what each stand-in "costs" means an
    expensive first stand-in leaves cheaper ones behind it, which is the behaviour the
    phrase "budget-appropriate" is asking for.

    Conversion to a player uses the FROZEN pre-draft price. Section 5.2 forbids the live
    rate here and the reason is circularity, not taste: the live rate needs remaining
    VOR, which needs to know who is imputed onto which roster, which needs a rate.
    Matching on frozen price rather than converting the target into value units avoids
    a second ambiguity too -- "value units" is VOR for the exchange rate but baseline
    value for the nearest-player search, and those differ by a per-position replacement
    level.
    """
    taken = set(real)
    chosen: list[int] = []
    budget_left = float(budget_remaining)

    for slot in range(unfilled):
        slots_left = unfilled - slot
        target = (budget_left - min_bid * (slots_left - 1)) / slots_left
        target = max(float(min_bid), target)

        roster_positions = [players[i].positions for i in (*real, *chosen)]
        guidance = slot_guidance(roster_positions, slots_left)

        pick = _nearest_acceptable(
            available, available_prices, target, taken, guidance, players
        )
        if pick is None:
            break
        chosen.append(pick)
        taken.add(pick)
        budget_left = max(0.0, budget_left - float(price[pick]))

    return tuple(chosen)


def _nearest_acceptable(
    available: Sequence[int],
    available_prices: Sequence[float],
    target: float,
    taken: set[int],
    guidance,
    players,
) -> int | None:
    """Binary-search the value-sorted list, then walk outward to the nearest fit.

    Two passes. The first respects the position guidance; if the thin late pool has
    nothing acceptable, the second ignores it. Section 10 is explicit that the fallback
    is required: a stand-in exercise does not need to be legal at every intermediate
    step, and imputing nothing at all is worse than imputing an awkward roster.
    """
    start = bisect.bisect_left(available_prices, target)

    for enforce_positions in (True, False):
        left, right = start - 1, start
        while left >= 0 or right < len(available):
            take_right = left < 0 or (
                right < len(available)
                and abs(available_prices[right] - target)
                < abs(available_prices[left] - target)
            )
            index = right if take_right else left
            if take_right:
                right += 1
            else:
                left -= 1

            candidate = available[index]
            if candidate in taken:
                continue
            if enforce_positions and not guidance.accepts(players[candidate].positions):
                continue
            return candidate
    return None


def top_contributors(
    roster: Sequence[int], baseline: np.ndarray, contributors: int
) -> tuple[int, ...]:
    """The top N of a roster by baseline value. The rest sit and contribute nothing."""
    if not roster:
        return ()
    ordered = sorted(roster, key=lambda i: (-baseline[i], i))
    return tuple(ordered[:contributors])


def opponent_weights(strengths: np.ndarray) -> np.ndarray:
    """Top-team weighting: z-score projected strengths, then softmax (section 5.2).

    The objective is "beat the top teams", not "beat the average team" -- an
    average-opponent win rate can be inflated by farming the weak teams, which wins
    nothing in a league that pays out for finishing high.

    The nice property is that the "flat prior early, sharpens later" behaviour costs
    nothing extra. Early in the draft every team's imputed roster is near-identical, so
    every z-score is ~0 and the softmax comes out flat by itself. No separate schedule.
    """
    if len(strengths) == 0:
        return np.zeros(0)
    # safe_zscore, not a bare z-score: at pick 0 every team is the same imputed roster,
    # so the spread is float dust rather than zero and dividing by it would hand one
    # arbitrary team the entire prior. See numerics.py.
    return softmax(TOP_TEAM_WEIGHT_BETA * safe_zscore(strengths))
