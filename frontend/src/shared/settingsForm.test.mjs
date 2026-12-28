import assert from 'node:assert/strict'
import test from 'node:test'
import {
  SETTING_KEYS, settingsChanges, settingsFormValues, settingsSignature,
} from './settingsForm.js'

// The live league, as the snapshot delivers it.
const league = (over = {}) => ({
  teams: 20, budget: 200, roster_spots: 7, contributors: 7, min_bid: 1,
  my_team: 'My Team',
  team_names: ['My Team', 'Hook Shots'],
  ...over,
})

test('an untouched form sends nothing at all', () => {
  const live = league()
  assert.deepEqual(settingsChanges(live, settingsFormValues(live), live.my_team), {})
})

test('a field the operator actually edited is sent', () => {
  const live = league()
  const values = { ...settingsFormValues(live), budget: '250' }
  assert.deepEqual(settingsChanges(live, values, live.my_team), { budget: 250 })
})

test('REGRESSION: a setting changed elsewhere is not resurrected', () => {
  // The bug, exactly as it happened. The modal was opened while the league still said
  // eight roster spots, so the form holds "8". The league was then corrected to seven
  // somewhere else -- the backend, another tab, a script. The operator edits nothing in
  // this form and saves.
  //
  // The baseline is what the form was POPULATED from, which is the eight-spot league.
  // Nothing in the form differs from it, so nothing is sent and the correction survives.
  const opened = league({ roster_spots: 8, contributors: 8 })
  const values = settingsFormValues(opened)          // {..., roster_spots: '8'}

  const changes = settingsChanges(opened, values, opened.my_team)
  assert.deepEqual(changes, {}, 'an untouched form must not write anything')
  assert.ok(!('roster_spots' in changes), 'roster_spots must not be resurrected')

  // And this is what the OLD code did: it diffed the same stale form against the CURRENT
  // league, so the dead value came back as a deliberate edit. Kept as an executable record
  // of the defect, so this test cannot rot into one that passes for the wrong reason.
  const corrected = league({ roster_spots: 7, contributors: 7 })
  const oldBehaviour = settingsChanges(corrected, values, corrected.my_team)
  assert.deepEqual(oldBehaviour, { roster_spots: 8, contributors: 8 },
    'diffing against the live league is what sent the dead value back')
})

test('REGRESSION: the incoherent league the second clobber produced', () => {
  // The second corruption was worse than the first because it was PARTIAL. The form held
  // roster_spots "8" and contributors "7"; contributors matched the live league so it was
  // not sent, and roster_spots was -- producing 8 spots with 7 contributors. That passes
  // the backend's `validate()` (contributors <= roster_spots) and is not a real league.
  const live = league({ roster_spots: 7, contributors: 7 })
  const stale = { ...settingsFormValues(live), roster_spots: '8' }

  assert.deepEqual(settingsChanges(live, stale, live.my_team), { roster_spots: 8 },
    'a form that really does say 8 still sends 8 -- the guard is the baseline, not a veto')

  // With the baseline being the league the form was populated from, the same stale value
  // is simply not a change.
  const opened = league({ roster_spots: 8, contributors: 7 })
  assert.deepEqual(settingsChanges(opened, settingsFormValues(opened), opened.my_team), {})
})

test('my_team is sent only when it changed', () => {
  const live = league()
  const values = settingsFormValues(live)
  assert.deepEqual(settingsChanges(live, values, 'Hook Shots'), { my_team: 'Hook Shots' })
  assert.deepEqual(settingsChanges(live, values, live.my_team), {})
})

test('half-typed input is ignored rather than sent as NaN', () => {
  const live = league()
  for (const junk of ['', '-', 'abc']) {
    const values = { ...settingsFormValues(live), teams: junk }
    assert.deepEqual(settingsChanges(live, values, live.my_team), {},
      `"${junk}" must not reach the backend`)
  }
})

test('the signature ignores object identity and tracks values', () => {
  // Two separate objects with the same settings must compare equal, or the form resets on
  // every snapshot poll.
  assert.equal(settingsSignature(league()), settingsSignature(league()))
  // A field this form does not own must not trigger a resync either.
  assert.equal(settingsSignature(league()),
    settingsSignature(league({ team_names: ['a', 'b', 'c'] })))
  // Every field it does own must.
  for (const key of SETTING_KEYS) {
    assert.notEqual(settingsSignature(league()),
      settingsSignature(league({ [key]: 99 })), `${key} must move the signature`)
  }
  assert.notEqual(settingsSignature(league()),
    settingsSignature(league({ my_team: 'Hook Shots' })))
})

const cats = (...keys) => keys.map((key) => ({ key, label: key.toUpperCase() }))

test('categories are sent only when the set changed, in the league\'s order', () => {
  const live = league({ categories: cats('pts', 'reb', 'ast') })
  const values = settingsFormValues(live)
  // Unticked and ticked again: same set, different order.
  assert.deepEqual(
    settingsChanges(live, { ...values, categories: ['reb', 'ast', 'pts'] }, live.my_team), {})
  assert.deepEqual(
    settingsChanges(live, { ...values, categories: ['stl', 'ast', 'pts'] }, live.my_team),
    { categories: ['pts', 'ast', 'stl'] })
})

test('position minimums are sent whole, and junk keeps the old number', () => {
  const live = league({ position_minimums: { PG: 1, C: 1 } })
  const values = settingsFormValues(live)
  assert.deepEqual(settingsChanges(live, values, live.my_team), {})
  assert.deepEqual(
    settingsChanges(live, { ...values, position_minimums: { PG: '', C: '2' } }, live.my_team),
    { position_minimums: { PG: 1, C: 2 } })
})
