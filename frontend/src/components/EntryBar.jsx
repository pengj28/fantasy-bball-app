import { useEffect, useMemo, useRef, useState } from 'react'
import { matches, rank } from '../fold'

// Live entry. Section 9.5 calls this load-bearing rather than polish, and the reason
// is simple: if you fall behind the room, every number on the screen is stale and the
// tool is worse than useless. So the whole flow is keyboard-first.
//
//   type 2+ chars -> arrow keys -> Enter stages the player -> type price -> Enter buys
//
// A player staged by clicking a board row lands in exactly the same slot, which kills
// the see-them-on-the-board then retype-their-name loop.

const MIN_QUERY = 2
const MAX_SUGGESTIONS = 8

export default function EntryBar({
  board, teams, staged, onStage, onPurchase, onPreview, error, busy, locked,
}) {
  const [query, setQuery] = useState('')
  const [team, setTeam] = useState(teams[0] || 'Me')
  const [price, setPrice] = useState('')
  const [highlight, setHighlight] = useState(0)
  const searchRef = useRef(null)
  const priceRef = useRef(null)

  const suggestions = useMemo(() => {
    if (query.trim().length < MIN_QUERY) return []
    return board
      .filter((row) => matches(row.name, query))
      .sort((a, b) => rank(a.name, query) - rank(b.name, query) || a.rank - b.rank)
      .slice(0, MAX_SUGGESTIONS)
  }, [board, query])

  // A row clicked on the board stages the player here and moves the cursor to the
  // price, which is the only field left to fill.
  useEffect(() => {
    if (staged) {
      setQuery('')
      setHighlight(0)
      priceRef.current?.focus()
    }
  }, [staged])

  // "/" refocuses search from anywhere, so the next nomination never costs a
  // mouse-reach. Ignored while typing, or it would be uninsertable in a text field.
  useEffect(() => {
    const onKey = (event) => {
      const typing = ['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName)
      if (event.key === '/' && !typing) {
        event.preventDefault()
        searchRef.current?.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  function onSearchKey(event) {
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      setHighlight((h) => Math.min(h + 1, suggestions.length - 1))
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      setHighlight((h) => Math.max(h - 1, 0))
    } else if (event.key === 'Enter' && suggestions[highlight]) {
      event.preventDefault()
      onStage(suggestions[highlight])
    } else if (event.key === 'Escape') {
      setQuery('')
    }
  }

  function submit(event) {
    event.preventDefault()
    const amount = parseInt(price, 10)
    if (!staged || !Number.isFinite(amount)) return
    onPurchase(staged.person_id, team, amount).then((ok) => {
      if (ok) {
        setPrice('')
        setQuery('')
        searchRef.current?.focus()
      }
    })
  }

  const amount = parseInt(price, 10)
  const canPreview = staged && Number.isFinite(amount) && amount > 0

  // THE DRAFT IS CONCLUDED, so this whole bar closes. The backend refuses the purchase
  // anyway -- `validate_purchase` checks the latch first -- so this is not the rule, it
  // is the rule made visible. Leaving the inputs live and letting the POST come back
  // with a sentence would be a worse way to say the same thing, and the reason the latch
  // exists is precisely to stop a stray keystroke recording a phantom pick.
  if (locked) {
    return (
      <div className="entry locked-entry">
        <strong>Draft concluded.</strong>
        <span className="dim">
          No new purchases. Corrections, trades and IR moves all still work — use the
          Rosters tab. Reopen it from the header if a pick genuinely needs adding.
        </span>
        {error && <div className="error">{error}</div>}
      </div>
    )
  }

  return (
    <form className="entry" onSubmit={submit}>
      <div className="entry-row">
        <div className="typeahead">
          <input
            ref={searchRef}
            className="search"
            value={query}
            placeholder="Player  ( / to focus )"
            autoFocus
            onChange={(e) => { setQuery(e.target.value); setHighlight(0) }}
            onKeyDown={onSearchKey}
          />
          {suggestions.length > 0 && (
            <ul className="suggestions">
              {suggestions.map((row, i) => (
                <li
                  key={row.person_id}
                  className={i === highlight ? 'active' : ''}
                  onMouseDown={(e) => { e.preventDefault(); onStage(row) }}
                  onMouseEnter={() => setHighlight(i)}
                >
                  <span className="sug-name">{row.name}</span>
                  <span className="sug-meta">
                    {row.positions.join('/')} · ${Math.round(row.market_price)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <select value={team} onChange={(e) => setTeam(e.target.value)}>
          {teams.map((name) => <option key={name} value={name}>{name}</option>)}
        </select>

        <input
          ref={priceRef}
          className="price"
          type="number"
          min="0"
          value={price}
          placeholder="$"
          onChange={(e) => setPrice(e.target.value)}
        />

        <button type="submit" disabled={!staged || !price || busy}>
          Record
        </button>
        <button
          type="button"
          className="ghost"
          disabled={!canPreview || busy}
          onClick={() => onPreview(staged.person_id, team, amount)}
        >
          What-if
        </button>
      </div>

      {staged && (
        <div className="staged">
          <strong>{staged.name}</strong>
          <span>{staged.positions.join('/')}</span>
          <span>market ${Math.round(staged.market_price)}</span>
          {staged.max_bid != null && (
            <span className="walkaway">
              walk-away ${Math.round(staged.max_bid)}
            </span>
          )}
          {staged.expected_clearing_price != null && (
            <span>clear ${Math.round(staged.expected_clearing_price)}</span>
          )}
          {staged.expected_surplus != null && (
            <span>
              surplus {staged.expected_surplus >= 0 ? '+' : ''}
              ${Math.round(staged.expected_surplus)}
            </span>
          )}
          <button type="button" className="link" onClick={() => onStage(null)}>
            clear
          </button>
        </div>
      )}

      {error && <div className="error">{error}</div>}
    </form>
  )
}
