import { useEffect, useMemo, useState } from 'react'
import * as api from '../api'
import { heat, pct, signedPct, tone } from '../format'
import PickupAnalyzer from './PickupAnalyzer'

// The Waiver Wire tab: every undrafted player, priced in win probability.
//
// Fetches on its OWN, into its OWN state, and never calls App's `run` -- the same rule
// LeagueBoard follows and for the same reason: a failure here must not be able to blank
// the draft screen.
//
// THE DEFAULT FILTER IS THE WHOLE DESIGN. At the live 20x7, 262 of 290 free agents have a
// win delta of exactly zero, because they cannot displace the weakest man in a seven-man
// lineup and a player who does not crack the lineup adds nothing to a weekly total. That
// is the truth rather than a bug, and it is also 262 rows of `0.000` between the reader
// and the eight rows that matter. So the rows that cannot help are folded away by default
// and counted in the footer, which says what was hidden and why.
//
// NO DOLLAR COLUMNS. Market price, walk-away and surplus are auction quantities and the
// auction is over; a free agent costs a roster spot, not money. Carrying those columns
// here would invite reading a $34 market price as a reason to prefer one pickup, which is
// a fact about a draft that already happened.
//
// SIGNING IS A $0 PURCHASE, and it is the one write this tab makes. It goes through App's
// `run` rather than this component's own fetch, like every edit on the Rosters tab: the
// write returns the snapshot, the draft version moves, and the effect below re-scores the
// wire against the new roster. A refusal lands in App's error banner. The button only
// appears once the draft is concluded and the team has an open ACTIVE spot, which are the
// two conditions the backend checks -- offering it anywhere else would just invite a
// refusal. It takes two clicks, because a table row is an easy place to misclick and the
// lock exists to stop phantom picks.
//
// ANALYZE COMES BEFORE SIGN. Every row has it, full roster or not: it opens the Pickup
// Analyzer above the table, which scores the signing against the whole league -- and, on
// a full roster, makes you choose who is dropped first, since that is half the move.

// `heat` is built for PROBABILITIES, where 0.5 is neutral and 1.0 is full tint. These
// cells hold DELTAS, and a big one is about 0.24, so mapping them onto that scale
// directly would paint the whole table a barely-visible wash. This gain puts a delta of
// 0.25 at full tint, which is the largest single-category swing a real free agent
// produces on a seven-man roster.
const CATEGORY_GAIN = 2

const SORTS = {
  win: (a, b) => b.win_delta - a.win_delta,
  objective: (a, b) => b.objective_delta - a.objective_delta,
  rank: (a, b) => (a.rank ?? 1e9) - (b.rank ?? 1e9),
}

