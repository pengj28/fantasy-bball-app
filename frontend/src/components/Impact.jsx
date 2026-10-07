import { pct, signedPct, tone } from '../format'

// What a move does to the WHOLE league: every team's change in weekly win rate, overall,
// top-weighted, and per category. Shared by the Trade Analyzer and the Waiver Pickup
// Analyzer, which send the same `deltas` shape (`league_deltas` in api/trades.py), so the
// two cannot drift into reading the same number two different ways.
//
// The teams that made the move come first, then everyone else by how much they moved. A
// bystander who gained more than the teams making the move is the most interesting row on
// the page and must not be buried at position fourteen.

export default function ImpactTable({ after, deltas, what = 'move' }) {
  const categories = after.categories
  const ordered = [...deltas].sort((a, b) => (
    Number(b.involved) - Number(a.involved) || Math.abs(b.vs_field) - Math.abs(a.vs_field)
  ))
  const afterByName = Object.fromEntries(after.teams.map((team) => [team.name, team]))

  return (
    <>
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
              className={`${row.is_me ? 'mine' : ''} ${row.involved ? 'traded' : ''}`}
            >
              <td className="name">{row.name}</td>
              <td className="num dim">{pct(afterByName[row.name].vs_field, 1)}</td>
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
        harder for another — which is why the teams not in the {what} move at all.
        <strong> Δ top-weighted does not sum to zero, and that is not a bug.</strong>{' '}
        It weights each team's opponents by how strong they are, so a {what} that
        concentrates talent re-points everyone's weighting at a different opponent: a
        bystander whose own matchups barely moved can still lose several points because
        the best team in the league changed identity underneath it. That is the
        objective doing its job — beating the top teams is the goal, so the number has
        to notice when the top team gets scarier.
      </p>
    </>
  )
}
