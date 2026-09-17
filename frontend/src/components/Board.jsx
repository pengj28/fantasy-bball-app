import { useMemo, useState } from 'react'
import { matches } from '../fold'

// The board. Section 15: RAW PER-GAME STATS, never z-scores -- a G-score means nothing
// to a human scanning mid-auction, so the valuation columns stay backend-only and what
// shows is the stat line the price came from.
//
// Two highlights, never blended (section 8). A star means your build has made this
// player worth more to you than their raw ranking; a green tint means you can get them
// for materially less than they are worth to you. A row that is both is the strongest
// thing on the board, and collapsing them into one number would destroy exactly that.

const POSITIONS = ['PG', 'SG', 'SF', 'PF', 'C']

const COUNTING = [
  ['fg3m', '3PM'], ['pts', 'PTS'], ['reb', 'REB'], ['ast', 'AST'],
  ['stl', 'STL'], ['blk', 'BLK'], ['tov', 'TO'],
]

export default function Board({ rows, onStage, stagedId }) {
  // Section 9.5: default to the rosterable tier. 428 rows is a wall of players nobody
  // in this league will draft; ~145 is the board.
  const [rosterableOnly, setRosterableOnly] = useState(true)
  const [positions, setPositions] = useState([])
  const [query, setQuery] = useState('')

  const visible = useMemo(() => rows.filter((row) => {
    if (rosterableOnly && row.vor <= 0) return false
    if (positions.length && !row.positions.some((p) => positions.includes(p))) return false
    if (query.trim() && !matches(row.name, query)) return false
    return true
  }), [rows, rosterableOnly, positions, query])

  function togglePosition(position) {
    setPositions((current) => current.includes(position)
      ? current.filter((p) => p !== position)
      : [...current, position])
  }

  return (
    <section className="board">
      <div className="board-filters">
        <input
          className="board-search"
          value={query}
          placeholder="Filter board…"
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
        <button
          type="button"
          className={`chip ${rosterableOnly ? 'on' : ''}`}
          onClick={() => setRosterableOnly((v) => !v)}
          title="Players above replacement level"
        >
          VOR &gt; 0
        </button>
        <span className="count">{visible.length} shown</span>
      </div>

      <div className="board-scroll">
        <table>
          <thead>
            <tr>
              <th className="num">#</th>
              <th>Player</th>
              <th>Pos</th>
              <th className="num">GP</th>
              <th className="num">FG%</th>
              <th className="num">FT%</th>
              {COUNTING.map(([key, label]) => (
                <th key={key} className="num">{label}</th>
              ))}
              <th className="num">$</th>
              <th className="num" title="Walk-away price, not a bidding policy">
                Walk‑away
              </th>
              <th className="num" title="Live value minus neutral-state baseline value">
                Fit
              </th>
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => (
              <tr
                key={row.person_id}
                // Clicking a row stages that player into the entry slot (section 9.5).
                onClick={() => onStage(row)}
                className={[
                  row.bargain ? 'bargain' : '',
                  row.person_id === stagedId ? 'staged-row' : '',
                ].join(' ')}
              >
                <td className="num dim">{row.rank}</td>
                <td className="name">
                  {row.star && <span className="star" title="Fits your build">★</span>}
                  {row.name}
                  {row.strategies.length > 0 && (
                    <span className="chips" title="Builds that value this player above Balanced">
                      {row.strategies.slice(0, 2).map((s) => (
                        <span key={s} className="mini">{s.replace('Punt ', '')}</span>
                      ))}
                    </span>
                  )}
                </td>
                <td className="dim">{row.positions.join('/')}</td>
                <td className="num dim">{row.gp}</td>
                <td className="num">{row.stats.fg_pct.toFixed(3).slice(1)}</td>
                <td className="num">{row.stats.ft_pct.toFixed(3).slice(1)}</td>
                {COUNTING.map(([key]) => (
                  <td key={key} className="num">{row.stats[key].toFixed(1)}</td>
                ))}
                <td className="num money">{Math.round(row.market_price)}</td>
                <td className="num walkaway">
                  {row.max_bid == null ? '–' : Math.round(row.max_bid)}
                </td>
                <td className={`num ${row.fit_delta > 0 ? 'pos' : row.fit_delta < 0 ? 'neg' : 'dim'}`}>
                  {row.fit_delta === 0 ? '0' : row.fit_delta.toFixed(3)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}
