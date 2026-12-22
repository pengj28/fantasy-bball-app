import { useEffect, useMemo, useState } from 'react'
import * as api from './api'
import { matches } from '../shared/fold'
import { HealthToggle, InjuryTag, useIsHealthy } from '../shared/injuries'
import { ACTUAL, PROJECTION, compareTones, lineFor } from './compare'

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
// TWO VIEWS, a dropdown in the filter bar. PROJECTION is the live blend above, the line
// every other tab runs on. ACTUAL is what each player has really averaged this season,
// raw, no prior (backend `actual_lines`): a hot fortnight as it happened rather than
// shrunk toward his preseason line. It has its OWN value and rank, PER GAME: the board's
// G-score of his real averages with games played left out (backend `actual_values`), so
// it is pure production -- ten games or two, the same nights are the same value. It is
// ordered by that rank. It drops the two columns that only describe the projection
// (projected GP and the week's rank move), and every tooltip -- rank and value included
// -- gives the projection's number beside it. A player who has not played reads "—" and
// sorts last.
//
// COMPARE. Tick players (the checkbox, or anywhere on the row) and they stack in a panel
// above the list with the same columns, so each stat reads straight down across them.
// The panel sits outside the list's scroll and ignores the filters: the way to build a
// comparison is search one name, tick, search the next. In each column the best is green
// and the worst red, judged on the numbers as shown, so two players reading 12.3 are a
// tie. "Leads" counts the league's categories a player is best in, ties included. The
// selection is held by SeasonApp, so it survives switching tabs.
//
// Fetches on its own, so a failure here cannot blank another tab. It refetches when the
// league changes (`version`) and when the backend reports newer game logs (`refreshKey`).

const POSITIONS = ['PG', 'SG', 'SF', 'PF', 'C']
const OWNERSHIP = [['all', 'All'], ['fa', 'Free agents']]

