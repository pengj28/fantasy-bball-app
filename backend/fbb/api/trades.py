"""The Trade Analyzer: a proposed trade, scored as a move of the whole league board.

A TRADE IS NOT A TWO-TEAM QUESTION. The obvious version of this tool prints "you gain
1.4%, they lose 0.9%" and stops, which is the wrong frame in a sixteen-team league: the
objective is to beat the top teams (section 4.2), so a trade that helps you slightly and
hands the current leader a star has hurt you. Every row of the board is recomputed and
every team's delta is reported, including the fourteen that were not in the room. That
also makes the tool useful for a trade you are not part of.

NO LOG, NO STATE, NO TRACE. The same rule as the what-if preview in section 9.3: this
builds a modified projection, scores it, and throws it away. Nothing is written and the
snapshot memo is never touched -- `test_trades.py` pins both, because a hypothetical that
leaks into the real board is the failure mode that would be discovered mid-draft.

WHAT A TRADE MOVES, AND WHAT IT DOES NOT. Players move. Money does not: the auction
budget is spent at the draft, and nothing in this league transfers salary afterwards. So
each side keeps its own remaining budget, which only matters at all for the imputation
below.

UNEVEN TRADES ARE ANALYSED, NOT REFUSED. Three-for-two is a real proposal and the tool
should answer it:

  * The side that ends up SHORT has its empty slots filled by the same imputation the
    draft board uses, from the same undrafted pool. Post-draft, with the budget spent,
    that resolves to a minimum-bid player -- which is a fair model of the waiver wire,
    and is stated on screen rather than left as a silent assumption.
  * The side that ends up OVER the roster limit keeps everyone, and a warning says so.
    The extra body changes almost nothing on purpose: only the top seven contribute to a
    weekly total, so a tenth man is worth ~0 by construction, exactly as `imputation.py`
    says of a ninth.

Neither case is blocked. The rule this module follows is section 9.1's: the tool advises,
the human decides what is legal in their league.

DISPLAY ONLY, like `matchups.py` and `strengths.py`, and enforced the same way -- it
lives in `api/`, and nothing below `api/` may import it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from ..league.state import DraftError, DraftState
from ..model.imputation import (
    AvailablePool, Projection, available_pool, project_rosters, project_team,
)
from ..settings import get_settings
from .matchups import LeagueBoard, league_board, league_board_payload


@dataclass(frozen=True)
class Trade:
    """Who sends what to whom. Person ids, because that is what the UI has."""

    team_a: str
    team_b: str
    a_sends: tuple[int, ...]
    b_sends: tuple[int, ...]


def validate_trade(board, state: DraftState, trade: Trade) -> None:
    """Raise `DraftError` with a sentence the UI can print verbatim.

    Every check here is a fact about the real league, not a modelling preference: a team
    cannot trade a player it does not own, and a trade needs two sides. Whether the trade
    is WISE is the rest of this module's job, and it is never a refusal.
    """
    state.team(trade.team_a)          # raises on an unknown team, naming it
    state.team(trade.team_b)

    if trade.team_a == trade.team_b:
        raise DraftError(
            f"a trade needs two different teams; both sides say {trade.team_a!r}"
        )
    if not trade.a_sends and not trade.b_sends:
        raise DraftError("a trade has to move at least one player")

    for team, sending in ((trade.team_a, trade.a_sends), (trade.team_b, trade.b_sends)):
        seen: set[int] = set()
        for person_id in sending:
            if person_id in seen:
                raise DraftError(
                    f"{_name(board, person_id)} appears twice on {team}'s side"
                )
            seen.add(person_id)

            purchase = state.owners.get(person_id)
            if purchase is None:
                raise DraftError(
                    f"{_name(board, person_id)} is not on any roster, "
                    f"so {team} cannot trade them"
                )
            if purchase.team != team:
                raise DraftError(
                    f"{_name(board, person_id)} is on {purchase.team}, not {team}"
                )


def traded_projection(
    board, state: DraftState, trade: Trade, *, pool: AvailablePool | None = None
) -> Projection:
    """The projected league AFTER the trade. Only the two teams are re-imputed.

    Re-imputing just the two sides is not an optimisation, it is the correct semantics:
    imputation is per-team independent (see `imputation.py`), and the undrafted pool is
    unchanged by a trade -- the players involved stay drafted, they just change hands. So
    the other fourteen projections are identical by construction, not by approximation.
    """
    settings = get_settings()
    index_by_id = board.scored.index_by_id()
    pool = pool if pool is not None else available_pool(board, state)
    teams = dict(project_rosters(board, state).teams)

    for name, sends, receives in (
        (trade.team_a, set(trade.a_sends), trade.b_sends),
        (trade.team_b, set(trade.b_sends), trade.a_sends),
    ):
        roster = state.team(name)
        kept = [p.person_id for p in roster.purchases if p.person_id not in sends]
        after = kept + list(receives)
        real = tuple(index_by_id[pid] for pid in after if pid in index_by_id)

        teams[name] = project_team(
            board,
            name=name,
            real=real,
            # Negative when the team is over the limit; `_impute_slots` adds nobody,
            # which is the right answer -- an over-full roster needs no stand-in.
            unfilled=settings.roster_spots - len(after),
            # Money does not move in a trade, so each side keeps its own.
            budget_remaining=roster.budget_remaining,
            pool=pool,
        )
    return Projection(teams=teams)


def trade_payload(
    board, state: DraftState, trade: Trade, *, team: str | None = None
) -> dict:
    """Before, after, and every team's delta. Both boards come from one state.

    Returning BOTH boards rather than expecting the client to have fetched the before
    separately is the same reasoning that makes every mutation return a whole snapshot:
    two round trips can straddle a purchase, and a diff computed across two different
    draft states is worse than no diff at all.
    """
    validate_trade(board, state, trade)
    me = team or get_settings().my_team

    base = project_rosters(board, state)
    after = traded_projection(board, state, trade)

    before_scored = league_board(board, base)
    after_scored = league_board(board, after)

    return {
        "moves": {
            "team_a": trade.team_a,
            "team_b": trade.team_b,
            "a_sends": [_moved(board, pid) for pid in trade.a_sends],
            "b_sends": [_moved(board, pid) for pid in trade.b_sends],
        },
        "before": league_board_payload(board, base, team=me, scored=before_scored),
        "after": league_board_payload(board, after, team=me, scored=after_scored),
        "deltas": _deltas(before_scored, after_scored, trade, me),
        "warnings": _warnings(state, trade),
    }


def _deltas(
    before: LeagueBoard, after: LeagueBoard, trade: Trade, me: str
) -> list[dict]:
    """Every team's movement, not just the two in the room.

    The fourteen bystanders move because their opponents changed, and that is exactly
    the number a "should I be worried about that trade?" question is asking for.
    """
    traded = {trade.team_a, trade.team_b}
    return [
        {
            "name": name,
            "is_me": name == me,
            "traded": name in traded,
            "vs_field": float(after.vs_field[i] - before.vs_field[i]),
            "top_weighted": float(after.top_weighted[i] - before.top_weighted[i]),
            "categories": [
                float(a - b) for a, b in zip(
                    after.category_vs_field[i], before.category_vs_field[i]
                )
            ],
        }
        for i, name in enumerate(before.teams)
    ]


def _warnings(state: DraftState, trade: Trade) -> list[str]:
    """Roster-size consequences, in the sentence the UI prints.

    Not errors. A lopsided trade is a legal proposal in most leagues and an illegal one
    in some; the tool says what would happen and lets the human apply their own rules.
    """
    settings = get_settings()
    messages = []

    for name, sends, receives in (
        (trade.team_a, trade.a_sends, trade.b_sends),
        (trade.team_b, trade.b_sends, trade.a_sends),
    ):
        size = len(state.team(name).purchases) - len(sends) + len(receives)
        if size > settings.roster_spots:
            messages.append(
                f"{name} would carry {size} players, {size - settings.roster_spots} "
                f"over the {settings.roster_spots}-man limit. They are all kept here, "
                f"and the extra bodies change almost nothing: only the top "
                f"{settings.contributors} contribute to a weekly total."
            )
        elif size < settings.contributors:
            # Stronger than the plain "short" case below and worth saying differently:
            # the replacements are not filling the bench any more, they are filling the
            # LINEUP, so the row is mostly a statement about the undrafted pool.
            messages.append(
                f"{name} would be down to {size} real players against a "
                f"{settings.contributors}-man lineup, so most of that row is imputed "
                f"replacement rather than roster."
            )
        elif size < settings.roster_spots:
            short = settings.roster_spots - size
            slots = "slot" if short == 1 else "slots"
            messages.append(
                f"{name} is left {short} {slots} short, filled from the undrafted pool "
                f"at their remaining budget — post-draft that is a minimum-bid player, "
                f"i.e. the waiver wire, which may be generous."
            )
    return messages


def _moved(board, person_id: int) -> dict:
    return {"person_id": person_id, "name": _name(board, person_id)}


def _name(board, person_id: int) -> str:
    index = board.scored.index_by_id().get(person_id)
    return board.pool.players[index].name if index is not None else f"player {person_id}"
