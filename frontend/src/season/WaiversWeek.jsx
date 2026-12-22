import { useEffect, useMemo, useState } from 'react'
import * as api from './api'
import { heat, pct, signedPct, tone } from './format'
import { HealthToggle, InjuryTag, useInjuryText, useIsHealthy } from '../shared/injuries'

// The Waiver Wire, scored on ONE MATCHUP (backend/fbb/api/waivers_week.py): this week's,
// or a later one's when `week` names it.
//
// Same wire, different question. The season view asks "how many more weeks out of a
// hundred does this pickup win?"; this one asks "what does it do to this matchup?" --
// the real opponent, the score banked so far and every player's games left. A four-game
// streamer beats a better two-game player here, which is the point of the view. A later
// week has nothing banked and a pickup plays all of it.
//
// THE SEASON COLUMN IS THE COST. Every row also carries the season-long delta of the
// same swap, so a move that wins this week and costs the season says so on the same
// line. It is blank when the season page cannot score the move: a slot that only a
// pending trade opens does not exist on today's roster.
//
// THE SLOT PICKER is the season page's drop picker, plus any open slot the week has
// (an IR move today, or an uneven trade landing mid-week). Players with a move pending
// this week are not offered as drops: dropping one would void the trade.
//
// Fetches on its own, like every analysis tab, so a failure here (no ESPN link, ESPN
// down) cannot blank anything else.

// Same tint gain as the season page's category cells, for the same reason: these are
// deltas, and `heat` is scaled for probabilities.
const CATEGORY_GAIN = 2

// Rows that cannot help this week: no games left, or no better than the slot's player.
const FOLDED = new Set(['no_games', 'not_an_upgrade'])

const SORTS = {
  week: (a, b) => b.win_delta - a.win_delta,
  season: (a, b) => (b.season_delta ?? -1) - (a.season_delta ?? -1),
  games: (a, b) => b.games_left - a.games_left || b.win_delta - a.win_delta,
  rank: (a, b) => (a.rank ?? 1e9) - (b.rank ?? 1e9),
}

export default function WaiversWeek({
  version, week, team, me, picker, mode, locked, busy, onSign, healthy = false, onHealthy,
}) {
  const [payload, setPayload] = useState(null)
  const [error, setError] = useState('')
  const [chosen, setChosen] = useState(null)   // { team, personId } picked over the default
  const drop = chosen && chosen.team === team ? chosen.personId : null

  useEffect(() => {
    let live = true
    setPayload(null)
    api.getWeekWaivers(team, drop, week)
      .then((next) => { if (live) { setPayload(next); setError('') } })
      .catch((e) => {
        if (!live) return
        // A remembered slot that no longer exists (the trade landed, the player left):
        // fall back to the default rather than showing the refusal.
        if (drop != null) { setChosen(null); return }
        setError(e.message)
      })
    return () => { live = false }
  }, [version, week, team, drop])

  // The view switch stays on screen while loading or failed, so the way back is never
  // hidden behind a slow ESPN call.
  if (error || !payload) {
    return (
      <div className="tab-body">
        <section className="panel waivers">
          <div className="waivers-head"><h2>Waiver wire</h2>{mode}</div>
          {error
            ? <div className="error">{error}</div>
            : <div className="dim">Scoring the wire on the matchup…</div>}
        </section>
      </div>
    )
  }
  return (
    <div className="tab-body">
      <WeekView
        payload={payload}
        picker={picker}
        mode={mode}
        mine={team === me}
        locked={locked}
        busy={busy}
        onSign={onSign}
        healthy={healthy}
        onHealthy={onHealthy}
        onSlot={(personId) => setChosen({ team, personId })}
      />
    </div>
  )
}

