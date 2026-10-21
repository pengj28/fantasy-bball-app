import { useCallback, useEffect, useState } from 'react'
import * as api from './api'
import Board from '../shared/Board'
import Rosters from '../shared/Rosters'
import Settings from '../shared/Settings'
import EntryBar from './EntryBar'
import ExportDraft from './ExportDraft'
import SidePanel from './SidePanel'
import TeamPanel from './TeamPanel'

// THE DRAFT HELPER. One screen, one snapshot, component state only (section 15). Every
// mutation returns the whole new view, so there is exactly one setState in the app and no
// cache to keep coherent with the server.
//
// TWO TABS, AND THAT IS THE WHOLE APP. Everything that happens after the auction --
// waivers, the league board, trades, the matchup sim, ESPN -- is the season helper, a
// separate app with its own backend and its own store. When the auction is over, Export
// hands the result over as one file. Nothing the season does can blank this screen, and
// running next year's draft here cannot touch this year's league there.
//
// Switching tabs mid-auction is the one thing you cannot afford, which is why the roster,
// budget and coverage a "My Team" tab would hold stay in this screen's sidebar. "Rosters"
// is the room's bookkeeping, for the moment a price was misheard or a lot was recorded
// against the wrong team -- exactly when you need every roster at once.

const TABS = [
  ['draft', 'Draft'],
  ['rosters', 'Rosters'],
]

