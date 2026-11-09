// The compare panel's best / worst marks. Run with `npm test`.

import test from 'node:test'
import assert from 'node:assert/strict'
import { ACTUAL, PROJECTION, compareTones, lineFor } from './compare.js'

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

test('the actual view compares real lines, skips players with none, and leaves the model columns alone', () => {
  const played = (person_id, pts, tov, fg_pct) => ({
    ...row(person_id, { rank: person_id, pts: 0, tov: 0, fg_pct: 0 }),
    actual: { games: 5, mpg: 30, fgm: 5, fga: 10, ftm: 2, fta: 2, stats: { pts, tov, fg_pct } },
  })
  const tones = compareTones([
    played(1, 30, 3, 0.5),
    played(2, 20, 1, null),                      // no shots taken: no percentage
    { ...row(3, { rank: 3, pts: 25, tov: 2, fg_pct: 0.5 }), actual: null },  // not played
  ], CATEGORIES, ACTUAL)
  assert.deepEqual(tones['stat:pts'], { 1: 'best', 2: 'worst', 3: '' })
  assert.deepEqual(tones['stat:tov'], { 1: 'worst', 2: 'best', 3: '' })
  assert.equal(tones['stat:fg_pct'], undefined)    // only one player has a number
  assert.equal(tones.gp, undefined)                // projected games: not in this view
})

test("the actual view marks the actual season's own rank and value", () => {
  const withActual = (person_id, rank, value) => ({
    ...row(person_id, { rank: 100 + person_id, pts: 0, tov: 0, fg_pct: 0, value: 9 }),
    actual: { rank, value, games: 5, mpg: 30, stats: { pts: 10, tov: 1, fg_pct: 0.5 } },
  })
  const tones = compareTones([withActual(1, 40, 0.5), withActual(2, 3, 4.2)], CATEGORIES, ACTUAL)
  assert.deepEqual(tones.rank, { 1: 'worst', 2: 'best' })
  assert.deepEqual(tones.value, { 1: 'worst', 2: 'best' })
})

test('the projection line is the row itself', () => {
  const r = row(1, { rank: 1, pts: 20, tov: 2, fg_pct: 0.5 })
  assert.equal(lineFor(r, PROJECTION).stats, r.stats)
  assert.equal(lineFor(r, ACTUAL), null)
})
