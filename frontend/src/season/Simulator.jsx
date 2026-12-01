import { useEffect, useMemo, useState } from 'react'
import * as api from './api'
import { heat, pct } from './format'
import { InjuryTag } from '../shared/injuries'

// The H2H Matchup Simulator tab. Pick two teams and a week, switch games on and off,
// and play the week out as box scores -- once, or ten thousand times.
//
// Same isolation rule as the League Board: its own fetch, its own error, never App's.
// It writes nothing.
//
// A GAME IS A DAY. Each player's row is the seven days of the chosen week; the days his
// NBA team plays start switched on, the rest are not games and cannot be. Turning a day
// off is "he sits that one". The count sent to the backend is just how many are on, and
// a sampled week's box scores come back in that order, so the k-th line is labelled
// with the k-th day that is on.
//
// WITH AN ESPN LEAGUE LINKED, A WEEK IS A REAL MATCHUP PERIOD: its pairings are listed
// above the lineups (yours is loaded first), it may run two weeks, and its FINISHED days
// -- everything before today once it is past 8 AM -- show each player's real box score
// instead of a toggle. The simulation starts from those real totals and plays only the
// days left. "Simulate every matchup" runs the whole week's slate on default lineups.
//
// A GAME UNDER WAY IS PART FACT, PART DRAW. A player ESPN started tonight shows his line
// so far (dashed amber), which is in the score already; the sim draws only the minutes
// he has left. While NBA games are on, the page refreshes itself once a minute and re-runs
// whatever is on screen, keeping the days you switched off.
//
// A PLAYER'S GAME COUNTS FOR THE TEAM HE IS ON THAT DAY. An accepted trade moves nobody
// until ESPN processes it, so a player traded mid-week has a row on both teams, each
// playable only on its own days (`on_team`); the other days show ⇄. Toggles are keyed by
// team AND player for that reason, and each side's games are sent apart.

const DAY_LETTERS = ['M', 'T', 'W', 'T', 'F', 'S', 'S']

// A day's letter from its date, not its position: a matchup can start on a Tuesday
// (opening night) or run fourteen days (the All-Star break).
function dayLetter(iso) {
  return DAY_LETTERS[(new Date(`${iso}T00:00:00`).getDay() + 6) % 7]
}
const RUN_LABELS = { 1: '1×', 10: '10×', 100: '100×', 1000: '1,000×', 10000: '10,000×' }

// How often the page re-reads tonight's games while any are on. The server reads ESPN at
// most this often anyway.
const LIVE_REFRESH_MS = 60_000

