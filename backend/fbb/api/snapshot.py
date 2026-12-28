"""ONE snapshot. Everything the screen needs, from one computation.

Section 9.2 is blunt about why this is a single function rather than a set of endpoints:
an earlier build split it per panel and ended up running the punt ensemble twice
and the pool pipeline three times per refresh, ~1s that became a few hundred ms once
merged. The board, the teams, the strategy standings, the strengths panel, the history
and both exchange rates all fall out of one `live_board` call plus cheap formatting.

CACHING. Draft-state-INDEPENDENT work is already cached further down: `static_board` on
the projections mtime plus the settings version, the neutral Model-B pass on the board
identity. What is left is keyed on the draft's own CONTENT -- see `snapshot` for why the
log's version counter is not enough -- so the memo below only ever serves repeat READS: a
re-render, a reconnect, a second look at the same state. Any mutation changes the content
and therefore the key. It is one slot deep because there is one client and one draft.

The snapshot is plain JSON-ready data: lists, dicts, and Python floats. No numpy escapes
this module, because a numpy scalar serialises differently depending on which encoder
gets to it and that is not a thing to discover mid-draft.
"""
from __future__ import annotations

import threading

from ..espn.config import get_config
from ..league.positions import coverage
from ..league.state import DraftState
from ..pricing.board import StaticBoard
from ..pricing.live import live_board
from ..settings import (
    ALL_CATEGORIES, CATEGORY_LABELS, MAIN_POSITIONS, NEGATED_CATEGORIES,
    PERCENTAGE_CATEGORIES, get_settings,
    settings_version,
)
from .strengths import category_strengths

_lock = threading.Lock()
_memo: tuple[tuple, dict] | None = None


def snapshot(
    board: StaticBoard,
    state: DraftState,
    *,
    team: str | None = None,
    locked: tuple[str, ...] = (),
    use_cache: bool = True,
) -> dict:
    """Everything the draft helper renders, for one team at one draft state.

    The memo key is the draft's CONTENT, not its version counter. A version number is
    only unique within one log: two different drafts sit at version 0, and a test suite
    or a re-imported log can hand this function two genuinely different states carrying
    the same counter. Hashing the purchases costs a pass over at most `teams *
    roster_spots` tuples, which
    is nothing against the ~290 ms rebuild it guards, and it removes that whole class of
    aliasing rather than documenting it.

    `use_cache=False` is for the what-if preview. The content key would make caching a
    preview correct, but the memo is one slot deep, so a preview would evict the real
    board and make the next genuine read pay full price -- while the room is bidding.
    """
    global _memo
    settings = get_settings()
    team = team or settings.my_team
    key = (
        id(board),
        settings_version(),
        team,
        tuple(locked),
        # `p.ir` is part of the content, not decoration: moving a player to IR changes
        # every lineup on the page while leaving ids, teams and prices identical, so a key
        # without it would serve the pre-move board back after the move.
        tuple(
            (p.event_id, p.person_id, p.team, p.price, p.ir) for p in state.purchases
        ),
    )

    if use_cache:
        with _lock:
            if _memo is not None and _memo[0] == key:
                return _memo[1]

    built = _build(board, state, team, tuple(locked))

    if use_cache:
        with _lock:
            _memo = (key, built)
    return built


def invalidate() -> None:
    """Drop the memo. Called after anything that changes state out of band -- an
    overrides edit, a log import -- where the version counter alone would not say so."""
    global _memo
    with _lock:
        _memo = None


