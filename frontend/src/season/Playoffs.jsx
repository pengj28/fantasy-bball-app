import { advancement, resolve, toggle } from './bracket'
import { pct } from './format'

// The bottom of the League Board: ESPN's real standings, then the playoff bracket today's
// seeds project, with the user's picks.
//
// The standings and seeds are ESPN's (`/api/standings`); every probability is the League
// Board grid above (`board.grid`), so the bracket follows the "Current rosters / Full
// strength" switch, and a pick recomputes on the page without a request (bracket.js).
// Picks live in LeagueBoard's state, not here, so flipping that switch keeps them.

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
                    <td className="num dim">{pct(vsField(team.team), 1)}</td>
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
        and tiebreakers. “Model vs field” is the board’s number, for setting a record
        against how good the roster actually is.
      </p>
    </section>
  )
}

export function Bracket({ standings, board, picks, setPicks }) {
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
  const seeds = playoffs.seeds.map((s) => s.seed)
  const odds = advancement(rounds, resolved, seeds)
  const title = (seed) => resolved.champion[seed] ?? 0
  const click = (matchId, seed) => setPicks(toggle(rounds, picks, matchId, seed))
  const picked = Object.keys(picks).length

  return (
    <section className="panel">
      <div className="waivers-head">
        <h2>Playoff bracket{playoffs.started ? '' : ' — projected'}</h2>
        <button className="ghost" disabled={!picked} onClick={() => setPicks({})}>
          Clear picks{picked ? ` (${picked})` : ''}
        </button>
      </div>
      <div className="bracket">
        {rounds.map((round, r) => (
          <div key={round.round} className="bracket-round">
            <div className="bracket-round-head">
              <strong>{round.label}</strong>
              <span className="dim">{dates(round)}</span>
            </div>
            <div className="bracket-matches">
              {cells(rounds, r).map((cell) => (
                <div key={cell.key} className="bracket-cell">
                  {cell.items.map((item) => (item.match ? (
                    <Match key={item.match.id} match={item.match}
                           state={resolved.matches[item.match.id]}
                           bySeed={bySeed} title={title} onPick={click} />
                  ) : (
                    <div key={item.bye} className="bracket-bye dim">
                      {item.bye} · {bySeed[item.bye].name} — bye
                    </div>
                  )))}
                </div>
              ))}
            </div>
          </div>
        ))}
        <div className="bracket-round">
          <div className="bracket-round-head"><strong>Champion</strong></div>
          <div className="bracket-matches">
            <Champion dist={resolved.champion} bySeed={bySeed} />
          </div>
        </div>
      </div>
      <p className="note">
        <strong>Click a team to send it through</strong>; click it again to take the pick
        back. Picking a team in a later round picks it in every round before, and every
        number after a pick is recomputed from it. In each match the big number is the
        chance that team wins <em>that</em> match. With an opponent still undecided, it
        weighs every team that could arrive by its chance of arriving. “Title” under a
        name is its chance of winning the whole bracket from here.
        {' '}A round is scored as one average week from the board above
        ({board.full_strength ? 'full strength' : 'current rosters'}). The real playoff weeks have
        their own schedules, which the Matchup sim plays day by day.
        {!playoffs.started && <> Seeds are ESPN’s as of today; {playoffs.regular_periods - playoffs.current_period + 1} regular-season matchups remain.</>}
        {playoffs.reseed && <> This league reseeds after each round, so the later rounds may pair differently from this fixed bracket.</>}
        {resolved.unknown && <> Some team isn’t linked to an ESPN team (Rosters tab → ESPN), so its matchups are counted as coin flips.</>}
      </p>

      <h3>Odds to advance</h3>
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
    </section>
  )
}

function Match({ match, state, bySeed, title, onPick }) {
  return (
    <div className={`bracket-match ${state.locked ? 'locked' : ''}`}>
      {state.slots.map((dist, side) => {
        const candidates = Object.entries(dist)
          .map(([seed, reach]) => ({ seed: Number(seed), reach }))
          .filter((c) => c.reach > 0)
          .sort((a, b) => b.reach - a.reach || a.seed - b.seed)
        const open = candidates.length > 1
        return (
          <div key={side} className={`bracket-slot ${open ? 'open' : ''}`}>
            {open && (
              <div className="bracket-from dim">
                winner of {candidates.map((c) => c.seed).sort((a, b) => a - b).join(' / ')}
              </div>
            )}
            {candidates.map(({ seed, reach }) => (
              <TeamLine key={seed} team={bySeed[seed]} seed={seed}
                        win={state.win[seed] ?? 0} reach={open ? reach : null}
                        title={title(seed)}
                        status={state.pick == null ? '' : state.pick === seed ? 'picked' : 'out'}
                        locked={state.locked}
                        onClick={() => !state.locked && onPick(match.id, seed)} />
            ))}
          </div>
        )
      })}
    </div>
  )
}

function TeamLine({ team, seed, win, reach, title, status, locked, onClick }) {
  return (
    <button type="button"
            className={['bracket-team', status, team.is_me && 'mine'].filter(Boolean).join(' ')}
            onClick={onClick} disabled={locked}
            title={locked ? 'Decided on ESPN' : status === 'picked' ? 'Click to undo this pick' : 'Click to advance'}>
      <span className="bracket-seed dim">{seed}</span>
      <span className="bracket-name">
        <span>{team.name}</span>
        <span className="bracket-sub dim">
          title {pct(title, 1)}{reach != null && <> · arrives {pct(reach, 0)}</>}
        </span>
      </span>
      <span className="bracket-win">{pct(win, 0)}</span>
    </button>
  )
}

function Champion({ dist, bySeed }) {
  const top = Object.entries(dist)
    .map(([seed, p]) => ({ seed: Number(seed), p }))
    .filter((c) => c.p > 0)
    .sort((a, b) => b.p - a.p)
    .slice(0, 3)
  return (
    <div className="bracket-match champion">
      {top.map(({ seed, p }) => (
        <div key={seed} className={`bracket-team static ${bySeed[seed].is_me ? 'mine' : ''}`}>
          <span className="bracket-seed dim">{seed}</span>
          <span className="bracket-name">{bySeed[seed].name}</span>
          <span className="bracket-win">{pct(p, 0)}</span>
        </div>
      ))}
    </div>
  )
}

// The column's cells, one per match of the NEXT round, so every match sits level with the
// match its winner goes to -- the 8/9 game beside seed 1's round-two match, and a bye
// placeholder where a round-two match has no feeder. The last round is one cell per match.
function cells(rounds, r) {
  const round = rounds[r]
  const next = rounds[r + 1]
  if (!next) return round.matches.map((m) => ({ key: m.id, items: [{ match: m }] }))
  const byId = Object.fromEntries(round.matches.map((m) => [m.id, m]))
  // In the target's slot order, so a column reads top to bottom like the one after it.
  // A bye only shows in the round it skips; later rounds never hold a bare seed.
  return next.matches.map((target) => ({
    key: target.id,
    items: target.slots.flatMap((s) => (
      byId[s.from] ? [{ match: byId[s.from] }] : s.seed != null && r === 0 ? [{ bye: s.seed }] : []
    )),
  }))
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

// team name -> a number off the board's rows, or null for an unlinked ESPN team.
function boardLookup(board, value) {
  const byName = Object.fromEntries(board.teams.map((team) => [team.name, value(team)]))
  return (name) => (name == null ? null : byName[name] ?? null)
}
