import { useState } from 'react'
import * as api from './api'

// IMPORT DRAFT: start this league from the draft helper's export file.
//
// Two steps, always. Choosing the file runs a DRY RUN -- the backend validates the whole
// bundle against its own league and says what it would do -- and only the second click
// writes. Importing replaces this league's rosters and settings, so when there are rosters
// to replace the button says how many, in words, and the backend refuses unless the
// request says `replace`. Whatever is replaced is copied to the season store's backups/.

export default function ImportDraft({ picksMade, onClose, onImported }) {
  const [bundle, setBundle] = useState(null)
  const [preview, setPreview] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function choose(event) {
    const file = event.target.files?.[0]
    setError('')
    setPreview(null)
    setBundle(null)
    if (!file) return
    setBusy(true)
    try {
      let parsed
      try {
        parsed = JSON.parse(await file.text())
      } catch {
        throw new Error(`${file.name} is not JSON; choose the file the draft helper's Export saved`)
      }
      const out = await api.importHandoff(parsed, { dryRun: true })
      setBundle(parsed)
      setPreview(out.preview)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  async function confirm() {
    setBusy(true)
    try {
      const out = await api.importHandoff(bundle, { replace: preview.replaces > 0 })
      onImported(out)
    } catch (e) {
      setError(e.message)
      setBusy(false)
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h2>Import a draft</h2>
        <p className="note">
          Choose the file saved by the draft helper’s <strong>Export to season</strong>.
          This league takes its teams, settings and rosters from it.
        </p>
        <input type="file" accept=".json,application/json" onChange={choose} disabled={busy} />
        {error && <div className="error">{error}</div>}
        {preview && (
          <>
            <dl className="summary">
              <dt>League</dt>
              <dd>{preview.teams} teams · {preview.roster_spots} spots · ${preview.budget}</dd>
              <dt>Picks</dt><dd>{preview.picks} of {preview.slots}</dd>
              <dt>Spent</dt><dd>${preview.spent}</dd>
              <dt>Your team</dt><dd>{preview.my_team}</dd>
              <dt>Exported</dt><dd>{preview.exported_at && new Date(preview.exported_at).toLocaleString()}</dd>
              <dt>Projections</dt><dd>{preview.projections}</dd>
            </dl>
            {preview.short_teams.length > 0 && (
              <p className="warn">
                Short a player: {preview.short_teams.join(', ')}. Their empty spots are
                modelled as waiver-wire stand-ins.
              </p>
            )}
            {preview.notes.map((note) => <p key={note} className="warn">{note}</p>)}
            {preview.replaces > 0 && (
              <p className="warn">
                <strong>This replaces the current league</strong> and its{' '}
                {preview.replaces} roster entries. A copy is kept in the season store’s
                backups folder.
              </p>
            )}
          </>
        )}
        <div className="modal-actions">
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
          <button type="button" disabled={!preview || busy} onClick={confirm}>
            {preview?.replaces > 0 ? `Replace ${preview.replaces} entries` : 'Start the league'}
          </button>
        </div>
        {picksMade > 0 && !preview && (
          <p className="dim">This league already has {picksMade} roster entries.</p>
        )}
      </div>
    </div>
  )
}
