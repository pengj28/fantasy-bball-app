"""Phase 8: the self-play harness.

The load-bearing tests here are about PAIRING and about INDEPENDENCE, because those are
the two claims the harness's numbers rest on and neither is visible in a result.

`test_the_two_arms_share_a_market` is common random numbers, demonstrated rather than
asserted: the fifteen bot seats are shown to be bitwise identical between an engine run
and its control, so a delta cannot be RNG drift.

`test_the_resample_scorer_shares_no_variance_model_with_the_engine` pins the point of
`resample.py`. A roster's expected weekly production must match the projection exactly
(the projections are a shared INPUT), while its variance must come from real weeks and
not from `constants.py` (the variance model is what is being checked).

`test_a_strictly_better_roster_wins_under_both_scorers` is the sanity floor. A harness
that cannot tell a roster of the nine best players from a roster of nine replacement
players is measuring nothing, and it would be entirely possible to build one that could
not -- the lineup rule, the percentage ratios and the negated category are all places to
get a sign wrong.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from backend.fbb.league.events import Purchase
from backend.fbb.league.state import derive
from backend.fbb.model.imputation import project_rosters
from backend.fbb.model.marginal import undrafted_candidates
from backend.fbb.model.punt import punt_ensemble
from backend.fbb.pricing.bids import opponent_bids
from backend.fbb.pricing.board import static_board
from backend.fbb.pricing.market import live_rate
from backend.fbb.settings import get_settings, reset_settings, update_settings
from backend.fbb.sim.auction import run_auction
from backend.fbb.sim.bots import (
    POSITION_NEED_PREMIUM, PUNT_LEAN_DISCOUNT, STARS_PREMIUM, bot_willingness,
    make_bots, stars_premium,
)
from backend.fbb.sim.gamelogs import CATEGORY_COLUMNS, WeeklyLogs
from backend.fbb.sim.profiles import ROOMS, room_profiles, willingness
from backend.fbb.sim.harness import (
    Estimate, HarnessResult, as_dict, estimate, format_result, run_trial,
)
from backend.fbb.sim.resample import build_donors, resample_scores
from backend.fbb.sim.scorer import lineups, parametric_scores
from backend.fbb.sim.seats import POLICIES, EngineSeat, priced_tier


@pytest.fixture(autouse=True)
def clean_settings():
    reset_settings()
    yield
    reset_settings()


@pytest.fixture(scope="module")
def board():
    return static_board()


@pytest.fixture
def logs(board):
    """Synthetic weekly logs covering the whole pool.

    Built rather than downloaded: the real cache is gitignored, the tests must run
    without a network, and a hand-built donor set is the only way to assert on what the
    deviations do. Every player gets weeks whose per-game rates match their projection
    exactly, with a deliberate spread in games per week.
    """
    weeks = {}
    rng = np.random.default_rng(0)
    for player in board.pool.players:
        games = rng.integers(2, 6, size=20).astype(float)
        rates = np.array([getattr(player, c) for c in CATEGORY_COLUMNS], dtype=float)
        rows = np.column_stack([games, np.outer(games, rates)])
        weeks[player.person_id] = rows
    return WeeklyLogs(
        season="test", weeks=weeks, team_week_games=np.full(100, 3.28)
    )


# -- the auction ---------------------------------------------------------------


def test_an_auction_fills_every_roster_legally(board):
    result = run_auction(board, seed=11)
    settings = get_settings()
    state = result.state

    assert state.is_complete
    assert len(result.lots) == settings.total_roster_spots
    for team in state.teams.values():
        assert team.filled == settings.roster_spots
        assert team.spent <= settings.budget
        # The $1-per-unfilled-slot reserve is what guarantees max_bid >= 1 for anyone
        # with room, which is what makes the endgame terminate at all.
        assert team.budget_remaining >= 0

    # Nobody is bought twice and nobody pays below the floor.
    assert len({p.person_id for p in state.purchases}) == len(state.purchases)
    assert all(p.price >= settings.min_bid for p in state.purchases)


def test_the_same_seed_reruns_identically(board):
    a = run_auction(board, seed=5)
    b = run_auction(board, seed=5)
    assert a.purchases == b.purchases
    assert a.nomination_order() == b.nomination_order()


def test_a_second_price_never_exceeds_the_winners_own_bid(board):
    result = run_auction(board, seed=12)
    for lot in result.lots:
        winning = lot.bids.get(lot.winner, 0)
        if winning >= get_settings().min_bid:
            assert lot.price <= winning, f"lot {lot.number} overcharged the winner"
        assert lot.price == max(lot.price, get_settings().min_bid)
        assert lot.bids[lot.winner] == max(lot.bids.values())


# -- common random numbers -----------------------------------------------------


def test_the_two_arms_share_a_market(board):
    """The fifteen bots must be bitwise identical between an engine run and its control.

    This is what "paired" means. If bot personalities or tastes were drawn from one
    shared stream, the engine bidding differently would shift every later draw and the
    control arm would become an unrelated draft -- the delta would then be measuring RNG
    divergence, which is unbounded, rather than the engine, which is what is on trial.
    """
    control = run_auction(board, seed=9)
    engine = run_auction(
        board, seed=9, engine=EngineSeat("walk_away"), engine_team="Me"
    )

    for team in control.bots:
        assert control.bots[team].punt == engine.bots[team].punt
        assert np.array_equal(control.bots[team].taste, engine.bots[team].taste)


def test_putting_the_same_bot_in_the_engines_chair_reproduces_the_control(board):
    """The null test for the whole apparatus, and the one that would catch a real bug.

    If the seat under test is a callable that computes exactly what the control arm's bot
    computes, the two arms must produce a BITWISE identical draft -- same lots, same
    winners, same prices, all 144. Any difference would mean the engine code path
    perturbs the auction by itself: a stray RNG draw, a price array taken at a different
    moment, a bid rounded on one path and not the other. Every delta this harness reports
    would then be partly an artifact, and nothing in the summary statistics would say so.
    """
    teams = tuple(get_settings().team_names)
    bots = make_bots(board, teams, seed=13)

    def seat(board_, state, team, index, prices):
        return bot_willingness(bots[team], board_, state, index, float(prices[index]))

    control = run_auction(board, seed=13)
    mirrored = run_auction(board, seed=13, engine=seat, engine_team="Me")
    assert mirrored.purchases == control.purchases


def test_bot_seats_do_not_move_when_another_seats_draws_change(board):
    """Per-seat streams: seat 3's taste must not depend on how many draws seat 2 made."""
    teams = tuple(get_settings().team_names)
    full = make_bots(board, teams, seed=4)
    subset = make_bots(board, teams[:3], seed=4)
    for team in teams[:3]:
        assert np.array_equal(full[team].taste, subset[team].taste)
        assert full[team].punt == subset[team].punt


