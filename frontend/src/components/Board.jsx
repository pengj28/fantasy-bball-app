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

// The three negatives sit together at the end so a scanning eye does not have to
// remember which way each column points. FGMI is field goals MISSED (fga - fgm) and PF
// is fouls; both were added when the league went to eleven categories, and for both,
// lower is better.
const COUNTING = [
  ['fg3m', '3PM'], ['pts', 'PTS'], ['reb', 'REB'], ['ast', 'AST'],
  ['stl', 'STL'], ['blk', 'BLK'],
  ['tov', 'TO'], ['pf', 'PF'], ['fgmi', 'FGMI'],
]

const LOWER_IS_BETTER = new Set(['tov', 'pf', 'fgmi'])

// PF IS THE ONE COLUMN THAT CAN BE A GUESS. No public projection system forecasts fouls
// -- not Hashtag, not DARKO, and not ESPN, who run this league's scoring -- so the rate
// is modelled from the player's own per-minute history. A player with no usable history
// (in practice: a genuine rookie) falls back to the average for their position, and that
// is a materially weaker number than the ten beside it.
//
// It gets marked rather than footnoted because of WHERE the guessing lands. Centres are
// the position group fouls actually move (3.53 PF/36 against 2.81 for a point guard), so
// a positional average for a rookie big is a guess on exactly the axis where guessing
// costs the most. Those are the rows worth a hand override.
function pfHint(row) {
  if (row.pf_source === 'prior') {
    return 'Positional average, not this player\'s own history — no source projects '
      + 'fouls for a player with no minutes. Worth an override for a big.'
  }
  if (row.pf_source === 'override') return 'Your own override.'
  if (row.pf_source === 'bbref_sps') return 'Basketball-Reference SPS projection.'
  if (row.pf_source && row.pf_source.startsWith('logs_')) {
    return `Modelled from ${row.pf_source.slice(5)} per-minute foul rate x projected MPG.`
  }
  return 'No foul rate attached — this row is scoring as a zero-foul player.'
}

// A COLLAPSED WALK-AWAY IS NOT A VALUATION OF ZERO, and rendering it as "0" is the one
// display bug on this screen that can actively cost you a player. The curve is already
// at or below zero at a price of $0, which means the lookahead returned NO SIGNAL --
// phase 5 measured its noise floor at +/-0.017 against a best-case signal of 10x that,
// and only at the very top of the board. Phase 8 then measured the cost of acting on it:
// a seat that reads those zeros as valuations bids nothing on 57% of lots, leaves $56 of
// its $200 unspent and loses by 0.038 win rate at N=200 paired trials.
//
// So the column goes blank instead. A genuinely LOW walk-away -- $3 on a $40 player --
// is real signal and still prints, because that one means "trap for your build".
function walkAway(row) {
  if (row.max_bid == null || row.max_bid <= 0) return '—'
  return Math.round(row.max_bid)
}

function walkAwayHint(row) {
  if (row.max_bid == null) {
    return 'Below replacement: the lookahead is not run, and the price is the $1 floor.'
  }
  if (row.max_bid <= 0) {
    return 'No signal — the curve is already at or below zero at $0. This is NOT '
      + '"worth nothing"; lead with market price for this player.'
  }
  return `Your roster value is $${Math.round(row.max_bid)}. Walk away above it; `
    + 'this is not an opening bid and is not capped by what opponents may pay.'
}

// Phase 12 S6. Three causes of a zero value render identically and mean completely
// different things, so the backend sends the reason and the UI prints it rather than
// leaving the reader to guess which one they are looking at.
//
// `builds_disagree` is the one worth stopping for: a blended value of -0.00004 against a
// cross-build spread of 0.053 does not mean "no signal", it means the builds disagree
// violently and their weighted mean happened to cancel. That is a pick that decides your
// build, displayed as though it were a nobody.
const VALUE_NOTES = {
  already_there: {
    mark: '=',
    hint: 'Already in your projected roster — buying him changes nothing, because the '
      + 'model assumed you get him. Not a judgement on the player.',
  },
  no_lineup_gain: {
    mark: '·',
    hint: 'Does not improve your lineup at any price: he is worse than the weakest '
      + 'body your remaining budget already buys. Price-blind by design — the '
      + 'walk-away curve is what handles price.',
  },
  builds_disagree: {
    mark: '!',
    hint: 'NOT no-signal. The builds disagree sharply about this player and their '
      + 'weighted mean cancels to ~0. Check the build chips before passing.',
  },
}

