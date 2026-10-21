import { useEffect, useRef, useState } from 'react'
import {
  SETTING_KEYS, settingsChanges, settingsFormValues, settingsSignature,
} from './settingsForm.js'

// League settings. Every field here is read at call time on the backend, so an edit
// invalidates the static board, the replacement levels and the neutral Model-B pass
// without anyone having to remember to bust a cache -- and the whole screen re-derives
// from the snapshot the save returns.
//
// The diffing lives in `./settingsForm.js` rather than here, because it is the part that had
// a bug worth a regression test and JSX cannot be imported by `node --test`.

const LABELS = {
  teams: 'Teams',
  budget: 'Budget per team',
  roster_spots: 'Roster spots',
  contributors: 'Contributing players',
  min_bid: 'Minimum bid',
}

export default function Settings({ league, onSave, onClose, busy, error, season = false }) {
  const [values, setValues] = useState(() => settingsFormValues(league))
  const [myTeam, setMyTeam] = useState(league.my_team)

  // WHAT THE FORM WAS POPULATED FROM, and what `save` diffs against -- deliberately not
  // the live `league` prop. See `./settingsForm.js` for the bug that distinction guards and
  // MODEL_BRIEF section 20.24 for how it was found.
  const baseline = useRef(league)
  const settingsKey = settingsSignature(league)

  // Resync when a setting genuinely changes underneath us, keyed on VALUES rather than on
  // `league`'s identity -- it is a fresh object on every snapshot poll.
  useEffect(() => {
    setValues(settingsFormValues(league))
    setMyTeam(league.my_team)
    baseline.current = league
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsKey])

  function save(event) {
    event.preventDefault()
    onSave(settingsChanges(baseline.current, values, myTeam))
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={save}>
        <h2>League settings</h2>
        {SETTING_KEYS.map((key) => (
          <label key={key}>
            <span>{LABELS[key]}</span>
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
          {season
            ? 'These are this league\'s settings, separate from the draft helper\'s. '
              + 'Changing the shape re-derives every projection and win probability.'
            : 'Changing the league shape re-derives replacement level, so every price on '
              + 'the board moves. Safe before the draft; think twice during one.'}
        </p>
        <div className="modal-actions">
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
          <button type="submit" disabled={busy}>Save</button>
        </div>
      </form>
    </div>
  )
}
