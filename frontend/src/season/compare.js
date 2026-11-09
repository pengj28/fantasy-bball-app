// The Player stats tab's two views and the compare panel's best / worst marks. Pure, so
// it is tested without a DOM.

// PROJECTION: the live blend -- the preseason line with every game played folded in,
// shrunk by how much a few games say. What every other tab runs on.
// ACTUAL: what each player has really averaged in this season's finished games.
export const PROJECTION = 'projection'
export const ACTUAL = 'actual'

// The per-game line `view` shows for a row: { games, mpg, fgm, fga, ftm, fta, stats },
// or null in the Actual view for a player who has not played. An Actual percentage with
// no attempts behind it is null too.
export function lineFor(row, view) {
  if (view === ACTUAL) return row.actual ?? null
  return {
    games: row.live_games, mpg: row.mpg,
    fgm: row.fgm, fga: row.fga, ftm: row.ftm, fta: row.fta,
    stats: row.stats,
  }
}

// Which way each compared column is better, and how it is rounded on screen: a tie as
// shown is a tie, so 12.31 and 12.34 (both "12.3") are not a best and a worst. Rank,
// projected GP and value are the model's, so the Actual view does not mark them.
function compareColumns(categories, view) {
  const projection = view !== ACTUAL
  const line = (row) => lineFor(row, view)
  return [
    ...(projection ? [
      { key: 'rank', get: (r) => r.rank, lower: true },
      { key: 'gp', get: (r) => r.gp },
    ] : []),
    { key: 'mpg', get: (r) => (line(r) ? round(line(r).mpg, 1) : null) },
    ...categories.map((c) => ({
      key: `stat:${c.key}`,
      get: (r) => {
        const value = line(r)?.stats[c.key]
        if (value == null) return null
        return round(c.kind === 'percentage' ? value * 100 : value, 1)
      },
      lower: c.lower_is_better,
    })),
    ...(projection ? [{ key: 'value', get: (r) => round(r.value, 2) }] : []),
  ]
}

// column key -> person_id -> 'best' | 'worst' | '' over the compared rows. A column where
// everyone is equal, or where fewer than two players have a number, has no entry; a
// player with no number in a marked column gets ''.
export function compareTones(rows, categories, view = PROJECTION) {
  const tones = {}
  if (rows.length < 2) return tones
  for (const column of compareColumns(categories, view)) {
    const values = rows.map(column.get)
    const known = values.filter((v) => v != null)
    if (known.length < 2) continue
    const high = Math.max(...known)
    const low = Math.min(...known)
    if (high === low) continue
    const [best, worst] = column.lower ? [low, high] : [high, low]
    tones[column.key] = Object.fromEntries(rows.map((row, i) => [
      row.person_id, values[i] === best ? 'best' : values[i] === worst ? 'worst' : '',
    ]))
  }
  return tones
}

function round(value, digits) {
  const scale = 10 ** digits
  return Math.round(value * scale) / scale
}
