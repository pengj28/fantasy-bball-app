"""One simulated auction, start to full rosters.

MECHANICS, exactly as section 12 specifies them: nominations go to the highest remaining
market price among a noisy top five, every seat with room submits a willingness, the
highest wins, and the winner pays second-highest + $1.

NOTHING HERE TOUCHES THE REAL DRAFT. State is a plain list of `Purchase` records folded
through `derive()`, never a `DraftLog` -- the log's whole job is durability, and a
harness that fsynced one line per lot per trial would be both slow and one stray default
path
away from writing into a live draft. Every purchase still goes through the real
`validate_purchase`, so the harness cannot produce a draft state the app could not.

SECOND PRICE, AND WHY IT MATTERS MORE THAN IT LOOKS. Paying second-highest + $1 is the
sealed-bid equivalent of an ascending auction ending one increment above the last rival
still in -- which is what makes it fair to hand the engine's WALK-AWAY price straight to
it as a bid (see `seats.py`). It also means the room systematically pays less than it is
willing to, so budgets last longer than a first-price simulation would suggest.

THE ENDGAME IS WHERE A NAIVE LOOP BREAKS. Three real states have to be handled or the
draft never finishes:

  * nobody bids at all -- every willingness rounds to $0, which happens constantly in
    the $1 tail. The nominating seat takes the player at the minimum bid, exactly as a
    real room does when a nomination draws silence;
  * the winner's own willingness is below second + $1, possible when the top two are
    within a dollar. Price is clamped to the winner's number, never above it;
  * one seat is left with $1 a slot while everyone else is full. It wins every remaining
    lot at $1, which is correct and terminates, because `max_bid >= 1` is an invariant
    the $1-per-unfilled-slot reserve maintains for any team with room.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence

import numpy as np

from ..league.events import Purchase
from ..league.positions import blocks_addition
from ..league.state import DraftState, derive, validate_purchase
from ..pricing.market import live_rate
from ..settings import get_settings
from .bots import Bot
from .profiles import DEFAULT_ROOM, room_profiles, willingness

#: How many of the top remaining players a nomination is drawn from. Section 12's
#: "noisy top-5". A HARNESS knob: it sets how much the nomination order can vary
#: between two arms of the same seed, not anything about the engine.
NOMINATION_POOL = 5

#: Signature of a seat: (board, state, team, pool index, LIVE PRICE OF THE WHOLE POOL)
#: -> whole dollars. The whole array rather than this lot's price, because the engine's
#: opponent model pools its exchange rate over the board -- handing it one number
#: silently turns the additive bid back into generation 1's ratio. See `seats.py`.
Seat = Callable[[object, DraftState, str, int, np.ndarray], int]

# Separate RNG streams, so that adding a draw in one place cannot shift the sequence in
# another. Paired seeds are only worth anything if the two arms agree wherever they can,
# and a single shared stream would make them agree nowhere after the first divergence.
_ROTATION_STREAM = 0xA17
_NOMINATION_STREAM = 0x4E01
_TIEBREAK_STREAM = 0x71E5


@dataclass(frozen=True)
class Lot:
    """One player, sold."""

    number: int
    person_id: int
    nominator: str
    winner: str
    price: int

    #: Every willingness submitted, by team. Kept because the interesting diagnostic is
    #: usually "what did the engine bid on the lots it LOST", not what it won.
    bids: Mapping[str, int]

    #: Live market price at the moment of nomination.
    market: float


@dataclass(frozen=True)
class AuctionResult:
    seed: int
    state: DraftState
    lots: tuple[Lot, ...]
    bots: Mapping[str, Bot]
    engine_team: str | None
    engine_log: tuple[dict, ...] = field(default=())

    @property
    def purchases(self) -> tuple[Purchase, ...]:
        return self.state.purchases

    def nomination_order(self) -> tuple[int, ...]:
        return tuple(lot.person_id for lot in self.lots)

    def roster(self, team: str) -> tuple[int, ...]:
        return self.state.team(team).person_ids


def run_auction(
    board,
    *,
    seed: int,
    engine: Seat | None = None,
    engine_team: str | None = None,
    room: str = DEFAULT_ROOM,
) -> AuctionResult:
    """Run one full auction and return the completed draft.

    With `engine=None` every seat is a bot -- that is the CONTROL arm. The bots are drawn
    from the same seed either way, so the fifteen seats the engine is not sitting in are
    bitwise identical between the two arms of a paired trial.

    `room` names the mix of opponent archetypes (see `profiles.ROOMS`). It is assigned by
    seat index and consumes no randomness, so the default room reproduces every result
    taken before archetypes existed. It also means the CONTROL arm plays whatever seat 0's
    archetype is, which is what keeps a room's delta readable as "engine minus the manager
    it replaced" -- and what makes two rooms' deltas comparable only when seat 0 matches.
    """
    settings = get_settings()
    teams = tuple(settings.team_names)
    if engine_team is not None and engine_team not in teams:
        raise ValueError(f"engine_team {engine_team!r} is not one of {teams}")

    bots = make_market(board, teams, seed, room=room)
    purchases: list[Purchase] = []
    lots: list[Lot] = []

    total_lots = settings.total_roster_spots
    rotation = int(np.random.default_rng([seed, _ROTATION_STREAM]).integers(len(teams)))
    positions_of = _positions_of(board)
    passed: set[int] = set()

    # A lot nobody may legally take is passed over rather than sold, so the loop needs
    # room for more iterations than there are roster spots. The bound is generous and
    # exists only so a bug cannot spin forever; `state.is_complete` is the real exit.
    number = 0
    for attempt in range(total_lots + len(board.pool.players)):
        state = derive(tuple(purchases), version=number)
        if state.is_complete:
            break

        rate = live_rate(board, state)
        price = np.asarray(rate.price(board.replacement.vor), dtype=float)

        nominator, rotation = _next_nominator(state, teams, rotation)
        index = _nominate(board, state, price, seed, number, frozenset(passed))
        person_id = int(board.pool.players[index].person_id)

        bids = {}
        for team in teams:
            if state.team(team).is_full:
                continue
            # THE POSITION CAP DECIDES WHO MAY BID, not who may win. A seat at its
            # centre limit is not in the market for a centre, exactly as it is not in
            # the market for a player it cannot afford, and letting it bid and then
            # rejecting the purchase would crash a draft mid-run.
            if blocks_addition(
                [positions_of(p.person_id) for p in state.team(team).purchases],
                positions_of(person_id),
            ):
                continue
            if engine is not None and team == engine_team:
                bids[team] = int(engine(board, state, team, index, price))
            else:
                bids[team] = int(
                    willingness(bots[team], board, state, index, float(price[index]))
                )

        if not bids:
            # Every seat with room is capped out at a position this player is eligible
            # at. He goes undrafted, which is a real outcome and not an error.
            passed.add(index)
            continue

        winner, paid = _settle(state, bids, nominator, seed, number)

        validate_purchase(state, person_id, winner, paid, positions_of=positions_of)
        purchases.append(Purchase(
            event_id=number + 1, person_id=person_id, team=winner, price=paid,
        ))
        lots.append(Lot(
            number=number, person_id=person_id, nominator=nominator, winner=winner,
            price=paid, bids=dict(bids), market=float(price[index]),
        ))
        number += 1

    return AuctionResult(
        seed=seed,
        state=derive(tuple(purchases), version=len(purchases)),
        lots=tuple(lots),
        bots=bots,
        engine_team=engine_team,
        engine_log=tuple(getattr(engine, "log", ()) or ()),
    )


def _positions_of(board):
    """person_id -> eligible positions, closed over this board's pool."""
    by_id = board.pool.by_id()

    def lookup(person_id: int) -> Sequence[str]:
        player = by_id.get(person_id)
        return player.positions if player else ()

    return lookup


