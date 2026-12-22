import { useEffect, useMemo, useState } from 'react'
import * as api from './api'
import { heat, pct, signedPct, tone } from './format'
import { HealthToggle, InjuryTag, useInjuryText, useIsHealthy } from '../shared/injuries'
import PickupAnalyzer from './PickupAnalyzer'
import WaiversWeek from './WaiversWeek'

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
// A FULL ROSTER IS SCORED AS ONE NAMED SWAP. Every row then means "drop X, sign him",
// with X the backend's suggestion (the drop that allows the best single swap) unless a
// different one is picked here. The choice is held per team, so switching teams falls
// back to that team's own suggestion, and a drop who has since left the roster falls back
// too rather than asking the backend to score a player the team no longer has.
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
  // Most games left this week first; win % breaks ties, so a 4-game streamer who helps
  // sorts above a 4-game one who does not.
  games: (a, b) => (b.games_left ?? -1) - (a.games_left ?? -1) || b.win_delta - a.win_delta,
}

// ANY TEAM, NOT JUST YOURS. The picker scores the wire for whichever roster is selected
// and Sign adds to that roster -- the room's bookkeeping, same job the Rosters tab does,
// for the moment a leaguemate's pickup needs recording. `team` is the selection and
// `teams` the league; a selection that no longer names a team (a rename) falls back to
// `me` rather than asking the backend for a team it would refuse.
export default function Waivers({
  version, team, me, teams, roster, onTeam, locked, busy, onSign, onSwap,
  healthy = false, onHealthy = () => {},
}) {
  const current = teams.includes(team) ? team : me
  const [payload, setPayload] = useState(null)
  const [error, setError] = useState('')
  const [analyzing, setAnalyzing] = useState(null)   // the waiver row being analyzed
  const [recorded, setRecorded] = useState(null)     // { text, restore? } from the analyzer
  const [chosenDrop, setChosenDrop] = useState(null) // { team, personId } picked over the suggestion
  // 'season', or the ISO first day of the matchup to score on. 'week' is the current
  // matchup when ESPN's list of weeks is not known (yet, or at all).
  const [view, setView] = useState('season')
  const [weeks, setWeeks] = useState([])             // this matchup and every later one
  const activeIds = roster(current).filter((p) => !p.ir).map((p) => p.person_id)
  const drop = chosenDrop && chosenDrop.team === current
    && activeIds.includes(chosenDrop.personId) ? chosenDrop.personId : null

  // Keyed on the draft version AND the team, so an IR move or a correction re-fetches
  // -- which matters here more than on any other tab, since opening a roster slot
  // changes every number on the page.
  useEffect(() => {
    if (view !== 'season') return undefined
    let live = true
    setPayload(null)
    api.getWaivers(current, drop)
      .then((next) => { if (live) { setPayload(next); setError('') } })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [version, current, drop, view])

  // Which matchups the dropdown offers. Fetched apart from the wire so a slow or absent
  // ESPN link costs only the extra options, never the season view.
  useEffect(() => {
    let live = true
    api.getWaiverWeeks()
      .then((next) => { if (live) setWeeks(next.weeks) })
      .catch(() => { if (live) setWeeks([]) })
    return () => { live = false }
  }, [version])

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

  // THE SAME WIRE, MANY HORIZONS. "Season" scores a pickup on the season-long win rate;
  // each matchup option on that ESPN period's matchup (WaiversWeek.jsx) -- this week's,
  // or a later one's, to plan a streamer ahead. A dropdown rather than another tab, and
  // the team picker carries across. A remembered week that has since ended is dropped.
  const week = view !== 'season' && view !== 'week'
    && !weeks.some((w) => w.week === view) && weeks.length ? weeks[0].week : view
  const mode = (
    <select
      className="waiver-team"
      value={week}
      onChange={(e) => setView(e.target.value)}
      title="Score pickups on the whole season, or on one matchup: this week's or a later one"
    >
      <option value="season">Season</option>
      {weeks.length === 0 && <option value="week">This week’s matchup</option>}
      {weeks.map((w) => (
        <option key={w.week} value={w.week}>
          {w.current ? `This week’s matchup (Matchup ${w.period})` : w.label}
        </option>
      ))}
    </select>
  )

  if (week !== 'season') {
    return (
      <WaiversWeek
        version={version}
        week={week === 'week' ? null : week}
        team={current}
        me={me}
        picker={picker}
        mode={mode}
        locked={locked}
        busy={busy}
        onSign={onSign && ((personId) => onSign(personId, current))}
        healthy={healthy}
        onHealthy={onHealthy}
      />
    )
  }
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
          defaultDrop={payload.drop?.person_id ?? null}
        />
      )}
      <WaiverView
        onAnalyze={setAnalyzing}
        analyzingId={stillFree ? analyzing.person_id : null}
        payload={payload}
        picker={picker}
        mode={mode}
        mine={current === me}
        healthy={healthy}
        onHealthy={onHealthy}
        locked={locked}
        busy={busy}
        onSign={onSign && ((person_id) => onSign(person_id, current))}
        onDrop={(personId) => setChosenDrop(
          personId === payload.suggested_drop ? null : { team: current, personId },
        )}
      />
    </div>
  )
}