export default function Simulator({ version, me }) {
  const [setup, setSetup] = useState(null)
  const [week, setWeek] = useState(null)
  const [error, setError] = useState('')
  const [teamA, setTeamA] = useState(me)
  const [teamB, setTeamB] = useState(null)
  const [days, setDays] = useState({})            // dayKey(team, person_id) -> [booleans]
  const [result, setResult] = useState(null)
  const [stale, setStale] = useState(false)
  const [busy, setBusy] = useState(false)
  const [slate, setSlate] = useState(null)        // every pairing of the week, simulated
  const [tick, setTick] = useState(0)              // bumped by each live refresh

  useEffect(() => {
    let live = true
    api.getSimulator(week)
      .then((next) => {
        if (!live) return
        setSetup(next)
        setDays(initialDays(next))
        setError('')
        setStale(true)
        setSlate(null)
        // A real matchup week opens on YOUR real matchup. Otherwise keep the pick.
        if (next.matchup?.opponent) {
          setTeamA(me)
          setTeamB(next.matchup.opponent)
        } else {
          setTeamB((current) => current
            ?? next.teams.find((t) => t.name !== me)?.name ?? null)
        }
      })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [version, week, me])

  // While games are on: re-read the week once a minute, keeping the days switched off
  // by hand, then (below) re-run whatever is on screen.
  const gamesOn = setup?.matchup?.games_on || 0
  useEffect(() => {
    if (!gamesOn) return undefined
    const id = setInterval(() => {
      api.getSimulator(week)
        .then((next) => {
          setSetup(next)
          setDays((current) => mergeDays(current, next))
          setTick((t) => t + 1)
        })
        .catch(() => {})                // a failed look keeps the last one on screen
    }, LIVE_REFRESH_MS)
    return () => clearInterval(id)
  }, [gamesOn, week])

  useEffect(() => {
    if (!tick || busy) return
    if (slate) runSlate()
    if (result && !stale) run(result.runs)
  }, [tick])                            // eslint-disable-line react-hooks/exhaustive-deps

  const teams = useMemo(
    () => Object.fromEntries((setup?.teams || []).map((t) => [t.name, t])),
    [setup],
  )

  if (error && !setup) return <div className="tab-body"><div className="error">{error}</div></div>
  if (!setup) return <div className="tab-body dim">Loading lineups…</div>

  const sideA = teams[teamA]
  const sideB = teams[teamB]

  function choose(setter, other) {
    return (name) => {
      setter(name)
      if (name === other) {
        const swap = setup.teams.find((t) => t.name !== name)?.name
        ;(setter === setTeamA ? setTeamB : setTeamA)(swap)
      }
      setStale(true)
    }
  }

  function toggle(key, day) {
    setDays((current) => {
      const next = [...current[key]]
      next[day] = !next[day]
      return { ...current, [key]: next }
    })
    setStale(true)
  }

  function resetTeam(team) {
    const fresh = initialDays({ ...setup, teams: [team] })
    setDays((current) => ({ ...current, ...fresh }))
    setStale(true)
  }

  async function run(runs) {
    setBusy(true)
    try {
      const [games, gamesB] = [sideA, sideB].map((team) => Object.fromEntries(
        team.players.map((p) => [p.person_id, countOn(days[dayKey(team.name, p.person_id)])]),
      ))
      setResult(await api.simulate({
        team_a: teamA, team_b: teamB, games, games_b: gamesB, runs, week: setup.week,
      }))
      setStale(false)
      setError('')
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  async function runSlate() {
    setBusy(true)
    try {
      setSlate(await api.simulateWeek(setup.week, 1000))
      setError('')
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  function pick(a, b) {
    setTeamA(a)
    setTeamB(b)
    setStale(true)
  }

  const matchup = setup.matchup

  return (
    <div className="tab-body">
      <section className="panel">
        <h2>H2H matchup simulator</h2>
        <div className="sim-controls">
          <TeamSelect teams={setup.teams} value={teamA} onChange={choose(setTeamA, teamB)} />
          <span className="dim">vs</span>
          <TeamSelect teams={setup.teams} value={teamB} onChange={choose(setTeamB, teamA)} />
          {setup.weeks.length > 0 && (
            <label className="sim-week">
              <span className="dim">{setup.week_labels ? 'Week' : 'Week of'}</span>
              <select value={setup.week} onChange={(e) => setWeek(e.target.value)}>
                {setup.weeks.map((w, i) => (
                  <option key={w} value={w}>{setup.week_labels?.[i] ?? weekLabel(w)}</option>
                ))}
              </select>
            </label>
          )}
          <div className="sim-runs">
            <span className="dim">Simulate</span>
            {setup.run_sizes.map((n) => (
              <button key={n} disabled={busy || !sideA || !sideB} onClick={() => run(n)}>
                {RUN_LABELS[n] ?? `${n}×`}
              </button>
            ))}
          </div>
        </div>
        {error && <div className="error">{error}</div>}
        {setup.espn_note && <p className="note">{setup.espn_note}</p>}
        {matchup && (
          <div className="sim-slate">
            <div className="sim-slate-head">
              <span className="dim">
                Matchup {matchup.period}
                {matchup.inferred && (
                  <span title={'ESPN does not publish which days a matchup covers. This one '
                    + 'is inferred as the two weeks around the All-Star break, and is '
                    + 'confirmed once ESPN credits it a day of its second week.'}> (dates inferred)</span>
                )}
                {' · '}
                {matchup.finished_days > 0
                  ? `${matchup.finished_days} ${matchup.finished_days === 1 ? 'day' : 'days'} played — simulating from the real score`
                  : matchup.final_today > 0 || matchup.live_today > 0 ? 'first day in progress' : 'nothing played yet'}
                {matchup.final_today > 0
                  && ` · ${matchup.final_today} ${matchup.final_today === 1 ? 'box score' : 'box scores'} from today’s finals counted`}
                {matchup.live_today > 0 && (
                  <span title="A started player's line so far is in the score; the sim draws his projected minutes less what he has played, never more than the game has left. Refreshed every minute while games are on.">
                    {` · ${matchup.live_today} ${matchup.live_today === 1 ? 'player' : 'players'} mid-game, the rest of each game simulated`}
                  </span>
                )}
                <span title="A game counts the moment it is final and in the NBA's logs (checked every 5 minutes while games are on). At 8 AM the day hands over to ESPN's own box scores.">
                  {' · games count as they go final'}
                </span>
              </span>
              <button disabled={busy || !matchup.pairs.length} onClick={runSlate}>
                Simulate every matchup
              </button>
            </div>
            <div className="sim-pairs">
              {matchup.pairs.map(([a, b]) => {
                const on = (teamA === a && teamB === b) || (teamA === b && teamB === a)
                const mine = a === me || b === me
                return (
                  <button
                    key={`${a}-${b}`}
                    className={`pair ${on ? 'on' : ''} ${mine ? 'mine' : ''}`}
                    onClick={() => (b === me ? pick(b, a) : pick(a, b))}
                  >
                    {a} <span className="dim">vs</span> {b}
                  </button>
                )
              })}
            </div>
          </div>
        )}
        {slate && <Slate slate={slate} onPick={pick} me={me} />}
        {/* Shown once anything real is counted -- a finished day, one of today's finals
            or a line so far -- not only after a full day, or a matchup's first night has
            no score. */}
        {(matchup?.finished_days > 0 || matchup?.final_today > 0 || matchup?.live_today > 0)
          && sideA && sideB && (
          <SoFar a={sideA} b={sideB} categories={setup.categories} />
        )}
        {!setup.schedule_available && (
          <p className="note">
            <strong>No schedule cache</strong>, so every day is switchable and each player
            starts on Mon/Wed/Fri. Build it with{' '}
            <code>.venv/bin/python backend/scripts/fetch_schedule.py</code> to start from
            the real slate.
          </p>
        )}
        <div className="sim-sides">
          {[sideA, sideB].map((team, i) => team && (
            <Lineup
              key={`${i}-${team.name}`}
              team={team}
              setupDays={setup.days}
              finished={setup.finished}
              days={days}
              onToggle={toggle}
              onReset={() => resetTeam(team)}
            />
          ))}
        </div>
      </section>

      {result && (
        <Results result={result} stale={stale} teams={teams} days={days} setupDays={setup.days} />
      )}
    </div>
  )
}

function TeamSelect({ teams, value, onChange }) {
  return (
    <select value={value ?? ''} onChange={(e) => onChange(e.target.value)}>
      {teams.map((t) => <option key={t.name} value={t.name}>{t.name}</option>)}
    </select>
  )
}

function Lineup({ team, setupDays, finished, days, onToggle, onReset }) {
  const total = team.players.reduce(
    (sum, p) => sum + countOn(days[dayKey(team.name, p.person_id)]), 0)
  return (
    <div className="sim-lineup">
      <div className="sim-lineup-head">
        <strong>{team.name}</strong>
        <span className="dim">{total} {finished?.some(Boolean) ? 'games left' : 'games'}</span>
        <button className="link" onClick={onReset}>reset to schedule</button>
      </div>
      <table className="sim-table">
        <thead>
          <tr>
            <th>Player</th>
            {setupDays.map((d) => (
              <th key={d} className="day" title={d}>{dayLetter(d)}</th>
            ))}
            <th className="num">G</th>
            <th className="num" title="Projected per game">PTS</th>
            <th className="num">REB</th>
            <th className="num">AST</th>
          </tr>
        </thead>
        <tbody>
          {team.players.map((p) => {
            const key = dayKey(team.name, p.person_id)
            const on = days[key] || []
            return (
              <tr key={p.person_id}>
                <td className="name">
                  {p.name}
                  <InjuryTag pid={p.person_id} />
                  <span className="nba-team">{p.nba_team}</span>
                  {p.imputed && (
                    <span
                      className="standin-tag"
                      title="An open slot, filled by the model from the waiver wire — the same stand-in the League Board uses"
                    >
                      stand-in
                    </span>
                  )}
                </td>
                {setupDays.map((d, i) => {
                  // His game under way tonight: the line so far is banked, the rest drawn.
                  if (p.live && p.live.day === i) {
                    const g = p.live
                    return (
                      <td key={d} className="day">
                        <span
                          className="played live-today"
                          title={`${dayLabel(d)}, ${g.status}: ${g.minutes} min played, `
                            + `${g.minutes_left} more expected (drawn as ${Math.round(g.rest * 100)}% of a game). `
                            + `So far: ${statLine(g.line)}`}
                        >
                          {g.line[STAT.pts]}
                        </span>
                      </td>
                    )
                  }
                  // A finished day, or a game already final on today's unfinished one:
                  // played, its box score is in the starting total, never simulated.
                  if (finished?.[i] || p.actual?.[i] || p.over?.[i]) {
                    const line = p.actual?.[i]
                    const final = !finished?.[i]
                    return (
                      <td key={d} className="day">
                        {line ? (
                          <span
                            className={`played ${final ? 'final-today' : ''}`}
                            title={`${dayLabel(d)}${final ? ' (final, from the NBA box score; ESPN takes over at 8 AM)' : ''}: ${statLine(line)}`}
                          >
                            {line[STAT.pts]}
                          </span>
                        ) : <span className="no-game" title={`${dayLabel(d)}: ${final ? 'his team’s game has started or ended and he is not counting for this team (benched, or did not play)' : 'did not count'}`}>–</span>}
                      </td>
                    )
                  }
                  if (p.on_team && !p.on_team[i]) {
                    return (
                      <td key={d} className="day">
                        <span className="no-game" title={`${dayLabel(d)}: not on this roster — see the note below`}>⇄</span>
                      </td>
                    )
                  }
                  const playable = p.scheduled == null || p.scheduled[i]
                  return (
                    <td key={d} className="day">
                      {playable ? (
                        <button
                          className={`game-toggle ${on[i] ? 'on' : ''}`}
                          onClick={() => onToggle(key, i)}
                          title={on[i] ? 'Plays — click to sit him' : 'Sits — click to play him'}
                        >
                          {dayLetter(d)}
                        </button>
                      ) : <span className="no-game">·</span>}
                    </td>
                  )
                })}
                <td className="num" title={p.live?.rest > 0 ? 'Whole games, plus the rest of tonight’s' : undefined}>
                  {countOn(on)}{p.live?.rest > 0 ? '+' : ''}
                </td>
                <td className="num dim">{p.per_game.pts.toFixed(1)}</td>
                <td className="num dim">{p.per_game.reb.toFixed(1)}</td>
                <td className="num dim">{p.per_game.ast.toFixed(1)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {team.moves?.length > 0 && (
        <p className="note">{team.moves.join(' ')}</p>
      )}
      {team.actual?.others?.length > 0 && (
        <p className="note">
          Also counted, no longer in this lineup:{' '}
          {team.actual.others.map((o) => `${o.name} ${o.line[STAT.pts]} pts (${dayLabel(o.day)}${o.status ? `, ${o.status}` : ''})`).join(', ')}
        </p>
      )}
    </div>
  )
}

// The real score so far: each category from finished days, as ESPN has them, plus
// today's games that are final and in the NBA's logs, plus the lines so far of games
// under way.
function SoFar({ a, b, categories }) {
  const ta = a.actual.totals
  const tb = b.actual.totals
  let wa = 0
  let wb = 0
  const cells = categories.map((c) => {
    const va = catValue(c, ta)
    const vb = catValue(c, tb)
    const sign = va === vb ? 0 : (va > vb) !== c.lower_is_better ? 1 : -1
    if (sign > 0) wa += 1
    if (sign < 0) wb += 1
    return { c, sign }
  })
  return (
    <table className="sim-table sim-scoreboard sim-sofar">
      <thead>
        <tr>
          <th>So far ({wa}–{wb}{categories.length - wa - wb ? `–${categories.length - wa - wb}` : ''})</th>
          {categories.map((c) => <th key={c.category} className="num">{c.label}</th>)}
        </tr>
      </thead>
      <tbody>
        {[[a.name, ta, 1], [b.name, tb, -1]].map(([name, totals, sign]) => (
          <tr key={name}>
            <td className="name">{name}</td>
            {cells.map(({ c, sign: s }) => (
              <td key={c.category} className={`num ${s === sign ? 'won' : ''}`}>{fmtTotal(c, totals)}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

// Every pairing of the week, from its real score. Click a row to open it below.
function Slate({ slate, onPick, me }) {
  return (
    <table className="sim-table sim-slate-table">
      <thead>
        <tr>
          <th>Matchup {slate.period} · {slate.runs.toLocaleString()} runs each (±{pct(slate.margin, 0)})</th>
          <th className="num">win</th>
          <th className="num">tie</th>
          <th className="num">win</th>
          <th />
          <th className="num" title="Category score from finished days and today's final games">so far</th>
          <th className="num" title="Whole games each side has left, and players mid-game tonight">games left</th>
        </tr>
      </thead>
      <tbody>
        {slate.matchups.map((m) => {
          const [a, b] = m.teams
          return (
            <tr key={`${a}-${b}`} className={`clickable ${a === me || b === me ? 'mine' : ''}`}
              onClick={() => (b === me ? onPick(b, a) : onPick(a, b))}>
              <td className="name">{a} <span className="dim">vs</span> {b}</td>
              <td className="num heat" style={{ background: heat(m.a + m.tie / 2) }}>{pct(m.a, 0)}</td>
              <td className="num dim">{pct(m.tie, 0)}</td>
              <td className="num heat" style={{ background: heat(m.b + m.tie / 2) }}>{pct(m.b, 0)}</td>
              <td />
              <td className="num dim">{m.so_far ? `${m.so_far[0]}–${m.so_far[1]}${m.so_far[2] ? `–${m.so_far[2]}` : ''}` : '—'}</td>
              <td className="num dim">
                {m.games_left[0]}–{m.games_left[1]}
                {m.live?.some(Boolean) && ` · ${m.live[0]}–${m.live[1]} live`}
              </td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

function Results({ result, stale, teams, days, setupDays }) {
  const [nameA, nameB] = result.teams
  const m = result.matchup
  const [sample, setSample] = useState(0)
  useEffect(() => { setSample(0) }, [result])

  return (
    <section className={`panel sim-results ${stale ? 'stale' : ''}`}>
      <h2>
        {result.runs.toLocaleString()} simulated {result.runs === 1 ? 'week' : 'weeks'}
        <span className="dim">· seed {result.seed}</span>
        {stale && <span className="stale-tag">lineup or teams changed — re-run</span>}
      </h2>

      <div className="sim-headline">
        <div className="sim-side-pct">
          <div className="dim">{nameA}</div>
          <div className="big">{pct(m.a, 1)}</div>
        </div>
        <div className="sim-split" title="Win / tie / loss share of simulated weeks">
          <div className="seg a" style={{ width: `${m.a * 100}%` }} />
          <div className="seg tie" style={{ width: `${m.tie * 100}%` }} />
          <div className="seg b" style={{ width: `${m.b * 100}%` }} />
        </div>
        <div className="sim-side-pct right">
          <div className="dim">{nameB}</div>
          <div className="big">{pct(m.b, 1)}</div>
        </div>
      </div>
      <p className="note">
        {result.actual?.a?.some(Boolean) && (
          <><strong>Started from the real score</strong>: finished days are counted as
          played, and only the days left were simulated. </>
        )}
        Tied weeks: {pct(m.tie, 1)}.{' '}
        {result.runs > 1 && <>At {result.runs.toLocaleString()} runs a simulated share is
        good to about ±{pct(m.margin, 1)}. </>}
        Closed form for this same week: <strong>{pct(m.closed_form_a, 1)}</strong> for{' '}
        {nameA}. League Board, which scores an <em>average</em> week rather than this one:{' '}
        {pct(m.board_a, 1)}.
      </p>

      <table className="sim-table sim-cats">
        <thead>
          <tr>
            <th>Cat</th>
            <th className="num" title="Mean weekly figure across the simulated weeks">{shortTeam(nameA)} avg</th>
            <th className="num">{shortTeam(nameB)} avg</th>
            <th className="num">{shortTeam(nameA)} win</th>
            <th className="num">tie</th>
            <th className="num">{shortTeam(nameB)} win</th>
            <th
              className="num"
              title="The board's own maths on this week: P(win) + ½ P(tie) is what it should match"
            >
              closed form
            </th>
          </tr>
        </thead>
        <tbody>
          {result.categories.map((c) => (
            <tr key={c.category}>
              <td title={c.lower_is_better ? 'Lower is better' : undefined}>{c.label}</td>
              <td className="num">{fmtCat(c, c.mean_a)}</td>
              <td className="num">{fmtCat(c, c.mean_b)}</td>
              <td className="num heat" style={{ background: heat(c.a + c.tie / 2) }}>{pct(c.a, 1)}</td>
              <td className="num dim">{pct(c.tie, 1)}</td>
              <td className="num heat" style={{ background: heat(c.b + c.tie / 2) }}>{pct(c.b, 1)}</td>
              <td className="num dim">{pct(c.closed_form_a, 1)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {result.runs > 1 && (
        <div className="sim-scores">
          <span className="dim">Final scores ({shortTeam(nameA)}–{shortTeam(nameB)}, ties):</span>
          {result.scores.slice(0, 10).map((s) => (
            <span key={`${s.a}-${s.b}-${s.tie}`} className={`score-chip ${s.a > s.b ? 'pos' : s.a < s.b ? 'neg' : ''}`}>
              {s.a}–{s.b}{s.tie ? `–${s.tie}` : ''} <span className="dim">{pct(s.share, 1)}</span>
            </span>
          ))}
        </div>
      )}

      <p className="note">
        <strong>How a week is played.</strong> Each player's true rate for the week is
        drawn once around his projection (projections miss), then every game is a real
        box score drawn from it, with his stats moving together as they do in real games.
        Points are always 2·FGM + 3PM + FTM. A tied category is a tie, and the week goes to
        whoever wins more categories — so 4–3–2 is a win, as on ESPN.
      </p>

      <SampleWeek
        result={result}
        index={sample}
        onIndex={setSample}
        teams={teams}
        days={days}
        setupDays={setupDays}
        stale={stale}
      />
    </section>
  )
}

function SampleWeek({ result, index, onIndex, teams, days, setupDays, stale }) {
  const s = result.samples[index]
  if (!s) return null
  const [nameA, nameB] = result.teams
  const total = result.samples.length
  const tied = result.categories.length - s.won_a - s.won_b
  const headline = s.won_a > s.won_b ? `${nameA} wins` : s.won_a < s.won_b ? `${nameB} wins` : 'Tied'

  return (
    <div className="sim-sample">
      <div className="sim-sample-head">
        <h3>Sampled week {index + 1}{total > 1 ? ` of ${total}` : ''}</h3>
        {total > 1 && (
          <span className="sim-pager">
            <button disabled={index === 0} onClick={() => onIndex(index - 1)}>◀</button>
            <button disabled={index === total - 1} onClick={() => onIndex(index + 1)}>▶</button>
          </span>
        )}
        <span className={s.won_a > s.won_b ? 'pos' : s.won_a < s.won_b ? 'neg' : ''}>
          {headline}, {s.won_a}–{s.won_b}{tied > 0 ? `–${tied}` : ''}
        </span>
      </div>

      <table className="sim-table sim-scoreboard">
        <thead>
          <tr>
            <th />
            {result.categories.map((c) => <th key={c.category} className="num">{c.label}</th>)}
          </tr>
        </thead>
        <tbody>
          {[['a', nameA, s.a.totals, 1], ['b', nameB, s.b.totals, -1]].map(([key, name, totals, sign]) => (
            <tr key={key}>
              <td className="name">{name}</td>
              {result.categories.map((c, i) => (
                <td key={c.category} className={`num ${s.outcome[i] === sign ? 'won' : ''}`}>
                  {fmtTotal(c, totals)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>

      <div className="sim-sides">
        {[['a', nameA], ['b', nameB]].map(([key, name]) => (
          <BoxScores
            key={key}
            name={name}
            side={s[key]}
            team={teams[name]}
            days={days}
            setupDays={setupDays}
            stale={stale}
            categories={result.categories}
          />
        ))}
      </div>
    </div>
  )
}

// The raw-stat order the backend sends box scores in (variance.RAW_STATS).
const STAT = { fgm: 0, fga: 1, ftm: 2, fta: 3, fg3m: 4, pts: 5, reb: 6, ast: 7, stl: 8, blk: 9, tov: 10, pf: 11 }

function BoxScores({ name, side, team, days, setupDays, stale, categories }) {
  const [open, setOpen] = useState({})
  const byId = Object.fromEntries((team?.players || []).map((p) => [p.person_id, p]))
  const showPf = categories.some((c) => c.category === 'pf')

  return (
    <div className="sim-lineup">
      <div className="sim-lineup-head"><strong>{name}</strong></div>
      <table className="sim-table box">
        <thead>
          <tr>
            <th>Player</th>
            <th className="num">G</th>
            <th className="num">FG</th>
            <th className="num">FT</th>
            <th className="num">3PM</th>
            <th className="num">PTS</th>
            <th className="num">REB</th>
            <th className="num">AST</th>
            <th className="num">STL</th>
            <th className="num">BLK</th>
            <th className="num">TO</th>
            {showPf && <th className="num">PF</th>}
          </tr>
        </thead>
        <tbody>
          {side.players.flatMap((row) => {
            const player = byId[row.person_id]
            const label = player?.name ?? row.person_id
            // The k-th game was played on the k-th day switched on -- unless the lineup
            // has been edited since this run, in which case the days are not known.
            const onDays = stale ? [] : setupDays.filter((_, i) => days[dayKey(name, row.person_id)]?.[i])
            // The rest of tonight's game under way, when there is one, comes first.
            const gameLabel = (k) => {
              if (row.rest_of_today && k === 0) return 'Tonight, the rest'
              const j = row.rest_of_today ? k - 1 : k
              return onDays[j] ? dayLabel(onDays[j]) : `Game ${k + 1}`
            }
            const expanded = open[row.person_id]
            const lines = [
              <tr
                key={row.person_id}
                className={`box-week ${row.games.length ? 'clickable' : 'sat'}`}
                onClick={() => row.games.length && setOpen({ ...open, [row.person_id]: !expanded })}
                title={row.games.length ? 'Click for each game' : undefined}
              >
                <td className="name">
                  {row.games.length > 0 && <span className="caret">{expanded ? '▾' : '▸'}</span>}
                  {label}
                  <InjuryTag pid={row.person_id} />
                  {player?.imputed && <span className="standin-tag">stand-in</span>}
                </td>
                <td className="num">{row.games.length}</td>
                <StatCells line={row.week} showPf={showPf} />
              </tr>,
            ]
            if (expanded) {
              row.games.forEach((g, k) => lines.push(
                <tr key={`${row.person_id}-${k}`} className="box-game">
                  <td className="name dim">{gameLabel(k)}</td>
                  <td />
                  <StatCells line={g} showPf={showPf} />
                </tr>,
              ))
            }
            return lines
          })}
        </tbody>
      </table>
    </div>
  )
}

function StatCells({ line, showPf }) {
  return (
    <>
      <td className="num">{line[STAT.fgm]}/{line[STAT.fga]}</td>
      <td className="num">{line[STAT.ftm]}/{line[STAT.fta]}</td>
      <td className="num">{line[STAT.fg3m]}</td>
      <td className="num strong">{line[STAT.pts]}</td>
      <td className="num">{line[STAT.reb]}</td>
      <td className="num">{line[STAT.ast]}</td>
      <td className="num">{line[STAT.stl]}</td>
      <td className="num">{line[STAT.blk]}</td>
      <td className="num">{line[STAT.tov]}</td>
      {showPf && <td className="num">{line[STAT.pf]}</td>}
    </>
  )
}

// -- helpers -------------------------------------------------------------------

// One player's toggles on one team. Per team, because a player traded mid-week is on
// both lineups, each for its own days.
function dayKey(team, personId) {
  return `${team}|${personId}`
}

// Whether a day can be switched on at all. A finished day cannot: it has been played,
// and its box score is already in the starting total. Nor a day his team's game has
// started (final, or under way: its rest is drawn server-side). Nor a day he is on
// another roster.
function dayOpen(setup, p, i) {
  return !(setup.finished || [])[i] && !p.actual?.[i] && !p.over?.[i]
    && (!p.on_team || p.on_team[i])
}

// Days switched ON to simulate: every open day his team plays.
function initialDays(setup) {
  const out = {}
  for (const team of setup.teams) {
    for (const p of team.players) {
      out[dayKey(team.name, p.person_id)] = setup.days.map((d, i) => dayOpen(setup, p, i)
        && (p.scheduled
          ? p.scheduled[i]
          : setup.fallback_days.includes((new Date(`${d}T00:00:00`).getDay() + 6) % 7)))
    }
  }
  return out
}

// A live refresh of the same week: keep each player's toggles, but switch off any day
// that has since closed -- a game tipped, or went final. A row that is new gets defaults.
function mergeDays(current, setup) {
  const fresh = initialDays(setup)
  for (const team of setup.teams) {
    for (const p of team.players) {
      const key = dayKey(team.name, p.person_id)
      const prev = current[key]
      if (prev && prev.length === fresh[key].length) {
        fresh[key] = prev.map((on, i) => on && dayOpen(setup, p, i))
      }
    }
  }
  return fresh
}

function statLine(line) {
  return `${line[STAT.pts]} pts, ${line[STAT.reb]} reb, ${line[STAT.ast]} ast, `
    + `${line[STAT.fgm]}/${line[STAT.fga]} FG, ${line[STAT.ftm]}/${line[STAT.fta]} FT, `
    + `${line[STAT.fg3m]} 3PM, ${line[STAT.stl]} stl, ${line[STAT.blk]} blk, ${line[STAT.tov]} TO`
}

// A category's value from a 12-stat total, comparable across teams.
function catValue(category, totals) {
  if (category.percentage) {
    const [m, a] = category.category === 'fg_pct' ? [STAT.fgm, STAT.fga] : [STAT.ftm, STAT.fta]
    return totals[a] > 0 ? totals[m] / totals[a] : 0
  }
  if (category.category === 'fgmi') return totals[STAT.fga] - totals[STAT.fgm]
  return totals[STAT[category.category]]
}

function countOn(list) {
  return (list || []).filter(Boolean).length
}

function weekLabel(iso) {
  const start = new Date(`${iso}T00:00:00`)
  const end = new Date(start)
  end.setDate(start.getDate() + 6)
  const fmt = (d) => d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
  return `${fmt(start)} – ${fmt(end)}`
}

function dayLabel(iso) {
  return new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, {
    weekday: 'short', month: 'short', day: 'numeric',
  })
}

function shortTeam(name) {
  return name.length <= 12 ? name : `${name.slice(0, 11)}…`
}

function fmtCat(category, value) {
  return category.percentage ? value.toFixed(3).replace(/^0/, '') : value.toFixed(1)
}

function fmtTotal(category, totals) {
  if (category.percentage) {
    const [m, a] = category.category === 'fg_pct' ? [STAT.fgm, STAT.fga] : [STAT.ftm, STAT.fta]
    const rate = totals[a] > 0 ? totals[m] / totals[a] : 0
    return rate.toFixed(3).replace(/^0/, '')
  }
  if (category.category === 'fgmi') return totals[STAT.fga] - totals[STAT.fgm]
  return totals[STAT[category.category]]
}
