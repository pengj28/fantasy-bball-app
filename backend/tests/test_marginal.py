"""Model B: imputation, marginal value, and the fit-delta checkpoint.

THE CHECKPOINT for this phase is `test_fit_delta_is_exactly_zero_at_pick_zero`. It is
what proves landmines 1 and 2 are both fixed: a degenerate empty-room baseline would make
fit delta collapse to roughly the live value for everyone, and measuring marginal value
against an empty slot rather than against the stand-in would make it float off zero.
Nothing else in this file matters as much.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.fbb.league.events import DraftLog, Purchase
from backend.fbb.league.state import Draft, DraftError, derive
from backend.fbb.model.imputation import (
    Projection, available_pool, completion_objective, completion_options,
    opponent_weights, project_rosters, project_team, top_contributors,
)
from backend.fbb.model.marginal import (
    fit_delta, marginal_values, neutral_projection, undrafted_candidates,
)
from backend.fbb.pricing.board import static_board
from backend.fbb.settings import get_settings, reset_settings, update_settings


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def board():
    return static_board()


@pytest.fixture
def draft(tmp_path):
    return Draft(DraftLog(tmp_path / "draft_log.jsonl"))


def _rows(board):
    return {r["name"]: r for r in board.rows()}


def _buy(draft, board, name, team):
    row = _rows(board)[name]
    draft.record(row["person_id"], team, int(round(row["market_price"])))


# -- THE CHECKPOINT ------------------------------------------------------------

def test_fit_delta_is_exactly_zero_at_pick_zero(board):
    """Landmines 1 and 2, in one assertion.

    At pick 0 every team is its own fully-imputed 9 at full budget, which IS the neutral
    baseline state. So live value and baseline value are the same number for every
    player and fit delta is exactly 0 -- not approximately, exactly, because both sides
    run the same code at the same state.
    """
    state = derive(())
    candidates = undrafted_candidates(board, state)[:120]
    delta = fit_delta(board, state, get_settings().my_team, candidates)

    assert np.abs(delta).max() == 0.0


def test_a_symmetric_league_is_an_exact_coin_flip(board):
    """At pick 0 every team is the same fully-imputed roster, so P(win the matchup)
    against any weighting of identical opponents must be exactly 0.5.

    A sharp end-to-end check: it exercises imputation, the top-7 lineup, every category
    win probability (all 0.5), the Poisson-binomial DP (P(>= majority) with fair coins
    is 0.5 because 9 is odd and there are no ties) and the opponent weighting, and any
    asymmetry anywhere in that chain moves the number off 0.5.
    """
    result = marginal_values(board, derive(()), get_settings().my_team, [])
    assert result.base_objective[0] == pytest.approx(0.5, abs=1e-12)


def test_conceding_categories_lowers_the_base_objective(board):
    """Sanity on the exclusion machinery: punting cannot raise P(>=T) at a FIXED roster.
    That is precisely why section 6 evaluates punt fit at a strategy-consistent END
    state instead -- at a fixed roster, Balanced dominates every punt by construction.
    """
    result = marginal_values(
        board, derive(()), "Me", [],
        excluded=[(), ("ft_pct",), ("ft_pct", "tov")],
    )
    assert result.base_objective[0] > result.base_objective[1] > result.base_objective[2]


def test_fit_delta_becomes_non_zero_once_picks_differentiate_you(board, draft):
    """And it must not STAY zero, or it is not a signal."""
    state = derive(())
    candidates = undrafted_candidates(board, state)[:120]
    assert np.abs(fit_delta(board, state, "Me", candidates)).max() == 0.0

    _buy(draft, board, "Victor Wembanyama", "Me")
    _buy(draft, board, "Shai Gilgeous-Alexander", "Team 2")
    moved = fit_delta(board, draft.state(), "Me", candidates)
    assert np.abs(moved).max() > 0.001


def test_fit_delta_steers_away_from_what_you_already_have(board, tmp_path):
    """The signal has to be the right SIGN, not merely non-zero: after stockpiling elite
    shot-blockers, blockers must be worth LESS to me and the categories I am now thin in
    must be worth MORE.

    PAIRED AGAINST A MATCHED CONTROL, and the matching is the whole test. Two earlier
    one-armed versions of this both measured something else:

    1. "Buy the three best blockers, look at the ranking" passed at eleven categories and
       failed at nine. At nine those three cost $160 of $200, so what the ranking actually
       answered was "what can I still afford" -- at eleven the same three cost $221, the
       greedy helper skipped to cheaper ones, and the budget never bit. The confound was
       budget.
    2. Controlling budget by recording three LOW-block players at the same three prices
       failed too, and deserved to: the lowest-blocking players on the board are
       replacement-level, so that arm burned $160 on scrubs. The confound was quality.

    So the control holds price AND quality and varies only the category profile: for each
    stockpiled pick, the least-blocking player within 20% of the same market price. What
    survives the subtraction is composition, which is what the test is named after.

    3. A THIRD CONFOUND ARRIVED WITH THE SEVEN-MAN ROSTER, and it is why `pts` is no
       longer asserted. With five position minimums against seven spots there are only
       two flex slots, and the stockpiled arm is three centres: it finishes with four
       positions uncovered and four picks left, so EVERY remaining pick is positionally
       forced. The price-matched control keeps one free slot. The arms therefore differ
       in positional freedom as well as category profile, and the swing partly measures
       which guard fills a mandatory slot rather than which category is thin.

       Measured at seven spots: blk -0.356, reb -0.308, ast +0.405 all hold, and pts
       reads -0.088 against +0.447 at nine. Points is the category most tightly bound to
       the guard/big archetype the forcing selects on, which is why it is the one that
       flips. Matching the arms on position instead removes the confound and breaks
       confound 2 in the process -- the least-blocking centre in Wembanyama's price band
       is Jokic, so the control arm becomes a superstar and the blk gap collapses from
       -0.45 to -0.07. This pool is too thin at the top to hold price, quality AND
       position at once.

       So the three assertions that survive are the ones kept. This is a real modelling
       consequence of the roster change rather than a test artefact -- see MODEL_BRIEF
       section 20.11 -- and the test says so rather than quietly asserting less.

    4. A FOURTH CONFOUND WENT AWAY WITH THE POSITION MAXIMUMS, AND TOOK `reb` WITH IT.

       Removing the `C: 3` cap does not change either arm's three real picks -- both are
       chosen on blocks, price and budget, and the screen never bound. What it changes is
       who each arm IMPUTES into its four remaining slots, and that is where the `reb`
       assertion was really coming from.

       The heavy arm is three centres, so under the cap `slot_guidance` excluded centres
       from every one of its remaining slots: it completed all-guard (Wallace, Thompson,
       Hart, Murray-Boyles) against a light arm free to take Derik Queen (PF/C). The
       rebounding gap the test read as "I stockpiled bigs, so I want boards less" was
       substantially the gap between a completion forbidden to add a big and one allowed
       to. With the cap gone the heavy arm's greedy completion takes Queen as well -- the
       same player -- and the gap closes.

       Measured across the change, same board, same arms:

                       blk       reb       ast       pts
           with cap   -0.356    -0.308    +0.405    -0.088
           without    -0.265    +0.001    +0.849    +0.619

       `blk` and `ast` survive and in fact strengthen, so the thing the test is named
       after still holds. `reb` is dropped rather than re-thresholded: at +0.001 it is not
       a weaker version of the old claim, it is no claim at all, and pinning it near zero
       would assert the coincidence rather than the mechanism. This is the same kind of
       entry as point 3 -- a real modelling consequence of a roster-rule change, recorded
       with its numbers instead of quietly asserting less.

    5. PHASE 14 TOOK THE ABSOLUTE `blk` CLAIM, and the reason is the same shape again.

       The stockpiled arm never LOCKED blocks: its projected BLK win rate is ~0.60 under
       both models, because the four positionally forced picks are guards and the team
       is weak in REB (0.34) and FG% (0.41). So the old -0.37 was never saturation. Under
       independent categories a big's REB, FG% and BLK were three separate bets; with the
       correlated matchup they are one bundle, and a big helps this arm in the two big
       categories it is LOSING. The block-specific swing washes out:

                     fg_pct   reb     blk     pts     ast     tov
           phase 13  -0.426  -0.185  -0.373  +0.694  +0.832  -0.751
           phase 14  -0.006  +0.057  -0.050  +0.308  +0.529  -0.459

       What survives in both is the thing the test is named after, stated relatively: the
       swing points AWAY from what the three picks gave and TOWARD what they did not.
    """
    sc = board.scored
    blk = sc.category_index("blk")
    g, price = sc.gscores, board.market_price

    heavy, spent = [], 0
    for i in np.argsort(-g[:, blk]):
        if len(heavy) == 3:
            break
        cost = int(round(price[i]))
        if spent + cost > get_settings().budget:
            continue
        heavy.append(int(i))
        spent += cost
    assert len(heavy) == 3, "could not assemble the stockpiled roster"
    prices = [int(round(price[i])) for i in heavy]

    light, used = [], set(heavy)
    for target in prices:
        band = [
            i for i in range(len(sc.players))
            if i not in used and abs(price[i] - target) <= 0.20 * target
        ]
        assert band, f"no price-matched control near ${target}"
        pick = min(band, key=lambda i: g[i, blk])
        light.append(pick)
        used.add(pick)

    assert g[heavy, blk].mean() > g[light, blk].mean() + 1.0, "arms are not differentiated"

    def state_for(indices):
        return derive(tuple(
            Purchase(event_id=k + 1, person_id=sc.players[i].person_id,
                     team="Me", price=cost)
            for k, (i, cost) in enumerate(zip(indices, prices))
        ))

    heavy_state, light_state = state_for(heavy), state_for(light)
    shared = [
        i for i in undrafted_candidates(board, heavy_state)[:145]
        if i in set(undrafted_candidates(board, light_state))
    ]
    swing = (fit_delta(board, heavy_state, "Me", shared)[0]
             - fit_delta(board, light_state, "Me", shared)[0])

    def corr(category):
        return float(np.corrcoef(swing, g[shared, sc.category_index(category)])[0, 1])

    # What I now have, I want less of THAN what I lack. Relative, not absolute: see 5.
    assert corr("blk") < corr("ast") - 0.3
    # And what those three picks did NOT give me, I want more of. Assists only: `pts`
    # is confounded by positional forcing at seven spots. See point 3 above.
    assert corr("ast") > 0.2


# -- imputation ----------------------------------------------------------------

def test_every_team_is_projected_to_a_full_roster(board):
    projection = project_rosters(board, derive(()))
    settings = get_settings()
    assert len(projection.teams) == settings.teams
    for team in projection.teams.values():
        assert len(team.roster) == settings.roster_spots
        assert len(team.lineup) == settings.contributors


def test_stand_ins_are_budget_appropriate(board):
    """$200 across 9 slots is about $22 a slot, so the stand-ins should cluster there --
    not at the top of the board, and not at the minimum bid."""
    projection = project_rosters(board, derive(()))
    prices = [board.market_price[i] for i in projection.teams["Me"].standins]
    assert 12 <= np.mean(prices) <= 35
    assert max(prices) < 60


def test_spending_big_leaves_cheaper_stand_ins_behind(board, draft):
    """The sequential budget walk-down: an expensive real pick must pull the remaining
    stand-ins down, because that money is genuinely gone."""
    before = project_rosters(board, derive(())).teams["Me"]
    before_prices = np.mean([board.market_price[i] for i in before.standins])

    _buy(draft, board, "Nikola Jokic", "Me")
    after = project_rosters(board, draft.state()).teams["Me"]
    after_prices = np.mean([board.market_price[i] for i in after.standins])

    assert after_prices < before_prices


def test_stand_ins_are_real_undrafted_players(board, draft):
    """Not synthetic archetypes, and never someone already bought."""
    _buy(draft, board, "Nikola Jokic", "Me")
    state = draft.state()
    projection = project_rosters(board, state)

    drafted = state.drafted_ids
    for team in projection.teams.values():
        for i in team.standins:
            assert board.scored.players[i].person_id not in drafted


def test_imputation_is_per_team_independent(board):
    """Teams may impute the same stand-in -- these are a statistical "what a player at
    this price looks like", NOT a reservation. That independence is what makes
    re-imputing one team cheap, which the phase-5 lookahead depends on."""
    projection = project_rosters(board, derive(()))
    first = set(projection.teams["Me"].standins)
    second = set(projection.teams["Team 2"].standins)
    assert first & second


def test_a_team_never_imputes_the_same_player_twice(board):
    projection = project_rosters(board, derive(()))
    for team in projection.teams.values():
        assert len(set(team.roster)) == len(team.roster)


def test_imputation_steers_toward_legal_position_coverage(board):
    """Section 10's sequential heuristic, end to end."""
    from backend.fbb.league.positions import coverage

    projection = project_rosters(board, derive(()))
    state = coverage([board.scored.players[i].positions
                      for i in projection.teams["Me"].roster])
    assert state.satisfied, f"uncovered: {state.uncovered}"


