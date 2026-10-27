// Display helpers for the two post-draft tabs. Pure functions, so they are testable
// without a DOM -- same split as fold.js.

// Colour budget, spent the same way the draft board spends it: the only thing tinted
// is the sign and the size of a number. These are --good and --bad from styles.css,
// which cannot be read from JS without a getComputedStyle round trip per cell.
const GOOD = '78, 201, 160'
const BAD = '229, 115, 107'

// Full tint at a certainty, nothing at a coin flip. 0.5 is what an even matchup
// genuinely is, so it has to read as no colour rather than as a pale version of good.
const MAX_ALPHA = 0.55

// A delta smaller than this rounds to "+0.00%" on screen. Painting those green would
// turn the fourteen bystander rows of a trade into a wall of colour that says nothing:
// their numbers move by float dust when the two teams involved barely changed. Same
// discipline as the strengths panel's neutral band and safe_zscore below it -- a named
// tolerance, drawn neutral inside it.
export const NEUTRAL_DELTA = 5e-5

export function heat(probability) {
  if (probability == null || !Number.isFinite(probability)) return 'transparent'
  const edge = Math.min(Math.abs(probability - 0.5) * 2, 1)
  return `rgba(${probability >= 0.5 ? GOOD : BAD}, ${(edge * MAX_ALPHA).toFixed(3)})`
}

export function tone(delta) {
  if (delta == null || !Number.isFinite(delta)) return ''
  if (Math.abs(delta) < NEUTRAL_DELTA) return ''
  return delta > 0 ? 'pos' : 'neg'
}

export function pct(probability, digits = 0) {
  if (probability == null || !Number.isFinite(probability)) return '—'
  return `${(probability * 100).toFixed(digits)}%`
}

export function signedPct(delta, digits = 2) {
  if (delta == null || !Number.isFinite(delta)) return '—'
  if (Math.abs(delta) < NEUTRAL_DELTA) return '0.00'
  const value = (delta * 100).toFixed(digits)
  return delta > 0 ? `+${value}` : value
}

// A per-game stat line: percentages as .512, counting stats to one decimal. Shared by
// the two tables that put raw projections side by side, the pickup and trade analyzers.
const PERCENT = new Set(['fg_pct', 'ft_pct'])

export function stat(category, value) {
  if (value == null || !Number.isFinite(value)) return '—'
  return PERCENT.has(category) ? value.toFixed(3).replace(/^0/, '') : value.toFixed(1)
}

export function signedStat(category, delta) {
  if (delta == null || !Number.isFinite(delta)) return '—'
  const text = stat(category, Math.abs(delta))
  return `${delta > 0 ? '+' : delta < 0 ? '−' : ''}${text}`
}

// Sixteen team names across a grid header, where the full name does not fit. "Team 12"
// is the default naming, so it collapses to "T12"; anything the human renamed keeps as
// much of its own name as fits, because they chose it to be recognisable.
export function shortName(name) {
  const numbered = /^Team (\d+)$/.exec(name)
  if (numbered) return `T${numbered[1]}`
  return name.length <= 4 ? name : name.slice(0, 4)
}
