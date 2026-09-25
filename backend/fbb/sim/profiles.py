"""Opponent archetypes: rooms that bid for different REASONS, not just with noise.

WHY THIS EXISTS. Section 18's limitations say it in one line -- "the bots are a market,
not adversaries" -- and section 22 item 4 asks for the sharpest falsification of the
engine's edge that does not need historical auction data. The fifteen price-taking bots
in `bots.py` all value a player the same way: live market price, times a personal taste,
times a stars premium every one of them shares. They differ by noise, not by intent. A
room like that misprices players in ONE direction that every seat agrees on, and an
engine that knows the true price collects that spread fifteen times over.

So the question this module makes askable is: how much of the shipped +0.0879 is the
engine being right, and how much is the room being wrong in a way the engine happens to
be pointed at?

EVERY NUMBER IN HERE IS A HARNESS KNOB, NOT A MODEL KNOB, and the distinction is the same
one `bots.py` draws: these describe the simulated market, so changing them changes what
the measurement is OF rather than what the engine does. None of them belong in
`constants.py` and none of them are fitted -- they are deliberately-shaped caricatures of
manager behaviour, chosen to be DIFFERENT FROM EACH OTHER in ways that stress different
parts of the pricing model. Treat a result that depends delicately on one of them as a
result about that number.

THE ARCHETYPES, and what each one is for:

  price_taker       the existing recipe, unchanged and bitwise reproducible. The baseline.
  stars_and_scrubs  pays up enormously at the top and abandons the middle. The classic
                    auction failure mode, and the room most generous to a value engine.
  value_hunter      refuses to spend more than a fixed share of budget on any one player
                    and pays up in the middle. Competes for exactly the tier a balanced
                    engine wants, so it contests the engine where it lives.
  hard_punter       actually concedes a category instead of leaning 10% away from it:
                    a real premium on what it contests and a real discount on what it
                    has given up. Tests the punt ensemble against opponents who punt.
  sharp             THE ADVERSARY. Bids the live market price with its idiosyncratic
                    error shrunk and NO stars premium. Section 18 records that the room
                    overpays for stars by 1.41x on the first ten lots and warns that any
                    finding about the engine's star behaviour must be read against that
                    number; a room of sharps is that number removed. If the engine's edge
                    survives here it is not a star-mispricing artefact.
  hoarder           underbids early and overbids late. Tests whether the inflation ticker
                    and the continuation frontier price a budget correctly against a room
                    whose money arrives late.

WHAT IS DELIBERATELY NOT MODELLED. None of these re-plan, none of them model any other
seat, and none of them respond to the engine specifically. They are still a market, just
a market with several minds in it instead of one. A genuinely adversarial opponent --
one that prices the room, infers the engine's build and bids to deny it -- is a much
larger piece of work and would need its own falsification before its results meant
anything. Read a win here as "survives a heterogeneous market", not "beats good players".

ARCHETYPES ARE ASSIGNED BY SEAT INDEX, NEVER DRAWN. A room is a fixed tuple of names and
seat `i` plays `room[i % len(room)]`. This consumes no randomness, which is what keeps
the default room's bots bitwise identical to every measurement taken before this module
existed -- and it keeps the engine's seat comparable across rooms, because seat 0 is the
engine's seat and the room composition says exactly what it would otherwise have been.
"""
from __future__ import annotations

from typing import Callable, Mapping, Sequence

import numpy as np

from ..league.state import DraftState
from ..settings import get_settings
from .bots import (
    Bot, POSITION_NEED_PREMIUM, position_need_premium, punt_lean_discount,
    stars_premium,
)

# -- stars_and_scrubs ---------------------------------------------------------------

#: Multiplier on the very top of the board. Far above the price-taker's 1.15: this seat
#: is trying to own two superstars and does not mind paying for the privilege.
SCRUBS_TOP_PREMIUM = 1.60

