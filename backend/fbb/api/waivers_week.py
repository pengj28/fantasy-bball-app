"""The Waiver Wire, for one matchup: what a pickup does to this week's, or a later one's.

The ordinary wire (`waivers.py`) prices a free agent in season-long win probability: an
average week, 3.28 games of everybody, against every team. This page prices the same
pickup in the ONE matchup a team is playing right now. That number comes from:

  * the real opponent, from ESPN's schedule (`LiveWeek.pairs`);
  * the real score so far -- finished days are banked totals (`LiveWeek.base`), so a team
    up 40 rebounds on Thursday needs rebounds less than one down 40;
  * each player's real games left, from the NBA schedule, so a four-game streamer beats a
    better two-game one here when he would not on the season page.

It is the Matchup sim's closed form (`simulator.closed_form`) with one swap applied. Every
player in it is a sum over his remaining games: mean `G r`, covariance `G S + G^2 Omega`.
So "drop D, sign C" changes the team total by exactly C's games added and D's games taken
away, and the whole wire is scored in one batch.

THE SWAP COUNTS FROM THE DAY IT CAN LAND (`pickup_day`). A pickup made now plays from today
if the transaction lands in today's scoring day, else from tomorrow; ESPN's cutoff for that
is `espn.client.TRANSACTION_CUTOFF_HOUR`, a GUESS documented there. The dropped player keeps
whatever games he plays before then, and his finished days stay in the banked score either
way.

THE DROP IS THE SEASON PAGE'S DROP. On a full roster every row is "drop D, sign him", and D
defaults to the season page's suggestion, so the two views score the same move and differ
only in horizon. Choosing D by this week alone would routinely say "drop your star, he has
one game left", which wins this week and loses the season. Every row also carries the
season-long delta of the same swap, so the cost of a streaming move is on screen beside
its gain. The drop picker shows each alternative's best weekly swap, for when the user
does want to stream a slot.

AN OPEN SLOT IS FILLED BY ITS STAND-IN, as on the season page and in the Matchup sim: the
model assumes the best free agent is signed into it. A pickup replaces that stand-in.

ANY WEEK FROM THIS ONE ON, NOT JUST THIS ONE. A later matchup is the same calculation
with nothing banked yet: ESPN's schedule names the opponent, no day is finished, and a
pickup made now plays the whole week, so a dropped player gives up every game in it.
That is what makes it worth asking in advance -- next week's four-game streamer, against
next week's opponent. A week that is already over is refused: no pickup can change it.

DISPLAY ONLY, like `waivers.py`: nothing in `pricing/` or `model/` imports it, and it
writes nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

from ..espn.client import ESPN_TZ, TRANSACTION_CUTOFF_HOUR
from ..league.state import DraftError, DraftState
from ..model.imputation import project_rosters
from ..model.marginal import undrafted_candidates
from ..model.variance import (
    RAW_STATS, load_covariance_fit, per_game_covariance, projection_errors, raw_rates,
)
from ..model.winprob import Contributions, category_moments, matchup_grid, negated_mask
from ..settings import PERCENTAGE_COMPONENTS, get_settings
from .simulator import (
    LiveWeek, _categories, _category_meta, _per_game, _score, _span, default_games,
    week_lineups,
)
from .waivers import _name, waiver_payload

_TRIU = np.triu_indices(len(RAW_STATS))


def pickup_day(now: datetime | None = None) -> date:
    """The first scoring day a transaction made at `now` counts for: today, or tomorrow
    once ESPN's transaction day has rolled over (`TRANSACTION_CUTOFF_HOUR` Eastern)."""
    now = now or datetime.now(ESPN_TZ)
    local = now.astimezone(ESPN_TZ) if now.tzinfo else now
    day = local.date()
    return day + timedelta(days=1) if local.hour >= TRANSACTION_CUTOFF_HOUR else day


