import { useMemo, useState } from 'react'
import * as api from './api'
import { signedStat, stat, tone } from './format'
import ImpactTable from './Impact'
import { LeagueBoardView } from './LeagueBoard'
import { InjuryTag } from '../shared/injuries'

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
              <span className="grow">{player.name}<InjuryTag pid={player.person_id} /></span>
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

        <TradeStatLines lines={result.stat_lines} />

        <ImpactTable after={after} deltas={deltas} what="trade" />

        <button className="link" onClick={onToggleBoard}>
          {showBoard ? 'hide' : 'show'} the league board after this trade
        </button>
      </section>

      {showBoard && <LeagueBoardView payload={after} />}
    </>
  )
}

// What each row is, when it is not simply a player changing hands. The fill is a real
// free agent: an uneven trade opens a slot, and the projection signs the wire's best
// option for that team in waiver order -- named here, because "a waiver pickup" is an
// assumption you cannot check against the actual wire.
const TAGS = {
  'fill:true': ['waiver add', 'Signed off the wire into the slot this trade opens. The ' +
    'projection picks the free agent that does most for this team against the league, ' +
    'after weaker teams with open slots claim first (waiver order).'],
  'fill:false': ['stand-in', 'The free agent the projection had been assuming for an ' +
    'open slot. Taking back an extra body fills that slot, so he is no longer needed.'],
  'bench:false': ['benched', 'Stays on the roster, but the trade leaves the team over ' +
    'the limit and only the top players count toward a weekly total, so he stops counting.'],
  'bench:true': ['back in lineup', 'Was outside the counting lineup before; the trade ' +
    'frees a spot for him.'],
}

// Per-game projections of every player the trade moves, grouped by the team GAINING
// them, so the incoming and outgoing lines sit in the same columns, one under another.
//
// THE NET ROW IS NOT A COLUMN SUM, for the percentages: it is the team's projected
// lineup FG%/FT% after minus before, volume-weighted on the backend. For counting stats
// it does equal the rows' sum, except that an IR'd player counts for nothing this week.
function TradeStatLines({ lines }) {
  const { categories, sides } = lines
  return (
    <table className="standings-table stat-swing trade-lines">
      <thead>
        <tr>
          <th>Per game</th>
          {categories.map((c) => <th key={c.category} className="num">{c.label}</th>)}
        </tr>
      </thead>
      {sides.map((side) => (
        <tbody key={side.team}>
          <tr className="side-head">
            <td colSpan={categories.length + 1}><strong>{side.team}</strong></td>
          </tr>
          {side.rows.map((row) => {
            const tag = TAGS[`${row.kind}:${row.gets}`]
            return (
              <tr key={`${row.kind}-${row.gets}-${row.person_id}`}>
                <td className="name">
                  {row.gets ? '+' : '−'} {row.name}
                  <InjuryTag pid={row.person_id} />
                  {tag && <span className="standin-tag" title={tag[1]}>{tag[0]}</span>}
                  {row.ir && (
                    <span className="standin-tag" title="On injured reserve: listed, but
counts for nothing this week on either side, so he is left out of the net.">IR</span>
                  )}
                </td>
                {categories.map((c) => (
                  <td
                    key={c.category}
                    className={`num ${row.gets && !row.ir ? '' : 'dim'}`}
                  >
                    {stat(c.category, row.stats?.[c.category])}
                  </td>
                ))}
              </tr>
            )
          })}
          <tr className="swing-row">
            <td
              className="name"
              title="The team's projected lineup, after minus before. FG% and FT% are
made over attempted across the whole lineup, so they are not a sum of the rows."
            >
              Net
            </td>
            {categories.map((c) => {
              const delta = side.net[c.category]
              return (
                <td
                  key={c.category}
                  className={`num ${tone(c.lower_is_better ? -delta : delta)}`}
                >
                  {signedStat(c.category, delta)}
                </td>
              )
            })}
          </tr>
        </tbody>
      ))}
    </table>
  )
}
