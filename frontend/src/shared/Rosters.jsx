import { useMemo, useState } from 'react'
import { InjuryTag } from './injuries'

// THE WHOLE LEAGUE, EDITABLE. Section 9.5 keeps the draft screen to one roster on
// purpose -- yours -- because mid-auction you cannot afford to go looking. This page is
// the other job: the room's bookkeeping. Somebody misheard a price, two teams both think
// they won a lot, a name needs fixing. All sixteen rosters at once, every pick editable,
// and no hunting through a history list to find the one that is wrong.
//
// It updates live for free. Every mutation returns the whole snapshot and the app has
// one setState, so this page is never a stale copy of anything -- it re-renders from the
// same object the draft screen does.
//
// EDITS ARE ALREADY SAFE, which is why this page can be this blunt. `Draft.edit` replays
// the WHOLE log and re-checks the resulting state, so raising a price three picks back
// cannot leave a team over budget; the backend refuses it and the sentence lands on
// screen. This component does not re-implement a single rule.
//
// IR LIVES HERE, AND IT IS THE SAME `edit`. Moving a player to injured reserve posts
// `{event_id, ir: true}` to the one edit endpoint, so it inherits that full recheck --
// including the two-slot cap, which the backend refuses with its own sentence. This
// component partitions the roster on each pick's `ir` flag and renders an empty IR slot
// per unused one, so "how many do I have left" is something you can see rather than
// count. It does not know what the cap is; `team.ir_slots` says.
//
// BOTH APPS RENDER THIS PAGE, and it knows neither. Mid-auction the draft helper uses it to
// fix a misheard price; in season the season helper uses it for IR and corrections. What
// differs is passed in:
//
//   * `prices` -- person_id -> frozen pre-draft market price, or null. BOARD VALUE is each
//     team's ACTIVE players priced at that board -- what the room's own board said this
//     roster was worth before anyone bid. IR'd players are left out, because a player on
//     IR contributes nothing to any matchup. Only the season helper has a frozen board
//     (the draft handoff brought it), so only it passes one; null hides the number.
//   * `season` -- the season helper's page: the IR block and toggle appear, and the max
//     bid goes, since no money moves after the auction.
//   * `children` -- a panel above the grid. The season helper puts the ESPN sync there,
//     because these are the rosters it writes; a synced trade arrives as ordinary log
//     events, so it shows up here the same way a hand edit does.

function Money({ value }) {
  return <span className="money">${value}</span>
}

// Opens the team list the moment the move button turns into it, so a move is one click
// on the button and one on the team, as before. Declared out here so it stays the same
// function: an inline ref runs again on every render and would keep reopening the list.
// `showPicker` on a <select> is missing from older Safari; there it just takes focus.
function openPicker(select) {
  try { select?.showPicker?.() } catch { /* not allowed or unsupported: focus is enough */ }
}

