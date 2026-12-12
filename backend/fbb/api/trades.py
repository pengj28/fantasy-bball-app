"""The Trade Analyzer: a proposed trade, scored as a move of the whole league board.

A TRADE IS NOT A TWO-TEAM QUESTION. The obvious version of this tool prints "you gain
1.4%, they lose 0.9%" and stops, which is the wrong frame in a sixteen-team league: the
objective is to beat the top teams (section 4.2), so a trade that helps you slightly and
hands the current leader a star has hurt you. Every row of the board is recomputed and
every team's delta is reported, including the fourteen that were not in the room. That
also makes the tool useful for a trade you are not part of.

THE TWO DELTA COLUMNS BEHAVE DIFFERENTLY, AND THE SECOND ONE SURPRISES PEOPLE.

`vs_field` is conserved: every matchup that got easier for one team got harder for
another, so the sixteen deltas sum to zero and the test asserts it.

`top_weighted` is NOT conserved and must not be "fixed" into being. It is a weighted
average whose weights are a softmax over projected team STRENGTH, so a trade that
concentrates talent re-points every team's weighting at a different opponent, and a team
whose own matchups barely moved can still see its objective move a lot. Measured on a
real case rather than reasoned about: trading Jokic from `Me` to `Team 2` left bystander
`Team 7` up +0.49 on `vs_field` and down **-5.03** on `top_weighted`, because the
strongest team in the league changed identity underneath it -- `Team 7` had been putting
72.8% of its weight on `Me`, whom it beat 51% of the time, and afterwards put 58.8% on
`Team 2`, whom it beats 40.2% of the time. The league-wide strength spread doubled, 0.28
to 0.57.

That is section 4.2's objective working exactly as specified -- "beat the top teams" has
to notice when the top team gets scarier -- but a column of negative numbers on rows that
were not in the trade looks like a bug, so the panel says outright which column is
conserved and which is not.

NO LOG, NO STATE, NO TRACE. The same rule as the what-if preview in section 9.3: this
builds a modified projection, scores it, and throws it away. Nothing is written and the
snapshot memo is never touched -- `test_trades.py` pins both, because a hypothetical that
leaks into the real board is the failure mode that would be discovered mid-draft.
RECORDING a trade is a separate, explicit mutation -- `POST /api/trade/execute` into
`Draft.trade` -- and `test_the_analysis_is_what_recording_the_trade_does` pins that this
module's AFTER board is exactly the board the recorded trade produces.

WHAT A TRADE MOVES, AND WHAT IT DOES NOT. Players move. Money does not: the auction
budget is spent at the draft, and nothing in this league transfers salary afterwards. So
each side keeps its own remaining budget, which only matters at all for the imputation
below. An INJURY moves with its player and stays an injury -- a hurt body on IR is worth
nothing to either side this week, so trading one changes no lineup and the analysis says
so by leaving him out of both. An IR SLOT does not move: a healthy player the sender
stashed there plays for the receiver (`healthy_stashes`).

UNEVEN TRADES ARE ANALYSED, NOT REFUSED. Three-for-two is a real proposal and the tool
should answer it:

  * The side that ends up SHORT has its empty slots filled by the same imputation the
    draft board uses, from the same undrafted pool. Post-draft, with the budget spent,
    that resolves to a minimum-bid player -- which is a fair model of the waiver wire,
    and is stated on screen rather than left as a silent assumption. The free agent it
    signs is NAMED, in the warning and in the stat-line table under the team gaining
    him: a fit to this team's needs, claimed in waiver order, makes him a specific
    player and not necessarily the wire's top-ranked one, and an unnamed "waiver
    pickup" is an assumption nobody can check.
  * The side that ends up OVER the roster limit keeps everyone, and a warning says so.
    The extra body changes almost nothing on purpose: only `settings.contributors` contribute to a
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
    AvailablePool, Projection, available_pool, complete_teams, imputation_budget,
    price_matched_projection, project_rosters, project_team,
)
from ..settings import CATEGORY_LABELS, NEGATED_CATEGORIES, get_settings
from .matchups import LeagueBoard, league_board, league_board_payload


@dataclass(frozen=True)
class Trade:
    """Who sends what to whom. Person ids, because that is what the UI has."""

    team_a: str
    team_b: str
    a_sends: tuple[int, ...]
    b_sends: tuple[int, ...]
    #: Players in the SENDER's IR slot who are not hurt, so the receiver plays them: they
    #: count as active on arrival. See `healthy_stashes` for who qualifies.
    activate: frozenset[int] = frozenset()

    def plays_for_receiver(self, state: DraftState, person_id: int) -> bool:
        """Whether a player this trade moves is an active body on his NEW team."""
        owner = state.owners.get(person_id)
        return not (owner and owner.ir) or person_id in self.activate


def healthy_stashes(state: DraftState, trade: Trade, injuries: dict) -> frozenset[int]:
    """The players this trade moves who sit in an IR slot without being hurt.

    AN IR SLOT IS THE SENDER'S ROSTER DECISION, NOT A MEDICAL FACT. Everywhere else the
    model reads one as "can't play", and for the team that owns the slot that is right:
    a player stashed there scores nothing for it this week, healthy or not. But the slot
    does not travel. The receiver puts him wherever it likes, so whether he plays for it
    depends on whether he is hurt. Found on a 2-for-1 for Coby White (2026-12-11):
    he was in his owner's IR slot with no ESPN designation and had played the night
    before, and the analysis counted him as nothing and signed two waiver players.

    ESPN's designation decides it, and only the clear case: NO designation means he can
    play. OUT, DAY_TO_DAY and SUSPENSION all keep him on IR, which was the old rule, so
    the coarse tag (`espn/injuries.py`) is never trusted further than "not hurt at all".
    `injuries` is `injuries_payload`'s answer. One that was never fetched (no ESPN link,
    or ESPN down since start-up) has an empty `players` that would read as "nobody is
    hurt", so it activates nobody.
    """
    if injuries.get("fetched") is None:
        return frozenset()
    hurt = injuries.get("players") or {}
    return frozenset(
        pid for pid in (*trade.a_sends, *trade.b_sends)
        if (owner := state.owners.get(pid)) is not None and owner.ir
        and str(pid) not in hurt
    )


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
    if not trade.activate <= {*trade.a_sends, *trade.b_sends}:
        raise DraftError("only a player the trade moves can be activated by it")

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
    """The projected league AFTER the trade. The two sides, plus every team with an open
    slot, are re-imputed; every other team is reused.

    Reusing a full team is not an optimisation, it is the correct semantics: a team with
    no open slot imputes nobody, and the undrafted pool is unchanged by a trade -- the
    players involved stay drafted, they just change hands. A team WITH an open slot is
    different (see the comment below), which is why it is re-fit.
    """
    settings = get_settings()
    index_by_id = board.scored.index_by_id()
    pool = pool if pool is not None else available_pool(board, state)
    base = project_rosters(board, state)
    reference = price_matched_projection(board, state, pool=pool)
    teams = dict(base.teams)
    changed: dict[str, tuple[tuple[int, ...], int, float]] = {}

    for name, sends, receives in (
        (trade.team_a, set(trade.a_sends), trade.b_sends),
        (trade.team_b, set(trade.b_sends), trade.a_sends),
    ):
        roster = state.team(name)
        # A HURT PLAYER STAYS HURT. A body on IR contributes nothing on either side of a
        # trade, so he is left out of both rosters' contributing sets: sending one away
        # costs the sender nothing it was getting, and receiving one buys the acquirer
        # nothing it can play this week. Only ACTIVE bodies move the projection, which
        # is also why an active slot vacated by a trade is counted below and one vacated
        # by an IR'd player leaving is not -- it was already open. The exception is a
        # HEALTHY player stashed in the sender's IR slot (`trade.activate`): he scored
        # nothing for the sender, but the receiver plays him.
        kept = [p.person_id for p in roster.active if p.person_id not in sends]
        incoming = [pid for pid in receives if trade.plays_for_receiver(state, pid)]
        after = kept + incoming
        real = tuple(index_by_id[pid] for pid in after if pid in index_by_id)
        changed[name] = (
            real,
            settings.roster_spots - len(after),
            imputation_budget(roster),
        )

    # Both hypothetical sides enter the SAME frozen bootstrap before either is
    # objective-refit. Otherwise the answer would depend on which side this loop visits
    # first, and even a no-op trade would not reproduce the ordinary projection.
    reference_teams = dict(reference.teams)
    for name, (real, unfilled, budget) in changed.items():
        reference_teams[name] = project_team(
            board,
            name=name,
            real=real,
            # Negative when the team is over the limit; `_impute_slots` adds nobody,
            # which is the right answer -- an over-full roster needs no stand-in.
            unfilled=unfilled,
            # Money does not move in a trade, so each side keeps its own.
            budget_remaining=budget,
            pool=pool,
        )

    # A BYSTANDER WITH AN OPEN SLOT IS NOT UNCHANGED. Its stand-in is chosen to beat its
    # opponents, and a trade changes two of them -- and once stand-ins are exclusive, the
    # trade can also reorder who claims which free agent first. A team with no open slot
    # has nothing to choose, so reusing its row is exact; every team with one is re-fit,
    # through the SAME `complete_teams` the real board uses, against the hypothetical
    # league. Found when a new projections file flipped one bystander's pick (a
    # 0.9-strength gap), which the old pool had happened to hide.
    for name, roster in state.teams.items():
        if name not in changed and roster.unfilled > 0:
            changed[name] = (
                reference.teams[name].real, roster.unfilled, imputation_budget(roster),
            )

    hypothetical_reference = Projection(teams=reference_teams)
    teams.update(complete_teams(
        board,
        {name: changed[name] for name in state.teams if name in changed},
        reference=hypothetical_reference,
        pool=pool,
        exclusive=settings.draft_locked,
    ))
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
    fills = _standin_changes(base, after, trade)

    return {
        "moves": {
            "team_a": trade.team_a,
            "team_b": trade.team_b,
            "a_sends": [_moved(board, pid) for pid in trade.a_sends],
            "b_sends": [_moved(board, pid) for pid in trade.b_sends],
        },
        "stat_lines": _stat_lines(board, state, base, after, trade, fills),
        "before": league_board_payload(board, base, team=me, scored=before_scored),
        "after": league_board_payload(board, after, team=me, scored=after_scored),
        "deltas": league_deltas(
            before_scored, after_scored, {trade.team_a, trade.team_b}, me
        ),
        "warnings": _warnings(board, state, trade, fills),
    }


def _standin_changes(
    base: Projection, after: Projection, trade: Trade
) -> dict[str, tuple[list[int], list[int]]]:
    """Per side, the stand-ins the trade ADDS and the ones it RETIRES (pool indices).

    The short side of an uneven trade gets a real free agent in its new open slot -- the
    one `complete_teams` claims for it, in waiver order -- and he is as much a part of the
    AFTER board as the players who changed hands, so he is named rather than left as "a
    slot filled from the pool". The reverse happens too: a team that had an open slot and
    takes back the extra body no longer needs the stand-in it was imputing.

    A set diff, not "the last stand-in": a re-fit can swap an existing stand-in for a
    different one (a claim order shifted under it), and that swap is part of the trade.
    """
    out = {}
    for name in (trade.team_a, trade.team_b):
        was, now = set(base.teams[name].standins), set(after.teams[name].standins)
        out[name] = (sorted(now - was), sorted(was - now))
    return out


def _stat_lines(board, state: DraftState, base: Projection, after: Projection,
                trade: Trade, fills) -> dict:
    """Per-game projections of everyone the trade moves, grouped by the team GAINING them.

    Raw stat lines, like the pickup analyzer's swing table. Each side lists what it gets
    and what it gives up, as rows of three kinds:

      * `trade` -- the players changing hands.
      * `fill` -- a free agent signed into a slot the trade opened (or, on the side that
        took the extra body, the stand-in it no longer needs).
      * `bench` -- a player who stays put but enters or leaves the contributing lineup.
        This is the over-the-limit case: a team that takes two for one carries one body
        too many, and the model scores only its top `contributors`, so its weakest man
        stops counting. Without this row the net below would not add up to the rows above
        it, by however much that player was worth -- 20 points a game on a real test.

    THE NET ROW IS THE TEAM'S PROJECTED LINEUP, AFTER MINUS BEFORE. That is the number the
    board actually scores, and it is the only way to get the percentages right: two
    players' FG% do not add, and a .600 shooter on 2 attempts moves a team's FG% far less
    than a .450 shooter on 15 -- so net FG% is made over attempted across the whole
    lineup, before and after. For counting stats it equals the rows' sum, with one
    exception the UI tags: an IR'd player is listed but counts for nothing this week.
    """
    settings = get_settings()
    categories = settings.categories
    index_by_id = board.scored.index_by_id()
    players = board.pool.players

    def row(index: int | None, *, gets: bool, kind: str,
            person_id: int | None = None) -> dict:
        p = players[index] if index is not None else None
        pid = person_id if person_id is not None else p.person_id
        owner = state.owners.get(pid)
        return {
            "person_id": pid,
            "name": p.name if p else f"player {pid}",
            "positions": list(p.positions) if p else [],
            "nba_team": p.team if p else None,
            "gets": gets,
            "kind": kind,
            # On the side GAINING him, his slot there; on the side losing him, his slot
            # before. They differ only for a healthy IR stash (`Trade.activate`).
            "ir": bool(owner and owner.ir) and not (gets and pid in trade.activate),
            "stats": {c: _player_stat(p, c) for c in categories} if p else None,
        }

    sides = []
    for name, sends, receives in (
        (trade.team_a, trade.a_sends, trade.b_sends),
        (trade.team_b, trade.b_sends, trade.a_sends),
    ):
        added, retired = fills[name]
        was, now = base.teams[name], after.teams[name]
        moved = {index_by_id.get(pid) for pid in (*sends, *receives)}
        stayed = set(was.real) & set(now.real) - moved
        benched = sorted(i for i in set(was.lineup) - set(now.lineup) if i in stayed)
        unbenched = sorted(i for i in set(now.lineup) - set(was.lineup) if i in stayed)
        rows = [
            *(row(index_by_id.get(pid), person_id=pid, gets=True, kind="trade")
              for pid in receives),
            *(row(i, gets=True, kind="fill") for i in added),
            *(row(i, gets=True, kind="bench") for i in unbenched),
            *(row(index_by_id.get(pid), person_id=pid, gets=False, kind="trade")
              for pid in sends),
            *(row(i, gets=False, kind="fill") for i in retired),
            *(row(i, gets=False, kind="bench") for i in benched),
        ]
        before = _lineup_line(players, was.lineup, categories)
        after_line = _lineup_line(players, now.lineup, categories)
        sides.append({
            "team": name,
            "rows": rows,
            "net": {c: after_line[c] - before[c] for c in categories},
        })

    return {
        "categories": [
            {
                "category": c,
                "label": CATEGORY_LABELS.get(c, c.upper()),
                "lower_is_better": c in NEGATED_CATEGORIES,
            }
            for c in categories
        ],
        "sides": sides,
    }


def _player_stat(player, category: str) -> float:
    if category == "fg_pct":
        return player.fg_pct
    if category == "ft_pct":
        return player.ft_pct
    return player.counting_stat(category)


def _lineup_line(players, lineup: Sequence[int], categories) -> dict[str, float]:
    """A lineup's per-game totals, with the percentages volume-weighted."""
    team = [players[i] for i in lineup]
    out = {}
    for c in categories:
        if c == "fg_pct":
            fga = sum(p.fga for p in team)
            out[c] = sum(p.fgm for p in team) / fga if fga > 0 else 0.0
        elif c == "ft_pct":
            fta = sum(p.fta for p in team)
            out[c] = sum(p.ftm for p in team) / fta if fta > 0 else 0.0
        else:
            out[c] = sum(p.counting_stat(c) for p in team)
    return out