def test_the_default_room_reproduces_the_market_that_predates_archetypes(board):
    """THE PROPERTY EVERY CROSS-ROOM NUMBER RESTS ON (section 20.19).

    `profiles.py` lets the harness draft against differentiated opponents, and the whole
    table is read by comparing a room's delta to the price-taking room's. That comparison
    is only worth anything if the price-taking room is still the market every earlier
    measurement was taken in -- so archetypes are assigned by seat index and consume no
    randomness, and this pins it three ways: the bots drawn, the bid each one submits, and
    the auction that results.
    """
    teams = tuple(get_settings().team_names)
    for seed in (0, 1, 7):
        plain = make_bots(board, teams, seed=seed)
        roomed = make_bots(board, teams, seed=seed,
                           profiles=room_profiles("price_takers", teams))
        for team in teams:
            assert plain[team].punt == roomed[team].punt
            assert np.array_equal(plain[team].taste, roomed[team].taste)
            assert plain[team].profile == "price_taker"

    # The dispatched profile must be the original recipe, not a reimplementation of it.
    state = derive(())
    bots = make_bots(board, teams, seed=2)
    price = np.asarray(live_rate(board, state).price(board.replacement.vor), dtype=float)
    for team in teams[:4]:
        for index in (0, 17, 150, 400):
            assert (willingness(bots[team], board, state, index, float(price[index]))
                    == bot_willingness(bots[team], board, state, index,
                                       float(price[index])))

    for seed in (0, 3):
        plain = run_auction(board, seed=seed)
        roomed = run_auction(board, seed=seed, room="price_takers")
        assert [(l.person_id, l.winner, l.price) for l in plain.lots] == \
               [(l.person_id, l.winner, l.price) for l in roomed.lots]