function clearingPrice(row) {
  if (row.expected_clearing_price == null) return '—'
  return Math.round(row.expected_clearing_price)
}

function expectedSurplus(row) {
  if (row.expected_surplus == null) return '—'
  const rounded = Math.round(row.expected_surplus)
  return rounded > 0 ? `+${rounded}` : rounded
}

// Every sortable column, as (key -> how to read a value off a row). Kept in one table
// so the header and the comparator cannot drift apart, and so a column that is not in
// here simply is not sortable rather than silently sorting by undefined.
const SORT_KEYS = {
  rank: (r) => r.rank,
  name: (r) => r.name,
  team: (r) => r.team || '',
  positions: (r) => r.positions.join('/'),
  gp: (r) => r.gp,
  fg_pct: (r) => r.stats.fg_pct,
  ft_pct: (r) => r.stats.ft_pct,
  market_price: (r) => r.market_price,
  max_bid: (r) => r.max_bid,
  expected_clearing_price: (r) => r.expected_clearing_price,
  expected_surplus: (r) => r.expected_surplus,
  fit_delta: (r) => r.fit_delta,
  strategy_sensitivity: (r) => r.strategy_sensitivity,
  ...Object.fromEntries(COUNTING.map(([key]) => [key, (r) => r.stats[key]])),
}

// A NULL IS NOT A ZERO and must not sort like one. A blank walk-away means the curve
// returned no signal, and letting those rows pile up at the bottom of an ascending sort
// as though they were $0 players is the same display bug the blank itself exists to
// avoid. Missing values sort last in BOTH directions, so the column always opens with
// the rows that have something to say.
function compareBy(key, direction) {
  const read = SORT_KEYS[key]
  return (a, b) => {
    const x = read(a)
    const y = read(b)
    const xMissing = x == null || Number.isNaN(x)
    const yMissing = y == null || Number.isNaN(y)
    if (xMissing || yMissing) return xMissing && yMissing ? 0 : xMissing ? 1 : -1
    if (typeof x === 'string' || typeof y === 'string') {
      return direction * String(x).localeCompare(String(y))
    }
    return direction * (x - y)
  }
}

