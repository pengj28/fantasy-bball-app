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
finished ~14th of 16 with $150 unspent doing exactly this. Each strategy's marginals are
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

    #: Categories whose PRESENCE in the scored set makes this build incoherent, as
    #: opposed to merely weak. Empty for almost every build; see `Punt PTS`.
    incoherent_with: tuple[str, ...] = ()

    def contested(self, categories: Sequence[str]) -> tuple[str, ...]:
        return tuple(c for c in categories if c not in self.punts)

    def consistent_with(self, locked: Sequence[str]) -> bool:
        """A manual lock keeps only builds whose punt set is a SUPERSET of the lock --
        locking {TO} keeps both Punt TO and Punt FT%+TO."""
        return set(locked) <= set(self.punts)

    def available_under(self, categories: Sequence[str]) -> bool:
        """Is this build meaningful in a league scoring exactly `categories`?

        Two ways to fail, and they are different failures:

        1. It concedes something the league does not score. `Punt PF` in a league with no
           foul category contests all nine -- it IS Balanced, under another name, and
           leaving it in the menu is not harmless. Two identical builds split the
           viability softmax between them, so Balanced's blend weight is halved by a
           duplicate of itself and every price shifts. The menu is filtered rather than
           trimmed by hand because the category set is a runtime setting.

        2. Another scored category cancels the one it concedes, which is `incoherent_with`.
        """
        active = set(categories)
        return set(self.punts) <= active and not (set(self.incoherent_with) & active)


