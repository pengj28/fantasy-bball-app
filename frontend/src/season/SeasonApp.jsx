import { useCallback, useEffect, useRef, useState } from 'react'
import * as api from './api'
import Rosters from '../shared/Rosters'
import Settings from '../shared/Settings'
import { InjuryContext } from '../shared/injuries'
import EspnSync from './EspnSync'
import ImportDraft from './ImportDraft'
import LeagueBoard from './LeagueBoard'
import PlayerStats from './PlayerStats'
import Simulator from './Simulator'
import StandingsTab from './StandingsTab'
import TradeAnalyzer from './TradeAnalyzer'
import Waivers from './Waivers'

// THE SEASON HELPER. The league after the auction: rosters, the wire, the league board,
// trades, the matchup sim, and the ESPN sync. A separate app from the draft helper, with
// its own backend and its own store, so nothing here can slow down or break an auction.
//
// ONE VIEW, LIKE THE DRAFT HELPER, BUT A CHEAP ONE. `/api/league` is the rosters without
// the board -- no punt ensemble, no walk-away curves -- and every roster write returns it.
// Each analysis tab fetches its own endpoint with its own error state, keyed on the
// ledger version so it refetches after a write.
//
// A LEAGUE STARTS EMPTY and is filled one of two ways: Import draft (the draft helper's
// export file), or Set this league up from ESPN on the Rosters tab.

// How often the ESPN sync polls while the app is open. Minutes, not seconds: rosters
// change a few times a day, and the diff is self-healing, so a late poll only delays a
// change and can never miss one. Opening the app syncs at once.
const ESPN_SYNC_EVERY_MS = 5 * 60 * 1000
// The backend refreshes the season's game logs itself, game by game while games are on;
// this only re-reads its status, and a change refetches the Player stats tab.
const PROJECTIONS_POLL_MS = 5 * 60 * 1000
// ESPN's injury tags. Designations move a few times a day, most of it before tip-off.
const INJURIES_POLL_MS = 5 * 60 * 1000

const TABS = [
  ['rosters', 'Rosters'],
  ['board', 'League board'],
  ['sim', 'Matchup sim'],
  ['standings', 'Standings/bracket'],
  ['waivers', 'Waivers'],
  ['trade', 'Trades'],
  ['players', 'Player stats'],
]