def league_view(board: StaticBoard, state: DraftState, *, team: str | None = None,
                strategy_by_team: dict | None = None) -> dict:
    """The rosters, the league and the history: everything but the auction's pricing.

    This is what the SEASON helper renders. It needs no `live_board` -- no punt ensemble,
    no walk-away curves -- so it costs a loop over the rosters rather than the ~290 ms a
    draft snapshot does, and the season app never runs auction code to show a roster.
    The draft snapshot is this plus the board; see `_build`.

    `strategy_by_team` is the draft's inferred punt build per team, which only a live board
    knows. Absent, every team's is None.
    """
    settings = get_settings()
    team = team or settings.my_team
    strategy_by_team = strategy_by_team or {}
    players = board.scored.players
    index_by_id = board.scored.index_by_id()

    # Names for rostered players the projections do not cover -- a midseason signing the
    # ESPN sync brought in. Read once per build; the memo key already changes whenever a
    # roster does, which is the only time this can.
    offpool_names = get_config().offpool_names

    def roster_entry(purchase) -> dict:
        index = index_by_id.get(purchase.person_id)
        player = players[index] if index is not None else None
        return {
            "event_id": purchase.event_id,
            "person_id": purchase.person_id,
            "name": player.name if player else offpool_names.get(
                purchase.person_id, f"unknown ({purchase.person_id})"
            ),
            "positions": list(player.positions) if player else [],
            # False for a player with no projection. The season model fills his slot with
            # a waiver-wire stand-in (imputation skips ids not on the board), and the
            # Rosters tab says so rather than letting him look like a normal entry.
            "projected": player is not None,
            "price": purchase.price,
            # On injured reserve. The UI partitions the roster on this rather than
            # receiving two lists, so "move to IR" and "activate" are one toggle.
            "ir": purchase.ir,
        }

    def team_entry(name: str) -> dict:
        roster = state.team(name)
        entries = [roster_entry(p) for p in roster.purchases]
        # COVERAGE OVER ACTIVE PLAYERS ONLY. A centre on IR cannot cover the centre slot,
        # so IRing one has to light the gap up -- which is the point of showing gaps at all.
        gaps = coverage([e["positions"] for e in entries if not e["ir"]])
        strategy = strategy_by_team.get(name)
        return {
            "name": name,
            "is_me": name == team,
            "spent": roster.spent,
            "budget_remaining": roster.budget_remaining,
            "filled": roster.filled,
            "unfilled": roster.unfilled,
            "max_bid": roster.max_bid,
            "ir_used": roster.ir_used,
            "ir_slots": roster.ir_slots,
            "ir_free": roster.ir_free,
            "roster": entries,
            "uncovered_positions": list(gaps.uncovered),
            "legal": gaps.legal,
            # Inferred from REAL picks only, and Balanced until there are enough of
            # them -- an early roster looks like every build at once.
            "inferred_strategy": strategy.name if strategy else None,
        }

    return {
        "draft": {
            "version": state.version,
            "picks_made": len(state.purchases),
            "unfilled_slots": state.unfilled_slots,
            "fill_fraction": state.fill_fraction(),
            "complete": state.is_complete,
        },
        "league": {
            "teams": settings.teams,
            "budget": settings.budget,
            "min_bid": settings.min_bid,
            "roster_spots": settings.roster_spots,
            "ir_slots": settings.ir_slots,
            "contributors": settings.contributors,
            "my_team": settings.my_team,
            "team_names": list(settings.team_names),
            # The operator's latch, NOT `draft.complete` -- see `LeagueSettings`. The two
            # disagree the moment anyone is on IR, and the UI keys the entry bar and the
            # waiver tab off this one.
            "draft_locked": settings.draft_locked,
            # THE BOARD'S STAT COLUMNS COME FROM HERE, and that is the point of sending
            # it. Board.jsx used to carry its own hardcoded list, which is how the
            # eleven-category change shipped a table 973px wide inside an 882px pane and
            # pushed the three decision columns -- price, walk-away, fit -- off the right
            # edge. Every stat correct, every number visible, and the screen useless.
            # A category set that only exists in one place cannot drift from itself.
            "categories": [
                {
                    "key": c,
                    "label": CATEGORY_LABELS.get(c, c.upper()),
                    "kind": "percentage" if c in PERCENTAGE_CATEGORIES else "counting",
                    "lower_is_better": c in NEGATED_CATEGORIES,
                }
                for c in settings.categories
            ],
            "categories_to_win": settings.categories_to_win,
            # What the Settings form offers: every category the model can score, and the
            # per-position minimums. Without these two a league that is not nine-cat, or
            # has no centre slot, could only be configured by hand-editing a JSON file.
            "available_categories": [
                {"key": c, "label": CATEGORY_LABELS.get(c, c.upper())} for c in ALL_CATEGORIES
            ],
            "position_minimums": {
                pos: settings.position_minimums.get(pos, 0) for pos in MAIN_POSITIONS
            },
        },
        "me": team_entry(team),
        "teams": [team_entry(name) for name in state.teams],
        "history": [roster_entry(p) | {"team": p.team} for p in state.purchases],
    }


