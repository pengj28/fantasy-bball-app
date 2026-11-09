// The Player stats compare panel's best / worst marks. Pure, so it is tested without a DOM.

// Which way each compared column is better, and how it is rounded on screen: a tie as
// shown is a tie, so 12.31 and 12.34 (both "12.3") are not a best and a worst.
function compareColumns(categories) {
  return [
    { key: 'rank', get: (r) => r.rank, lower: true },
    { key: 'gp', get: (r) => r.gp },
    { key: 'mpg', get: (r) => round(r.mpg, 1) },
    ...categories.map((c) => ({
      key: `stat:${c.key}`,
      get: (r) => round(c.kind === 'percentage' ? r.stats[c.key] * 100 : r.stats[c.key], 1),
      lower: c.lower_is_better,
    })),
    { key: 'value', get: (r) => round(r.value, 2) },
  ]
}

// column key -> person_id -> 'best' | 'worst' | '' over the compared rows. A column where
// everyone is equal, or a comparison of one, has no entry.
export function compareTones(rows, categories) {
  const tones = {}
  if (rows.length < 2) return tones
  for (const column of compareColumns(categories)) {
    const values = rows.map(column.get)
    const high = Math.max(...values)
    const low = Math.min(...values)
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