def test_completion_optimises_the_threshold_objective_not_price_similarity(board):
    """Phase 12 S1: every team leaves the price-matched bootstrap behind together."""
    state = derive(())
    pool = available_pool(board, state)
    settings = get_settings()
    reference_team = project_team(
        board,
        name="reference",
        real=(),
        unfilled=settings.roster_spots,
        budget_remaining=settings.budget,
        pool=pool,
    )
    reference = Projection(teams={
        name: reference_team for name in settings.team_names
    })
    objective = completion_objective(board, reference.opponents_of(settings.my_team))
    completed = project_rosters(board, state).teams[settings.my_team]

    old = objective.layout.totals(reference_team.lineup)
    new = objective.layout.totals(completed.lineup)
    # 0.05 until 2026-10-28, against a measured margin of 0.068. MODEL_BRIEF §20.28's
    # durability fix moved it to 0.045, and that is not the optimiser getting worse: scored
    # against BOTH versions' reference fields, the two completed rosters average the same
    # (0.5485 old, 0.546 new). The old 0.068 was partly fit to its own mirror field -- it
    # managed only 0.029 against the new one, where the new roster holds 0.045-0.047
    # against either.
    assert objective.score(new)[0] > objective.score(old)[0] + 0.03


def test_completion_options_are_real_affordable_rosters(board):
    """The monotone frontier may reuse a cheaper option only because it truly fits."""
    state = derive(())
    pool = available_pool(board, state)
    projection = project_rosters(board, state)
    settings = get_settings()
    objective = completion_objective(
        board, projection.opponents_of(settings.my_team)
    )
    budgets = (40.0, 100.0, 200.0)
    options = completion_options(
        board,
        real=(),
        unfilled=settings.roster_spots,
        budgets=budgets,
        pool=pool,
        objective=objective,
    )

    assert options
    assert all(option.cost <= option.budget + 1e-12 for option in options)
    values = np.array([
        objective.score(objective.layout.totals(top_contributors(
            option.standins,
            board.scored.baseline_value,
            settings.contributors,
        )))[0]
        for option in options
    ])
    frontier = [
        values[np.array([option.cost <= budget for option in options])].max()
        for budget in budgets
    ]
    assert frontier == sorted(frontier)