// Rows that cannot help: below the stand-in with an open slot, or no better than the
// named drop on a full roster. Both fold away by default.
const NO_GAIN = new Set(['no_lineup_gain', 'not_an_upgrade'])

export function WaiverView({
  payload, picker, mode, mine = true, locked, busy, onSign, onAnalyze, analyzingId, onDrop,
  healthy = false, onHealthy,
}) {
  const { rows, categories, base, team, available, open_slots: openSlots } = payload
  const drop = payload.drop ?? null
  const drops = payload.drops ?? []
  const [sort, setSort] = useState('win')
  const injuryText = useInjuryText()
  const isHealthy = useIsHealthy()
  const [showAll, setShowAll] = useState(false)
  const [query, setQuery] = useState('')
  const [armed, setArmed] = useState(null)       // person_id awaiting a confirming click
  const canSign = Boolean(onSign) && locked && openSlots > 0

  // The Healthy filter goes first and holds even through a name search: it is a choice
  // the reader made, unlike the no-gain fold, which a search deliberately overrides.
  // So `hidden` below counts only the no-gain rows among the healthy ones.
  const { visible, hidden, injured } = useMemo(() => {
    const q = query.trim().toLowerCase()
    const pool = healthy ? rows.filter((r) => isHealthy(r.person_id)) : rows
    const searched = q
      ? pool.filter((r) => r.name.toLowerCase().includes(q))
      : pool
    // "Would not crack my lineup" is the fold, not "delta is zero": a player can be
    // displacing somebody and still come out at a rounded zero, and that is a different
    // statement worth leaving on screen.
    const useful = searched.filter((r) => !NO_GAIN.has(r.value_note))
    const shown = showAll || q ? searched : useful
    return {
      visible: [...shown].sort(SORTS[sort]),
      hidden: searched.length - useful.length,
      injured: rows.length - pool.length,
    }
  }, [rows, sort, showAll, query, healthy, isHealthy])

  return (
    <section className="panel waivers">
      <div className="waivers-head">
        <h2>Waiver wire</h2>
        {mode}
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
        probability</strong>, measured against the player he would displace
        {drop ? ' — the drop named below' : ' — the stand-in filling a slot an IR move opened'}.
        Not against an empty slot: that would make every pickup look like a windfall.{' '}
        {drop ? null : base.imputed > 0 ? (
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
        {!drop && <>Base: <strong>{pct(base.win, 1)}</strong> of weeks won.</>}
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

      {drop && (
        <div className="waiver-drop">
          <span>
            {mine ? 'Your' : `${team}’s`} roster is full, so every row is a swap:{' '}
            <strong>drop</strong>
          </span>
          <select
            value={drop.person_id}
            onChange={(e) => onDrop?.(Number(e.target.value))}
            disabled={!onDrop}
            title="Who leaves to make room. Each option shows the best single swap it allows."
          >
            {drops.map((d) => (
              <option key={d.person_id} value={d.person_id}>
                {d.name}{injuryText(d.person_id)}
                {d.person_id === payload.suggested_drop ? ' (suggested)' : ''}
                {' — best swap '}{signedPct(d.best_objective, 1)} obj
                {d.best_add ? ` with ${d.best_add}` : ''}
              </option>
            ))}
          </select>
          <span className="dim">
            {drop.suggested
              ? 'Suggested: the drop that makes room for the best single pickup, by objective.'
              : 'Your pick, not the suggestion.'}{' '}
            Base: <strong>{pct(base.win, 1)}</strong> of weeks won.
          </span>
        </div>
      )}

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
        <button className={sort === 'games' ? 'on' : ''} onClick={() => setSort('games')}>
          Games left
        </button>
        {onHealthy && (
          <>
            <span className="dim sort-gap">Show</span>
            <HealthToggle healthy={healthy} onChange={onHealthy} hiddenCount={injured} />
          </>
        )}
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
              <th className="num" title={weekTitle(payload.week)}>Left</th>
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
                  <InjuryTag pid={row.person_id} />
                  <span className="dim pos">{row.positions.join('/')}</span>
                  {row.team && <span className="nba-team">{row.team}</span>}
                  {row.value_note === 'already_there' && (
                    <span className="note-mark" title="The projection already assumes you
pick this player up — he is the stand-in filling your open slot, so signing him changes
nothing about the projected lineup. A zero here means “already counted”, not “worthless”.">
                      assumed
                    </span>
                  )}
                  {row.value_note === 'not_an_upgrade' && drop && (
                    <span className="note-mark" title={`Swapping him in for ${drop.name}
does not help — ${team} is better off keeping ${drop.name}.`}>no gain</span>
                  )}
                  {row.value_note === 'no_lineup_gain' && (
                    <span className="note-mark" title="He would not crack your lineup, so
he adds nothing to a weekly total at any price.">bench</span>
                  )}
                </td>
                <td className="num dim">{row.gp}</td>
                <td className="num games-left">{row.games_left ?? '—'}</td>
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
              <tr><td colSpan={6 + (canSign ? 1 : 0) + (onAnalyze ? 1 : 0) + categories.length} className="dim">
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
            {drop ? (
              <>Swapping any of them in for {drop.name} would leave{' '}
              {mine ? 'you' : team} no better off.{' '}</>
            ) : (
              <>They cannot displace anyone in {mine ? 'your' : `${team}’s`} lineup, so
              they add exactly nothing to a weekly total — a real answer rather than a
              missing one.{' '}</>
            )}
            <button className="link" onClick={() => setShowAll(true)}>show them</button>
          </>
        ) : hidden > 0 ? (
          <button className="link" onClick={() => setShowAll(false)}>
            hide the {hidden} who {drop ? `are no upgrade on ${drop.name}` : 'cannot crack the lineup'}
          </button>
        ) : (
          <>Every free agent shown would improve{' '}
          {mine ? 'your' : `${team}’s`} lineup.</>
        )}
      </p>
    </section>
  )
}


// The Left column's header tooltip: which week, and from which day it counts.
function weekTitle(week) {
  if (!week) return 'Games left this week'
  if (!week.schedule) return 'No NBA schedule cache: run backend/scripts/fetch_schedule.py'
  return `Games each player's NBA team has left in ${week.label} `
    + `(${week.start} to ${week.end}), counting from ${week.from}: ${week.days_left} `
    + 'days left. A day counts as played from 8 AM the next morning, when ESPN rolls '
    + 'over and the stats refresh. Team schedule: an injured player still shows his '
    + "team's games."
}