def test_every_room_completes_a_legal_auction(board):
    """An archetype that cannot fill a roster would silently corrupt its room's delta
    rather than raising, so every room is run end to end and checked for the same
    invariants the price-taking one has always had."""
    settings = get_settings()
    for room in ROOMS:
        result = run_auction(board, seed=1, room=room)
        assert result.state.is_complete, room
        assert len(result.lots) == settings.total_roster_spots, room
        for team in settings.team_names:
            roster = result.state.team(team)
            assert roster.is_full, (room, team)
            assert roster.spent <= settings.budget, (room, team)


def test_a_room_of_punters_gives_every_seat_something_to_punt(board):
    """`hard_punter` falls back to the price-taking recipe when it has no punt, so a room
    that left most seats without one would quietly be a room of price-takers wearing
    another name -- and its delta would look like a result."""
    teams = tuple(get_settings().team_names)
    bots = make_bots(board, teams, seed=5,
                     profiles=room_profiles("hard_punters", teams))
    assert all(bots[t].punt is not None for t in teams)
    assert all(bots[t].punt in get_settings().categories for t in teams)


def test_an_unknown_room_is_refused():
    with pytest.raises(ValueError, match="unknown room"):
        room_profiles("no_such_room", ("A", "B"))


# -- bot behaviour -------------------------------------------------------------


def test_bots_price_off_market_with_the_specified_premiums(board):
    """Section 12's recipe, one factor at a time, on an empty draft."""
    state = derive(())
    teams = tuple(get_settings().team_names)
    bots = make_bots(board, teams, seed=2)
    bot = bots[teams[0]]

    best = int(board.order[0])
    assert stars_premium(board)[best] == pytest.approx(STARS_PREMIUM)
    # The taper reaches 1.0 at the far end of the pool and never goes below it.
    assert stars_premium(board)[int(board.order[-1])] == pytest.approx(1.0)
    assert stars_premium(board).min() == pytest.approx(1.0)

    # An empty roster needs every position, so the only factors in play are taste and
    # the stars premium (plus a punt lean, if this bot drew one).
    expected = (
        100.0 * bot.taste[best] * STARS_PREMIUM * POSITION_NEED_PREMIUM
    )
    if bot.punt is not None and board.scored.gscores[
        best, board.scored.category_index(bot.punt)
    ] > 0:
        expected *= 1.0 - PUNT_LEAN_DISCOUNT
    assert bot_willingness(bot, board, state, best, 100.0) == int(expected)


def test_a_full_roster_bids_nothing(board):
    settings = get_settings()
    teams = tuple(settings.team_names)
    bots = make_bots(board, teams, seed=2)
    ids = [p.person_id for p in board.pool.players[:settings.roster_spots]]
    state = derive(tuple(
        Purchase(event_id=i + 1, person_id=pid, team=teams[0], price=1)
        for i, pid in enumerate(ids)
    ))
    assert state.team(teams[0]).is_full
    assert bot_willingness(bots[teams[0]], board, state, 200, 50.0) == 0


# -- the engine seat -----------------------------------------------------------


@pytest.fixture
def live_prices(board):
    """The live price of the whole pool at an empty draft."""
    state = derive(())
    return np.asarray(live_rate(board, state).price(board.replacement.vor), dtype=float)


@pytest.mark.parametrize("policy", POLICIES)
def test_every_policy_produces_a_feasible_bid(board, policy, live_prices):
    state = derive(())
    seat = EngineSeat(policy)
    bid = seat(board, state, "Me", int(board.order[0]), live_prices)
    assert 0 <= bid <= state.team("Me").max_bid
    assert seat.log and seat.log[0]["bid"] == bid


