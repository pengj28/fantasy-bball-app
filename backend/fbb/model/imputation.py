"""Projected rosters: what every team will look like when the draft finishes.

EVERY TEAM IS PROJECTED TO A FULL ROSTER, INCLUDING YOURS. This is the fix for landmines
1 and 2, and it is the single most important structural decision in the live layer.

"FULL" MEANS FULL OF ACTIVE BODIES. A player on injured reserve is owned -- nobody else can
be imputed onto him -- but he is not on the roster being completed, so the active slot he
vacated is unfilled and draws a stand-in exactly like a slot nobody ever bought. That is
the right model of the real move: you IR somebody and pick a body up. It also means a
completed draft stops reading all-real the moment anyone is hurt, which the league board
reports per row as its real/imputed split rather than hiding.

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
real picks as the draft proceeds. It is a statistical continuation, NOT a reservation --
imputation is per-team independent and two teams may impute the same player.

PHASE 12 CHANGED HOW THE CONTINUATION IS CHOSEN. Matching each slot to a similarly
priced player produced rosters that were both badly suboptimal and non-monotone in
budget. Every team is now completed greedily on the threshold objective against one
FROZEN, price-matched reference room. Freezing the reference before refitting all teams
is deliberate: it changes every team in one simultaneous pass, preserves pick-zero
symmetry, and avoids inventing an order-dependent best-response loop.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass
from functools import lru_cache
from typing import Mapping, Sequence

import numpy as np

from ..constants import END_STATE_AFFORDABILITY_TOLERANCE, TOP_TEAM_WEIGHT_BETA
from ..league.positions import slot_guidance
from ..league.state import DraftState
from ..settings import get_settings, settings_version
from .numerics import safe_zscore, softmax
from .variance import replacement_level, weekly_covariance
from .winprob import (
    Contributions, category_moments, contributions, matchup_grid, negated_mask,
)


@dataclass(frozen=True)
class ProjectedTeam:
    """One team's completed roster -- `roster_spots` bodies, real picks plus stand-ins."""

    name: str

    #: Pool indices actually bought.
    real: tuple[int, ...]

    #: Pool indices imputed into unfilled slots.
    standins: tuple[int, ...]

    #: The contributing lineup: top N of the roster by baseline value. Section 5.2 --
    #: no real starter/bench slot data exists. Phase 12's S3 measured the real daily cap
    #: at 0.2% of roster VOR and set `contributors = roster_spots`, so this is now the
    #: whole roster; the note below describes the retired 7-of-9 rule.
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

    Built once per draft state and shared by the price-matched bootstrap, every team's
    objective completion, and the candidate-independent WTP frontier.
    """

    indices: tuple[int, ...]
    prices: tuple[float, ...]


@dataclass(frozen=True)
class CompletionObjective:
    """The fixed room a continuation roster is optimised against.

    Opponent moments and weights are frozen before a team's stand-ins are replaced.
    That makes the completion a one-step simultaneous best response rather than a
    sequential process whose answer depends on which team happened to be updated first.
    """

    layout: Contributions
    opponent_mu: np.ndarray
    opponent_cov: np.ndarray
    opponent_weight: np.ndarray
    masks: tuple[np.ndarray | None, ...]
    strategy_weight: np.ndarray
    negated: np.ndarray

    def score(self, totals: np.ndarray) -> np.ndarray:
        """Objective for one or more additive team-total rows."""
        totals = np.atleast_2d(totals)
        if self.opponent_mu.shape[0] == 0:
            return np.zeros(totals.shape[0])

        mu, cov = category_moments(totals, self.layout)
        grid = matchup_grid(
            mu[:, None], cov[:, None],
            self.opponent_mu[None], self.opponent_cov[None],
            self.negated,
        )
        result = np.zeros(totals.shape[0])
        for weight, matchup in zip(self.strategy_weight, grid.matchups(self.masks)):
            result += weight * (matchup @ self.opponent_weight)
        return result


@dataclass(frozen=True)
class CompletionOption:
    """One generated continuation and the frozen-price budget it actually uses."""

    budget: float
    standins: tuple[int, ...]
    cost: float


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


def live_contributions(board) -> Contributions:
    """Per-player weekly contributions at real projected availability.

    Keyed on the settings version as well as the board: the replacement tier below is
    sized from `teams` and `roster_spots`, and a cache keyed on the board alone would keep
    serving the tier from whatever league shape it first saw.
    """
    return _cached_contributions(board, settings_version())


@lru_cache(maxsize=4)
def _cached_contributions(board, _settings_version: int) -> Contributions:
    players = board.pool.players
    weekly = weekly_covariance(
        players, replacement=replacement_level(players, replacement_tier(board))
    )
    return contributions(
        weekly,
        counting_categories=board.scored.weekly.counting_categories,
        percentage_categories=board.scored.weekly.percentage_categories,
    )


def replacement_tier(board) -> tuple[int, ...]:
    """Who a long absence is covered by: the `teams` players ranked just below the
    league's active-roster count, by baseline value.

    STRUCTURAL rather than fitted: in a 20x7 league the 140 best are rostered, so the best
    healthy free agents sit at about 141-160, and averaging twenty of them stands for
    "whoever is on the wire that week" without pretending to know which one. Static by
    design -- it does not track who is undrafted in this draft state, because the layout
    it feeds is cached per board, and the actual waiver claims for slots that are open
    RIGHT NOW are already modelled exactly by the exclusive stand-ins below. This covers
    the injuries that have not happened yet.
    """
    settings = get_settings()
    order = np.argsort(-board.scored.baseline_value, kind="stable")
    start = settings.teams * settings.roster_spots
    return tuple(int(i) for i in order[start:start + settings.teams])


def completion_objective(
    board,
    opponents: Sequence[ProjectedTeam],
    *,
    excluded: Sequence[Sequence[str]] = ((),),
    blend: np.ndarray | None = None,
) -> CompletionObjective:
    """Build the threshold objective used to choose continuation players."""
    layout = live_contributions(board)
    categories = set(layout.categories)
    masks: list[np.ndarray | None] = []
    for group in excluded:
        unknown = set(group) - categories
        if unknown:
            raise ValueError(
                f"unknown category/categories to exclude: {sorted(unknown)}; "
                f"active categories are {list(layout.categories)}"
            )
        masks.append(
            None if not group
            else np.array([c in set(group) for c in layout.categories], dtype=bool)
        )

    if blend is None:
        strategy_weight = np.ones(len(masks))
    else:
        strategy_weight = np.asarray(blend, dtype=float)
        if strategy_weight.shape != (len(masks),):
            raise ValueError(
                f"blend has {strategy_weight.shape} weights for {len(masks)} "
                "exclusion sets"
            )

    if opponents:
        totals = np.stack([layout.totals(team.lineup) for team in opponents])
        opponent_mu, opponent_cov = category_moments(totals, layout)
        weights = opponent_weights(np.array([team.strength for team in opponents]))
    else:
        n_categories = len(layout.categories)
        opponent_mu = np.zeros((0, n_categories))
        opponent_cov = np.zeros((0, n_categories, n_categories))
        weights = np.zeros(0)

    return CompletionObjective(
        layout=layout,
        opponent_mu=opponent_mu,
        opponent_cov=opponent_cov,
        opponent_weight=weights,
        masks=tuple(masks),
        strategy_weight=strategy_weight,
        negated=negated_mask(layout.categories),
    )


def completion_options(
    board,
    *,
    real: Sequence[int],
    unfilled: int,
    budgets: Sequence[float],
    pool: AvailablePool,
    objective: CompletionObjective,
) -> tuple[CompletionOption, ...]:
    """Generate one affordable objective-greedy completion per budget.

    These are options, not a fitted value curve. A caller obtains a monotone frontier by
    maximising its objective over every option whose actual cost is within the budget.
    As budget grows that feasible set can only expand, which is the Phase 12 guarantee.
    """
    price = board.market_price
    options: list[CompletionOption] = []
    seen: set[tuple[int, ...]] = set()
    for budget in sorted(set(float(value) for value in budgets)):
        standins = _objective_impute_slots(
            real=real,
            unfilled=unfilled,
            budget_remaining=budget,
            min_bid=get_settings().min_bid,
            players=board.pool.players,
            baseline=board.scored.baseline_value,
            price=price,
            available=pool.indices,
            objective=objective,
        )
        if standins in seen:
            continue
        seen.add(standins)
        options.append(CompletionOption(
            budget=budget,
            standins=standins,
            cost=float(price[list(standins)].sum()) if standins else 0.0,
        ))
    return tuple(options)


def imputation_seeds(
    board,
    *,
    real: Sequence[int],
    unfilled: int,
    budgets: Sequence[float],
    pool: AvailablePool,
    projected: Sequence[int] = (),
) -> tuple[CompletionOption, ...]:
    """Section 9's completions, offered to section 11's frontier as extra options.

    THE DEFECT THIS CLOSES (section 20.7). The frontier is a running maximum over a
    GENERATED option set, and the generator is objective-greedy. The roster `wtp.py`
    subtracts as `base_score` -- section 9's projection of your own team -- is itself a
    complete continuation, affordable at the same budget, and therefore already a member
    of the feasible set the frontier is maximising over. It was still beating the
    frontier at most states. A maximum that loses to a point inside its own feasible set
    is a search failure by definition, not a modelling result, and it sat under every WTP
    curve at that state as a constant offset.

    Two things are handed over, and they fail on different states:

      * `projected` -- the projected roster itself, which is the literal thing the
        frontier is not allowed to lose to. It costs what it costs, so it only enters the
        frontier at the low end of the price grid; that is exactly where the offset was
        measured.
      * the sequential walk-down, rerun at every budget on the grid. This is the rule
        that builds the reference room: composition-blind, price-matched, and cheap. It
        is not better than greedy -- it is differently wrong, which is the only useful
        property a second generator can have when the first one is myopic.

    THIS CANNOT DISTURB MONOTONICITY. Every option carries a fixed cost, so the feasible
    set stays nested in budget exactly as before, and adding members to a set can only
    raise its maximum. Section 11's guarantee is a feasible-set argument and survives
    untouched.

    The walk-down does not enforce affordability -- `_nearest_acceptable` takes the
    nearest price to a target and may overshoot. That is left alone rather than clipped:
    the cost recorded here is the real one, so an overshooting option is simply
    infeasible at the budget that generated it and feasible further up the grid, which
    is the correct answer rather than a missing one.
    """
    settings = get_settings()
    price = board.market_price
    options: list[CompletionOption] = []
    seen: set[tuple[int, ...]] = set()

    def offer(standins: tuple[int, ...], budget: float) -> None:
        key = tuple(sorted(standins))
        if not standins or key in seen:
            return
        seen.add(key)
        options.append(CompletionOption(
            budget=budget,
            standins=standins,
            cost=float(price[list(standins)].sum()),
        ))

    levels = sorted(set(float(value) for value in budgets))
    if projected and len(projected) == unfilled:
        offer(tuple(int(i) for i in projected), levels[-1] if levels else 0.0)

    for budget in levels:
        offer(_impute_slots(
            real=real,
            unfilled=unfilled,
            budget_remaining=budget,
            min_bid=settings.min_bid,
            players=board.pool.players,
            price=price,
            available=pool.indices,
            available_prices=pool.prices,
        ), budget)

    return tuple(options)


def merge_options(
    *families: Sequence[CompletionOption],
) -> tuple[CompletionOption, ...]:
    """Concatenate option families, keeping the first copy of each distinct roster.

    Order within an option is meaningless -- every consumer either sorts the roster or
    filters it -- so two options holding the same players are the same option however
    their generators happened to order them. First-wins keeps the leading family's
    behaviour bitwise identical, which is what makes appending a new generator a strictly
    additive change.
    """
    merged: list[CompletionOption] = []
    seen: set[tuple[int, ...]] = set()
    for family in families:
        for option in family:
            key = tuple(sorted(option.standins))
            if key in seen:
                continue
            seen.add(key)
            merged.append(option)
    return tuple(merged)


def replacements_for_completion(
    board,
    *,
    real: Sequence[int],
    option: CompletionOption,
    candidates: Sequence[int],
    pool: AvailablePool,
    objective: CompletionObjective,
) -> dict[int, CompletionOption]:
    """Best one-body swap for each candidate present in a shared completion.

    Regenerating the whole greedy path for every collision restores correctness but
    destroys the frontier's main speed advantage. Only one body is missing, so choose
    the best affordable final body against the actual candidate roster. All collisions
    for one completion share one vectorised objective call.
    """
    price = board.market_price
    relevant = set(candidates) & set(option.standins)
    if not relevant:
        return {}

    all_totals: list[np.ndarray] = []
    rows: list[tuple[int, tuple[int, ...], float, list[int], slice]] = []
    for candidate in relevant:
        remaining = tuple(i for i in option.standins if i != candidate)
        spent = float(price[list(remaining)].sum()) if remaining else 0.0
        budget_left = option.budget - spent
        taken = set(real) | set(remaining) | {candidate}
        roster = (*real, candidate, *remaining)
        guidance = slot_guidance(
            [board.pool.players[i].positions for i in roster], 1
        )
        affordable = [
            int(i) for i in pool.indices
            if i not in taken and price[i] <= budget_left + 1e-12
        ]
        usable = [
            i for i in affordable
            if guidance.accepts(board.pool.players[i].positions)
        ]
        choices = usable or affordable
        if not choices:
            continue
        start = len(all_totals)
        all_totals.extend(_candidate_lineup_totals(
            roster,
            choices,
            board.scored.baseline_value,
            get_settings().contributors,
            objective.layout,
        ))
        rows.append((
            candidate,
            remaining,
            spent,
            choices,
            slice(start, len(all_totals)),
        ))

    if not all_totals:
        return {}
    scores = objective.score(np.stack(all_totals))
    result: dict[int, CompletionOption] = {}
    for candidate, remaining, spent, choices, span in rows:
        pick = choices[int(np.argmax(scores[span]))]
        result[candidate] = CompletionOption(
            budget=option.budget,
            standins=(*remaining, pick),
            cost=spent + float(price[pick]),
        )
    return result


def project_team(
    board,
    *,
    name: str,
    real: Sequence[int],
    unfilled: int,
    budget_remaining: float,
    pool: AvailablePool,
    objective: CompletionObjective | None = None,
) -> ProjectedTeam:
    """Complete one team's roster against a frozen room objective.

    `objective=None` is the price-matched bootstrap used only to construct the frozen
    reference room. Ordinary callers pass an objective built from that reference.

    `real` is taken as given, so a caller can hand in "my actual picks plus the
    candidate". Anyone in `real` is automatically excluded from being drawn twice.
    """
    settings = get_settings()
    if objective is None:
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
    else:
        options = completion_options(
            board,
            real=real,
            unfilled=unfilled,
            budgets=(budget_remaining,),
            pool=pool,
            objective=objective,
        )
        standins = options[0].standins if options else ()
    baseline = board.scored.baseline_value
    full = tuple(real) + standins
    return ProjectedTeam(
        name=name,
        real=tuple(real),
        standins=standins,
        lineup=top_contributors(full, baseline, settings.contributors),
        strength=float(baseline[list(full)].sum()) if full else 0.0,
    )


def imputation_budget(roster) -> float:
    """The money an open slot's stand-in is imputed against: real until the draft ends.

    ONCE THE DRAFT IS CONCLUDED THIS IS ZERO, which floors every stand-in at `min_bid` --
    the waiver wire. In season there is no auction, so leftover budget buys nothing, and
    letting it buy a better imputed stand-in is a phantom. The phantom is not hypothetical:
    a drop, or the extra body in an uneven trade, refunds that player's price, and a $30
    refund made the model impute a $30-quality stand-in nobody can actually acquire
    (docs/espn-integration.md section 3.3). It also made a recorded uneven trade disagree
    with the Trade Analyzer, which had -- correctly -- assumed money does not move.

    `d0be548` already reached this answer for the IR case that forced it; this is the
    same rule for the whole season. During the auction nothing changes.
    """
    return 0.0 if get_settings().draft_locked else float(roster.budget_remaining)


def project_rosters(
    board, state: DraftState, *, exclusive_standins: bool | None = None
) -> Projection:
    """Complete every team in one simultaneous objective-greedy refit.

    First build the old price-matched room as a reference. Then optimise every team's
    continuation against that same frozen room. Updating the reference after each team
    would make the result depend on league ordering; iterating to a best-response fixed
    point has no convergence guarantee and would be a different model.

    `exclusive_standins` defaults to "the draft is concluded"; see `complete_teams`.
    """
    pool = available_pool(board, state)
    reference = price_matched_projection(board, state, pool=pool)
    inputs = {
        name: (reference.teams[name].real, roster.unfilled, imputation_budget(roster))
        for name, roster in state.teams.items()
    }
    if exclusive_standins is None:
        exclusive_standins = get_settings().draft_locked
    return Projection(teams=complete_teams(
        board, inputs, reference=reference, pool=pool, exclusive=exclusive_standins,
    ))


def complete_teams(
    board,
    inputs: Mapping[str, tuple[tuple[int, ...], int, float]],
    *,
    reference: Projection,
    pool: AvailablePool,
    exclusive: bool,
) -> dict[str, ProjectedTeam]:
    """Objective-complete each team in `inputs` (name -> (real, unfilled, budget)).

    EXCLUSIVE STAND-INS, IN WAIVER ORDER, ONCE THE DRAFT IS OVER. In season an open slot
    is filled from the waiver wire, and a free agent can be signed by ONE team. Drawing
    every team's stand-in from the same untouched pool let them all sign the same man:
    measured on the live 20x7 league (2026-10-01), 17 of 20 "drop your worst player"
    experiments imputed Toumani Camara (80 GP, 33 MPG, unowned), on top of the two IR'd
    teams already imputing him. Dropping a body jumped teams up to 10 places on the
    League board, because the open slot was valued at the best free agent for EVERY team
    at once. Now teams with an open slot claim from the wire in turn, and a claimed player
    leaves the pool for everyone after.

    The turn order is ESPN's default waiver priority, reverse standings, with the frozen
    reference strength standing in for standings: the weakest team claims first. It is
    computed from the reference, not from the completions, so the order does not depend on
    the very stand-ins it allocates.

    During the auction this is off, deliberately. There a stand-in is a notional future
    purchase at a budget-appropriate price, the market clears many of them, and pricing's
    checkpoints (identical empty teams at pick 0, fit delta exactly 0) depend on every team
    seeing the same pool. The neutral baseline in `marginal.py` passes False explicitly for
    the same reason. A team with no open slot claims nothing, so it is unaffected either way.
    """
    if exclusive:
        order = sorted(inputs, key=lambda n: (reference.teams[n].strength, n))
    else:
        order = list(inputs)

    teams: dict[str, ProjectedTeam] = {}
    completed: dict[tuple, ProjectedTeam] = {}
    claimed: set[int] = set()
    for name in order:
        real, unfilled, budget = inputs[name]
        opponents = reference.opponents_of(name)
        team_pool = pool
        if exclusive and claimed and unfilled > 0:
            kept = [k for k, i in enumerate(pool.indices) if i not in claimed]
            team_pool = AvailablePool(
                indices=tuple(pool.indices[k] for k in kept),
                prices=tuple(pool.prices[k] for k in kept),
            )
        # Empty teams are identical early in a draft. Keying by the actual reference
        # rows preserves exact semantics while avoiding fifteen repeated greedy solves.
        # The pool is part of the key once claims can shrink it.
        key = (
            real,
            unfilled,
            float(budget),
            tuple((team.lineup, team.strength) for team in opponents),
            team_pool.indices if team_pool is not pool else None,
        )
        projected = completed.get(key)
        if projected is None:
            projected = project_team(
                board,
                name=name,
                real=real,
                unfilled=unfilled,
                budget_remaining=budget,
                pool=team_pool,
                objective=completion_objective(board, opponents),
            )
            completed[key] = projected
        if exclusive:
            claimed.update(projected.standins)
        teams[name] = ProjectedTeam(
            name=name,
            real=projected.real,
            standins=projected.standins,
            lineup=projected.lineup,
            strength=projected.strength,
        )
    # Callers iterate in league order (the board's rows, opponents_of); keep it.
    return {name: teams[name] for name in inputs}


def price_matched_projection(
    board, state: DraftState, *, pool: AvailablePool | None = None
) -> Projection:
    """The retired completion rule, retained only as the simultaneous refit reference."""
    index_by_id = board.scored.index_by_id()
    pool = pool if pool is not None else available_pool(board, state)
    teams: dict[str, ProjectedTeam] = {}
    for name, roster in state.teams.items():
        # `active`, not `purchases`: a player on IR contributes to nothing, so he is not
        # part of the roster being completed. The slot he vacated IS unfilled, and gets a
        # stand-in from the undrafted pool like any other vacancy -- which is what
        # actually happens in-season when you IR someone and stream a replacement.
        real = tuple(
            index_by_id[p.person_id] for p in roster.active
            if p.person_id in index_by_id
        )
        teams[name] = project_team(
            board,
            name=name,
            real=real,
            unfilled=roster.unfilled,
            budget_remaining=imputation_budget(roster),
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


def _objective_impute_slots(
    *,
    real: Sequence[int],
    unfilled: int,
    budget_remaining: float,
    min_bid: int,
    players,
    baseline: np.ndarray,
    price: np.ndarray,
    available: Sequence[int],
    objective: CompletionObjective,
) -> tuple[int, ...]:
    """Greedily fill slots by the real threshold objective, under an exact budget.

    The 1.15 affordability tolerance remains the frozen search heuristic, but it is
    clipped by the actual feasible spend after reserving minimum bids. That second cap
    is what makes every returned completion genuinely reusable at any larger budget.

    A SLOT WITH NO MONEY BEHIND IT IS STILL FILLED, at the minimum bid. This used to
    `break` instead, and the branch was unreachable: `check_state` guarantees
    `budget_remaining >= min_bid * unfilled` for every legal draft, so the money for each
    open slot is always still there. Measured rather than assumed -- instrumenting the
    branch across all 43 states of a full six-team auction fired it zero times.

    IR IS THE FIRST THING THAT REACHES IT, because IR is the first way a team can hold an
    open ACTIVE slot with no obligation to buy anyone for it: the body who vacated it was
    already paid for. A team that spent its whole budget and then put somebody on IR hit
    the old `break` and imputed nobody, so it silently played a man short -- the opposite
    of what the vacancy means. What actually fills it is the waiver wire, which is exactly
    what a minimum bid buys, so the ceiling floors at `min_bid` rather than bailing.

    The monotonicity guarantee is untouched: the completion still carries its real cost,
    so a larger budget still nests the feasible set.
    """
    taken = set(real)
    chosen: list[int] = []
    budget_left = float(budget_remaining)
    contributors = get_settings().contributors

    for slot in range(max(unfilled, 0)):
        slots_left = unfilled - slot
        reserved = min_bid * (slots_left - 1)
        max_affordable = budget_left - reserved
        if max_affordable < min_bid:
            # Out of money, but the slot is open and somebody plays it. See the docstring:
            # pre-IR this was unreachable, and post-IR it is the waiver wire.
            ceiling = float(min_bid)
        else:
            target = max(float(min_bid), max_affordable / slots_left)
            ceiling = min(max_affordable, target * END_STATE_AFFORDABILITY_TOLERANCE)

        roster = (*real, *chosen)
        guidance = slot_guidance(
            [players[i].positions for i in roster], slots_left
        )
        affordable = [
            int(i) for i in available
            if i not in taken and price[i] <= ceiling + 1e-12
        ]
        if not affordable:
            break

        usable = [i for i in affordable if guidance.accepts(players[i].positions)]
        candidates = usable or affordable
        totals = _candidate_lineup_totals(
            roster, candidates, baseline, contributors, objective.layout
        )
        scores = objective.score(totals)
        pick = candidates[int(np.argmax(scores))]
        chosen.append(pick)
        taken.add(pick)
        budget_left -= float(price[pick])

    return tuple(chosen)


def _candidate_lineup_totals(
    roster: Sequence[int],
    candidates: Sequence[int],
    baseline: np.ndarray,
    contributors: int,
    layout: Contributions,
) -> np.ndarray:
    """Lineup totals after adding each candidate to `roster`."""
    lineup = top_contributors(roster, baseline, contributors)
    base = layout.totals(lineup)
    candidate_idx = np.asarray(candidates, dtype=int)
    if len(lineup) < contributors:
        return base[None, :] + layout.values[candidate_idx]

    weakest = min(lineup, key=lambda i: (baseline[i], i))
    displaces = baseline[candidate_idx] > baseline[weakest]
    delta = layout.values[candidate_idx] - layout.values[weakest]
    return base[None, :] + np.where(displaces[:, None], delta, 0.0)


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
