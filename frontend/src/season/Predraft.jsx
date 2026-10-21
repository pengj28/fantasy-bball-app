import { useEffect, useState } from 'react'
import * as api from './api'
import Board from '../shared/Board'

// The Pre-draft tab: the Draft tab's board exactly as it looked at pick 0, frozen.
//
// THE SAME COMPONENT, NOT A COPY OF IT. The Draft tab's board after the auction is the
// leftovers -- every drafted player gone. This renders the real `Board` over a snapshot
// that backend/scripts/freeze_predraft.py took ONCE at an empty draft, from the
// projections file that was live during the auction, so the columns, chips, walk-aways
// and order are the ones the room was bidding against. A projections refresh or a
// settings edit cannot change it -- re-running the script is the only thing that does.
//
// READ-ONLY. On the Draft tab clicking a row stages it in the bid entry; there is no
// auction here, so a click does nothing. It fetches once, on its own, so a failure here
// cannot blank the draft screen.

const ignore = () => {}

export default function Predraft() {
  const [frozen, setFrozen] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let live = true
    api.getPredraft()
      .then((next) => { if (live) setFrozen(next) })
      .catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [])

  if (error) return <div className="tab-body"><div className="error">{error}</div></div>
  if (!frozen) return <div className="tab-body dim">Loading the frozen board…</div>

  const collapsed = frozen.board.filter((r) => r.max_bid != null && r.max_bid <= 0).length
  return (
    <div className="predraft-layout">
      <p className="note predraft-note">
        <strong>Frozen at pick 0.</strong> The Draft tab’s board as it stood before the
        first bid — {frozen.settings.teams}×{frozen.settings.roster_spots}, $
        {frozen.settings.budget}, from <code>{frozen.source}</code>, frozen{' '}
        {frozen.frozen_at?.slice(0, 10)}. Refreshing projections never changes this page.
      </p>
      <Board rows={frozen.board} onStage={ignore} categories={frozen.categories} />
      <footer className="caveat">
        <strong>Walk-away price, not a bidding policy.</strong> It is the price at which
        this player stops being worth it to you — in an ascending auction you stop there,
        you do not open there.
        {collapsed > 0 && (
          <> <strong>A “—” is no signal, not a zero.</strong> {collapsed} of{' '}
          {frozen.wtp_curves} curves came back flat, so those players have no walk-away
          figure at all — use market price for them rather than reading the blank as
          “worth nothing”.</>
        )}
      </footer>
    </div>
  )
}
