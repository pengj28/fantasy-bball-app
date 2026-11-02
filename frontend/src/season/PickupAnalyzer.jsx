import { useEffect, useRef, useState } from 'react'
import * as api from './api'
import { signedStat, stat, tone } from './format'
import ImpactTable from './Impact'
import { LeagueBoardView } from './LeagueBoard'
import { InjuryTag, useInjuryText } from '../shared/injuries'

// The Waiver Pickup Analyzer: what signing one free agent does to the WHOLE league,
// before you press Sign. The Trade Analyzer's question for the other in-season move.
//
// A FULL ROSTER HAS TO DROP SOMEBODY, and that choice is the analysis -- "sign him for
// whom?" -- so the picker appears exactly when the roster is full and nothing is scored
// until it is made. With an open active slot there is nothing to choose: he fills the
// slot, replacing the stand-in the projection had assumed for it.
//
// SCORED AS IT WILL BE RECORDED. The backend builds the same state the write produces --
// a $0 signing into the open slot, or the dropped player's slot now holding the free
// agent (money does not move, as in a trade) -- so "Record" can never do something other
// than what is on screen. Recording goes through App's `run` like every write: an open
// slot is the ordinary $0 purchase (⌘Z undoes it), a drop is one roster edit, which ⌘Z
// cannot undo, so the dropped player is remembered and "reverse it" puts him back. That
// notice is handed UP to the Waivers tab (`onRecorded`): once he is signed he is off the
// wire, this panel closes, and a notice living in here would vanish with it.

function swing(row) {
  return signedStat(row.category, row.swing)
}

