"""The live projections layer: preseason projection + this season's box scores.

Synthetic game rows throughout. The real cache is redirected away in conftest, and no
test here reaches the network.
"""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from backend.fbb import workspace
from backend.fbb.model.variance import (
    RAW_STATS, load_covariance_fit, projection_errors, weekly_covariance,
)
from backend.fbb.projections import live
from backend.fbb.sim.gamelogs import GameRows
from backend.fbb.sim.week import sample_weeks
from backend.tests.conftest import make_player

COL = {s: i for i, s in enumerate(RAW_STATS)}
DEN = 1610612743      # Denver's NBA team id
LAL = 1610612747


def _on(team: str, player):
    return replace(player, team=team)


def _player(name: str | None = None, **kw):
    """A projection whose points are its makes: PTS = 2 FGM + 3PM + FTM, as in every
    real box score and (to rounding) every Hashtag line. The fitted Omega has learned
    that identity, so a fixture that breaks it updates in directions no real line would.
    """
    p = make_player(name, **kw)
    return replace(p, pts=2 * p.fgm + p.fg3m + p.ftm)


def _line(player) -> np.ndarray:
    return np.array([getattr(player, s) for s in RAW_STATS], dtype=float)


def _rows(games: list[tuple[int, int, np.ndarray, float]]) -> GameRows:
    """(person_id, team_id, stat line over RAW_STATS, minutes), one game each, in date
    order."""
    return GameRows(
        season="2026-27",
        person_id=np.array([g[0] for g in games], dtype=np.int64),
        team_id=np.array([g[1] for g in games], dtype=np.int64),
        game_id=np.arange(len(games), dtype=np.int64),
        date=np.array([20261020 + i for i in range(len(games))], dtype=np.int64),
        stats=np.array([g[2] for g in games], dtype=float),
        minutes=np.array([g[3] for g in games], dtype=float),
    )


def _hot(player, scale: float = 1.5) -> np.ndarray:
    """A game at `scale` times the projection, every stat."""
    return _line(player) * scale


# -- the posterior -----------------------------------------------------------------

def test_no_games_is_the_prior_exactly():
    fit = load_covariance_fit()
    prior = _line(_player())[None]
    rates, omega, gain = live.posterior(prior, prior * 3, np.array([0.0]), fit)
    assert np.allclose(rates, prior)
    assert np.allclose(omega[0], fit.projection_error)
    assert not gain.any()


def test_more_games_move_further_and_shrink_the_error():
    fit = load_covariance_fit()
    prior = _line(_player())[None]
    seen = prior * 1.4
    moved, traces = [], []
    for n in (1, 5, 20, 60):
        rates, omega, _ = live.posterior(prior, seen, np.array([float(n)]), fit)
        moved.append(rates[0, COL["pts"]] - prior[0, COL["pts"]])
        traces.append(np.trace(omega[0]))
    assert all(a < b for a, b in zip(moved, moved[1:]))
    assert all(a > b for a, b in zip(traces, traces[1:]))
    # Never past the evidence: the posterior sits between projection and sample.
    assert 0 < moved[-1] < seen[0, COL["pts"]] - prior[0, COL["pts"]]


def test_points_stay_the_sum_of_their_makes():
    fit = load_covariance_fit()
    prior = _line(_player())[None]
    seen = _line(_player(fgm=10.0, fga=18.0, ftm=7.0, fta=8.0, fg3m=3.0))[None]
    r = live.posterior(prior, seen, np.array([6.0]), fit)[0][0]
    assert r[COL["pts"]] == pytest.approx(2 * r[COL["fgm"]] + r[COL["fg3m"]] + r[COL["ftm"]])


