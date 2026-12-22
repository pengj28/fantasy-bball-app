import { useEffect, useState } from 'react'
import * as api from './api'
import { Bracket, Standings } from './Playoffs'

// The Standings/bracket tab: ESPN's real standings, then the playoff bracket they project.
//
// TWO FETCHES, TWO ERRORS. The standings are ESPN's (`/api/standings`); every bracket
// probability is a League Board cell (`/api/matchups`). They fail for different reasons --
// ESPN down, or no projections page -- so each says its own sentence, and the standings
// still show when the board cannot be scored.
//
// The board is refetched on the ledger version (a roster write changes every number in
// it) and on the view switch; the standings only once per visit, since ESPN moves them
// nightly. Picks live here, so flipping the switch rescores them instead of clearing them.
export default function StandingsTab({ version }) {
  const [standings, setStandings] = useState(null)
  const [standingsError, setStandingsError] = useState('')
  const [board, setBoard] = useState(null)
  const [boardError, setBoardError] = useState('')
  const [fullStrength, setFullStrength] = useState(false)
  const [picks, setPicks] = useState({})

  useEffect(() => {
    let live = true
    api.getStandings()
      .then((next) => { if (live) { setStandings(next); setStandingsError('') } })
      .catch((e) => { if (live) setStandingsError(e.message) })
    return () => { live = false }
  }, [])

  useEffect(() => {
    let live = true
    setBoard(null)
    api.getMatchups(fullStrength)
      .then((next) => { if (live) { setBoard(next); setBoardError('') } })
      .catch((e) => { if (live) setBoardError(e.message) })
    return () => { live = false }
  }, [version, fullStrength])

  if (standingsError || !standings || !standings.configured) {
    return (
      <div className="tab-body">
        <section className="panel">
          <h2>League standings</h2>
          {standingsError ? <div className="error">{standingsError}</div>
            : !standings ? <div className="dim">Reading ESPN’s standings…</div>
            : <div className="dim">Link an ESPN league (Rosters tab → ESPN) to see its standings and playoff bracket.</div>}
        </section>
      </div>
    )
  }

  const picker = (
    <select
      className="waiver-team"
      value={fullStrength ? 'full' : 'current'}
      onChange={(e) => setFullStrength(e.target.value === 'full')}
      title="Score the bracket's matchups on the rosters as they are, or with every IR player back"
    >
      <option value="current">Current rosters</option>
      <option value="full">Full strength (all healthy, 82 GP)</option>
    </select>
  )

  return (
    <div className="tab-body">
      <Standings standings={standings} board={board} />
      {standings.playoffs.rounds.length > 0 && (
        board ? (
          <Bracket standings={standings} board={board} picks={picks} setPicks={setPicks}
                   picker={picker} />
        ) : (
          <section className="panel">
            <div className="waivers-head"><h2>Playoff bracket</h2>{picker}</div>
            {boardError ? <div className="error">{boardError}</div>
              : <div className="dim">Scoring the matchups…</div>}
          </section>
        )
      )}
    </div>
  )
}