export default function DraftApp() {
  const [snap, setSnap] = useState(null)
  const [staged, setStaged] = useState(null)
  const [locked, setLocked] = useState([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [showSettings, setShowSettings] = useState(false)
  const [showExport, setShowExport] = useState(false)
  const [previewOf, setPreviewOf] = useState(null)
  const [tab, setTab] = useState('draft')

  // Any call that returns a snapshot funnels through here: one place that sets the
  // view, one place that turns a domain error into a string on screen.
  const run = useCallback(async (thunk) => {
    setBusy(true)
    try {
      const next = await thunk()
      setSnap(next)
      setError('')
      return true
    } catch (e) {
      setError(e.message)
      return false
    } finally {
      setBusy(false)
    }
  }, [])

  const refresh = useCallback(
    () => run(() => api.getSnapshot(locked)).then((ok) => { setPreviewOf(null); return ok }),
    [run, locked],
  )

  useEffect(() => { refresh() }, [refresh])

  // Undo is a prominent hotkey because the recovery path has to be as fast as the
  // entry path -- a wrong price you cannot take back quickly is worse than a slow one.
  // Draft helper only: in season the newest entry is a pickup, not a misheard bid.
  useEffect(() => {
    const onKey = (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === 'z') {
        event.preventDefault()
        run(api.undo).then(() => setPreviewOf(null))
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [run])

  if (!snap) {
    return (
      <div className="loading">
        {error ? <div className="error">{error}</div> : 'Loading the board…'}
      </div>
    )
  }

  const { me, board, standings, strengths, rates, signals, league, history } = snap
  const ticker = rates.inflation * 100
  // Phase 8 measured a seat that reads collapsed curves as valuations losing by 0.038
  // win rate, so the count of blanks is stated outright rather than left to be noticed.
  const collapsed = signals.wtp_collapsed ?? 0
  // Zero whenever fouls are not a scored category -- the backend gates it, so this
  // footnote disappears with the PF column rather than having to be remembered.
  const pfGuessed = signals.pf_prior_rows ?? 0

  const onPurchase = (person_id, team, price) =>
    run(() => api.purchase(person_id, team, price)).then((ok) => {
      if (ok) { setStaged(null); setPreviewOf(null) }
      return ok
    })

  const onPreview = (person_id, team, price) =>
    run(() => api.preview(person_id, team, price))
      .then((ok) => { if (ok) setPreviewOf({ person_id, team, price }); return ok })

  return (
    <div className="app">
      <header>
        <div className="brand">
          <span className="app-kind">Draft helper</span>
          <strong>{me.name}</strong>
          <span className="dim">{league.teams}-team · ${league.budget}</span>
        </div>

        <div className="stat"><label>Budget</label><span>${me.budget_remaining}</span></div>
        <div className="stat"><label>Slots</label><span>{me.unfilled}</span></div>
        <div className="stat"><label>Max bid</label><span>${me.max_bid}</span></div>
        <div className="stat">
          <label>Room</label>
          <span className={ticker > 0.5 ? 'pos' : ticker < -0.5 ? 'neg' : ''}>
            {ticker >= 0 ? '+' : ''}{ticker.toFixed(1)}%
          </span>
        </div>
        <div className="stat"><label>Build</label><span>{signals.leading_strategy}</span></div>
        <div className="stat">
          <label>Picks</label>
          <span>{snap.draft.picks_made}/{league.teams * league.roster_spots}</span>
        </div>

        <nav className="tabs">
          {TABS.map(([key, label]) => (
            <button
              key={key}
              className={`tab ${tab === key ? 'on' : ''}`}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          ))}
        </nav>

        <div className="header-actions">
          <button
            className={`ghost ${snap.draft.complete ? 'export-ready' : ''}`}
            disabled={busy || !snap.draft.picks_made}
            title="Export the draft as the file the season helper imports to start the league"
            onClick={() => setShowExport(true)}
          >
            Export to season ↗
          </button>
          <button className="ghost" disabled={busy} onClick={() => run(api.undo)}>
            Undo <kbd>⌘Z</kbd>
          </button>
          <button className="ghost" onClick={() => setShowSettings(true)}>Settings</button>
        </div>
      </header>

      {/* EntryBar shows its own copy of the error on the draft tab, beside the box you
          are typing into, so this banner stays off that one. Anywhere else a refused
          edit would otherwise be silently swallowed. */}
      {error && tab !== 'draft' && (
        <div className="error-banner">
          {error}
          <button className="link" onClick={() => setError('')}>dismiss</button>
        </div>
      )}

      {previewOf && (
        <div className="preview-banner">
          Showing a <strong>what-if</strong>: everything below assumes that purchase. It
          was not recorded.
          <button className="link" onClick={refresh}>back to the real board</button>
        </div>
      )}

      {tab === 'draft' && (
      <div className="layout">
        <aside className="left">
          <EntryBar
            board={board}
            teams={league.team_names}
            staged={staged}
            onStage={setStaged}
            onPurchase={onPurchase}
            onPreview={onPreview}
            error={error}
            busy={busy}
          />
          <TeamPanel
            me={me}
            history={history}
            busy={busy}
            onEdit={(body) => run(() => api.editPick(body))}
            onDelete={(id) => run(() => api.deletePick(id))}
          />
        </aside>

        <main>
          <Board
            rows={board}
            onStage={setStaged}
            stagedId={staged?.person_id}
            categories={league.categories}
          />
          <footer className="caveat">
            <strong>Walk-away price, not a bidding policy.</strong> It is the price at
            which this player stops being worth it to you — in an ascending auction you
            stop there, you do not open there.
            {collapsed > 0 && (
              <> <strong>A “—” is no signal, not a zero.</strong> {collapsed} of{' '}
              {signals.wtp_curves} curves came back flat, so those players have no
              walk-away figure at all — use market price for them rather than reading the
              blank as “worth nothing”.</>
            )}
            {pfGuessed > 0 && (
              <> <strong>A “?” on PF is a positional average.</strong> No source projects
              fouls, so {pfGuessed} rosterable {pfGuessed === 1 ? 'player has' : 'players have'}
              {' '}no foul history to model — rookies, mostly. Check those before bidding
              if they are bigs, since fouls move centres most.</>
            )}
          </footer>
        </main>

        <aside className="right">
          <SidePanel
            standings={standings}
            strengths={strengths}
            signals={signals}
            locked={locked}
            onLock={setLocked}
          />
        </aside>
      </div>
      )}

      {tab === 'rosters' && (
        <Rosters
          snap={snap}
          busy={busy}
          onEdit={(body) => run(() => api.editPick(body))}
          onDelete={(id) => run(() => api.deletePick(id))}
          onRename={(team, name) => run(() => api.renameTeam(team, name))}
          onUndo={() => run(api.undo).then(() => setPreviewOf(null))}
        />
      )}

      {showExport && <ExportDraft onClose={() => setShowExport(false)} />}

      {showSettings && (
        <Settings
          league={league}
          busy={busy}
          error={error}
          onClose={() => setShowSettings(false)}
          onSave={(changes) => run(() => api.saveSettings(changes))
            .then((ok) => { if (ok) setShowSettings(false) })}
        />
      )}
    </div>
  )
}