def test_a_points_total_adds_nothing_its_makes_did_not_say():
    """Regression: PTS was updated as a twelfth stat. It is 2 FGM + 3PM + FTM in every box
    score, so (Omega + S/n) was near-singular and the solve put huge offsetting weights on
    it -- two games of 8.5-for-21 raised Jokic's FGM 10.5 -> 11.7 and PTS 28.4 -> 31.9.
    Points are now derived, so the sample's own PTS column cannot move anything."""
    fit = load_covariance_fit()
    prior = _line(_player(fgm=10.5, fga=18.3, ftm=5.6, fta=6.8, fg3m=1.8))[None]
    seen = _line(_player(fgm=8.5, fga=21.0, ftm=5.0, fta=6.0, fg3m=2.0))[None]
    off = seen.copy()
    off[0, COL["pts"]] += 10.0
    a = live.posterior(prior, seen, np.array([2.0]), fit)
    b = live.posterior(prior, off, np.array([2.0]), fit)
    assert np.allclose(a[0], b[0]) and np.allclose(a[1], b[1])
    assert a[0][0, COL["fgm"]] < 11.2
    # The carried error obeys the identity too: no variance in 2 FGM + 3PM + FTM - PTS.
    v = np.zeros(len(RAW_STATS))
    v[[COL["fgm"], COL["fg3m"], COL["ftm"], COL["pts"]]] = (2.0, 1.0, 1.0, -1.0)
    assert v @ a[1][0] @ v == pytest.approx(0.0, abs=1e-9)


def test_the_posterior_is_a_feasible_box_score():
    fit = load_covariance_fit()
    prior = _line(make_player(fgm=0.4, fga=0.5, fg3m=0.4, ftm=0.1, fta=0.1, pts=1.3))[None]
    wild = prior.copy()
    wild[0, COL["fgm"]] = 6.0     # an impossible sample: makes far past attempts
    rates, _, _ = live.posterior(prior, wild, np.array([30.0]), fit)
    r = rates[0]
    assert (r >= 0).all()
    assert r[COL["fgm"]] <= r[COL["fga"]]
    assert r[COL["ftm"]] <= r[COL["fta"]]
    assert r[COL["fg3m"]] <= r[COL["fgm"]]


def test_drift_ramps_in_and_never_exceeds_the_preseason_error():
    fit = load_covariance_fit()
    prior = np.repeat(_line(_player())[None], 3, axis=0)
    _, omega_post, _ = live.posterior(prior, prior, np.array([0.0, 1.0, 80.0]), fit)
    carried = live.live_error(omega_post, fit)
    preseason = np.trace(fit.projection_error)
    assert np.allclose(carried[0], fit.projection_error)          # no games: unchanged
    assert all(np.trace(c) <= preseason + 1e-9 for c in carried)
    # A full season of games: the whole fitted drift is on top of the posterior.
    assert np.allclose(carried[2], omega_post[2] + fit.drift_error)


# -- applying it to players --------------------------------------------------------

def test_apply_live_updates_only_players_who_played():
    jokic = _on("DEN", _player("Jokic", fgm=10.0, fga=19.0, ftm=6.0, fta=7.0))
    bench = _on("DEN", _player("Bench", fgm=1.5, fga=3.5))
    rows = _rows([(jokic.person_id, DEN, _hot(jokic), 36.0)] * 4)
    out = live.apply_live([jokic, bench], rows)

    assert out[1] == bench
    assert out[0].live_games == 4
    assert out[0].pts > jokic.pts
    assert out[0].projection_error is not None
    assert out[0].team == "DEN"                  # same team, the source's spelling kept
    assert out[0].mpg > jokic.mpg                # minutes follow the attempts' gain


def test_a_traded_player_takes_the_team_of_his_latest_game():
    p = _on("DEN", _player("Traded"))
    rows = _rows([(p.person_id, DEN, _line(p), 30.0), (p.person_id, LAL, _line(p), 30.0)])
    assert live.apply_live([p], rows)[0].team == "LAL"


