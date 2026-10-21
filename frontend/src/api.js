// The thin fetch layer. Section 15: component state plus this, no state library.
//
// Every mutation returns the FULL snapshot, so the caller's job is always the same --
// hand the result to setState and let one render happen. That is the whole reason
// there is no realtime layer: submit, re-derive, re-render.

const BASE = '/api'

async function call(path, options) {
  const response = await fetch(BASE + path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  })
  if (!response.ok) {
    // Domain errors arrive as their own sentence -- "Me cannot bid $999: $100 left
    // with 8 spots to fill..." -- which is what we want on screen verbatim.
    let detail = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      if (body && body.detail) detail = body.detail
    } catch {
      /* a non-JSON failure keeps the status line */
    }
    throw new Error(detail)
  }
  return response.json()
}

const post = (path, body) =>
  call(path, { method: 'POST', body: JSON.stringify(body || {}) })

export const getSnapshot = (locked = []) =>
  call(`/snapshot?locked=${encodeURIComponent(locked.join(','))}`)

export const purchase = (person_id, team, price) =>
  post('/purchase', { person_id, team, price })

export const preview = (person_id, team, price) =>
  post('/preview', { person_id, team, price })

export const undo = () => post('/undo')
export const editPick = (body) => post('/edit', body)
export const deletePick = (event_id) => post('/delete', { event_id })
export const saveSettings = (changes) => post('/settings', changes)
// Renaming is its own call, NOT a settings edit: the log keys rosters by name, so
// the backend has to move the team's picks in the same operation or they orphan.
export const renameTeam = (team, name) => post('/rename', { team, name })
export const exportLog = () => call('/export')

// The two post-draft tabs, on their own endpoints rather than as snapshot fields. They
// are not on the draft-day path and must not be able to slow down or break the one
// request that has to work on the night -- see the comment in api/app.py.
export const getMatchups = () => call('/matchups')
// `drop` overrides the suggested drop on a full roster; omitted, the backend suggests one.
export const getWaivers = (team, drop) => {
  const params = new URLSearchParams()
  if (team) params.set('team', team)
  if (drop != null) params.set('drop', drop)
  const query = params.toString()
  return call(`/waivers${query ? `?${query}` : ''}`)
}
export const analyseTrade = (trade) => post('/trade', trade)
// Writes nothing. A pickup is recorded by `purchase` at $0 or, with a drop, `editPick`.
export const analysePickup = (pickup) => post('/pickup', pickup)
// Analysing writes nothing; THIS records the trade on the real rosters, atomically.
export const executeTrade = (trade) => post('/trade/execute', trade)
// Several edits checked and written as one -- how a recorded trade is reversed.
export const editMany = (edits) => post('/edits', { edits })
// The frozen pre-draft board -- a file on disk, never recomputed. See api/predraft.py.
export const getPredraft = () => call('/predraft')
// The matchup simulator: lineups and each player's games for one week, then a run.
// Both write nothing. `week` is any ISO date inside the week; omitted, the current one.
export const getSimulator = (week) =>
  call(`/simulator${week ? `?week=${encodeURIComponent(week)}` : ''}`)
export const simulate = (body) => post('/simulate', body)
// Every real pairing of one ESPN matchup period, from its current score. Writes nothing.
export const simulateWeek = (week, runs) => post('/simulate/week', { week, runs })

// The ESPN roster sync (docs/espn-integration.md). Its own calls, never part of the
// snapshot: a dead cookie or an ESPN outage must cost the sync and nothing else. Only
// `espnSync` and `espnLeague` actually reach ESPN; the rest read and write the link.
export const getEspn = () => call('/espn')
export const saveEspn = (changes) => post('/espn/config', changes)
export const espnLeague = () => post('/espn/league')
// `apply: null` follows the saved auto-apply setting; true is the Apply button.
export const espnSync = (apply = null) => post('/espn/sync', { apply })
// `person_id: null` answers "he is not anyone in the projections".
export const espnResolve = (espn_player_id, person_id) =>
  post('/espn/resolve', { espn_player_id, person_id })
export const espnAdopt = () => post('/espn/adopt')
