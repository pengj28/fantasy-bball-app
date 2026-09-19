"""The punt-strategy ensemble.

A "punt strategy" is nothing more than a SUBSET OF THE CATEGORIES YOU ARE CONTESTING. It
reuses Model B with the punted categories excluded; it is not a second engine, and the
whole layer is one `excluded_categories` argument plus a way of deciding how much to
believe each build.

Two structural bugs are designed around here, and both are invisible to unit tests that
only check the arithmetic:

LANDMINE 6 -- CURRENT-ROSTER PUNT FIT IS MECHANICALLY ANTI-PUNT. Evaluating
`P(>=6 of contested)` with the punted categories zeroed AT A FIXED CURRENT ROSTER can
only ever lower the number, because zeroing probabilities cannot raise a tail. So
Balanced dominates every punt on that component, always, and the standings drift instead
of committing. The upside of punting exists only in FUTURE picks, which a current-roster
evaluation cannot see. The question a punt decision actually asks is "if I commit to this
build and finish the draft accordingly, what is my end-state win probability?" -- so
roster fit is evaluated at a strategy-consistent projected FINAL roster.

LANDMINE 5 -- PUNT MARGINALS DEFLATE THE BLEND'S SCALE. Conceding categories flattens the
`P(>=6)` tail's slope, so a punt strategy's marginal values live on a systematically
smaller scale than Balanced ones. Blending them raw drags the ensemble's LEVEL below the
Balanced values that every other team is priced with, personal fit then sits under 1 for
nearly every player, and you underbid the entire board -- in simulation the engine seat
finished ~14/16 with $150 unspent doing exactly this. Each strategy's marginals are
therefore rescaled by (Balanced slope / strategy slope) before blending, which equalises
what an average stat bump is worth across strategies while preserving each strategy's
relative player ordering.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from ..constants import (
    END_STATE_AFFORDABILITY_TOLERANCE, MIN_PICKS_FOR_INFERENCE, OPPONENT_FIT_MARGIN,
    PUNT_TEMPERATURE_HIGH, PUNT_TEMPERATURE_LOW, VIABILITY_FIT_WEIGHT,
    VIABILITY_REST_WEIGHT,
)
from ..league.positions import slot_guidance
from ..league.state import DraftState
from ..settings import get_settings
from .imputation import Projection, opponent_weights, project_rosters, top_contributors
from .marginal import MarginalResult, live_contributions, marginal_values
from .numerics import safe_zscore, softmax
from .winprob import (
    category_moments, category_win_probability, matchup_win_probability, negated_mask,
    poisson_binomial_slopes,
)


@dataclass(frozen=True)
class Strategy:
    name: str

    #: Categories this build concedes. Empty for Balanced.
    punts: tuple[str, ...]

    def contested(self, categories: Sequence[str]) -> tuple[str, ...]:
        return tuple(c for c in categories if c not in self.punts)

    def consistent_with(self, locked: Sequence[str]) -> bool:
        """A manual lock keeps only builds whose punt set is a SUPERSET of the lock --
        locking {TO} keeps both Punt TO and Punt FT%+TO."""
        return set(locked) <= set(self.punts)


#: The menu. Single and double punts only: research consensus is to stop at ~3 conceded
#: categories, which this never reaches. MENU CONTENTS ARE A NAMED TUNING KNOB.
#:
#: REWRITTEN FOR 11 CATEGORIES, because punting got roughly seven times stronger. Two
#: conceded of eleven is a far weaker commitment than two of nine, and the measurement
#: says so: greedy 7-man builds scored on real joint weekly outcomes moved from a best
#: single punt of +0.010 (spread 0.137) at nine categories to +0.072 (spread 0.278) at
#: eleven. A menu tuned for the old league understates every build on it.
#:
#: THE ADDITIONS, and why each earns a slot:
#:
#: `Punt FGMI` (+0.058) is the important one. FGMI is ~99% a re-weighting of PTS and FG%
#: rather than new information, so the category exists to tax inefficient volume --
#: conceding it buys back precisely the high-usage scorers it was added to punish.
#:
#: `Punt FG%+FGMI` (+0.049) concedes both directions of the same (FGM, FGA) plane, which
#: makes shot volume free outright. The most coherent double punt available.
#:
#: `Punt PF` and `Punt TO+PF` are the cheap concessions: PF has the second-lowest share
#: of player spread surviving weekly noise (0.612), so it is near a coin flip for
#: everyone and giving it up costs the least of any category.
#:
#: `Punt PTS` is RETIRED. FGMI already cancels ~93% of the points signal, so conceding
#: PTS outright now surrenders a whole category for almost nothing -- it fell out of the
#: top nine builds entirely. It is not "demoted pending evidence"; the evidence is why.
#:
#: NOT ADDED: `Punt REB`, which topped the table at BOTH nine and eleven categories. That
#: makes it a property of this pool's rebounding depth, not a finding about the rule
#: change, and a menu entry would dress up a pool artefact as a strategy.
STRATEGIES: tuple[Strategy, ...] = (
    Strategy("Balanced", ()),
    Strategy("Punt FT%", ("ft_pct",)),
    Strategy("Punt FG%", ("fg_pct",)),
    Strategy("Punt AST", ("ast",)),
    Strategy("Punt 3PM", ("fg3m",)),
    Strategy("Punt TO", ("tov",)),
    Strategy("Punt PF", ("pf",)),
    Strategy("Punt FGMI", ("fgmi",)),
    Strategy("Punt FT%+TO", ("ft_pct", "tov")),
    Strategy("Punt FG%+AST", ("fg_pct", "ast")),
    Strategy("Punt FG%+FGMI", ("fg_pct", "fgmi")),
    Strategy("Punt TO+PF", ("tov", "pf")),
)

BALANCED = STRATEGIES[0]


@dataclass(frozen=True)
class StrategyStanding:
    """One build's viability, its three components, and its blend weight."""

    strategy: Strategy

    #: The three z-scored components (raw values, before z-scoring).
    roster_fit: float
    supply: float
    contestedness: float

    #: Weighted combination of the z-scored components.
    viability: float

    #: Share of the blend, after the temperature-annealed softmax.
    weight: float

    #: Balanced slope / this strategy's slope. Multiplies this strategy's marginals.
    normalization: float


