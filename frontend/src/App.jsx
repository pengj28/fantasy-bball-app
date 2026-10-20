import { useCallback, useEffect, useRef, useState } from 'react'
import * as api from './api'
import Board from './components/Board'
import EntryBar from './components/EntryBar'
import LeagueBoard from './components/LeagueBoard'
import Predraft from './components/Predraft'
import Rosters from './components/Rosters'
import Settings from './components/Settings'
import SidePanel from './components/SidePanel'
import Simulator from './components/Simulator'
import TeamPanel from './components/TeamPanel'
import TradeAnalyzer from './components/TradeAnalyzer'
import Waivers from './components/Waivers'

// One screen, one snapshot, component state only (section 15). Every mutation returns
// the whole new view, so there is exactly one setState in the app and no cache to keep
// coherent with the server.
//
// SEVEN TABS, AND THE DRAFT ONE IS UNCHANGED BY THEM. "Waivers", "League board", "Trades",
// "Matchup sim" and the frozen "Pre-draft" board are post-draft tools with their own endpoints and
// their own error state; the
// draft view
// renders exactly what it rendered before they existed, and nothing they do can blank
// it. Switching tabs mid-auction is still the one thing you cannot afford, which is why
// the roster, budget and coverage that a "My Team" tab would hold stay in this screen's
// sidebar rather than moving behind a click.
//
// "Rosters" is the exception that proves that rule rather than breaking it. It is not a
// second place to draft from -- it is the room's bookkeeping, for the moment a price was
// misheard or a lot was recorded against the wrong team, and that moment is exactly when
// you need every roster at once instead of your own. It renders from the same snapshot,
// so it is never a stale copy of anything.

// How often the ESPN sync polls while the app is open. Minutes, not seconds: rosters
// change a few times a day, and the diff is self-healing, so a late poll only delays a
// change and can never miss one. Opening the app syncs at once.
const ESPN_SYNC_EVERY_MS = 5 * 60 * 1000

const TABS = [
  ['draft', 'Draft'],
  ['rosters', 'Rosters'],
  ['waivers', 'Waivers'],
  ['board', 'League board'],
  ['trade', 'Trades'],
  ['sim', 'Matchup sim'],
  ['predraft', 'Pre-draft'],
]