def league_deltas(
    before: LeagueBoard, after: LeagueBoard, involved: set[str], me: str
) -> list[dict]:
    """Every team's movement, not just the ones making the move.

    The bystanders move because their opponents changed, and that is exactly the number a
    "should I be worried about that move?" question is asking for. `involved` is the teams
    that made it -- the two sides of a trade, or the team signing a free agent -- and only
    marks rows; every team is scored either way. Shared with `pickups.py` so the two
    analyzers report one shape.
    """
    return [
        {
            "name": name,
            "is_me": name == me,
            "involved": name in involved,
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


def _warnings(board, state: DraftState, trade: Trade, fills) -> list[str]:
    """Roster-size consequences OF THE TRADE, in the sentence the UI prints.

    Only what the trade CHANGES. The first version of this said "Me would be down to 5
    real players against a 7-man lineup" on an even one-for-one swap, which is a true
    sentence about a draft that is 80 picks in and a false implication about the trade --
    the roster is exactly the size it was. A panel that cries wolf on the harmless case
    is a panel nobody reads on the harmful one. How much of a row is imputed is the
    league board's note to make, and it makes it.

    Not errors either. A lopsided trade is legal in most leagues and illegal in some; the
    tool says what would happen and lets the human apply their own rules.
    """
    settings = get_settings()
    messages = []

    # Say so whenever an IR slot was NOT taken at its word, so the reader can check the
    # call against what they know about the player.
    for pid in (*trade.a_sends, *trade.b_sends):
        if pid in trade.activate:
            sender = state.owners[pid].team
            receiver = trade.team_b if sender == trade.team_a else trade.team_a
            messages.append(
                f"{_name(board, pid)} is in an IR slot on {sender}, but ESPN lists no "
                f"injury, so he counts as an active player for {receiver}."
            )

    for name, sends, receives in (
        (trade.team_a, trade.a_sends, trade.b_sends),
        (trade.team_b, trade.b_sends, trade.a_sends),
    ):
        # Active bodies on both counts: the limit this warns about is the active-spot
        # limit, and an IR'd player leaving never occupied one. One arriving occupies
        # one only if he can play (`Trade.plays_for_receiver`).
        before = len(state.team(name).active)
        after = before - sum(
            1 for pid in sends if not state.owners[pid].ir
        ) + sum(
            1 for pid in receives if trade.plays_for_receiver(state, pid)
        )
        if after == before:
            continue

        if after > settings.roster_spots:
            over = after - settings.roster_spots
            messages.append(
                f"{name} would carry {after} players, {over} over the "
                f"{settings.roster_spots}-man limit. They are all kept here, and the "
                f"extra bodies change almost nothing: only the top "
                f"{settings.contributors} contribute to a weekly total."
            )
        elif after < before:
            short = before - after
            players = "player" if short == 1 else "players"
            slots = "slot is" if short == 1 else "slots are"
            sentence = (
                f"{name} gives up {short} more {players} than it gets back. The empty "
                f"{slots} filled from the undrafted pool at their remaining budget — "
                f"post-draft that is a minimum-bid player, i.e. the waiver wire, which "
                f"may be generous."
            )
            signed = [board.pool.players[i].name for i in fills[name][0]]
            if signed:
                # The fill is a real free agent, so say which -- otherwise "the waiver
                # wire" is an assumption the reader cannot check against the actual wire.
                sentence += f" The analysis signs {_join(signed)}."
            if after < settings.contributors <= before:
                sentence += (
                    f" That also drops them below a full {settings.contributors}-man "
                    f"lineup, so the replacements are filling the LINEUP, not the bench."
                )
            messages.append(sentence)

    return messages


def _join(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _moved(board, person_id: int) -> dict:
    return {"person_id": person_id, "name": _name(board, person_id)}


def _name(board, person_id: int) -> str:
    index = board.scored.index_by_id().get(person_id)
    return board.pool.players[index].name if index is not None else f"player {person_id}"
