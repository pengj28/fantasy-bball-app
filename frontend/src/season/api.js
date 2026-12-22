// The season helper's calls: the shared ledger, plus every post-draft tool.
//
// Each analysis tab has its own endpoint rather than a field in one big payload, so one
// failing -- or being slow -- never blanks another.
import { call, post } from '../shared/api'

export * from '../shared/api'

// Every roster, the league's settings and the history. What every roster write returns.
export const getLeague = () => call('/league')

// Start the league from a draft helper export. `dry_run` validates and summarises only;
// `replace` must be true to import over a league that already has rosters.
export const importHandoff = (bundle, { dryRun = false, replace = false } = {}) =>
  post('/handoff', { bundle, dry_run: dryRun, replace })

// `fullStrength` scores the board with every IR player back, over-full rosters cut to
// their best seven.
export const getMatchups = (fullStrength = false) =>
  call(`/matchups${fullStrength ? '?full_strength=true' : ''}`)
// ESPN's divisions, records and the projected playoff bracket, for the bottom of the
// League Board. { configured: false } with no league linked. Cached a few minutes by the
// backend; the bracket's probabilities are worked out on the page from the board's grid.
export const getStandings = () => call('/standings')
// Whether the stats are the saved projections updated with this season's games, and
// through which day. Reads only; the backend refetches the game logs by itself.
export const getProjections = () => call('/projections')
// `drop` overrides the suggested drop on a full roster; omitted, the backend suggests one.
export const getWaivers = (team, drop) => {
  const params = new URLSearchParams()
  if (team) params.set('team', team)
  if (drop != null) params.set('drop', drop)
  const query = params.toString()
  return call(`/waivers${query ? `?${query}` : ''}`)
}
// The same wire scored on one ESPN period's matchup: the real opponent, the banked
// score and everybody's games left. `drop` is a rostered player or an open slot's
// stand-in; omitted, the backend picks. `week` is any ISO date in the period, this one
// or a later one; omitted, the current one.
export const getWeekWaivers = (team, drop, week) => {
  const params = new URLSearchParams()
  if (team) params.set('team', team)
  if (drop != null) params.set('drop', drop)
  if (week) params.set('week', week)
  const query = params.toString()
  return call(`/waivers/week${query ? `?${query}` : ''}`)
}
// The matchups the wire can be scored on: this week's and every later one, as
// { weeks: [{ week, period, label, current }], note }.
export const getWaiverWeeks = () => call('/waivers/weeks')
export const analyseTrade = (trade) => post('/trade', trade)
// Writes nothing. A pickup is recorded by `purchase` at $0 or, with a drop, `editPick`.
export const analysePickup = (pickup) => post('/pickup', pickup)
// Analysing writes nothing; THIS records the trade on the real rosters, atomically.
export const executeTrade = (trade) => post('/trade/execute', trade)
// The Player Stats tab: every player's live per-game line, ranked, with his owner and
// his preseason rank. Reads only.
export const getPlayers = () => call('/players')
// Every projected player's name, NBA team and positions, best first, for the Trades
// tab's search. No owner: the page reads that off the rosters it already has.
export const getPool = () => call('/pool')
// The frozen pre-draft board -- a file the draft handoff brought, never recomputed. No
// tab shows it any more; the Rosters tab reads its prices as "board $".
export const getPredraft = () => call('/predraft')
// The matchup simulator: lineups and each player's games for one week, then a run.
// Both write nothing. `week` is any ISO date inside the week; omitted, the current one.
export const getSimulator = (week) =>
  call(`/simulator${week ? `?week=${encodeURIComponent(week)}` : ''}`)
export const simulate = (body) => post('/simulate', body)
// Every real pairing of one ESPN matchup period, from its current score. Writes nothing.
export const simulateWeek = (week, runs) => post('/simulate/week', { week, runs })

// The ESPN roster sync (docs/espn-integration.md). Its own calls: a dead cookie or an
// ESPN outage must cost the sync and nothing else. Only `espnSync` and `espnLeague`
// actually reach ESPN; the rest read and write the link.
export const getEspn = () => call('/espn')
export const saveEspn = (changes) => post('/espn/config', changes)
export const espnLeague = () => post('/espn/league')
// `apply: null` follows the saved auto-apply setting; true is the Apply button.
export const espnSync = (apply = null) => post('/espn/sync', { apply })
// `person_id: null` answers "he is not anyone in the projections".
export const espnResolve = (espn_player_id, person_id) =>
  post('/espn/resolve', { espn_player_id, person_id })
export const espnAdopt = () => post('/espn/adopt')
// ESPN's OUT / DAY_TO_DAY / ... designations, { players: { person_id: status }, fetched,
// error }, for the tags beside names. Cached a few minutes by the backend.
export const getInjuries = () => call('/injuries')