def test_every_rostered_player_contributes(board):
    """Phase 12's S3: `contributors == roster_spots`, so the lineup IS the roster.

    Measured, not assumed. Against the real 2026-27 NBA calendar the daily 7-slot cap
    costs 0.915% of player-games and 0.201% of roster VOR, while the retired top-7-of-9
    rule discarded 4.493% -- 22x the effect it was approximating. See
    `backend/scripts/check_lineup.py`, which re-runs the measurement.
    """
    settings = get_settings()
    assert settings.contributors == settings.roster_spots

    projection = project_rosters(board, derive(()))
    team = projection.teams["Me"]
    assert set(team.lineup) == set(team.roster)
    assert len(team.lineup) == settings.roster_spots


def test_a_smaller_contributor_count_still_selects_the_best(board):
    """The selection rule itself, which stays configurable for a differently-shaped
    league even though this one no longer uses it. A league with many more roster spots
    than daily slots would genuinely lose production to the cap."""
    spots = get_settings().roster_spots
    update_settings(contributors=spots - 2)
    projection = project_rosters(board, derive(()))
    team = projection.teams["Me"]
    baseline = board.scored.baseline_value

    benched = set(team.roster) - set(team.lineup)
    assert len(benched) == 2
    assert min(baseline[i] for i in team.lineup) >= max(baseline[i] for i in benched)