def test_a_trade_restarts_the_update_from_the_trade_date():
    """Twenty games on the old team at his projection, then three hot ones on the new.
    Pooled, the twenty outvote the three; restarted with the preseason Omega at the
    trade, the new role counts as fresh evidence, and he carries more uncertainty."""
    p = _on("DEN", _player("Traded", mpg=30.0))
    before = [(p.person_id, DEN, _line(p), 30.0)] * 20
    traded = live.apply_live([p], _rows(before + [(p.person_id, LAL, _hot(p), 36.0)] * 3))[0]
    stayed = live.apply_live([p], _rows(before + [(p.person_id, DEN, _hot(p), 36.0)] * 3))[0]

    fit = load_covariance_fit()
    assert traded.live_games == stayed.live_games == 23
    assert traded.pts > stayed.pts > p.pts
    assert traded.mpg > stayed.mpg > p.mpg
    k = len(RAW_STATS)
    trace = lambda q: np.trace(np.reshape(q.projection_error, (k, k)))  # noqa: E731
    assert trace(stayed) < trace(traded) <= np.trace(fit.projection_error) + 1e-9
    # Exactly a fresh three-game update of where the twenty left him.
    at_trade = live.apply_live([p], _rows(before))[0]
    fresh = live.posterior(_line(at_trade)[None], _hot(p)[None], np.array([3.0]), fit)[0][0]
    assert _line(traded) == pytest.approx(fresh)


def test_stints_follow_the_dates_not_the_row_order():
    p = _on("DEN", _player("Traded"))
    rows = _rows([(p.person_id, DEN, _line(p), 30.0)] * 5 + [(p.person_id, LAL, _hot(p), 34.0)] * 2)
    shuffled = np.random.default_rng(3).permutation(len(rows.person_id))
    mixed = replace(rows, person_id=rows.person_id[shuffled], team_id=rows.team_id[shuffled],
                    game_id=rows.game_id[shuffled], date=rows.date[shuffled],
                    stats=rows.stats[shuffled], minutes=rows.minutes[shuffled])
    assert live.apply_live([p], mixed)[0] == live.apply_live([p], rows)[0]


def test_a_source_alias_for_the_same_team_is_not_a_trade():
    p = _on("SA", _player("Spurs"))          # Hashtag writes SA, the NBA SAS
    rows = _rows([(p.person_id, 1610612759, _line(p), 30.0)])
    assert live.apply_live([p], rows)[0].team == "SA"


# -- the model reads each player's own error ---------------------------------------

def test_a_live_player_carries_less_projection_error_into_the_week():
    fit = load_covariance_fit()
    p = _player(gp=82)
    rows = _rows([(p.person_id, DEN, _line(p), 30.0)] * 40)
    updated = live.apply_live([p], rows)[0]

    errors = projection_errors([p, updated], fit)
    assert np.allclose(errors[0], fit.projection_error)
    assert np.trace(errors[1]) < np.trace(errors[0])

    same_rates = replace(updated, **{s: getattr(p, s) for s in RAW_STATS})
    week = weekly_covariance([p, same_rates], replacement=None, fit=fit)
    pts = COL["pts"]
    assert week.cov[1, pts, pts] < week.cov[0, pts, pts]


def test_the_sampler_is_unchanged_when_omega_is_the_preseason_one():
    fit = load_covariance_fit()
    players = [make_player(pts=25.0), make_player(pts=10.0, fga=8.0, fgm=4.0)]
    rates = np.array([_line(p) for p in players])
    played = np.array([3, 4])
    default = sample_weeks(rates, played, 50, np.random.default_rng(7), fit=fit)
    explicit = sample_weeks(rates, played, 50, np.random.default_rng(7), fit=fit,
                            omega=projection_errors(players, fit))
    assert np.array_equal(default.games, explicit.games)


# -- only the season helper goes live ----------------------------------------------

def _write_logs(path, rows: GameRows) -> None:
    np.savez_compressed(
        path, season=np.array(rows.season), game_person=rows.person_id,
        game_team=rows.team_id, game_id=rows.game_id, game_date=rows.date,
        game_stats=rows.stats, game_minutes=rows.minutes,
    )