def make_market(
    board, teams: Sequence[str], seed: int, room: str = DEFAULT_ROOM,
) -> Mapping[str, Bot]:
    """Every seat's bot personality, including the one the engine may replace.

    Drawing a bot for the engine's seat too is what makes the control arm free: the same
    call with `engine=None` plays that bot instead, and every other seat is untouched.
    """
    from .bots import make_bots

    teams = tuple(teams)
    return make_bots(board, teams, seed, profiles=room_profiles(room, teams))


def _next_nominator(
    state: DraftState, teams: Sequence[str], rotation: int
) -> tuple[str, int]:
    """Round-robin nomination, skipping full rosters.

    Who nominates matters less here than in a real room -- every seat bids on every lot
    regardless -- but it decides who is left holding a player nobody bid on, which is a
    real cost and should rotate rather than always landing on the same seat.
    """
    n = len(teams)
    for step in range(n):
        team = teams[(rotation + step) % n]
        if not state.team(team).is_full:
            return team, (rotation + step + 1) % n
    raise RuntimeError("every roster is full but the auction is still running")


def _nominate(
    board, state: DraftState, price: np.ndarray, seed: int, lot: int,
    passed: frozenset[int] = frozenset(),
) -> int:
    """Pick the lot: uniform among the `NOMINATION_POOL` most expensive players left.

    Ties are broken by baseline value, which matters far more than it sounds like it
    should -- late in a draft hundreds of players sit at exactly the $1 floor, and
    without a tiebreak the "top five" would be whichever five NumPy happened to return.

    `passed` holds players NOBODY could legally roster -- every seat with room is at the
    position cap they are eligible at. Without excluding them the loop re-nominates the
    same unsellable player forever.
    """
    index_by_id = board.scored.index_by_id()
    drafted = {index_by_id[pid] for pid in state.drafted_ids if pid in index_by_id}
    drafted |= set(passed)
    available = np.array(
        [i for i in range(len(board.pool.players)) if i not in drafted], dtype=int
    )
    if available.size == 0:
        raise RuntimeError("the pool is exhausted but rosters are not full")

    order = np.lexsort((
        -board.scored.baseline_value[available], -price[available]
    ))
    top = available[order[:NOMINATION_POOL]]
    rng = np.random.default_rng([seed, _NOMINATION_STREAM, lot])
    return int(top[rng.integers(len(top))])


