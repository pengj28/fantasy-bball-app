import { useEffect, useMemo, useState } from 'react'
import * as api from '../api'
import { heat, pct } from '../format'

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

const DAY_LETTERS = ['M', 'T', 'W', 'T', 'F', 'S', 'S']
const RUN_LABELS = { 1: '1×', 10: '10×', 100: '100×', 1000: '1,000×', 10000: '10,000×' }

export default function Simulator({ version, me }) {
  const [setup, setSetup] = useState(null)
  const [week, setWeek] = useState(null)
  const [error, setError] = useState('')
  const [teamA, setTeamA] = useState(me)
  const [teamB, setTeamB] = useState(null)
  const [days, setDays] = useState({})            // person_id -> [7 booleans]
  const [result, setResult] = useState(null)
  const [stale, setStale] = useState(false)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    api.getSimulator(week)
      .then((next) => {
        if (!live) return
        setSetup(next)
        setDays(initialDays(next))
        setError('')
        setStale(true)
        setTeamB((current) => current
          ?? next.teams.find((t) => t.name !== me)?.name ?? null)
      })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [version, week, me])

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

  function toggle(personId, day) {
    setDays((current) => {
      const next = [...current[personId]]
      next[day] = !next[day]
      return { ...current, [personId]: next }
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
      const games = {}
      for (const team of [sideA, sideB]) {
        for (const p of team.players) games[p.person_id] = countOn(days[p.person_id])
      }
      setResult(await api.simulate({ team_a: teamA, team_b: teamB, games, runs }))
      setStale(false)
      setError('')
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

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
              <span className="dim">Week of</span>
              <select value={setup.week} onChange={(e) => setWeek(e.target.value)}>
                {setup.weeks.map((w) => <option key={w} value={w}>{weekLabel(w)}</option>)}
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

function Lineup({ team, setupDays, days, onToggle, onReset }) {
  const total = team.players.reduce((sum, p) => sum + countOn(days[p.person_id]), 0)
  return (
    <div className="sim-lineup">
      <div className="sim-lineup-head">
        <strong>{team.name}</strong>
        <span className="dim">{total} games</span>
        <button className="link" onClick={onReset}>reset to schedule</button>
      </div>
      <table className="sim-table">
        <thead>
          <tr>
            <th>Player</th>
            {setupDays.map((d, i) => (
              <th key={d} className="day" title={d}>{DAY_LETTERS[i]}</th>
            ))}
            <th className="num">G</th>
            <th className="num" title="Projected per game">PTS</th>
            <th className="num">REB</th>
            <th className="num">AST</th>
          </tr>
        </thead>
        <tbody>
          {team.players.map((p) => {
            const on = days[p.person_id] || []
            return (
              <tr key={p.person_id}>
                <td className="name">
                  {p.name}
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
                  const playable = p.scheduled == null || p.scheduled[i]
                  return (
                    <td key={d} className="day">
                      {playable ? (
                        <button
                          className={`game-toggle ${on[i] ? 'on' : ''}`}
                          onClick={() => onToggle(p.person_id, i)}
                          title={on[i] ? 'Plays — click to sit him' : 'Sits — click to play him'}
                        >
                          {DAY_LETTERS[i]}
                        </button>
                      ) : <span className="no-game">·</span>}
                    </td>
                  )
                })}
                <td className="num">{countOn(on)}</td>
                <td className="num dim">{p.per_game.pts.toFixed(1)}</td>
                <td className="num dim">{p.per_game.reb.toFixed(1)}</td>
                <td className="num dim">{p.per_game.ast.toFixed(1)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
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
              <td className="num">{pct(c.b, 1)}</td>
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
            const onDays = stale ? [] : setupDays.filter((_, i) => days[row.person_id]?.[i])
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
                  {player?.imputed && <span className="standin-tag">stand-in</span>}
                </td>
                <td className="num">{row.games.length}</td>
                <StatCells line={row.week} showPf={showPf} />
              </tr>,
            ]
            if (expanded) {
              row.games.forEach((g, k) => lines.push(
                <tr key={`${row.person_id}-${k}`} className="box-game">
                  <td className="name dim">{onDays[k] ? dayLabel(onDays[k]) : `Game ${k + 1}`}</td>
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

function initialDays(setup) {
  const out = {}
  for (const team of setup.teams) {
    for (const p of team.players) {
      out[p.person_id] = p.scheduled
        ? [...p.scheduled]
        : [0, 1, 2, 3, 4, 5, 6].map((d) => setup.fallback_days.includes(d))
    }
  }
  return out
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
