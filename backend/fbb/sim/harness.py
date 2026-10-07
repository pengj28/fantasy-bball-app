"""Paired-seed trials, and confidence intervals on everything that comes out.

PAIRING IS THE WHOLE POINT. Seed-to-seed variation in a draft dwarfs the effect being
measured: which players get nominated when, which bot happens to want the same centre
you do, whether a run of stars lands early. Section 13.2 therefore specifies common
random numbers -- run the SAME seed twice, once with the engine in seat "Me" and once
with a bot there, and difference the two. Everything that is about the seed rather than
about the engine cancels, and what is left is the effect.

HOW FAR THE PAIRING ACTUALLY HOLDS, stated honestly because it is easy to oversell. The
two arms are bitwise identical until the engine's first bid differs from the bot's, and
after that the drafts diverge -- different players are gone, so nominations differ, so
prices differ. What the design guarantees is that nothing diverges for a reason unrelated
to the engine:

  * bot personalities are keyed on (seed, seat), so all fifteen bots are identical
    between arms;
  * each bot's taste for each player is keyed on (seed, seat, player), so a bot values a
    player the same in both arms whenever the lot comes up;
  * the nomination draw and the tie-break draw are keyed on (seed, lot number), so the
    same lot index makes the same choice from whatever set is in front of it;
  * the resample scorer's week draws are keyed on (seed, person_id), so a player who
    ends up on either arm's roster lives the same simulated season in both.

Without those four, a paired run would be two unrelated drafts and the pairing would buy
nothing but a shared random seed.

REPORT SEM AND A 95% CI ON EVERY NUMBER, and treat a single run as noise. Section 12
records the history that makes this non-negotiable: an informal "0.54 vs 0.50" at N=4
did not survive, an N=50 re-test straddled zero, and only at N=200 did the sign become
statistically real -- in the unfavourable direction.
"""
from __future__ import annotations

import json
import multiprocessing
import time
from concurrent import futures
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
from scipy import stats

from ..league.state import DraftState
from ..settings import get_settings
from .auction import AuctionResult, run_auction
from .profiles import DEFAULT_ROOM, room_profiles
from .resample import Donors, resample_scores
from .scorer import (
    LeagueScores, category_profile, legal_lineups, parametric_scores, roster_names,
)
from .seats import EngineSeat, strategy_weights

SCORERS: tuple[str, ...] = ("parametric", "resample")


@dataclass(frozen=True)
class Trial:
    """One paired trial: the same seed, run with the engine and without it."""

    seed: int
    policy: str

    #: scorer -> the seat's average matchup win probability, engine arm.
    engine: Mapping[str, float]
    control: Mapping[str, float]

    #: scorer -> 1-is-best finish among the league's teams. The per-draft record carries
    #: `teams`, so a rank is never read without knowing what it was out of.
    engine_rank: Mapping[str, int]
    control_rank: Mapping[str, int]

    engine_spent: int
    control_spent: int
    engine_legal: bool
    control_legal: bool
    seconds: float

    def delta(self, scorer: str) -> float:
        return self.engine[scorer] - self.control[scorer]


@dataclass(frozen=True)
class Estimate:
    """A mean with the uncertainty attached, because the mean alone has misled before."""

    n: int
    mean: float
    sd: float
    sem: float
    low: float
    high: float

    @property
    def excludes_zero(self) -> bool:
        return bool(self.low > 0.0 or self.high < 0.0)

    def __str__(self) -> str:
        verdict = "significant" if self.excludes_zero else "straddles zero"
        return (
            f"{self.mean:+.4f}  SEM {self.sem:.4f}  "
            f"95% CI [{self.low:+.4f}, {self.high:+.4f}]  ({verdict})"
        )


def estimate(values: Sequence[float]) -> Estimate:
    """Mean, SEM and a Student-t 95% interval.

    The t interval rather than 1.96 sigma: at N=10 -- the size section 12's knob sweep
    actually ran at -- the normal interval is about 12% too narrow, which is exactly the
    regime where a sweep talks itself into a result.
    """
    data = np.asarray(values, dtype=float)
    n = len(data)
    if n == 0:
        return Estimate(0, float("nan"), float("nan"), float("nan"),
                        float("nan"), float("nan"))
    mean = float(data.mean())
    if n == 1:
        return Estimate(1, mean, 0.0, 0.0, mean, mean)

    # Everything is cast back to a plain float. NumPy scalars leak all the way into
    # `json.dumps`, which refuses them, and the failure lands at the very END of a long
    # run -- after the report has printed and the summary is being written.
    sd = float(data.std(ddof=1))
    sem = float(sd / np.sqrt(n))
    half = float(stats.t.ppf(0.975, n - 1)) * sem
    return Estimate(n, mean, sd, sem, float(mean - half), float(mean + half))


