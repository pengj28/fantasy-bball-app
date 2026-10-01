import { useEffect, useMemo, useState } from 'react'
import * as api from '../api'
import { tone } from '../format'

// The Pre-draft tab: every player's value and projection as they stood at the auction.
//
// FROZEN. This reads a file written once by backend/scripts/freeze_predraft.py, not a
// live computation, so a later projections refresh or settings edit cannot change it --
// which is the point. Every other tab answers "what is true now"; this one answers "what
// did the board say when the room was bidding", and the two drift apart the first time
// the projections are re-saved. It fetches once, on its own, like the other post-draft
// tabs, so a failure here cannot blank the draft screen.
//
// SURPLUS IS VALUE MINUS PRICE, from the buyer's side: green is a player who went for
// less than the pre-draft board said he was worth. The board's dollar figure is the
// model's market price, not a promise -- a big red number is a team that disagreed with
// the model, which is not automatically a mistake.

const LABELS = {
  fg_pct: 'FG%', ft_pct: 'FT%', fg3m: '3PM', pts: 'PTS', reb: 'REB', ast: 'AST',
  stl: 'STL', blk: 'BLK', tov: 'TO', pf: 'PF', fgmi: 'FGMI',
}

const PERCENT = new Set(['fg_pct', 'ft_pct'])

function stat(category, value) {
  if (value == null || !Number.isFinite(value)) return '—'
  return PERCENT.has(category) ? value.toFixed(3).replace(/^0/, '') : value.toFixed(1)
}

