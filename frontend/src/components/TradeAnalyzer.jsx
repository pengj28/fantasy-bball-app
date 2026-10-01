import { useMemo, useState } from 'react'
import * as api from '../api'
import { pct, signedPct, tone } from '../format'
import { LeagueBoardView } from './LeagueBoard'

// The Trade Analyzer tab. Pick two teams, tick who moves, read what it does to the
// whole league -- not just to the two teams in the room.
//
// Same isolation rule as the league board: its own fetch, its own error, never App's.
//
// RECORDING IS THE EXCEPTION, and it goes through App's `run` like every other write:
// the trade comes back as the new snapshot, the rosters below re-render from it, and a
// refusal lands in App's error banner. The button only exists for a trade that has just
// been analysed -- ticking anything clears the analysis, and with it the button -- so
// what gets recorded is always what was on screen. Two clicks, like Sign on the wire.
//
// Cmd-Z CANNOT UNDO A TRADE: it drops the newest purchase, and a trade records none. So
// before recording, the touched roster entries are copied as they stand, and "reverse
// it" puts every one of them back in one batch. One at a time would be refused halfway,
// with a player on two rosters.

export default function TradeAnalyzer({ snap, busy: appBusy, onExecute, onRestore }) {
  const names = snap.league.team_names
  const [teamA, setTeamA] = useState(snap.me.name)
  const [teamB, setTeamB] = useState(names.find((n) => n !== snap.me.name) || names[0])
  const [aSends, setASends] = useState([])
  const [bSends, setBSends] = useState([])
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [showBoard, setShowBoard] = useState(false)
  const [armed, setArmed] = useState(false)
  const [recorded, setRecorded] = useState(null)    // { summary, restore }
  const locked = snap.league.draft_locked

  const rosters = useMemo(
    () => Object.fromEntries(snap.teams.map((team) => [team.name, team.roster])),
    [snap.teams],
  )

  // Changing either side clears the tick boxes: the ids on them belong to the team
  // that was selected a moment ago, and a stale one would be refused by the backend
  // with a sentence about a player the human never chose.
  function pick(setter, other, setOther) {
    return (name) => {
      setter(name)
      setASends([])
      setBSends([])
      setResult(null)
      setArmed(false)
      if (name === other) setOther(names.find((n) => n !== name))
    }
  }

  function toggle(list, setList, personId) {
    setList(list.includes(personId)
      ? list.filter((id) => id !== personId)
      : [...list, personId])
    setResult(null)
    setArmed(false)
  }

  async function record() {
    if (!armed) { setArmed(true); return }
    setArmed(false)
    // The entries this trade will edit are exactly the traded players' own, so copying
    // them now is the whole reversal.
    const moving = new Set([...aSends, ...bSends])
    const restore = snap.teams.flatMap((team) => team.roster
      .filter((p) => moving.has(p.person_id))
      .map((p) => ({
        event_id: p.event_id, person_id: p.person_id, team: team.name,
        price: p.price, ir: p.ir,
      })))
    const summary = result.moves
    const ok = await onExecute({
      team_a: teamA, team_b: teamB, a_sends: aSends, b_sends: bSends,
    })
    if (ok) {
      setRecorded({ summary, restore })
      setASends([])
      setBSends([])
      setResult(null)
    }
  }

  async function reverse() {
    if (await onRestore(recorded.restore)) setRecorded(null)
  }

  async function analyse() {
    setBusy(true)
    try {
      setResult(await api.analyseTrade({
        team_a: teamA, team_b: teamB, a_sends: aSends, b_sends: bSends,
      }))
      setError('')
    } catch (e) {
      setError(e.message)
      setResult(null)
    } finally {
      setBusy(false)
    }
  }

  const nothingMoves = aSends.length === 0 && bSends.length === 0

  return (
    <div className="tab-body">
      <section className="panel">
        <h2>Propose a trade</h2>
        <div className="trade-sides">
          <Side
            label="sends"
            teams={names}
            selected={teamA}
            onSelect={pick(setTeamA, teamB, setTeamB)}
            roster={rosters[teamA] || []}
            checked={aSends}
            onToggle={(id) => toggle(aSends, setASends, id)}
          />
          <Side
            label="sends"
            teams={names}
            selected={teamB}
            onSelect={pick(setTeamB, teamA, setTeamA)}
            roster={rosters[teamB] || []}
            checked={bSends}
            onToggle={(id) => toggle(bSends, setBSends, id)}
          />
        </div>

        <div className="trade-actions">
          <button disabled={busy || nothingMoves} onClick={analyse}>
            {busy ? 'Scoring…' : 'Analyse trade'}
          </button>
          {result && locked && (
            <button
              className={`record-trade ${armed ? 'armed' : ''}`}
              disabled={appBusy}
              onClick={record}
              onBlur={() => setArmed(false)}
            >
              {armed ? 'Confirm — record it' : 'Record this trade'}
            </button>
          )}
          <span className="dim">
            {!result
              ? 'Analysing records nothing. Uneven trades are answered, not refused.'
              : locked
                ? 'Recording moves the players on the real rosters. Money stays put.'
                : 'Conclude the draft to record trades; mid-auction, fix a lot on Rosters.'}
          </span>
        </div>

        {recorded && (
          <div className="trade-recorded">
            Recorded: <strong>{recorded.summary.team_a}</strong> sent{' '}
            {recorded.summary.a_sends.map((p) => p.name).join(', ') || 'nobody'} ·{' '}
            <strong>{recorded.summary.team_b}</strong> sent{' '}
            {recorded.summary.b_sends.map((p) => p.name).join(', ') || 'nobody'}.{' '}
            <button className="link" disabled={appBusy} onClick={reverse}>reverse it</button>
            {' '}<button className="link" onClick={() => setRecorded(null)}>dismiss</button>
          </div>
        )}

        {error && <div className="error">{error}</div>}
      </section>

      {result && (
        <Result
          result={result}
          showBoard={showBoard}
          onToggleBoard={() => setShowBoard((on) => !on)}
        />
      )}
    </div>
  )
}