@dataclass(frozen=True)
class PuntEnsemble:
    standings: tuple[StrategyStanding, ...]

    #: Pool indices the marginal columns correspond to.
    candidates: tuple[int, ...]

    #: (n_strategies, n_candidates) slope-NORMALISED marginals. Section 6 says to expose
    #: these rather than the raw ones, so the UI can show "strong Punt-FT% target / weak
    #: Balanced" chips per player instead of a silent bend.
    normalized: np.ndarray

    #: (n_candidates,) the blended value the board is priced with.
    blended: np.ndarray

    #: Softmax temperature actually used, for display.
    temperature: float

    #: The underlying marginals, kept so the board can say WHY a value is zero and how
    #: much the builds disagreed about it. Diagnostics only -- see `strategy_sensitivity`
    #: in `pricing/live.py`, which is displayed and deliberately never priced.
    marginals: MarginalResult | None = None

    def strategy_sensitivity(self) -> np.ndarray:
        """(n_candidates,) weight-weighted SD of the per-build marginal, `sqrt(sum_s
        w_s (D_s - Dbar)^2)`.

        A blended value near zero has two completely different causes: every build agrees
        the player adds nothing, or the builds disagree violently and their weighted mean
        happens to cancel. Phase 10's audit found OG Anunoby at -0.00004 against a
        cross-build SD of 0.053 -- a number that reads as "no signal" and actually means
        "this pick decides your build".

        NOT PRICED, on purpose. Finding 12 already measured what happens when strategy
        dispersion is turned into a premium: pricing each player at their best punt build
        makes the board incoherent. This is a caveat on a number, not a component of it.
        """
        if self.marginals is None or not len(self.candidates):
            return np.zeros(len(self.candidates))
        weights = np.array([s.weight for s in self.standings])
        spread = self.normalized - self.blended[None, :]
        return np.sqrt(weights @ (spread ** 2))

    def leader(self) -> StrategyStanding:
        return max(self.standings, key=lambda s: s.weight)

    def by_name(self) -> Mapping[str, StrategyStanding]:
        return {s.strategy.name: s for s in self.standings}


