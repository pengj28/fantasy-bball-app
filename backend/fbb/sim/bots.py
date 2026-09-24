"""The price-taking market: fifteen bots that buy at market price, with opinions.

Section 12 specifies the recipe exactly, and it is reproduced here rather than improved
on, because the number this harness reports is only interpretable against a market whose
behaviour is written down:

    willingness = live market price
                * (1 + noise)                 noise ~ N(0, 0.15)
                * stars-early premium         1.15 at the top, tapering over the top 15%
                * position-need premium       1.08 when the player fills an open slot
                * punt lean                   0.90 on players who help a conceded category
    clamped to the bot's own budget feasibility

WHAT THESE BOTS ARE AND ARE NOT. They are a market, not adversaries. They never look at
their own roster's category profile, never re-plan, and never bid strategically against
a particular seat. Section 12 ranks "harness bot realism" as suspect #2 for the open
problem precisely because a weak-but-unbiased market is still a market the engine ought
to beat -- so a negative delta against them is a real finding, while a positive one is
weaker evidence than it looks.

NOISE IS A PERSISTENT TASTE, NOT A PER-LOT COIN FLIP, and that is a deliberate departure
in mechanism (not in distribution) from the one-line spec. Each bot draws one multiplier
per PLAYER at setup and keeps it for the whole draft. Two reasons:

  * realism -- a manager who is high on a player is high on them in the third hour too,
    and re-rolling the noise every lot would let the same bot value the same player at
    $40 and $52 four minutes apart;
  * COMMON RANDOM NUMBERS -- this is what makes paired seeds actually paired. If the
    noise were drawn per lot, the engine buying a different player would shift every
    subsequent draw for every bot, and the control arm would diverge into a completely
    different market after the first lot. Keying the draw to (seed, bot, player) means
    a bot values a player identically in both arms no matter when the lot comes up, so
    the delta isolates the engine's decisions instead of measuring RNG drift.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Sequence

import numpy as np

from ..league.positions import coverage, expand_positions
from ..league.state import DraftState
from ..settings import get_settings

# -- the recipe's constants. HARNESS knobs, not model knobs: these describe the
# simulated market, and changing them changes what the measurement is OF. They are
# deliberately not in constants.py, which is about the engine.

#: SD of the per-(bot, player) multiplicative taste.
PRICE_NOISE_SD = 0.15

#: Multiplier on the single most valuable player in the pool, tapering linearly to 1.0.
STARS_PREMIUM = 1.15

#: Fraction of the pool, ordered by value, that the stars premium tapers across.
STARS_PREMIUM_FRACTION = 0.15

#: Multiplier when a player is eligible at a position the bot has not covered yet.
POSITION_NEED_PREMIUM = 1.08

#: Chance that a bot draws a persistent single-category punt lean at setup.
PUNT_LEAN_PROBABILITY = 0.35

#: Discount a leaning bot applies to players who would help the category it concedes.
PUNT_LEAN_DISCOUNT = 0.10

#: Floor on the taste multiplier. A draw below -100% would flip the sign of a price.
MIN_TASTE = 0.05


#: RNG stream for the punt a `hard_punter` is GIVEN when the ordinary lean did not draw
#: one. Separate from the per-seat stream on purpose: drawing it inline would shift every
#: subsequent draw for that seat and the default room would stop being bitwise
#: reproducible, which is the one property the whole room comparison rests on.
_FORCED_PUNT_STREAM = 0xBEE5


@dataclass(frozen=True)
class Bot:
    """One seat's persistent personality. Drawn once, at setup, from the trial seed."""

    team: str

    #: Category this bot quietly concedes all draft, or None for a balanced bot.
    punt: str | None

    #: (n_players,) multiplicative taste, centred on 1.0. Indexed by POOL INDEX.
    taste: np.ndarray

    #: Which archetype in `profiles.PROFILES` decides what this seat does with the two
    #: fields above. Defaults to the price-taking recipe this module documents, so a Bot
    #: built without one behaves exactly as every Bot did before archetypes existed.
    profile: str = "price_taker"

    def __repr__(self) -> str:  # keeps per-draft logs readable
        return f"Bot({self.team!r}, {self.profile}, punt={self.punt!r})"