@pytest.fixture
def live_logs(tmp_path, monkeypatch):
    """A real projections pool, a logs file with one hot game for its best player, and
    the workspace restored afterwards."""
    from backend.fbb.projections.pool import load_pool

    star = max(load_pool().players, key=lambda p: p.pts)
    path = tmp_path / "game_logs_live.npz"
    _write_logs(path, _rows([(star.person_id, DEN, _hot(star, 2.0), 40.0)]))
    monkeypatch.setenv("FBB_LIVE_LOGS_PATH", str(path))
    monkeypatch.setattr(workspace, "_active", None)
    return star


def test_scripts_and_the_draft_helper_see_the_projections_as_saved(live_logs):
    from backend.fbb.projections.pool import load_pool

    for name in (None, workspace.DRAFT):
        workspace._active = name
        got = load_pool().by_id()[live_logs.person_id]
        assert got.live_games == 0 and got.pts == live_logs.pts


def test_the_season_helper_sees_them_updated(live_logs):
    from backend.fbb.pricing.board import static_board
    from backend.fbb.projections.pool import load_pool

    workspace._active = workspace.SEASON
    got = load_pool().by_id()[live_logs.person_id]
    assert got.live_games == 1 and got.pts > live_logs.pts
    # The board is keyed on the pool, so it carries the update too.
    row = next(r for r in static_board().rows() if r["person_id"] == live_logs.person_id)
    assert row["live_games"] == 1


def test_a_board_before_a_day_folds_in_only_the_games_before_it(live_logs):
    """The Player Stats tab's week-ago ranks: `before` cuts the logs at a day. The hot
    game is on 2026-10-20, so a board before that day is the projections as saved, and
    one from the day after carries the game."""
    from datetime import date

    from backend.fbb.pricing.board import static_board

    workspace._active = workspace.SEASON

    def row(board):
        return next(r for r in board.rows() if r["person_id"] == live_logs.person_id)

    before = static_board(before=date(2026, 10, 20))
    after = static_board(before=date(2026, 10, 21))
    assert row(before)["live_games"] == 0
    assert row(before)["baseline_value"] == row(static_board(live=False))["baseline_value"]
    assert row(after)["live_games"] == 1
    assert row(after)["baseline_value"] == row(static_board())["baseline_value"]


def test_minutes_move_by_the_attempts_only_weight_not_the_gain_diagonal():
    """Regression: the fga diagonal of K was used for minutes, and it is several times
    the weight attempts alone deserve -- one overtime game put the Nuggets atop MPG."""
    from backend.fbb.model.variance import per_game_covariance

    fit = load_covariance_fit()
    p = _player(mpg=35.0)
    rows = _rows([(p.person_id, DEN, _line(p), 35.0), (p.person_id, DEN, _line(p), 44.0)])
    moved = live.apply_live([p], rows)[0].mpg - p.mpg
    fga = COL["fga"]
    omega = fit.projection_error[fga, fga]
    noise = per_game_covariance(_line(p)[None], fit)[0, fga, fga] / 2
    assert moved == pytest.approx((omega / (omega + noise)) * 4.5)
    _, _, gain = live.posterior(_line(p)[None], _line(p)[None], np.array([2.0]), fit)
    assert moved < gain[0, fga, fga] * 4.5


# -- free-throw percentage ---------------------------------------------------------

def test_a_low_volume_shooter_keeps_a_sane_percentage_through_games_without_a_free_throw():
    """The bug that put mid shooters at exactly 100% or under 40% on the Player Stats tab.
    Three games without a free throw drove a 0.74 FTA shooter's attempts toward zero; his
    makes, updated separately, went to 0, and the percentage was a ratio of two near-zero
    numbers. A percentage is now updated as a percentage, so missing evidence leaves it
    where the projection put it."""
    fit = load_covariance_fit()
    p = _player(mpg=10.0, ftm=0.55, fta=0.74, fgm=1.5, fga=3.5, fg3m=0.4, reb=2.0,
                ast=1.0, stl=0.3, blk=0.2, tov=0.5)
    quiet = _line(p).copy()
    quiet[COL["ftm"]] = quiet[COL["fta"]] = 0.0
    quiet[COL["pts"]] = 2 * quiet[COL["fgm"]] + quiet[COL["fg3m"]]
    rates = live.posterior(_line(p)[None], quiet[None], np.array([3.0]), fit)[0][0]
    assert rates[COL["ftm"]] / rates[COL["fta"]] == pytest.approx(0.55 / 0.74)
    assert rates[COL["pts"]] == pytest.approx(
        2 * rates[COL["fgm"]] + rates[COL["fg3m"]] + rates[COL["ftm"]])