function WeekView({
  payload, picker, mode, mine, locked, busy, onSign, onSlot, healthy, onHealthy,
}) {
  const { rows, categories, base, team, opponent, replaces } = payload
  const [sort, setSort] = useState('week')
  const injuryText = useInjuryText()
  const isHealthy = useIsHealthy()
  const [showAll, setShowAll] = useState(false)
  const [query, setQuery] = useState('')
  const [armed, setArmed] = useState(null)
  const canSign = Boolean(onSign) && locked && payload.open_slots > 0
  const who = mine ? 'your' : `${team}’s`
  // "this week" for the matchup being played, its number for a later one.
  const when = payload.current ? 'this week' : `in Matchup ${payload.period}`
  const matchup = payload.current ? 'this week’s matchup' : `Matchup ${payload.period}`

  // Healthy first and through a search, as on the season page (Waivers.jsx).
  const { visible, hidden, injured } = useMemo(() => {
    const q = query.trim().toLowerCase()
    const pool = healthy ? rows.filter((r) => isHealthy(r.person_id)) : rows
    const searched = q ? pool.filter((r) => r.name.toLowerCase().includes(q)) : pool
    const useful = searched.filter((r) => !FOLDED.has(r.value_note))
    const shown = showAll || q ? searched : useful
    return {
      visible: [...shown].sort(SORTS[sort]),
      hidden: searched.length - useful.length,
      injured: rows.length - pool.length,
    }
  }, [rows, sort, showAll, query, healthy, isHealthy])

  return (
    <section className="panel waivers">
      <div className="waivers-head">
        <h2>Waiver wire</h2>
        {mode}
        <span className="dim">
          {payload.available} free agents · scored on {picker || <strong>{team}</strong>}’s
          Matchup {payload.period} against <strong>{opponent}</strong>
        </span>
        <input
          className="waiver-search"
          value={query}
          placeholder="Filter by name"
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      <p className="note">
        <strong>Every number is a change to {who} chance of winning {matchup}</strong>
        {payload.current ? ', from the score so far' : ''}
        {payload.so_far
          ? <> ({payload.so_far[0]}–{payload.so_far[1]}–{payload.so_far[2]} in categories)</>
          : null}
        {payload.current ? ' with' : ', all'} {payload.days_left}{' '}
        {payload.days_left === 1 ? 'day' : 'days'}{payload.current ? ' left' : ' to play'}. Base:{' '}
        <strong>{pct(base.win, 1)}</strong> on {base.games_left} games left in the lineup.
        A pickup plays from <strong>{day(payload.pickup_day)}</strong>
        {payload.current
          ? ' (ESPN moves a transaction to tomorrow after about 7 PM ET)'
          : ', the matchup’s first day'}. Games left count
        the NBA team’s schedule, so an injured player still shows his team’s games.
        {canSign ? (
          <> <strong>Sign</strong> puts a player into {who} open spot for $0.</>
        ) : null}
      </p>

      {payload.options.length > 0 && (
        <div className="waiver-drop">
          <span>Every row {replaces.kind === 'drop' ? 'is a swap:' : 'fills'}</span>
          <select
            value={replaces.person_id ?? ''}
            onChange={(e) => onSlot(Number(e.target.value))}
            disabled={payload.options.length < 2}
            title={`Where the pickup goes. Each option shows the best single pickup it allows ${when}.`}
          >
            {payload.options.map((o) => (
              <option key={o.person_id ?? 'open'} value={o.person_id ?? ''}>
                {slotLabel(o)}
                {o.kind === 'drop' ? injuryText(o.person_id) : ''}
                {o.suggested ? ' (season pick)' : ''}
                {' — best '}{signedPct(o.best_win, 1)}
                {o.best_add ? ` with ${o.best_add}` : ''}
              </option>
            ))}
          </select>
          <span className="dim">
            {replaces.kind === 'drop'
              ? `Dropping ${replaces.name} gives up his ${replaces.games_left} `
                + `game${replaces.games_left === 1 ? '' : 's'} from ${day(payload.pickup_day)} on.`
              : replaces.kind === 'standin'
                ? `${replaces.name} is the free agent the model assumes fills this slot, `
                  + 'so a pickup is measured against him.'
                : 'Nobody is dropped.'}
          </span>
        </div>
      )}

      <div className="waiver-sorts">
        <span className="dim">Sort</span>
        {[['week', payload.current ? 'This week' : `Matchup ${payload.period}`],
          ['season', 'Season'], ['games', 'Games left'],
          ['rank', 'Pool rank']].map(([key, label]) => (
          <button key={key} className={sort === key ? 'on' : ''} onClick={() => setSort(key)}>
            {label}
          </button>
        ))}
        {onHealthy && (
          <>
            <span className="dim sort-gap">Show</span>
            <HealthToggle healthy={healthy} onChange={onHealthy} hiddenCount={injured} />
          </>
        )}
      </div>

      <div className="waiver-scroll">
        <table className="waiver-table">
          <thead>
            <tr>
              {canSign && <th />}
              <th className="num" title="Rank in the whole pool by baseline value">#</th>
              <th>Player</th>
              <th className="num" title={`Games his NBA team plays from ${payload.pickup_day} to the end of the matchup, in this slot`}>Left</th>
              <th className="num" title={`Change in ${who} chance of beating ${opponent} ${when}. The headline number.`}>Week</th>
              <th className="num" title="The same swap's change to the season-long win rate (the Season view's Win %). The cost of streaming, when negative.">Season</th>
              {categories.map((c, i) => (
                <th key={c.category} className="num" title={
                  `Change in ${who} chance of taking ${c.label} off ${opponent} ${when} `
                  + `(now ${pct(base.categories[i])})`
                  + (c.lower_is_better ? '; lower is better, sign already flipped' : '')
                }>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => (
              <tr key={row.person_id} className={row.win_delta > 0 ? 'helps' : ''}>
                {canSign && (
                  <td>
                    <button
                      className={`sign-button ${armed === row.person_id ? 'armed' : ''}`}
                      disabled={busy}
                      title={armed === row.person_id
                        ? `Click again to add ${row.name} to ${team} for $0`
                        : `Sign ${row.name} into an open spot`}
                      onClick={() => {
                        if (armed !== row.person_id) { setArmed(row.person_id); return }
                        setArmed(null)
                        onSign(row.person_id)
                      }}
                      onBlur={() => setArmed((a) => (a === row.person_id ? null : a))}
                    >
                      {armed === row.person_id ? 'Confirm' : 'Sign'}
                    </button>
                  </td>
                )}
                <td className="num dim">{row.rank}</td>
                <td className="name">
                  <span className="player-name" title={row.name}>{row.name}</span>
                  <InjuryTag pid={row.person_id} />
                  <span className="dim pos">{row.positions.join('/')}</span>
                  {row.team && <span className="nba-team">{row.team}</span>}
                  {row.value_note === 'already_there' && (
                    <span className="note-mark" title="The model already assumes this player
fills the slot, so signing him changes nothing it projects.">assumed</span>
                  )}
                  {row.value_note === 'no_games' && (
                    <span className="note-mark" title="His team has no games left in this
matchup from the pickup day on.">no games</span>
                  )}
                  {row.value_note === 'not_an_upgrade' && (
                    <span className="note-mark" title="He does not improve this
matchup over the slot's current player.">no gain</span>
                  )}
                </td>
                <td className="num games-left">{row.games_left}</td>
                <td className={`num big-delta ${tone(row.win_delta)}`}>
                  {signedPct(row.win_delta, 1)}
                </td>
                <td className={`num ${row.season_delta == null ? 'dim' : tone(row.season_delta)}`}>
                  {row.season_delta == null ? '—' : signedPct(row.season_delta, 1)}
                </td>
                {row.categories.map((value, i) => (
                  <td
                    key={categories[i].category}
                    className="num heat"
                    style={{ background: heat(0.5 + value * CATEGORY_GAIN) }}
                    title={weekLine(row, categories[i])}
                  >
                    {signedPct(value, 1)}
                  </td>
                ))}
              </tr>
            ))}
            {visible.length === 0 && (
              <tr><td colSpan={5 + (canSign ? 1 : 0) + categories.length} className="dim">
                Nobody matches.
              </td></tr>
            )}
          </tbody>
        </table>
      </div>

      <p className="note">
        {hidden > 0 && !showAll ? (
          <>
            <strong>{hidden} free {hidden === 1 ? 'agent is' : 'agents are'} hidden</strong>:
            no games left {when}, or no better than{' '}
            {replaces?.name ?? 'an empty slot'} for this matchup.{' '}
            <button className="link" onClick={() => setShowAll(true)}>show them</button>
          </>
        ) : hidden > 0 ? (
          <button className="link" onClick={() => setShowAll(false)}>
            hide the {hidden} who do not help {when}
          </button>
        ) : (
          <>Every free agent shown would help {who} matchup.</>
        )}
      </p>
    </section>
  )
}

function slotLabel(option) {
  if (option.kind === 'drop') {
    return `Drop ${option.name} (${option.games_left} left)`
  }
  if (option.kind === 'standin') {
    return `Open slot from ${day(option.from)} (no drop)`
  }
  return 'Open slot (no drop)'
}

// A category cell's tooltip: his projected contribution to it this week.
function weekLine(row, category) {
  const rate = row.per_game?.[category.category]
  if (rate == null) return null
  if (category.percentage) return `${row.name}: ${(rate * 100).toFixed(1)}% projected`
  return `${row.name}: ${(rate * row.games_left).toFixed(1)} ${category.label} projected `
    + `over ${row.games_left} game${row.games_left === 1 ? '' : 's'}`
}

function day(iso) {
  if (!iso) return '—'
  const d = new Date(`${iso}T12:00:00`)
  return d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })
}