function Side({ label, teams, selected, onSelect, roster, checked, onToggle }) {
  return (
    <div className="trade-side">
      <select value={selected} onChange={(event) => onSelect(event.target.value)}>
        {teams.map((name) => <option key={name} value={name}>{name}</option>)}
      </select>
      <span className="dim">{label}</span>
      <ul className="trade-roster">
        {roster.map((player) => (
          <li key={player.person_id}>
            <label>
              <input
                type="checkbox"
                checked={checked.includes(player.person_id)}
                onChange={() => onToggle(player.person_id)}
              />
              <span className="grow">{player.name}</span>
              {player.ir && <span className="ir-tag" title="On injured reserve. The
injury travels with him: he arrives on the other team's IR.">IR</span>}
              <span className="dim">{player.positions.join('/')}</span>
              <span className="money">${player.price}</span>
            </label>
          </li>
        ))}
        {roster.length === 0 && <li className="dim">No picks yet</li>}
      </ul>
    </div>
  )
}

function Result({ result, showBoard, onToggleBoard }) {
  const { moves, after, deltas, warnings } = result
  const categories = after.categories
  // The two teams in the room first, then everyone else by how much they moved. A
  // bystander who gained more than the teams trading is the most interesting row on
  // the page and must not be buried at position fourteen.
  const ordered = [...deltas].sort((a, b) => (
    Number(b.traded) - Number(a.traded) || Math.abs(b.vs_field) - Math.abs(a.vs_field)
  ))
  const after_by_name = Object.fromEntries(after.teams.map((team) => [team.name, team]))

  return (
    <>
      <section className="panel">
        <h2>What it moves</h2>
        <p className="trade-summary">
          <strong>{moves.team_a}</strong> sends{' '}
          {moves.a_sends.length === 0
            ? <em>nobody</em>
            : moves.a_sends.map((p) => p.name).join(', ')}
          {' '}· <strong>{moves.team_b}</strong> sends{' '}
          {moves.b_sends.length === 0
            ? <em>nobody</em>
            : moves.b_sends.map((p) => p.name).join(', ')}
        </p>

        {warnings.map((warning) => (
          <div className="gaps warn" key={warning}>{warning}</div>
        ))}

        <table className="standings-table">
          <thead>
            <tr>
              <th>Team</th>
              <th className="num">after</th>
              <th className="num">Δ vs field</th>
              <th className="num">Δ top-weighted</th>
              {categories.map((category) => (
                <th key={category.category} className="num">{category.label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ordered.map((row) => (
              <tr
                key={row.name}
                className={`${row.is_me ? 'mine' : ''} ${row.traded ? 'traded' : ''}`}
              >
                <td className="name">{row.name}</td>
                <td className="num dim">{pct(after_by_name[row.name].vs_field, 1)}</td>
                <td className={`num ${tone(row.vs_field)}`}>{signedPct(row.vs_field)}</td>
                <td className={`num ${tone(row.top_weighted)}`}>
                  {signedPct(row.top_weighted)}
                </td>
                {row.categories.map((delta, index) => (
                  <td key={categories[index].category} className={`num ${tone(delta)}`}>
                    {signedPct(delta, 1)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>

        <p className="note">
          Deltas are percentage points of weekly win rate. <strong>Δ vs field sums to
          zero across the league</strong> — a matchup that got easier for one team got
          harder for another — which is why the teams not in the trade move at all.
          <strong> Δ top-weighted does not sum to zero, and that is not a bug.</strong>{' '}
          It weights each team's opponents by how strong they are, so a trade that
          concentrates talent re-points everyone's weighting at a different opponent: a
          bystander whose own matchups barely moved can still lose several points because
          the best team in the league changed identity underneath it. That is the
          objective doing its job — beating the top teams is the goal, so the number has
          to notice when the top team gets scarier.
        </p>

        <button className="link" onClick={onToggleBoard}>
          {showBoard ? 'hide' : 'show'} the league board after this trade
        </button>
      </section>

      {showBoard && <LeagueBoardView payload={after} />}
    </>
  )
}
