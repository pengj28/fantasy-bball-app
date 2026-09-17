import { useState } from 'react'

// League settings. Every field here is read at call time on the backend, so an edit
// invalidates the static board, the replacement levels and the neutral Model-B pass
// without anyone having to remember to bust a cache -- and the whole screen re-derives
// from the snapshot the save returns.

const FIELDS = [
  ['teams', 'Teams'],
  ['budget', 'Budget per team'],
  ['roster_spots', 'Roster spots'],
  ['contributors', 'Contributing players'],
  ['min_bid', 'Minimum bid'],
]

export default function Settings({ league, onSave, onClose, busy, error }) {
  const [values, setValues] = useState(() =>
    Object.fromEntries(FIELDS.map(([key]) => [key, String(league[key])])))
  const [myTeam, setMyTeam] = useState(league.my_team)

  function save(event) {
    event.preventDefault()
    const changes = { my_team: myTeam }
    FIELDS.forEach(([key]) => {
      const parsed = parseInt(values[key], 10)
      if (Number.isFinite(parsed) && parsed !== league[key]) changes[key] = parsed
    })
    onSave(changes)
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={save}>
        <h2>League settings</h2>
        {FIELDS.map(([key, label]) => (
          <label key={key}>
            <span>{label}</span>
            <input
              type="number"
              value={values[key]}
              onChange={(e) => setValues({ ...values, [key]: e.target.value })}
            />
          </label>
        ))}
        <label>
          <span>My team</span>
          <select value={myTeam} onChange={(e) => setMyTeam(e.target.value)}>
            {league.team_names.map((name) => (
              <option key={name} value={name}>{name}</option>
            ))}
          </select>
        </label>

        {error && <div className="error">{error}</div>}
        <p className="note">
          Changing the league shape re-derives replacement level, so every price on the
          board moves. Safe before the draft; think twice during one.
        </p>
        <div className="modal-actions">
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
          <button type="submit" disabled={busy}>Save</button>
        </div>
      </form>
    </div>
  )
}