def _build(board: StaticBoard, state: DraftState, team: str, locked: tuple) -> dict:
    settings = get_settings()
    live = live_board(board, state, team=team, locked=locked)
    strategy_by_team = dict(zip(live.opponents.teams, live.opponents.strategies))
    return {
        **league_view(board, state, team=team, strategy_by_team=strategy_by_team),
        "board": list(live.rows),
        "standings": [
            {
                "name": standing.strategy.name,
                "punts": list(standing.strategy.punts),
                "weight": standing.weight,
                "viability": standing.viability,
                "roster_fit": standing.roster_fit,
                "supply": standing.supply,
                "contestedness": standing.contestedness,
                "normalization": standing.normalization,
            }
            for standing in sorted(
                live.ensemble.standings, key=lambda s: -s.weight
            )
        ],
        "strengths": category_strengths(board, live.projection, team),
        "rates": {
            # Section 7.2's pair. The ticker is the ratio, and it reads "the room is
            # being thrifty, talent is about to get expensive" when POSITIVE -- the
            # spec's prose says the opposite and the spec's prose is wrong.
            "live": live.rate.dollars_per_unit,
            "frozen": live.frozen_rate.dollars_per_unit,
            "inflation": live.inflation,
            "spendable_budget": live.rate.spendable_budget,
            "remaining_vor": live.rate.remaining_vor,
        },
        "signals": {
            "star_cutoff": None if live.star_cutoff == float("inf") else live.star_cutoff,
            "bid_exchange_rate": live.opponents.exchange,
            "temperature": live.ensemble.temperature,
            "leading_strategy": live.leader(),
            "feasibility_cap": live.curves.feasibility_cap,
            "wtp_curves": len(live.curves.candidates),
            # How many walk-away prices collapsed to nothing. NOT the same claim as
            # "worth $0": the curve is already at or below zero at a price of $0, so the
            # lookahead returned no signal at all. Phase 8 measured what happens to a
            # seat that reads those as valuations -- it bids nothing on 57% of lots,
            # leaves $56 of $200 unspent and loses by 0.038 win rate. The board must
            # therefore render them as blank, and needs the count to say how blank.
            "wtp_collapsed": int(sum(1 for b in live.curves.crossing if b <= 0.0)),
            # Rows whose foul rate is a positional average rather than that player's own
            # history. Same discipline as `wtp_collapsed`: the board flags each one, and
            # the footer says how many there are, because "we guessed" is a fact about
            # the number that the number itself cannot carry. Counted over the ROSTERABLE
            # tier -- a guessed foul rate on a player nobody drafts is not a finding.
            #
            # ZERO WHILE FOULS ARE UNSCORED, which is the live config since 2026-09-22.
            # The rate is still attached and still overridable; what goes away is the
            # warning, because a "we guessed" caveat about a number that cannot move a
            # price is noise on the one screen that must not have any.
            "pf_prior_rows": int(sum(
                1 for row in live.rows
                if row.get("pf_source") == "prior" and row.get("vor", 0.0) > 0
            )) if "pf" in settings.categories else 0,
        },
    }