def punt_ensemble(
    board,
    state: DraftState,
    team: str,
    candidates: Sequence[int],
    *,
    locked: Sequence[str] = (),
    menu: Sequence[Strategy] = STRATEGIES,
    projection: Projection | None = None,
) -> PuntEnsemble:
    """Score every build, normalise its marginals, and blend them into one board."""
    projection = projection or project_rosters(board, state)
    candidates = tuple(candidates)

    # A manual lock and the ensemble are the SAME mechanism -- the lock is a hard filter
    # on the menu, not a separate override path layered on top.
    active = tuple(s for s in menu if s.consistent_with(locked))
    if not active:
        raise ValueError(
            f"no strategy in the menu concedes all of {sorted(locked)}; "
            f"menu punts: {[s.punts for s in menu]}"
        )

    result = marginal_values(
        board, state, team, candidates,
        excluded=[s.punts for s in active], projection=projection,
    )

    normalization = slope_normalization(board, projection, team, active)
    normalized = result.values * normalization[:, None]

    fit = np.array([
        _roster_fit(board, state, team, s, projection) for s in active
    ])
    supply = np.array([_remaining_supply(board, state, s) for s in active])
    contested = np.array([
        _opponent_contestedness(board, projection, team, s) for s in active
    ])

    viability = (
        VIABILITY_FIT_WEIGHT * safe_zscore(fit)
        + VIABILITY_REST_WEIGHT * safe_zscore(supply)
        + VIABILITY_REST_WEIGHT * safe_zscore(contested)
    )

    temperature = blend_temperature(state.fill_fraction())
    weights = softmax(viability / temperature)

    standings = tuple(
        StrategyStanding(
            strategy=s,
            roster_fit=float(fit[i]),
            supply=float(supply[i]),
            contestedness=float(contested[i]),
            viability=float(viability[i]),
            weight=float(weights[i]),
            normalization=float(normalization[i]),
        )
        for i, s in enumerate(active)
    )
    return PuntEnsemble(
        standings=standings,
        candidates=candidates,
        normalized=normalized,
        blended=weights @ normalized if len(candidates) else np.zeros(0),
        temperature=temperature,
        marginals=result,
    )


def blend_temperature(fill_fraction: float) -> float:
    """Linear anneal from HIGH at an empty board to LOW at a full one.

    High temperature early makes the blend near-uniform: you do not know your build yet,
    so the board stays balanced. Low temperature late concentrates on the leading
    build(s), as the board sharpens. Both endpoints are explicitly un-derived knobs.
    """
    fill = min(1.0, max(0.0, fill_fraction))
    return PUNT_TEMPERATURE_HIGH + (PUNT_TEMPERATURE_LOW - PUNT_TEMPERATURE_HIGH) * fill


# -- component 1: roster fit, at a strategy-consistent END STATE ----------------

def _roster_fit(
    board, state: DraftState, team: str, strategy: Strategy, projection: Projection
) -> float:
    """P(>=6 of contested) if you COMMIT to this build and finish the draft with it.

    Landmine 6 in one function. Evaluating the current roster with punts zeroed is
    mechanically anti-punt; the upside of a punt lives entirely in the picks you have not
    made yet, so the roster has to be completed in a way that is consistent with the
    build before the question means anything.
    """
    layout = live_contributions(board)
    opponents = projection.opponents_of(team)
    if not opponents:
        return 0.0

    roster = _end_state_roster(board, state, team, strategy)
    lineup = top_contributors(
        roster, board.scored.baseline_value, get_settings().contributors
    )

    mine = layout.totals(lineup)
    theirs = np.stack([layout.totals(o.lineup) for o in opponents])
    mu_a, var_a = category_moments(mine, layout)
    mu_b, var_b = category_moments(theirs, layout)

    p = category_win_probability(
        mu_a, var_a, mu_b, var_b, negated_mask(layout.categories)
    )
    mask = np.array([c in set(strategy.punts) for c in layout.categories], dtype=bool)
    weights = opponent_weights(np.array([o.strength for o in opponents]))
    return float((matchup_win_probability(p, mask) * weights).sum())