#: Fraction of the pool treated as "the top" before the taper starts.
SCRUBS_TOP_FRACTION = 0.05

#: Multiplier once past the taper. Below 1.0 because the whole strategy is declining to
#: pay market for the middle -- that is where the money for the stars comes from.
SCRUBS_MIDDLE_DISCOUNT = 0.70

#: Where the taper from top premium to middle discount finishes.
SCRUBS_TAPER_FRACTION = 0.35

# -- value_hunter -------------------------------------------------------------------

#: Hardest this seat will ever bid, as a share of the STARTING budget. At $200 this is a
#: $50 ceiling, which is the rule of thumb that keeps a roster from being two players.
VALUE_MAX_SHARE = 0.25

#: Premium inside the target band.
VALUE_BAND_PREMIUM = 1.18

#: The band, as pool-rank fractions. Starts below the stars and ends before the filler.
VALUE_BAND = (0.06, 0.45)

#: Multiplier outside the band, applied both above and below it.
VALUE_OUTSIDE_DISCOUNT = 0.88

# -- hard_punter --------------------------------------------------------------------

#: Discount on a player whose value sits in the conceded category. The price-taker's
#: mild lean is 0.90; this is a seat that has actually given the category up.
PUNT_HARD_DISCOUNT = 0.55

#: Premium on a player who is strong in what this seat still contests.
PUNT_HARD_PREMIUM = 1.22

#: Pool-rank fraction, by contested-only value, inside which the premium applies.
PUNT_HARD_TARGET_FRACTION = 0.30

# -- sharp --------------------------------------------------------------------------

#: How much of a sharp's idiosyncratic taste survives. 0.30 of a 0.15 SD is ~4.5%, which
#: is a seat that is nearly but not perfectly calibrated. Exactly 0 would be a seat with
#: no opinions at all, which is not a manager, and it would make every sharp in a room
#: bid identically and settle every lot on the tiebreak.
SHARP_NOISE_SCALE = 0.30

# -- hoarder ----------------------------------------------------------------------

#: Multiplier while the draft is in its early phase.
HOARD_EARLY_DISCOUNT = 0.75

#: Multiplier once past it.
HOARD_LATE_PREMIUM = 1.30

#: Fraction of total lots treated as "early".
HOARD_EARLY_FRACTION = 0.40


def _rank_fraction(board) -> np.ndarray:
    """(n_players,) each player's rank by baseline value, as a fraction of the pool.

    Ranked by BASELINE VALUE rather than price, for the reason `bots.stars_premium`
    gives: who the stars are is a property of the player, not of how much money is left
    in the room.
    """
    n = len(board.pool.players)
    rank = np.empty(n, dtype=float)
    rank[board.order] = np.arange(n, dtype=float)
    return rank / max(1, n - 1)


def _price_taker(bot: Bot, board, state: DraftState, index: int, price: float) -> float:
    """`bots.py`'s recipe, reproduced by delegation rather than by copy."""
    return (
        price
        * float(bot.taste[index])
        * float(stars_premium(board)[index])
        * position_need_premium(bot, board, state, index)
        * punt_lean_discount(bot, board, index)
    )


def _stars_and_scrubs(
    bot: Bot, board, state: DraftState, index: int, price: float
) -> float:
    frac = float(_rank_fraction(board)[index])
    if frac <= SCRUBS_TOP_FRACTION:
        shape = SCRUBS_TOP_PREMIUM
    elif frac >= SCRUBS_TAPER_FRACTION:
        shape = SCRUBS_MIDDLE_DISCOUNT
    else:
        span = SCRUBS_TAPER_FRACTION - SCRUBS_TOP_FRACTION
        t = (frac - SCRUBS_TOP_FRACTION) / span
        shape = SCRUBS_TOP_PREMIUM + t * (SCRUBS_MIDDLE_DISCOUNT - SCRUBS_TOP_PREMIUM)
    # No position-need premium: this seat is buying names, and it will sort its lineup
    # out with the dollar players at the end. That is the archetype, not an oversight.
    return price * float(bot.taste[index]) * shape