def test_an_unknown_policy_is_refused():
    with pytest.raises(ValueError, match="unknown engine policy"):
        EngineSeat("vibes")


def test_the_ensemble_does_not_depend_on_the_candidate_set(board):
    """The seat prices one candidate; the standings must be the ones the board would get.

    Viability, its three components and the slope normalisations are all functions of the
    roster and the league, not of who is being valued. If that stopped being true, the
    seat would silently be blending under different weights than the app shows.
    """
    state = derive(())
    projection = project_rosters(board, state)
    candidates = undrafted_candidates(board, state)
    full = punt_ensemble(board, state, "Me", candidates, projection=projection)
    single = punt_ensemble(board, state, "Me", candidates[:1], projection=projection)

    assert [s.strategy.name for s in full.standings] == [
        s.strategy.name for s in single.standings
    ]
    assert np.allclose([s.weight for s in full.standings],
                       [s.weight for s in single.standings])
    assert np.allclose([s.normalization for s in full.standings],
                       [s.normalization for s in single.standings])


def test_the_opponent_model_is_priced_over_a_board_not_one_player(board, live_prices):
    """Lambda is pooled globally, and a one-candidate call destroys that.

    This is the bug this harness shipped with for one run. `bids.py` defines
    `lambda = sum(market) / sum(positive mv_avg)` over the board and its docstring
    explains at length that the per-player ratio is generation 1 -- the form that priced
    Curry's max bid at $5 against a $45 market. Handing `opponent_bids` a single
    candidate reduces the sum to one term and resurrects exactly that ratio, so the seat
    must pass the rosterable tier and read a column out of it.
    """
    state = derive(())
    projection = project_rosters(board, state)
    target = int(board.order[0])

    tier = priced_tier(board, state, target)
    assert len(tier) > 100, "the rosterable tier should be ~145 players at pick 0"
    assert target in tier

    pooled = opponent_bids(
        board, state, tier, live_prices[np.asarray(tier, dtype=int)],
        projection=projection,
    )

    # THE PATHOLOGY IS INSTABILITY, NOT A GAP ON ONE PLAYER. This used to assert that
    # `alone` and `pooled` disagreed by more than 50% for the single best player, which
    # passed for incidental reasons and stopped passing after phase 12 moved the
    # marginals (1061 against 827 for Jokic -- different, but inside the old tolerance).
    # What makes a per-player lambda wrong is that it is a DIFFERENT NUMBER FOR EVERY
    # PLAYER, so the exchange rate stops being an exchange rate. That is what is asserted
    # now, and it is both sharper and independent of where any one marginal lands.
    alone = []
    for rank in (0, 3, 20, 50, 90, 130):
        one = int(board.order[rank])
        if one not in tier:
            continue
        alone.append(opponent_bids(
            board, state, (one,), live_prices[[one]], projection=projection,
        ).exchange)

    assert len(alone) >= 4
    # At least a 25% spread across players, against one pooled number for all of them.
    assert max(alone) > 1.25 * min(x for x in alone if x > 0)
    # And the tail is worse than unstable: a candidate whose marginal is zero takes the
    # whole exchange rate to zero with it, which prices every bid on that lot at $0.
    assert min(alone) == 0.0 or max(alone) > 1.4 * min(alone)
    assert pooled.exchange > 0


def test_a_sub_replacement_lot_still_gets_an_expected_clearing_price(board, live_prices):
    """Every lot in a simulated auction needs a column, including the $1 tail.

    `live.py` can report `max_bid = None` below replacement because a human reading the
    board does not need a number there. A seat does -- it has to submit something -- so
    the tier is extended rather than the lot being skipped.
    """
    state = derive(())
    worst = int(board.order[-1])
    assert board.replacement.vor[worst] <= 0
    tier = priced_tier(board, state, worst)
    assert tier[0] == worst

    seat = EngineSeat("walk_away")
    bid = seat(board, state, "Me", worst, live_prices)
    assert 0 <= bid <= state.team("Me").max_bid
    assert np.isfinite(seat.log[0]["expected_clearing"])


