// The compare panel's best / worst marks. Run with `npm test`.

import test from 'node:test'
import assert from 'node:assert/strict'
import { compareTones } from './compare.js'

const CATEGORIES = [
  { key: 'pts', kind: 'counting', lower_is_better: false },
  { key: 'tov', kind: 'counting', lower_is_better: true },
  { key: 'fg_pct', kind: 'percentage', lower_is_better: false },
]

function row(person_id, { rank, pts, tov, fg_pct, gp = 70, mpg = 30, value = 1 }) {
  return { person_id, rank, gp, mpg, value, stats: { pts, tov, fg_pct } }
}

test('one player is not a comparison', () => {
  assert.deepEqual(compareTones([row(1, { rank: 1, pts: 20, tov: 2, fg_pct: 0.5 })], CATEGORIES), {})
})

test('turnovers and rank are best when lowest', () => {
  const tones = compareTones([
    row(1, { rank: 10, pts: 25, tov: 3.5, fg_pct: 0.48 }),
    row(2, { rank: 4, pts: 18, tov: 1.2, fg_pct: 0.52 }),
    row(3, { rank: 30, pts: 21, tov: 2.0, fg_pct: 0.45 }),
  ], CATEGORIES)
  assert.deepEqual(tones['stat:pts'], { 1: 'best', 2: 'worst', 3: '' })
  assert.deepEqual(tones['stat:tov'], { 1: 'worst', 2: 'best', 3: '' })
  assert.deepEqual(tones.rank, { 1: '', 2: 'best', 3: 'worst' })
  assert.deepEqual(tones['stat:fg_pct'], { 1: '', 2: 'best', 3: 'worst' })
})

test('a tie as shown is a tie, and a column everyone shares has no marks', () => {
  const tones = compareTones([
    row(1, { rank: 1, pts: 12.31, tov: 2, fg_pct: 0.4561 }),
    row(2, { rank: 2, pts: 12.34, tov: 2, fg_pct: 0.4564 }),
  ], CATEGORIES)
  assert.equal(tones['stat:pts'], undefined)        // both read 12.3
  assert.equal(tones['stat:tov'], undefined)
  assert.equal(tones['stat:fg_pct'], undefined)     // both read 45.6
})