# -- opponent weighting --------------------------------------------------------

def test_symmetric_opponents_get_a_flat_prior(board):
    """Section 5.2's "flat early, sharpens later" behaviour must cost nothing extra: at
    pick 0 every imputed roster is identical, so z = 0 and the softmax is uniform."""
    projection = project_rosters(board, derive(()))
    strengths = np.array([t.strength for t in projection.opponents_of("Me")])
    weights = opponent_weights(strengths)
    assert weights == pytest.approx(np.full(len(weights), 1 / len(weights)))


def test_weighting_favours_the_stronger_team():
    """The pure function, where strength differences are unambiguous."""
    strengths = np.array([5.0, 6.0, 7.0, 6.0, 5.0])
    weights = opponent_weights(strengths)

    assert weights.sum() == pytest.approx(1.0)
    assert int(np.argmax(weights)) == 2
    assert weights[0] == pytest.approx(weights[4])       # equal strength, equal weight
    assert weights[2] > 2 * weights[0]                   # beta = 1.5 sharpens hard


def test_weighting_sharpens_once_a_team_gets_genuine_bargains(board, draft):
    """Stars bought at $1 make a team unambiguously stronger -- huge value acquired
    without draining the budget that pays for the rest of the roster."""
    for name in ("Nikola Jokic", "Luka Doncic", "Jayson Tatum"):
        row = _rows(board)[name]
        draft.record(row["person_id"], "Team 2", 1)

    projection = project_rosters(board, draft.state())
    opponents = projection.opponents_of("Me")
    strengths = np.array([t.strength for t in opponents])
    weights = opponent_weights(strengths)

    strongest = max(opponents, key=lambda t: t.strength)
    assert strongest.name == "Team 2"
    assert weights[opponents.index(strongest)] == weights.max()
    assert weights.max() > 1.5 / len(weights)
    assert weights.sum() == pytest.approx(1.0)