#: The menu. Single and double punts only: research consensus is to stop at ~3 conceded
#: categories, which this never reaches. MENU CONTENTS ARE A NAMED TUNING KNOB.
#:
#: THIS IS THE SUPERSET, NOT THE ACTIVE MENU. `available_under` filters it to the builds
#: that mean something in the league as currently configured, at call time, and
#: `punt_ensemble` does that filtering on every call. The entries that concede `pf` or
#: `fgmi` are therefore inert while the league scores nine categories, and they are kept
#: for the same reason the PF rate table is kept: the league ran eleven categories from
#: 2026-09-18 to 2026-09-22 and could again, and a menu rebuilt from memory afterwards
#: would lose the measurements below.
#:
#: WHAT PUNTING IS WORTH DEPENDS ENORMOUSLY ON THE CATEGORY COUNT, which is the single
#: most important thing on this page. Greedy builds scored on real joint weekly outcomes
#: moved from a best single punt of +0.010 (spread 0.137) at nine categories to +0.072
#: (spread 0.278) at eleven -- roughly SEVEN TIMES stronger. Two conceded of eleven is a
#: far weaker commitment than two of nine. Back at nine, punting is a marginal edge
#: again, and the ensemble's job is correspondingly closer to "stay balanced, tilt a
#: little" than "pick a lane". `backend/scripts/check_punt_menu.py` re-measures this
#: under whatever the league currently scores; do not carry a number across a rule change.
#:
#: NINE-CATEGORY ENTRIES. Six singles and two doubles, the menu this project ran before
#: the eleven-category detour. `Punt FT%+TO` and `Punt FG%+AST` are the two doubles that
#: name real archetypes -- the Giannis/Simmons build and the big-man build.
#:
#: ELEVEN-CATEGORY ENTRIES, inert at nine:
#:
#: `Punt FGMI` (+0.058) is the important one. FGMI is ~99% a re-weighting of PTS and FG%
#: rather than new information, so the category exists to tax inefficient volume --
#: conceding it buys back precisely the high-usage scorers it was added to punish.
#:
#: `Punt FG%+FGMI` (+0.049) concedes both directions of the same (FGM, FGA) plane, which
#: makes shot volume free outright. The most coherent double punt available at eleven.
#:
#: `Punt PF` and `Punt TO+PF` are the cheap concessions: PF has the second-lowest share
#: of player spread surviving weekly noise (0.612), so it is near a coin flip for
#: everyone and giving it up costs the least of any category.
#:
#: ADDED 2026-09-28: `Punt REB`. It was kept off for
#: a year on the argument that it topped the table at BOTH nine and eleven categories, so
#: it was a property of this pool's rebounding depth rather than a finding about any rule
#: change, and a menu entry would dress up a pool artefact as a strategy.
#:
#: That argument is now the weaker one, for two reasons. A second-opinion review pointed
#: out that pool-specificity is not disqualifying for a helper built for THIS pool and
#: THIS draft -- the tool does not have to generalise, it has to be right once. And at the
#: live 20x7 shape it clears the menu's own bar rather than merely scoring well:
#: **+0.0935, 95% CI [+0.0600, +0.1270], sd 0.0746** -- second of eleven builds, the only
#: non-menu build whose interval sits entirely above zero AND whose mean exceeds its own
#: sd. Five of the seven shipped builds score below it.
#:
#: THE A/B SAYS IT COSTS NOTHING, which is the only question the harness can answer here.
#: N=200 paired at 20x7, same seeds, same room, only the menu differing: **+0.0003, 95% CI
#: [-0.0087, +0.0093]**, control seat +0.0000 bitwise. Legality +2.5pp [-4.1, +9.1], rank
#: -0.185 [-0.71, +0.34], spend +$0.48 [-0.66, +1.62] -- every axis straddles zero. It
#: changed which seven players were bought in **174 of 200 drafts** and changed the result
#: in none of them. At SEM 0.0046 an effect would have to be ~0.02 to surface at all, so
#: read the straddle as "below the instrument's resolution", not as "no effect".
#:
#: SO MEMBERSHIP IS DECIDED BY THE TABLE, NOT THE A/B, and that is the same order the
#: 2026-09-23 removals used: the standalone intervals convicted `Punt FG%` and `Punt AST`
#: and the A/B arrived afterwards as confirmation. On the table's own rule this build earns
#: a slot and five shipped builds do not, and the only argument ever offered against it was
#: the pool-artefact one, which is an argument rather than a measurement.
#:
#: READ THE SD BEFORE TRUSTING THE MEAN, AND THIS IS THE STANDING WORRY. At 0.0746 it is
#: the second most draft-position dependent build measured, passing the sd rule by a ratio
#: of 1.25 where `Punt FT%` passes by 3.5. "Large but fragile" is exactly the shape that
#: rule exists to be suspicious of, and there is a MECHANISM behind the worry rather than
#: just a number: the viability score reads roster fit, remaining supply and
#: contestedness, and NOTHING about draft position -- so the blend cannot discount a build
#: whose value is seat-dependent, and the operator drafts from exactly one seat. Section
#: 20.14 also measured that CONCENTRATING the menu was worth +0.0114, so adding a build
#: spends softmax mass and a good build is not automatically a good menu entry.
#:
#: REVERTING IS ONE LINE. If the seat turns out to be one where rebounding is deep, or if
#: a later measurement convicts it, delete the entry below and the assertion in
#: `test_punt.py` that pins it.
#:
#: REMOVED 2026-09-23, and this is the record of it because the entries are gone from the
#: tuple below: `Punt FG%` and `Punt AST`. `check_punt_menu.py --rotations 16 --weeks 4000`
#: -- every seat in a sixteen-team league measured exactly once -- put them at **-0.0183,
#: 95% CI [-0.0335, -0.0030]** and **-0.0296, 95% CI [-0.0441, -0.0151]** against the
#: Balanced field at nine categories and seven roster spots. Both intervals lie ENTIRELY
#: BELOW ZERO. They are not marginal entries, they are builds that lose to Balanced
#: robustly across every draft position, and a menu is finite softmax mass.
#:
#: RE-MEASURED AT 20x7 ON 2026-09-28, and the two removals did NOT age the same way.
#: `--rotations 20 --weeks 4000`, every seat in the twenty-team league sampled exactly
#: once:
#:
#:   * `Punt AST` **-0.0207, 95% CI [-0.0374, -0.0040]** -- still entirely below zero, at
#:     a second league shape. The removal is confirmed rather than inherited.
#:   * `Punt FG%` **+0.0180, 95% CI [+0.0027, +0.0334]** -- the sign FLIPPED. At 16x7 it
#:     was convicted; at 20x7 it beats the Balanced field. It stays off the menu anyway,
#:     because it fails the menu's own sd rule (0.0180 against sd 0.0341) and "earns a
#:     slot" is a higher bar than "beats the field" -- but the reason it is off has
#:     changed from convicted to unproven, and that distinction is the entry.
#:
#: This also answers something the review asked for without needing the experiment it
#: proposed. The 2026-09-23 A/B measured the two removals TOGETHER and therefore
#: established only that removing both helped; the review asked for a 2x2 to attribute it.
#: The standalone numbers now disagree in SIGN for one of the two at the live shape, so the
#: two removals were never equivalent and a 2x2 at 16x7 would have been answering a
#: question about a league that no longer exists.
#:
#: Three other entries fail the menu's own sd rule at that precision -- `Punt PTS`
#: (+0.0169), `Punt TO` (+0.0087), `Punt FG%+AST` (-0.0015) -- and all three keep their
#: places, because an interval straddling zero is not a conviction and section 19.12's
#: rule cuts both ways. Only the two the evidence convicts were dropped, so the A/B has
#: one thing in it.
#:
#: AT 20x7 NO SHIPPED BUILD IS CONVICTED, which is why this round removes nothing. Every
#: entry on the menu has an interval entirely above zero: `Punt FT%` +0.1065, `Punt TO`
#: +0.0861, `Punt FT%+TO` +0.0574, `Punt 3PM` +0.0416, `Punt PTS` +0.0324, `Punt FG%+AST`
#: +0.0149. The weakest two fail the sd rule and keep their places for the reason above.
#: `Punt BLK` (+0.0283) and `Punt STL` (-0.0417) both straddle zero and stay off.
#:
#: THE MEASUREMENT IS NINE-CATEGORY. Punting is roughly seven times stronger at eleven
#: (see above), so these two are retired on evidence about the league as it is scored
#: today, not shown to be bad in general. If the league re-adds PF and FGMI, re-measure
#: them before reinstating and before assuming they stay out -- that is the same standing
#: instruction the eleven-category entries above carry in the other direction.
STRATEGIES: tuple[Strategy, ...] = (
    Strategy("Balanced", ()),
    Strategy("Punt FT%", ("ft_pct",)),
    Strategy("Punt 3PM", ("fg3m",)),
    Strategy("Punt TO", ("tov",)),
    # Added 2026-09-28. Second of eleven at the live 20x7 shape and the only non-menu
    # build clearing both the CI and the sd rule. The A/B is delta-neutral, so this is not
    # a win-rate improvement -- see the block above for why the table decides it anyway,
    # and for the sd worry that would take it back out.
    Strategy("Punt REB", ("reb",)),
    # Coherent at nine, incoherent at eleven, and the difference is measured rather than
    # assumed. With FGMI scored, conceding PTS surrenders a whole category for almost
    # nothing -- FGMI already cancels ~93% of the points signal, and the build fell out
    # of the top nine entirely. Without FGMI, PTS carries its full weight and punting it
    # is an ordinary build again. `incoherent_with` is what stops a category-set edit
    # from silently reinstating a build the evidence retired.
    Strategy("Punt PTS", ("pts",), incoherent_with=("fgmi",)),
    Strategy("Punt PF", ("pf",)),
    Strategy("Punt FGMI", ("fgmi",)),
    Strategy("Punt FT%+TO", ("ft_pct", "tov")),
    Strategy("Punt FG%+AST", ("fg_pct", "ast")),
    Strategy("Punt FG%+FGMI", ("fg_pct", "fgmi")),
    Strategy("Punt TO+PF", ("tov", "pf")),
)


