import { useEffect, useMemo, useState } from 'react'
import * as api from './api'
import { matches } from '../shared/fold'
import { InjuryTag } from '../shared/injuries'

// The Player Stats tab: every projected player's per-game line as the model sees it NOW.
//
// It replaced the Pre-draft tab, which showed the auction board frozen at pick 0. The
// frozen board still exists and the Rosters tab still prices from it ("board $"); this
// tab shows the live projections instead: the saved Hashtag line with every game played
// this season folded in (backend/fbb/projections/live.py), refetched daily by the
// backend. So these numbers move on their own, and the header says through which day.
//
// RANKED BY THE MODEL'S VALUE, not by one stat: the board's aggregate G-score times
// availability. The +/- column is how far that rank has moved IN THE LAST WEEK -- against
// the live board rebuilt from only the games before then -- so it shows who is moving
// now rather than the whole season's drift. Its tooltip also gives the preseason rank,
// and every stat cell's tooltip gives its preseason number.
//
// Fetches on its own, so a failure here cannot blank another tab. It refetches when the
// league changes (`version`) and when the backend reports newer game logs (`refreshKey`).

const POSITIONS = ['PG', 'SG', 'SF', 'PF', 'C']
const OWNERSHIP = [['all', 'All'], ['fa', 'Free agents']]