export default function SeasonApp() {
  const [snap, setSnap] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [showSettings, setShowSettings] = useState(false)
  const [showImport, setShowImport] = useState(false)
  const [tab, setTab] = useState('rosters')
  // Which roster the Waivers tab is working on. Held here rather than in the tab so it
  // survives switching to Rosters and back -- recording several teams' pickups is a
  // back-and-forth, and re-picking the team every time is how one lands on the wrong
  // roster. Null means "my team".
  const [waiverTeam, setWaiverTeam] = useState(null)
  // The players ticked for comparison on the Player stats tab, by person id. Held here
  // for the same reason: a comparison is built across searches and tab switches.
  const [compare, setCompare] = useState([])
  // The Healthy/All toggle on Waivers and on Player stats, one per tab. Held here so it
  // survives tab switches and the waiver view's Season/matchup switch, which remounts.
  const [waiversHealthy, setWaiversHealthy] = useState(false)
  const [playersHealthy, setPlayersHealthy] = useState(false)
  // person_id -> frozen pre-draft market price, for "board $". Null until loaded or when
  // there is no frozen board; refetched after an import brings a new one.
  const [prices, setPrices] = useState(null)
  const [predraftKey, setPredraftKey] = useState(0)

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

  const refresh = useCallback(() => run(api.getLeague), [run])
  useEffect(() => { refresh() }, [refresh])

  useEffect(() => {
    let live = true
    api.getPredraft()
      .then((frozen) => {
        if (live) setPrices(new Map(frozen.board.map((r) => [r.person_id, r.market_price])))
      })
      .catch(() => { if (live) setPrices(null) })
    return () => { live = false }
  }, [predraftKey])

  // THE ESPN SYNC. Its own state, outside `run`, and that is the point: an ESPN outage or
  // an expired cookie lands in the sync panel and never in the app's error banner. A sync
  // that wrote something refetches the league through the ordinary path.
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

  // LIVE PROJECTIONS: the stats every tab shows are the saved projections updated with
  // every game played so far, refetched daily by the backend. This is only the label
  // that says through which day.
  const [projections, setProjections] = useState(null)
  useEffect(() => {
    const load = () => api.getProjections().then(setProjections).catch(() => {})
    load()
    const timer = setInterval(load, PROJECTIONS_POLL_MS)
    return () => clearInterval(timer)
  }, [])

  const espnLinked = Boolean(espn?.configured)

  // INJURY TAGS. Their own poll and their own failure: a miss keeps the last tags.
  const [injuries, setInjuries] = useState(null)
  useEffect(() => {
    if (!espnLinked) return undefined
    const load = () => api.getInjuries().then(setInjuries).catch(() => {})
    load()
    const timer = setInterval(load, INJURIES_POLL_MS)
    return () => clearInterval(timer)
  }, [espnLinked, espn?.league_id, espn?.effective_season])

  useEffect(() => {
    if (!espnLinked) return undefined
    syncEspn()
    const timer = setInterval(() => syncEspn(), ESPN_SYNC_EVERY_MS)
    return () => clearInterval(timer)
  }, [espnLinked, espn?.league_id, espn?.effective_season, syncEspn])

  if (!snap) {
    return (
      <div className="loading">
        {error ? <div className="error">{error}</div> : 'Loading the league…'}
      </div>
    )
  }

  const { me, league, draft } = snap
  const empty = draft.picks_made === 0

  return (
    <InjuryContext.Provider value={injuries}>
      <div className="app">
        <header>
          <div className="brand">
            <span className="app-kind season">Season helper</span>
            <strong>{me.name}</strong>
            <span className="dim">
              {league.teams}-team · {league.roster_spots} + {league.ir_slots} IR ·{' '}
              {league.categories.length}-cat
            </span>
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
            {projections?.live && (
              <span
                className={`proj-indicator ${projections.error ? 'error' : ''}`}
                title={projectionsTitle(projections)}
              >
                {projections.games_through
                  ? `Stats thru ${shortDate(projections.games_through)}`
                  : 'Stats: preseason'}
                {projections.error ? ' !' : ''}
              </span>
            )}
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
            <button className="ghost" disabled={busy} onClick={() => setShowImport(true)}
              title="Start this league from the draft helper's export file">
              Import draft
            </button>
            <button className="ghost" onClick={() => setShowSettings(true)}>Settings</button>
          </div>
        </header>

        {error && (
          <div className="error-banner">
            {error}
            <button className="link" onClick={() => setError('')}>dismiss</button>
          </div>
        )}

        {tab === 'rosters' && (
          <Rosters
            snap={snap}
            busy={busy}
            season
            prices={prices}
            onEdit={(body) => run(() => api.editPick(body))}
            onDelete={(id) => run(() => api.deletePick(id))}
            onRename={(team, name) => run(() => api.renameTeam(team, name))}
            onUndo={() => run(api.undo)}
          >
            {empty && (
              <div className="start-league">
                <h2>Start this league</h2>
                <p>
                  <button onClick={() => setShowImport(true)}>Import draft</button>{' '}
                  from the draft helper’s export file, or link an ESPN league below and
                  set it up from there.
                </p>
              </div>
            )}
            {espn && (
              <EspnSync
                status={espn}
                syncing={espnSyncing}
                league={league}
                picksMade={draft.picks_made}
                onSync={syncEspn}
                onStatus={setEspn}
                onAdopted={refresh}
              />
            )}
          </Rosters>
        )}

        {tab === 'waivers' && (
          <Waivers
            version={draft.version}
            team={waiverTeam ?? me.name}
            me={me.name}
            teams={league.team_names}
            onTeam={setWaiverTeam}
            healthy={waiversHealthy}
            onHealthy={setWaiversHealthy}
            locked={league.draft_locked}
            busy={busy}
            roster={(name) => snap.teams.find((t) => t.name === name)?.roster || []}
            onSign={(person_id, team) => run(() => api.purchase(person_id, team, 0))}
            onSwap={(body) => run(() => api.editPick(body))}
          />
        )}
        {tab === 'board' && <LeagueBoard version={draft.version} />}
        {tab === 'standings' && <StandingsTab version={draft.version} />}
        {tab === 'trade' && (
          <TradeAnalyzer
            snap={snap}
            busy={busy}
            onExecute={(trade) => run(() => api.executeTrade(trade))}
            onRestore={(edits) => run(() => api.editMany(edits))}
          />
        )}
        {tab === 'sim' && <Simulator version={draft.version} me={me.name} />}
        {tab === 'players' && (
          <PlayerStats
            version={draft.version}
            teams={league.team_names}
            refreshKey={`${projections?.games_through}|${projections?.logs_fetched}`}
            compare={compare}
            onCompare={setCompare}
            healthy={playersHealthy}
            onHealthy={setPlayersHealthy}
          />
        )}

        {showImport && (
          <ImportDraft
            picksMade={draft.picks_made}
            onClose={() => setShowImport(false)}
            onImported={(out) => {
              setSnap(out.league)
              setError('')
              setWaiverTeam(null)
              setPredraftKey((k) => k + 1)
              setShowImport(false)
              setTab('rosters')
            }}
          />
        )}

        {showSettings && (
          <Settings
            league={league}
            busy={busy}
            error={error}
            season
            onClose={() => setShowSettings(false)}
            onSave={(changes) => run(() => api.saveSettings(changes))
              .then((ok) => { if (ok) setShowSettings(false) })}
          />
        )}
      </div>
    </InjuryContext.Provider>
  )
}


function shortDate(iso) {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, m - 1, d).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

function projectionsTitle(p) {
  const lines = [
    p.games_through
      ? `Saved projections updated with every ${p.season} game through ${p.games_through}: `
        + `${p.players_updated} of ${p.players} players have played.`
      : `No ${p.season} games fetched yet: these are the saved projections.`,
    p.today?.games
      ? `Today (${p.today.date}): ${p.today.final} of ${p.today.games} games final and counted; `
        + 'each game counts within about 5 minutes of going final.'
      : null,
    p.logs_fetched ? `Game logs fetched ${p.logs_fetched.replace('T', ' ')}.` : null,
    p.error ? `Last refresh failed (kept the previous logs): ${p.error}` : null,
  ]
  return lines.filter(Boolean).join('\n')
}