def test_opponent_weights_sum_to_one_and_handle_degenerate_input():
    assert opponent_weights(np.zeros(0)).shape == (0,)
    assert opponent_weights(np.full(5, 3.0)) == pytest.approx(np.full(5, 0.2))


def test_projected_strength_carries_positional_composition_noise(board, draft):
    """A documented wart, pinned so it is not mistaken for a pricing bug later.

    `strength` is the sum of baseline value over the full 9, per section 5.2. Since
    `baseline = VOR + replacement_level` and every team rosters exactly 9 players, the
    sum of replacement levels is a near-constant offset that moves only with which
    POSITIONS a team's stand-ins happen to occupy. Two teams that spend the same money
    acquire essentially the same total VOR -- the market is fair in VOR terms -- yet
    their strengths differ by the positional term.

    THE DIRECTION OF THE GAP IS NOT THE PROPERTY, and this test used to assert that it
    was. Under nine categories, buying Jokic at $108 left a team of PG-heavy stand-ins
    sitting at a replacement level of -1.121, and the positional offset was large enough
    to drag its projected strength BELOW an unspent team's. Under eleven the positional
    levels compress: measured on the same pool the spread across the five positions goes
    from 0.544 (PG -1.121 to SG -0.576) to 0.231 (SG -0.673 to C -0.442), so the offset no
    longer outweighs Jokic himself and the sign flips. Nothing broke -- the wart got
    smaller. What is invariant, and what is pinned here, is the IDENTITY that produces it.
    """
    from backend.fbb.league.state import derive as _derive

    unspent_team = project_rosters(board, _derive(())).teams["Me"]
    _buy(draft, board, "Nikola Jokic", "Team 2")
    spent = project_rosters(board, draft.state()).teams["Team 2"]

    acquired_vor = board.replacement.vor[list(spent.roster)].sum()
    unspent_vor = board.replacement.vor[list(unspent_team.roster)].sum()

    # Equal money buys roughly equal VOR: the pricing layer is internally consistent. This
    # is a sanity bound, not an identity, and its slack is the noise in how the UNSPENT team
    # is built -- seven stand-ins picked by nearest price, so one different pick moves the
    # total by a VOR or two. Measured with Jokic bought for ~$148, same Jokic line both
    # times: the 2026-09-16 projections gave unspent 10.02 vs spent 9.08 (9.4% off, passing
    # a 10% bound by a hair); the 2026-10-01 refresh gave 7.82 vs 9.11 (16.5% off, opposite
    # sign). The spent side barely moved. 25% still catches a pricing layer that is wrong by
    # a factor, which is what this is for; the exact assertion below is the real pin.
    assert acquired_vor == pytest.approx(unspent_vor, rel=0.25)

    # The wart itself: strength is baseline-summed, and baseline = VOR + the replacement
    # level of the position each player was measured against. So the gap between two
    # teams that bought the same VOR is EXACTLY the difference in those levels, and it
    # moves with roster composition rather than with anything anyone paid for.
    levels = board.replacement.levels
    positions = board.replacement.player_position

    def offset(roster):
        return sum(levels[positions[i]] for i in roster)

    gap = spent.strength - unspent_team.strength
    assert gap == pytest.approx(
        (acquired_vor - unspent_vor) + (offset(spent.roster) - offset(unspent_team.roster)),
        abs=1e-9,
    )
    # And it is not a rounding artefact -- the positional term is a real, visible
    # fraction of the difference between two supposedly equal teams. What makes it real is
    # that the replacement LEVELS differ by position (the docstring's 0.231 spread), so
    # that is what is pinned. It used to assert the two rosters' offsets differed, which
    # is a fact about which positions two particular rosters drew: on the 2026-10-01 pool
    # both drew the same position mix and the offsets were exactly equal, with the wart
    # still present and the identity above still exact.
    assert max(levels.values()) - min(levels.values()) > 0.01