def selectable_weeks(live: LiveWeek, now: datetime | None = None) -> list[dict]:
    """Every matchup period a pickup made now can still change: this one and the rest of
    the season. `week` is the period's first day, which is what `?week=` takes."""
    since = pickup_day(now)
    return [
        {
            "week": start.isoformat(),
            "period": number,
            "label": f"Matchup {number} · {_span(start, end)}" + (" (inferred)" if inferred else ""),
            "current": start <= live.cutoff <= end,
        }
        for number, start, end, inferred in live.periods
        if end >= since
    ]


@dataclass(frozen=True)
class _Slot:
    """Where a pickup goes: in place of `out` (a pool index, or None for a slot nobody is
    projected into), playable on `days` -- the days that slot is his this week."""

    out: int | None
    kind: str                          # "drop", "standin" or "open"
    days: tuple[bool, ...]


def week_waiver_payload(
    board,
    state: DraftState,
    live: LiveWeek,
    *,
    team: str | None = None,
    drop: int | None = None,
    now: datetime | None = None,
) -> dict:
    """Every free agent, scored as what he would do to `team`'s matchup in `live`'s
    period: this week's, or any later one (see the module docstring).

    `drop` is a person id: a rostered player to drop, or the stand-in of an open slot to
    fill instead. Left out, an open slot this week is filled first, else the season
    page's suggested drop is used.
    """
    settings = get_settings()
    me = team or settings.my_team
    state.team(me)                       # raises on an unknown team, naming it
    opponent = live.opponent(me)
    if opponent is None:
        raise DraftError(f"{me} has no matchup in Matchup {live.number}")
    # A pickup made now plays from the day it lands -- or, in a later week, from that
    # week's first day, since every day before it belongs to another matchup.
    since = max(pickup_day(now), live.days[0])
    if since > live.days[-1]:
        raise DraftError(
            f"Matchup {live.number} is over: a pickup can only change this week's matchup "
            f"or a later one"
        )

    players = board.pool.players
    index_by_id = board.scored.index_by_id()
    baseline = board.scored.baseline_value
    projection = project_rosters(board, state)
    week = week_lineups(board, state, live.days, live, projection=projection)
    every_day = tuple(True for _ in live.days)

    # AN OPEN SLOT IS READ OFF THE WEEK, NOT TODAY'S ROSTER. A pending uneven trade opens
    # a slot from the day it lands, and today's roster cannot show it: it is still full.
    # Each stand-in in the week's lineup is such a slot, open on the days he is in it.
    standins = sorted(((i, tuple(on)) for i, on, imputed in week[me] if imputed),
                      key=lambda s: (baseline[s[0]], s[0]))
    slots = [_Slot(i, "standin", on) for i, on in standins]
    by_pid = {players[s.out].person_id: s for s in slots}

    # The season page, for the same team and drop: it owns the drop rules (suggestion,
    # refusals), and its rows are the season-long delta of each swap.
    season = waiver_payload(board, state, team=me, projection=projection,
                            drop=None if drop in by_pid else drop)
    swapping = season["drop"] is not None
    # A PLAYER WITH A MOVE PENDING THIS WEEK IS NOT A DROP. Dropping a player a pending
    # trade sends away would void the trade, while the week would still bring its
    # incoming players in -- two moves scored as one. Measured on the live league: "drop
    # Darius Garland" (traded away tomorrow) read +31% this week, a phantom.
    moving = {m.person_id for m in live.moves}
    if drop is not None and drop in moving:
        raise DraftError(
            f"{_name(board, drop)} has a move pending, so dropping them is not a pickup "
            f"the week can score"
        )
    if swapping:
        for option in season["drops"]:
            if option["person_id"] in moving:
                continue
            slot = _Slot(index_by_id[option["person_id"]], "drop", every_day)
            slots.append(slot)
            by_pid[option["person_id"]] = slot
    if not slots and swapping:
        raise DraftError(f"every player {me} could drop has a move pending this week")
    if not slots:
        slots.append(_Slot(None, "open", every_day))

    if drop is not None:
        chosen = by_pid[drop]            # the season page has refused any other id
    elif standins:
        chosen = slots[0]
    else:
        chosen = by_pid.get(season["drop"]["person_id"], slots[0]) if swapping else slots[0]
    # Whether the season page scored THIS move: the same drop, or an open slot it also
    # sees. A slot only a pending trade opens is not one it can score.
    season_rows = (chosen.kind == "drop" or not swapping)
    season_delta = ({row["person_id"]: row["win_delta"] for row in season["rows"]}
                    if season_rows else {})

    fit = load_covariance_fit()
    categories = _categories()

    def team_total(name: str) -> tuple[dict[int, int], np.ndarray]:
        lineup = [i for i, _, _ in week[name]]
        games = default_games(board, week[name], live)
        # Whole games, plus the rest of any game under way tonight (`LiveWeek.rest`).
        total = _contrib(players, lineup, [
            games[players[i].person_id] + live.rest(name, players[i].person_id)
            for i in lineup], fit)
        base = np.zeros(total.shape[1])
        base[:len(RAW_STATS)] = live.base(name)
        return games, base + total.sum(axis=0)

    games, mine = team_total(me)
    _, theirs = team_total(opponent)
    after = default_games(board, week[me], live, since=since)
    lineup_games = sum(games.values())

    candidates = list(undrafted_candidates(board, state))
    in_lineup = {i for i, _, _ in week[me]} | set(projection.teams[me].roster)
    already = np.array([i in in_lineup for i in candidates], dtype=bool)
    cand_games: dict[tuple[bool, ...], np.ndarray] = {}

    def score(slot: _Slot) -> tuple[dict, np.ndarray]:
        """Every candidate signed into `slot`, and each one's games there."""
        if slot.days not in cand_games:
            counted = default_games(
                board, [(i, list(slot.days), False) for i in candidates], live, since=since)
            cand_games[slot.days] = np.array(
                [counted[players[i].person_id] for i in candidates], dtype=int)
        g = cand_games[slot.days]
        totals = mine[None, :] + _contrib(players, candidates, g, fit)
        if slot.out is not None:
            # The player out keeps the games he plays before the move lands.
            pid = players[slot.out].person_id
            # Tonight's remainder stays his: a pickup lands tomorrow at the earliest.
            full = games.get(pid, 0) + live.rest(me, pid)
            kept = full - after.get(pid, 0)
            totals = totals - (_contrib(players, [slot.out], [full], fit)
                               - _contrib(players, [slot.out], [kept], fit))
        return _grid(mine, totals, theirs, already, categories), g

    scored, g_cand = score(chosen)
    options = []
    for slot in slots:
        alt, _ = (scored, None) if slot is chosen else score(slot)
        best = int(np.argmax(alt["win"])) if candidates else None
        options.append({
            **_describe(players, slot, live, after),
            "suggested": slot.kind == "drop" and swapping
            and players[slot.out].person_id == season["suggested_drop"],
            "best_win": float(alt["win"][best]) if best is not None else 0.0,
            "best_add": players[candidates[best]].name if best is not None else None,
        })

    static = {row["person_id"]: row for row in board.rows()}
    rows = []
    for k, index in enumerate(candidates):
        player = players[index]
        win = float(scored["win"][k])
        note = None
        if already[k]:
            note = "already_there"
        elif g_cand[k] == 0:
            note = "no_games"
        elif win <= 0:
            note = "not_an_upgrade"
        rows.append({
            "person_id": player.person_id,
            "name": player.name,
            "team": player.team,
            "positions": list(player.positions),
            "gp": player.gp,
            "rank": static.get(player.person_id, {}).get("rank"),
            "games_left": int(g_cand[k]),
            "per_game": _per_game(player),
            "win_delta": win,
            "categories": [float(v) for v in scored["categories"][k]],
            "season_delta": season_delta.get(player.person_id),
            "value_note": note,
        })
    rows.sort(key=lambda r: -r["win_delta"])

    so_far = _score(live.base(me)[None, :], live.base(opponent)[None, :], categories)[0]
    return {
        "team": me,
        "opponent": opponent,
        "period": live.number,
        "week": live.days[0].isoformat(),
        # Whether this is the matchup being played now, rather than a later one.
        "current": live.days[0] <= live.cutoff <= live.days[-1],
        "weeks": selectable_weeks(live, now),
        "days": [d.isoformat() for d in live.days],
        "days_left": sum(1 for d in live.days if d not in live.finished),
        "pickup_day": since.isoformat(),
        "locked": settings.draft_locked,
        "open_slots": season["open_slots"],
        "available": len(candidates),
        # Category score so far, [won, lost, tied]: finished days plus today's finals,
        # once any game of the matchup is final.
        "so_far": ([int((so_far > 0).sum()), int((so_far < 0).sum()),
                    int((so_far == 0).sum())] if live.finished or live.played() else None),
        "base": {
            "win": float(scored["base_win"]),
            "categories": [float(p) for p in scored["base_categories"]],
            "games_left": int(lineup_games),
        },
        # The slot every row is scored in, and every alternative with its best swap.
        "replaces": _describe(players, chosen, live, after),
        "options": options,
        # Whether `season_delta` is filled: false for a slot only a pending trade opens.
        "season_comparable": season_rows,
        "categories": _category_meta(),
        "rows": rows,
    }