@dataclass
class HarnessResult:
    policy: str
    team: str

    #: Which opponent room the trials were run in. Recorded for invariant 14's reason --
    #: a summary must say what it was a summary OF -- and it is now load-bearing, because
    #: the delta depends on the opponents at least as much as on the league shape.
    room: str = DEFAULT_ROOM
    trials: list[Trial] = field(default_factory=list)
    seconds: float = 0.0

    def deltas(self, scorer: str) -> list[float]:
        return [t.delta(scorer) for t in self.trials]

    def summary(self, scorer: str) -> Estimate:
        return estimate(self.deltas(scorer))

    def win_fraction(self, scorer: str) -> float:
        """How often the engine arm simply beat its own control. A sign test, roughly --
        useful because a mean can be dragged by a handful of disastrous drafts, and
        section 12's lead is that the failure mode is exactly that kind of tail."""
        deltas = self.deltas(scorer)
        return float(np.mean([d > 0 for d in deltas])) if deltas else float("nan")

    def ranks(self, scorer: str) -> list[int]:
        return [t.engine_rank[scorer] for t in self.trials]


def run_trial(
    board,
    seed: int,
    *,
    policy: str = "walk_away",
    donors: Donors | None = None,
    weeks: int = 2000,
    team: str | None = None,
    log: list[dict] | None = None,
    room: str = DEFAULT_ROOM,
) -> Trial:
    """One paired trial. `donors=None` runs the parametric scorer only.

    BOTH ARMS SHARE THE ROOM, which is what keeps the delta a statement about the engine
    rather than about the opponents. The control arm plays seat 0's archetype, so a room's
    delta reads as "the engine minus the manager it replaced" -- and two rooms' deltas are
    only comparable when seat 0 is the same archetype in both. `profiles.ROOMS` keeps it a
    price-taker everywhere for exactly that reason.
    """
    team = team or get_settings().my_team
    started = time.perf_counter()

    seat = EngineSeat(policy)
    engine_arm = run_auction(
        board, seed=seed, engine=seat, engine_team=team, room=room
    )
    control_arm = run_auction(board, seed=seed, room=room)

    engine_scores = _score(board, engine_arm.state, donors, weeks, seed)
    control_scores = _score(board, control_arm.state, donors, weeks, seed)

    trial = Trial(
        seed=seed,
        policy=policy,
        engine={k: v.of(team) for k, v in engine_scores.items()},
        control={k: v.of(team) for k, v in control_scores.items()},
        engine_rank={k: v.rank(team) for k, v in engine_scores.items()},
        control_rank={k: v.rank(team) for k, v in control_scores.items()},
        engine_spent=engine_arm.state.team(team).spent,
        control_spent=control_arm.state.team(team).spent,
        engine_legal=legal_lineups(board, engine_arm.state)[team],
        control_legal=legal_lineups(board, control_arm.state)[team],
        seconds=time.perf_counter() - started,
    )

    if log is not None:
        log.append(_draft_record(board, team, trial, engine_arm, seat))
    return trial


def run_harness(
    board,
    *,
    n: int = 50,
    policy: str = "walk_away",
    donors: Donors | None = None,
    weeks: int = 2000,
    team: str | None = None,
    first_seed: int = 0,
    log_path: Path | None = None,
    progress=None,
    jobs: int = 1,
    season: str | None = None,
    ablation: str | None = None,
    room: str = DEFAULT_ROOM,
) -> HarnessResult:
    """Run `n` paired trials on consecutive seeds, on one core or several.

    `jobs > 1` spreads the seeds over worker PROCESSES. It cannot change a single
    number: a trial is a pure function of its seed -- all four RNG streams are keyed on
    it and nothing crosses between trials -- so the workers just decide what order the
    answers arrive in, and the trials are sorted back into seed order before anything
    reads them. It is here because a paired trial costs ~4 minutes after S1's frontier,
    and N=200 serially is thirteen hours.

    A worker rebuilds the board and the donors itself rather than receiving them, which
    costs a few seconds once per process and avoids pickling a board through a pipe.
    `season` and `ablation` exist only to tell a worker how to rebuild.
    """
    team = team or get_settings().my_team
    result = HarnessResult(policy=policy, team=team, room=room)
    records: list[dict] = []
    started = time.perf_counter()
    seeds = [first_seed + i for i in range(n)]

    if jobs <= 1:
        for i, seed in enumerate(seeds):
            trial = run_trial(
                board, seed, policy=policy, donors=donors,
                weeks=weeks, team=team, log=records, room=room,
            )
            result.trials.append(trial)
            if progress is not None:
                progress(i + 1, n, trial)
    else:
        by_seed: dict[int, tuple[Trial, dict]] = {}
        context = multiprocessing.get_context("spawn")
        with futures.ProcessPoolExecutor(
            max_workers=jobs, mp_context=context, initializer=_init_worker,
            initargs=(policy, weeks, team, season, ablation, room),
        ) as pool:
            pending = {pool.submit(_run_one, seed): seed for seed in seeds}
            for done, future in enumerate(futures.as_completed(pending), start=1):
                trial, record = future.result()
                by_seed[trial.seed] = (trial, record)
                if progress is not None:
                    progress(done, n, trial)
        for seed in seeds:
            trial, record = by_seed[seed]
            result.trials.append(trial)
            records.append(record)

    result.seconds = time.perf_counter() - started
    if log_path is not None:
        _write_log(log_path, records)
    return result


