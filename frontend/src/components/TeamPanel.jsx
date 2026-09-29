import { useState } from 'react'

// My roster strip and the recent-picks list.
//
// The recent-picks list carries edit and delete because the backend supports edit-any
// and without a UI for it a mis-typed price three picks back costs you the three good
// entries after it -- mid-auction, while the room keeps bidding.

export default function TeamPanel({ me, history, onEdit, onDelete, busy }) {
  const [editing, setEditing] = useState(null)
  const [draftPrice, setDraftPrice] = useState('')

  function startEdit(pick) {
    setEditing(pick.event_id)
    setDraftPrice(String(pick.price))
  }

  function commitEdit(event) {
    event.preventDefault()
    const price = parseInt(draftPrice, 10)
    if (Number.isFinite(price)) onEdit({ event_id: editing, price })
    setEditing(null)
  }

  const recent = [...history].reverse().slice(0, 12)

  return (
    <>
      <section className="panel">
        <h2>My roster</h2>
        <div className="roster-stats">
          <div><span className="big">${me.budget_remaining}</span><label>left</label></div>
          <div><span className="big">{me.unfilled}</span><label>slots</label></div>
          <div><span className="big">${me.max_bid}</span><label>max bid</label></div>
        </div>

        {me.uncovered_positions.length > 0 && (
          <div className="gaps">
            Uncovered: {me.uncovered_positions.join(', ')}
          </div>
        )}
        {/* The "over the centre cap" line that used to sit here is gone with the cap
            itself -- there is no maximum left to be over. */}
        {me.ir_used > 0 && (
          <div className="gaps">
            {me.ir_used} on IR — not counted in any matchup number
          </div>
        )}

        {/* IR'd players stay in the list, struck through. Hiding them would make a roster
            look short for no visible reason; the strike says why. Toggling IR is the
            Rosters tab's job, not this strip's -- mid-auction you do not want another
            clickable thing next to the price. */}
        <ul className="roster">
          {me.roster.map((player) => (
            <li key={player.event_id} className={player.ir ? 'on-ir' : ''}>
              <span>{player.name}</span>
              <span className="dim">{player.positions.join('/')}</span>
              <span className="money">${player.price}</span>
            </li>
          ))}
          {me.roster.length === 0 && <li className="dim">No picks yet</li>}
        </ul>
      </section>

      <section className="panel">
        <h2>Recent picks</h2>
        <ul className="history">
          {recent.map((pick) => (
            <li key={pick.event_id}>
              {editing === pick.event_id ? (
                <form className="edit-row" onSubmit={commitEdit}>
                  <span className="grow">{pick.name}</span>
                  <input
                    type="number"
                    value={draftPrice}
                    autoFocus
                    onChange={(e) => setDraftPrice(e.target.value)}
                    onBlur={() => setEditing(null)}
                  />
                  <button type="submit">ok</button>
                </form>
              ) : (
                <>
                  <span className="grow">{pick.name}</span>
                  <span className="dim">{pick.team}</span>
                  <span className="money">${pick.price}</span>
                  <button className="link" disabled={busy} onClick={() => startEdit(pick)}>
                    edit
                  </button>
                  <button className="link" disabled={busy} onClick={() => onDelete(pick.event_id)}>
                    ×
                  </button>
                </>
              )}
            </li>
          ))}
          {recent.length === 0 && <li className="dim">Nothing recorded yet</li>}
        </ul>
      </section>
    </>
  )
}
