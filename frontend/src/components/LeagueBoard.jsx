import { useEffect, useState } from 'react'
import * as api from '../api'
import { heat, pct, shortName } from '../format'

// The League Board tab: every team against every other team.
//
// This tab fetches on its OWN, into its OWN state, and never calls App's `run`. That is
// deliberate rather than incidental: a failure here must not be able to blank the draft
// screen. The draft helper holds one snapshot and one error string, and a post-draft
// tool that shared them could put its own error where the price entry's error goes,
// mid-auction. Isolation is the whole reason it is a separate endpoint too.

export default function LeagueBoard({ version }) {
  const [payload, setPayload] = useState(null)
  const [error, setError] = useState('')

  // Keyed on the draft version, so it re-fetches after a purchase but not on every
  // re-render. Nothing on this tab is worth a refetch that the draft did not cause.
  useEffect(() => {
    let live = true
    api.getMatchups()
      .then((next) => { if (live) { setPayload(next); setError('') } })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [version])

  if (error) return <div className="tab-body"><div className="error">{error}</div></div>
  if (!payload) return <div className="tab-body dim">Scoring every pair…</div>

  return <div className="tab-body"><LeagueBoardView payload={payload} /></div>
}

export function LeagueBoardView({ payload }) {
  const { teams, grid, categories, projection } = payload

  return (
    <>
      <section className="panel">
        <h2>Projected standings</h2>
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
            </tr>
          </thead>
          <tbody>
            {[...teams].sort((a, b) => a.rank - b.rank).map((team) => (
              <tr key={team.name} className={team.is_me ? 'mine' : ''}>
                <td className="num dim">{team.rank}</td>
                <td className="name">{team.name}</td>
                <td className="num">{pct(team.vs_field, 1)}</td>
                <td className="num dim">{pct(team.top_weighted, 1)}</td>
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
              </tr>
            ))}
          </tbody>
        </table>
        <p className="note">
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
