// The draft helper's calls: the shared ledger, plus the board and the handoff export.
import { call, post } from '../shared/api'

export * from '../shared/api'

export const getSnapshot = (locked = []) =>
  call(`/snapshot?locked=${encodeURIComponent(locked.join(','))}`)

export const preview = (person_id, team, price) =>
  post('/preview', { person_id, team, price })

// The finished draft as the file the season helper imports. Writes nothing.
export const getHandoff = () => call('/handoff')
