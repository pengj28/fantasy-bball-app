import assert from 'node:assert/strict'
import test from 'node:test'
import { heat, pct, shortName, signedPct, tone } from './format.js'

test('an even matchup is drawn as no colour at all', () => {
  // 0.5 is a genuine coin flip, not a weak win. The league board is a wall of 0.5 at
  // pick 0, and tinting it would invent sixteen readings out of nothing.
  assert.match(heat(0.5), /, 0\.000\)$/)
})

test('heat picks the side of the coin flip it is on', () => {
  assert.match(heat(0.9), /^rgba\(78, 201, 160,/)
  assert.match(heat(0.1), /^rgba\(229, 115, 107,/)
})

test('the diagonal has no colour and no number', () => {
  assert.equal(heat(null), 'transparent')
  assert.equal(pct(null), '—')
  assert.equal(signedPct(null), '—')
})

test('a delta that rounds to zero is drawn neutral', () => {
  // The fourteen teams not in a trade move by float dust. A wall of green that says
  // "+0.00" is worse than no colour, because it reads as fourteen small wins.
  assert.equal(tone(1e-9), '')
  assert.equal(signedPct(1e-9), '0.00')
  assert.equal(tone(0.004), 'pos')
  assert.equal(tone(-0.004), 'neg')
})

test('a real delta keeps its sign', () => {
  assert.equal(signedPct(0.0123), '+1.23')
  assert.equal(signedPct(-0.0123), '-1.23')
})

test('default team names collapse, renamed ones keep their own letters', () => {
  assert.equal(shortName('Team 12'), 'T12')
  assert.equal(shortName('Me'), 'Me')
  assert.equal(shortName('The Dunk Dynasty'), 'The ')
})