# -- the parametric scorer -----------------------------------------------------


def test_a_team_playing_itself_is_exactly_a_coin_flip(board):
    scores = parametric_scores(board, run_auction(board, seed=6).state)
    assert np.allclose(np.diagonal(scores.matrix), 0.5)
    # P(A beats B) + P(B beats A) = 1 for every pair, so the league averages to 0.5.
    assert np.allclose(scores.matrix + scores.matrix.T, 1.0)
    assert np.mean(list(scores.win_rate.values())) == pytest.approx(0.5)


def test_only_the_contributing_seven_are_scored(board):
    """Section 5.2: the bottom two of a nine-man roster sit."""
    settings = get_settings()
    state = run_auction(board, seed=6).state
    chosen = lineups(board, state)
    for team, indices in chosen.items():
        assert len(indices) == settings.contributors
        rostered = set(state.team(team).person_ids)
        assert {board.pool.players[i].person_id for i in indices} <= rostered


# -- the independent scorer ----------------------------------------------------


def test_the_resample_scorer_matches_the_projection_in_expectation(board, logs):
    """Deviations average to exactly 1, so expected production IS the projection.

    This is the contract that lets the resample scorer be independent of the engine's
    variance model without also being independent of its inputs: the projections are a
    shared input and must survive the resampling untouched, while every bit of spread
    around them comes from real weeks.
    """
    donors = build_donors(board, logs)
    for index in (0, 50, 200):
        matrix = donors.deviations[index]
        assert np.allclose(matrix.mean(axis=0), 1.0)

    player = board.pool.players[0]
    expected = donors.expected[0]
    for slot, category in enumerate(CATEGORY_COLUMNS):
        assert expected[slot] == pytest.approx(
            getattr(player, category) * player.availability * donors.games_per_week
        )


def test_the_resample_scorer_shares_no_variance_model_with_the_engine(board, logs):
    """Flat donors give zero variance; real donors give the donors' own variance.

    `logs` here has every week at exactly the player's own rate, so the only spread in a
    donor week is the games-per-week draw. Nothing in `constants.py` -- not DISPERSION,
    not GAMES_PER_WEEK_VAR, not the quasi-Poisson form -- can influence the answer,
    which is the entire reason this scorer exists.
    """
    donors = build_donors(board, logs)
    matrix = donors.deviations[0]
    games = logs.weeks[board.pool.players[0].person_id][:, 0]
    # Deviation is games-that-week over mean games, identically across categories.
    assert np.allclose(matrix, (games / games.mean())[:, None])


def test_the_resample_scorer_is_a_coin_flip_against_itself(board, logs):
    donors = build_donors(board, logs)
    scores = resample_scores(
        board, run_auction(board, seed=6).state, donors, weeks=200, seed=6
    )
    assert np.allclose(np.diagonal(scores.matrix), 0.5)
    assert np.mean(list(scores.win_rate.values())) == pytest.approx(0.5)


def test_the_same_player_lives_the_same_season_on_either_roster(board, logs):
    """Week draws are keyed on the PERSON, which is what pairs the two arms' scoring."""
    from backend.fbb.sim.resample import _player_weeks

    donors = build_donors(board, logs)
    first = _player_weeks(board, donors, 3, weeks=50, seed=1)
    again = _player_weeks(board, donors, 3, weeks=50, seed=1)
    other_seed = _player_weeks(board, donors, 3, weeks=50, seed=2)
    assert np.array_equal(first, again)
    assert not np.array_equal(first, other_seed)