def make_bots(
    board, teams: Sequence[str], seed: int, profiles: Sequence[str] | None = None,
) -> dict[str, Bot]:
    """Draw every seat's personality from one seed.

    Each seat gets its own RNG stream, keyed on (seed, seat index), so seat 3's draws do
    not move when seat 2's do. That is what lets the engine arm and the control arm share
    a market: the fifteen bot seats are bitwise identical between the two runs, and only
    the seat under test differs.

    `profiles` assigns archetypes by seat index and is never drawn, so passing None --
    or a room of all price-takers -- reproduces every measurement taken before
    `profiles.py` existed, bitwise.
    """
    settings = get_settings()
    n = len(board.pool.players)
    bots: dict[str, Bot] = {}
    for seat, team in enumerate(teams):
        rng = np.random.default_rng([seed, seat])
        punt = (
            str(rng.choice(settings.categories))
            if rng.random() < PUNT_LEAN_PROBABILITY
            else None
        )
        taste = np.maximum(1.0 + rng.normal(0.0, PRICE_NOISE_SD, n), MIN_TASTE)
        profile = "price_taker" if profiles is None else profiles[seat]
        if profile == "hard_punter" and punt is None:
            # A punter with nothing to punt is a price-taker, which would quietly make
            # a "room of punters" partly a room of something else. Give it one.
            forced = np.random.default_rng([seed, seat, _FORCED_PUNT_STREAM])
            punt = str(forced.choice(settings.categories))
        bots[team] = Bot(team=team, punt=punt, taste=taste, profile=profile)
    return bots


def bot_willingness(
    bot: Bot,
    board,
    state: DraftState,
    index: int,
    live_price: float,
) -> int:
    """What this bot would pay for pool player `index`, in whole dollars.

    Returns 0 for a full roster. The result is already clamped by the same feasibility
    rule a real purchase is validated against, so the auction can settle without a
    second legality pass.
    """
    roster = state.team(bot.team)
    if roster.is_full:
        return 0

    value = (
        float(live_price)
        * float(bot.taste[index])
        * float(stars_premium(board)[index])
        * position_need_premium(bot, board, state, index)
        * punt_lean_discount(bot, board, index)
    )
    return int(min(max(value, 0.0), float(roster.max_bid)))


def stars_premium(board) -> np.ndarray:
    """(n_players,) the stars-early multiplier, by pool index.

    `STARS_PREMIUM` at the most valuable player in the pool, tapering linearly to 1.0 at
    the `STARS_PREMIUM_FRACTION` boundary and flat below it.

    Ordered by BASELINE VALUE (section 12 says "the top 15% by value"), not by price.
    Those are not the same ordering -- VOR, and therefore price, is deliberately not
    monotone in baseline value, because positional scarcity lifts a thin-position player
    above a better one. Ranking by value also makes the premium a fixed property of the
    player rather than of how much money is left in the room: a bot's opinion of who the
    stars are should not change because the room got thrifty.
    """
    return _cached_stars(board)


@lru_cache(maxsize=2)
def _cached_stars(board) -> np.ndarray:
    n = len(board.pool.players)
    span = max(1, int(round(STARS_PREMIUM_FRACTION * n)))
    rank = np.empty(n, dtype=float)
    rank[board.order] = np.arange(n, dtype=float)
    taper = np.clip(1.0 - rank / span, 0.0, 1.0)
    return 1.0 + (STARS_PREMIUM - 1.0) * taper


def position_need_premium(bot: Bot, board, state: DraftState, index: int) -> float:
    """`POSITION_NEED_PREMIUM` when this player covers a slot the bot has not filled.

    Uses the same exact bipartite coverage the app shows the human, so "need" means what
    it means everywhere else in the system: a position minimum that no CURRENT roster
    player can be assigned to without leaving another minimum open.
    """
    roster = state.team(bot.team)
    if not roster.purchases:
        # An empty roster needs everything, so every player would collect the premium.
        # That is the honest reading and it cancels out across candidates anyway.
        return POSITION_NEED_PREMIUM

    by_id = board.scored.index_by_id()
    held = [
        board.pool.players[by_id[p.person_id]].positions
        for p in roster.purchases
        if p.person_id in by_id
    ]
    open_slots = set(coverage(held).uncovered)
    if not open_slots:
        return 1.0
    eligible = set(expand_positions(board.pool.players[index].positions))
    return POSITION_NEED_PREMIUM if eligible & open_slots else 1.0


def punt_lean_discount(bot: Bot, board, index: int) -> float:
    """`1 - PUNT_LEAN_DISCOUNT` on players who would help the category this bot concedes.

    "Would help" is a positive G-score in that category: above the reference pool's
    average, which is what the bot is declining to pay for. Binary rather than graded on
    purpose -- section 12 calls this a MILD lean, and a graded version would need a shape
    nobody has evidence for.
    """
    if bot.punt is None:
        return 1.0
    column = board.scored.category_index(bot.punt)
    helps = board.scored.gscores[index, column] > 0.0
    return 1.0 - PUNT_LEAN_DISCOUNT if helps else 1.0