#: Per-worker state. Built once per process by `_init_worker`, because building the
#: board and the donors costs seconds and a trial costs minutes.
_WORKER: dict = {}


def _init_worker(policy, weeks, team, season, ablation, room=DEFAULT_ROOM) -> None:
    from ..pricing.board import static_board
    from .gamelogs import load_weekly_logs
    from .resample import build_donors

    if ablation is not None:
        # Phase 14 retired the only ablation there was (S4's schedule term: its columns
        # no longer exist, and zeroing their old positions would silently corrupt the
        # covariance). An ablation name this worker does not know must not run as if it
        # had been applied -- that is an A/B with both arms identical, reported as a result.
        raise ValueError(f"unknown ablation {ablation!r}")
    board = static_board()
    donors = build_donors(board, load_weekly_logs(season)) if season else None
    _WORKER.update(board=board, donors=donors, policy=policy, weeks=weeks, team=team,
                   room=room)


def _run_one(seed: int) -> tuple[Trial, dict]:
    records: list[dict] = []
    trial = run_trial(
        _WORKER["board"], seed, policy=_WORKER["policy"], donors=_WORKER["donors"],
        weeks=_WORKER["weeks"], team=_WORKER["team"], log=records,
        room=_WORKER["room"],
    )
    return trial, records[0]


def _score(
    board, state: DraftState, donors: Donors | None, weeks: int, seed: int
) -> dict[str, LeagueScores]:
    scores = {"parametric": parametric_scores(board, state)}
    if donors is not None:
        scores["resample"] = resample_scores(
            board, state, donors, weeks=weeks, seed=seed
        )
    return scores


def _draft_record(
    board, team: str, trial: Trial, arm: AuctionResult, seat: EngineSeat
) -> dict:
    """Everything section 16.4 asks to log per draft, plus what diagnosis needs.

    Punt standings are taken at the FINAL state, where they describe what was built
    rather than what was intended; nomination order is the full lot sequence, because a
    tail pathology may well be "the draft where three centres came up in the first five
    lots"; and every purchase is kept so a bad draft can be replayed by hand.
    """
    state = arm.state
    settings = get_settings()
    return {
        "seed": trial.seed,
        "policy": trial.policy,
        # The league this draft was played in. Recorded rather than assumed, so a
        # reader of the log never has to guess what "rank 3" was out of.
        "teams": settings.teams,
        "roster_spots": settings.roster_spots,
        "delta": {s: trial.delta(s) for s in trial.engine},
        "engine": dict(trial.engine),
        "control": dict(trial.control),
        "rank": dict(trial.engine_rank),
        "spent": trial.engine_spent,
        "legal_lineup": trial.engine_legal,
        "roster": list(roster_names(board, state, team)),
        "prices": [p.price for p in state.team(team).purchases],
        "punt_standings": strategy_weights(board, state, team),
        "category_totals": dict(category_profile(board, state, team)),
        "nomination_order": list(arm.nomination_order()),
        "purchases": [
            {"person_id": p.person_id, "team": p.team, "price": p.price}
            for p in state.purchases
        ],
        "engine_bids": [
            {k: entry[k] for k in ("lot", "person_id", "market", "crossing",
                                   "expected_clearing", "bid", "leader")}
            for entry in seat.log
        ],
    }


