// The bracket arithmetic (bracket.js). Run with `npm test`.
//
// The fixture is this league's shape: ten seeds, six byes, four rounds, as
// `espn/standings.bracket_rounds(10)` builds it.

import test from 'node:test'
import assert from 'node:assert/strict'
import { advancement, reachable, resolve, toggle } from './bracket.js'

const ROUNDS = [
  { matches: [
    { id: 'r1m0', slots: [{ seed: 8 }, { seed: 9 }] },
    { id: 'r1m1', slots: [{ seed: 7 }, { seed: 10 }] },
  ] },
  { matches: [
    { id: 'r2m0', slots: [{ seed: 1 }, { from: 'r1m0' }] },
    { id: 'r2m1', slots: [{ seed: 4 }, { seed: 5 }] },
    { id: 'r2m2', slots: [{ seed: 2 }, { from: 'r1m1' }] },
    { id: 'r2m3', slots: [{ seed: 3 }, { seed: 6 }] },
  ] },
  { matches: [
    { id: 'r3m0', slots: [{ from: 'r2m0' }, { from: 'r2m1' }] },
    { id: 'r3m1', slots: [{ from: 'r2m2' }, { from: 'r2m3' }] },
  ] },
  { matches: [{ id: 'r4m0', slots: [{ from: 'r3m0' }, { from: 'r3m1' }] }] },
]
const SEEDS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]

// A strength model where the better seed wins in proportion: P(a beats b) = b / (a + b).
const beats = (a, b) => b / (a + b)
const close = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-12,
  `${actual} != ${expected}`)
const total = (dist) => Object.values(dist).reduce((s, x) => s + x, 0)

test('every match winner distribution sums to one', () => {
  const { matches, champion } = resolve(ROUNDS, beats)
  for (const match of Object.values(matches)) close(total(match.win), 1)
  close(total(champion), 1)
})

test('a determined matchup is one grid cell', () => {
  const { matches } = resolve(ROUNDS, beats)
  close(matches.r1m0.win[8], 9 / 17)
  close(matches.r2m1.win[4], 5 / 9)
})

test('an undetermined slot weighs each possible opponent by its chance of arriving', () => {
  const { matches } = resolve(ROUNDS, beats)
  const p8 = 9 / 17
  close(matches.r2m0.win[1], p8 * beats(1, 8) + (1 - p8) * beats(1, 9))
})

test('a pick makes the winner certain and later rounds recompute from it', () => {
  const picks = { r1m0: 9 }
  const { matches } = resolve(ROUNDS, beats, picks)
  assert.deepEqual(matches.r1m0.win, { 9: 1 })
  close(matches.r2m0.win[1], beats(1, 9))
  assert.equal(matches.r2m0.win[8], undefined)
})

test('picking a team deep in the bracket picks it on the way there too', () => {
  const picks = toggle(ROUNDS, {}, 'r4m0', 10)
  assert.deepEqual(picks, { r4m0: 10, r3m1: 10, r2m2: 10, r1m1: 10 })
  const { champion } = resolve(ROUNDS, beats, picks)
  assert.deepEqual(champion, { 10: 1 })
})

test('clicking a pick again clears it and every later pick that relied on it', () => {
  let picks = toggle(ROUNDS, {}, 'r3m0', 9)
  assert.deepEqual(picks, { r3m0: 9, r2m0: 9, r1m0: 9 })
  picks = toggle(ROUNDS, picks, 'r1m0', 9)
  assert.deepEqual(picks, {})
})

test('changing an early pick drops the later picks it made impossible', () => {
  let picks = toggle(ROUNDS, {}, 'r2m0', 8)       // 8 beats 9, then beats 1
  picks = toggle(ROUNDS, picks, 'r1m0', 9)        // now 9 beats 8
  assert.deepEqual(picks, { r1m0: 9 })
})

test('an ESPN result is locked and cannot be picked over', () => {
  const rounds = structuredClone(ROUNDS)
  rounds[0].matches[0].winner = 9
  const { matches } = resolve(rounds, beats, { r1m0: 8 })
  assert.deepEqual(matches.r1m0.win, { 9: 1 })
  assert.equal(matches.r1m0.locked, true)
})

test('an unknown pairing counts as a coin flip and is flagged', () => {
  const { matches, unknown } = resolve(ROUNDS, (a, b) => (a === 7 ? null : beats(a, b)))
  close(matches.r1m1.win[7], 0.5)
  assert.equal(unknown, true)
})

test('advancement: byes win round one, and the last column is the title odds', () => {
  const resolved = resolve(ROUNDS, beats)
  const odds = advancement(ROUNDS, resolved, SEEDS)
  assert.equal(odds[1][0], 1)
  close(odds[8][0], 9 / 17)
  close(odds[1][3], resolved.champion[1])
  close(SEEDS.reduce((s, seed) => s + odds[seed][3], 0), 1)
  for (const seed of SEEDS) {
    for (let r = 1; r < 4; r += 1) assert.ok(odds[seed][r] <= odds[seed][r - 1] + 1e-12)
  }
})

test('reachable lists who can ever get to each match', () => {
  const can = reachable(ROUNDS)
  assert.deepEqual([...can.r2m0].sort((a, b) => a - b), [1, 8, 9])
  assert.equal(can.r4m0.size, 10)
})

test('known fills a later slot only from a decision', async () => {
  const { known } = await import('./bracket.js')
  assert.deepEqual(known(ROUNDS, {}).r2m0, [1, null])
  assert.deepEqual(known(ROUNDS, { r1m0: 9 }).r2m0, [1, 9])
  assert.deepEqual(known(ROUNDS, { r1m0: 9 }).r3m0, [null, null])
  const locked = structuredClone(ROUNDS)
  locked[0].matches[0].winner = 8
  assert.deepEqual(known(locked, {}).r2m0, [1, 8])
})

test('settle drops a pick whose opponent is no longer decided, all the way down', async () => {
  const { settle } = await import('./bracket.js')
  const picks = { r1m0: 9, r2m0: 1, r2m1: 4, r3m0: 1 }
  assert.deepEqual(settle(ROUNDS, picks), picks)
  const { r1m0, ...rest } = picks
  // Without the 8/9 winner, seed 1's round-two match has no opponent, so its pick goes,
  // and then the semifinal it fed has none either.
  assert.deepEqual(settle(ROUNDS, rest), { r2m1: 4 })
})