// ANY TEAM, NOT JUST YOURS. The picker scores the wire for whichever roster is selected
// and Sign adds to that roster -- the room's bookkeeping, same job the Rosters tab does,
// for the moment a leaguemate's pickup needs recording. `team` is the selection and
// `teams` the league; a selection that no longer names a team (a rename) falls back to
// `me` rather than asking the backend for a team it would refuse.
export default function Waivers({
  version, team, me, teams, roster, onTeam, locked, busy, onSign, onSwap,
}) {
  const current = teams.includes(team) ? team : me
  const [payload, setPayload] = useState(null)
  const [error, setError] = useState('')
  const [analyzing, setAnalyzing] = useState(null)   // the waiver row being analyzed
  const [recorded, setRecorded] = useState(null)     // { text, restore? } from the analyzer

  // Keyed on the draft version AND the team, so an IR move or a correction re-fetches
  // -- which matters here more than on any other tab, since opening a roster slot
  // changes every number on the page.
  useEffect(() => {
    let live = true
    setPayload(null)
    api.getWaivers(current)
      .then((next) => { if (live) { setPayload(next); setError('') } })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [version, current])

  const picker = (
    <select
      className="waiver-team"
      value={current}
      onChange={(e) => onTeam(e.target.value)}
      title="Score the wire for this team. Sign adds to this team."
    >
      {teams.map((name) => (
        <option key={name} value={name}>{name}{name === me ? ' (you)' : ''}</option>
      ))}
    </select>
  )

  if (error) return <div className="tab-body"><div className="error">{error}</div></div>
  if (!payload) return <div className="tab-body dim">Scoring every free agent…</div>
  // A player who has just been signed is no longer on the wire, so his analysis closes.
  const stillFree = analyzing && payload.rows.some((r) => r.person_id === analyzing.person_id)
  return (
    <div className="tab-body">
      {recorded && (
        <div className="trade-recorded pickup-recorded">
          Recorded: {recorded.text}{' '}
          {recorded.restore ? (
            <button
              className="link"
              disabled={busy}
              onClick={async () => { if (await onSwap(recorded.restore)) setRecorded(null) }}
            >
              reverse it
            </button>
          ) : <span className="dim">Undo with ⌘Z.</span>}
          {' '}<button className="link" onClick={() => setRecorded(null)}>dismiss</button>
        </div>
      )}
      {stillFree && (
        <PickupAnalyzer
          team={current}
          roster={roster(current)}
          openSlots={payload.open_slots}
          player={analyzing}
          locked={locked}
          busy={busy}
          onSign={(personId) => onSign(personId, current)}
          onSwap={onSwap}
          onRecorded={(notice) => { setRecorded(notice); setAnalyzing(null) }}
          onClose={() => setAnalyzing(null)}
        />
      )}
      <WaiverView
        onAnalyze={setAnalyzing}
        analyzingId={stillFree ? analyzing.person_id : null}
        payload={payload}
        picker={picker}
        mine={current === me}
        locked={locked}
        busy={busy}
        onSign={onSign && ((person_id) => onSign(person_id, current))}
      />
    </div>
  )
}

export function WaiverView({
  payload, picker, mine = true, locked, busy, onSign, onAnalyze, analyzingId,
}) {
  const { rows, categories, base, team, available, open_slots: openSlots } = payload
  const [sort, setSort] = useState('win')
  const [showAll, setShowAll] = useState(false)
  const [query, setQuery] = useState('')
  const [armed, setArmed] = useState(null)       // person_id awaiting a confirming click
  const canSign = Boolean(onSign) && locked && openSlots > 0

  const { visible, hidden } = useMemo(() => {
    const q = query.trim().toLowerCase()
    const searched = q
      ? rows.filter((r) => r.name.toLowerCase().includes(q))
      : rows
    // "Would not crack my lineup" is the fold, not "delta is zero": a player can be
    // displacing somebody and still come out at a rounded zero, and that is a different
    // statement worth leaving on screen.
    const useful = searched.filter((r) => r.value_note !== 'no_lineup_gain')
    const shown = showAll || q ? searched : useful
    return {
      visible: [...shown].sort(SORTS[sort]),
      hidden: searched.length - useful.length,
    }
  }, [rows, sort, showAll, query])

  return (
    <section className="panel waivers">
      <div className="waivers-head">
        <h2>Waiver wire</h2>
        <span className="dim">
          {available} undrafted · scored as what they would add to{' '}
          {picker || <strong>{team}</strong>}
        </span>
        <input
          className="waiver-search"
          value={query}
          placeholder="Filter by name"
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      <p className="note">
        <strong>Every number is a change to {mine ? 'your own' : `${team}’s`} win
        probability</strong>, measured against the player he would displace — the weakest
        starter, or the stand-in
        filling a slot an IR move opened. Not against an empty slot: that would make
        every pickup look like a windfall.{' '}
        {base.imputed > 0 ? (
          <>
            {mine ? 'You have' : `${team} has`} <strong>{base.imputed} open{' '}
            {base.imputed === 1 ? 'slot' : 'slots'}</strong>, so the comparison is against
            the best free agent that slot would otherwise get — which is why the winner
            below reads smaller than “how good is he”.
          </>
        ) : (
          <>{mine ? 'Your' : 'Their'} roster is full, so a pickup means dropping
          somebody.</>
        )}{' '}
        Base: <strong>{pct(base.win, 1)}</strong> of weeks won.
        {!locked ? (
          <> The draft is not marked concluded yet — these are still live auction
          players, bought from the Draft tab. Conclude it to sign free agents here.</>
        ) : canSign ? (
          <> <strong>Sign</strong> puts a player straight into an open spot on{' '}
          <strong>{team}</strong>. A pickup costs $0; undo with ⌘Z.</>
        ) : (
          <> To sign anybody, open an active spot first — IR or drop somebody on the
          Rosters tab.</>
        )}
      </p>

      <div className="waiver-sorts">
        <span className="dim">Sort</span>
        <button className={sort === 'win' ? 'on' : ''} onClick={() => setSort('win')}>
          Win %
        </button>
        <button
          className={sort === 'objective' ? 'on' : ''}
          onClick={() => setSort('objective')}
        >
          Objective
        </button>
        <button className={sort === 'rank' ? 'on' : ''} onClick={() => setSort('rank')}>
          Pool rank
        </button>
      </div>

      <div className="waiver-scroll">
        <table className="waiver-table">
          <thead>
            <tr>
              {onAnalyze && <th />}
              {canSign && <th />}
              <th className="num" title="Rank in the whole pool by baseline value — how
good he is in the abstract, regardless of your roster">#</th>
              <th>Player</th>
              <th className="num" title="Projected games played">GP</th>
              <th className="num" title="Change in the fraction of weeks you win, averaged
over the other teams. This is the headline number.">Win %</th>
              <th className="num" title="The same change under top-team weighting — the
quantity the engine actually maximises. Trust this one when the two disagree.">Obj</th>
              {categories.map((c) => (
                <th key={c.category} className="num" title={
                  `Change in your chance of taking ${c.label} off an average opponent`
                  + (c.lower_is_better ? ' (lower is better, sign already flipped)' : '')
                }>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => (
              <tr
                key={row.person_id}
                className={`${row.win_delta > 0 ? 'helps' : ''} ${
                  analyzingId === row.person_id ? 'analyzing' : ''}`}
              >
                {onAnalyze && (
                  <td>
                    <button
                      className="sign-button"
                      title={`What signing ${row.name} does to every team in the league`}
                      onClick={() => onAnalyze(row)}
                    >
                      Analyze
                    </button>
                  </td>
                )}
                {canSign && (
                  <td>
                    <button
                      className={`sign-button ${armed === row.person_id ? 'armed' : ''}`}
                      disabled={busy}
                      title={armed === row.person_id
                        ? `Click again to add ${row.name} to ${team} for $0`
                        : `Sign ${row.name} into an open spot`}
                      onClick={() => {
                        if (armed !== row.person_id) { setArmed(row.person_id); return }
                        setArmed(null)
                        onSign(row.person_id)
                      }}
                      onBlur={() => setArmed((a) => (a === row.person_id ? null : a))}
                    >
                      {armed === row.person_id ? 'Confirm' : 'Sign'}
                    </button>
                  </td>
                )}
                <td className="num dim">{row.rank}</td>
                <td className="name">
                  <span className="player-name" title={row.name}>{row.name}</span>
                  <span className="dim pos">{row.positions.join('/')}</span>
                  {row.team && <span className="nba-team">{row.team}</span>}
                  {row.value_note === 'already_there' && (
                    <span className="note-mark" title="The projection already assumes you
pick this player up — he is the stand-in filling your open slot, so signing him changes
nothing about the projected lineup. A zero here means “already counted”, not “worthless”.">
                      assumed
                    </span>
                  )}
                  {row.value_note === 'no_lineup_gain' && (
                    <span className="note-mark" title="He would not crack your lineup, so
he adds nothing to a weekly total at any price.">bench</span>
                  )}
                </td>
                <td className="num dim">{row.gp}</td>
                <td className={`num big-delta ${tone(row.win_delta)}`}>
                  {signedPct(row.win_delta, 1)}
                </td>
                <td className={`num ${tone(row.objective_delta)}`}>
                  {signedPct(row.objective_delta, 1)}
                </td>
                {row.categories.map((value, i) => (
                  <td
                    key={categories[i].category}
                    className="num heat"
                    style={{ background: heat(0.5 + value * CATEGORY_GAIN) }}
                  >
                    {signedPct(value, 1)}
                  </td>
                ))}
              </tr>
            ))}
            {visible.length === 0 && (
              <tr><td colSpan={5 + (canSign ? 1 : 0) + (onAnalyze ? 1 : 0) + categories.length} className="dim">
                Nobody matches.
              </td></tr>
            )}
          </tbody>
        </table>
      </div>

      <p className="note">
        {hidden > 0 && !showAll ? (
          <>
            <strong>{hidden} free {hidden === 1 ? 'agent is' : 'agents are'} hidden.</strong>{' '}
            They cannot displace anyone in {mine ? 'your' : `${team}’s`} lineup, so they
            add exactly nothing to a
            weekly total — a real answer rather than a missing one.{' '}
            <button className="link" onClick={() => setShowAll(true)}>show them</button>
          </>
        ) : hidden > 0 ? (
          <button className="link" onClick={() => setShowAll(false)}>
            hide the {hidden} who cannot crack the lineup
          </button>
        ) : (
          <>Every free agent shown would displace somebody in{' '}
          {mine ? 'your' : `${team}’s`} lineup.</>
        )}
      </p>
    </section>
  )
}