def _end_state_roster(
    board, state: DraftState, team: str, strategy: Strategy
) -> tuple[int, ...]:
    """Actual picks, plus the best AFFORDABLE undrafted players for this build.

    "Affordable" matters: without a budget ceiling every build would report the end state
    it could reach with unlimited money, which is the same end state for all of them.
    Fills are capped at `tolerance x` the slot's equal budget share at the frozen rate.

    Falls back to a nearest-value stand-in when the build runs out of affordable fits --
    which is itself signal rather than a failure. A build with no affordable talent left
    converges to the generic roster and stops out-scoring anyone, which is exactly what
    should happen to a build whose players have all been bought.
    """
    settings = get_settings()
    players = board.pool.players
    index_by_id = board.scored.index_by_id()
    price = board.market_price

    drafted = {index_by_id[pid] for pid in state.drafted_ids if pid in index_by_id}
    roster_state = state.team(team)
    real = tuple(
        index_by_id[p.person_id] for p in roster_state.purchases
        if p.person_id in index_by_id
    )

    contested = strategy.contested(board.scored.categories)
    columns = [board.scored.category_index(c) for c in contested]
    build_score = board.scored.gscores[:, columns].sum(axis=1)

    taken = set(real) | drafted
    chosen: list[int] = []
    budget_left = float(roster_state.budget_remaining)

    for slot in range(roster_state.unfilled):
        slots_left = roster_state.unfilled - slot
        target = max(
            float(settings.min_bid),
            (budget_left - settings.min_bid * (slots_left - 1)) / slots_left,
        )
        ceiling = target * END_STATE_AFFORDABILITY_TOLERANCE
        guidance = slot_guidance(
            [players[i].positions for i in (*real, *chosen)], slots_left
        )

        pick = _best_affordable(
            build_score, price, ceiling, taken, guidance, players, len(board.scored)
        )
        if pick is None:
            break
        chosen.append(pick)
        taken.add(pick)
        budget_left = max(0.0, budget_left - float(price[pick]))

    return real + tuple(chosen)


def _best_affordable(
    build_score: np.ndarray,
    price: np.ndarray,
    ceiling: float,
    taken: set[int],
    guidance,
    players,
    n_players: int,
) -> int | None:
    """Highest build-relevant G-score among players at or under the price ceiling."""
    affordable = np.flatnonzero(price <= ceiling)
    if affordable.size == 0:
        return None
    order = affordable[np.argsort(-build_score[affordable], kind="stable")]

    for enforce_positions in (True, False):
        for index in order:
            candidate = int(index)
            if candidate in taken:
                continue
            if enforce_positions and not guidance.accepts(players[candidate].positions):
                continue
            return candidate
    return None


# -- component 2: remaining supply ---------------------------------------------

def _remaining_supply(board, state: DraftState, strategy: Strategy) -> float:
    """Build-relevant G-score still sitting on the board.

    Restricted to rosterable-tier players (VOR > 0) and to POSITIVE per-category scores:
    a player who is bad at a category does not reduce the supply of players who are good
    at it.
    """
    index_by_id = board.scored.index_by_id()
    drafted = {index_by_id[pid] for pid in state.drafted_ids if pid in index_by_id}

    available = np.array([
        i for i in range(len(board.scored))
        if i not in drafted and board.replacement.vor[i] > 0
    ], dtype=int)
    if available.size == 0:
        return 0.0

    columns = [
        board.scored.category_index(c)
        for c in strategy.contested(board.scored.categories)
    ]
    if not columns:
        return 0.0
    return float(np.clip(board.scored.gscores[np.ix_(available, columns)], 0, None).sum())


# -- component 3: opponent contestedness ---------------------------------------

def _opponent_contestedness(
    board, projection: Projection, team: str, strategy: Strategy
) -> float:
    """How weak the TOP teams are in the categories this build contests.

    Each category's projected team mean is z-scored across all 16 teams, so PTS and BLK
    compare like-for-like rather than PTS dominating on raw magnitude. The result is
    NEGATED: a high score means the top teams are weak where you intend to fight, which
    is an opportunity.
    """
    layout = live_contributions(board)
    names = list(projection.teams)
    totals = np.stack([layout.totals(projection.teams[n].lineup) for n in names])
    mu, _ = category_moments(totals, layout)

    # safe_zscore is load-bearing here: at pick 0 all 16 projected teams are bitwise
    # identical, and a plain `spread > 0` guard passes on ~1e-14 reduction dust, which
    # would turn noise into +/-1 z-scores feeding viability at weight 0.15.
    z = safe_zscore(mu, axis=0)
    # Fewer turnovers is better, so flip TO before "high z" can mean "strong".
    z = np.where(negated_mask(layout.categories), -z, z)

    contested = set(strategy.contested(layout.categories))
    columns = [i for i, c in enumerate(layout.categories) if c in contested]
    if not columns:
        return 0.0

    opponents = projection.opponents_of(team)
    if not opponents:
        return 0.0
    weights = opponent_weights(np.array([o.strength for o in opponents]))
    rows = [names.index(o.name) for o in opponents]

    return float(-(z[np.ix_(rows, columns)].mean(axis=1) * weights).sum())