export default function Rosters({
  snap, busy, onEdit, onDelete, onRename, onUndo, prices = null, season = false, children,
}) {
  const { teams, league, draft } = snap
  const [editing, setEditing] = useState(null)      // event_id being price-edited
  const [moving, setMoving] = useState(null)        // event_id whose team list is open
  const [price, setPrice] = useState('')
  const [renaming, setRenaming] = useState(null)    // team name being renamed
  const [name, setName] = useState('')

  function startEdit(pick) {
    setEditing(pick.event_id)
    setPrice(String(pick.price))
  }

  function commitEdit(event) {
    event.preventDefault()
    const parsed = parseInt(price, 10)
    if (Number.isFinite(parsed)) onEdit({ event_id: editing, price: parsed })
    setEditing(null)
  }

  function startRename(team) {
    setRenaming(team.name)
    setName(team.name)
  }

  function commitRename(event) {
    event.preventDefault()
    const trimmed = name.trim()
    // A no-op rename still round-trips through the backend without this guard, which
    // rewrites the log for nothing.
    if (trimmed && trimmed !== renaming) onRename(renaming, trimmed)
    setRenaming(null)
  }

  const total = league.teams * league.roster_spots

  // A player missing from the frozen board (signed after the freeze, say) is worth $0
  // here and is counted, so the tooltip can say so rather than the total quietly
  // undercounting.
  const boardValue = useMemo(() => {
    if (!prices) return null
    const out = {}
    for (const team of teams) {
      const active = team.roster.filter((p) => !p.ir)
      out[team.name] = {
        value: active.reduce((sum, p) => sum + (prices.get(p.person_id) ?? 0), 0),
        unpriced: active.filter((p) => !prices.has(p.person_id)).length,
      }
    }
    return out
  }, [prices, teams])

  // One row. Shared by the active list and the IR list so the two can never drift in
  // what they let you do -- an IR'd player's price still needs correcting, and he still
  // needs to be movable to the team that actually owns him.
  //
  // CALLED AS A FUNCTION, `{pickRow(pick, team)}`, NOT RENDERED AS `<PickRow />`. A
  // component declared inside another component is a NEW TYPE on every render, so React
  // unmounts and remounts its whole subtree each time the parent re-renders -- and this
  // parent re-renders on every keystroke, because the price input is controlled by
  // `price` state up here. As an element that would tear down and rebuild the input
  // mid-edit, losing the cursor. Calling it inlines the JSX with no component boundary,
  // so the input is the same DOM node from focus to submit.
  function pickRow(pick, team) {
    if (editing === pick.event_id) {
      return (
        <form className="edit-row" onSubmit={commitEdit}>
          <span className="grow">{pick.name}</span>
          <input
            type="number"
            value={price}
            autoFocus
            onChange={(e) => setPrice(e.target.value)}
            onBlur={() => setEditing(null)}
          />
          <button type="submit">ok</button>
        </form>
      )
    }
    return (
      <>
        <span className="grow">
          {pick.name}
          {pick.projected === false && (
            <span
              className="no-proj"
              title={'Not in the projections. He is on this roster, but every matchup '
                + 'number models his slot as a waiver-wire stand-in until a projections '
                + 'refresh includes him.'}
            >
              no projection
            </span>
          )}
        </span>
        {/* Outside the name, so a name that wraps never pushes the tag onto its second line. */}
        <InjuryTag pid={pick.person_id} />
        <span className="dim pos">{pick.positions.join('/')}</span>
        <button
          className="price-button"
          disabled={busy}
          title="Correct the price"
          onClick={() => startEdit(pick)}
        >
          ${pick.price}
        </button>
        {/* Moving a pick is the same `edit` the price uses, with `team`
            instead of `price` -- the backend re-checks both rosters'
            budgets on the replay, so an unaffordable move is refused.
            A BUTTON UNTIL USED. The team list was an 88px dropdown on every row, the
            widest thing on it, and it squeezed names to a few letters on a four-column
            page. It is the rarest edit here (in season the ESPN sync makes the moves),
            so it costs one icon until clicked. */}
        {moving === pick.event_id ? (
          <select
            className="move"
            value={team.name}
            disabled={busy}
            autoFocus
            ref={openPicker}
            title="Move this pick to another team"
            onBlur={() => setMoving(null)}
            onKeyDown={(e) => { if (e.key === 'Escape') setMoving(null) }}
            onChange={(e) => {
              setMoving(null)
              onEdit({ event_id: pick.event_id, team: e.target.value })
            }}
          >
            {league.team_names.map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
          </select>
        ) : (
          <button
            className="move-button"
            disabled={busy}
            title="Move this pick to another team"
            onClick={() => setMoving(pick.event_id)}
          >
            ⇄
          </button>
        )}
        {/* The IR toggle, and the same `edit` again. Disabled when the IR slots are full
            rather than letting the backend refuse it: unlike a budget, "you have two IR
            slots and both are used" is a fact already on screen beside the button, so a
            click that cannot work is just noise. */}
        {season && <button
          className={`ir-button ${pick.ir ? 'on' : ''}`}
          disabled={busy || (!pick.ir && team.ir_free <= 0)}
          title={pick.ir
            ? 'Activate — he counts again from the next matchup'
            : team.ir_free > 0
              ? 'Move to IR — he stops contributing to every matchup number'
              : `Both IR slots are in use`}
          onClick={() => onEdit({ event_id: pick.event_id, ir: !pick.ir })}
        >
          {pick.ir ? 'activate' : 'IR'}
        </button>}
        <button
          className="link"
          disabled={busy}
          title="Remove this pick"
          onClick={() => onDelete(pick.event_id)}
        >
          ×
        </button>
      </>
    )
  }

  return (
    <section className="rosters">
      {children}
      <div className="rosters-head">
        <h2>Every roster</h2>
        <span className="dim">
          {/* In season IR bodies sit outside the slot count, so "of N" stops meaning much. */}
          {season ? `${draft.picks_made} roster entries` : `${draft.picks_made} of ${total} picks recorded`}
          {' '}· click a name to rename, a price to correct it, or move a pick to the team
          that actually won it{season && ', or park an injured player on IR'}
        </span>
        <button className="ghost" disabled={busy || !draft.picks_made} onClick={onUndo}>
          Undo last pick
        </button>
      </div>

      <div className="roster-grid">
        {teams.map((team) => {
          const active = team.roster.filter((p) => !p.ir)
          const injured = team.roster.filter((p) => p.ir)
          return (
          <div key={team.name} className={`roster-card ${team.is_me ? 'mine' : ''}`}>
            <header>
              {renaming === team.name ? (
                <form className="rename" onSubmit={commitRename}>
                  <input
                    value={name}
                    autoFocus
                    maxLength={40}
                    onChange={(e) => setName(e.target.value)}
                    onBlur={commitRename}
                    onKeyDown={(e) => { if (e.key === 'Escape') setRenaming(null) }}
                  />
                </form>
              ) : (
                <button
                  className="team-name"
                  title="Rename this team — its picks move with the name"
                  onClick={() => startRename(team)}
                >
                  {team.name}
                  {team.is_me && <span className="mine-tag">you</span>}
                </button>
              )}
              {boardValue && (
                <span
                  className="board-value"
                  title={'Pre-draft board value of the active (non-IR) roster: each '
                    + 'player at the frozen pre-draft market price.'
                    + (boardValue[team.name].unpriced
                      ? ` ${boardValue[team.name].unpriced} not on the frozen board, counted at $0.`
                      : '')}
                >
                  board <Money value={Math.round(boardValue[team.name].value)} />
                </span>
              )}
              <span className="roster-money">
                <Money value={team.spent} /> spent · <Money value={team.budget_remaining} /> left
              </span>
            </header>

            <div className="roster-meta">
              <span>{team.filled}/{league.roster_spots} filled</span>
              {!season && <span>max bid <Money value={team.max_bid} /></span>}
              {team.uncovered_positions.length > 0 && (
                <span className="gap" title="Position minimums are advice, not a refusal">
                  needs {team.uncovered_positions.join(', ')}
                </span>
              )}
            </div>

            <ul className="roster-picks">
              {[...active].sort((a, b) => b.price - a.price).map((pick) => (
                <li key={pick.event_id}>{pickRow(pick, team)}</li>
              ))}
              {active.length === 0 && <li className="dim">No active players</li>}
            </ul>

            {/* THE IR BLOCK IS ALWAYS SHOWN, empty slots included. A team with nobody
                hurt still has two slots, and a section that only appears once you have
                used it is a section you do not know exists. The empty rows also make the
                open-active-slot arithmetic visible: each body in here is one more
                stand-in in every matchup number on the League board. */}
            {season && league.ir_slots > 0 && (
              <div className="ir-block">
                <div className="ir-head">
                  injured reserve
                  <span className="dim">{team.ir_used}/{team.ir_slots}</span>
                </div>
                <ul className="roster-picks">
                  {[...injured].sort((a, b) => b.price - a.price).map((pick) => (
                    <li key={pick.event_id} className="on-ir">
                      {pickRow(pick, team)}
                    </li>
                  ))}
                  {Array.from({ length: Math.max(0, team.ir_free) }).map((_, i) => (
                    <li key={`empty-${i}`} className="ir-empty dim">empty</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
          )
        })}
      </div>
    </section>
  )
}