def test_free_throw_percentage_moves_by_attempts_seen_not_by_volume():
    """A prior worth K attempts: a few makes on a few attempts barely move it, and the
    same percentage on many attempts moves it most of the way. Either way it stays a
    weighted mean of two percentages, so it can never leave [0, 1]."""
    fit = load_covariance_fit()
    p = _player(mpg=30.0, ftm=4.0, fta=5.0)
    perfect = _line(p).copy()
    perfect[COL["ftm"]] = perfect[COL["fta"]]
    few = live.posterior(_line(p)[None], perfect[None], np.array([1.0]), fit)[0][0]
    many = live.posterior(_line(p)[None], perfect[None], np.array([60.0]), fit)[0][0]
    pct = [r[COL["ftm"]] / r[COL["fta"]] for r in (few, many)]
    assert 0.8 < pct[0] < 0.82
    assert pct[0] < pct[1] < 1.0


def test_a_page_updated_mid_season_does_not_count_the_games_before_it_twice(live_logs):
    """The hot game is on 2026-10-20. A page Hashtag updated that day has not seen it; one
    updated the day after already has, and folding it in again would count it twice."""
    from datetime import date

    from backend.fbb.projections import pool as pool_module

    workspace._active = workspace.SEASON
    for updated, games in ((date(2026, 10, 20), 1), (date(2026, 10, 21), 0)):
        pool_module._load_cached.cache_clear()
        with pytest.MonkeyPatch.context() as m:
            m.setattr(pool_module, "updated_on", lambda path, d=updated: d)
            assert pool_module.load_pool().by_id()[live_logs.person_id].live_games == games
    pool_module._load_cached.cache_clear()


def test_the_update_date_is_read_from_the_pages_byline(tmp_path):
    from datetime import date

    from backend.fbb.projections.hashtag import updated_on

    page = tmp_path / "page.html"
    page.write_text("<p><strong>Updated:</strong> 30 September 2026 by Joseph Mamone</p>")
    assert updated_on(page) == date(2026, 9, 30)
    page.write_text("<p>no byline</p>")
    assert updated_on(page) is None
    assert updated_on(tmp_path / "missing.html") is None


# -- players the projections do not list ---------------------------------------------

BAMBA = 1628964
UTA = 1610612762


def _named(rows: GameRows, names: dict[int, str]) -> GameRows:
    return replace(rows, name=np.array([names[int(p)] for p in rows.person_id]))


def test_a_player_the_page_does_not_list_is_projected_from_his_games():
    """Mo Bamba: 20 minutes a game, and not on the saved page. He used to drop out of the
    pool, so his roster slot was valued as a waiver stand-in. Now he is added, starting
    from the fitted population prior and moved by his games."""
    listed = _on("DEN", _player("Listed", positions=("C",)))
    big = np.array([3.0, 5.0, 1.0, 1.5, 0.5, 7.5, 7.0, 1.0, 0.5, 2.0, 1.0, 2.5])
    rows = _named(_rows([(BAMBA, UTA, big, 22.0)] * 8 + [(listed.person_id, DEN, _line(listed), 30.0)]),
                  {BAMBA: "Mo Bamba", listed.person_id: "Listed"})
    fit = load_covariance_fit()

    added = live.unprojected_players([listed], rows, fit, listed={BAMBA: "C", listed.person_id: "C"})

    assert [p.name for p in added] == ["Mo Bamba"]          # nobody listed is duplicated
    bamba = added[0]
    prior = fit.unprojected
    assert bamba.person_id == BAMBA and bamba.team == "UTA"
    assert bamba.positions == ("C",)                         # read through the page's own map
    assert bamba.live_games == 8 and bamba.gp == prior.gp
    assert bamba.pf_source == "unprojected"
    assert bamba.projection_error is not None
    blk, reb = RAW_STATS.index("blk"), RAW_STATS.index("reb")
    # Between the population and his games, and most of the way to his games: the prior's
    # error is the spread of a whole population, not of one man's projection.
    assert prior.mean[blk] < bamba.blk < 2.0
    assert bamba.blk - prior.mean[blk] > 0.5 * (2.0 - prior.mean[blk])
    assert prior.mean[reb] < bamba.reb < 7.0
    assert bamba.pts == pytest.approx(2 * bamba.fgm + bamba.fg3m + bamba.ftm)