def _value_hunter(
    bot: Bot, board, state: DraftState, index: int, price: float
) -> float:
    frac = float(_rank_fraction(board)[index])
    lo, hi = VALUE_BAND
    shape = VALUE_BAND_PREMIUM if lo <= frac <= hi else VALUE_OUTSIDE_DISCOUNT
    value = (
        price
        * float(bot.taste[index])
        * shape
        * position_need_premium(bot, board, state, index)
    )
    # The cap is the archetype. Applied to the STARTING budget, not the remaining one,
    # so it is a rule this manager brought to the draft rather than a consequence of
    # having already spent.
    return min(value, VALUE_MAX_SHARE * float(get_settings().budget))


def _hard_punter(
    bot: Bot, board, state: DraftState, index: int, price: float
) -> float:
    if bot.punt is None:
        return _price_taker(bot, board, state, index, price)
    scored = board.scored
    column = scored.category_index(bot.punt)
    gscores = scored.gscores

    # Value with the conceded category removed, which is what this seat is actually
    # shopping for. Ranked over the whole pool so the premium lands on the players who
    # are good AT WHAT IT CONTESTS rather than the players who are good.
    contested = gscores.sum(axis=1) - gscores[:, column]
    rank = np.empty(len(contested), dtype=float)
    rank[np.argsort(-contested, kind="stable")] = np.arange(len(contested), dtype=float)
    frac = float(rank[index] / max(1, len(contested) - 1))

    shape = PUNT_HARD_PREMIUM if frac <= PUNT_HARD_TARGET_FRACTION else 1.0
    if gscores[index, column] > 0.0:
        # Strong in the conceded category. Whatever they cost, most of it is for
        # something this seat is not buying.
        shape *= PUNT_HARD_DISCOUNT
    return (
        price
        * float(bot.taste[index])
        * shape
        * position_need_premium(bot, board, state, index)
    )


def _sharp(bot: Bot, board, state: DraftState, index: int, price: float) -> float:
    """Live market price, shrunk noise, NO stars premium.

    The live price already carries the inflation adjustment, so a seat that bids it and
    nothing else is a seat that is right about what a player is worth to an average
    roster. What it does not have is the engine's composition-awareness: it cannot tell
    that a player is worth more to THIS roster than to the average one, which is exactly
    the quantity the pricing model claims to add. That makes a room of sharps the test
    of whether the claim is worth anything.
    """
    taste = 1.0 + (float(bot.taste[index]) - 1.0) * SHARP_NOISE_SCALE
    return price * taste * position_need_premium(bot, board, state, index)


def _hoarder(bot: Bot, board, state: DraftState, index: int, price: float) -> float:
    total = max(1, get_settings().total_roster_spots)
    early = len(state.purchases) < HOARD_EARLY_FRACTION * total
    shape = HOARD_EARLY_DISCOUNT if early else HOARD_LATE_PREMIUM
    return (
        price
        * float(bot.taste[index])
        * shape
        * position_need_premium(bot, board, state, index)
        * punt_lean_discount(bot, board, index)
    )


Profile = Callable[[Bot, object, DraftState, int, float], float]

PROFILES: Mapping[str, Profile] = {
    "price_taker": _price_taker,
    "stars_and_scrubs": _stars_and_scrubs,
    "value_hunter": _value_hunter,
    "hard_punter": _hard_punter,
    "sharp": _sharp,
    "hoarder": _hoarder,
}

