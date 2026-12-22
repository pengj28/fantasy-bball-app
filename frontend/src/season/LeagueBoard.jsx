import { useEffect, useState } from 'react'
import * as api from './api'
import { heat, pct, shortName, signedPct, tone } from './format'
import { Bracket, Standings } from './Playoffs'

// The League Board tab: every team against every other team.
//
// This tab fetches on its OWN, into its OWN state, and never calls App's `run`. That is
// deliberate rather than incidental: a failure here must not be able to blank the draft
// screen. The draft helper holds one snapshot and one error string, and a post-draft
// tool that shared them could put its own error where the price entry's error goes,
// mid-auction. Isolation is the whole reason it is a separate endpoint too.

// TWO VIEWS, ONE TAB. "Current rosters" is the league as it stands; "Full strength"
// brings every IR player back and cuts each over-full roster to its best seven (see
// backend/fbb/api/full_strength.py). A dropdown rather than another tab, since it is
// the same board asked a different question.
export default function LeagueBoard({ version }) {
  const [payload, setPayload] = useState(null)
  const [error, setError] = useState('')
  const [fullStrength, setFullStrength] = useState(false)
  // ESPN's standings and bracket: their own fetch and their own error, so ESPN being down
  // costs only the bottom of the tab. Fetched once per visit -- they move nightly, not
  // when a roster here changes. Picks are kept here so the view switch leaves them be.
  const [standings, setStandings] = useState(null)
  const [standingsError, setStandingsError] = useState('')
  const [picks, setPicks] = useState({})

  useEffect(() => {
    let live = true
    api.getStandings()
      .then((next) => { if (live) { setStandings(next); setStandingsError('') } })
      .catch((e) => { if (live) setStandingsError(e.message) })
    return () => { live = false }
  }, [])

  // Keyed on the draft version, so it re-fetches after a purchase but not on every
  // re-render. Nothing on this tab is worth a refetch that the draft did not cause.
  useEffect(() => {
    let live = true
    setPayload(null)
    api.getMatchups(fullStrength)
      .then((next) => { if (live) { setPayload(next); setError('') } })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [version, fullStrength])

  const picker = (
    <select
      className="waiver-team"
      value={fullStrength ? 'full' : 'current'}
      onChange={(e) => setFullStrength(e.target.value === 'full')}
      title="Score the rosters as they are, or with every IR player back and everyone playing 82 games"
    >
      <option value="current">Current rosters</option>
      <option value="full">Full strength (all healthy, 82 GP)</option>
    </select>
  )

  // The view switch stays on screen while loading or failed, so it is never hidden.
  if (error || !payload) {
    return (
      <div className="tab-body">
        <section className="panel">
          <div className="waivers-head"><h2>Projected standings</h2>{picker}</div>
          {error ? <div className="error">{error}</div> : <div className="dim">Scoring every pair…</div>}
        </section>
      </div>
    )
  }

  return (
    <div className="tab-body">
      <LeagueBoardView payload={payload} picker={picker} />
      <EspnStandings standings={standings} error={standingsError} board={payload}
                     picks={picks} setPicks={setPicks} />
    </div>
  )
}

function EspnStandings({ standings, error, board, picks, setPicks }) {
  if (error || !standings || !standings.configured) {
    return (
      <section className="panel">
        <h2>League standings</h2>
        {error ? <div className="error">{error}</div>
          : !standings ? <div className="dim">Reading ESPN’s standings…</div>
          : <div className="dim">Link an ESPN league (Rosters tab → ESPN) to see its standings and playoff bracket.</div>}
      </section>
    )
  }
  return (
    <>
      <Standings standings={standings} board={board} />
      {standings.playoffs.rounds.length > 0 && (
        <Bracket standings={standings} board={board} picks={picks} setPicks={setPicks} />
      )}
    </>
  )
}

export function LeagueBoardView({ payload, picker }) {
  const { teams, grid, categories, projection } = payload
  const full = Boolean(payload.full_strength)

  return (
    <>
      <section className="panel">
        <div className="waivers-head">
          <h2>Projected standings</h2>
          {picker}
        </div>
        <table className="standings-table">
          <thead>
            <tr>
              <th className="num">#</th>
              <th>Team</th>
              <th className="num" title="Mean win probability against the other fifteen">
                vs field
              </th>
              <th
                className="num"
                title="The same fifteen numbers weighted toward the strong teams — the quantity the pricing engine maximises"
              >
                top-weighted
              </th>
              {full && (
                <th className="num" title="Change in vs field from the current-rosters board">
                  Δ now
                </th>
              )}
              <th className="num" title="Real picks on this roster; the rest are stand-ins">
                picks
              </th>
              {categories.map((category) => (
                <th key={category.category} className="num" title={
                  category.lower_is_better ? 'Lower is better' : undefined
                }>
                  {category.label}
                </th>
              ))}
              {full && <th title="Back from IR, and who sits to get back to the roster limit">Changes</th>}
            </tr>
          </thead>
          <tbody>
            {[...teams].sort((a, b) => a.rank - b.rank).map((team) => (
              <tr key={team.name} className={team.is_me ? 'mine' : ''}>
                <td className="num dim">{team.rank}</td>
                <td className="name">{team.name}</td>
                <td className="num">{pct(team.vs_field, 1)}</td>
                <td className="num dim">{pct(team.top_weighted, 1)}</td>
                {full && (
                  <td className={`num ${tone(team.vs_field - team.vs_field_now)}`}>
                    {signedPct(team.vs_field - team.vs_field_now, 1)}
                  </td>
                )}
                <td className="num dim">{team.real}/{team.real + team.imputed}</td>
                {team.categories.map((probability, index) => (
                  <td
                    key={categories[index].category}
                    className="num heat"
                    style={{ background: heat(probability) }}
                  >
                    {pct(probability)}
                  </td>
                ))}
                {full && <td className="changes dim">{changes(team)}</td>}
              </tr>
            ))}
          </tbody>
        </table>
        <p className="note">
          {full && (
            <>
              <strong>Every IR player is back, and everyone plays all 82 games</strong> —
              not only the returning players, or an IR return would look better than a
              healthy player of the same quality. A roster that goes over the limit keeps
              the seven with the best win rate against the league, so who sits is the
              team’s own best choice rather than its lowest-ranked players. “Δ now” is
              therefore IR returns <em>and</em> durability: a roster of injury-prone
              players gains even with nobody on IR.{' '}
            </>
          )}
          {projection.complete ? (
            <>Every roster is final — nothing here is imputed.</>
          ) : (
            <>
              <strong>{projection.imputed} of {projection.real + projection.imputed}{' '}
              roster spots are stand-ins</strong>, not real players. A stand-in fills a
              slot nobody has been bought for — mid-draft that is a slot still to be
              auctioned, and after the draft it is a slot somebody's IR move opened, which
              the model fills from the waiver wire. Either way those rows are a forecast
              rather than a table of what exists.
            </>
          )}{' '}
          A category cell is the chance of taking that category off an average opponent.
        </p>
      </section>

      <section className="panel">
        <h2>Every pair</h2>
        <div className="grid-scroll">
          <table className="pairs">
            <thead>
              <tr>
                <th />
                {teams.map((team) => (
                  <th key={team.name} className="num" title={team.name}>
                    {shortName(team.name)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {teams.map((team, row) => (
                <tr key={team.name} className={team.is_me ? 'mine' : ''}>
                  <th className="row-head" title={team.name}>{team.name}</th>
                  {grid[row].map((probability, column) => (
                    <td
                      key={teams[column].name}
                      className={`num heat ${probability == null ? 'self' : ''}`}
                      style={{ background: heat(probability) }}
                      title={
                        probability == null
                          ? null
                          : `${team.name} beats ${teams[column].name} ${pct(probability, 1)} of weeks`
                      }
                    >
                      {pct(probability)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="note">
          Row beats column, in a single week. <strong>A blank is a team against
          itself</strong> — it computes to 50% by construction and means nothing, so it
          is not shown as a number. Every pair is complementary: if one cell says 62%,
          its mirror says 38%.
        </p>
      </section>
    </>
  )
}

// "back: Kawhi Leonard · sits: Alex Caruso, Maxime Raynaud", or blank when nothing moved.
function changes(team) {
  const parts = []
  if (team.returning?.length) parts.push(`back: ${team.returning.join(', ')}`)
  if (team.sitting?.length) parts.push(`sits: ${team.sitting.join(', ')}`)
  return parts.join(' · ')
}
