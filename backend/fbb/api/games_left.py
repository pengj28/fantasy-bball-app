"""Games left this week: how many more games each player's NBA team plays in the current
fantasy week. SEASON HELPER ONLY; the Waivers tab's column.

"THIS WEEK" IS THE LEAGUE'S WEEK. With an ESPN league linked it is the ESPN matchup
period the Matchup sim plays (one period can run two weeks around the All-Star break);
without one, Monday to Sunday.

"LEFT" FOLLOWS THE 8 AM RULE (`espn.matchups.cutoff`), the same clock the Matchup sim
and the live projections run on: a day counts as finished from 8 AM the next morning, when
ESPN rolls its day over and the stats refresh with the night's box scores. So from 8 AM
on Wednesday, Wednesday's games count as left and Tuesday's do not; at 1 AM Wednesday,
Tuesday's still count, because nothing has refreshed since they were played.

GAME BY GAME TODAY. A team whose game today is already final (and in the NBA's logs,
`projections/live.poll_games`) has that game taken off at once, not at 8 AM.

It counts the TEAM's schedule. A player who is out still shows his team's games, and a
traded player follows his new team (the live projections move him on his first game
there). The NBA publishes its Cup knockout games late, so a week with one of those reads
one low until the schedule cache is refetched.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from ..espn.config import get_config, get_credentials
from ..espn.matchups import cached_period, cutoff, load_week
from ..sim.schedule import ScheduleUnavailable, load_schedule


def remaining_week(now: datetime | None = None, schedule=None) -> tuple[list[date], dict]:
    """(the week's days not yet finished, a description of the week for the page)."""
    edge = cutoff(now)
    days, label = None, None
    config = get_config()
    if config.configured and schedule is not None:
        period = cached_period(
            config.league_id, config.effective_season,
            opener=schedule.dates[0], game_days=schedule.dates, day=edge,
        )
        if period is None:
            # Nothing cached for this league yet: one fetch, which `load_week` then
            # caches for every later call. Any failure falls back to Monday-Sunday.
            try:
                data = load_week(
                    config.league_id, config.effective_season, get_credentials(),
                    opener=schedule.dates[0], game_days=schedule.dates, now=now,
                )
                period = data.period if data is not None else None
            except Exception:  # noqa: BLE001 -- a page column must not fail on ESPN
                period = None
        if period is not None:
            days, label = period.days, f"Matchup {period.number}"
    if days is None:
        monday = edge - timedelta(days=edge.weekday())
        days, label = [monday + timedelta(days=i) for i in range(7)], "Mon–Sun"
    left = [d for d in days if d >= edge]
    return left, {
        "label": label,
        "start": days[0].isoformat(),
        "end": days[-1].isoformat(),
        "from": edge.isoformat(),
        "days_left": len(left),
    }


def games_left_by_player(players, now: datetime | None = None) -> tuple[dict[int, int | None], dict]:
    """person_id -> games his NBA team plays on the week's unfinished days (None when the
    schedule cannot say), and the week's description."""
    try:
        schedule = load_schedule()
    except ScheduleUnavailable:
        schedule = None
    left, week = remaining_week(now, schedule)
    if schedule is None:
        return {p.person_id: None for p in players}, {**week, "schedule": False}

    from ..espn.matchups import cutoff
    from ..projections.live import teams_done
    from ..sim.schedule import FREE_AGENT, TRICODE_ALIASES

    edge = cutoff(now)
    done = teams_done(edge)
    column = {d: i for i, d in enumerate(schedule.dates)}
    cols = [column[d] for d in left if d in column]
    later = [column[d] for d in left if d in column and d != edge]
    by_team: dict[str | None, int | None] = {}
    out = {}
    for p in players:
        if p.team not in by_team:
            try:
                row = schedule.team_rows([p.team])[0] if p.team else None
            except KeyError:
                row = None
            # Today's game is over once it is final and logged: what is left is later.
            over = TRICODE_ALIASES.get(p.team, p.team) in done
            by_team[p.team] = (0 if p.team == FREE_AGENT else None if row is None
                               else int(schedule.plays[row, later if over else cols].sum()))
        out[p.person_id] = by_team[p.team]
    return out, {**week, "schedule": True, "final_today": len(done) // 2}