export default function Board({ rows, onStage, stagedId }) {
  // THE WHOLE POOL, WITH THE BELOW-REPLACEMENT ROWS MARKED rather than hidden.
  //
  // Section 9.5 defaulted to the rosterable tier on the grounds that 428 rows is a wall
  // of players nobody will draft. True on draft night, and wrong in two ways the rest of
  // the time: a hidden row is indistinguishable from a row that does not exist -- you
  // cannot tell "he is below replacement" from "he is not in my projections at all" --
  // and the rank column then skips numbers, because rank is over the whole pool while
  // the filter is per position, so the missing ranks are almost all centres.
  //
  // Marking beats hiding for both. The filter is still one click away for the auction.
  const [rosterableOnly, setRosterableOnly] = useState(false)
  const [positions, setPositions] = useState([])
  const [query, setQuery] = useState('')

  // `null` is the board's own order -- by price, the order the backend sends. Clicking
  // a header sorts descending first, because on every column here the interesting end
  // is the big end; clicking again flips it, and a third click returns to board order.
  const [sort, setSort] = useState(null)

  const visible = useMemo(() => {
    const filtered = rows.filter((row) => {
      if (rosterableOnly && row.vor <= 0) return false
      if (positions.length && !row.positions.some((p) => positions.includes(p))) return false
      if (query.trim() && !matches(row.name, query)) return false
      return true
    })
    if (!sort) return filtered
    return [...filtered].sort(compareBy(sort.key, sort.direction))
  }, [rows, rosterableOnly, positions, query, sort])

  function toggleSort(key) {
    setSort((current) => {
      if (!current || current.key !== key) return { key, direction: -1 }
      if (current.direction === -1) return { key, direction: 1 }
      return null
    })
  }

  // One header renderer, so every column gets the same affordance and the same arrow.
  function SortHeader({ sortKey, label, className = 'num statcol', title }) {
    const active = sort && sort.key === sortKey
    return (
      <th
        className={`${className} sortable ${active ? 'sorted' : ''}`}
        onClick={() => toggleSort(sortKey)}
        title={title ? `${title} — click to sort` : 'Click to sort'}
        aria-sort={active ? (sort.direction === -1 ? 'descending' : 'ascending') : 'none'}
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
        <span className="count">
          {visible.length} shown
          {!rosterableOnly && (
            <span className="dim"> · {visible.filter((r) => r.vor <= 0).length} below
              replacement</span>
          )}
        </span>
      </div>

      <div className="board-scroll">
        <table>
          <thead>
            <tr>
              <SortHeader sortKey="rank" label="#" className="num" title="Board rank" />
              <SortHeader sortKey="name" label="Player" className="" title="Name" />
              <SortHeader sortKey="positions" label="Pos" className="" title="Position" />
              <SortHeader sortKey="gp" label="GP" />
              <SortHeader sortKey="fg_pct" label="FG%" />
              <SortHeader sortKey="ft_pct" label="FT%" />
              {COUNTING.map(([key, label]) => (
                <SortHeader
                  key={key}
                  sortKey={key}
                  label={label}
                  title={LOWER_IS_BETTER.has(key) ? `${label} — lower is better` : label}
                />
              ))}
              <SortHeader sortKey="market_price" label="$" className="num" title="Market price" />
              <SortHeader
                sortKey="max_bid"
                label="Walk‑away"
                className="num"
                title="Walk-away price, not a bidding policy"
              />
              <SortHeader
                sortKey="expected_clearing_price"
                label="Clear"
                className="num"
                title="Estimated price needed to beat the strongest modelled opponent"
              />
              <SortHeader
                sortKey="expected_surplus"
                label="Surplus"
                className="num"
                title="Walk-away minus expected clearing price"
              />
              <SortHeader
                sortKey="fit_delta"
                label="Fit"
                className="num"
                title="Live value minus neutral-state baseline value"
              />
              <SortHeader
                sortKey="strategy_sensitivity"
                label="Spread"
                className="num spreadhead"
                title="How much the punt builds disagree about this player: the
weight-weighted SD of their per-build marginals. A caveat on the value, never priced into it."
              />
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => {
              // `blocked_by` is the backend's answer, not a rule re-implemented here:
              // the positions this player would push past your league maximum. The row
              // stops being clickable because `validate_purchase` would refuse the
              // purchase anyway, and a click that silently fails is worse than one that
              // cannot happen.
              const blocked = row.blocked_by && row.blocked_by.length > 0
              // Below replacement: draftable, but worth the $1 floor by construction,
              // and the reason no walk-away is computed for the row.
              const below = row.vor <= 0
              const blockedHint = blocked
                ? `Your roster is already at the league maximum at ${row.blocked_by.join(', ')}`
                  + ` and this player is eligible there. Drafting him would leave a roster`
                  + ` the league does not allow, so the pick is refused.`
                : undefined
              return (
              <tr
                key={row.person_id}
                // Clicking a row stages that player into the entry slot (section 9.5).
                onClick={() => (blocked ? undefined : onStage(row))}
                title={blockedHint}
                aria-disabled={blocked || undefined}
                className={[
                  row.bargain ? 'bargain' : '',
                  row.person_id === stagedId ? 'staged-row' : '',
                  blocked ? 'blocked-row' : '',
                  below ? 'below-replacement' : '',
                ].join(' ')}
              >
                <td
                  className="num dim"
                  title={below
                    ? `Rank ${row.rank} of the whole pool, and BELOW REPLACEMENT at `
                      + `${row.replacement_position}: a freely available player at that `
                      + `position is worth as much, so he prices at the $1 floor and no `
                      + `walk-away curve is run for him. Replacement is per position, `
                      + `which is why these are mostly centres.`
                    : `Rank ${row.rank} of the whole pool, by baseline value`}
                >
                  {row.rank}
                </td>
                <td className="name">
                  {row.star && <span className="star" title="Fits your build">★</span>}
                  {/* The name truncates and everything beside it does not. Without
                      this the longest name in the pool sets the column width, and
                      adding the team tag pushed the table 29px wider than its
                      container -- a horizontal scrollbar on a 13-inch laptop, which
                      this board has already been bitten by once. */}
                  <span className="player-name" title={row.name}>{row.name}</span>
                  {/* Real NBA team, which is how a room actually refers to players
                      mid-auction ("the Denver centre") and the fastest way to catch a
                      name collision between two players who share a surname. */}
                  {row.team && <span className="nba-team">{row.team}</span>}
                  {blocked && (
                    <span className="blocked-mark" title={blockedHint}>
                      {row.blocked_by.join('/')} full
                    </span>
                  )}
                  {row.strategies.length > 0 && (
                    <span className="chips" title="Builds that value this player above Balanced">
                      {row.strategies.slice(0, 1).map((s) => (
                        <span key={s} className="mini">{s.replace('Punt ', '')}</span>
                      ))}
                    </span>
                  )}
                </td>
                <td className="dim">{row.positions.join('/')}</td>
                <td className="num statcol dim">{row.gp}</td>
                <td className="num statcol">{row.stats.fg_pct.toFixed(3).slice(1)}</td>
                <td className="num statcol">{row.stats.ft_pct.toFixed(3).slice(1)}</td>
                {COUNTING.map(([key]) => (
                  <td
                    key={key}
                    className={`num statcol ${key === 'pf' && row.pf_source === 'prior' ? 'guessed' : ''}`}
                    title={key === 'pf' ? pfHint(row) : undefined}
                  >
                    {row.stats[key].toFixed(1)}
                    {key === 'pf' && row.pf_source === 'prior' && <span className="guess-mark">?</span>}
                  </td>
                ))}
                <td className="num money">{Math.round(row.market_price)}</td>
                <td
                  className="num walkaway"
                  title={walkAwayHint(row)}
                >
                  {walkAway(row)}
                </td>
                <td
                  className="num clearing"
                  title="Expected clearing price: strongest modelled opponent bid plus one auction increment."
                >
                  {clearingPrice(row)}
                </td>
                <td
                  className={`num surplus ${row.expected_surplus > 0 ? 'pos' : row.expected_surplus < 0 ? 'neg' : 'dim'}`}
                  title={row.expected_surplus == null
                    ? 'No surplus signal because the walk-away curve returned no signal.'
                    : 'Expected surplus: your walk-away price minus expected clearing price.'}
                >
                  {expectedSurplus(row)}
                </td>
                <td className={`num ${row.fit_delta > 0 ? 'pos' : row.fit_delta < 0 ? 'neg' : 'dim'}`}>
                  {row.fit_delta === 0 ? '0' : row.fit_delta.toFixed(3)}
                </td>
                <td
                  className={`num spread ${row.value_note === 'builds_disagree' ? 'disagree' : 'dim'}`}
                  title={row.value_note
                    ? VALUE_NOTES[row.value_note].hint
                    : 'The builds broadly agree about this player.'}
                >
                  {/* Leading zero dropped, as the FG%/FT% columns already do: the
                      value is a spread in win-units and never reaches 1, and the three
                      digits are what fits a 13-inch laptop without a horizontal scroll
                      on draft night. */}
                  {row.strategy_sensitivity != null
                    ? row.strategy_sensitivity.toFixed(3).replace(/^0/, '')
                    : '—'}
                  {row.value_note && (
                    <span className="note-mark">{VALUE_NOTES[row.value_note].mark}</span>
                  )}
                </td>
              </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </section>
  )
}