#: Named room compositions. Seat `i` plays `room[i % len(room)]`, so a one-entry tuple is
#: a uniform room of any size.
#:
#: RESIZING IS ONLY FREE FOR THE UNIFORM ROOMS AND THE STRUCTURAL ONES. A multi-entry
#: room cycles, so at a team count that is not a multiple of its length the MIXTURE
#: DRIFTS: `mixed` is four price-takers of sixteen at sixteen seats and five of twenty at
#: twenty, while `sharp` stays at two and its share falls from 12.5% to 10%. That is not
#: a bug so much as a limit, and it is recorded here rather than discovered later --
#: the realised composition is printed by `run_harness.py` and stored in the summary, so
#: a reader can see what was actually faced instead of trusting the room's name.
#:
#: SEAT 0 IS THE ENGINE'S SEAT, and it is the archetype the CONTROL arm plays. That makes
#: the delta within a room "engine minus the manager it replaced", so a room's delta is
#: only comparable to another room's if seat 0 is the same in both. Every mixed room
#: below therefore starts with `price_taker`, and the uniform rooms are uniform.
ROOMS: Mapping[str, tuple[str, ...]] = {
    # The measurement every number in the brief before 2026-09-23 was taken against.
    "price_takers": ("price_taker",),

    # Uniform rooms, for attributing an effect to one archetype at a time.
    "stars_and_scrubs": ("stars_and_scrubs",),
    "value_hunters": ("value_hunter",),
    "hard_punters": ("hard_punter",),
    "hoarders": ("hoarder",),

    # THE ADVERSARIAL ROOM. Seat 0 stays a price-taker so the control arm is the same
    # manager as in every other room; EVERY other seat is a sharp. Written as a
    # structural room (below) rather than a sixteen-long literal, because the literal
    # was one: cycled into a twenty-team league it handed seat 16 the price-taker again
    # and quietly made the adversarial room two-sixteenths friendly. Section 20.19's
    # headline is "fifteen seats bidding the live market price", and a room definition
    # that stops meaning that when `teams` is edited is a stale literal of exactly the
    # kind 7439ce0 and f5d87b8 already paid for.
    "sharks": ("price_taker", "sharp"),

    # A room with several minds in it, weighted towards the archetypes a real league
    # actually contains. Four price-takers, three value hunters, three punters, two
    # stars-and-scrubs, two sharps, two hoarders.
    "mixed": (
        "price_taker", "value_hunter", "hard_punter", "stars_and_scrubs",
        "price_taker", "sharp", "value_hunter", "hoarder",
        "price_taker", "hard_punter", "stars_and_scrubs", "sharp",
        "price_taker", "value_hunter", "hard_punter", "hoarder",
    ),
}

#: Rooms whose composition is STRUCTURAL rather than a literal seat list: seat 0 plays
#: the first archetype and every other seat plays the second, at any team count. Listed
#: separately because cycling is the right rule for a proportional mixture and the wrong
#: one for "one of these and the rest of those".
STRUCTURAL_ROOMS: frozenset[str] = frozenset({"sharks"})

DEFAULT_ROOM = "price_takers"


def room_profiles(room: str, teams: Sequence[str]) -> tuple[str, ...]:
    """The archetype each seat plays, by seat index. No randomness is consumed."""
    if room not in ROOMS:
        raise ValueError(f"unknown room {room!r}; expected one of {sorted(ROOMS)}")
    names = ROOMS[room]
    if room in STRUCTURAL_ROOMS:
        first, rest = names
        return (first,) + (rest,) * (len(teams) - 1)
    return tuple(names[i % len(names)] for i in range(len(teams)))


def willingness(
    bot: Bot, board, state: DraftState, index: int, live_price: float
) -> int:
    """What this seat would pay for pool player `index`, in whole dollars.

    Dispatches on the bot's archetype and then applies the SAME feasibility clamp every
    seat is subject to, so no archetype can bid money it does not have and the auction
    still settles without a second legality pass.
    """
    roster = state.team(bot.team)
    if roster.is_full:
        return 0
    value = PROFILES[bot.profile](bot, board, state, index, float(live_price))
    return int(min(max(value, 0.0), float(roster.max_bid)))
