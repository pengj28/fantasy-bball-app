import { useEffect, useState } from 'react'
import * as api from './api'

// EXPORT: the finished draft, as the one file that crosses to the season helper.
//
// It fetches the bundle first and shows what is in it before the download, because the
// one thing worth catching here is a draft that is not actually finished -- a team a man
// short is legal (the season fills the slot from the wire) but should be a choice, not a
// surprise. The bundle also carries the board as it stood at pick 0, which the season
// helper's Pre-draft tab and "board $" are built from; building it takes a few seconds.

export default function ExportDraft({ onClose }) {
  const [bundle, setBundle] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let live = true
    api.getHandoff()
      .then((next) => { if (live) setBundle(next) })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [])

  const summary = bundle?.summary
  const save = () => {
    const day = bundle.exported_at.slice(0, 10)
    api.download(`draft-handoff-${day}.json`, bundle)
    onClose()
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h2>Export to the season helper</h2>
        {error && <div className="error">{error}</div>}
        {!bundle && !error && <p className="dim">Freezing the pick-0 board…</p>}
        {summary && (
          <>
            <dl className="summary">
              <dt>League</dt>
              <dd>{bundle.settings.teams} teams · {bundle.settings.roster_spots} spots ·
                ${bundle.settings.budget}</dd>
              <dt>Picks</dt>
              <dd>{summary.picks} of {summary.slots}</dd>
              <dt>Spent</dt><dd>${summary.spent}</dd>
              <dt>Your team</dt><dd>{summary.my_team}</dd>
              <dt>Projections</dt><dd>{bundle.projections}</dd>
            </dl>
            {!summary.complete && (
              <p className="warn">
                {summary.slots - summary.picks} roster{' '}
                {summary.slots - summary.picks === 1 ? 'spot is' : 'spots are'} still empty.
                The season helper models an empty spot as a waiver-wire stand-in, so this
                is fine if the auction really ended that way.
              </p>
            )}
            <p className="note">
              Saves one file. In the season helper, <strong>Import draft</strong> reads
              it and starts the league from these rosters. Nothing here changes; the
              draft stays in this app.
            </p>
          </>
        )}
        <div className="modal-actions">
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
          <button type="button" disabled={!bundle} onClick={save}>Save file</button>
        </div>
      </div>
    </div>
  )
}
