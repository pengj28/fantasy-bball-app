import { useState } from 'react'

// THE WHOLE LEAGUE, EDITABLE. Section 9.5 keeps the draft screen to one roster on
// purpose -- yours -- because mid-auction you cannot afford to go looking. This page is
// the other job: the room's bookkeeping. Somebody misheard a price, two teams both think
// they won a lot, a name needs fixing. All sixteen rosters at once, every pick editable,
// and no hunting through a history list to find the one that is wrong.
//
// It updates live for free. Every mutation returns the whole snapshot and the app has
// one setState, so this page is never a stale copy of anything -- it re-renders from the
// same object the draft screen does.
//
// EDITS ARE ALREADY SAFE, which is why this page can be this blunt. `Draft.edit` replays
// the WHOLE log and re-checks the resulting state, so raising a price three picks back
// cannot leave a team over budget; the backend refuses it and the sentence lands on
// screen. This component does not re-implement a single rule.

function Money({ value }) {
  return <span className="money">${value}</span>
}

export default function Rosters({ snap, busy, onEdit, onDelete, onRename, onUndo }) {
  const { teams, league, draft } = snap
  const [editing, setEditing] = useState(null)      // event_id being price-edited
  const [price, setPrice] = useState('')
  const [renaming, setRenaming] = useState(null)    // team name being renamed
  const [name, setName] = useState('')

  function startEdit(pick) {
    setEditing(pick.event_id)
    setPrice(String(pick.price))
  }

  function commitEdit(event) {
    event.preventDefault()
    const parsed = parseInt(price, 10)
    if (Number.isFinite(parsed)) onEdit({ event_id: editing, price: parsed })
    setEditing(null)
  }

  function startRename(team) {
    setRenaming(team.name)
    setName(team.name)
  }

  function commitRename(event) {
    event.preventDefault()
    const trimmed = name.trim()
    // A no-op rename still round-trips through the backend without this guard, which
    // rewrites the log for nothing.
    if (trimmed && trimmed !== renaming) onRename(renaming, trimmed)
    setRenaming(null)
  }

  const total = league.teams * league.roster_spots

  return (
    <section className="rosters">
      <div className="rosters-head">
        <h2>Every roster</h2>
        <span className="dim">
          {draft.picks_made} of {total} picks recorded · click a name to rename, a price
          to correct it, or move a pick to the team that actually won it
        </span>
        <button className="ghost" disabled={busy || !draft.picks_made} onClick={onUndo}>
          Undo last pick
        </button>
      </div>

      <div className="roster-grid">
        {teams.map((team) => (
          <div key={team.name} className={`roster-card ${team.is_me ? 'mine' : ''}`}>
            <header>
              {renaming === team.name ? (
                <form className="rename" onSubmit={commitRename}>
                  <input
                    value={name}
                    autoFocus
                    maxLength={40}
                    onChange={(e) => setName(e.target.value)}
                    onBlur={commitRename}
                    onKeyDown={(e) => { if (e.key === 'Escape') setRenaming(null) }}
                  />
                </form>
              ) : (
                <button
                  className="team-name"
                  title="Rename this team — its picks move with the name"
                  onClick={() => startRename(team)}
                >
                  {team.name}
                  {team.is_me && <span className="mine-tag">you</span>}
                </button>
              )}
              <span className="roster-money">
                <Money value={team.spent} /> spent · <Money value={team.budget_remaining} /> left
              </span>
            </header>

            <div className="roster-meta">
              <span>{team.filled}/{league.roster_spots} filled</span>
              <span>max bid <Money value={team.max_bid} /></span>
              {team.uncovered_positions.length > 0 && (
                <span className="gap" title="Position minimums are advice, not a refusal">
                  needs {team.uncovered_positions.join(', ')}
                </span>
              )}
              {team.over_center_cap && (
                <span className="gap warn">over the C cap ({team.centers})</span>
              )}
            </div>

            <ul className="roster-picks">
              {[...team.roster].sort((a, b) => b.price - a.price).map((pick) => (
                <li key={pick.event_id}>
                  {editing === pick.event_id ? (
                    <form className="edit-row" onSubmit={commitEdit}>
                      <span className="grow">{pick.name}</span>
                      <input
                        type="number"
                        value={price}
                        autoFocus
                        onChange={(e) => setPrice(e.target.value)}
                        onBlur={() => setEditing(null)}
                      />
                      <button type="submit">ok</button>
                    </form>
                  ) : (
                    <>
                      <span className="grow">{pick.name}</span>
                      <span className="dim pos">{pick.positions.join('/')}</span>
                      <button
                        className="price-button"
                        disabled={busy}
                        title="Correct the price"
                        onClick={() => startEdit(pick)}
                      >
                        ${pick.price}
                      </button>
                      {/* Moving a pick is the same `edit` the price uses, with `team`
                          instead of `price` -- the backend re-checks both rosters'
                          budgets on the replay, so an unaffordable move is refused. */}
                      <select
                        className="move"
                        value={team.name}
                        disabled={busy}
                        title="Move this pick to another team"
                        onChange={(e) => onEdit({
                          event_id: pick.event_id, team: e.target.value,
                        })}
                      >
                        {league.team_names.map((n) => (
                          <option key={n} value={n}>{n}</option>
                        ))}
                      </select>
                      <button
                        className="link"
                        disabled={busy}
                        title="Remove this pick"
                        onClick={() => onDelete(pick.event_id)}
                      >
                        ×
                      </button>
                    </>
                  )}
                </li>
              ))}
              {team.roster.length === 0 && <li className="dim">No picks yet</li>}
            </ul>
          </div>
        ))}
      </div>
    </section>
  )
}
