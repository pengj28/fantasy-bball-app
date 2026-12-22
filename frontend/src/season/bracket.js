// The playoff bracket's arithmetic. Pure functions, testable without a DOM, like fold.js.
//
// THE MODEL. Every slot of every match holds a probability distribution over the seeds
// that could be standing in it. A seed slot is certain ({7: 1}). A "winner of match m"
// slot is m's winner distribution, which is
//
//   P(a wins m) = P(a reaches m) · Σ_b P(b reaches m) · p(a beats b)
//
// summed over the possible opponents b in the other slot. The two slots of a match come
// from disjoint halves of the bracket, so who reaches one is independent of who reaches
// the other, and the product is exact -- no simulation needed. `p` is one League Board
// cell: a single average week, which is what one playoff round is here.
//
// A PICK replaces a match's winner distribution with certainty ({pick: 1}), and every
// later round recomputes from it. Locked picks are matches ESPN has already decided.

// seed -> probability, as a plain object keyed by seed number.
function point(seed) {
  return { [seed]: 1 }
}

// The seeds that can EVER reach each match, ignoring picks: { matchId: Set(seed) }.
export function reachable(rounds) {
  const out = {}
  for (const round of rounds) {
    for (const match of round.matches) {
      const seeds = new Set()
      for (const slot of match.slots) {
        if (slot.seed != null) seeds.add(slot.seed)
        else for (const s of out[slot.from]) seeds.add(s)
      }
      out[match.id] = seeds
    }
  }
  return out
}

// Resolve the whole bracket.
//
//   rounds  [{ matches: [{ id, slots: [{seed} | {from}], winner }] }]   (from the API)
//   beats   (seedA, seedB) => P(A beats B), or null when unknown (an unlinked team)
//   picks   { matchId: seed }   the user's choices; ignored where no longer possible
//
// Returns { matches: { id: { slots: [dist, dist], win: dist, pick, locked } },
//           champion: dist, unknown: bool }. `unknown` says some pairing had no
// probability and was counted as a coin flip.
export function resolve(rounds, beats, picks = {}) {
  const matches = {}
  let unknown = false
  const p = (a, b) => {
    const value = beats(a, b)
    if (value == null || !Number.isFinite(value)) {
      unknown = true
      return 0.5
    }
    return value
  }

  let last = null
  for (const round of rounds) {
    for (const match of round.matches) {
      const slots = match.slots.map((slot) =>
        slot.seed != null ? point(slot.seed) : matches[slot.from].win
      )
      const locked = match.winner != null
      const wanted = locked ? match.winner : picks[match.id]
      const possible = wanted != null && slots.some((dist) => (dist[wanted] ?? 0) > 0)
      let win
      if (possible) {
        win = point(wanted)
      } else {
        win = {}
        const [left, right] = slots
        for (const [a, pa] of Object.entries(left)) {
          for (const [b, pb] of Object.entries(right)) {
            const ab = p(Number(a), Number(b))
            win[a] = (win[a] ?? 0) + pa * pb * ab
            win[b] = (win[b] ?? 0) + pa * pb * (1 - ab)
          }
        }
      }
      matches[match.id] = {
        slots,
        win,
        pick: possible ? Number(wanted) : null,
        locked: locked && possible,
      }
      last = match.id
    }
  }
  return { matches, champion: last ? matches[last].win : {}, unknown }
}

// The picks after the user clicks `seed` in match `matchId`.
//
// Clicking the current pick clears it, and with it every later pick of the same seed,
// which depended on it. Clicking anything else picks it -- and, since a seed can only
// win a match it has reached, also picks it in every earlier match on its way there.
// Picks that no longer fit (a later round that had picked the team just knocked out)
// are dropped by `prune`.
export function toggle(rounds, picks, matchId, seed) {
  const next = { ...picks }
  const order = rounds.flatMap((round) => round.matches)
  const index = order.findIndex((m) => m.id === matchId)
  if (next[matchId] === seed) {
    for (const match of order.slice(index)) {
      if (next[match.id] === seed) delete next[match.id]
    }
    return prune(rounds, next)
  }
  const can = reachable(rounds)
  const byId = Object.fromEntries(order.map((m) => [m.id, m]))
  const claim = (id) => {
    next[id] = seed
    for (const slot of byId[id].slots) {
      if (slot.from != null && can[slot.from].has(seed)) claim(slot.from)
    }
  }
  claim(matchId)
  return prune(rounds, next)
}

// Drop every pick that its match can no longer produce, round by round.
export function prune(rounds, picks) {
  const next = { ...picks }
  const winner = {}                       // matchId -> Set of seeds still possible
  for (const round of rounds) {
    for (const match of round.matches) {
      const seeds = new Set()
      for (const slot of match.slots) {
        if (slot.seed != null) seeds.add(slot.seed)
        else for (const s of winner[slot.from]) seeds.add(s)
      }
      const fixed = match.winner ?? next[match.id]
      if (next[match.id] != null && !seeds.has(next[match.id])) delete next[match.id]
      winner[match.id] = fixed != null && seeds.has(fixed) ? new Set([fixed]) : seeds
    }
  }
  return next
}

// Per seed, the chance of winning each round: { seed: [P(win round 1), ...] }.
// A bye counts as winning round one for certain -- the seed is in round two either way.
export function advancement(rounds, resolved, seeds) {
  const out = Object.fromEntries(seeds.map((s) => [s, rounds.map(() => 0)]))
  rounds.forEach((round, r) => {
    const playing = new Set()
    for (const match of round.matches) {
      for (const [seed, prob] of Object.entries(resolved.matches[match.id].win)) {
        if (out[seed]) out[seed][r] += prob
      }
      for (const dist of resolved.matches[match.id].slots) {
        for (const seed of Object.keys(dist)) playing.add(Number(seed))
      }
    }
    // A seed that skips this round entirely (a bye) carries its previous chance over.
    for (const seed of seeds) {
      if (!playing.has(seed)) out[seed][r] = r === 0 ? 1 : out[seed][r - 1]
    }
  })
  return out
}

// Who stands in each slot of each match, or null while it is undecided: { id: [a, b] }.
// A seed slot is its seed; a "winner of" slot is that match's pick, or ESPN's result.
// Nothing is projected forward -- a slot is filled only by a decision.
export function known(rounds, picks) {
  const winner = {}
  const out = {}
  for (const round of rounds) {
    for (const match of round.matches) {
      const teams = match.slots.map((slot) => (slot.seed != null ? slot.seed : winner[slot.from] ?? null))
      out[match.id] = teams
      const fixed = match.winner ?? picks[match.id]
      winner[match.id] = teams.every((t) => t != null) && teams.includes(fixed) ? fixed : null
    }
  }
  return out
}

// Keep only the picks that are decided between two known teams. After a round-one pick
// is taken back, the round-two pick that followed from it has no opponent any more, and
// a bracket that fills only on clicks must not keep half of a matchup. Repeated until
// nothing changes, since dropping one pick can unseat the next round's.
export function settle(rounds, picks) {
  let next = { ...picks }
  for (;;) {
    const teams = known(rounds, next)
    const kept = Object.fromEntries(Object.entries(next).filter(([id, seed]) => {
      const pair = teams[id]
      return pair && pair.every((t) => t != null) && pair.includes(seed)
    }))
    if (Object.keys(kept).length === Object.keys(next).length) return kept
    next = kept
  }
}