// ANY ROSTER, NOT JUST YOURS. Beside All and Free agents, a dropdown of every team in the
// league shows that team's whole roster, IR included. `ownership` is 'all', 'fa', or the
// name of the team picked; a team that has since been renamed falls back to 'all'.
export default function PlayerStats({
  version, refreshKey, teams = [], compare = [], onCompare = () => {},
  healthy = false, onHealthy = () => {},
}) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [positions, setPositions] = useState([])
  const [ownership, setOwnership] = useState('all')
  const [sort, setSort] = useState(null)
  const [view, setView] = useState(PROJECTION)
  const isHealthy = useIsHealthy()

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
      if (healthy && !isHealthy(row.person_id)) return false
      return true
    })
    // The Actual view's own order is its own rank; the projection's is the rows' order.
    const order = sort ?? (view === ACTUAL ? { key: 'rank', direction: 1 } : null)
    if (!order) return filtered
    const key = sortValue(order.key, view)
    return [...filtered].sort((a, b) => {
      const [x, y] = [key(a), key(b)]
      // Nobody's number beats a missing one, whichever way the column is sorted.
      if (x == null || y == null) return (x == null) - (y == null)
      return order.direction * (x - y)
    })
  }, [data, query, positions, ownership, team, sort, view, healthy, isHealthy])

  const picked = useMemo(
    () => (data ? data.rows.filter((row) => compare.includes(row.person_id)) : []),
    [data, compare],
  )
  const tones = useMemo(
    () => (data ? compareTones(picked, data.categories, view) : {}),
    [data, picked, view],
  )

  if (error) return <div className="tab-body"><div className="error">{error}</div></div>
  if (!data) return <div className="tab-body dim">Loading player stats…</div>

  const categories = data.categories
  const actual = view === ACTUAL
  const season = data.season ?? 'this season'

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

  function togglePick(personId) {
    onCompare(compare.includes(personId)
      ? compare.filter((id) => id !== personId)
      : [...compare, personId])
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
          <span className="filter-gap" />
          <select
            className={`chip team-chip ${actual ? 'on' : ''}`}
            value={view}
            onChange={(e) => setView(e.target.value)}
            title="Projection: the preseason line with this season's games blended in, as every other tab uses it. Actual: what players have really averaged so far."
          >
            <option value={PROJECTION}>Stats: projection</option>
            <option value={ACTUAL}>Stats: actual {season}</option>
          </select>
          <span className="filter-gap" />
          <HealthToggle healthy={healthy} onChange={onHealthy} buttonClass="chip" />
          <span className="count">{shown.length} of {data.rows.length} players · per game</span>
        </div>
        {picked.length > 0 && (
          <ComparePanel
            rows={picked}
            view={view}
            categories={categories}
            tones={tones}
            onRemove={togglePick}
            onClear={() => onCompare([])}
          />
        )}
        <div className="board-scroll">
          <table>
            <thead>
              <tr>
                <th className="pick-col" title="Tick players to compare them side by side" />
                <SortHeader sortKey="rank" label="#" ascendingFirst
                  title={actual ? `Rank by actual ${season} value` : "Rank by the model's value"} />
                {!actual && <SortHeader sortKey="move" label="±"
                  title={`Rank change in the last week, since the morning of ${data.week_ago ?? 'a week ago'}`} />}
                <th>Player</th>
                <th>NBA</th>
                <th>Owner</th>
                {!actual && <SortHeader sortKey="gp" label="GP" title="Projected games, full season" />}
                <SortHeader sortKey="live_games" label="G"
                  title={actual ? `Games played in ${season}`
                    : 'Games played this season, already folded into the line'} />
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
                  title={actual
                    ? `Per-game value of the actual ${season} averages: the board's aggregate G-score, games played left out`
                    : "The model's value: aggregate G-score x availability"} />
              </tr>
            </thead>
            <tbody>
              {shown.map((row) => {
                const on = compare.includes(row.person_id)
                return (
                  <tr
                    key={row.person_id}
                    className={`${row.owner === data.my_team ? 'mine' : ''} ${on ? 'picked' : ''}`}
                    onClick={() => togglePick(row.person_id)}
                  >
                    <td className="pick-col">
                      {/* The row's click does the toggling; the box only shows it. */}
                      <input type="checkbox" checked={on} readOnly tabIndex={-1} />
                    </td>
                    <RowCells row={row} view={view} categories={categories} />
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>
      <footer className="caveat">
        {actual ? (
          <><strong>Actual {season} stats.</strong> What each player has averaged in this
          season's finished games, with no projection blended in, ranked per game: the
          board's G-score of these real averages, with games played left out, so a small
          sample counts at face value (read it against G). Percentages are season totals,
          made over attempted. Hover any number for the projection's.</>
        ) : (
          <><strong>Live projections.</strong> Each line is the saved preseason projection
          updated with every game played so far, weighted by how much a few games actually
          say (a hot week moves a player less than his raw average). Hover a number for its
          preseason value. Percentages show attempts per game in the tooltip.</>
        )}
      </footer>
    </div>
  )
}

// Everything from rank to value, shared by the list and the compare panel so the two can
// never disagree on a column. `tone(key)` is the compare panel's best/worst class.
function RowCells({ row, view, categories, tone = () => '' }) {
  const actual = view === ACTUAL
  const line = lineFor(row, view)
  return (
    <>
      <td className={`num dim ${tone('rank')}`} title={actual ? `Projection #${row.rank}` : undefined}>
        {line?.rank ?? '—'}
      </td>
      {!actual && (
        <td className={`num ${moveTone(row)}`} title={moveTitle(row)}>
          {moveLabel(row)}
        </td>
      )}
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
      {!actual && <td className={`num ${tone('gp')}`}>{row.gp}</td>}
      <td className={`num ${actual ? '' : 'dim'}`}>{line?.games || (actual ? '—' : '')}</td>
      <td
        className={`num ${tone('mpg')}`}
        title={actual ? `Projection ${row.mpg.toFixed(1)}` : was(row, 'mpg', row.preseason?.mpg, 1)}
      >
        {line ? line.mpg.toFixed(1) : '—'}
      </td>
      {categories.map((c) => (
        <StatCell key={c.key} row={row} view={view} category={c} tone={tone(`stat:${c.key}`)} />
      ))}
      <td
        className={`num ${tone('value')}`}
        title={actual ? `Projection ${row.value.toFixed(2)}` : was(row, 'value', row.preseason?.value, 2)}
      >
        {line ? line.value?.toFixed(2) ?? '—' : '—'}
      </td>
    </>
  )
}

function ComparePanel({ rows, view, categories, tones, onRemove, onClear }) {
  const comparing = rows.length > 1
  const actual = view === ACTUAL
  return (
    <div className="compare">
      <div className="compare-head">
        <strong>Comparing {rows.length}</strong>
        <span className="dim">
          {comparing
            ? 'best in each column in green, worst in red'
            : 'tick another player to compare'}
        </span>
        <button className="link" onClick={onClear}>clear</button>
      </div>
      <table>
        <thead>
          <tr>
            <th className="pick-col" />
            <th className="num">#</th>
            {!actual && <th className="num">±</th>}
            <th>Player</th>
            <th>NBA</th>
            <th>Owner</th>
            {!actual && <th className="num">GP</th>}
            <th className="num">G</th>
            <th className="num">MPG</th>
            {categories.map((c) => <th key={c.key} className="num statcol">{c.label}</th>)}
            <th className="num">Value</th>
            {comparing && (
              <th className="num" title="Categories this player is best in among those compared, ties included">
                Leads
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const tone = (key) => (tones[key] ? `cmp-${tones[key][row.person_id] || 'mid'}` : '')
            const leads = categories.filter((c) => tones[`stat:${c.key}`]?.[row.person_id] === 'best').length
            return (
              <tr key={row.person_id}>
                <td className="pick-col">
                  <button className="link" title="Remove from the comparison"
                    onClick={() => onRemove(row.person_id)}>×</button>
                </td>
                <RowCells row={row} view={view} categories={categories} tone={tone} />
                {comparing && <td className="num">{leads}/{categories.length}</td>}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

// One stat. Its tooltip gives the line it is read against: the preseason projection in
// the Projection view, the projection itself in the Actual view.
function StatCell({ row, view, category, tone = '' }) {
  const actual = view === ACTUAL
  const line = lineFor(row, view)
  if (!line) return <td className="num statcol dim">—</td>
  const value = line.stats[category.key]
  const [label, against] = actual
    ? ['Projection', lineFor(row, PROJECTION)]
    : ['Preseason', row.preseason]
  const before = against?.stats?.[category.key]
  if (category.kind === 'percentage') {
    const fg = category.key === 'fg_pct'
    const [made, tried] = fg ? [line.fgm, line.fga] : [line.ftm, line.fta]
    const triedBefore = fg ? against?.fga : against?.fta
    const lines = [`${made.toFixed(1)} / ${tried.toFixed(1)} per game`]
    if (before != null && triedBefore != null) {
      lines.push(`${label} ${(before * 100).toFixed(1)}% on ${triedBefore.toFixed(1)} attempts`)
    }
    return (
      <td className={`num statcol ${tone}`} title={lines.join('\n')}>
        {value == null ? '—' : (value * 100).toFixed(1)}
      </td>
    )
  }
  return (
    <td className={`num statcol ${tone}`} title={before == null ? '' : `${label} ${before.toFixed(1)}`}>
      {value.toFixed(1)}
    </td>
  )
}

// What a sort key reads in `view`. Null for a number the view does not have (a player who
// has not played, in Actual), which the sort puts last.
function sortValue(key, view) {
  const line = (row) => lineFor(row, view)
  if (key.startsWith('stat:')) {
    const stat = key.slice(5)
    return (row) => line(row)?.stats[stat] ?? null
  }
  if (key === 'mpg') return (row) => line(row)?.mpg ?? null
  if (key === 'live_games') return (row) => line(row)?.games ?? null
  if (key === 'rank' || key === 'value') return (row) => line(row)?.[key] ?? null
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