def test_a_strictly_better_roster_wins_under_both_scorers(board, logs):
    """The sanity floor: nine elite players must beat nine replacement players.

    Deliberately checked under BOTH scorers. A sign error on the negated turnover
    category, a percentage computed as a mean of rates rather than a ratio of sums, or a
    lineup rule that picked the worst seven would all survive the coin-flip invariants
    above and die here.
    """
    settings = get_settings()
    teams = tuple(settings.team_names)
    order = [int(i) for i in board.order]
    elite = order[:settings.roster_spots]
    purchases = []
    event = 0
    for seat, team in enumerate(teams):
        picks = elite if seat == 0 else order[
            settings.roster_spots * (seat + 8):settings.roster_spots * (seat + 9)
        ]
        for index in picks:
            event += 1
            purchases.append(Purchase(
                event_id=event,
                person_id=board.pool.players[index].person_id,
                team=team, price=1,
            ))
    state = derive(tuple(purchases))

    donors = build_donors(board, logs)
    parametric = parametric_scores(board, state)
    resample = resample_scores(board, state, donors, weeks=400, seed=3)
    for scores in (parametric, resample):
        assert scores.of(teams[0]) > 0.9
        assert scores.rank(teams[0]) == 1


# -- the statistics ------------------------------------------------------------


def test_an_estimate_carries_its_own_interval():
    values = [-0.2, -0.1, 0.0, 0.1, 0.2]
    result = estimate(values)
    assert result.mean == pytest.approx(0.0)
    assert result.sem == pytest.approx(np.std(values, ddof=1) / np.sqrt(5))
    assert result.low < result.mean < result.high
    assert not result.excludes_zero

    shifted = estimate([v + 10 for v in values])
    assert shifted.excludes_zero

    # Plain floats, not NumPy scalars: these go straight into json.dumps at the end of
    # a run, and a NumPy scalar there fails after the whole job has been paid for.
    for value in (result.mean, result.sd, result.sem, result.low, result.high):
        assert type(value) is float
    assert type(result.excludes_zero) is bool


def test_a_single_trial_reports_no_spread_rather_than_nan():
    """N=1 is a real call the CLI can make, and it must not print a NaN interval that
    reads like a result."""
    result = estimate([0.4])
    assert result == Estimate(1, 0.4, 0.0, 0.0, 0.4, 0.4)


def test_a_paired_trial_differences_the_same_seed(board, logs):
    """The engine arm and the control arm must be the same draft apart from one seat."""
    donors = build_donors(board, logs)
    log: list[dict] = []
    trial = run_trial(
        board, seed=8, policy="additive", donors=donors, weeks=200, log=log
    )
    assert trial.seed == 8
    assert set(trial.engine) == {"parametric", "resample"}
    assert trial.delta("parametric") == (
        trial.engine["parametric"] - trial.control["parametric"]
    )
    assert 1 <= trial.engine_rank["parametric"] <= get_settings().teams

    record = log[0]
    assert len(record["roster"]) == get_settings().roster_spots
    assert len(record["nomination_order"]) == get_settings().total_roster_spots
    assert len(record["purchases"]) == get_settings().total_roster_spots
    assert record["punt_standings"]["Balanced"] > 0


def test_a_summary_records_the_league_it_was_measured_in():
    """A harness number without its category set is a number without provenance.

    This repo's standing rule is that a number carries the category count it was measured
    at -- phase 10 shipped with that warning, phase 13 with its mirror image -- and until
    the `league` block existed the rule lived only in prose.

    The failure it closes is specific. `compare_harness.py` differences two runs seed by
    seed, and both the nine- and eleven-category runs used seeds 0-199, so it will happily
    produce a significant-looking number across a rule change. Its own safety check does
    NOT catch that: the check is "the control seat differences to ~0", and the control is
    a price-taking bot in a symmetric room, so its win rate is pinned near 0.50 under any
    category set. A statistic that is 0.50 by construction in both arms cannot detect that
    the ruler moved, so the guard has to be the recorded category set.
    """
    result = HarnessResult(policy="walk_away", team="Me", trials=(), seconds=0.0)
    league = as_dict(result)["league"]

    settings = get_settings()
    assert league["categories"] == list(settings.categories)
    assert league["categories_to_win"] == settings.categories_to_win
    assert league["contributors"] == settings.contributors
    # Read at CALL time, like every other setting -- a run after a Settings-tab edit must
    # record the league it actually measured, not the one loaded at import.
    update_settings(categories=[*settings.categories, "pf", "fgmi"])
    assert as_dict(result)["league"]["categories_to_win"] == 6


