// What a League Settings edit actually changed -- and nothing else.
//
// THE RULE, and it is the whole reason this file exists: diff against the BASELINE the
// form was populated from, never against the live league object.
//
// The form used to seed its state in a `useState` initialiser, which runs at mount and
// never again, and then diff that state against the CURRENT `league` prop on save. So a
// setting changed anywhere else while the modal sat open was not merely missed -- the
// stale value came back as a deliberate edit and silently overwrote the real one. It
// reverted `roster_spots` from 7 to 8 twice in one session, the second time into an
// 8-spots/7-contributors league that the backend's `validate()` accepts and that does not
// exist. Nothing errored, and the board quietly priced 160 rostered players against a real
// 140. MODEL_BRIEF section 20.24 is the entry.
//
// Diffing against the baseline means a field the operator never touched is never sent,
// whatever happened elsewhere.

//: The settings this form owns. Order is display order; labels live in the component.
export const SETTING_KEYS = [
  'teams', 'budget', 'roster_spots', 'contributors', 'ir_slots', 'min_bid',
]

//: The two settings that are not one number: which categories are scored (a list of keys)
//: and the minimum rostered at each position (a number per position).
const categoryKeys = (league) => (league.categories ?? []).map((c) => c.key)
const minimums = (league) => league.position_minimums ?? {}

//: The form's text state for a league. Numbers become strings because these are `<input>`
//: values and a controlled numeric input has to hold the operator's half-typed text.
export const settingsFormValues = (league, keys = SETTING_KEYS) => ({
  ...Object.fromEntries(keys.map((key) => [key, String(league[key])])),
  categories: categoryKeys(league),
  position_minimums: Object.fromEntries(
    Object.entries(minimums(league)).map(([pos, n]) => [pos, String(n)])),
})

//: The value-level identity of the settings this form owns.
//
// `league` arrives inside the snapshot, so it is a NEW OBJECT on every poll. Keying a
// resync on object identity would reset the form under the operator's fingers several
// times a minute; keying it on this means the form only resets when a setting genuinely
// changed somewhere else.
export const settingsSignature = (league, keys = SETTING_KEYS) =>
  JSON.stringify([
    ...keys.map((key) => league[key]), league.my_team, categoryKeys(league), minimums(league),
  ])

/**
 * The partial edit to POST: only fields that differ from `baseline`.
 *
 * An empty result is legitimate and is a no-op on the backend (`SettingsBody` requires no
 * fields), so callers do not special-case it. Unparseable input is ignored rather than
 * sent as `NaN` -- a half-deleted box is not a request to set a league to nothing.
 */
export function settingsChanges(baseline, values, myTeam, keys = SETTING_KEYS) {
  const changes = {}
  if (myTeam !== baseline.my_team) changes.my_team = myTeam
  keys.forEach((key) => {
    const parsed = parseInt(values[key], 10)
    if (Number.isFinite(parsed) && parsed !== baseline[key]) changes[key] = parsed
  })

  // Sent in the league's own category order, new ones after, so ticking a box off and on
  // again is not a change.
  const before = categoryKeys(baseline)
  const chosen = values.categories ?? before
  if (chosen.length !== before.length || chosen.some((c) => !before.includes(c))) {
    changes.categories = [
      ...before.filter((c) => chosen.includes(c)), ...chosen.filter((c) => !before.includes(c)),
    ]
  }

  // Sent whole: the backend replaces the map, it does not merge into it.
  const oldMinimums = minimums(baseline)
  const newMinimums = Object.fromEntries(Object.entries(oldMinimums).map(([pos, n]) => {
    const parsed = parseInt(values.position_minimums?.[pos], 10)
    return [pos, Number.isFinite(parsed) && parsed >= 0 ? parsed : n]
  }))
  if (Object.keys(oldMinimums).some((pos) => newMinimums[pos] !== oldMinimums[pos])) {
    changes.position_minimums = newMinimums
  }
  return changes
}
