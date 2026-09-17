# Build plan

The phase-by-phase plan for the auction engine, with what is done and what is not.

Three documents, three jobs. **`REBUILD_PROMPT.md` is the specification** — the league
constraints, the maths, the landmines, and the open problem. **`CLAUDE.md` is the working
agreement** — git, secrets, the rules that bite. **This file is the route through them**:
what order the work happens in, what "done" means for each step, and where the build
currently stands.

Where this file and `REBUILD_PROMPT.md` disagree about the *maths*, the spec wins and
this file is stale — except for the discrepancies recorded under
[Corrections to the spec](#corrections-to-the-spec), which are places the spec is wrong
and the code deliberately does something else.

---

## Project rules

### A. Hard league constraints — never redesign these

From spec §2. These are facts about the league, not modelling choices.

| Setting | Value |
|---|---|
| Format | H2H **Each Category**, weekly, **win = take ≥5 of 9** |
| Categories | FG%, FT%, 3PM, PTS, REB, AST, STL, BLK, TO (**TO: lower is better**) |
| Teams | 16 |
| Budget | $200/team ($3,200 total), min bid $1 |
| Roster | 9 spots; **7 contribute**, 2 bench do not |
| Lineups | Daily → durability matters |
| Positions | ≥1 each of PG/SG/SF/PF/C; **max 3 C** |

Teams, budget and roster spots are runtime-mutable settings shipped with these defaults.
The ≥5-of-9 threshold is what justifies the Poisson-binomial objective over a linear sum
of category win probabilities — it is load-bearing, not a detail.

**Objective:** maximise weekly matchup wins, **weighted toward beating the top teams** —
not average-opponent win rate, which you can inflate by farming weak teams.

### B. Working rules

`CLAUDE.md` is authoritative. In brief:

- **Claude commits at checkpoints. The human pushes.** Never `git push`, `pull` or `fetch`.
- **Never commit:** `backend/data/hashtag_projections.html` (paid Patreon content), ESPN
  cookies, `.env`, `draft_log.jsonl`, `settings.json`, `overrides.json`. All gitignored.
- **Settings are read at call time.** Never `TEAMS = get_settings().teams` at module
  scope — it bakes in the config at first import and silently ignores every later edit.
  This has already caused one real mid-draft-class bug.
- **Tests must never write `backend/data/settings.json`.** `conftest.py` redirects
  persistence via `FBB_SETTINGS_PATH`. A prior run left `roster_spots: 13` in the live
  config and nothing surfaced it.
- **Constants carry provenance.** `constants.py` groups them FITTED / STRUCTURAL / GUESS.
  Never "tune" a FITTED constant — there is a data fit behind it. Never tune a GUESS
  constant against a small sample either; see [rule D](#d-verification-discipline).

### C. Modelling invariants

The spec's §11 lists 20 landmines, each a real bug found by running the thing. Several are
invisible to unit tests and to reading the formulas. Current state:

| # | Landmine | Status |
|---|---|---|
| 15 | Accent-fold both sides of every name comparison | ✅ Phase 0 |
| 16 | Active players win name collisions | ✅ Phase 0 |
| 17 | Rookie ids name-derived, not positional | ✅ Phase 0 |
| 18 | Column lookup by header text, never index | ✅ Phase 0 |
| 19 | GridView repeats its header as `<td>`s every 12 rows | ✅ Phase 0 |
| 12 | No GP shrinkage on an already-forecast GP column | ✅ Phase 0 |
| 20 | Percentages never blended, stored or valued directly | ✅ Phase 0 + 1 |
| 7 | G-score reference pool must be bootstrapped | ✅ Phase 1 |
| 8 | Replacement rank calibrated, not assumed | ✅ Phase 1 |
| 9 | Weekly units inside the G-score ratio | ✅ Phase 1 |
| 10 | Schedule variance dominates for high-rate categories | ✅ Phase 1 |
| 11 | Durability linear in **both** layers | ✅ Phase 1 |
| 1 | Fit-delta baseline must be the NEUTRAL fully-imputed state | ✅ Phase 3 |
| 2 | Marginal value vs an *empty slot* is the wrong counterfactual | ✅ Phase 3 |
| 3 | Zero real picks ≠ zero willingness to pay | ⚠️ Phase 5 — see below |
| 4 | The 0/0 fit ratio — pool λ globally, never per-player | ✅ Phase 5 |
| 5 | Punt marginals deflate the blend's scale — slope-normalise | ✅ Phase 4 |
| 6 | Current-roster punt fit is mathematically anti-punt | ✅ Phase 4 |
| 13 | The WTP curve is not smooth — don't bisect it | ✅ Phase 5 |
| 14 | The `+$1` bargain artifact | ✅ Phase 5 |

Plus two invariants this build established that the spec states only implicitly:

- **σ and τ in the G-score denominator are category-level pool constants, not
  per-player.** A per-player denominator breaks the G-score's affineness in μ, and the
  paper's `E[cats won] = ½[9 + const·ΣG_c]` theorem stops holding — which would quietly
  invalidate using the aggregate as the linearised value everything downstream leans on.
- **The volume-weighted `p̄` is what makes `mean(i)` exactly zero.** Not a refinement:
  `Σ a_q(p_q − p̄) = Σ makes − p̄·Σ attempts = 0` holds *only* for the volume-weighted
  anchor, which is why percentage G-scores need no centering term.

### D. Verification discipline

- **Eyeball the board after every structural change.** Three of this system's worst bugs
  were invisible to unit tests and obvious within 30 seconds of looking at real output.
  `check_import.py` for the pool, `check_board.py` for the prices, `check_bids.py`
  for the live board and the WTP noise floor.
- **Stand up the harness before tuning anything.** A knob sweep has already been run and
  produced nothing: every 95% CI straddled zero at N=10/config. **Tuning constants
  against under-powered noise is indistinguishable from placebo.**
- **Report honestly.** "Measured and currently unfavourable" is a legitimate state to hand
  back. A number never re-validated after the fixes that landed under it is
  **unvalidated**, not validated.
- **Treat any single-run comparison as noise.** Report SEM and a 95% CI on every number.

---

## Status at a glance

| Phase | Scope | Spec | State |
|---|---|---|---|
| 0 | Data layer | §16.1, §3 | ✅ done |
| 1 | Static layer | §16.2, §4, §7.1–7.2 | ✅ done |
| 2 | Draft state & position rules | §9.1, §10 | ✅ done |
| 3 | Live layer (Model B) | §16.3, §4.1–4.2, §5 | ✅ done |
| 4 | Punt ensemble | §6 | ✅ done |
| 5 | Bids & highlighting | §7.3, §8 | ✅ built, one finding open |
| 6 | API | §9.2–9.3, §15 | ✅ done |
| 7 | Frontend | §9.5, §15 | ✅ draft helper; 3 tabs deferred |
| 8 | Self-play harness | §16.4, §13.2–13.3 | ⬜ |
| 9 | The open problem | §16.5, §12 | ⬜ |

**281 backend tests + 7 frontend tests passing.** The tool is usable: one command, one
URL, keyboard-driven live entry. Three of the five planned tabs are not built.

---

## Phase 0 — Data layer ✅

*Commits `de43a0d`, `d213a1c`, `c6f45ac`. Spec §3, §16.1.*

Nothing downstream is meaningful without a pool that loads at real depth with real
positions.

- [x] Hashtag GridView parser, stdlib only, **keyed by header text**
- [x] Makes/attempts mandatory — a percentage-only source is disqualified
- [x] Loud guards: `MIN_PLAYERS = 200`, `MAX_PLAUSIBLE_PPG = 60`
- [x] Identity resolution to NBA `PERSON_ID`, accent-folded both sides
- [x] Active players win suffix collisions; manual alias table; conservative suggestions
- [x] Rookies get stable CRC32-of-name synthetic ids above 900,000,000
- [x] Canonical frozen schema, per-game rates, **no FG%/FT% field**
- [x] Runtime-mutable settings, read at call time, `FBB_SETTINGS_PATH` for tests
- [x] Manual override layer; unknown field names **raise**
- [x] GP shrinkage module present and **disabled** behind a named flag
- [x] `check_import.py`

**Verified:** 428 players (144 rostered-tier, 284 spare), real ESPN position tokens, 392
identities matched, 36 rookies on synthetic ids, zero unresolved spelling variants, zero
id collisions.

**Finding worth keeping:** Hashtag transliterates *inconsistently* — it keeps umlauts and
acutes but strips carons and cedillas ("Alperen Sengün", "Vít Krejcí", plain "Nikola
Jokic"). Neither side of the join can be assumed to be the accented one, which is why
folding happens on both sides. Tests assert on person ids, not spellings, because the
NBA static list's own spelling changes between package versions.

## Phase 1 — Static layer ✅

*Commit `6791cc3`. Spec §4.3–4.5, §7.1–7.2, §16.2.*

- [x] `model/variance.py` — weekly μ and τ, **one implementation shared by both layers**
- [x] Schedule variance `Var[G]·r²` included and dominant for high-rate categories
- [x] Quasi-Poisson dispersion φ applied per category
- [x] Availability via law of total variance; **linear**, never sqrt
- [x] Percentage categories omit the schedule term; binomial makes, fixed denominator
- [x] `model/gscore.py` — G-scores with the **one-pass reference-pool bootstrap**
- [x] Volume-weighted percentage impact; TO negated at a named step
- [x] `baseline_value = aggregate × (gp/82)^1.0`, durability applied exactly once
- [x] `pricing/replacement.py` — per-position levels, **rank calibrated by binary search**
- [x] Multi-position players measured against their lowest eligible level
- [x] `pricing/market.py` — exchange rate, market price, inflation ticker
- [x] `pricing/board.py` — cached on projections mtime + settings version
- [x] `check_board.py`
- [ ] **Empirical τ** — real week-to-week SD for players with ≥8 weeks of game logs,
      overriding the parametric default. Deferred: needs a historical game-log fetch
      layer with its own network and caching concerns. Percentage categories stay
      parametric by design (a deliberate scope cut in the spec).

**Verified against §13.4's reference shape — `check_board.py` PASSES:**

- 145 of 428 clear replacement against a league that rosters exactly 144
- Top five are Jokić $108 / SGA $93 / Wembanyama $91 / Dončić $73 / Tatum $54
- Tail bottoms out at $1; $3,057 allocated against $3,056 spendable
- Replacement rank calibrated to 47; the naive "one starter per position" rank of 16
  reaches under 60% of the target on the same pool
- Reference-pool G-scores average to zero in all nine categories
- τ inflates denominators 1.29× (AST) to 2.15× (STL) over a plain Z-score

**Observation:** VOR is deliberately **not** monotone in baseline value. Nembhard carries
positive VOR off the thinner PG floor while higher-valued SF-eligible players do not.
That is positional scarcity working, not an ordering bug.

## Phase 2 — Draft state & position rules ✅

*Commit `3da1822`. Spec §9.1, §10.*

- [x] Event-sourced append-only log, JSON lines, `record` / `edit` / `delete`
- [x] Rosters and budgets **derived by replay**; full re-derivation per mutation, no
      incremental-update machinery
- [x] Undo (appends a delete, so the log stays append-only and the undo is auditable)
- [x] Edit-any — amend a price 3 picks back without undoing the good ones
- [x] Crash recovery, which is just replaying the file; fsync per entry
- [x] Export/import as one-button backup, validated before anything is written
- [x] Purchase validation: valid team, price ≥ $1, not already drafted, roster not full,
      sufficient budget (with the $1-per-other-unfilled-slot reserve)
- [x] **Position eligibility deliberately NOT enforced** — surfaced as gaps, never a refusal
- [x] Position coverage as **bipartite matching** (Kuhn's, exact)
- [x] Max-3-C as a count of C-**eligible** rostered players
- [x] Cheap sequential heuristic (`slot_guidance`) for steering imputation
- [x] **What-if preview** (§9.3) — landed here rather than in Phase 6, because it is just
      an overlaid `DraftState` and every consumer already reads one

**Checkpoint met:** record → undo → replay roundtrip is exact.

**Verified end to end** on the real pool: budget and max-bid track correctly through six
purchases, a $90 bid is refused with "$48 left with 5 spots to fill, so the most they can
spend on one player is $44", an edit to pick 1 preserves draft order, and reloading from
disk after an undo agrees exactly with in-memory state.

**Design note — `event_id` identifies the purchase, not the log line.** A record creates
it; edits and deletes name the same id to act on it. That is what makes "an edit updates
in place" work, and ids are never reused, so a retired id stays retired.

**Bug caught by its own test:** `slot_guidance` could emit `require=('C',)` and
`exclude=('C',)` together, so `accepts` rejected every candidate. A required position now
outranks the centre cap — an illegal-by-count roster is recoverable, an uncoverable one
is not.

## Phase 3 — Live layer, Model B ✅

*Commit `bd13493`. Spec §4.1–4.2, §5, §16.3.*

- [x] Category win probability via vectorised `scipy.special.ndtr`; `var == 0` → 0.5;
      sign flipped for TO at a named step
- [x] **Poisson-binomial DP** for `P(≥5 of 9)`, vectorised over leading axes
- [x] Opponent imputation to a full 9-man roster, stand-ins are **real undrafted players**
- [x] Stand-in targets converted at the **frozen** pre-draft rate
- [x] Imputation **per-team independent** (teams may share a stand-in)
- [x] Contributing lineup = top 7 of 9 by baseline value
- [x] Top-team weighting: z-scored strengths, softmax β = 1.5, ranked by G-score baseline
- [x] Marginal value with **both sides imputed**; de-dupe against your own roster
- [x] `excluded_categories` zeroing p_c **before** the DP
- [x] Multi-exclusion-set variant — verified equal to separate calls, and 4× faster
- [x] Neutral pre-draft baseline state, cached, built by running the ordinary machinery
      on an empty draft rather than a special-cased path

**CHECKPOINT MET: fit delta is exactly `0.0e+00`** at pick 0 across all 145 candidates —
not approximately, exactly. Landmines 1 and 2 are both closed.

Also verified: the Balanced base objective at pick 0 is **exactly 0.5** (every team
symmetric ⇒ a true coin flip, which exercises imputation, lineups, all nine Φ values, the
DP and the weighting in one number); opponent weights come out **exactly uniform** at
pick 0 and sharpen once picks differentiate teams; a 9-strategy ensemble over 145
candidates × 15 opponents runs in **7 ms** (vs 28 ms as separate passes).

**Behavioural check.** After buying Wembanyama + Holmgren + Davis, the players whose fit
delta *falls* are other shot-blocking bigs (mean BLK G-score +0.86 vs +0.01 for the
risers) and the board steers toward guards. The signal has the right sign, not just a
non-zero magnitude.

**Float-exactness fix worth keeping.** The base objective was originally computed
separately from the candidate batch, which meant `sum(win * weights)` for one and
`win @ weights` for the other. Those accumulate in different orders and disagree by an
ULP, so a candidate who displaces nobody scored `5.6e-17` rather than 0 — and fit delta
was exactly 0 at pick 0 only because the same error cancelled on both sides. The base is
now carried as row 0 of the same batch, making both facts structural rather than lucky.

**Documented wart — positional noise in `strength`.** Opponent ranking uses Σbaseline
over the full 9 (§5.2). Since `baseline = VOR + replacement_level` and every team rosters
exactly 9, the Σ of replacement levels is an offset that moves only with which POSITIONS
a team's stand-ins occupy. Two teams spending the same money acquire the same total VOR —
the pricing layer is internally consistent — yet differ in Σbaseline by that positional
term. Concretely, buying Jokić at his fair $108 leaves PG-heavy stand-ins at the deepest
replacement level (−1.121), so that team's projected strength lands *below* an unspent
team's. Implemented as specced and pinned by a test; flagged as a Phase 9 item rather
than "fixed", because §12 forbids tuning without the harness.

## Phase 4 — Punt ensemble ✅

*Commit `a0b3ed9`. Spec §6.*

- [x] 9-strategy menu, single and double punts only
- [x] Viability from three z-scored components: fit **0.70**, supply 0.15, contestedness
      0.15, with `FIT + 2·REST = 1` asserted
- [x] Roster fit at a **strategy-consistent end-state roster**, filled with the best
      *affordable* build-relevant players (landmine 6)
- [x] **Slope normalisation** by (Balanced slope / strategy slope), using the exact
      derivative `dP(≥5)/dp_c = P(exactly 4 of the other 8)` (landmine 5)
- [x] Temperature-annealed softmax, 3.0 → 0.4 in league-wide fill fraction
- [x] Manual punt lock as a hard superset filter, renormalised, raising when impossible —
      and still anchored to Balanced even when the lock filters Balanced out
- [x] Opponent build inference from **real picks only**, gated on picks and margin
- [x] Unsummed **normalised** per-strategy marginals exposed for UI chips

**Landmine 6, demonstrated rather than asserted.** A test computes *both* evaluations on
a roster of elite bigs with dreadful FT%. The current-roster evaluation ranks **Balanced
#1** — the anti-punt failure mode reproduced exactly. The end-state evaluation ranks a
**punt build #1**, and the punt gains more from the switch than Balanced does. Note that
at a *full* roster the two necessarily coincide: with no picks left there is no future
for a build to exploit, so strategy standings are meaningless there.

**Landmine 5.** Every punt build's normalisation factor is > 1, scaling it back up toward
Balanced's level. Replicating the spec's own commitment experiment (greedily drafting an
increasingly committed Punt FT%+TO roster at 1/3/5/7/9 picks) gives 1.437 → 1.054 → 1.063
→ 1.109 → 1.082. The spec measured 1.109 → 0.872 → 0.662 → 0.776 → 0.859 on a different
pool and greedy policy; the *shape* replicates (dip then recover) and, more importantly,
so does the property that matters — a bounded band with **no runaway inflation**.

**A real numerical bug, found and fixed.** At pick 0 all 16 projected teams are bitwise
identical, so every contestedness score must be exactly 0. But `values.std(axis=0)` does
**not** return zero on identical data — NumPy's strided-axis reduction leaves ~1e-14
residuals where the contiguous 1-D path returns exactly 0.0. A `spread > 0` guard passed
on that dust, the division turned it into ±1 z-scores, and those fed viability at weight
0.15. Plausible-looking numbers, wrong for a structural reason, at exactly the state
every draft starts from. Fixed with `model/numerics.py::safe_zscore`, which tests spread
*relative to the data's scale*; `opponent_weights` now uses it too, where the same hazard
would have handed one arbitrary team the entire top-team prior.

**Finding worth keeping: Punt TO is inferred often, and correctly.** A roster of the five
best players in the pool reads as a turnover punt. That is not noise — the spec records
that TOV's G-score correlates strongly negatively with the sum of every other category's
(r ≈ −0.5 to −0.8), because the players who fill the other eight categories are the
high-usage ones who also turn it over. It is also precisely why `VIABILITY_FIT_WEIGHT`
keeps the two roster-agnostic components from outvoting roster fit.

## Phase 5 — Bids & highlighting ✅ built, with one finding open

*Commit `f16ecca`. Spec §7.3, §8.*

- [x] **Opponent bids — additive λ**, pooled **globally**, never per-player
- [x] Opponents priced as the build they are **inferred** to be drafting, each rescaled
      to the Balanced scale at their own roster (landmine 5, applied per team — an
      inferred punter would otherwise read as a soft bidder for structural reasons)
- [x] **Your own bid — price-aware WTP curve**, max bid = where it crosses zero
- [x] Re-impute **only your own team** at `budget − P` per trial price
- [x] **Fixed 9-point grid + isotonic regression** (PAVA), then interpolate the crossing
- [x] Run the lookahead for your seat only, and only over the rosterable tier
- [x] Two caps: budget feasibility, and opponent-budget ceiling
- [x] **Fit delta** (⭐) and **market bargain** (green) as two separate signals
- [x] Bargain threshold **≥ $3**, not > $0
- [x] Star threshold = 90th percentile of positive fit deltas among **visible** rows
- [x] The live exchange rate and the inflation ticker (§7.2's second rate, which phase 1
      left unbuilt — imputation still converts with the frozen one)
- [x] `check_bids.py`

**Generation 1 stayed forbidden.** `test_a_substitutable_player_bids_market_however_small_the_marginals`
pins the reason: at marginals of 1e-4, 1e-1 and 1e-8 alike, a team whose marginal equals
the board average bids *exactly* market. That is the regime where the multiplicative form
priced Curry at $5 against a $45 market.

**CHECKPOINT MET: fit delta is still exactly `0.0` at pick 0**, now routed through nine
strategies, nine slope normalisations and an annealed softmax. It stays bitwise zero
because both sides of the subtraction take the *same* weights, so the phase 3 identity
survives the blend rather than being re-established by luck.

**Landmine 14, counted rather than assumed.** At pick 0 exactly **1 of 145** rows sits at
the ceiling's `+$1`, and **0** rows are tinted green. The $3 threshold is doing visible
work.

**Landmine 13, demonstrated both ways.** A hopped curve is run through bisection and
through grid+isotonic side by side. Bisection samples the midpoint, believes it, and
never looks right of it again; on the shape this board actually produces — a slightly
negative $0 sample followed by strongly positive ones — bisection returns **$0** for a
player worth most of the budget, while the isotonic fit pools that one sample and keeps
the crossing above $100.

### The finding: the WTP curve's noise floor is larger than its signal

This is the honest state of the phase, and it is measured, not suspected.

| Quantity, at pick 0 on the real pool | Value |
|---|---|
| Raw curves that are **not** already non-increasing | **145 of 145** |
| Rosterable rows whose max bid collapses to **$0** | **118 of 145** |
| `wtp($0)` over candidates who **cannot** crack the lineup | mean −0.032, sd 0.013 |
| `wtp($0)` over candidates who **can** | median −0.015, max +0.174 |
| `max_bid − market_price` across the 145 | mean **−$15**, median −$13 |

A candidate who cannot crack the top 7 has no effect on the lineup, so every one of them
should return the *same* number — whatever having one fewer slot to fill is worth. They
do not: they spread over a band of ±0.013 and sit systematically **negative**, when
buying a free player who also enriches every remaining slot should be positive.

**Mechanism, as far as it has been traced.** The hops are not random and not per-player:
every candidate's curve bends at the *same* grid indices, because the stand-in set is a
function of the budget, not of the candidate. Two contributors are identified:

1. **A discrete stand-in swap**, exactly as §7.3 describes. At $96 the imputed roster
   holds a gp-25 player whose static baseline (0.21) earns him a lineup spot he cannot
   repay in live production; by $120 the price tier has dropped below him and healthy
   70–80 GP players replace him, so **win probability rises as roster baseline falls**.
2. **A selection-slack asymmetry.** The base fills 9 slots and contributes its best 7,
   discarding 2. Any priced alternative fills 8 and contributes 7, discarding 1. The base
   therefore gets more chances to discard a badly-balanced stand-in, and measures better
   for a reason that has nothing to do with the candidate. This one is inferred from the
   sign and the size, not proven.

Symmetry at pick 0 is *not* the whole explanation: with the base objective pushed to
0.408 by 45 opponent picks, 80 of 82 inert candidates are still negative (mean −0.021).

**What was deliberately not done.** No constant was tuned and no formula was bent to make
the board look better — rule D and the hard rule below both forbid it, and §12 records
that the last sweep produced nothing but CIs straddling zero. §12 already ranks "the
9-point grid, never validated as sufficient" as suspect #1 for why the engine loses; this
is the first direct measurement of that suspicion, and it belongs to phase 9 with a
harness to judge a fix by, not to phase 5 on intuition.

**Landmine 3 is closed in the mechanism the spec names, and recurs through another.** The
opponent-budget **ceiling** is healthy: at pick 0 it reads market + $1 for every row, not
the collapse that once capped Curry at $5. But Curry's *own* max bid comes out $0.00 —
the same symptom arriving through generation 3's crossing rather than generation 1's
ratio. Ticking the box would be dishonest, hence ⚠️ in the table above.

## Phase 6 — API ✅

*Commit `a8bd220`. Spec §9.2–9.3, §15. Single user, one client ⇒ no WebSockets, no realtime infra.*

- [x] **One snapshot endpoint** — board, teams, strategy standings, category strengths,
      history, both exchange rates, and the signals block
- [x] Mutations: purchase / undo / edit / delete / settings / import-export
- [x] **What-if preview** `(person_id, price)` overlaying team state for one computation,
      never touching the log — done in Phase 2, wired up here
- [x] Cache draft-state-independent work; key everything else on the draft
- [x] Category-strengths panel on the projected roster and one synthetic average
      opponent — in `api/`, **display only**, and nothing in `pricing/` imports it

**Budget met with room: a full re-derive after every event is ~290 ms** (min 285, max 299
over 12 consecutive purchases), against a sub-second target. A repeat read off the memo is
**3 ms**. The payload is 338 KB for all 428 rows, which is nothing over localhost and lets
the board filter client-side without a round trip.

**Mutations return the whole snapshot, not an acknowledgement.** That collapses the round
trip you make while the room is still bidding from two to one, and it is why there is no
realtime layer: submit → re-derive → the one screen re-renders.

**Domain errors are the UI copy.** `DraftError` already says *"Me cannot bid $999: $100
left with 8 spots to fill, so the most they can spend on one player is $93"*. That sentence
is passed through verbatim as a 400 and displayed; the API invents no codes of its own.

**§9.4's panel behaves exactly as specified.** At pick 0 all nine bars read **exactly
0.500** — every team is the same imputed roster, so every category is a true coin flip —
and each real pick pulls its categories off that flip. Buying Jokić at $100 moves AST to
.82 and FG% to .69 while dropping PTS to .22 and BLK to .21, which is the honest reading
of spending half a budget on one player.

**A memo keyed on the version counter was wrong, and was caught by writing the test.** The
draft log's version is only unique *within one log*; two different drafts sitting at the
same counter is the normal case, not a contrived one, and a version-keyed memo serves the
first draft's roster for the second with nothing on screen to say so. The key is the
draft's **content** — a pass over at most 144 tuples, against the ~290 ms rebuild it
guards. `test_two_different_drafts_do_not_share_a_memo_entry` constructs the collision
directly rather than through HTTP, so it stays exact.

**The preview is uncached on purpose, and the reason changed.** With a content key,
caching a preview would be *correct* — but the memo is one slot deep, so a preview would
evict the real board and make the next genuine read pay full price, mid-auction. Two tests
pin that it touches neither the log nor the cache.

## Phase 7 — Frontend ✅ the draft helper; three tabs deferred

*Commit `PENDING`. Spec §9.5, §15. Plain JS/JSX, no TypeScript, no state library.*

**Draft day needs one command and one URL.** `npm run build` emits `frontend/dist`, which
the FastAPI app mounts at `/` when it exists — mounted last, so it can never shadow an
`/api` route. A dev server that has to be started alongside the backend is one more thing
that can break at the moment it matters; the spec's own rule about the ESPN feed
(accelerator, never a dependency) applies to build steps too. `npm run dev` still proxies
`/api` for development.

```bash
cd frontend && npm install && npm run build
.venv/bin/python -m uvicorn backend.fbb.api.app:app --port 8000
```

### Built

- [x] **Live entry, keyboard-first** — type 2+ chars → arrows → Enter stages → price →
      Enter records. Enter on a suggestion moves focus to the price field by itself, so
      the whole purchase is one uninterrupted run of keystrokes. `/` refocuses search
      from anywhere.
- [x] **Accent-folded typeahead, both directions** — `src/fold.js` mirrors
      `identity.py::normalize_name`, minus the suffix stripping (a human typing "jr"
      means it as a search term). Verified against real pool spellings: `sengun` →
      *Alperen Sengün*, `schroder` → *Dennis Schröder*, `krejci` → *Vít Krejcí*, and the
      direction that is easy to forget — `jokić` → the pool's bare *Nikola Jokic*.
- [x] **Clicking a board row stages that player**, killing the see-them-then-retype loop
- [x] Prominent hotkey undo (`⌘Z`/`Ctrl-Z`) plus a header button
- [x] Recent-picks list with **edit and delete** — the backend supports edit-any, and
      without UI a mis-typed price three picks back costs the three good entries after it
- [x] My-roster strip: budget, slots, max single bid, uncovered positions, centre-cap warning
- [x] Position filter chips, a board filter, and **VOR > 0 on by default** (144 rows, not 428)
- [x] **Raw per-game stats on the board**, never z-scores
- [x] ⭐ and green tint as **two separate signals**, never collapsed into one number
- [x] Per-strategy chips, strategy standings with a click-to-lock punt filter
- [x] Category-strengths panel with a midline at even money
- [x] What-if preview with a banner saying the view is hypothetical and was not recorded
- [x] League settings modal
- [x] **"Walk-away price, not a bidding policy"** stated in the UI, as §7.3 requires — and
      when most WTP curves are not cleanly declining the footer says so and tells the
      reader to lead with market price. Phase 5's finding is surfaced, not buried.

### Deliberately not built

- **My Team, League Board and Trade Analyzer tabs.** The roster, budget, coverage and
  strengths that "My Team" would hold are in the draft-helper sidebar instead, because
  switching tabs mid-auction is the one thing you cannot afford to do. All-pairs matchup
  probabilities and the trade analyser are post-draft tools and need no draft-day deadline.
- **ESPN feed auto-ingest.** §9.5 calls it an optional accelerator and forbids it being a
  dependency. Manual entry is the mandatory core and it is done.
- **Team selector defaulting to the nominating team.** Nomination order is not tracked
  anywhere in the system, so there is nothing to default to. It is a plain selector.

### Verified in a real browser, not just by tests

Driven end to end with Playwright against the built bundle: typing `sengun` surfaced
*Alperen Sengün*, Enter staged him and moved the cursor to price, `26` + Enter recorded
the purchase, and the whole screen re-derived — budget $200 → $174, slots 9 → 8, max bid
$192 → $167, C dropped off the uncovered list.

**The strengths panel moves with the right sign per category.** After buying Şengün, REB
went to 76% and BLK to 64% while FT% and 3PM fell to 32% — which is exactly his profile,
not merely a number that changed.

**Three bugs the browser caught that no test would have.**

1. The entry row was a flex row of five controls in a 300px column, and the player
   search collapsed to **18px** — unusable, at exactly the moment that field is the
   entire point of the screen. Now wraps, search gets a full row.
2. The FT% strength bar rendered **red at "50%"** before the first pick. The number is
   `0.4999999999999981`: the synthetic opponent is a weighted sum of identical rows,
   which is not bitwise identical to the row itself, and a percentage category divides
   that residue by summed attempts. Eight bars come back exactly 0.5 and the ninth does
   not. Telling the reader they are losing free throws when every team is identical is
   the same failure `safe_zscore` was written for in Phase 4, one layer up, so the fix is
   the same shape: a named tolerance, drawn neutral inside it.
3. A `/favicon.ico` 404 on every load, now an inline SVG.

## Phase 8 — Self-play harness ⬜

*Spec §13.2–13.3, §16.4. **Must exist before any tuning.***

- [ ] 15 price-taking bots with noise, stars-early premium, position-need premium, punt lean
- [ ] **Paired seeds by default** (common random numbers isolating the delta from
      seed-to-seed pool variance)
- [ ] N ≥ 50, preferably N ≥ 200; report SEM and 95% CI on every number
- [ ] **An independent resample scorer** that does not share the engine's variance model —
      resample real player-weeks from game logs and count category wins directly. This is
      the only thing that breaks the circularity of an optimiser grading its own homework
- [ ] Per-draft logging of punt standings, nomination order, and purchases

## Phase 9 — The open problem ⬜

*Spec §12, §16.5. **This is what the rebuild is for.***

The engine has been measured against self-play and **it currently loses**, at N=200 paired
trials, under two independent scorers that agree in sign and magnitude:

| Scorer | Mean delta | SEM | 95% CI |
|---|---|---|---|
| Parametric | −0.0295 | 0.0103 | [−0.0496, −0.0094] |
| Resample | −0.0338 | 0.0078 | [−0.0491, −0.0185] |

**Already ruled out:** budget passivity. The engine spends $198–200 of $200 in effectively
every draft. What diagnostics show instead is a **wide, somewhat bimodal final-rank
distribution** (1/16 to 16/16, 3 of 20 dead last, mean 9.4/16) — the failure mode looks
like *"occasionally drafts a genuinely bad roster"*, not *"reliably slightly worse"*.

**Already ruled out:** knob tuning. Every swept value produced a CI straddling zero.

- [ ] Diagnose the **mechanism** before changing pricing
- [ ] Form a hypothesis, test it cheaply, *then* decide scoped patch vs redesign

**Phase 5 turned suspect #1 from a suspicion into a measurement.** The WTP curve's noise
floor exceeds its signal for roughly 80% of the rosterable board: 118 of 145 max bids
collapse to $0, all 145 raw curves are non-monotone, and candidates who cannot affect the
lineup at all — whose curves must be identical — spread over ±0.013 and sit systematically
negative. Two mechanisms are traced in the Phase 5 section: a discrete stand-in swap at
value-tier boundaries, and a selection-slack asymmetry between filling 9 slots and filling
8. Start here, with the harness in place to judge a fix.

Suspects, as ranked before the regression was confirmed: (1) the 9-point WTP grid, never
validated as sufficient — **now measured, see above**; (2) harness bot realism interacting with walk-away semantics;
(3) category correlations — measured at ~±0.02–0.03, real but small, ranked *below*
fixing marginal distributions; (4) the first-order slope-normalisation proxy; (5) the
bimodality itself, suggesting a *tail* pathology — diagnose the tail, don't average it away.

Rebuilding a piece of §5–§7 differently is explicitly allowed. Declaring victory on
intuition is not.

---

## Corrections to the spec

Places where the code deliberately departs from `REBUILD_PROMPT.md`.

**§7.2, inflation direction.** The prose says "if the room overpays early, `$/unit` rises".
Its own formula says the opposite, and the formula is right: overpaying drains the
numerator faster than the denominator, so the rate **falls** and remaining players get
cheaper. Inflation is the **underpaying** case — a thrifty room leaves more money chasing
less talent — which is also the standard fantasy-auction meaning. The self-consistency
check that settles it: a room paying exactly par moves the rate by 0.0%, measured.
`test_pricing.py` pins all three directions. **The UI ticker copy must follow the formula,
not the prose**, or it will read backwards.

---

## Sequencing notes

**Phases 2→5 are a chain** — each needs the one before it. Phases 6 and 7 could in
principle come earlier, and there is a real tension about where they go:

- The spec's §16 puts the harness at step 4, before attacking §12, and doesn't number the
  API or frontend at all.
- But §13.4 insists on eyeballing real output after every structural change, and
  **landmines 1, 2 and 3 were all caught that way** — by looking at `/board` JSON, not by
  tests. The live layer is where those bugs live.
- And draft day is a hard deadline. An unusable tool on draft day is a total loss; an
  untuned one is a partial one.

**Recommendation: API and a minimal board view right after Phase 3**, not after Phase 5 —
early enough to eyeball Model B's output while building Phases 4–5 on top of it. Then the
harness, then §12.

**Hard rule regardless of order: no constant gets tuned until Phase 8 exists.** Everything
in `constants.py` marked GUESS stays exactly where it is until there is a paired-seed
harness with confidence intervals to judge a change by.

**Open question for the human:** how close is draft day? If it is weeks away, the order
above is right. If it is days away, skip to Phases 6–7 on top of the Phase 1 static board
— market prices alone are a usable draft aid, and the live layer is the part currently
known to be worse than nothing.