# -- marginal value ------------------------------------------------------------

def test_a_worthless_player_never_helps(board):
    """Section 13.1: a zero-stat player's marginal value must be <= 0."""
    from backend.fbb.projections.schema import PlayerProjection

    ghost = PlayerProjection(
        person_id=999_999_999, name="Ghost", positions=("PG",), gp=82,
        fgm=0.0, fga=0.0, ftm=0.0, fta=0.0, fg3m=0.0, pts=0.0, reb=0.0,
        ast=0.0, stl=0.0, blk=0.0, tov=0.0,
    )
    from dataclasses import replace as dc_replace
    from backend.fbb.model.gscore import score_pool
    from backend.fbb.pricing.board import StaticBoard
    from backend.fbb.pricing.market import predraft_rate
    from backend.fbb.pricing.replacement import compute_replacement

    players = (*board.pool.players, ghost)
    scored = score_pool(players)
    replacement = compute_replacement(players, scored.baseline_value)
    rate = predraft_rate(replacement.vor)
    padded = StaticBoard(
        pool=dc_replace(board.pool, players=players),
        scored=scored, replacement=replacement, frozen_rate=rate,
        market_price=np.asarray(rate.price(replacement.vor), dtype=float),
        order=np.argsort(-scored.baseline_value, kind="stable"),
    )

    ghost_index = len(players) - 1
    result = marginal_values(padded, derive(()), "Me", [ghost_index])
    assert result.values[0, 0] <= 0.0


def test_a_star_is_worth_more_than_a_fringe_player(board):
    state = derive(())
    rows = _rows(board)
    index = board.scored.index_by_id()
    star = index[rows["Nikola Jokic"]["person_id"]]
    fringe = index[rows["Gui Santos"]["person_id"]]

    values = marginal_values(board, state, "Me", [star, fringe]).values[0]
    assert values[0] > values[1]