def test_the_report_counts_seats_at_the_live_team_count():
    """`final rank: mean X/16` was a literal, and `dead last` tested `rank == 16`.

    This is the third time a league size written down as a literal has outlived the
    league: 7439ce0 pulled 24 of them out of the test suite when the roster went nine to
    seven, and f5d87b8 found `compare_harness.py` printing "the SAME NINE PLAYERS" at a
    league that rosters seven. This one is worse than a wrong caption, because at any
    count but sixteen `(ranks == 16).sum()` reports a real number for an event that is
    not dead last -- at twenty teams it counts fourth-from-last and calls it last, and
    the honest answer (zero blowups, or several) is unrecoverable from the output.

    Asserted at a team count that is NOT the default, since sixteen is exactly the value
    that makes the bug invisible.
    """
    trial = SimpleNamespace(
        engine={"resample": 0.6}, control={"resample": 0.5},
        engine_rank={"resample": 20}, control_rank={"resample": 9},
        engine_spent=190, control_spent=200, engine_legal=True, control_legal=True,
        delta=lambda scorer: 0.1,
    )
    result = HarnessResult(policy="walk_away", team="Me", trials=(trial,), seconds=1.0)

    update_settings(teams=20, team_names=["Me"] + [f"Team {i}" for i in range(2, 21)])
    report = format_result(result, scorers=("resample",))
    assert "mean 20.0/20" in report
    assert "dead last 1x" in report

    # ...and the same result read at sixteen seats calls rank 20 what it is: not last.
    update_settings(teams=16, team_names=["Me"] + [f"Team {i}" for i in range(2, 17)])
    assert "mean 20.0/16" in format_result(result, scorers=("resample",))
    assert "dead last 0x" in format_result(result, scorers=("resample",))


def test_the_adversarial_room_stays_adversarial_when_the_league_is_resized():
    """`sharks` was a sixteen-long literal cycled by `i % len(room)`.

    Section 20.19's headline is "fifteen seats bidding the live market price with no
    stars premium", and seat 0 is a price-taker only so that the CONTROL arm plays the
    same manager in every room. Cycled into a twenty-team league the literal handed seat
    16 the price-taker back, quietly putting a second non-adversary in the adversarial
    room -- and no assertion depended on the composition, so nothing would have said so.

    Sixteen seats must be unchanged, because §20.19's published numbers were taken there.
    """
    at16 = room_profiles("sharks", tuple(f"T{i}" for i in range(16)))
    assert at16 == ("price_taker",) + ("sharp",) * 15

    at20 = room_profiles("sharks", tuple(f"T{i}" for i in range(20)))
    assert at20.count("price_taker") == 1, at20
    assert at20 == ("price_taker",) + ("sharp",) * 19


def test_a_summary_records_what_the_room_actually_was_not_what_it_was_called():
    """Invariant 14, second half. `mixed` cycles, so its NAME is not its composition.

    At sixteen seats `mixed` is four price-takers of sixteen; at twenty it is five of
    twenty and `sharp` holds at two, so the sharp share falls 12.5% -> 10%. That is a
    limit of a proportional room rather than a bug, but a summary that records only the
    name lets two genuinely different markets be differenced as though they matched --
    and `compare_harness.py` compares the name.
    """
    result = HarnessResult(policy="walk_away", team="Me", trials=(), seconds=0.0,
                           room="mixed")

    update_settings(teams=16, team_names=["Me"] + [f"Team {i}" for i in range(2, 17)])
    at16 = as_dict(result)["room_composition"]
    update_settings(teams=20, team_names=["Me"] + [f"Team {i}" for i in range(2, 21)])
    at20 = as_dict(result)["room_composition"]

    assert sum(at16.values()) == 16 and sum(at20.values()) == 20
    assert at16["price_taker"] == 4 and at20["price_taker"] == 5
    assert at16["sharp"] == at20["sharp"] == 2
    assert at16 != at20, "the drift this field exists to expose"