const money = (v) => (v == null ? '—' : `$${Math.round(v)}`)
const signedMoney = (v) =>
  v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}$${Math.abs(Math.round(v))}`

const surplus = (row) => (row.paid == null ? null : row.market_price - row.paid)

// Column -> value. `null` always sorts last, in either direction: a blank is "not
// drafted", not zero, and letting undrafted players collect at the top of an ascending
// price sort as if they were $0 lots is exactly the misreading the blank prevents.
function sortValue(row, key) {
  if (key === 'name') return row.name.toLowerCase()
  if (key === 'drafted_by') return row.drafted_by
  if (key === 'surplus') return surplus(row)
  if (key.startsWith('stat:')) return row.stats[key.slice(5)]
  return row[key]
}

// Defaults when a column is first clicked: rank and names read best ascending, every
// value column best descending. TO is lower-is-better, so it starts ascending too.
const ASCENDING_FIRST = new Set(['rank', 'name', 'drafted_by', 'stat:tov'])

export default function Predraft() {
  const [payload, setPayload] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let live = true
    api.getPredraft()
      .then((next) => { if (live) setPayload(next) })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [])

  if (error) return <div className="tab-body"><div className="error">{error}</div></div>
  if (!payload) return <div className="tab-body dim">Loading the frozen board…</div>
  return <div className="tab-body"><PredraftView payload={payload} /></div>
}

export function PredraftView({ payload }) {
  const { players, settings, team_names: teamNames } = payload
  const categories = settings.categories
  const [query, setQuery] = useState('')
  const [show, setShow] = useState('all')        // 'all' | 'drafted' | 'undrafted' | team
  const [sort, setSort] = useState({ key: 'rank', asc: true })
  const [byTeam, setByTeam] = useState(false)

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    const rows = players.filter((r) => {
      if (q && !r.name.toLowerCase().includes(q)) return false
      if (show === 'drafted') return r.drafted_by != null
      if (show === 'undrafted') return r.drafted_by == null
      if (show !== 'all') return r.drafted_by === show
      return true
    })
    const dir = sort.asc ? 1 : -1
    return [...rows].sort((a, b) => {
      const x = sortValue(a, sort.key)
      const y = sortValue(b, sort.key)
      if (x == null && y == null) return a.rank - b.rank
      if (x == null) return 1
      if (y == null) return -1
      if (x < y) return -dir
      if (x > y) return dir
      return a.rank - b.rank
    })
  }, [players, query, show, sort])

  const teams = useMemo(() => {
    const out = teamNames.map((name) => {
      const mine = players.filter((r) => r.drafted_by === name)
      const spent = mine.reduce((s, r) => s + r.paid, 0)
      const value = mine.reduce((s, r) => s + r.market_price, 0)
      return { name, count: mine.length, spent, value, surplus: value - spent }
    })
    return out.sort((a, b) => b.surplus - a.surplus)
  }, [players, teamNames])

  const header = (key, label, { num = true, title } = {}) => {
    const on = sort.key === key
    return (
      <th
        className={`${num ? 'num ' : ''}sortable ${on ? 'sorted' : ''}`}
        title={title}
        onClick={() => setSort(on
          ? { key, asc: !sort.asc }
          : { key, asc: ASCENDING_FIRST.has(key) })}
      >
        {label}<span className="sort-arrow">{on ? (sort.asc ? '▲' : '▼') : ''}</span>
      </th>
    )
  }

  const frozen = payload.frozen_at?.slice(0, 10)
  const auctionEnd = payload.auction_end?.slice(0, 10)

  return (
    <section className="panel waivers predraft">
      <div className="waivers-head">
        <h2>Pre-draft board</h2>
        <span className="dim">
          {players.length} players · {settings.teams}×{settings.roster_spots}, $
          {settings.budget} · {categories.length} categories
        </span>
        <select className="waiver-team" value={show} onChange={(e) => setShow(e.target.value)}>
          <option value="all">All players</option>
          <option value="drafted">Drafted</option>
          <option value="undrafted">Undrafted</option>
          {teamNames.map((name) => <option key={name} value={name}>{name}</option>)}
        </select>
        <input
          className="waiver-search"
          value={query}
          placeholder="Filter by name"
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      <p className="note">
        <strong>Frozen, not live.</strong> Values and projections from{' '}
        <code>{payload.source}</code>, the file in use during the auction, frozen {frozen}.
        The auction result is cut at the last paid purchase ({auctionEnd}), so trades and
        pickups since then are not here. <strong>$</strong> is the board’s pre-draft market
        price; <strong>Surplus</strong> is that minus what the player went for — green went
        cheap. Refreshing projections never changes this page.{' '}
        <button className="link" onClick={() => setByTeam(!byTeam)}>
          {byTeam ? 'hide' : 'show'} the auction by team
        </button>
      </p>

      {byTeam && (
        <table className="waiver-table predraft-teams">
          <thead>
            <tr>
              <th>Team</th>
              <th className="num">Players</th>
              <th className="num">Spent</th>
              <th className="num" title="Sum of the pre-draft market price of the players
this team bought">Board value</th>
              <th className="num" title="Board value minus spent">Surplus</th>
            </tr>
          </thead>
          <tbody>
            {teams.map((t) => (
              <tr key={t.name} className="clickable" onClick={() => setShow(t.name)}
                title={`Show ${t.name}’s auction`}>
                <td>{t.name}</td>
                <td className="num dim">{t.count}</td>
                <td className="num">{money(t.spent)}</td>
                <td className="num">{money(t.value)}</td>
                <td className={`num big-delta ${tone(t.surplus)}`}>{signedMoney(t.surplus)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <div className="waiver-scroll">
        <table className="waiver-table">
          <thead>
            <tr>
              {header('rank', '#', { title: 'Pre-draft rank by baseline value' })}
              {header('name', 'Player', { num: false })}
              {header('gp', 'GP', { title: 'Projected games played' })}
              {header('market_price', '$', { title: 'Pre-draft market price' })}
              {header('vor', 'VOR', { title: 'Value over replacement at his position' })}
              {header('baseline_value', 'Value', {
                title: 'Baseline value: per-game G-score total' })}
              {categories.map((c) => header(`stat:${c}`, LABELS[c] || c.toUpperCase(), {
                title: `Projected ${LABELS[c] || c} per game`,
              }))}
              {header('drafted_by', 'Drafted by', { num: false })}
              {header('paid', 'Paid')}
              {header('surplus', 'Surplus', { title: 'Pre-draft $ minus price paid' })}
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => (
              <tr key={r.person_id}>
                <td className="num dim">{r.rank}</td>
                <td className="name">
                  <span className="player-name" title={r.name}>{r.name}</span>
                  <span className="dim pos">{r.positions.join('/')}</span>
                  {r.team && <span className="nba-team">{r.team}</span>}
                </td>
                <td className="num dim">{r.gp}</td>
                <td className="num big-delta">{money(r.market_price)}</td>
                <td className={`num ${tone(r.vor)}`}>{r.vor.toFixed(2)}</td>
                <td className="num">{r.baseline_value.toFixed(2)}</td>
                {categories.map((c) => (
                  <td key={c} className="num">{stat(c, r.stats[c])}</td>
                ))}
                <td className={r.drafted_by ? '' : 'dim'}>{r.drafted_by || '—'}</td>
                <td className="num">{money(r.paid)}</td>
                <td className={`num ${tone(surplus(r))}`}>{signedMoney(surplus(r))}</td>
              </tr>
            ))}
            {visible.length === 0 && (
              <tr><td colSpan={9 + categories.length} className="dim">Nobody matches.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  )
}