export default function App() {
  const [snap, setSnap] = useState(null)
  const [staged, setStaged] = useState(null)
  const [locked, setLocked] = useState([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [showSettings, setShowSettings] = useState(false)
  const [previewOf, setPreviewOf] = useState(null)
  const [tab, setTab] = useState('draft')
  // Which roster the Waivers tab is working on. Held here rather than in the tab so it
  // survives switching to Rosters and back -- recording several teams' pickups is a
  // back-and-forth, and re-picking the team every time is how one lands on the wrong
  // roster. Null means "my team".
  const [waiverTeam, setWaiverTeam] = useState(null)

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

  // THE ESPN SYNC. Its own state, outside `run`, and that is the point: an ESPN outage or
  // an expired cookie lands in the sync panel and never in the app's error banner, so the
  // rest of the tool behaves exactly as it does with no sync at all. A sync that wrote
  // something refetches the snapshot through the ordinary path, punt lock and all.
  //
  // `refresh` is read through a ref so the poll does not restart -- and fire an extra
  // ESPN request -- every time the punt lock changes.
  const [espn, setEspn] = useState(null)
  const [espnSyncing, setEspnSyncing] = useState(false)
  const refreshRef = useRef(refresh)
  refreshRef.current = refresh

  const syncEspn = useCallback(async (apply = null) => {
    setEspnSyncing(true)
    try {
      const out = await api.espnSync(apply)
      setEspn(out.status)
      if (out.changed) await refreshRef.current()
    } catch (e) {
      setEspn((current) => current && {
        ...current,
        last: { status: 'error', message: e.message, at: new Date().toISOString(),
          changes: [], problems: [], notes: [] },
      })
    } finally {
      setEspnSyncing(false)
    }
  }, [])

  useEffect(() => { api.getEspn().then(setEspn).catch(() => {}) }, [])

  const espnLinked = Boolean(espn?.configured)
  useEffect(() => {
    if (!espnLinked) return undefined
    syncEspn()
    const timer = setInterval(() => syncEspn(), ESPN_SYNC_EVERY_MS)
    return () => clearInterval(timer)
  }, [espnLinked, espn?.league_id, espn?.effective_season, syncEspn])

  // Undo is a prominent hotkey because the recovery path has to be as fast as the
  // entry path -- a wrong price you cannot take back quickly is worse than a slow one.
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
          {espn?.configured && espn.last && (
            <button
              className={`ghost espn-indicator ${espn.last.status}`}
              title={espn.last.status === 'error' ? espn.last.message
                : 'ESPN roster sync — open the Rosters tab for details'}
              onClick={() => setTab('rosters')}
            >
              ESPN {espnSyncing ? '…'
                : { applied: '✓', clean: '✓', pending: '•', blocked: '!', error: '!' }[
                  espn.last.status] ?? ''}
            </button>
          )}
          {/* The latch, not an inference. It only stops NEW purchases -- every edit,
              move, delete and IR toggle stays available, because the reason to reopen a
              concluded draft is exactly the reason the Rosters tab exists. */}
          <button
            className={`ghost ${league.draft_locked ? 'locked' : ''}`}
            disabled={busy}
            title={league.draft_locked
              ? 'The draft is concluded: the entry bar is closed and no new purchase '
                + 'can be recorded. Corrections still work. Click to reopen it.'
              : 'Mark the draft concluded: closes the entry bar so a stray keystroke '
                + 'cannot record a phantom pick while you do season bookkeeping.'}
            onClick={() => run(() => api.saveSettings({
              draft_locked: !league.draft_locked,
            }))}
          >
            {league.draft_locked ? '🔒 Draft concluded' : 'Conclude draft'}
          </button>
          <button className="ghost" disabled={busy} onClick={() => run(api.undo)}>
            Undo <kbd>⌘Z</kbd>
          </button>
          <button className="ghost" onClick={() => setShowSettings(true)}>Settings</button>
        </div>
      </header>

      {/* THE ERROR HAD NOWHERE TO LAND OUTSIDE THE DRAFT TAB, and that is how an IR
          click could look like it did nothing at all: the backend refused it, `run` put
          the sentence in `error`, and the only three places that rendered `error` were
          the loading screen, EntryBar and the Settings modal -- none of which is on
          screen while you are on Rosters. Every refused edit, move, delete and IR toggle
          was silently swallowed.

          EntryBar still shows its own copy on the draft tab, where it belongs beside the
          thing you are typing into, so this banner stays off that one to avoid printing
          the same sentence twice. */}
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
            locked={league.draft_locked}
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
          espn={espn && {
            status: espn,
            syncing: espnSyncing,
            sync: syncEspn,
            setStatus: setEspn,
            refresh,
          }}
        />
      )}

      {tab === 'waivers' && (
        <Waivers
          version={snap.draft.version}
          team={waiverTeam ?? me.name}
          me={me.name}
          teams={league.team_names}
          onTeam={setWaiverTeam}
          locked={league.draft_locked}
          busy={busy}
          roster={(name) => snap.teams.find((t) => t.name === name)?.roster || []}
          onSign={(person_id, team) => run(() => api.purchase(person_id, team, 0))}
          onSwap={(body) => run(() => api.editPick(body))}
        />
      )}
      {tab === 'board' && <LeagueBoard version={snap.draft.version} />}
      {tab === 'trade' && (
        <TradeAnalyzer
          snap={snap}
          busy={busy}
          onExecute={(trade) => run(() => api.executeTrade(trade))}
          onRestore={(edits) => run(() => api.editMany(edits))}
        />
      )}
      {tab === 'sim' && <Simulator version={snap.draft.version} me={me.name} />}
      {/* Frozen: reads a file, keyed on nothing, so it never re-fetches on a draft edit. */}
      {tab === 'predraft' && <Predraft />}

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
