// Landmine 15 on the frontend side. Run with `npm test` (node's built-in runner --
// no test framework, because one assertion file does not justify a dependency).
//
// The cases are real spellings taken from the live pool. They matter because Hashtag
// transliterates INCONSISTENTLY: it keeps umlauts and acutes but strips carons and
// cedillas, so the same file holds "Alperen Sengün" and a plain "Nikola Jokic". Neither
// side of a comparison can be assumed to be the accented one, which is why both
// directions are tested.

import test from 'node:test'
import assert from 'node:assert/strict'
import { fold, matches, rank } from './fold.js'

const POOL = [
  'Alperen Sengün', 'Moussa Diabaté', 'Dennis Schröder', 'Tidjane Salaün',
  'Vít Krejcí', 'Pacôme Dadiet', 'Hugo González', 'Nolan Traoré',
  'Nikola Jokic', 'Luka Doncic', 'Shai Gilgeous-Alexander',
  'Jaren Jackson Jr.', "De'Aaron Fox", 'Giannis Antetokounmpo',
]

const find = (query) => POOL.filter((name) => matches(name, query))

test('an unaccented query finds the accented spelling', () => {
  for (const [query, expected] of [
    ['sengun', 'Alperen Sengün'],
    ['diabate', 'Moussa Diabaté'],
    ['schroder', 'Dennis Schröder'],
    ['salaun', 'Tidjane Salaün'],
    ['krejci', 'Vít Krejcí'],
    ['gonzalez', 'Hugo González'],
    ['traore', 'Nolan Traoré'],
  ]) {
    assert.ok(find(query).includes(expected), `${query} should find ${expected}`)
  }
})

test('an accented query finds the pool\'s unaccented spelling', () => {
  // The direction that is easy to forget. Hashtag ships a bare "Nikola Jokic", so a
  // user who types the name properly must still land on the row.
  assert.ok(find('jokić').includes('Nikola Jokic'))
  assert.ok(find('sengün').includes('Alperen Sengün'))
})

test('any word in the name matches, not just the first', () => {
  // In an auction you hear whichever name the caller uses.
  assert.ok(find('gilgeous').includes('Shai Gilgeous-Alexander'))
  assert.ok(find('alexander').includes('Shai Gilgeous-Alexander'))
})

test('punctuation and hyphens do not block a match', () => {
  assert.ok(find('deaaron').includes("De'Aaron Fox"))
  assert.equal(fold("De'Aaron Fox"), 'deaaron fox')
  assert.equal(fold('Shai Gilgeous-Alexander'), 'shai gilgeous alexander')
})

test('a generational suffix is searchable, unlike in the backend', () => {
  // `identity.py::normalize_name` strips a trailing "Jr" so two data sources agree on
  // who a player is. A human typing it into a search box means it as a search term.
  assert.ok(find('jr').includes('Jaren Jackson Jr.'))
})

test('a whole-name prefix outranks a later-token prefix', () => {
  assert.equal(rank('Jalen Johnson', 'ja'), 0)
  assert.ok(rank('Kawhi Leonard', 'le') > 0)
})

test('an empty query matches nothing', () => {
  assert.deepEqual(find(''), [])
  assert.deepEqual(find('   '), [])
})