def active_menu(
    menu: Sequence[Strategy] = STRATEGIES,
    categories: Sequence[str] | None = None,
) -> tuple[Strategy, ...]:
    """`menu` restricted to builds that mean something under the live category set.

    Read at CALL time, like every other league setting -- a menu captured at import would
    survive a Settings-tab category edit and quietly price a league that no longer exists.
    """
    categories = tuple(categories if categories is not None else get_settings().categories)
    return tuple(s for s in menu if s.available_under(categories))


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

    # Two filters, in this order, and the order matters for the error message.
    #
    # First the CATEGORY set: a build conceding something the league does not score is a
    # duplicate of Balanced and would split the viability softmax with it (see
    # `available_under`). Doing this here rather than at import is the settings rule --
    # the league changed its category set twice in five days and the menu followed both
    # times without a restart.
    #
    # Then the manual LOCK, which is the same mechanism rather than an override layered
    # on top: locking {TO} keeps Punt TO and Punt FT%+TO and discards the rest.
    available = active_menu(menu)
    active = tuple(s for s in available if s.consistent_with(locked))
    if not active:
        raise ValueError(
            f"no strategy in the menu concedes all of {sorted(locked)} under the "
            f"{len(get_settings().categories)} active categories; "
            f"available punts: {[s.punts for s in available]}"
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
    # `active`: an IR'd body cannot help a build, and the slot he leaves open is one this
    # end-state fill has to cover -- `roster_state.unfilled` already counts it.
    real = tuple(
        index_by_id[p.person_id] for p in roster_state.active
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

    Each category's projected team mean is z-scored across every team in the league, so
    PTS and BLK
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
    board, state: DraftState, team: str, *, menu: Sequence[Strategy] | None = None
) -> Strategy:
    """Guess which build an opponent is drafting, from their REAL picks only.

    Never from imputed stand-ins: those are generic by construction and would wash the
    signal out completely. Requires a few real picks plus a clear margin over Balanced
    before crowning anything, because an early roster looks like every build at once.

    Pricing opponents as Balanced forever is wrong late in a draft -- a team that has
    visibly conceded free throws will not bid like a team that has not.

    `menu=None` means `active_menu()`, READ HERE AND NOT CAPTURED. It used to default to
    the raw `STRATEGIES` superset, and that was a bug hiding behind sort stability. At
    nine categories `Punt FG%+FGMI` concedes exactly what `Punt FG%` concedes, because
    `contested()` cannot subtract a category the league does not score -- so the two tie
    on every roster, `sorted` is stable, and the scored one always won. Deleting
    `Punt FG%` from the menu (section 20.14) handed the tie to the eleven-category twin,
    which then passed `fgmi` to `exclusion_masks` and raised. The duplicate pairs at nine
    are (`Punt FG%`, `Punt FG%+FGMI`), (`Punt TO`, `Punt TO+PF`) and (`Balanced`,
    `Punt PF`, `Punt FGMI`); filtering is what invariant 13 is about, and this call site
    was skipping it.
    """
    index_by_id = board.scored.index_by_id()
    real = [
        index_by_id[p.person_id] for p in state.team(team).active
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
        (s for s in (active_menu() if menu is None else menu) if s.punts),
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


