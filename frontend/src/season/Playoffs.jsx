import { advancement, known, reachable, resolve, settle, toggle } from './bracket'
import { heat, pct } from './format'

// The Standings/bracket tab's two panels (StandingsTab.jsx holds the fetching): ESPN's
// real standings, then the playoff bracket today's seeds project, with the user's picks.
//
// The standings and seeds are ESPN's (`/api/standings`); every probability is a League
// Board cell (`board.grid`), so the bracket follows the "Current rosters / Full strength"
// switch, and a pick recomputes on the page without a request (bracket.js).

export function Standings({ standings, board }) {
  const multi = standings.divisions.length > 1
  const vsField = boardLookup(board, (team) => team.vs_field)
  return (
    <section className="panel">
      <div className="waivers-head">
        <h2>League standings</h2>
        <span className="dim">ESPN</span>
      </div>
      {standings.note && <div className="note">{standings.note}</div>}
      {standings.divisions.map((division) => (
        <div key={division.id} className="division">
          <h3>{division.name}</h3>
          <table className="standings-table espn-standings">
            <thead>
              <tr>
                <th className="num" title="ESPN's playoff seed if the season ended today">Seed</th>
                <th>Team</th>
                <th className="num" title="Matchups won-lost-tied">W-L-T</th>
                <th className="num">Pct</th>
                <th className="num" title="Games back of first">GB</th>
                <th className="num">Streak</th>
                {multi && <th className="num" title="Record against the division">Div</th>}
                <th className="num" title="The model's win rate against the field, from the board above">
                  model vs field
                </th>
              </tr>
            </thead>
            <tbody>
              {division.teams.map((team, i) => {
                const next = division.teams[i + 1]
                const cut = team.in_playoffs && next && !next.in_playoffs
                return (
                  <tr key={team.espn_team_id}
                      className={[team.is_me && 'mine', cut && 'cutline'].filter(Boolean).join(' ')}>
                    <td className={`num ${team.in_playoffs ? '' : 'dim'}`}>{team.seed ?? '—'}</td>
                    <td className="name">{team.name}</td>
                    <td className="num">{team.wins}-{team.losses}-{team.ties}</td>
                    <td className="num dim">{team.pct.toFixed(3).replace(/^0/, '')}</td>
                    <td className="num dim">{team.games_back ? team.games_back.toFixed(1) : '—'}</td>
                    <td className="num dim">{team.streak}</td>
                    {multi && <td className="num dim">{team.division_record}</td>}
                    <td className="num heat" style={{ background: heat(vsField(team.team)) }}>
                      {pct(vsField(team.team), 1)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      ))}
      <p className="note">
        The line marks the playoff cut: ESPN takes {standings.playoffs.teams} teams, seeded by
        its own rule ({standings.playoffs.seeding_rule.replaceAll('_', ' ').toLowerCase()})
        and tiebreakers. “Model vs field” is the League Board’s number — the roster’s
        chance of beating an average team in it this week — for setting a record against
        how good the roster actually is.
      </p>
    </section>
  )
}

export function Bracket({ standings, board, picks, setPicks, picker }) {
  const { playoffs } = standings
  const rounds = playoffs.rounds
  const bySeed = Object.fromEntries(playoffs.seeds.map((s) => [s.seed, s]))
  const index = Object.fromEntries(board.teams.map((team, i) => [team.name, i]))
  const beats = (a, b) => {
    const i = index[bySeed[a]?.team]
    const j = index[bySeed[b]?.team]
    return i == null || j == null ? null : board.grid[i][j]
  }
  const resolved = resolve(rounds, beats, picks)
  const teams = known(rounds, picks)
  const can = reachable(rounds)
  // "8 / 9" while few enough seeds could arrive to list, else "Round 2 winner".
  const feederLabel = (slot) => {
    const seeds = [...can[slot.from]].sort((a, b) => a - b)
    if (seeds.length <= 3) return `Winner of ${seeds.join(' / ')}`
    const number = Number(slot.from.match(/^r(\d+)/)[1])
    return `${rounds[number - 1].label} winner`
  }
  const seeds = playoffs.seeds.map((s) => s.seed)
  const odds = advancement(rounds, resolved, seeds)
  const title = (seed) => resolved.champion[seed] ?? 0
  const click = (matchId, seed) => setPicks(settle(rounds, toggle(rounds, picks, matchId, seed)))
  const picked = Object.keys(picks).length
  const final = rounds[rounds.length - 1].matches[0]
  const champion = resolved.matches[final.id].pick

  // One grid row per spot of the first round (byes included); a round-r match spans
  // 2^r rows, so it sits exactly between the two matches that feed it.
  const rows = 2 ** (rounds.length - 1)
  const place = (r, position) => ({
    gridColumn: r + 1,
    gridRow: `${position * 2 ** r + 1} / span ${2 ** r}`,
  })

  return (
    <section className="panel">
      <div className="waivers-head">
        <h2>Playoff bracket{playoffs.started ? '' : ' — projected'}</h2>
        <div className="bracket-tools">
          {picker}
          <button className="ghost" disabled={!picked} onClick={() => setPicks({})}>
            Clear picks{picked ? ` (${picked})` : ''}
          </button>
        </div>
      </div>
      <div className="bracket-scroll">
        <div className="bracket-heads" style={{ gridTemplateColumns: `repeat(${rounds.length + 1}, minmax(200px, 1fr))` }}>
          {rounds.map((round) => (
            <div key={round.round} className="bracket-round-head">
              <strong>{round.label}</strong>
              <span className="dim">{dates(round)}</span>
            </div>
          ))}
          <div className="bracket-round-head"><strong>Champion</strong></div>
        </div>
        <div className="bracket-grid" style={{
          gridTemplateColumns: `repeat(${rounds.length + 1}, minmax(200px, 1fr))`,
          gridTemplateRows: `repeat(${rows}, var(--bracket-row))`,
        }}>
          {rounds.map((round, r) => round.matches.map((match) => (
            <div key={match.id} className="bracket-cell" style={place(r, match.position)}>
              {r > 0 && <Connectors slots={match.slots} />}
              <Match match={match} pair={teams[match.id]} state={resolved.matches[match.id]}
                     bySeed={bySeed} beats={beats} title={title} onPick={click}
                     feederLabel={feederLabel} />
              <span className="bracket-line out" />
            </div>
          )))}
          <div className="bracket-cell" style={{ gridColumn: rounds.length + 1, gridRow: `1 / span ${rows}` }}>
            <span className="bracket-line in" />
            <div className={`bracket-match champion ${champion ? '' : 'empty'}`}>
              {champion ? (
                <div className={`bracket-team static ${bySeed[champion].is_me ? 'mine' : ''}`}>
                  <span className="bracket-seed dim">{champion}</span>
                  <span className="bracket-name">{bySeed[champion].name}</span>
                </div>
              ) : (
                <div className="bracket-team static tbd">Winner of the final</div>
              )}
            </div>
          </div>
        </div>
      </div>
      <p className="note">
        <strong>Click a team to advance it</strong>, round by round; click it again to undo.
        The percentage beside a matchup is each team’s chance of winning it — one average
        week, scored like the League Board ({board.full_strength ? 'full strength' : 'current rosters'}).
        “Title” is the chance of winning the whole bracket, given the picks so far.
        {!playoffs.started && <> Seeds are ESPN’s as of today, with {playoffs.regular_periods - playoffs.current_period + 1} regular-season matchups left.</>}
        {playoffs.reseed && <> This league reseeds after each round, so later rounds may pair differently from this fixed bracket.</>}
        {resolved.unknown && <> A team not linked to ESPN (Rosters tab → ESPN) is counted as a coin flip.</>}
      </p>

      <details className="bracket-odds">
        <summary>Odds to advance, every playoff team</summary>
        <table className="standings-table">
          <thead>
            <tr>
              <th className="num">Seed</th>
              <th>Team</th>
              {rounds.map((round, r) => (
                <th key={round.round} className="num">
                  {r === rounds.length - 1 ? 'Champion' : `Reach ${shortLabel(rounds[r + 1])}`}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {[...seeds].sort((a, b) => title(b) - title(a) || a - b).map((seed) => (
              <tr key={seed} className={bySeed[seed].is_me ? 'mine' : ''}>
                <td className="num dim">{seed}</td>
                <td className="name">{bySeed[seed].name}</td>
                {odds[seed].map((p, r) => (
                  <td key={r} className={`num ${r === rounds.length - 1 ? '' : 'dim'}`}>{pct(p, 1)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </section>
  )
}

// The "]" joining a match to the matches that feed it, drawn in the gap to its left. A
// slot filled by a bye has no feeder, so only the half from a real match is drawn.
function Connectors({ slots }) {
  const fed = slots.map((slot) => slot.from != null)
  if (!fed.some(Boolean)) return null
  return (
    <>
      {fed[0] && <span className="bracket-line up" />}
      {fed[1] && <span className="bracket-line down" />}
      <span className="bracket-line in" />
    </>
  )
}

function Match({ match, pair, state, bySeed, beats, title, onPick, feederLabel }) {
  const ready = pair.every((t) => t != null)
  return (
    <div className={`bracket-match ${state.locked ? 'locked' : ''}`}>
      {pair.map((seed, side) => {
        if (seed == null) {
          return (
            <div key={side} className="bracket-team static tbd">
              {feederLabel(match.slots[side])}
            </div>
          )
        }
        const other = pair[1 - side]
        const win = ready ? beats(seed, other) : null
        const status = state.pick == null ? '' : state.pick === seed ? 'picked' : 'out'
        const team = bySeed[seed]
        return (
          <button key={side} type="button"
                  className={['bracket-team', status, team.is_me && 'mine'].filter(Boolean).join(' ')}
                  disabled={!ready || state.locked}
                  onClick={() => onPick(match.id, seed)}
                  title={state.locked ? 'Decided on ESPN'
                    : !ready ? 'Pick the other side of this matchup first'
                    : status === 'picked' ? 'Click to undo' : 'Click to advance'}>
            <span className="bracket-seed dim">{seed}</span>
            <span className="bracket-name">
              <span>{team.name}</span>
              <span className="bracket-sub dim">title {pct(title(seed), 1)}</span>
            </span>
            {ready && (
              <span className="bracket-win" style={{ background: heat(win) }}>{pct(win, 0)}</span>
            )}
          </button>
        )
      })}
    </div>
  )
}


// "Mar 8 – Mar 14", or the matchup period when the calendar could not be dated.
function dates(round) {
  if (!round.start) return `period ${round.periods.join('–')}`
  const fmt = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
  return `${fmt(round.start)} – ${fmt(round.end)}`
}

function shortLabel(round) {
  return round.label === 'Semifinals' ? 'semis' : round.label === 'Final' ? 'final' : round.label.replace('Round ', 'R')
}

// team name -> a number off the board's rows, or null for an unlinked ESPN team or while
// the board is still loading.
function boardLookup(board, value) {
  const byName = Object.fromEntries((board?.teams ?? []).map((team) => [team.name, value(team)]))
  return (name) => (name == null ? null : byName[name] ?? null)
}