def test_unlisted_players_need_names_and_the_fit_section():
    """Without the NBA's spelling there is nothing to call him, and without section 6
    there is no prior: both leave the pool exactly as the page has it."""
    rows = _rows([(BAMBA, UTA, np.ones(len(RAW_STATS)), 20.0)])
    fit = load_covariance_fit()
    assert live.unprojected_players([], rows, fit, listed={}) == []
    named = _named(rows, {BAMBA: "Mo Bamba"})
    assert live.unprojected_players([], named, replace(fit, unprojected=None), listed={}) == []
    # And with neither problem, a player the NBA lists nowhere covers no slot at all.
    assert live.unprojected_players([], named, fit, listed={})[0].positions == ()


def test_a_synthetic_id_rookie_is_matched_by_name_not_added_twice():
    """`align_ids` moves a synthetic-id rookie's games onto his projection; only what is
    left over is unlisted."""
    rookie = _player("Cooper Flagg", person_id=900_000_123)
    rows = _named(_rows([(1642843, DEN, _line(rookie), 30.0)]), {1642843: "Cooper Flagg"})
    assert live.unprojected_players([rookie], rows, listed={}) == []


# -- the team he is on today ------------------------------------------------------

ORL = 1610612753
FETCHED = 20261201          # the roster list's day; `_rows` dates its games from 20261020


def test_a_signing_moves_a_player_before_he_plays():
    """Kevin Porter Jr.: projected a Buck, signed by the Magic, no game for either. The
    logs cannot move him; the NBA's roster list does."""
    kpj = _on("MIL", _player("Kevin Porter Jr."))
    rosters = (FETCHED, {kpj.person_id: ("Kevin Porter Jr.", "ORL")})
    assert live.current_teams([kpj], None, rosters)[0].team == "ORL"


def test_a_released_player_is_a_free_agent_and_so_is_one_never_signed():
    from backend.fbb.sim.schedule import FREE_AGENT

    waived = _on("UTA", _player("Waived"))
    unsigned = _on("POR", _player("Unsigned"))
    rows = _rows([(waived.person_id, UTA, _line(waived), 20.0)])
    rosters = (FETCHED, {waived.person_id: ("Waived", None)})
    got = live.current_teams([waived, unsigned], rows, rosters)
    assert [p.team for p in got] == [FREE_AGENT, FREE_AGENT]


def test_the_list_keeps_the_projections_spelling_of_the_same_team():
    spur = _on("SA", _player("Spurs"))
    assert live.current_teams([spur], None, (FETCHED, {spur.person_id: ("Spurs", "SAS")}))[0].team == "SA"


def test_a_game_since_the_list_was_fetched_outranks_it():
    """Signed today, played tonight: the evening poll refetches the logs, not the list,
    so tonight's game knows his team and the morning's list does not. A game BEFORE the
    list's day is older news than it."""
    p = _on("DEN", _player("Signed"))
    rosters = (FETCHED, {p.person_id: ("Signed", "LAL")})
    tonight = replace(_rows([(p.person_id, ORL, _line(p), 20.0)]), date=np.array([FETCHED]))
    earlier = _rows([(p.person_id, ORL, _line(p), 20.0)])
    assert live.current_teams([_on("ORL", p)], tonight, rosters)[0].team == "ORL"
    assert live.current_teams([_on("ORL", p)], earlier, rosters)[0].team == "LAL"