// ANY ROSTER, NOT JUST YOURS. Beside All and Free agents, a dropdown of every team in the
// league shows that team's whole roster, IR included. `ownership` is 'all', 'fa', or the
// name of the team picked; a team that has since been renamed falls back to 'all'.
export default function PlayerStats({ version, refreshKey, teams = [] }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [positions, setPositions] = useState([])
  const [ownership, setOwnership] = useState('all')
  const [sort, setSort] = useState(null)

  useEffect(() => {
    let live = true
    api.getPlayers()
      .then((next) => { if (live) { setData(next); setError('') } })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [version, refreshKey])

  const team = teams.includes(ownership) ? ownership : null

  const shown = useMemo(() => {
    if (!data) return []
    const filtered = data.rows.filter((row) => {
      if (query && !matches(row.name, query)) return false
      if (positions.length && !row.positions.some((p) => positions.includes(p))) return false
      if (ownership === 'fa' && row.owner) return false
      if (team && row.owner !== team) return false
      return true
    })
    if (!sort) return filtered
    const key = sortValue(sort.key)
    return [...filtered].sort((a, b) => sort.direction * (key(a) - key(b)))
  }, [data, query, positions, ownership, team, sort])

  if (error) return <div className="tab-body"><div className="error">{error}</div></div>
  if (!data) return <div className="tab-body dim">Loading player stats…</div>

  const categories = data.categories

  // First click sorts best first: high for most stats, low for turnovers and rank.
  function toggleSort(key, ascendingFirst = false) {
    const first = ascendingFirst ? 1 : -1
    setSort((current) => {
      if (!current || current.key !== key) return { key, direction: first }
      if (current.direction === first) return { key, direction: -first }
      return null
    })
  }

  function SortHeader({ sortKey, label, title, ascendingFirst = false, className = 'num statcol' }) {
    const active = sort && sort.key === sortKey
    return (
      <th
        className={`${className} sortable ${active ? 'sorted' : ''}`}
        onClick={() => toggleSort(sortKey, ascendingFirst)}
        title={title ? `${title} — click to sort` : 'Click to sort'}
      >
        {label}
        <span className="sort-arrow">{active ? (sort.direction === -1 ? '▾' : '▴') : ''}</span>
      </th>
    )
  }

  function togglePosition(position) {
    setPositions((current) => current.includes(position)
      ? current.filter((p) => p !== position)
      : [...current, position])
  }

  return (
    <div className="player-stats">
      <section className="board">
        <div className="board-filters">
          <input
            className="board-search"
            value={query}
            placeholder="Find a player…"
            onChange={(e) => setQuery(e.target.value)}
          />
          {POSITIONS.map((position) => (
            <button
              key={position}
              type="button"
              className={`chip ${positions.includes(position) ? 'on' : ''}`}
              onClick={() => togglePosition(position)}
            >
              {position}
            </button>
          ))}
          <span className="filter-gap" />
          {OWNERSHIP.map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`chip ${ownership === key || (key === 'all' && !team && ownership !== 'fa') ? 'on' : ''}`}
              onClick={() => setOwnership(key)}
            >
              {label}
            </button>
          ))}
          <select
            className={`chip team-chip ${team ? 'on' : ''}`}
            value={team ?? ''}
            onChange={(e) => setOwnership(e.target.value || 'all')}
            title="Show one team's whole roster, IR included"
          >
            <option value="">Team…</option>
            {teams.map((name) => (
              <option key={name} value={name}>
                {name}{name === data.my_team ? ' (you)' : ''}
              </option>
            ))}
          </select>
          <span className="count">{shown.length} of {data.rows.length} players · per game</span>
        </div>
        <div className="board-scroll">
          <table>
            <thead>
              <tr>
                <SortHeader sortKey="rank" label="#" ascendingFirst
                  title="Rank by the model's value" />
                <SortHeader sortKey="move" label="±"
                  title={`Rank change in the last week, since the morning of ${data.week_ago ?? 'a week ago'}`} />
                <th>Player</th>
                <th>NBA</th>
                <th>Owner</th>
                <SortHeader sortKey="gp" label="GP" title="Projected games, full season" />
                <SortHeader sortKey="live_games" label="G"
                  title="Games played this season, already folded into the line" />
                <SortHeader sortKey="mpg" label="MPG" />
                {categories.map((c) => (
                  <SortHeader
                    key={c.key}
                    sortKey={`stat:${c.key}`}
                    label={c.label}
                    ascendingFirst={c.lower_is_better}
                  />
                ))}
                <SortHeader sortKey="value" label="Value"
                  title="The model's value: aggregate G-score x availability" />
              </tr>
            </thead>
            <tbody>
              {shown.map((row) => (
                <tr key={row.person_id} className={row.owner === data.my_team ? 'mine' : ''}>
                  <td className="num dim">{row.rank}</td>
                  <td className={`num ${moveTone(row)}`} title={moveTitle(row)}>
                    {moveLabel(row)}
                  </td>
                  <td className="name">
                    {row.name}
                    <InjuryTag pid={row.person_id} />
                    <span className="chips">
                      {row.positions.map((p) => <span key={p} className="mini">{p}</span>)}
                    </span>
                  </td>
                  <td className="dim">{row.team ?? ''}</td>
                  <td className={row.owner ? '' : 'dim'}>
                    {row.owner ?? 'FA'}{row.ir ? <span className="mini">IR</span> : null}
                  </td>
                  <td className="num">{row.gp}</td>
                  <td className="num dim">{row.live_games || ''}</td>
                  <td className="num" title={was(row, 'mpg', row.preseason?.mpg, 1)}>
                    {row.mpg.toFixed(1)}
                  </td>
                  {categories.map((c) => (
                    <StatCell key={c.key} row={row} category={c} />
                  ))}
                  <td className="num" title={was(row, 'value', row.preseason?.value, 2)}>
                    {row.value.toFixed(2)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <footer className="caveat">
        <strong>Live projections.</strong> Each line is the saved preseason projection updated
        with every game played so far, weighted by how much a few games actually say (a hot
        week moves a player less than his raw average). Hover a number for its preseason
        value. Percentages show attempts per game in the tooltip.
      </footer>
    </div>
  )
}

function StatCell({ row, category }) {
  const value = row.stats[category.key]
  const before = row.preseason?.stats?.[category.key]
  if (category.kind === 'percentage') {
    const [made, tried, triedBefore] = category.key === 'fg_pct'
      ? [row.fgm, row.fga, row.preseason?.fga]
      : [row.ftm, row.fta, row.preseason?.fta]
    const lines = [`${made.toFixed(1)} / ${tried.toFixed(1)} per game`]
    if (before != null) {
      lines.push(`Preseason ${(before * 100).toFixed(1)}% on ${triedBefore.toFixed(1)} attempts`)
    }
    return (
      <td className="num statcol" title={lines.join('\n')}>
        {(value * 100).toFixed(1)}
      </td>
    )
  }
  return (
    <td className="num statcol" title={before == null ? '' : `Preseason ${before.toFixed(1)}`}>
      {value.toFixed(1)}
    </td>
  )
}

function sortValue(key) {
  if (key.startsWith('stat:')) {
    const stat = key.slice(5)
    return (row) => row.stats[stat]
  }
  if (key === 'move') return (row) => weekMove(row) ?? 0
  return (row) => row[key]
}

// Places gained since a week ago: positive is up the list.
function weekMove(row) {
  return row.last_week_rank == null ? null : row.last_week_rank - row.rank
}

function moveLabel(row) {
  const move = weekMove(row)
  if (!move) return ''
  return move > 0 ? `+${move}` : `${move}`
}

function moveTone(row) {
  const move = weekMove(row)
  return move > 0 ? 'pos' : move < 0 ? 'neg' : ''
}

function moveTitle(row) {
  const parts = []
  if (row.last_week_rank != null) parts.push(`A week ago: #${row.last_week_rank}`)
  if (row.preseason) parts.push(`Preseason: #${row.preseason.rank}`)
  return parts.join(' · ')
}

function was(row, field, before, digits) {
  if (before == null) return ''
  return `Preseason ${before.toFixed(digits)}`
}
