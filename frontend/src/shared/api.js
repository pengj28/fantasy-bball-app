// The thin fetch layer both apps share. Section 15: component state plus this, no state
// library.
//
// Each app talks to its OWN backend, on its own port, at the same relative `/api` -- the
// draft helper to `draft_app.py`, the season helper to `season_app.py`. So these calls are
// the routes both backends have (`api/common.py`): the roster ledger, settings and backup.
// Each app's own `api.js` adds the rest.
//
// Every mutation returns the app's whole view -- the draft snapshot, or the season's
// league view -- so the caller's job is always the same: hand it to setState.

const BASE = '/api'

export async function call(path, options) {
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

export const post = (path, body) =>
  call(path, { method: 'POST', body: JSON.stringify(body || {}) })

// An auction purchase in the draft helper; a $0 signing in the season helper.
export const purchase = (person_id, team, price) =>
  post('/purchase', { person_id, team, price })
export const undo = () => post('/undo')
export const editPick = (body) => post('/edit', body)
export const deletePick = (event_id) => post('/delete', { event_id })
// Several edits checked and written as one -- how a recorded trade is reversed.
export const editMany = (edits) => post('/edits', { edits })
export const saveSettings = (changes) => post('/settings', changes)
// Renaming is its own call, NOT a settings edit: the log keys rosters by name, so
// the backend has to move the team's picks in the same operation or they orphan.
export const renameTeam = (team, name) => post('/rename', { team, name })
export const exportLog = () => call('/export')

// Hand a JSON payload to the browser as a file download.
export function download(filename, payload) {
  const blob = new Blob([JSON.stringify(payload, null, 1)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}