export default function PickupAnalyzer({
  team, roster, openSlots, player, locked, busy: appBusy, onSign, onSwap, onRecorded,
  onClose, defaultDrop = null,
}) {
  const active = roster.filter((p) => !p.ir)
  const injuryText = useInjuryText()
  const needsDrop = openSlots <= 0
  // Opened from the waiver table, the drop starts as the one that table's numbers were
  // measured against -- otherwise the analysis would answer a different question from
  // the row the button sits on.
  const preset = () => {
    const entry = active.find((p) => p.person_id === defaultDrop)
    return entry ? String(entry.event_id) : ''
  }
  const [drop, setDrop] = useState(preset)        // event_id of the player to drop
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [scoring, setScoring] = useState(false)
  const [showBoard, setShowBoard] = useState(false)
  const [armed, setArmed] = useState(false)
  // Set while recording. The write changes the roster, which would re-run the scoring
  // effect for a pickup that has just happened -- and is now, correctly, refused.
  const recording = useRef(false)

  const dropped = active.find((p) => String(p.event_id) === String(drop))

  // A new free agent or team starts a fresh analysis: a drop chosen for the last one
  // belongs to that question, not this one.
  useEffect(() => { setDrop(preset()) }, [player.person_id, team, defaultDrop])

  // Score as soon as the move is fully specified. Keyed on the roster too, so a write
  // anywhere in the app (an IR move on another tab, a recorded pickup) re-scores rather
  // than leaving a stale answer next to a live Record button.
  useEffect(() => {
    if (recording.current) return undefined
    setResult(null)
    setArmed(false)
    if (needsDrop && !dropped) return undefined
    let live = true
    setScoring(true)
    api.analysePickup({
      team, add: player.person_id, drop: dropped ? dropped.person_id : null,
    })
      .then((next) => { if (live) { setResult(next); setError('') } })
      .catch((e) => { if (live) setError(e.message) })
      .finally(() => { if (live) setScoring(false) })
    return () => { live = false }
  }, [team, player.person_id, dropped?.person_id, needsDrop, roster])

  async function record() {
    if (!armed) { setArmed(true); return }
    setArmed(false)
    recording.current = true
    const ok = dropped
      ? await onSwap({ event_id: dropped.event_id, person_id: player.person_id })
      : await onSign(player.person_id)
    if (!ok) { recording.current = false; return }      // refusal is in App's banner
    onRecorded(dropped
      ? {
        text: `${team} signed ${player.name} and dropped ${dropped.name}.`,
        restore: { event_id: dropped.event_id, person_id: dropped.person_id },
      }
      : { text: `${team} signed ${player.name} into an open spot.` })
  }

  return (
    <>
      <section className="panel pickup">
        <div className="waivers-head">
          <h2>Pickup analyzer</h2>
          <span className="dim">
            <strong>{team}</strong> signs <strong>{player.name}</strong>
            <InjuryTag pid={player.person_id} />{' '}
            <span className="pos">{player.positions.join('/')}</span>
            {player.team && <span className="nba-team">{player.team}</span>}
          </span>
          <button className="link" onClick={onClose}>close</button>
        </div>

        <div className="trade-actions pickup-actions">
          {needsDrop ? (
            <label className="pickup-drop">
              Roster is full — drop{' '}
              <select value={drop} onChange={(e) => setDrop(e.target.value)}>
                <option value="">choose a player…</option>
                {active.map((p) => (
                  <option key={p.event_id} value={p.event_id}>
                    {p.name}{injuryText(p.person_id)} ({p.positions.join('/')}, ${p.price})
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <span>
              Fills {openSlots === 1 ? 'the open active spot' : 'one of the open active spots'}
              {result?.moves.replaces_standins.length > 0 && (
                <> — replacing the projection’s stand-in{' '}
                <strong>{result.moves.replaces_standins.join(', ')}</strong></>
              )}
              .
            </span>
          )}
          {result && locked && (
            <button
              className={`record-trade ${armed ? 'armed' : ''}`}
              disabled={appBusy}
              onClick={record}
              onBlur={() => setArmed(false)}
            >
              {armed ? 'Confirm — record it' : 'Record this pickup'}
            </button>
          )}
          <span className="dim">
            {scoring
              ? 'Scoring every team…'
              : needsDrop && !dropped
                ? 'Choose who goes; nothing is scored until you do.'
                : !locked
                  ? 'Conclude the draft to record pickups.'
                  : dropped
                    ? 'Recording swaps him into the dropped player’s slot. Money stays put.'
                    : 'Recording is a $0 signing, the same as Sign.'}
          </span>
        </div>

        {error && <div className="error">{error}</div>}

        {result && (
          <>
            <table className="standings-table stat-swing">
              <thead>
                <tr>
                  <th>Per game</th>
                  {result.stat_swing.map((s) => (
                    <th key={s.category} className="num">{s.label}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td className="name">
                    + {result.moves.add.name}
                    <InjuryTag pid={result.moves.add.person_id} />
                  </td>
                  {result.stat_swing.map((s) => (
                    <td key={s.category} className="num">{stat(s.category, s.add)}</td>
                  ))}
                </tr>
                {result.moves.drop && (
                  <>
                    <tr>
                      <td className="name">
                        − {result.moves.drop.name}
                        <InjuryTag pid={result.moves.drop.person_id} />
                      </td>
                      {result.stat_swing.map((s) => (
                        <td key={s.category} className="num dim">{stat(s.category, s.drop)}</td>
                      ))}
                    </tr>
                    <tr className="swing-row">
                      <td className="name">Swing</td>
                      {result.stat_swing.map((s) => (
                        <td
                          key={s.category}
                          className={`num ${tone(s.lower_is_better ? -s.swing : s.swing)}`}
                        >
                          {swing(s)}
                        </td>
                      ))}
                    </tr>
                  </>
                )}
              </tbody>
            </table>

            <ImpactTable after={result.after} deltas={result.deltas} what="pickup" />

            <button className="link" onClick={() => setShowBoard((on) => !on)}>
              {showBoard ? 'hide' : 'show'} the league board after this pickup
            </button>
          </>
        )}
      </section>

      {result && showBoard && <LeagueBoardView payload={result.after} />}
    </>
  )
}
