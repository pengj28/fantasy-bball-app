// Accent folding, applied to BOTH sides of every name comparison.
//
// Landmine 15. Hashtag transliterates inconsistently -- it keeps umlauts and acutes
// but strips carons and cedillas, so the pool holds "Alperen Sengün", "Vít Krejcí"
// and a plain "Nikola Jokic" all at once. Neither side of a comparison can be assumed
// to be the accented one, and several of the players this affects are first-rounders.
// Typing "jokic" and getting no rows is a guaranteed mid-auction fumble.
//
// This mirrors `backend/fbb/projections/identity.py::normalize_name`, minus the
// generational-suffix stripping: the backend drops a trailing "Jr" so that two data
// sources agree on who a player is, but a human typing "jaren jackson jr" into a
// search box means it as a search term, and dropping it would stop it matching.

export function fold(text) {
  return (text || '')
    .normalize('NFKD')
    // Every Unicode combining mark, not just the Latin-1 range: the pool contains
    // Turkish, Czech and Serbian spellings.
    .replace(/\p{M}/gu, '')
    .toLowerCase()
    .replace(/[.'’]/g, '')
    .replace(/-/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

// Matches on any word boundary, not just the start of the string, so "giannis" and
// "antetokounmpo" both find the same row -- in an auction you hear the name the
// caller happens to use.
export function matches(name, query) {
  const folded = fold(name)
  const needle = fold(query)
  if (!needle) return false
  if (folded.startsWith(needle)) return true
  return folded.split(' ').some((token) => token.startsWith(needle))
}

// Ranks a prefix hit on the whole name above one on a later token, so typing "ja"
// surfaces "Jalen Johnson" before "Kawhi Leonard" would ever appear for "le".
export function rank(name, query) {
  const folded = fold(name)
  const needle = fold(query)
  if (folded.startsWith(needle)) return 0
  const tokens = folded.split(' ')
  for (let i = 0; i < tokens.length; i += 1) {
    if (tokens[i].startsWith(needle)) return i + 1
  }
  return 99
}
