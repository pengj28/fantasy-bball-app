import { useEffect, useState } from 'react'
import * as api from './api'

// THE ESPN SYNC PANEL, at the top of the Rosters tab -- the page whose rosters it writes.
//
// The App polls the sync; this panel only shows what the last one did and handles the
// three things a human has to do: link a league, link its teams, and answer for a name
// the matcher refused to guess. It never sets the app's error banner. A dead cookie is
// the sync's problem, shown here, and must not look like a refused roster edit.
//
// NOTHING HERE IS SPECIFIC TO ONE LEAGUE. The league id, season and links are data, so
// next season, or a different league, is "Change league" and a new id.

const STATUS_TEXT = {
  applied: 'synced',
  clean: 'in sync',
  pending: 'changes waiting',
  blocked: 'needs you',
  error: 'could not sync',
}

function ago(iso) {
  if (!iso) return ''
  const seconds = (Date.now() - Date.parse(iso)) / 1000
  if (seconds < 60) return 'just now'
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`
  if (seconds < 86400) return `${Math.round(seconds / 3600)}h ago`
  return new Date(iso).toLocaleDateString()
}

export default function EspnSync({
  status, syncing, league, picksMade, onSync, onStatus, onAdopted,
}) {
  const [editing, setEditing] = useState(false)
  const [form, setForm] = useState({ league_id: '', season: '', espn_s2: '', swid: '' })
  const [espnLeague, setEspnLeague] = useState(null)   // ESPN's teams, for the link table
  const [links, setLinks] = useState({})               // espn team id -> our team name
  const [working, setWorking] = useState(false)
  const [localError, setLocalError] = useState('')
  const [notes, setNotes] = useState([])
  const [showHistory, setShowHistory] = useState(false)

  useEffect(() => {
    if (!status) return
    setForm((f) => ({
      ...f,
      league_id: status.league_id ?? '',
      season: status.season ?? '',
    }))
  }, [status?.league_id, status?.season])  // eslint-disable-line react-hooks/exhaustive-deps

  if (!status) return null

  const last = status.last
  const blockedOnLinks = last?.problems?.some((p) => p.kind === 'unlinked_team')
  const showEditor = !status.configured || editing

  // Every action here is a small async step that must not leave `working` stuck on.
  async function step(fn) {
    setWorking(true)
    setLocalError('')
    try {
      return await fn()
    } catch (e) {
      setLocalError(e.message)
      return null
    } finally {
      setWorking(false)
    }
  }

  const loadLeague = () => step(async () => {
    const fetched = await api.espnLeague()
    setEspnLeague(fetched)
    setLinks(Object.fromEntries(fetched.teams.map((t) => [
      t.espn_team_id, t.linked ?? t.suggested ?? '',
    ])))
    return fetched
  })

  const connect = (event) => {
    event.preventDefault()
    step(async () => {
      const body = {
        league_id: form.league_id === '' ? null : Number(form.league_id),
        season: form.season === '' ? null : Number(form.season),
      }
      if (form.espn_s2) body.espn_s2 = form.espn_s2
      if (form.swid) body.swid = form.swid
      onStatus(await api.saveEspn(body))
      setForm((f) => ({ ...f, espn_s2: '', swid: '' }))
      return true
    }).then((saved) => { if (saved) loadLeague() })
  }

  const saveLinks = () => step(async () => {
    onStatus(await api.saveEspn({ team_map: links }))
    setEditing(false)
    setEspnLeague(null)
    onSync()
  })

  const adopt = () => step(async () => {
    const out = await api.espnAdopt()
    onStatus(out.status)
    setNotes(out.notes)
    await onAdopted()
    setEditing(false)
    setEspnLeague(null)
    onSync()
  })

  const resolve = (espnId, personId) => step(async () => {
    onStatus(await api.espnResolve(espnId, personId))
    onSync()
  })

  const openEditor = () => {
    setEditing(true)
    if (status.configured) loadLeague()
  }

  const chosen = Object.values(links).filter(Boolean)
  const duplicated = new Set(chosen.filter((n, i) => chosen.indexOf(n) !== i))
  const offpool = last?.notes?.filter((n) => n.kind === 'offpool') ?? []
  const pendingTrades = last?.notes?.filter((n) => n.kind === 'pending_trade') ?? []

  return (
    <div className={`espn-panel ${last?.status ?? ''}`}>
      <div className="espn-head">
        <strong>ESPN sync</strong>
        {status.configured ? (
          <>
            <span className="dim">
              {last?.league?.name ?? `league ${status.league_id}`} · season{' '}
              {status.effective_season}
            </span>
            {last && (
              <span className={`espn-status ${last.status}`}>
                {STATUS_TEXT[last.status] ?? last.status}
                {last.status === 'applied' && ` · ${last.changes.length} changes`}
                {' · '}{ago(last.at)}
              </span>
            )}
            <label className="espn-auto" title={
              'On: a sync with nothing that needs you is written to the rosters straight '
              + 'away. Off: it waits for Apply. A sync with a problem never applies either way.'
            }>
              <input
                type="checkbox"
                checked={status.auto_apply}
                disabled={working}
                onChange={(e) => step(async () => {
                  onStatus(await api.saveEspn({ auto_apply: e.target.checked }))
                })}
              />
              apply automatically
            </label>
            <button
              className="ghost"
              disabled={syncing || working}
              onClick={() => onSync()}
            >
              {syncing ? 'Syncing…' : 'Sync now'}
            </button>
            <button className="link" disabled={working} onClick={openEditor}>
              links & league
            </button>
          </>
        ) : (
          <span className="dim">
            Mirror an ESPN league's trades, pickups, drops and IR moves onto these rosters.
          </span>
        )}
      </div>

      {localError && <div className="espn-problem">{localError}</div>}
      {notes.map((n) => <div key={n} className="espn-note">{n}</div>)}

      {showEditor && (
        <div className="espn-editor">
          <form className="espn-form" onSubmit={connect}>
            <label>
              <span>League id</span>
              <input
                value={form.league_id}
                inputMode="numeric"
                placeholder="leagueId= in the URL"
                onChange={(e) => setForm({ ...form, league_id: e.target.value.trim() })}
              />
            </label>
            <label title="ESPN numbers a season by the year it ends: 2026-27 is 2027">
              <span>Season</span>
              <input
                value={form.season}
                inputMode="numeric"
                placeholder={`${status.default_season} (current)`}
                onChange={(e) => setForm({ ...form, season: e.target.value.trim() })}
              />
            </label>
            <label>
              <span>espn_s2</span>
              <input
                type="password"
                autoComplete="off"
                value={form.espn_s2}
                placeholder={status.has_credentials ? 'saved' : 'private leagues only'}
                onChange={(e) => setForm({ ...form, espn_s2: e.target.value.trim() })}
              />
            </label>
            <label>
              <span>SWID</span>
              <input
                type="password"
                autoComplete="off"
                value={form.swid}
                placeholder={status.has_credentials ? 'saved' : '{XXXXXXXX-…}'}
                onChange={(e) => setForm({ ...form, swid: e.target.value.trim() })}
              />
            </label>
            <button type="submit" disabled={working || !form.league_id}>
              {status.configured ? 'Save & reload teams' : 'Connect'}
            </button>
            {status.configured && (
              <button type="button" className="ghost" onClick={() => {
                setEditing(false); setEspnLeague(null); setLocalError('')
              }}>
                Close
              </button>
            )}
          </form>
          <p className="note">
            A private league needs your two ESPN cookies: in a logged-in browser, open the
            developer tools → Application (Storage in Firefox) → Cookies → espn.com, and
            copy <code>espn_s2</code> and <code>SWID</code>. They are kept in a gitignored
            file on this machine and never sent anywhere but ESPN. Changing the league or
            season clears the team links.
          </p>

          {espnLeague && (
            <div className="espn-links">
              <div className="espn-links-head">
                <strong>{espnLeague.name}</strong>
                <span className="dim">
                  {espnLeague.info.teams} teams · {espnLeague.info.roster_spots} roster +{' '}
                  {espnLeague.info.ir_slots} IR · {espnLeague.info.draft_type.toLowerCase()}
                  {espnLeague.info.budget ? ` $${espnLeague.info.budget}` : ''}
                </span>
              </div>
              {espnLeague.mismatches.map((m) => (
                <div key={m} className="espn-problem">{m}</div>
              ))}
              <table>
                <thead>
                  <tr><th>ESPN team</th><th>players</th><th>is our team</th></tr>
                </thead>
                <tbody>
                  {espnLeague.teams.map((t) => (
                    <tr key={t.espn_team_id}>
                      <td>
                        {t.name} <span className="dim">{t.abbrev}</span>
                        {t.mine && <span className="mine-tag">you</span>}
                      </td>
                      <td className="dim">{t.players}</td>
                      <td>
                        <select
                          className={duplicated.has(links[t.espn_team_id]) ? 'dup' : ''}
                          value={links[t.espn_team_id] ?? ''}
                          onChange={(e) => setLinks({
                            ...links, [t.espn_team_id]: e.target.value,
                          })}
                        >
                          <option value="">— not linked —</option>
                          {league.team_names.map((n) => <option key={n} value={n}>{n}</option>)}
                        </select>
                        {!t.linked && t.suggested && links[t.espn_team_id] === t.suggested
                          && <span className="dim"> suggested</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="espn-actions">
                <button disabled={working || duplicated.size > 0} onClick={saveLinks}>
                  Save links & sync
                </button>
                {/* Only on an empty league: adopting replaces every team name, and the
                    log keys rosters by name. */}
                {picksMade === 0 && (
                  <button
                    className="ghost"
                    disabled={working}
                    title={'Set team count, names, roster spots, IR slots, budget and '
                      + 'categories from this ESPN league, link every team, then sync '
                      + 'its rosters in.'}
                    onClick={adopt}
                  >
                    Set this league up from ESPN
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      )}

      {status.configured && last?.status === 'error' && (
        <div className="espn-problem">{last.message}</div>
      )}

      {status.configured && last?.problems?.length > 0 && (
        <ul className="espn-problems">
          {last.problems.map((p, i) => (
            <li key={i} className="espn-problem">
              {p.text}
              {p.kind === 'ambiguous_player' && (
                <span className="espn-choices">
                  {p.candidates.map((c) => (
                    <button
                      key={c.person_id}
                      disabled={working}
                      onClick={() => resolve(p.espn_player_id, c.person_id)}
                    >
                      same as {c.name}
                    </button>
                  ))}
                  <button
                    className="ghost"
                    disabled={working}
                    title={'He will be rostered with no projection, and his slot is '
                      + 'modelled as a waiver-wire stand-in until a projections refresh '
                      + 'includes him.'}
                    onClick={() => resolve(p.espn_player_id, null)}
                  >
                    a different player
                  </button>
                </span>
              )}
              {p.kind === 'unlinked_team' && !showEditor && i === 0 && (
                <button className="link" onClick={openEditor}>link teams</button>
              )}
            </li>
          ))}
        </ul>
      )}

      {status.configured && last?.status === 'pending' && (
        <div className="espn-pending">
          <ul>{last.changes.map((c) => <li key={c.text}>{c.text}</li>)}</ul>
          <button disabled={syncing || working} onClick={() => onSync(true)}>
            Apply {last.changes.length} {last.changes.length === 1 ? 'change' : 'changes'}
          </button>
        </div>
      )}

      {status.configured && last?.status === 'blocked' && last.changes?.length > 0
        && !blockedOnLinks && (
        <details className="espn-pending">
          <summary className="dim">
            {last.changes.length} changes found, held until the above is resolved
          </summary>
          <ul>{last.changes.map((c) => <li key={c.text}>{c.text}</li>)}</ul>
        </details>
      )}

      {pendingTrades.map((n) => (
        <div key={n.text} className="espn-note" title={'Both teams accepted this trade; ESPN '
          + 'holds it for review before moving anyone, and until then the players count for '
          + 'their old teams. The rosters here follow ESPN, so they move once it processes; '
          + 'a veto just makes this line disappear.'}>
          {n.text}
        </div>
      ))}

      {offpool.length > 0 && (
        <div className="espn-note" title={'The projections have no row for these players. '
          + 'Each one is rostered, but his slot is modelled as a waiver-wire stand-in '
          + 'until a projections refresh includes him.'}>
          No projection: {offpool.map((n) => `${n.name} (${n.team})`).join(', ')} —
          modelled as waiver-wire stand-ins.
        </div>
      )}

      {status.history.length > 0 && (
        <div className="espn-history">
          <button className="link" onClick={() => setShowHistory(!showHistory)}>
            {showHistory ? 'hide' : 'show'} recent syncs ({status.history.length})
          </button>
          {showHistory && (
            <ul>
              {status.history.map((h) => (
                <li key={h.at}>
                  <span className="dim">{new Date(h.at).toLocaleString()}</span>
                  <ul>{h.changes.map((c) => <li key={c.text}>{c.text}</li>)}</ul>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}