def _describe(players, slot: _Slot, live: LiveWeek, after: dict[int, int]) -> dict:
    """A slot for the page: who leaves it, and from which day it is open."""
    pid = players[slot.out].person_id if slot.out is not None else None
    left = [d for d, on in zip(live.days, slot.days) if on and d not in live.finished]
    return {
        "person_id": pid,
        "name": players[slot.out].name if slot.out is not None else None,
        "kind": slot.kind,
        # A dropped player's games from the pickup day on: what the swap gives up.
        "games_left": after.get(pid, 0) if pid is not None else 0,
        "from": left[0].isoformat() if left else None,
    }


def _contrib(players, indices, games, fit) -> np.ndarray:
    """(n, 12 + 78) each player's moments over `games` games: mean `G r`, then the upper
    triangle of `G S + G^2 Omega` -- the packing `closed_form` and `Contributions` use."""
    chosen = [players[i] for i in indices]
    rates = raw_rates(chosen)
    g = np.asarray(games, dtype=float)
    cov = (g[:, None, None] * per_game_covariance(rates, fit)
           + g[:, None, None] ** 2 * projection_errors(chosen, fit))
    return np.concatenate([g[:, None] * rates, cov[:, _TRIU[0], _TRIU[1]]], axis=1)


def _grid(base: np.ndarray, totals: np.ndarray, opponent: np.ndarray,
          already: np.ndarray, categories) -> dict:
    """Score the unchanged team (row 0) and every swap against one opponent, in one batch.

    A candidate already on the roster (the stand-in) is the unchanged team by definition,
    so his row is the base row rather than a second copy of himself."""
    totals = np.where(already[:, None], base[None, :], totals)
    stacked = np.concatenate([base[None, :], totals], axis=0)
    pct = tuple(c for c in categories if c in PERCENTAGE_COMPONENTS)
    layout = Contributions(
        values=np.zeros((0, base.shape[0])),
        counting_categories=tuple(c for c in categories if c not in pct),
        percentage_categories=pct,
    )
    mu_a, cov_a = category_moments(stacked, layout)
    mu_b, cov_b = category_moments(opponent, layout)
    grid = matchup_grid(mu_a, cov_a, mu_b[None], cov_b[None], negated_mask(layout.categories))
    win = grid.matchup()
    return {
        "win": win[1:] - win[0],
        "categories": grid.category[1:] - grid.category[0],
        "base_win": win[0],
        "base_categories": grid.category[0],
    }
