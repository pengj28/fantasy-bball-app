import { createContext, useCallback, useContext } from 'react'

// ESPN'S INJURY DESIGNATION, as a tag beside a player's name, wherever a name is shown.
//
// One fetch for the whole app (`/api/injuries`, polled in SeasonApp) and a context, so
// no tab's own endpoint has to carry it and a tab added later only needs the tag. The
// draft helper never provides the context, so in the shared components it renders
// nothing there.
//
// DISPLAY ONLY. Nothing the model computes reads this; an injury reaches the numbers
// through IR slots and the game logs.
//
// OUT and DAY_TO_DAY must be told apart at a glance: OUT is a solid red pill, day-to-day
// an orange outline. Both differ from the yellow IR outline, because a player on IR is
// usually also OUT and the two tags then sit side by side.
export const InjuryContext = createContext(null)

const TAGS = {
  OUT: { label: 'OUT', cls: 'out', title: 'Out' },
  DAY_TO_DAY: { label: 'DTD', cls: 'dtd', title: 'Day-to-day' },
  SUSPENSION: { label: 'SUSP', cls: 'susp', title: 'Suspended' },
}

function tagFor(injuries, personId) {
  const status = injuries?.players?.[personId]
  if (!status) return null
  return TAGS[status] ?? { label: status.replaceAll('_', ' '), cls: 'other', title: status }
}

export function InjuryTag({ pid }) {
  const tag = tagFor(useContext(InjuryContext), pid)
  if (!tag) return null
  return (
    <span className={`inj-tag ${tag.cls}`} title={`ESPN: ${tag.title}`}>{tag.label}</span>
  )
}

// For places a tag cannot go, like an <option>: ' (OUT)', or '' when healthy.
export function useInjuryText() {
  const injuries = useContext(InjuryContext)
  return (pid) => {
    const tag = tagFor(injuries, pid)
    return tag ? ` (${tag.label})` : ''
  }
}

// The Healthy filter (Waivers, Player stats): a player counts as healthy with no
// designation or a day-to-day one -- DTD usually still plays, so hiding him would hide
// most of a streaming list. OUT, suspended and anything else ESPN invents are not.
// Before the first fetch lands everybody counts as healthy, so the filter never blanks
// a list while it waits. Memoised on the injury payload, so a list can put it in a
// useMemo's dependencies and re-filter only when the tags actually change.
const PLAYS = new Set(['DAY_TO_DAY'])

export function useIsHealthy() {
  const injuries = useContext(InjuryContext)
  return useCallback((pid) => {
    const status = injuries?.players?.[pid]
    return !status || PLAYS.has(status)
  }, [injuries])
}

// The toggle itself: two buttons, the lit one carrying `on`. `buttonClass` lets each tab
// dress it in its own controls' style (Player stats' chips, the waiver sort buttons).
// `hiddenCount`, when given, says how many rows the Healthy filter is hiding right now.
export function HealthToggle({ healthy, onChange, buttonClass = '', hiddenCount }) {
  return (
    <>
      <button
        type="button"
        className={`${buttonClass} ${healthy ? '' : 'on'}`}
        onClick={() => onChange(false)}
        title="Show every player, injured or not"
      >
        All
      </button>
      <button
        type="button"
        className={`${buttonClass} ${healthy ? 'on' : ''}`}
        onClick={() => onChange(true)}
        title="Hide players ESPN lists as OUT or suspended. Day-to-day counts as healthy."
      >
        Healthy
      </button>
      {healthy && hiddenCount > 0 && (
        <span className="dim">{hiddenCount} injured hidden</span>
      )}
    </>
  )
}