def _write_log(path: Path, records: Sequence[Mapping]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")


def format_result(result: HarnessResult, scorers: Sequence[str] = SCORERS) -> str:
    """The report. Every headline number carries its own interval."""
    lines = [
        f"policy {result.policy!r}, seat {result.team!r}, "
        f"N={len(result.trials)} paired trials, {result.seconds:.0f}s",
        "",
    ]
    # The league size is read at CALL time, not written down. This line printed a
    # hardcoded "/16" and counted `ranks == 16` as dead last until 2026-09-24, which
    # at any other team count reports a real number for a meaningless event -- the
    # same stale-literal failure 7439ce0 pulled out of 24 tests and f5d87b8 out of
    # compare_harness.py.
    seats = get_settings().teams
    for scorer in scorers:
        if not result.trials or scorer not in result.trials[0].engine:
            continue
        engine = estimate([t.engine[scorer] for t in result.trials])
        control = estimate([t.control[scorer] for t in result.trials])
        delta = result.summary(scorer)
        ranks = np.array(result.ranks(scorer))
        lines += [
            f"  {scorer}:",
            f"    engine   {engine.mean:.4f}  (SEM {engine.sem:.4f})",
            f"    control  {control.mean:.4f}  (SEM {control.sem:.4f})",
            f"    DELTA    {delta}",
            f"    engine beat its own control in "
            f"{result.win_fraction(scorer) * 100:.0f}% of trials",
            f"    final rank: mean {ranks.mean():.1f}/{seats}, "
            f"best {ranks.min()}, worst {ranks.max()}, "
            f"dead last {int((ranks == seats).sum())}x",
            "",
        ]

    spent = np.array([t.engine_spent for t in result.trials], dtype=float)
    control_spent = np.array([t.control_spent for t in result.trials], dtype=float)
    legal = np.array([t.engine_legal for t in result.trials])
    control_legal = np.array([t.control_legal for t in result.trials])
    budget = get_settings().budget
    lines += [
        f"  budget: engine spends ${spent.mean():.0f} of ${budget} "
        f"(min ${spent.min():.0f}, max ${spent.max():.0f}); "
        f"control ${control_spent.mean():.0f}",
        f"  legal starting five: engine {legal.mean() * 100:.0f}% of drafts, "
        f"control {control_legal.mean() * 100:.0f}%",
    ]
    return "\n".join(lines)


def _composition(room: str) -> dict[str, int]:
    """How many seats each archetype actually played, at the live team count."""
    counts: dict[str, int] = {}
    for profile in room_profiles(room, get_settings().team_names):
        counts[profile] = counts.get(profile, 0) + 1
    return dict(sorted(counts.items()))


def as_dict(result: HarnessResult, scorers: Sequence[str] = SCORERS) -> dict:
    """Machine-readable summary, for a sweep that wants to compare runs later.

    IT RECORDS THE LEAGUE IT WAS MEASURED IN, and that is not bookkeeping. This repo's
    standing rule is that a number carries the category count it was measured at -- phase
    10 shipped with that warning, phase 13 shipped with its mirror image -- and until now
    the rule lived only in prose. A summary without its league is a win rate with no way
    to tell which league produced it.

    The concrete failure it prevents: `compare_harness.py` differences two runs seed by
    seed, and its validity rests on the resample scorer being the SAME RULER in both arms
    and the control arm being identical between them. A category change breaks both --
    the scorer's category set and matchup threshold move, and the control bot prices off a
    board that has been rebuilt. The seeds still line up perfectly, so the comparison runs
    and prints a confident number that means nothing. Recording the league is what lets
    that script refuse.
    """
    settings = get_settings()
    return {
        "policy": result.policy,
        "team": result.team,
        "room": result.room,
        # THE REALISED COMPOSITION, not just the room's name. `mixed` cycles, so the
        # same name is a different mixture at a team count that is not a multiple of
        # its length -- four price-takers of sixteen, five of twenty. Invariant 14 is
        # "record the room you measured in", and the name alone stopped being that
        # the moment `teams` became a setting anyone edits.
        "room_composition": _composition(result.room),
        "n": len(result.trials),
        "seconds": result.seconds,
        "league": {
            "categories": list(settings.categories),
            "categories_to_win": settings.categories_to_win,
            "teams": settings.teams,
            "budget": settings.budget,
            "roster_spots": settings.roster_spots,
            "contributors": settings.contributors,
        },
        "scorers": {
            scorer: {
                "delta": asdict(result.summary(scorer)),
                "win_fraction": result.win_fraction(scorer),
                "ranks": result.ranks(scorer),
            }
            for scorer in scorers
            if result.trials and scorer in result.trials[0].engine
        },
        "trials": [asdict(t) for t in result.trials],
    }