def _settle(
    state: DraftState,
    bids: Mapping[str, int],
    nominator: str,
    seed: int,
    lot: int,
) -> tuple[str, int]:
    """Highest willingness wins; the price is second-highest + $1.

    Returns (winner, price). Both caps in the docstring at the top of this module are
    applied here, plus the one that is easy to forget: the price can never exceed the
    winner's own feasibility, because `max_bid` already bounded every submitted number.
    """
    settings = get_settings()
    live = [(team, bid) for team, bid in bids.items() if bid >= settings.min_bid]

    if not live:
        # Silence. The nominating seat owns the player at the minimum -- and if the
        # nominator is somehow full, the seat with the most room to pay does.
        if nominator in bids:
            return nominator, settings.min_bid
        return max(bids, key=lambda t: state.team(t).max_bid), settings.min_bid

    # One tiebreak draw per team, taken up front. Generating them inside the sort key
    # would tie the result to how many comparisons the sort happened to make.
    rng = np.random.default_rng([seed, _TIEBREAK_STREAM, lot])
    jitter = dict(zip((team for team, _ in live), rng.random(len(live))))
    ordered = sorted(live, key=lambda item: (-item[1], jitter[item[0]]))
    winner, top = ordered[0]
    second = ordered[1][1] if len(ordered) > 1 else 0
    price = min(top, max(settings.min_bid, second + settings.min_bid))
    return winner, int(price)