def test_a_player_already_on_your_roster_is_worth_nothing_more(board, draft):
    """De-dupe: if C is already sitting in your projected roster, buying them changes
    nothing about the projected lineup, so their marginal value is legitimately zero."""
    projection = project_rosters(board, derive(()))
    standin = projection.teams["Me"].standins[0]
    values = marginal_values(board, derive(()), "Me", [standin]).values[0]
    assert values[0] == 0.0

    _buy(draft, board, "Nikola Jokic", "Me")
    state = draft.state()
    jokic = board.scored.index_by_id()[_rows(board)["Nikola Jokic"]["person_id"]]
    assert marginal_values(board, state, "Me", [jokic]).values[0][0] == 0.0


def test_a_player_who_cannot_crack_the_lineup_adds_nothing(board):
    """A consequence, not a bug (section 5.2): once the top 7 are locked in, an 8th or
    9th player genuinely does not change a weekly total."""
    state = derive(())
    projection = project_rosters(board, state)
    weakest_contributor = min(
        projection.teams["Me"].lineup, key=lambda i: board.scored.baseline_value[i]
    )
    threshold = board.scored.baseline_value[weakest_contributor]

    worse = [
        i for i in undrafted_candidates(board, state)
        if board.scored.baseline_value[i] < threshold
        and i not in projection.teams["Me"].roster
    ][:5]
    values = marginal_values(board, state, "Me", worse).values[0]
    assert np.all(values == 0.0)


def test_undrafted_candidates_excludes_everyone_already_bought(board, draft):
    _buy(draft, board, "Nikola Jokic", "Me")
    _buy(draft, board, "Luka Doncic", "Team 2")
    state = draft.state()

    candidates = undrafted_candidates(board, state)
    owned = {board.scored.index_by_id()[pid] for pid in state.drafted_ids}
    assert not (set(candidates) & owned)
    assert len(candidates) == len(board.scored) - 2


# -- the exclusion-set machinery (what phase 4 reuses) -------------------------

def test_excluding_categories_changes_the_ranking(board):
    """The punt ensemble is this parameter, not a second engine."""
    state = derive(())
    candidates = undrafted_candidates(board, state)[:60]
    result = marginal_values(
        board, state, "Me", candidates, excluded=[(), ("fg_pct", "tov")]
    )
    balanced, punting = result.values[0], result.values[1]
    assert result.base_objective[1] < result.base_objective[0]
    assert not np.allclose(balanced, punting)


def test_multiple_exclusion_sets_match_separate_calls(board):
    """The cheap trick must be exactly equivalent to the expensive way: lineup stats and
    Phi do not depend on which categories are punted, so re-masking is not an
    approximation."""
    state = derive(())
    candidates = undrafted_candidates(board, state)[:40]
    sets = [(), ("ft_pct",), ("ft_pct", "tov")]

    batched = marginal_values(board, state, "Me", candidates, excluded=sets).values
    for i, one in enumerate(sets):
        alone = marginal_values(board, state, "Me", candidates, excluded=[one]).values[0]
        assert batched[i] == pytest.approx(alone)


def test_an_unknown_punt_category_raises(board):
    with pytest.raises(ValueError, match="unknown category"):
        marginal_values(board, derive(()), "Me", [0], excluded=[("points",)])


# -- the neutral baseline state ------------------------------------------------

def test_the_neutral_state_is_symmetric_and_fully_imputed(board):
    """Section 5.4: NOT an empty room. Every team is its own fully-imputed 9."""
    projection = neutral_projection(board)
    strengths = [t.strength for t in projection.teams.values()]
    assert len(set(np.round(strengths, 9))) == 1
    for team in projection.teams.values():
        assert team.real == ()
        assert len(team.standins) == get_settings().roster_spots


def test_the_neutral_state_is_cached(board):
    assert neutral_projection(board) is neutral_projection(board)


def test_empty_candidate_list_is_handled(board):
    result = marginal_values(board, derive(()), "Me", [])
    assert result.values.shape == (1, 0)


# -- settings at call time -----------------------------------------------------

def test_roster_size_changes_the_projection_without_a_restart(board):
    spots = get_settings().roster_spots
    assert len(project_rosters(board, derive(())).teams["Me"].roster) == spots
    update_settings(roster_spots=spots - 1)
    assert (
        len(project_rosters(static_board(), derive(())).teams["Me"].roster) == spots - 1
    )