# -- slope normalisation (landmine 5) ------------------------------------------

def slope_normalization(
    board, projection: Projection, team: str, menu: Sequence[Strategy]
) -> np.ndarray:
    """(n_strategies,) Balanced slope / strategy slope, at your CURRENT projected roster.

        slope(s) = sum over contested c of  top-weighted  dP(>=6)/dp_c

    with `dP(>=6 of 11)/dp_c = P(exactly 5 of the OTHER 10)`. It measures what one unit of
    category improvement is worth under this build. Conceding categories flattens the
    tail, so a punt build's slope is smaller and its raw marginals are on a smaller
    scale; dividing it out equalises the LEVEL across builds while leaving each build's
    relative player ordering untouched.

    First-order, and the spec says so: the slope proxy is a legitimate candidate for
    refinement. What it is NOT is a free parameter -- the measured factors sit in a
    ~0.66-1.11 band with no runaway inflation, which a test pins.
    """
    layout = live_contributions(board)
    opponents = projection.opponents_of(team)
    if not opponents:
        return np.ones(len(menu))

    mine = layout.totals(projection.teams[team].lineup)
    theirs = np.stack([layout.totals(o.lineup) for o in opponents])
    mu_a, var_a = category_moments(mine, layout)
    mu_b, var_b = category_moments(theirs, layout)
    p = category_win_probability(
        mu_a, var_a, mu_b, var_b, negated_mask(layout.categories)
    )
    weights = opponent_weights(np.array([o.strength for o in opponents]))

    slopes = np.empty(len(menu))
    for i, strategy in enumerate(menu):
        mask = np.array(
            [c in set(strategy.punts) for c in layout.categories], dtype=bool
        )
        # Slopes are evaluated at the strategy's OWN probabilities -- with the punted
        # categories zeroed -- because that is the landscape those marginals were
        # computed on. Using the unpunted p here would measure the wrong curve.
        masked = np.where(mask, 0.0, p)
        per_category = poisson_binomial_slopes(masked)
        contested_slope = np.where(mask, 0.0, per_category).sum(axis=-1)
        slopes[i] = float(contested_slope @ weights)

    balanced_slope = slopes[0] if menu and menu[0] is BALANCED else _balanced_slope(
        p, weights, layout
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        factors = np.where(slopes > 0, balanced_slope / np.where(slopes > 0, slopes, 1.0), 1.0)
    return factors


def _balanced_slope(p: np.ndarray, weights: np.ndarray, layout) -> float:
    """Balanced's slope, for when a lock has filtered Balanced out of the menu.

    The anchor has to stay Balanced even then: it is the scale every OTHER team in the
    league is priced with, so normalising to a surviving punt build instead would bend
    the whole board relative to the room.
    """
    return float(poisson_binomial_slopes(p).sum(axis=-1) @ weights)


# -- opponent build inference --------------------------------------------------

def infer_opponent_strategy(
    board, state: DraftState, team: str, *, menu: Sequence[Strategy] = STRATEGIES
) -> Strategy:
    """Guess which build an opponent is drafting, from their REAL picks only.

    Never from imputed stand-ins: those are generic by construction and would wash the
    signal out completely. Requires a few real picks plus a clear margin over Balanced
    before crowning anything, because an early roster looks like every build at once.

    Pricing opponents as Balanced forever is wrong late in a draft -- a team that has
    visibly conceded free throws will not bid like a team that has not.
    """
    index_by_id = board.scored.index_by_id()
    real = [
        index_by_id[p.person_id] for p in state.team(team).purchases
        if p.person_id in index_by_id
    ]
    if len(real) < MIN_PICKS_FOR_INFERENCE:
        return BALANCED

    totals = board.scored.gscores[real].sum(axis=0)
    categories = board.scored.categories

    def contested_total(strategy: Strategy) -> float:
        return float(sum(
            totals[categories.index(c)] for c in strategy.contested(categories)
        ))

    balanced_total = contested_total(BALANCED)
    ranked = sorted(
        (s for s in menu if s.punts),
        key=lambda s: -contested_total(s),
    )
    if not ranked:
        return BALANCED

    best = ranked[0]
    # Dropping a category can only raise the contested sum when that category is a
    # NEGATIVE contribution -- i.e. exactly where the opponent is weak. The margin stops
    # a marginally-negative category from crowning a build on noise.
    if contested_total(best) - balanced_total >= OPPONENT_FIT_MARGIN:
        return best
    return BALANCED