def test_a_player_the_list_lacks_keeps_his_team_if_he_has_games_or_no_real_id():
    """Absent from a list of everyone on a roster this season means never signed -- unless
    he has played, or is a synthetic-id rookie it cannot name."""
    played = _on("DEN", _player("Played"))
    rookie = _on("CHI", _player("Some Rookie", person_id=900_000_124))
    rows = _rows([(played.person_id, DEN, _line(played), 20.0)])
    got = live.current_teams([played, rookie], rows, (FETCHED, {1: ("Someone Else", "BOS")}))
    assert [p.team for p in got] == ["DEN", "CHI"]


def test_a_synthetic_id_rookie_is_placed_by_his_name():
    rookie = _on("CHI", _player("Caleb Wilson", person_id=900_000_125))
    rosters = (FETCHED, {1643410: ("Caleb Wilson", "MIA")})
    assert live.current_teams([rookie], None, rosters)[0].team == "MIA"


def test_without_a_roster_list_nothing_moves():
    p = _on("MIL", _player("Anyone"))
    assert live.current_teams([p], None, (0, {}))[0] is p


def test_the_season_helper_puts_the_pool_on_todays_rosters(live_logs):
    """End to end, through the file the morning fetch writes."""
    import json

    from backend.fbb.projections.pool import load_pool

    star = live_logs
    assert star.team != "ORL"
    live.rosters_path().write_text(json.dumps({
        "fetched": "2026-12-01", "players": {str(star.person_id): [star.name, "ORL"]},
    }))
    workspace._active = workspace.SEASON
    assert load_pool().by_id()[star.person_id].team == "ORL"
    workspace._active = workspace.DRAFT          # the draft helper prices the page as saved
    assert load_pool().by_id()[star.person_id].team == star.team


def test_the_position_map_is_learned_from_the_page():
    players = [_player(positions=("PG", "SG")) for _ in range(3)] + [_player(positions=("SG",))]
    listed = {p.person_id: "G" for p in players}
    assert live.position_map(players, listed) == {"G": ("PG", "SG")}


def test_the_season_helper_adds_an_unlisted_player_to_the_pool(tmp_path, monkeypatch):
    """End to end: the saved page plus one stranger in the logs. Only the season helper
    sees him; the draft helper and scripts see the page exactly."""
    import json

    from backend.fbb.projections.pool import load_pool

    path = tmp_path / "game_logs_live.npz"
    line = np.array([3.0, 5.0, 1.0, 1.5, 0.5, 7.5, 7.0, 1.0, 0.5, 2.0, 1.0, 2.5])
    rows = _rows([(BAMBA, UTA, line, 22.0)] * 3)
    np.savez_compressed(
        path, season=np.array(rows.season), game_person=rows.person_id,
        game_team=rows.team_id, game_id=rows.game_id, game_date=rows.date,
        game_stats=rows.stats, game_minutes=rows.minutes,
        game_name=np.array(["Mo Bamba"] * 3),
    )
    monkeypatch.setenv("FBB_LIVE_LOGS_PATH", str(path))
    # The map is learned from the page, so the page's centres need their listing too.
    centres = {str(p.person_id): "C" for p in load_pool().players if p.positions == ("C",)}
    live.positions_path().write_text(json.dumps({**centres, str(BAMBA): "C"}))
    monkeypatch.setattr(workspace, "_active", None)

    workspace._active = workspace.DRAFT
    assert BAMBA not in load_pool().by_id()
    workspace._active = workspace.SEASON
    bamba = load_pool().by_id()[BAMBA]
    assert bamba.live_games == 3 and bamba.positions == ("C",) and bamba.team == "UTA"
