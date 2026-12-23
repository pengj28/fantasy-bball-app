# Build plan

The phase-by-phase plan for the auction engine, with what is done and what is not.

Three documents, three jobs. **`REBUILD_PROMPT.md` is the specification** — the league
constraints, the maths, the landmines, and the open problem. **`AGENTS.md` is the working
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
| Format | H2H **Each Category**, weekly, **win = take ≥6 of 11** |
| Categories | FG%, FT%, 3PM, PTS, REB, AST, STL, BLK, TO, **PF**, **FGMI** (**TO, PF, FGMI: lower is better**) |
| Teams | 16 |
| Budget | $200/team ($3,200 total), min bid $1 |
| Roster | 9 spots; **7 contribute**, 2 bench do not |
| Lineups | Daily → durability matters |
| Positions | ≥1 each of PG/SG/SF/PF/C; **max 3 C** |

Teams, budget and roster spots are runtime-mutable settings shipped with these defaults.
The majority threshold is what justifies the Poisson-binomial objective over a linear sum
of category win probabilities — it is load-bearing, not a detail. It is **derived** from
the active category set (`n // 2 + 1`) and read at call time, not stored: see
[Phase 10](#phase-10--the-league-added-two-categories).

**The league added PF and FGMI on 2026-09-18.** The categories row above is the new hard
constraint. The engine does **not** implement it yet — Phase 10 is that work, and the
research behind it is already done and recorded there.

**Objective:** maximise weekly matchup wins, **weighted toward beating the top teams** —
not average-opponent win rate, which you can inflate by farming weak teams.

### B. Working rules

`AGENTS.md` is authoritative. In brief:

- **The agent commits at checkpoints. The human pushes.** Never `git push`, `pull` or `fetch`.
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
| 3 | Zero real picks ≠ zero willingness to pay | ⚠️ Phase 5, costed in Phase 8 |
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
| 7 | Frontend | §9.5, §15 | ✅ draft helper |
| 7b | League Board + Trade Analyzer | §9.5 | ✅ done — the two deferred tabs |
| 8 | Self-play harness | §16.4, §13.2–13.3 | ✅ done — the regression reproduces |
| 9 | The open problem | §16.5, §12 | 🟡 the regression is gone; a new lead and a coverage caveat in its place |
| 10 | **The league added two categories** | §2–§4 amendments | ✅ built and re-measured — and the two are why β moved |
| 11 | Outside review + seven measurements | — | ✅ done — two of its own verdicts withdrawn |
| 12 | **The remodel** | §12, §16.5 | 🚧 S1–S6 built and measured; the sign flipped to **+0.0158**, S7 is next |
| 14 | **Live-layer calibration remodel** | — | ✅ correlated categories, projection error, clustered absences; matchup slope vs real weeks 0.80 → 1.03 |

**354 backend tests + 13 frontend tests passing.** The tool is usable: one command, one
URL, keyboard-driven live entry. Four of the five planned tabs are built; "My Team" stays
folded into the draft sidebar on purpose, because switching tabs mid-auction is the one
thing you cannot afford. **The engine prices the real eleven-category league** as of the
Phase 10 build.

**The harness now exists, and the engine loses to it** — −0.0381 [−0.0549, −0.0213] under
an independent scorer at N=200 paired trials, reproducing §12's regression on code that
shares none of its lineage. ⚠️ **Every number in that sentence is NINE-CATEGORY HISTORY.**
So are "$0 on 57% of lots", "$144 of $200", "corr = +0.535" and "118 of 145 collapsed".
They predate Phase 10 and at least one has already moved — the live board reports
`wtp_collapsed = 11 of 145` today. Re-measuring is a prerequisite for the remodel, not a
step in it. Constants stay frozen; **Phase 12 is where a fix gets decided.**

✅ **The league changed underneath all of this on 2026-09-18** — PF and FGMI were added,
making it an 11-category league at `≥6` to win, **and Phase 10 has now built it.** The
research found that FGMI is ~99% collinear with PTS and FG% (so the change is closer to
*deleting points* than to adding a category), that the Poisson-binomial DP survives and
in fact gets more accurate, and that every Phase 8/9 measurement will have to be re-run
because the league's achievable win-rate spread shrinks by ~30%.

**Fouls had to be modelled, because nothing projects them** — not Hashtag, not DARKO, and
not ESPN, who run this league's scoring. A shrunk per-minute rate times projected minutes
covers 90% of the pool from real history and all but five of the rostered tier; the rest
fall back to a positional average that is flagged on screen.

⚠️ **Two things are outstanding.** The harness has not been re-measured under eleven
categories — it runs, but every Phase 8/9 number is still a nine-category number. And the
top of the board got sharply more expensive ($108 → $140 for the most expensive player),
which is Finding 1's warning arriving rather than a bug, and is worth a human decision
before draft night. Both are written up in Phase 10.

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
- Reference-pool G-scores average to zero in all active categories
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
- [x] **Position MINIMUMS deliberately not enforced** — surfaced as gaps, never a refusal
- [x] ~~**Position MAXIMUMS enforced** (revised 2026-09-20)~~ — **REVERTED 2026-09-29.**
      `validate_purchase` used to refuse a pick that would break `position_maximums`, on the
      grounds that unlike a gap it is not a shape a later pick can fix; the all-engine
      simulation made that case at 16 × 7. It was removed when the draft concluded: the cap
      was a guard against a *drafting* seat hoarding bigs, there is no drafting seat any
      more, and MODEL_BRIEF §20.10 had already measured it as costing legality rather than
      protecting it. `validate_purchase` now takes no position information at all, and the
      auction's who-may-bid filter is gone with it. **No position rule refuses anything.**
- [x] Position coverage as **bipartite matching** (Kuhn's, exact)
- [x] ~~Max-3-C as a count of C-**eligible** rostered players~~ — removed with the cap above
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
`exclude=('C',)` together, so `accepts` rejected every candidate. A required position then
outranked the centre cap — an illegal-by-count roster is recoverable, an uncoverable one
is not. *(2026-09-29: moot. `exclude` went with the maximums, so the contradiction is gone
by construction rather than by tie-break.)*

## Phase 3 — Live layer, Model B ✅

*Commit `bd13493`. Spec §4.1–4.2, §5, §16.3.*

- [x] Category win probability via vectorised `scipy.special.ndtr`; `var == 0` → 0.5;
      sign flipped for TO at a named step
- [x] **Poisson-binomial DP** for `P(≥ majority)`, vectorised over leading axes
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
symmetric ⇒ a true coin flip, which exercises imputation, lineups, every Φ value, the
DP and the weighting in one number); opponent weights come out **exactly uniform** at
pick 0 and sharpen once picks differentiate teams; the punt ensemble over 145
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

- [x] Nine-build menu, single and double punts only (**Phase 10 expands it**)
- [x] Viability from three z-scored components: fit **0.70**, supply 0.15, contestedness
      0.15, with `FIT + 2·REST = 1` asserted
- [x] Roster fit at a **strategy-consistent end-state roster**, filled with the best
      *affordable* build-relevant players (landmine 6)
- [x] **Slope normalisation** by (Balanced slope / strategy slope), using the exact
      derivative `dP(≥T)/dp_c = P(exactly T−1 of the other n−1)` (landmine 5)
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

## Phase 5 — Bids & highlighting ✅ built; finding closed by Phase 12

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

> **Historical implementation record.** Phase 12 S1 replaced the per-candidate
> re-imputation and PAVA steps with an objective-greedy feasible-set frontier. The
> measurements below explain why that replacement was necessary; they are not the live
> implementation anymore.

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

**§9.4's panel behaves exactly as specified.** At pick 0 every bar reads **exactly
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

*Commit `fb891a1`. Spec §9.5, §15. Plain JS/JSX, no TypeScript, no state library.*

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

- **My Team tab.** The roster, budget, coverage and strengths it would hold are in the
  draft-helper sidebar instead, because switching tabs mid-auction is the one thing you
  cannot afford to do. This one stays unbuilt on purpose rather than pending.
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

## Phase 7c — The Rosters tab ✅ (2026-09-20)

*Requested during S5 follow-up. The whole league, live, with every pick editable — the
bookkeeping job the draft screen deliberately does not do.*

- [x] All sixteen rosters in a grid, rendered from the same snapshot as the draft screen,
      so it is never a stale copy
- [x] Inline **rename**, price correction, pick reassignment and delete, plus undo
- [x] **Renaming is its own operation, not a settings edit.** The log keys rosters by name,
      so `update_settings(team_names=...)` alone orphans every purchase the team owns and
      `derive` then refuses the whole state — a blank screen mid-draft, one call away.
      `Draft.rename_team` updates settings and rewrites the affected purchases together,
      rolling both back if the rewrite fails. Four tests, one of which demonstrates the
      orphaning directly so the reason survives.
- [x] Nothing re-implements a rule: every edit replays the log and re-checks the whole
      state, so an unaffordable correction is refused with the backend's own sentence

⚠️ **The window is real and stated rather than hidden.** Settings and the log are two files
and a rename is not a transaction. A crash between the two halves leaves purchases naming a
team the settings no longer list — reported in `derive`'s own sentence, and fixable by the
next rename or by hand in a log that was kept readable for exactly this reason.

## Phase 7b — The two post-draft tabs ✅

*Commits `add0a01`, `1a86a31`, `fd6e6d4`. The League Board and Trade Analyzer deferred at
phase 7, built once the draft-day work was done. Display only, no model change: nothing
in `constants.py` or `pricing/` moved, which is the condition phase 9's deferral set.*

**League Board — all pairs, nothing collapsed.** `api/matchups.py`. The strengths panel
collapses fifteen opponents into one synthetic average because a bar per category against fifteen
teams is not readable; a 16×16 grid has no such excuse, so it collapses nothing. The two
therefore disagree slightly and both are right — averaging opponents before a sharply
non-linear threshold objective is not averaging win probabilities after it.

Two summary columns, because they are different questions: `vs_field` (plain mean over the
other fifteen — "who is best") and `top_weighted` (§4.2's objective verbatim). The second
is pinned against `objective_for` **to floating point**, which is what stops a display
module drifting from what the engine maximises; a plausible-looking percentage is
indistinguishable from a correct one by eye.

- Every pair is complementary to 1e-12 — an odd category count and a majority threshold make
  ties impossible, so the grid must be antisymmetric about 0.5. Catches a sign error in
  the TO negation and a mis-set DP threshold, neither of which changes any shape.
- An untouched draft is a league of exact coin flips: the league-board face of the live
  layer's "fit delta is 0 at pick 0".
- The diagonal is emitted as `null`, not the 0.5 it computes to. Same discipline as the
  collapsed walk-away price: a construction artefact is not a reading.
- No punt masks. Conceding categories is a valuation device; a real weekly matchup gives
  nobody that option.

**Trade Analyzer — a proposal scored as a move of the whole league.** `api/trades.py`.
The obvious version prints "you gain 1.4%, they lose 0.9%" and stops, which is the wrong
frame: the objective weights the top teams, so a trade that helps you a little and the
leader a lot has cost you. All sixteen deltas are reported, which also answers a trade you
are not in. Leaves no trace, same pair of tests as the what-if preview. Only the two teams
are re-imputed, and that is semantics not optimisation — imputation is per-team
independent and a trade leaves the undrafted pool untouched. Uneven trades are answered,
not refused (§9.1's posture): the short side is filled from the pool, which post-draft is
a minimum-bid player — the waiver wire, which may be generous, and the panel says so.

### The finding: Δ top-weighted is not conserved, and must not be made to be

`vs_field` deltas sum to zero by complementarity. `top_weighted` deltas do not, and the
first browser run made that look like a sign bug — every bystander came back negative.

Measured instead of argued: trading Jokic from `Me` to `Team 2` left bystander `Team 7`
**+0.49 on vs-field and −5.03 on top-weighted**. `Team 7` had been putting 72.8% of its
opponent weight on `Me`, whom it beat 51% of the time, and afterwards put 58.8% on
`Team 2`, whom it beats 40.2%. The league-wide strength spread doubled, 0.28 → 0.57.

The weights are a softmax over projected strength, so a trade that concentrates talent
re-points *everyone's* weighting at a different opponent, and a team whose own matchups
barely moved can still lose several points of objective. That is §4.2 working as
specified — "beat the top teams" has to notice when the top team gets scarier. The panel
now states which column is conserved and which is not, and a test pins the
non-conservation so a later reader does not "fix" it.

### The bug the browser caught, again

The roster-size warning fired on an **even** one-for-one trade: *"Me would be down to 5
real players against a 7-man lineup"*. True about a draft 80 picks in, false about the
trade — the roster is exactly the size it was. It was reading absolute roster size when
the only thing a trade panel may speak about is what the trade changes. A panel that cries
wolf on the harmless case is a panel nobody reads on the harmful one.

Phase 7's browser session caught three bugs no test would have; this one caught a fourth,
plus two display faults — a bare `5` under "real" with no denominator, and the sticky row
head painting over the accent marking my own row.

### Verified in a real browser

Against the built bundle on a seeded 80-pick draft: the grid is visibly complementary
(Me vs T2 41%, T2 vs Me 59%), the diagonal renders as a dash, the sixteen vs-field numbers
average to exactly 50%, a Jokic-for-SGA trade moves FG%/REB/AST one way and 3PM the other
with deltas summing to zero on screen, and an uneven trade warns about the short side
only. **The draft tab is unchanged**: `edgecombe` → Enter staged him and moved the cursor
to price → `1` + Enter recorded → budget $4→$3, slots 4→3, `/` still refocusing search.
The board tab is keyed on the draft version, so a global undo pressed while it is open
re-fetched: 63 stand-ins back to 64.

---

## Phase 8 — Self-play harness ✅

*Commit `5680d91`. Spec §13.2–13.3, §16.4. **Must exist before any tuning.***

```bash
.venv/bin/python backend/scripts/fetch_game_logs.py                   # once, ~1s
.venv/bin/python backend/scripts/run_harness.py --n 200 --log out/
.venv/bin/python backend/scripts/diagnose_harness.py out/drafts_walk_away.jsonl
```

- [x] 15 price-taking bots with noise, stars-early premium, position-need premium, punt lean
- [x] **Paired seeds by default** (common random numbers isolating the delta from
      seed-to-seed pool variance)
- [x] N ≥ 50, preferably N ≥ 200; report SEM and 95% CI on every number
- [x] **An independent resample scorer** that does not share the engine's variance model —
      real player-weeks from real game logs, counting category wins directly
- [x] Per-draft logging of punt standings, nomination order, and purchases
- [x] A **diagnosis** script, because a mean with an interval says only *that* there is a
      mechanism, never *what* it is

### How far the pairing actually reaches

Stated precisely, because "paired" is the claim the whole measurement rests on and it is
invisible in a result. Four separate RNG streams, none of which shift when the engine
behaves differently: bot personalities keyed on `(seed, seat)`, each bot's taste for each
player keyed on `(seed, seat, player)`, the nomination and tie-break draws keyed on
`(seed, lot)`, and the resample scorer's week draws keyed on `(seed, person_id)`.

**A bot's noise is therefore a persistent taste, not a per-lot coin flip.** That is also
more realistic — a manager who is high on a player is still high on them in the third
hour — but the reason it is done that way is CRN: per-lot draws would make the control
arm diverge into an unrelated draft after the engine's first different bid.

Measured on seed 3: the two arms produce **the same nominated player on all 144 lots**,
diverging at lot 3 only in who wins and at what price. Both arms draft the same 144
players; the delta is which seat got which.

**The null test is a unit test.** Put a callable in the engine's chair that computes
exactly what the control arm's bot computes, and the two arms must come out bitwise
identical — same lots, same winners, same 144 prices. Any difference would mean the
engine code path perturbs the auction by itself, and every delta would be part artifact
with nothing in the summary saying so.

### The independent scorer, and what it does and does not share

§13.3 is the reason this phase is worth anything: "a shared miscalibration between
optimizer and evaluator is invisible." So the resample scorer breaks four assumptions the
engine makes — Normal weekly totals, independent categories, `φ·μ + Var[G]·r²` variance,
and availability spread evenly at `gp/82`. A real week carries its own skew, its own
cross-category correlation, its own spread, and its own blocky absences.

**What it deliberately still shares is the projections**, because those are an *input*
both arms buy against, not a model. A scorer using last season's raw production would be
grading the projections rather than the draft. So a sampled donor week is used for its
*shape* and rescaled to the projected level:

```
production_c = projected_rate_c · (gp/82) · games_per_week · deviation_c
```

where `deviation` is the donor week over an average week for that donor. The deviations
average to **exactly 1** per category by construction, so expected production *is* the
projection and everything the resample contributes is variation. A player is their own
donor when they have ≥10 real weeks (366 of 428); rookies and lost seasons get the
nearest donor by projected profile (62 of 428).

**`games_per_week` is measured from the logs, not imported** — a shared constant is a
shared assumption. It comes out at **3.280** over 750 team-weeks, against
`GAMES_PER_WEEK = 3.28` fitted independently in phase 1. That is a free confirmation of a
FITTED constant from a different direction.

**The two scorers agree, and the parametric one is slightly over-confident.** Over 800
team-scores: correlation **0.987**, and `resample = 0.903 × parametric + 0.052`. The
engine's own variance model overstates how different two rosters are by about 9%. Small,
real, and exactly the kind of thing only an independent scorer can see.

### THE RESULT: the regression reproduces, independently

N=200 paired trials, seat "Me", the engine bidding the `walk_away` number the app puts on
screen:

| Scorer | Engine | Control | Delta | SEM | 95% CI |
|---|---|---|---|---|---|
| Parametric | 0.4562 | 0.5028 | **−0.0466** | 0.0092 | [−0.0648, −0.0285] |
| Resample | 0.4656 | 0.5037 | **−0.0381** | 0.0085 | [−0.0549, −0.0213] |

§12 reported −0.0295 and −0.0338 for the *previous* build, on a different harness, at the
same N. Both CIs exclude zero, both scorers agree in sign, and the independent scorer's
number (−0.0381) sits almost on top of §12's (−0.0338). **This is a replication, not an
echo** — none of that harness's code survives, and the resample scorer shares no variance
model with the thing it is grading.

The control seat scores **0.5028 / 0.5037**, which it must: a bot among sixteen bots is
an average team, and a scorer that said otherwise would be broken.

§12's bimodality lead reproduces too: rank 1 to 16, mean **10.5/16**, dead last in **21 of
200** drafts. The failure mode is "occasionally drafts a genuinely bad roster", exactly as
recorded.

### What does NOT reproduce: budget passivity

§12 rules it out — "$198–200 of $200 in effectively every draft". **This build spends
$144 of $200**, and it is the single strongest correlate of the result:

| Engine spend | n | Delta (resample) | Mean rank |
|---|---|---|---|
| < $100 | 15 | **−0.1834** | 14.7 |
| $100–150 | 92 | −0.0759 | 12.6 |
| $150–180 | 66 | +0.0121 | 8.8 |
| ≥ $180 | 27 | **+0.0485** | 5.2 |

`corr(spend, delta) = +0.535`. **When the engine spends its budget it wins.** So either
§12's seat translated the board into a bid differently, or that build's WTP curve did not
collapse the way this one's does — and phase 5 measured this one collapsing directly
(118 of 145 max bids at $0 before the first pick). Either way, "budget passivity is ruled
out" does not carry over, and phase 9 must not inherit it.

### Why it does not spend: two numbers, two different bugs

Across 19,785 bids:

- the **WTP crossing is $0 on 57.4%** of lots priced above the $1 floor — the lookahead
  collapsing, phase 5's board-level finding showing up as behaviour;
- the **opponent-budget ceiling sits below the crossing on 12.3%** — a valuation the
  engine had, capped by its model of what others will pay.

Those are separate failures with separate fixes, which is why the bid policy is a named
parameter rather than a hard-coded translation.

### Three bid policies, measured

The engine emits a **walk-away price, not a bidding policy** — `wtp.py` says so. Turning
one into the other is a choice, and §12 ranks that interaction as suspect #2, so all three
readings are first-class and all three were run at N=200:

| Policy | Delta (resample) | 95% CI | Spend | Mean rank | Dead last |
|---|---|---|---|---|---|
| `walk_away` — the `max_bid` column on screen | −0.0381 | [−0.0549, −0.0213] | $144 | 10.5 | 21/200 |
| `crossing` — same curve, no opponent ceiling | **−0.0180** | [−0.0351, −0.0010] | $161 | 9.5 | 12/200 |
| `additive` — generation 2 applied to your own seat | −0.3292 | [−0.3491, −0.3092] | $51 | 15.5 | **175/200** |

**Dropping the opponent ceiling halves the gap** and cuts the dead-last tail nearly in
half, which puts a number on how much the `+$1` ceiling costs. It does not close the gap,
because the crossing is still $0 on 57% of lots either way.

**`additive` is a disaster, and the reason is worth keeping.** λ is pooled board-wide at
~7,000 $/win-unit, so a team whose marginal sits a hair below the board average has its
bid driven straight through zero. Generation 2 is a model of *the room's maximum* — the
ceiling is a max over fifteen opponents, and a max is robust to that — and it is **not a
number a single seat can submit**. Nobody had written that down; now it is measured.

### A real bug, found by a result that was too bad to believe

The first `additive` run came back at −0.4044 with the seat spending $35 and finishing
dead last 194 times in 200. That is not a bad policy, that is a bug, and it was mine.

The seat priced **one candidate** — the lot being auctioned — and handed that single
candidate to `opponent_bids`. But λ is pooled: `sum(market) / sum(positive mv_avg)` over
the board. With one candidate the sums have one term each and the bid becomes
`market · mv_you / mv_avg` — **generation 1 exactly**, the per-player ratio that §7.3
spent a whole generation escaping, including its 0/0 blow-up where the board is densest.
On one mid-draft state the pooled λ was **7,180** and the single-candidate λ for the same
player was **1,002**, with a **median of 0.00** across 25 rows.

It corrupted the `walk_away` ceiling too. The seat now prices the rosterable tier and
reads the nominated player's column out of it; `test_the_opponent_model_is_priced_over_a_board_not_one_player`
pins it. The same shortcut *is* valid for the punt ensemble — standings do not depend on
the candidate set, and a test pins that too — which is exactly why it looked safe.

### Harness limitations, stated rather than buried

- **The simulated room overpays for stars.** Sixteen bots each draw a taste with sd 0.15
  and the lot clears at the *second-highest* willingness, so the clearing price is an
  order statistic. Measured: median **1.41× market on the first ten lots**, 1.36× on lots
  10–30, and **0.67×** on lots 70+. A seat that prices stars at market never buys one.
  This is §12's recipe implemented faithfully, and it is also §12's own suspect #2 — read
  any "the engine will not buy stars" finding against this number, not against the board.
- **Positional legality is not scored.** The engine steers toward coverage through
  `slot_guidance` and the punt end-state fills; the bots only pay an 8% premium for an
  open slot. Both arms field a legal starting five in 66% of drafts, so it is not
  currently a differentiator — but any effort the engine spends on coverage is unrewarded
  here and rewarded in the real league.
- **Players are resampled independently**, so a league-wide light schedule week is not
  reproduced. §12 measured that effect at ~±0.02–0.03 and ranked it below fixing marginal
  distributions; the same judgement applies.
- **The bots are a market, not adversaries.** They never re-plan and never bid against a
  particular seat. Losing to them is a real finding; beating them would be weaker
  evidence than it looks.

**Nothing in `constants.py` was touched.** Every number above is a measurement of code
that already existed, or of a named reading of its output.

## Phase 9 — The open problem ⬜ — diagnosed, not fixed

*Spec §12, §16.5. **This is what the rebuild is for.***

**The regression is now this build's own measurement, not an inherited claim.** Phase 8's
harness, at N=200 paired trials, with an independent scorer that shares no variance model
with the engine:

| Scorer | This build (`walk_away`) | 95% CI | §12's prior build |
|---|---|---|---|
| Parametric | −0.0466 | [−0.0648, −0.0285] | −0.0295 |
| Resample | **−0.0381** | [−0.0549, −0.0213] | −0.0338 |

**§12's bimodality lead reproduces.** Rank 1 to 16, mean 10.5/16, dead last in 21 of 200.
"Occasionally drafts a genuinely bad roster", confirmed at a sample size that can carry it.

**§12's "budget passivity is ruled out" does NOT reproduce, and phase 9 must not inherit
it.** This build spends $144 of $200, and spend is the strongest correlate of the result
(`corr = +0.535`; under $100 → delta −0.183 and rank 14.7; over $180 → delta +0.049 and
rank 5.2). See the phase 8 section for the full table.

### Where the mechanism has been traced to

1. **The WTP crossing is $0 on 57% of priced lots.** Phase 5 measured this on the board
   (118 of 145 max bids at $0 before the first pick); phase 8 shows it as behaviour, over
   19,785 real bids. A seat that bids nothing on more than half the lots cannot spend a
   budget, and the budget is what correlates with winning.
2. **The opponent-budget ceiling costs about half the remaining gap.** It sits below the
   crossing on 12.3% of lots, and dropping it (`--policy crossing`) moves the delta from
   −0.0381 to **−0.0180** and the dead-last tail from 21 to 12 in 200. Capping your own
   valuation by your model of what others will pay loses every lot that model underrates.
3. **Generation 2 is not a submittable bid.** `--policy additive` finishes dead last 175
   times in 200. λ is pooled board-wide at ~7,000 $/win-unit, so a marginal a hair below
   the board average drives the bid through zero. The gen-2 form models the room's
   *maximum*, where a max over fifteen opponents is robust to that; one seat's own number
   is not. This closes off an obvious-looking "just bid the gen-2 number" fix.

### Suspects, re-ranked by what phase 8 measured

1. **The WTP curve's collapse** — suspect #1 in §12, measured on the board in phase 5,
   and now costed in outcomes. This is where to start. The 9-point grid is one candidate
   cause; the stand-in swap and the selection-slack asymmetry traced in phase 5 are two
   others, and they are not the same fix.
2. **The bid-policy translation itself** — §12's suspect #2, now partly quantified. The
   ceiling is worth ~0.02 of win rate. Note this cuts both ways: the harness's room pays
   a median 1.41× market on the first ten lots (an order statistic over sixteen noisy
   bidders, second-price), so *some* of the engine's reluctance to buy stars is the
   market being hot rather than the engine being wrong. Both readings need separating
   before either is acted on.
3. **The tail** — 21 dead-last drafts are logged in full, with every bid, every
   nomination and the final punt standings. `diagnose_harness.py` prints them whole
   rather than averaging them away. Nothing yet distinguishes them beyond low spend.
4. Category correlations (~±0.02–0.03) and the first-order slope-normalisation proxy,
   both unchanged in rank and both below the above.

### Rules that still bind

- [ ] Diagnose the **mechanism** before changing pricing — partly done, see above
- [ ] Form a hypothesis, test it cheaply, *then* decide scoped patch vs redesign
- [ ] Re-measure any fix at N ≥ 200 paired, under **both** scorers

**Knob tuning stays ruled out.** Every swept value produced a CI straddling zero, and
nothing in phase 8 changes that. The harness's existence licenses *measuring* a change,
not tuning against noise — and phase 8's own numbers came with SEMs around 0.009, so a
knob worth less than ~0.02 of win rate is not detectable at N=200 anyway.

Rebuilding a piece of §5–§7 differently is explicitly allowed. Declaring victory on
intuition is not.

---

## Phase 10 — The league added two categories ✅ built

**The league now scores PF (personal fouls) and FGMI (field goals missed), both negative.
Eleven categories, `≥6` to win.** Findings 1–8 below are the research that preceded the
build; "The build" at the end of the section records what shipped and what the build
itself measured.

### What is done

- [x] Every explicit "9 categories" / `≥5 of 9` / `P(≥5)` statement updated across the
      spec, this plan, the README, and every docstring. The `9`s that count **roster
      spots** were deliberately left alone.
- [x] **The threshold is now derived, not stored.** `MATCHUP_CATEGORIES_TO_WIN = 5` was
      correct for exactly as long as the league had 9 categories; at 11 it silently asks
      for a plurality and nothing errors. It is replaced by
      `get_settings().categories_to_win` = `n // 2 + 1`, read at call time like every
      other league setting, and `validate` now refuses an even category count (which
      would make drawn matchups real and break every complementarity invariant).
      345 tests pass; the DP tests are parameterised over both 9 and 11.

- [x] **The categories themselves.** Built — see "The build" at the end of this section.
      `COUNTING_CATEGORIES` is now the eleven and the engine prices the real league.

### What is NOT done

**Step 9 of the build order: the harness re-run.** Every Phase 8 and 9 number was measured
under nine categories and none of them carries over. The harness *runs* under eleven
(verified, including the resample scorer reading the new PF column), but a measurement at
N ≥ 200 has not been taken.

### Finding 1 — FGMI is not a new category, it is a re-weighting of two old ones

Regressing FGMI's G-score on **only** PTS and FG%, on the real pool (n = 383):

```
G_fgmi = −0.928·G_pts + 0.563·G_fgpct + 0.007      R² = 0.9893
```

This is forced algebraically: `FGMI = FGA − FGM`, the FG% impact quantity is
`∝ FGM − p̄·FGA`, and `PTS ≈ 2·FGM + FG3M + FTM` — all three live in the 2-D `(FGM, FGA)`
span. Only ~10% of FGMI's signal is new.

**So in the linearised aggregate, adding FGMI moves the weights:**

| Category | 9-cat | 11-cat effective |
|---|---|---|
| PTS | 1.000 | **0.072** |
| FG% | 1.000 | **1.563** |
| PF | — | 1.000 (~0.58 new information) |

Three checks agree: `corr(agg₁₁, agg₉) = 0.921`, `corr(agg₁₁, agg₁₁ minus BOTH pts and
fgmi) = 0.989`, `corr(agg₁₁, the explicit reweighting) = 0.999`.

**The league has very nearly deleted points and paid for it in field-goal efficiency.**
That is not a bug — it is what the scoring system means, since every extra point arrives
with extra misses. But it makes `aggregate` / `baseline_value` a weaker general-value
sort key, and **everywhere that leans on it inherits the distortion silently**:
replacement level, `top_contributors` (who sits), the punt end-state `build_score`,
imputation stand-ins, and `infer_opponent_strategy`. This is the main engineering risk in
the phase.

Board effect, measured: rank corr 0.921, mean |shift| 19.2 places in the top 60, and the
tails are violent — Jaren Jackson Jr. #30 → #133, Şengün #58 → #135, Booker #53 → #122,
Cade Cunningham #13 → #61; Jimmy Butler #57 → #14, Kel'el Ware #28 → #7.

**The tax is on inefficient volume, not on volume.** Durant at 16.8 FGA / 52.4% *gains* 8
places; Brandon Miller at 16.8 FGA / 42.9% loses 82.

### Finding 2 — the position story, and it is not symmetric

Mean G-score over the top 150, plus net rank shift:

| | PG | SG | SF | PF | C |
|---|---|---|---|---|---|
| FGMI G | −0.55 | −0.37 | −0.41 | −0.31 | **+0.18** |
| PF G | +0.04 | −0.04 | −0.05 | −0.09 | **−0.34** |
| net shift | −9.2 | −14.1 | −16.0 | −10.8 | **+1.0** |

FGMI does punish guards most and PF does punish bigs most — but the two do **not** cancel.
FG%'s 1.56× upweighting dominates, so **centres are the only position group that gains on
net.** Within bigs, foul rate is what separates them (Ware/Clingan/Duren/Holmgren gain;
Jackson/Şengün/Okongwu/Porziņģis fall).

### Finding 3 — the DP survives; the independence error HALVES

| | bias | mean abs err | max abs err |
|---|---|---|---|
| 9 cats, ≥5 | −0.0074 | 0.0310 | 0.0784 |
| **11 cats, ≥6** | **−0.0035** | **0.0148** | **0.0490** |

Measured against the true joint outcome on resampled real player-weeks at the same
marginal `p_c`. The 9-cat set was one positively-correlated block opposed by a single
negative; two more negatives *balance* it and the off-diagonals cancel. **Do not replace
the DP.** Strongest pairs under 11 cats: `pts×fgmi −0.667` (now the league's strongest,
ahead of the old `pts×tov −0.551`), `tov×fgmi +0.540`, `ast×fgmi −0.530`.

### Finding 4 — the league gets ~30% more random, which makes Phase 9 harder

Spread of matchup win probability over all 120 pairs, real joint outcomes:

| | sd | range |
|---|---|---|
| 9 cats, ≥5 | 0.221 | 0.085–0.881 |
| 11 cats, ≥6 | **0.155** | 0.150–0.774 |

Rank corr 0.968 — the *ordering* of teams barely moves, every *edge* shrinks by ~30%. The
engine's measured −0.038 deficit is now a larger share of the achievable spread, so
**Phase 9 got harder, not easier.**

### Finding 5 — two new FITTED constants, with the method validated first

```
DISPERSION["pf"]   = 0.945      # UNDER-dispersed: fouls are capped at 6 by rule
DISPERSION["fgmi"] = 1.207
```

The seven published φ were **refit first as a method check and all seven reproduced to
three decimals** at `gp ≥ 15`, so these two are FITTED on the same footing. ~1% stable
across 10/15/20/30-game cutoffs.

**Low noise does not make PF winnable.** What matters is `σ/√(σ² + κτ²)`, the share of
player spread that survives weekly noise:

| ast | pts | fgmi | reb | fg3m | tov | blk | **pf** | stl |
|---|---|---|---|---|---|---|---|---|
| .824 | .823 | .816 | .790 | .749 | .726 | .677 | **.612** | .571 |

PF is second-worst — players barely differ in fouls relative to weekly bounce, so PF is
near a coin flip for everyone. FGMI is third-*best*, because it is mostly shot volume.

Conversely PF is the **only** category carrying genuinely new information: R² 0.42 on the
other ten, the lowest of the eleven.

### Finding 6 — no public source projects fouls, but a source cascade gets to 92%

**Surveyed, not assumed:**

| Source | Projects PF? | Notes |
|---|---|---|
| Hashtag Basketball | ❌ no | Verified against the saved page's own headers, all filters |
| **ESPN** (the league's own provider) | ❌ no | Verified against 348 projected blocks in their 2026-27 API: they project PTS/REB/AST/STL/BLK/TO/FGM/FGA/FTM/FTA/3PM/3PA/%s/MIN/GP — stat id 9 (PF) is absent |
| DARKO | ❌ no | Daily box-score projections, not live for the season, PF not offered |
| **Basketball-Reference SPS 2026-27** | ✅ **yes, per-36** | 579 players. No true rookies ("any player who played at least one game in the previous season") |

So one public source exists. It is worth less than it looks, for a good reason: **BBRef's
SPS agrees with a shrunk prior-season PF/36 at r = 0.965** (SPS sd 0.728 vs raw-log sd
0.857, i.e. SPS ≈ raw × 0.85, against our fitted shrinkage of 0.747). It is the *same
model*, independently built — which is mutual validation rather than new capability.

**Fouls are a per-minute trait.** PF/min carries year to year at r = 0.786; PF/game only
0.670, because the per-game number moves when *minutes* move. Predicting next-season
PF/game (n = 305):

| Model | RMSE | r |
|---|---|---|
| **PF/min × projected MPG** | **0.335** | **0.859** |
| carry-forward PF/g, shrunk ×0.676 | 0.447 | 0.670 |
| carry-forward PF/g, raw | 0.490 | 0.670 |
| league mean | 0.598 | — |

At r = 0.859 the modelled PF beats TOV's own year-over-year carry (r = 0.810) despite TOV
having a real projection source. And PF is the category least sensitive to projection error
anyway (Finding 5). **The projected-MPG input is already on the saved page and currently
discarded** — the `MPG` column parses for 430 of 463 rows. Parsing it is the whole ask.

**The cascade, measured on the real 428-player pool:**

| Step | Players | Share |
|---|---|---|
| 1. 2025-26 logs, PF/36 shrunk ×0.747 | 375 | 88% |
| 2. 2024-25 logs, for players who missed 2025-26 | +12 | 3% |
| 3. BBRef SPS 2026-27 | +5 | 1% |
| 4. Positional PF/36 prior | 36 | 8% |
| **real data total** | **392** | **92%** |

Step 2 is what earns its place: it rescues Haliburton (#11, $47.8), Irving (#37), Kessler
(#43 — the expensive centre), Lillard (#69) and VanVleet (#98), all of whom sat out
2025-26 but have a full 2024-25 season. **After the cascade only 3 players inside the
144-man rostered tier fall back to the prior, and all three are genuine rookies:**
Cameron Boozer ($11.2), Caleb Wilson ($4.4), Joshua Jefferson ($1.4) — $17 of board value
in total. No public source projects fouls for a true rookie; the positional prior (PG 2.73,
SG 2.80, SF 2.84, PF 3.08, C 3.61; league mean 3.09, sd 0.87) is the honest answer and
must be **flagged on screen**, with `overrides.py` available for a hand correction.

Because step 3 only adds 5 players, **BBRef is optional** — worth a one-off saved file in
the Hashtag style if wanted, never a live scrape on the critical path.

### Finding 7 — punting got ~7× stronger, and the menu must change

Greedy 7-man builds per punt set, scored on real joint weekly outcomes against 16
league-average opponents. Absolute levels are inflated (a greedy top-7 dominates an
average team); the **deltas** are the measurement.

| | best single punt | best−worst spread |
|---|---|---|
| 9 cats, ≥5 | +0.010 | 0.137 |
| 11 cats, ≥6 | **+0.072** | **0.278** |

Two conceded of 11 is a far weaker commitment than two of 9. Menu changes:

- **Add Punt FGMI** (+0.058) — the volume-scorer build; conceding missed shots buys back
  exactly the players the category was added to tax. The most important addition.
- **Add Punt FG%+FGMI** (+0.049) — the two directions in the same `(FGM, FGA)` plane, so
  this concedes shooting efficiency *entirely* and makes volume free. The most coherent
  double punt on the board.
- **Add Punt PF and Punt TO+PF** — PF is the only near-free concession (Finding 5).
- **Demote or retire Punt PTS** — FGMI already cancels ~93% of points, so conceding PTS
  outright now surrenders a category for almost nothing. It fell out of the top 9 builds.
- ⚠️ `Punt REB` tops both the 9-cat and 11-cat tables, which means it is a property of
  *this pool's* rebounding depth and **not** a finding about the rule change. Do not read
  it as one.

### Finding 8 — the "draft bigs and punt 3PM/FT%/AST" build is a trap

The natural reading of Findings 1–2 is "centres are the only group that gains, so load up
on low-foul bigs and punt the guard categories". Measured, that is the **worst** build on
the board. Same method as Finding 7 (greedy contested-G-score 7-man, real joint weekly
outcomes, 16 league-average opponents):

| Build | vs Balanced | centres in the 7 |
|---|---|---|
| punt FG%+FGMI | **+0.043** | 2 |
| punt FGMI | **+0.041** | 3 |
| Balanced | — | 5 |
| punt TO+PF | −0.021 | 3 |
| punt FT%+TO (the old classic) | −0.027 | 4 |
| Bigs: punt 3PM+AST | −0.027 | 6 |
| Bigs: punt 3PM+FT% | −0.069 | 6 |
| **Bigs: punt 3PM+FT%+AST** | **−0.252** | **7** |

Two independent reasons, and the second is the interesting one:

1. **It was illegal.** The optimiser wants 7 centres for that build and `position_maximums`
   capped centre-**eligible** players at 3. Note the cap counted eligibility, not
   exclusive-C, so a PF/C counted against it — a big-heavy build had to run through uncapped
   PF-only players, not centres. *(2026-09-29: the cap is gone, so reason 1 no longer
   applies and this build is merely legal-and-bad. Reason 2 below is untouched and is the
   one that was always interesting.)*

2. **The build fights itself on PF.** You concede 3PM, FT% and AST specifically in order
   to load up on bigs — and then still have to contest **PF**, which is the one category
   bigs are structurally worst at (C 3.61 PF/36 vs PG 2.73). Conceding three categories to
   win a set that includes your own archetype's weakest is incoherent, and the −0.252
   is that incoherence being priced.

**The builds that actually win concede one of the NEW categories rather than chasing the
archetype it favours.** Punt FGMI buys back exactly the high-usage scorers the category
was added to tax, and it drafts 2–3 centres — i.e. roughly balanced. This is the
counterintuitive result of the whole phase: the right response to a rule change that
punishes an archetype is usually to punt the new category, not to chase the archetype.

**Where bigs DO rise,** and the instinct is right about this much:

| top N of the board | centre-eligible, 9-cat | centre-eligible, 11-cat |
|---|---|---|
| 20 | 5 | **8** |
| 50 | 15 | **23** |
| 144 | 44 | **55** |

So bigs genuinely gain, most at the top — you just cannot act on it past three of them.

**Foul avoidance inside the big tier is real and nearly as large as efficiency.** Splitting
rostered-tier bigs into thirds:

| split | mean rank shift, 9-cat → 11-cat |
|---|---|
| low-foul bigs (1.86 PF/g) | **+20.7** |
| high-foul bigs (2.85 PF/g) | **−27.7** |
| *separation* | *48.4 places* |
| high-FG% bigs (.597) | +28.2 |
| low-FG% bigs (.452) | −27.0 |
| *separation* | *55.2 places* |

So for a big, foul rate is ~88% as decisive as field-goal percentage. "Prefer the low-foul
big" is correct and worth a lot; "build the whole roster out of them" is not.

⚠️ **Caveat on all punt deltas.** A parallel experiment — a fair 16×9 serpentine draft
against a field drafting on 9-cat consensus — ranked Balanced *above* every punt. That is
not a contradiction so much as a format effect: a snake draft hands everyone nine good
players and gives you no way to convert "I don't need 3PM" into a better big, whereas an
auction does, by freeing dollars. **This league is an auction**, so the truth sits between
the two and closer to the table above. What replicates across both setups, and is the part
to rely on, is the direction: FGMI-punts good, big-heavy punts bad. The absolute deltas
should be re-measured by the harness once the categories are actually in.

### Build order, when it starts

1. `settings.py`: add `pf`/`fgmi` to `COUNTING_CATEGORIES` and `NEGATED_CATEGORIES`,
   labels, and the `CATEGORY_LABELS` map. The threshold follows automatically.
2. `constants.py`: the two FITTED φ, plus the PF per-minute shrinkage slope.
3. `schema.py` + `hashtag.py`: parse `MPG`; add `pf` and derive `fgmi`. `fgmi` should be a
   **property**, not a stored field — it is `fga - fgm` and storing it invites the two
   disagreeing.
4. The PF projection layer, per the decision above, with the positional fallback flagged.
5. `punt.py`: the new menu.
6. `gamelogs.py`: add `PF` to `_SOURCE_COLUMNS` so the resample scorer can score the new
   categories at all. **Without this the independent scorer silently grades 9 of 11
   categories**, which would be the worst kind of quiet wrong.
7. `check_import.py` / `check_board.py`: PF coverage and the new board shape.
8. Frontend: two columns on the board, two bars in the side panel.
9. **Re-run the harness.** Every Phase 8/9 number was measured under 9 categories and
   none of them carries over.

### The build

*Steps 1–8 of the build order above. 355 backend tests and 13 frontend tests pass; the
board, the strengths panel and the harness all run on eleven categories.*

**What shipped**, beyond the mechanical category additions:

- `projections/pf.py` and a **committed `backend/data/pf_rates.json`** (~37 kB, 556
  players), fitted by `backend/scripts/build_pf_rates.py`. The decision recorded in
  Finding 6 held: the fit needs two seasons of gitignored game logs and a network call,
  so it happens ahead of time and draft day reads the repo.
- `MPG` now parses (it was in the saved page and discarded), and is **required** — it is
  the only input the foul model has, and a save without it would price a pool of
  zero-foul saints while parsing perfectly.
- `pf_source` rides on every board row and the positional-prior rows render with a `?`
  plus a footer count, the same discipline as the collapsed walk-away price.
- `overrides.py` accepts `pf` and `mpg`, and setting `pf` re-tags the source to
  `override` so the board stops flagging the row. `fgmi` is deliberately NOT overridable:
  it is `fga - fgm`.
- `gamelogs.py` gained the `PF` column **and a guard**: the cache stores its own column
  names and `load_weekly_logs` refuses one written for a different category set. Without
  that, a stale cache is the exact "silently grades 9 of 11" failure the build order
  warned about — and the cache on disk *was* stale, so the guard fired for real.
- The punt menu is the Finding 7 menu: Punt FGMI, Punt FG%+FGMI, Punt PF and Punt TO+PF
  added, Punt PTS retired, Punt REB still refused. Twelve builds.

**What the build measured, and how it compares to the research.** The fit was re-derived
from scratch rather than copied, which is what makes the following a check rather than a
restatement:

| Quantity | Research said | Build measured | |
|---|---|---|---|
| PF/36 carry-forward slope | 0.747 (the FITTED constant) | **0.742** | ✅ |
| PF/36 year-over-year `r` | 0.786 | **0.761** | ✅ |
| PF/game year-over-year `r` | 0.670 | **0.665** | ✅ |
| league mean PF/36 | 3.09 | **3.117** | ✅ |
| league sd PF/36 | 0.87 | **0.886** | ✅ |
| cascade step 1 (last season) | 375 | **375** | ✅ |
| cascade step 2 (season before) | +12 | **+12** | ✅ |

`PF_RATE_SHRINKAGE = 0.747` therefore reproduces at 0.742 on an independent refit, which
is the strongest available evidence that it belongs in the FITTED tier. `build_pf_rates.py`
re-measures it on every run and prints a warning if the slope ever moves more than 0.05.

**Where the build DIVERGES from the research, both times for a stated reason:**

1. **Five players inside the rostered tier fall back to the positional prior, not three**
   — Boozer, Lendeborg, Graves, Jefferson, Wilson, carrying $35 of board value. The
   research counted three because it included the BBRef SPS rung, which adds ~5 players.
   Worth noting as a check on the cascade rather than a caveat: all five resolve to
   SYNTHETIC person ids, meaning they are absent from the NBA's static player list
   entirely. The set the model cannot fit and the set no source *could* fit are the same
   set, which is the only honest place for a positional guess to land.
   That rung is implemented but **optional and unused**: BBRef agrees with this
   construction at r = 0.965, so it is the same model independently built, and it is not
   worth a scrape on the critical path. Dropping in a saved `backend/data/bbref_sps.csv`
   (`person_id,pf36`) activates it.
2. **The positional prior is slightly compressed** — PG 2.81 / SG 2.88 / SF 2.92 /
   PF 3.08 / C 3.53 against the research's PG 2.73 / SG 2.80 / SF 2.84 / PF 3.08 /
   C 3.61. The build averages *shrunk* rates, the research averaged raw ones. Shrinkage
   pulls toward the 3.117 mean, so the compression is the expected direction and size.
   The C−PG gap, which is the part that matters, survives at 0.72 against 0.88.

### Finding 9 — value concentrates at the top, and it is worth deciding whether you believe it

Measured on the same pool, same code, only the category set changed:

| | top price | top 10 as a share of spendable | #4–#6 |
|---|---|---|---|
| 9 cats | $108 | 22% | Doncic $73, Tatum $54, Maxey $52 |
| **11 cats** | **$140** | **25%** | Haliburton $73, Doncic $63, Tatum $61 |

$140 of a $200 budget on one player is a strong claim for a tool to make. It is not an
arithmetic fault — the board still allocates exactly the spendable budget, which
`check_board.py` verifies.

**THE MECHANISM IS COMPRESSION, NOT EXPANSION**, and an earlier draft of this section had
it exactly backwards. Adding two categories does not widen the aggregate's spread; it
NARROWS it, because PF and FGMI are both negatively correlated with the sum of the other
nine, so adding them behaves like subtracting a fraction of the existing aggregate. That
is Finding 1 restated — FGMI is ≈ `−0.93·G_pts + 0.56·G_fgpct`, so it cancels most of
points. Measured on the same pool:

| | aggregate sd | total VOR above replacement | Jokic VOR | his share | $/unit |
|---|---|---|---|---|---|
| 9 cats | 2.56 | 223.4 | 7.87 | 3.52% | $13.68 |
| **11 cats** | **1.52** | **137.9** | **6.31** | **4.57%** | **$22.16** |

So the pool compresses toward replacement level (total VOR −38%) while Jokic compresses
less (−20%), his SHARE of the surplus rises, and since the fixed $3,056 is allocated in
proportion to VOR share, his price rises. The $/unit exchange rate nearly doubles because
the same money chases 38% fewer units.

**Whether that is right depends on what the column means.** As a *relative allocation of
a fixed budget* it is coherent, and it is even how auctions behave: flatten the field and
the one player who still stands out commands a premium, because the money has to go
somewhere. But it points the opposite way from Finding 4, which measured real matchup
edges SHRINKING ~30% at eleven categories — the league gets more random, so Jokic buys
less actual advantage. The linear seed and the threshold objective now disagree about the
top of the board more than they used to, which is exactly the risk Finding 1 named.

**Two practical consequences worth stating plainly.** First, `market_price` is a
prediction of what the ROOM will pay, and the room is not running this model — they are
looking at ESPN values that will not reflect an eleven-category re-weighting nearly this
hard. A $140 market price for Jokic is very unlikely to be what actually happens in the
auction. Second, see Finding 11 for what the independent scorer says the number should
be.

`test_pricing.py` keys its reference band on the live category count rather than carrying
the nine-category `$75–115` forward, and the band is deliberately tight enough
(`$115–155`) that further drift has to be looked at rather than absorbed.

**A second-order consequence, pinned rather than fixed:** the positional replacement-level
spread compresses from 0.544 to 0.231 (PG was the deep one at −1.121; now SG is, at
−0.673). That flipped the sign of the documented wart in
`test_projected_strength_carries_positional_composition_noise` — buying Jokic at fair
value used to leave a team *below* an unspent one and now leaves it above. The test now
pins the identity that produces the gap rather than its direction, because the direction
was never the property.

### Finding 12 — should the board price each player at their BEST punt build? No. Researched, not changed.

*Two proposals, pulling against each other: (a) value each player at `max_s marginal(p, s)`,
their best build; (b) reward players who stay useful across MANY builds as the draft
evolves, because flexibility has option value. Both are coherent instincts and they
conflict. This is what the measurement says.*

**THE DECISION PROBLEM, stated properly.** What a player is worth is

```
V(p) = E_futures[ max_s U(roster + p, s) ]  -  E_futures[ max_s U(roster, s) ]
```

— the best you can do WITH him, minus the best you could already do WITHOUT him. The max
is INSIDE the expectation, which is what creates option value: you commit to a build
later, under uncertainty, so a player who is useful in more of the futures you might end
up in is genuinely worth more.

**PROPOSAL (a) IS NOT THAT, AND IS STRICTLY WORSE THAN WHAT IS ALREADY THERE.**
`max_s Δ(p,s)` is not `max_s U(+p,s) − max_s U(s)`: it credits a player with the full
improvement under their best build while ignoring that you could have switched to that
build *without* them and banked part of it already. It is therefore an upper bound, and
measured at 96 picks on the real board it is a loose one:

| | mean value | rank corr with the decision-theoretic object | mean rank gap |
|---|---|---|---|
| `max_s Δ` (proposal a) | +0.0558 | 0.863 | 9.1 places |
| **current blend** | +0.0039 | **0.965** | **4.8 places** |
| the object itself | +0.0132 | — | — |

`max_s Δ` overstates by **322% on average** and is an upper bound on *every single
candidate* (verified, not assumed). Pricing off it would systematically overbid the whole
board, which is the one failure mode a draft cannot absorb. **The current blend is already
much closer to the right answer than the proposed replacement.**

**THE CURRENT BLEND IS THE FIRST-ORDER TERM OF THE RIGHT FUNCTIONAL, which is why.**
If you model "which build will I end up in" as a soft choice with temperature `T`, the
correct value is a smooth maximum, and expanding it:

```
LSE_β(base + Δ) − LSE_β(base)  =  Σ_s w_s Δ_s  +  (β/2)·Var_w(Δ)  +  O(Δ³),   β = 1/T
                                  \_____________/
                                  exactly `weights @ normalized`, the current code
```

Verified numerically: the residual falls as Δ² for the first-order form and Δ³ with the
variance term added. So the existing design is not an approximation someone settled for
— it is the correct object's leading term, and the annealed temperature is doing exactly
the job option value requires (near-uniform early when the build is unknown, concentrated
late when it is not).

**AND THE MISSING TERM IS THE OPTIONALITY PREMIUM, which is why it is tempting.** The
second-order term `(1/2T)·Var_w(Δ)` is a bonus for players whose value varies across
builds. Measured on the real board it is **1.0–2.4% of the blend at the median** and moves
**at most 2 board places anywhere**, with zero players moving more than 5 places at any
point after pick 0.

**THE DECIDING ARGUMENT: the premium is not identifiable.** Both the smooth maximum and
its variance term require adding `fit_s` (an end-state probability) to `Δ_s` (a
slope-normalised marginal). Those are different units, so the sum needs a conversion
constant `k` that nobody has measured. It is not a detail — it *is* the answer:

| `k` | candidates whose acquisition would change the best build, at 64 picks |
|---|---|
| 0.01 | **0** |
| 0.1 | **0** |
| 1 | 37 |
| 10 | 177 (every live candidate) |
| 100 | 177 |

The entire build-switching effect — the thing an optionality premium would pay for —
is manufactured by choosing `k`. At conservative `k` it does not exist at all, and the
ranking the "correct" object produces is itself unstable in `k` (rank corr against the
`k = 1` ordering falls to 0.767 by `k = 100`). An earlier draft of this section reported
"24 switchers at 32 picks, 37 at 64" as a finding; that was an artifact of implicitly
setting `k = 1` and is withdrawn.

So implementing either proposal means inventing a new un-derived constant, in the layer
§12 records a full sweep of producing nothing but confidence intervals straddling zero,
to buy an effect measured at ~1–2% — against a harness whose own SEM is ~0.009 win rate
and which cannot resolve anything below ~0.02. **The model does not change.**

**Why the two instincts nevertheless both felt right.** They are describing the same
thing from opposite ends, and the pool settles it: the per-strategy marginal vectors
correlate at **+0.63 to +0.78** across builds. Strategies mostly agree about who is good,
so "best build value" and "useful across builds" are nearly the same ranking, and the gap
where they differ is the 1–2% above.

### Finding 13 — what IS wrong is display: a cancelled blend reads as "no signal"

The one real problem in this area survives the analysis above, and it is not a pricing
problem.

For a genuine specialist the builds disagree so violently that the weighted mean cancels
to approximately zero. OG Anunoby at pick 0: **blended `−0.00004`, cross-build sd
`0.053`** — the spread is over a thousand times the reported value. The board prints a
number indistinguishable from "worthless" when the truth is "large value, and its sign
depends on which build you commit to."

That is the same failure class this repo already handles correctly twice: a collapsed
walk-away price renders `—` and says "no signal, not a zero", and the league board emits
`null` on the diagonal rather than the 0.5 it computes. A cancelled blend deserves the
same treatment and does not currently get it.

**The related case, from Finding 11a: `already_there` and the displacement gate zero a
marginal for two completely different reasons and the screen cannot tell them apart.**
Giannis's marginal is 0 because the imputation already projects him onto my roster;
Jaren Jackson Jr.'s is 0 because his baseline cannot displace my weakest contributor.
The first means "we assumed you get him anyway", the second means "he does not improve
your lineup". Both render as a blank row with no chips. `strategy_chips` is structurally
incapable of firing for either, because it compares per-strategy marginals that are all
exactly zero — so the fix cannot live in the chip logic.

Phase 9 already names this split as its first move ("split the 57% of collapsed curves
into 'candidate cannot crack the lineup' versus 'noise floor ate the signal' — they need
different fixes and the split costs one extra field"). Finding 13 is that the same split
is needed on screen, not only in the seat's log, and that a third case — "the builds
disagree and cancelled" — belongs in it.

### Finding 11 — the post-build sanity audit: what survived, and what did not

*Asked directly: does the top of the board make sense, is Giannis really that cheap, and
is $140 for Jokic defensible? Four things came back clean, four did not.*

**CLEAN — the arithmetic is not the problem.**

- The board decomposes exactly: `agg₁₁ = agg₉ + G_pf + G_fgmi` with a residual under
  0.05 for every player checked. There is no hidden coupling; every rank change is the
  two new columns and nothing else.
- Signs: `corr(PF/game, G_pf) = −1.000`, `corr(FGMI, G_fgmi) = −1.000`.
- **Jokic is #1 by TRUE marginal win probability under all twelve punt builds**, not just
  by the linear seed. His rank is not in question.
- The top 12 is defensible player-by-player. Ware (#9) and Kessler (#10) are the
  aggressive calls, and they survive scrutiny: Kessler wins FG%, FGMI, REB and BLK from
  one roster spot on .671 shooting and a league-best 2.4 FGMI. True marginal puts him at
  #6, slightly BETTER than his board rank, so the board is if anything conservative.

**NOT CLEAN — four issues, in descending order of how much they should change behaviour.**

**11a. Giannis is not a #44 player, and the tool cannot tell you so.** True marginal rank
among the rostered tier: **#24 balanced, #3 under Punt FT%, #3 under Punt FT%+TO**. The
board says #44 at $22.

The cause is not the new categories — they cost him 1.18 of aggregate against Jokic's
1.10, i.e. almost identically. It is `G_ft% = −3.70`, in a category whose G-score spread
is 0.45. Attempt-weighting is working as designed (.627 on 11.0 FTA/game is genuinely
category-defining), but **a LINEAR aggregate charges all 3.70 of it, while the threshold
objective cannot lose a category more than once.** Every extreme single-category weakness
is over-charged by the seed, and Giannis is the most extreme case in the pool.

The punt ensemble is the designed remedy and it *does* see him: forcing him into a lineup
under Punt FT% is worth **+0.108** of objective. But the draft helper displays **no
strategy chips at all** for Giannis, because his marginal is forced to exactly 0 — the
imputation already projects him onto my roster at $22, so `already_there` fires. Jaren
Jackson Jr. (board #128 / $1, true #74) is silenced the same way by the displacement
gate. *The one canonical punt-FT% target in the league shows no punt signal.* That is the
most actionable gap this audit found.

**11b. The $140 mechanism is COMPRESSION, and the price is three times more fragile than
it was.** See Finding 9 for the mechanism. The fragility is the new part:

| | replacement rank ±8 moves the top price |
|---|---|
| 9 cats | $99 … $108 … $117 (±8%) |
| **11 cats** | **$131 … $140 … $176 (±26%)** |

Because the surplus pool shrank 38%, every price is now a bigger share of a smaller
denominator, so the whole board is far more sensitive to where replacement level lands.
$140 is not *wrong*, but it is not a number to defend to the dollar.

**Three separate attempts to measure Jokic's true break-even price all failed**, and the
reason is structural rather than fixable by more samples: once the fifteen opponents hold
the expensive players, my seat's budget never binds, so the price of Jokic stops affecting
which other players I can buy and the sweep goes flat. A greedy fill instead jumps between
discrete rosters and produces a non-monotone curve ($80 beating $60, $165 beating $150).
**The break-even price of a star is not answerable with the current harness**, and the
honest statement is that it is unmeasured rather than confirmed.

**11c. `market_price` is a prediction about the ROOM, and the room is not running this
model.** Your leaguemates are looking at ESPN values that will not reflect an
eleven-category re-weighting anywhere near this hard. A $140 Jokic, a $50 Kessler and a
$1 Jaren Jackson Jr. are what *this* model believes; they are very unlikely to be the
prices the auction actually clears at. Treat the column as "what he is worth under the
new rules", not "what he will cost".

**11d. PF is more minutes-coupled in the model than in reality**, matched on MPG band:

| MPG band | real 2025-26 `corr(PF/g, MPG)` | model |
|---|---|---|
| 10–40 | 0.602 | 0.794 |
| 15–40 | 0.493 | 0.662 |
| 20–40 | 0.283 | 0.464 |
| 25–40 | 0.045 | 0.153 |

The cause is visible in the rate spread: shrunk PF/36 has sd 0.606 against a real 0.860,
a ratio of 0.705. That is *statistically correct* — a conditional expectation is meant to
have less spread than the quantity it estimates — but it has a consequence worth naming:
inside the model, PF looks more like a tax on minutes and less like a skill that separates
players than it will on the night. The direction is reassuring (the model UNDER-states how
much fouls differentiate, so Finding 10's "PF is the noisiest category" is partly
self-inflicted) but a genuinely high-foul player like Jackson is shrunk toward the mean
and his penalty understated.

**11e. The league now has three correlated usage taxes.** At G-score level over the top
200: `corr(G_pts, G_fgmi) = −0.937`, `corr(G_tov, G_fgmi) = +0.811`. PTS and FGMI are very
nearly the same axis with the sign flipped, so the league is closer to *ten* categories
than eleven, and TO/FGMI/PF move together — a high-usage star now loses three categories
close to automatically. That is what puts Doncic (32.7p / 8.7r / 8.8a) at #5 on 12.3 FGMI
and 4.0 TO. It is a real property of the rules, not a modelling fault, but the
Poisson-binomial DP treats the eleven as independent. Finding 3 measured that error
empirically at the team-week level and found it *halves* at eleven categories, which is
the right unit and the right reassurance — but it is the assumption most worth re-checking
if anything downstream looks wrong.

### Finding 10 — PF is the noisiest category in the pool, which corroborates the decision to model it loosely

`check_board.py`'s denominator inflation, `sqrt(sigma^2 + kappa*tau^2) / sigma`, over the
real pool. Higher means weekly noise dominates player spread:

| PF | STL | TO | BLK | PTS | REB | 3PM | FGMI | AST |
|---|---|---|---|---|---|---|---|---|
| **2.286** | 2.055 | 1.508 | 1.496 | 1.396 | 1.373 | 1.359 | **1.340** | 1.262 |

(The nine counting categories; the two percentage categories carry a different
denominator and are not comparable on this scale.) PF is the **worst of them** and FGMI
the second best, which is the ordering Finding 5 predicted. The absolute numbers do not match Finding 5's table (it reports PF at 0.612 of
spread surviving, this implies 0.437) because these are measured against the bootstrapped
top-200 anchors with kappa applied and Finding 5's were not — **the ordering replicates,
the magnitudes do not**, and only the ordering was ever load-bearing.

The practical consequence is reassuring rather than alarming: PF being unsourced costs
little precisely because PF is nearly a coin flip for everyone. A modelled rate at
r = 0.859 is more than good enough for a category this noisy.

### Two bugs the browser caught, again

Neither was visible to 355 passing tests, which is now the fifth and sixth time this has
happened on this project.

1. **The decision columns fell off the right edge.** Adding PF and FGMI pushed the table
   to 973px inside an 882px pane, and what scrolled out of view was `$`, walk-away and
   fit — the three columns the entire screen exists to produce. Every stat was visible
   and every number correct. Fixed by tightening the gutters on the thirteen dense stat
   columns and showing one strategy chip instead of two; the table now measures exactly
   the pane width.
2. **A CSS class name collision that collapsed the whole table.** The new
   `.stat` class for stat cells was already in use for the header's stacked stat blocks,
   where it sets `display: flex` — applied to a `<td>` that stacks every cell into its own
   row. The board rendered as a vertical column of numbers. Renamed to `.statcol`, with
   the reason recorded in the stylesheet.

### The harness under eleven categories

It runs. The resample scorer builds donors from the refreshed cache (366 self-donors + 62
profile-matched) and grades all eleven categories.

**No measurement has been taken.** A 6-trial smoke run returned
`+0.018 [−0.072, +0.108]` under the resample scorer, which is noise and is recorded here
only to say the pipeline is intact. One number from it is worth re-measuring properly,
because spend is far less noisy than win rate: the engine spent **$188 of $200** against
the **$144** Phase 8 measured under nine categories. If that holds at N ≥ 200 it would
mean the budget passivity Phase 9 was convened to diagnose is substantially a
nine-category artefact. It would be a mistake to believe that on six trials.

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

*Phase 8 now exists, and the rule survives it intact.* What the harness licenses is
**measuring** a change at N ≥ 200 under both scorers — not tuning. Its own deltas came
back with SEMs around 0.009, so a knob worth less than ~0.02 of win rate is below the
noise floor at that sample size, which is the same wall §12's sweep hit at N=10.

**ANSWERED 2026-09-17: draft is days away.** Phases 6–7 were already built, so the
recommendation above resolved by itself — the tool is usable and market prices are the
column to lead with. **Phase 9 is deferred until after the draft.** Model work stops
here: nothing in `constants.py` or `pricing/` moves while a live draft is days out, since
a change judged at SEM ~0.009 is not worth the risk of breaking the one thing that has to
work on the night.

What the days-out window went to instead, all of it display or robustness:

- a collapsed walk-away now renders `—` with "no signal, not a zero" stated on screen and
  counted in the footer (118 of 145 at pick 0), because phase 8 measured what reading
  those blanks as valuations costs;
- **a corrupt backup could brick a live draft** — `import_text` validated the log's
  structure but not the league's rules, so a backup naming a renamed team was written to
  disk and left the draft unloadable. Found by exercising the crash-recovery path against
  a running server, which no test had done;
- `_guard` was being handed already-evaluated state, so a `DraftError` on `/api/snapshot`
  came back as an opaque 500 instead of the sentence that explains it;
- a draft-day runbook in the README, including "rename the teams before the draft".

When phase 9 resumes, the first move is in that section: split the 57% of collapsed
curves into "candidate cannot crack the lineup" (the counterfactual is wrong) versus
"noise floor ate the signal" (the lookahead is wrong). They need different fixes and the
split costs one extra field in the seat's log.

**Since then, phase 7b landed and the deferral still holds.** The League Board and Trade
Analyzer were the only work left that the freeze permits — display layers on their own
endpoints, with nothing in `constants.py` or `pricing/` touched and the draft tab's own
code path unchanged. They also paid a dividend the freeze did not promise: scoring all
pairs put §4.2's objective on screen next to a plain win rate, and the gap between the
two columns is the clearest picture the project has of what top-weighting actually does
— see the Δ top-weighted finding in phase 7b.

---

## Phase 11 — An outside review, and four measurements that reorder phase 9 ⬜

*An external reviewer was given `docs/MODEL_BRIEF.md` and returned eleven structural
criticisms plus a proposed priority order. Its central claim: the measured regression is
structural rather than under-tuned, and the dominant failure is not the WTP grid. **That
claim is largely right, but not for the reasons given** — three of the mechanisms it
proposes are wrong, and two of this repo's own recorded diagnoses are wrong too. Nothing
was changed in this phase; it is measurement plus a revised roadmap.*

### The four measurements

All at pick 0 on the real eleven-category board, `scratchpad/probe*.py`.

**M1 — the top-7 rule discards 16.2% of roster value and zeroes 88% of the board.**

| Quantity | Value |
|---|---|
| Projected roster baseline value, all 9 | 3.550 |
| …top 7 only | 2.974 |
| **Discarded by `contributors = 7`** | **0.576 (16.2%)** |
| Candidates with marginal **exactly** 0.0 | **377 of 428 (88.1%)** |
| …displacement-gated | 368 |
| …`already_there` | 9 |
| **Zeroed inside the rosterable tier (VOR > 0)** | **94 of 145** |

The gate is `baseline[C] ≤ baseline[weakest contributor]`, and the weakest contributor of
a fully-imputed roster is Cade Cunningham at 0.321. Every one of the 368 is a player the
board reports as worth exactly nothing to you.

**M2 — `already_there` is a rounding error and the displacement gate is the whole
problem.** Finding 11a and Finding 13 both lead with `already_there` (it is what silences
Giannis). It accounts for **9 rows**. The displacement gate accounts for **368**. The
write-ups have the emphasis exactly backwards.

**M3 — the "selection-slack asymmetry" does not exist as phase 5 describes it.** Phase 5
says "the base fills 9 slots and contributes its best 7, discarding 2. Any priced
alternative fills 8 and contributes 7, discarding 1." Measured:

```
base      : roster=9  standins=9  lineup=7  discards=2
with cand : roster=9  standins=8  lineup=7  discards=2
```

**Both states hold nine players and discard two.** Slot scarcity is already modelled
correctly and there is no slot-count asymmetry to remove. What does differ is the number
of free **pool draws** — 9 against 8 — so the base gets one extra chance at a lucky
stand-in and then keeps the best 7 of 9. That is genuine optionality (nine unknown future
picks really are worth more than eight plus a fixed player), but its **magnitude is
inflated by the discard rule**, and under M5 it largely disappears.

**M4 — the continuation value is violently non-monotone in budget, and the cause is not
the one the reviewer proposed.** Sweeping my own budget with everything else held:

| Measured in | Non-monotone steps | Worst inversion |
|---|---|---|
| Summed roster **baseline value** | **0 of 19** | — |
| Top-weighted **objective** | **17 of 32** | **+0.146 as budget FELL $5** |

+0.146 is larger than any real signal in this model — the best single punt at eleven
categories is +0.072. So the reviewer's conclusion (the continuation model is incoherent,
and PAVA is patching a symptom) is **confirmed**, but its stated mechanism — "nearest-price
matching picks a worse specific player when budget rises" — is **falsified**: nearest-price
imputation is perfectly monotone in baseline value.

**M5 — the real cause: the lineup is SELECTED by the static seed and EVALUATED by the
live objective.** They are different value functions, so the selector does not pick the
lineup the evaluator wants:

```
lineup chosen by baseline_value : 0.50000
best 7 of 9 by the objective    : 0.53971   (+0.0397, exhaustive over all 36)
baseline picks : Damian Lillard (base 0.417, gp 50), Tre Jones  (base 0.440, gp 68)
objective wants: Keegan Murray  (base 0.287, gp 72), Cason Wallace (base 0.289, gp 78)
```

That is phase 5's "gp-25 player whose static baseline earns him a lineup spot he cannot
repay in live production" — now localised to a single line, `top_contributors`, and
generalised. As budget moves the stand-in set changes, which 7 of 9 survive the baseline
sort flips, and the objective hops **for a reason unrelated to the budget**. This is the
mechanism behind the WTP curve's non-monotonicity, and it is much cheaper to fix than
rebuilding a continuation frontier: 9-choose-7 is **36 combinations**.

### Two methodological facts that constrain every experiment below

**The harness cannot adjudicate the top-7 question.** `sim/scorer.py:81` calls
`top_contributors(..., settings.contributors)` — the independent scorer **shares the
lineup rule with the engine**, deliberately and with a docstring saying so. Setting
`contributors = 9` therefore changes the scoring rule for both arms symmetrically, and
measures "does the engine draft better when everyone believes all nine contribute", not
"is nine more correct than seven". This is precisely the shared-miscalibration trap
§13.3 exists to prevent, present for this specific assumption. **Priority 1 has to be
settled against the real NBA schedule, not against the harness.**

**Every headline failure number is a nine-category number, and at least one has moved.**
The live board today reports `wtp_collapsed = 11 of 145`, against the 118 of 145 that
phase 5, the README and the brief all quote. The 57.4%-of-lots and $144-spend figures are
from the same pre-Phase-10 harness and are equally suspect. **Re-measuring is a
prerequisite for the roadmap, not a step in it.**

### Verdicts on the eleven criticisms

| # | Criticism | Verdict | Class | Impact |
|---|---|---|---|---|
| 1 | Top-7 is wrong for a daily-lineup league | **Agree** — but **not** the root cause the chain below claims (Phase 12 M6–M7) | modelling error | moderate |
| 2 | Don't fix WTP with `GRID_POINTS`; continuation value is incoherent | ~~Agree on conclusion, reject mechanism~~ → **AGREE ON BOTH (withdrawn, see Phase 12 M6–M8)** | modelling error | **largest single defect** |
| 3 | Selection slack may be real opportunity cost | **Disagree** (and phase 5 is wrong too) | documentation error | small |
| 4 | Separate intrinsic value from acquisition cost | **Agree, blocked on data** | modelling error | moderate |
| 5 | Drop the opponent ceiling from `max_bid` | **Agree** | modelling error | **+0.020, measured** |
| 6 | Replace `sum(G)` with a contextual neutral value | **Partially agree, defer** | approximation | moderate |
| 7 | Category dependence; my framing of it was wrong | **Agree, deprioritise** | approximation | ±0.02–0.03 |
| 8 | Bootstrap `P(strategy optimal)` instead of a temperature | **Partially agree, defer** | approximation | small |
| 9 | Board sort key | **Agree** | UI | trivial |
| 10 | Show strategy sensitivity, don't price it | **Agree** | UI | small |
| 11 | Percentage schedule variance does not cancel for a team | **Agree — bigger than expected** | modelling error | **+10–17% variance** |

**On #3.** Rejected as stated, and phase 5's own wording is withdrawn (M3). The reviewer's
advice — "do not remove the slot-consumption penalty" — is right, but there is no penalty
to remove: it was never there to begin with.

**On #7, a correction I owe.** `MODEL_BRIEF.md` justified the independence concern with
"PTS and FGMI are ~94% anti-correlated". The reviewer is right that this is the wrong
statistic: that is a **cross-player** correlation of G-scores, and the DP's assumption is
about **weekly category outcomes conditional on two fixed rosters**. Finding 3's team-week
measurement is the relevant evidence and it says the error *halves* at eleven categories.
The brief has been corrected.

**On #11, which the reviewer under-sold.** The current justification — makes and attempts
move together when game count changes, so schedule variance cancels — is valid for one
player's own percentage and false for a team ratio over heterogeneous shooters. Using the
reviewer's own first-order term `dP/dG_i = A_i(p_i − P)/Σ_j G_j A_j` on the real projected
lineup:

```
fg_pct:  modelled sd 0.03069   omitted sd 0.00976   variance inflation +10.1%
ft_pct:  modelled sd 0.04295   omitted sd 0.01791   variance inflation +17.4%
```

FT% is worse because FT shooters are far more heterogeneous than FG shooters. **This is
a candidate explanation for a number already measured from a different direction:** phase
8 found `resample = 0.903 × parametric + 0.052`, i.e. the engine's variance model
overstates roster separation by ~9%. Missing variance is exactly what produces that sign.
Two independent measurements pointing at the same magnitude moves this off the backlog.

**On #4, a trap worth naming.** The bots' willingness is generated from `market_price`
plus noise. Introducing an expected-clearing-price model without changing the bots grades
the engine against its own assumption; changing the bots too makes the harness's room a
thing we invented to match the model. Neither is a clean test, which is a second reason
this sits below the structural fixes.

**On #6, why it is deferred rather than rejected.** A contextual neutral value
`E_R[U(R+p) − U(R)]` is circular in the current architecture — a static value is needed to
build the rosters `R` that the contextual value is measured against — and under the
present lineup rule it is degenerate, because 88% of those marginals are exactly zero
(M1). After priority 1 it stops being degenerate and the fixed point becomes reasonable to
iterate offline, once per projection update. Revisit then, not now.

### The revised roadmap

**P1 — Settle the lineup model against the real NBA schedule.** Not against the harness
(see above). Fetch the 2026-27 daily schedule, and for random 9-man rosters compute the
share of player-games lost to the 7-slot daily cap. A crude binomial estimate
(9 players, P(game on a given day) ≈ 3.28/7 ≈ 0.469) puts `E[overflow]` near **0.3% of
player-games**, which if it survives contact with the real clustered slate means
`contributors = 7` should be `9` minus a congestion haircut, and the displacement gate
should be deleted rather than tuned. *Cheapest falsification: the schedule fetch plus a
20-line simulation. No model code changes until it reports.*

**P2 — Make lineup selection and evaluation use the same value function.** Replace
`top_contributors`' baseline sort with a selection that maximises the objective —
exhaustively at 9-choose-7 = 36, or greedily if that proves hot in the WTP inner loop.
Worth +0.0397 of objective at pick 0 on its own (M5), and it is the traced cause of the
continuation value's 17-of-32 non-monotonicity (M4). *Cheapest falsification: re-run the
budget sweep and count inversions; they should approach zero.* Do this **before** touching
`GRID_POINTS`, and before considering the reviewer's beam-search frontier — which stays on
the list only if P2 fails to restore monotonicity.

**P3 — Remove the opponent ceiling from `max_bid`.** Keep it, renamed, as a separate
"expected clearing price" column, and add "expected surplus". The conceptual argument and
the measured +0.020 agree, and `wtp.py`'s own docstring already says the output is a
walk-away price rather than a bidding policy — the ceiling contradicts it in code.
*Cheapest falsification: `--policy crossing` at N=200, which already exists.*

**P4 — Add the percentage composition variance term.** One extra term in
`variance.py`, sized at +10.1% / +17.4% (above), with a standing prediction: it should
move `resample ≈ 0.903 × parametric` toward 1.0. *Cheapest falsification: re-fit that
regression over 800 team-scores and see whether the slope rises.*

**P5 — Re-measure everything at eleven categories.** N ≥ 200 paired, both scorers, after
P2–P4. Until this runs, `−0.0381`, `57.4%`, `$144` and `118 of 145` are all
nine-category history and must not be cited as the current state.

**P6 — Then, and only then, the secondary list.** Acquisition-cost modelling (P4 in the
reviewer's order, demoted for the data and harness reasons above), contextual static
value, category covariance by MVN + QMC, bootstrap strategy weights, board sort keys,
strategy-sensitivity display.

**What stays frozen.** Every GUESS constant, including `GRID_POINTS`,
`PUNT_TEMPERATURE_*`, `TOP_TEAM_WEIGHT_BETA`, `END_STATE_AFFORDABILITY_TOLERANCE`,
`OPPONENT_FIT_MARGIN` and `STRATEGY_FIT_THRESHOLD`. The reviewer and this repo agree, and
phase 8's SEM of ~0.009 means none of them is resolvable anyway.

### Is the dominant failure still "a WTP grid problem"?

No — that much stands. **But the chain below is SUPERSEDED by Phase 12's M6–M8, which
tested it directly and falsified the two links in the middle.** It is kept as the record
of what was believed before those three probes ran. The corrected chain is in Phase 12.

~~The chain that now has evidence behind it:~~

```
contributors = 7 misreads a daily-lineup league          [M1: 16.2% of value discarded]
  → the displacement gate zeroes 368 of 428 candidates   [M1, M2: 94 of 145 rosterable]
  → the lineup selector disagrees with the evaluator     [M5: +0.0397 left on the table]
  → the continuation value hops with budget              [M4: 17 of 32 steps, up to +0.146]
  → WTP curves are non-monotone and need PAVA to stand up
  → crossings collapse, the seat under-bids, spend correlates with outcome at +0.535
```

The grid is the last link in that chain, which is why densifying it was always going to
disappoint. The opponent ceiling is a separate, additive failure sitting on top of the
output — real, measured at +0.020, and cheap to remove, but not the cause of the rest.

---

## Phase 12 — The remodel 🚧 **S1–S4 built; S5 next**

*Three further measurements withdrew two of Phase 11's own verdicts, and the result is a
different and much shorter critical path. S1–S4 are now implemented. S1, S2 and S3 pass
their gates; S4's own falsification did not, and the reasoning for keeping the term anyway
is recorded under S4. S3 also exposed a real defect in S1, written up there. Everything
from S5 onward remains a build order with a falsification test attached to each step.*

### M6–M8: the three probes that reordered everything

**M6 — fixing the lineup rule does NOT unzero the board.** Phase 11 (M1) found the
displacement gate zeroing 377 of 428 candidates and blamed `contributors = 7`. Tested by
moving the gate to the weakest of nine instead of the weakest of seven:

```
top 7 of 9 (current)   weakest = 0.321 (Cade Cunningham)   gated 371/428   rosterable 88/145
all 9 contribute       weakest = 0.287 (Keegan Murray)     gated 368/428   rosterable 85/145
```

**Three rows.** The gate is not a top-7 artifact. It is the correct price-blind answer to
the question being asked: against a roster already full of ~$22 stand-ins, a player worse
than a $22 stand-in genuinely adds nothing *at zero price*. The marginal is price-blind by
design — handling price is what the WTP curve is for. So this is an **interpretability
problem, not a modelling error**: a correct answer to a question that is not useful for
60% of the rosterable tier, displayed as though it were informative. Phase 11's M1/M2
framing is corrected accordingly; the 16.2% of discarded roster value is still real and
still worth fixing, but it is not what zeroes the board.

**M7 — and it does not restore monotonicity either.** Run with `contributors = 9` through
`FBB_SETTINGS_PATH` (live settings untouched), which removes the 7-of-9 selection problem
*entirely* — there is no selection left to get wrong:

| | non-monotone steps | worst inversion |
|---|---|---|
| `contributors = 7` | 17 of 32 | +0.14619 |
| `contributors = 9` | **16 of 32** | +0.11545 |

So M5's "the lineup is selected by the seed and evaluated by the objective" is real
(+0.0397 of objective left on the table) but is **not** the driver of the hops.

**M8 — the completion rule is the driver, and the reviewer had it right.** Phase 11
rejected the reviewer's mechanism on the grounds that nearest-price imputation is monotone
in *baseline value* (0 inversions of 19). That was the wrong yardstick: baseline is not
the objective. Measured properly, against three completion rules:

Run it with `.venv/bin/python backend/scripts/check_continuation.py`, which is the S1
gate below. All three rules go through the *same* lineup rule, which matters — a first
pass at this compared rule A under top-7 against rules B and C under all-9 and so
conflated the completion rule with the lineup rule; those numbers are withdrawn.

| Completion rule | non-monotone | worst | obj @ $200 | @ $150 | @ $100 | @ $60 |
|---|---|---|---|---|---|---|
| **A — nearest-price** (retired by S1) | **17 of 32** | +0.14619 | 0.50000 | 0.48535 | 0.33742 | 0.33185 |
| **B — best affordable by baseline** (the shape `punt.py`'s end-state fill already uses) | 11 of 32 | +0.05869 | 0.51885 | 0.50040 | 0.32879 | 0.41886 |
| **C — greedy by objective, affordable** | 13 of 32 | +0.07613 | **0.65926** | 0.63259 | **0.58361** | 0.52215 |

Three findings, and the third is the one that changes the build order.

1. **Nearest-price is non-monotone because it selects on price alone.** The threshold
   objective is acutely sensitive to *category composition* — that is the entire reason
   punting works — and a price-matched completion's composition is arbitrary and jumps
   discontinuously as the price target moves. The reviewer's claim, "more budget can
   select a different stand-in who happens to produce a worse live roster", is **confirmed
   and the Phase 11 rejection of it is withdrawn.**
2. **Nearest-price is also badly suboptimal: 0.500 against 0.659 at full budget**, and the
   gap *widens* as budget falls — 0.337 against 0.584 at $100, where price-matching has
   its worst collapse. The model projects every team as a manager who buys whoever costs
   about the right amount. That is not a noisy estimate of the room; it is a different and
   much worse room.
3. **Selecting by value is not enough on its own — it has to be value under the
   OBJECTIVE.** Rule B, which picks the best affordable player by `baseline_value`, buys
   almost nothing at full budget (0.519 against 0.500) and is actively worse at $100. Only
   rule C, greedy on the threshold objective itself, opens a real gap. That is the same
   lesson as M5 arriving from the other side: `baseline_value` is a linear G-score
   aggregate and the objective is a category-composition-sensitive tail probability, and
   optimising the first does not optimise the second. Any S1 implementation that completes
   rosters by baseline value will reproduce most of this defect.

And note **no rule is monotone** — 11 and 13 of 32 for B and C. Greedy is myopic and the
per-slot budget split makes it path-dependent, so monotonicity cannot come from a better
generator. It has to be imposed.

### The corrected causal chain

```
imputation completes rosters by PRICE MATCHING, not by value
  → the projected roster is ~0.25 of objective below what the same budget can buy  [M8]
  → its category composition jumps discontinuously with budget                     [M8]
  → the continuation value is non-monotone in budget                      [M4: 17/32, +0.146]
  → WTP curves are non-monotone, and PAVA is required to make them stand up
  → crossings collapse, the seat under-bids, spend correlates with outcome at +0.535

separately, and NOT upstream of the above:
  contributors = 7 discards 16.2% of production and costs +0.0397 of objective  [M1, M5]
  the displacement gate zeroes 60% of the rosterable tier — correctly, but uselessly [M6]
  the opponent ceiling caps valid bids                                 [+0.020, measured]
```

`GRID_POINTS` is not in this chain at all, at either end.

### The build order

Each step names the change, the reason, and **the test that would falsify it**. Do not
proceed past a step whose test has not run.

---

**S1 — Replace the completion rule, and make the frontier monotone by construction. ✅**

The fix is not a better sampler on top of the current completion; it is to stop asking
"which player costs about `target`" and start asking "what is the best roster this budget
can still reach".

```
V̂(k, B) = max objective over generated completions of k slots costing ≤ B
```

Monotonicity does **not** come from the generator — M8 shows greedy-by-objective is still
13-of-32 non-monotone, because greedy is myopic and the per-slot budget split makes it
path-dependent. It comes from a one-line feasible-set argument: **any completion
affordable at `B` is affordable at any `B' > B`, so take the running maximum over the
budget grid.** That is the whole guarantee, it is free, and it is why this replaces PAVA
rather than stacking on top of it.

Three consequences worth deciding before writing code:

- **It must be greedy on the OBJECTIVE, not on baseline value.** Rule B buys almost
  nothing (M8). This is the same finding as M5, from the other direction.
- **The rule must change for ALL teams at once.** Re-imputing your side with a competent
  completion (0.66) while opponents keep the price-matched one (0.50) would make you look
  overwhelmingly strong and shrink every marginal toward zero. The WTP path holds
  opponents fixed while varying your budget, so an asymmetry here biases the output
  directly. A room of price-takers is not the room.
- **It makes the WTP curve CHEAPER, not more expensive.** Today the lookahead re-imputes
  one team per `(candidate, price)` — ~1,305 imputations per refresh. A frontier indexed
  by `(slots_remaining, budget_bucket)` is candidate-independent once position guidance is
  approximated, so it is built **once per team per draft state** and every candidate is
  then a single vector add on the existing additive contribution rows:
  `totals = real + row[C] + completion_totals[k−1, B−P]`. The whole candidate × price grid
  then goes through Φ in one pass, exactly as `marginal_values` already does. This is an
  architectural simplification, not a new layer.
- **Handle `C` already appearing in the completion** — swap the next-best in, or the
  candidate is double-counted.

*Falsification:* `backend/scripts/check_continuation.py` must report **0 inversions**
for the implemented rule (it reports 17, 11 and 13 for the three rules today); then re-run `check_bids.py` and require the WTP noise floor over
lineup-inert candidates to collapse toward a single value, since those candidates must all
return the same number. If PAVA is still load-bearing after this, S1 failed.

*Retire on success:* `isotonic_decreasing` and `zero_crossing`'s dependence on it, plus
the `non_monotone` diagnostic that exists to count the symptom.

**Built result (2026-09-18).** Both gates pass, and three implementation verdicts are now
settled rather than implied by the design:

- Every team is changed in one **simultaneous one-step refit**. The old nearest-price
  room is built only as a frozen opponent reference; every team's continuation is then
  chosen greedily on the threshold objective against that same reference. Updating teams
  sequentially would make league ordering causal, while iterating best responses has no
  convergence guarantee. The frozen reference is the smallest well-defined answer.
- The 1.15 affordability tolerance alone is **not a budget constraint**. Each greedy
  choice is now additionally capped by dollars actually left after reserving minimum
  bids, so every generated completion really costs `≤ B`. Without this, the feasible-set
  proof would be false even if the code took a running maximum.
- WTP generates the completion options once across the budget grid, reuses every option
  at every larger affordable budget, and evaluates candidate rows in one batch. If the
  candidate already appears in an option, one best affordable replacement is swapped in;
  the candidate is never double-counted.

Measured gates:

| Gate | Before | After S1 |
|---|---:|---:|
| Implemented continuation inversions, $200 → $40 by $5 | 17/32 nearest; 13/32 objective-greedy | **0/32** |
| WTP curves with any inversion at pick 0 | 145/145 (nine-category history) | **0/145** |
| `wtp($0)` spread over genuinely lineup-inert, non-stand-in candidates | sd 0.013 (nine-category history) | **69 rows, one exact value; range width < 1e-12** |

`isotonic_decreasing`, `WtpCurves.smoothed`, the `non_monotone` diagnostic, the API signal
and the frontend warning are retired. `zero_crossing` remains, but now interpolates an
already-monotone feasible frontier rather than a PAVA fit. The old Phase 5 warning was a
useful alarm; after S1 it would be stale misinformation.

---

**S2 — Remove the opponent ceiling from `max_bid`. ✅**

`wtp.py`'s docstring already says the output is a walk-away price rather than a bidding
policy, and then `max_bids` caps it with a bidding-policy quantity. Keep the ceiling,
renamed, as its own column.

```
Walk-away price:          $52     ← own valuation only
Expected clearing price:  $38     ← what the ceiling currently does, displayed honestly
Expected surplus:         $14
```

**Knock-on that must not be missed:** `BARGAIN_HIGHLIGHT_MIN = 3.0` exists *only* because
the ceiling mechanically returns `market + $1` on every player you out-value, producing
~140 phantom `+$1` bargains. Remove the ceiling from `max_bid` and that artifact
disappears — so the $3 threshold loses its justification and must be re-derived, not
inherited.

*Falsification:* `--policy crossing` at N=200 paired, both scorers, which already exists
and previously moved the delta from −0.0381 to −0.0180.

**Built result (2026-09-19).** `max_bid` is now the WTP crossing clipped only to the
buyer's own feasibility cap. The generation-2 room model survives as
`expected_clearing_price`, and the board shows `expected_surplus = walk_away − expected
clearing` as a separate column. A zero crossing still means "no signal", so its surplus
is blank rather than a manufactured negative number.

The bargain cutoff is no longer the un-derived `$3` guess. Green now means expected
surplus covers at least one legal auction increment, read from `min_bid` at call time.
At pick 0 the old signature is gone: **0 of 145** walk-away prices equal `market + $1`
(previously 101 of 145 after S1), and **123 of 145** intrinsic walk-away prices sit above
the room estimate. The resulting green signal is broad (**121 of 145** rows), which is
an honest new display verdict rather than a reason to tune another threshold against one
snapshot: S6 still owns signal interpretability.

The N=200 paired falsification was already run under the historical `crossing` policy and
measured the expected +0.020 movement. The harness keeps `crossing` as an alias so that
command remains reproducible; `walk_away` now has the same uncapped semantics as the app.
No new costly batch was launched for this implementation checkpoint.

---

**S3 — Settle the lineup model against the real NBA schedule. ✅**

Demoted from Phase 11's P1 by M6 and M7, but still a genuine misreading of the league
format: 7 active *daily* slots is not "the bottom 2 sit all week", and the current rule
discards 16.2% of every roster's production.

**The harness cannot adjudicate this.** `sim/scorer.py:81` calls `top_contributors(...,
settings.contributors)` — the independent scorer shares the lineup rule with the engine,
deliberately and with a docstring saying so. Changing `contributors` moves the scoring
rule for both arms symmetrically and measures the wrong thing. This is exactly the
shared-miscalibration trap §13.3 exists to prevent, live for this one assumption.

So: fetch the 2026-27 daily schedule, and for random 9-man rosters measure the share of
player-games lost to the 7-slot cap. A binomial estimate (9 players, P(game on a given
day) ≈ 3.28/7 ≈ 0.469) puts `E[overflow]` near **0.3% of player-games**; the real slate is
clustered, so the true figure is higher, and the question is whether it is nearer 1% or
nearer 10%.

- **If it is small**, set `contributors = roster_spots`. `top_contributors` becomes the
  identity, the 7-of-9 selection problem disappears outright (worth +0.0397), `strength`
  and lineup totals coincide, and κ moves 1.0769 → 1.0588.
- **If it is not small**, apply a **scalar congestion haircut** to every player's weekly
  rate. **Do not write a per-day lineup DP.** Team totals must stay a plain sum over
  player rows — that additivity is what makes the entire Φ/DP layer vectorise, and a
  composition-dependent haircut would destroy it for a correction of a few percent.

*Falsification:* the schedule simulation itself. No model code changes until it reports.

**Built result (2026-09-19).** It reported, and it said "small" without ambiguity.

`backend/scripts/fetch_schedule.py` caches the real 2026-27 slate (30 teams, 156 game
days, 80 of 82 games published — the 12 unscheduled slots are NBA Cup placeholders,
uniform at 2 per team, so clustering is unaffected). `backend/scripts/check_lineup.py`
then deals 4,000 random 9-man rosters out of the 144-player rosterable tier and counts
what the daily cap actually takes:

| | share |
|---|---:|
| daily-cap loss, the real rule | **0.915%** of player-games |
| value-weighted loss | **0.201%** of roster VOR |
| current rule (`contributors = 7`) | **4.493%** of roster VOR |

Stable to the third digit across seeds (0.912–0.922% over 4k–12k rosters). The plan asked
whether the truth was nearer 1% or nearer 10%: it is **0.92%**, about 3× the naive
binomial 0.3%, so clustering and same-team correlation are both real and both modest.

**The value number is 4.5× smaller than the game number, and that gap is the point.**
When nine players and seven slots collide you sit the weakest man *available*, so a rule
that discards games uniformly overstates what the cap takes. Any haircut calibrated on the
0.92% would over-correct by that factor. **Even with nobody ever injured** (`--healthy`,
all nine playing all 80 games) it is 3.1% of games but still only 0.595% of value — so the
verdict does not rest on this season's gp forecast being right.

So: **`contributors = roster_spots`, and no congestion haircut.** 0.2% is an order of
magnitude below phase 8's SEM of ~0.009; the honest model of a 0.2% effect is zero. κ
moved 1.0769 → 1.0588 as predicted, and `update_settings` now pulls `contributors` down
when `roster_spots` shrinks, by the same rule and for the same reason as `team_names` —
otherwise a mid-draft league resize fails on a setting the user never touched.

Two notes on the measurement itself. Measuring value required **VOR, not the G-score
aggregate**: a first pass summed `aggregate` and produced *negative* loss shares, because a
G-score is centred on a reference pool and 66 of the 144 rosterable players carry a
negative one. And **4.49% is not phase 11's 16.2%** and does not claim to be — that was
discarded production on imputed rosters, this is discarded VOR on random rosters. Different
constructions, same verdict.

Free corroboration of a FITTED constant on the way past: the slate gives 3.20 games per
team-week at 80 of 82 scheduled, and 3.20 × 82/80 = 3.28 = `GAMES_PER_WEEK`, exactly.

### S3 exposed a real defect in S1, and it had to be fixed for S3 to land

Setting `contributors = 9` collapsed the board: walk-away went from a median **+$19.7
above** market to **−$14.9 below**, only 3 of 145 rows kept a non-zero valuation, and
`check_bids` failed. A sweep says there is no cliff at `contributors == roster_spots` —
walk-away − market runs +173, +57, +20, −12.5, −14.9 for contributors 5→9, and
`roster_spots = 10, contributors = 9` gives +19.9 — so **the board's entire price level
was a function of how many roster slots the model believed were free.** That is itself
worth recording: phase 5's "$0 on 57% of lots" was being *masked* by the 7-of-9 discard
inflating every valuation.

But one number in the collapsed board was impossible: a **free** Tyrese Haliburton scored
**−0.020**. Buying a top-4 player for nothing cannot hurt a roster that has a slot for
him. The cause:

> `willingness_to_pay` built the candidate's continuation ONLY by running greedy from
> scratch over `unfilled - 1` slots. It never considered the other affordable way to carry
> a new player — take the full continuation you would have run anyway and **evict one
> body**. Those rosters cost strictly less than a continuation you could already afford,
> so the frontier was maximising over too small a feasible set.

Measured: `base continuation minus a $2 body, plus free Haliburton` scores **+0.076** at
$196 of a $200 budget, against the frontier's **−0.020**. Greedy is myopic and
path-dependent through the per-slot budget split, so a fresh 8-slot run is simply a
*different* roster from the 9-slot one minus a body — often worse. Under `contributors = 7`
the lineup discarded the two weakest bodies anyway, so the comparison could not see which
of them you were carrying and the omission stayed hidden.

Adding the eviction family fixes it, costs ~7s for a full board refresh, and cannot break
monotonicity: options only ever get *added*, each has a fixed cost, so the feasible set
stays nested in budget. Result at `contributors = 9`: walk-away − market median −$14.9 →
**−$6.3**, max −$1.0 → **+$32.2**, Jokic $73 → **$118**, Haliburton $0 → **$70**, and
`check_bids` passes. The continuation gate still reports **0 of 32** inversions.

One gate needed widening rather than fixing. `check_bids`'s "lineup-inert candidates share
one continuation value" excluded only *your own projected roster*; a candidate appearing in
**any** generated completion can be bought instead of stood in, which refunds their market
price into the budget and is a genuinely different continuation. With the exclusion
widened, `contributors = 7` passes exactly (51 rows, range width 0). At 8 of 9 the floor
splits into two exact clusters — that is **M5's selector/evaluator mismatch**, not a
frontier fault: `top_contributors` selects on `baseline_value` while the objective
evaluates, so a *stronger* inert candidate is forced to evict a *stronger* body to stay out
of the lineup. S3 removes it by making the lineup the identity, and the check now states
that precondition instead of asserting something false.

---

**S4 — Add the percentage composition variance term. ✅ built; its falsification did not pass**

Phase 11 sized the omission at **+10.1% of FG% variance and +17.4% of FT%**, and phase 8
independently measured the engine overstating roster separation by ~9%
(`resample = 0.903 × parametric + 0.052`). Missing variance produces exactly that sign.

The objection that this breaks additivity is wrong, and the decomposition is worth writing
down because it is what makes the change small. With `V_i` the variance of player *i*'s
weekly game count, `a_i` attempts per game, `m_i` makes per game, `p_i = m_i/a_i`,
`D = Σ E[G_i] a_i` and `P = N/D` the team percentage:

```
Var_sched(P) = Σ_i (a_i(p_i − P)/D)² V_i
             = ( S1 − 2P·S2 + P²·S3 ) / D²

  S1 = Σ_i m_i²  V_i        S2 = Σ_i m_i a_i V_i        S3 = Σ_i a_i² V_i
```

All three are **plain sums of per-player quantities**, and `P` and `D` are already
computed in `category_moments`. So this is three extra columns per percentage category —
six in total — on the existing `Contributions` matrix, and one line in `category_moments`.
Additivity, the subtract-and-add swap and the whole vectorised path survive untouched.

Note it also induces covariance between the percentage and counting categories through the
shared `G_i`, which the Poisson-binomial DP assumes away. That is the category-dependence
item, not this one; do not try to fix both here.

*Falsification:* re-fit `resample ≈ β × parametric` over 800 team-scores and require β to
move toward 1.0. If it does not, the term is right but something else dominates.

**Built result (2026-09-19).** The term is in, and its own falsification did not pass. Both
halves of that sentence matter.

`variance.py` carries three per-player accumulators per percentage category — `m²V`, `maV`,
`a²V` on **per-game** rates — and `category_moments` combines them into
`(S1 − 2P·S2 + P²·S3)/D²`. Additivity, the subtract-and-add swap and the vectorised
candidate batch all survive untouched; the layout went 24 → 30 columns and nothing else
changed. Verified directly: the term is **exactly zero** when every player shoots the team
rate (2.8e-14, clipped), which is the cancellation section 4.5 assumed in general and which
really does hold in that special case.

**The sizing did not reproduce.** Phase 11 predicted +10.1% of FG% variance and +17.4% of
FT%. Measured on the real top-9 lineup: **+3.4% and +3.3%**, ranging 0.9–6.2% and 2.7–15.1%
across random rosters. Roughly a third of the claim.

**And phase 8's β = 0.903 does not reproduce either — it is now ~1.03.**
`backend/scripts/check_pct_variance.py` fits `resample ≈ β × parametric` over 800
team-scores, building the before-arm by *zeroing the three new columns* rather than by
reverting code, so one roster set goes through one code path and the only difference is the
term under test:

| | β | corr |
|---|---:|---:|
| without the S4 term | 1.0316 | 0.9915 |
| with the S4 term | 1.0345 | 0.9919 |

Stable across seeds and across `contributors` 7 vs 9 (β 1.032–1.043 in every cell), so
**S3 is not responsible.** The sign has flipped: the parametric scorer now sits slightly
*narrow*, not 9% wide, and adding variance therefore moves β **away** from 1.0 by 0.003
while moving correlation **toward** 1.0 by 0.0004 — in 4 runs of 4, both directions
consistent.

⚠️ **What is NOT established:** whether β moved because the league went to eleven
categories or because this script deals random partitions where phase 8 used harness
drafts. That confound is real and this script cannot break it. **S5 owns it.**

**The term stays anyway, and the reasoning is the repo's own.** It is a correct variance
that was genuinely missing, its derivation is verified, and it improves correlation in
every run. Deleting correct physics because one calibration statistic moved 0.003 in the
wrong direction — when that statistic already sat within 4% of 1.0 before the term existed
— is tuning against noise, which §12 rules out in both directions. So the gate script tests
what can honestly be gated (the term cancels exactly; it moves the spread by a second-order
0.25%) and reports β as a **finding** rather than a pass/fail.

**The real casualty is the motivation, not the term.** "The engine overstates roster
separation by ~9%" was one of the two independent measurements Phase 11 used to argue for
this work. It is nine-category history and it is now withdrawn pending S5.

---

**S5 — Re-measure everything at eleven categories ✅.** N ≥ 200 paired, both scorers, after
S1–S4. Until this runs, `−0.0381`, `57.4%`, `$144`, `+0.535` and `118 of 145` are
nine-category history and must not be cited as the current state.

**S5 now owns three specific questions that S1–S4 handed it, and it is the only thing that
can answer any of them.**

1. **Is the post-S3 board better or worse?** S3 changed the price level of the entire board
   and nothing here validates the direction. At `contributors = 7`: 1 of 145 walk-aways
   blank, 139 of 145 green, the top nine valued at **$890** against a $200 budget. At
   `contributors = 9`: **84 of 145** blank, 19 green, top nine at **$588**. The blanks are
   concentrated where they are cheap — 53 of 62 below $12, 9 of 33 in $25–50, **0 of 12
   above $50** — so the tier that decides a draft is fully priced and sits near market
   (Jokić $118 vs $140, SGA $118 vs $117). That is a much better shape than phase 9's "$0
   on 57% of lots", which was a seat that could not spend its budget on anyone. But 58% is
   58%, and only a paired run at N ≥ 200 distinguishes "correctly conservative" from
   "phase 9 again, wearing a different hat".
2. **Why is β ≈ 1.03 when phase 8 measured 0.903?** Two candidate causes and S4's script
   separates neither: eleven categories versus nine, and random partitions versus harness
   drafts. Running the fit on the harness's own finished drafts at eleven categories breaks
   the confound directly.
3. **Does the S4 term help or hurt outcomes?** It moved β 0.003 the wrong way and
   correlation 0.0004 the right way, both far below anything a calibration statistic can
   settle. The harness measures win rate, which is the quantity that actually matters.

Note the harness's own `sim/scorer.py` now reads `settings.contributors` at 9, so an S5 run
grades a different lineup rule than every number above it in this file. That is intended —
S3 changed the model, and the scorer sharing the rule is exactly why the harness could not
adjudicate it — but it means **S5 is a re-baseline, not a comparison against −0.0381.**

**Built result, questions 1 and 2 (2026-09-19).** N=200 paired trials, policy `walk_away`,
both scorers, `contributors = 9`, eleven categories. Run with
`run_harness.py --n 200 --jobs 8 --log out/ --progress out/` — 2h22m of compute on eight
workers, where the same run serially is thirteen hours.

**THE PHASE 8 REGRESSION IS GONE AND THE SIGN HAS FLIPPED.**

| Scorer | Engine | Control | Delta | SEM | 95% CI | Phase 8 (nine cats) |
|---|---|---|---|---|---|---|
| Parametric | 0.5155 | 0.5019 | **+0.0136** | 0.0064 | [+0.0009, +0.0262] | −0.0466 |
| Resample | 0.5176 | 0.5018 | **+0.0158** | 0.0072 | [+0.0015, +0.0301] | −0.0381 |

Both scorers agree in sign, both intervals exclude zero, and the seat beat its own control
in 56% of trials. **Read the magnitude honestly: the lower bound is +0.0015.** This is a
two-SEM result, not a comfortable one, and the sign is the finding — a seat that was
reliably *worse* than a price-taking bot is now no worse and probably slightly better. It
is also a re-baseline, for the reason stated above: `contributors = 9` moves the scorer for
both arms, so +0.0158 is not −0.0381 plus 0.054 of the same quantity.

Everything phase 8 diagnosed as the mechanism has moved with it:

| | Phase 8 | S5 |
|---|---|---|
| spend | $144 of $200 | **$200** (min $193, sd $1); control $191 |
| WTP crossing $0 | 57.4% of lots | **23.9%** |
| expected clearing below the crossing | 12.3% | **5.2%** |
| mean rank | 10.5/16 | **7.7/16** |
| dead last | 21 of 200 | **5 of 200** |
| `corr(spend, delta)` | **+0.535** | −0.088 |

**Budget passivity is dead, and that kills the cut that diagnosed it.** `corr(spend, delta)`
was phase 8's strongest correlate and it is now a correlation of nothing against nothing:
the seat spends $200 in effectively every draft, so the spend bands collapse to one row.
The question moved rather than closing, and `diagnose_harness.py` gains the cut that
answers it — **not whether the budget is spent, but how it is spread:**

```
  correlation(top-3 spend, delta) = -0.298
  correlation($1 fills,    delta) = -0.388

     top-3 spend     n     delta   rank   legal
          $0-140    54   +0.0592    5.3     28%
        $140-160    76   +0.0142    7.6     39%
        $160-175    17   +0.0185    8.1     41%
        $175-999    53   -0.0271   10.3     57%
```

The tail is visible in the rosters and it is one shape. The ten best drafts spread $200
over five or six players in the forties; the ten worst buy three in the sixties and fill
with a row of minimum bids — `[65,60,57,13,1,1,1,1,1]` at rank 16, against
`[43,33,34,46,27,11,2,3,1]` at rank 1. **The seat's remaining failure mode is price
concentration, not passivity**, and that is the single sharpest lead S7 inherits.

⚠️ **PART OF THE DELTA IS BOUGHT WITH COVERAGE THE HARNESS DOES NOT CHARGE FOR.** The
engine fields a legal starting five in **41%** of drafts against its control's 68% — and
the rosters that CANNOT field one score **better** (+0.0231 against +0.0053 for the legal
ones, n=118 and 82). Phase 8 recorded legality as "66% in both arms, not currently a
differentiator"; at eleven categories and `contributors = 9` it is a differentiator, it
runs the wrong way, and §13.3's warning applies directly: positional legality is not
scored here and is mandatory in the real league. **A share of +0.0158 is therefore paid
for in a currency this harness does not collect.** Sizing that share is not something this
run can do, and it belongs at the top of phase 9's list.

**On question 1 as asked — the post-S3 board is better, with that caveat.** The 84-of-145
blank walk-aways do not starve the seat: it spends its budget, it prices the tier that
decides a draft, and it beats its own control. Phase 9's "$0 on 57% of lots" was a seat
that could not spend $200; this is a seat that spends $200 and sometimes spends it on three
players.

**Built result, question 2 (2026-09-19): β moved because of PF and FGMI specifically, not
because of eleven categories and not because of random partitions.**

`check_beta_drafts.py` rebuilds league state from the per-draft log — 50 drafts × 16 teams
= 800 team-scores, phase 8's sample size — and re-fits `resample ≈ β × parametric`. The
rebuild is gated rather than assumed: the reconstructed state reproduces the seat's logged
resample score to **0.00e+00**. Then the same 800 rosters are re-scored with two categories
dropped, which changes the scorer and nothing else.

| Rosters | Categories | β | parametric spread | resample spread |
|---|---|---:|---:|---:|
| harness drafts (phase 8) | nine, as the league was | 0.9030 | — | — |
| random partitions (S4's gate) | eleven | 1.0345 | — | — |
| **harness drafts, this run** | **eleven** | **1.1251** | 0.0649 | 0.0742 |
| **same rosters, re-scored** | **drop `pf`, `fgmi`** | **0.9142** | 0.1477 | 0.1357 |
| **same rosters, re-scored** | **drop `stl`, `blk`** | **1.0747** | 0.0651 | 0.0709 |

Three readings, and the third is the one that matters.

1. **Phase 8's 0.903 reproduces.** Drop the two categories phase 10 added and the same
   drafts give **0.9142** against phase 8's 0.9030 — a different pool, a different engine,
   a different lineup rule, and the statistic lands within 0.011. The number was never
   wrong; it was a nine-category number, exactly as §S4 suspected.
2. **It is not the count.** Dropping two *ordinary* categories instead leaves β at 1.0747.
   Nine categories is not what restores 0.90 — dropping **those** two is.
3. **Roster design moves β by +0.09, the two categories move it by −0.21.** Random
   partitions against harness drafts at eleven is 1.0345 → 1.1251, real but secondary.

**The mechanism, measured.** `poisson_binomial_tail` treats the categories as independent
trials. `pf` and `fgmi` are not independent of what is already there — over the same 800
teams, sign-corrected so higher is better in every column:

```
  pts - fgmi   -0.94        mean |corr| with the other ten:
  pts - tov    -0.83          fgmi   0.54
  ast - tov    -0.82          pf     0.45
  fg3m - fgmi  -0.79          the other nine   0.37
```

`fgmi` is a near-deterministic function of scoring, which is phase 10's own Finding 1
("FGMI is not a new category, it is a re-weighting of two old ones") arriving from the
team side. Adding two duplicate trials to a Poisson-binomial adds coin flips that are not
coin flips, and the sweep probability is pulled toward 0.5: the **parametric spread halves,
0.1477 → 0.0649**, while the resample scorer — which keeps the real dependence — only falls
**0.1357 → 0.0742**. β is the ratio of those two compressions, so it crosses 1.0.

**What this withdraws and what it installs.** Phase 8's "the engine overstates roster
separation by about 9%" is restored as a **nine-category** statement and **reversed at
eleven**: the engine now *understates* separation by roughly 13%, and the cause is
category dependence rather than any variance term. It also puts S4 in proportion — the
schedule-composition term moves β from 1.1240 to 1.1251, a thousandth, against an
independence error of 0.21. **S7's "category covariance by MVN + quasi-Monte Carlo" is no
longer a speculative item on a list; it is the largest measured calibration error in the
model, and this narrows it — the dependence that matters is concentrated in the two
derived categories, not spread over all 55 pairs.**

---

**Built result, question 3 (2026-09-20): the S4 term changes what the engine BUYS in
seven drafts out of eight, and changes the outcome in none of them.**

A second N=200 on the same 200 seeds with the term zeroed in the engine and in the
parametric scorer (`run_harness.py --no-schedule-term`, `sim/ablation.py`). The comparison
is paired twice over — within a trial by the control seat, across runs by the seed — and
its precondition is verified rather than assumed: **the control arm's resample score is
identical between the arms to +0.0000**, which it must be, because a term in the engine's
variance model cannot reach a draft the engine is not sitting in.

| | with the term | without it | difference |
|---|---:|---:|---:|
| resample, engine seat | 0.5176 | 0.5188 | **+0.0012, 95% CI [−0.0091, +0.0115]** |
| delta vs own control | +0.0158 | +0.0170 | straddles zero |
| mean rank | 7.7/16 | 7.5/16 | — |
| dead last | 5 of 200 | 8 of 200 | — |

**It is not that the term does nothing — it is that what it does has no measurable
consequence.** The two arms bought the **same nine players in 25 of 200 drafts**; in the
other 175 the engine drafted a different roster, and the outcome distribution is
indistinguishable anyway. (Equal total spend is 185 of 200 and means nothing here: the
seat spends $200 in every draft either way. Reading that as roster identity would be wrong
by an order of magnitude, and `compare_harness.py` now reports both.)

The parametric column moves +0.0003 and is **not** evidence of anything: zeroing the term
changes the parametric scorer itself, so that arm is measured with a different ruler. Only
the resample number is a comparison.

**THE TERM STAYS, and the reasoning is unchanged from S4 — now with the outcome evidence
that S4 could not get.** It is a correct variance that was genuinely missing, it cancels
exactly for identical shooters (2.8e-14), it improves scorer correlation every run, and
turning it off does not improve the win rate. §12's rule runs in both directions: nothing
moves on an interval that straddles zero, and that includes deleting something. What the
A/B does settle is **proportion** — the term is a second-order correction, worth about a
thousandth of β against the 0.21 that category dependence costs, and no part of the phase 9
gap is attributable to it.

**All three of S5's questions are now answered, and phase 9's inherited framing is spent.**
Budget passivity is gone, the regression it explained is gone with it, and the two things
that replace them are new: **price concentration** in the tail, and **positional legality
the harness does not charge for**. Neither was visible while the seat could not spend its
budget.

---

**S6 — The display batch ✅** (cheap, independent, do whenever). Three zeroes that render
identically and mean different things: `already_there` ("we already assumed you get him" —
9 rows, and the reason Giannis shows no punt chips), the displacement gate ("he does not
improve your lineup at any price" — 368 rows), and a cancelled blend ("the builds disagree
violently and the mean is meaningless" — OG Anunoby at −0.00004 against a cross-build sd
of 0.053). Add a `strategy_sensitivity` column, `sqrt(Σ_s w_s (Δ_s − Δ̄)²)`, and **do not
price it** — Finding 12 already measured what happens when strategy dispersion is turned
into a premium. Sortable board columns can ride along.

**Built result (2026-09-19).** `marginal_values` already computed both zero *causes* and
threw them away; it now returns `already_there` and `displaces`, `PuntEnsemble` carries the
underlying `MarginalResult`, and every board row gains `value_note` and
`strategy_sensitivity`. At pick 0, of 428 rows:

| note | rows | means |
|---|---:|---|
| `no_lineup_gain` | 313 | worse than the weakest body the budget already buys |
| `None` | 102 | an ordinary value |
| `already_there` | 9 | in your projected roster; buying him changes nothing |
| `builds_disagree` | 4 | the mean cancelled, the builds did not agree |

The four are Ryan Kalkbrenner (−0.000208 against a spread of 0.0217), Jalen Suggs
(+0.000337 / 0.0263), Cameron Johnson and Bobby Portis — rows that read as "nobody" and
actually mean "this pick decides your build". The board shows a **Spread** column with a
mark beside it (`=`, `·`, `!`) carrying the reason in its tooltip; `builds_disagree` is the
only one coloured, because it is the only one where the displayed number is misleading
rather than merely uninformative.

Note the displacement gate is **313 rows now, not the 368 of M6** — S1's frontier, S3's
lineup rule and the eviction fix have all moved it. Nothing prices off any of this: the
thresholds that decide a note live in `pricing/live.py` as presentation constants and
deliberately not in `constants.py`.

---

**S7 — The secondary list, in this order.** Acquisition-cost modelling separate from
intrinsic value (blocked: no historical auction data in the repo, and the harness's bots
derive willingness *from* `market_price`, so introducing a clearing-price model without
changing the bots grades the engine against its own assumption — and changing them makes
the room something we invented to match the model). Then contextual static value replacing
`sum(G)` (currently circular and, at 88% zeros, degenerate — revisit after S1/S3). Then
category covariance by MVN + quasi-Monte Carlo at 11 dimensions. Then bootstrap
`P(strategy optimal)` in place of the annealed temperature, which calibrates the softmax
rather than replacing it, since the Gumbel/LSE argument in Finding 12 says softmax is the
right functional form.

### Invariants: which survive, which change

**Must survive, and are the checkpoints for the whole remodel:**

- fit delta is **exactly** 0 for every candidate at pick 0, under any strategy weights;
- the inflation ticker reads exactly 0% pre-draft, and a room paying par leaves it there;
- `mean(percentage impact)` over the reference pool is exactly 0;
- `P(A beats B) + P(B beats A) == 1` to 1e-12 over all 240 ordered pairs;
- settings are read at call time;
- λ is pooled over a board, never one player.

**Change or retire:**

- *"a candidate who cannot crack the top 7 has marginal exactly 0"* — restated at
  `roster_spots` under S3, and the display stops treating it as a valuation (S6);
- *the isotonic/PAVA tests* — retire with S1; monotonicity becomes structural;
- *the `+$1` bargain-artifact test* — changes meaning under S2, since the artifact it pins
  is produced by the ceiling being removed;
- *κ = 14/13* — becomes 18/17 if S3 sets `contributors = 9`.

**Tests that will need editing** (from a grep, so a fresh session can scope the work):
`test_marginal.py`, `test_matchups.py`, `test_draft.py`, `test_sim.py`, `test_settings.py`
for the lineup rule; `test_bids.py`, `test_pricing.py`, `test_marginal.py`, `test_sim.py`
for the ceiling. 352 tests pass today; that is the baseline to hold.

### What stays frozen, again

`GRID_POINTS`, `PUNT_TEMPERATURE_HIGH/LOW`, `TOP_TEAM_WEIGHT_BETA`,
`END_STATE_AFFORDABILITY_TOLERANCE`, `OPPONENT_FIT_MARGIN`, `STRATEGY_FIT_THRESHOLD`,
`MIN_PICKS_FOR_INFERENCE`, `FIT_DELTA_STAR_PERCENTILE`. Every sweep of these produced CIs
straddling zero, phase 8's SEM is ~0.009, and none of them appears anywhere in the
corrected causal chain. The reviewer and this repo agree on this and it has now survived
a second attempt to find a knob worth turning.

---

# Phase 13 — Back to nine categories

**The league reverted on 2026-09-22.** PF and FGMI were scored for four days
(2026-09-18 to 2026-09-22) and are gone. Nine categories, `>=5` to win.

Phase 10 shipped with a warning that every phase 8/9 number was a nine-category number
measured against an eleven-category engine. This phase is that warning's mirror image,
and the discipline it asks for is the same: **a number carries the category count it was
measured at, and does not survive a rule change without being re-measured.**

## What this cost, and what it did not

**It cost one settings edit and two hardcodings.** `categories` is a league setting read
at call time, so `categories_to_win` (`n // 2 + 1`), the G-score column selection, the
resample scorer's category mapping, the strength bars and every downstream valuation
followed with no code change at all. That is the settings rule paying for itself — the
same rule that made `MATCHUP_CATEGORIES_TO_WIN = 5` a derived property in phase 10. A
hardcoded 5 would have been silently right, then silently wrong, then silently right
again.

Two places had quietly hardcoded eleven and needed fixing. **Both were the same bug in
different layers**: a list of categories kept somewhere other than the settings.

1. **`Board.jsx` carried its own column list.** This is the bug that, going the other
   way, shipped a 973px table inside an 882px pane and pushed `$` / walk-away / fit off
   the right edge — every stat visible, every number correct, and the screen useless.
   Coming back it would have left two dead columns reading `0.0`. The board now renders
   `league.categories` from the snapshot, which carries label, kind and direction per
   entry, so the header, the comparator and the cells are built from one list.
2. **The punt menu was a fixed tuple.** A build conceding a category the league does not
   score is not a weak build — it contests everything, which *is* Balanced. Left in the
   menu it is a **duplicate of Balanced that splits the viability softmax with it**, so
   Balanced's blend weight is halved by a copy of itself and every price moves.
   `active_menu()` now filters at call time.

## The board is nearly a different board

Measured on the same pool, changing only the settings file:

| | eleven | nine |
|---|---:|---:|
| most expensive player | $139.9 | **$107.6** |
| top ten, share of the $3,200 room | 24.2% | **20.7%** |
| replacement rank | 46 | 47 |
| cleared replacement | 145 | 145 |
| $ per unit VOR | 22.08 | 13.62 |

**Rank correlation across the top 60 is 0.205**, and **94 of 163** rosterable players
move more than twenty places. This is not a re-weighting, it is a different sort order.

The direction is exactly Finding 1 running backwards. FGMI is ~99% collinear with PTS and
FG%, so scoring it was closer to *deleting points* than to adding a category — the
effective weight on PTS fell to 0.07 and FG% rose to 1.56. Removing it hands that weight
back:

| gains | | | losses | | |
|---|---:|---:|---|---:|---:|
| Jaren Jackson Jr. | $1 → $30 | 331 → 32 | Robert Williams III | $31 → $3.50 | 35 → 130 |
| Cade Cunningham | $21 → $44 | 56 → 13 | Walker Kessler | $50 → $27 | 11 → 43 |
| Devin Booker | $2.50 → $25 | 132 → 49 | Jarrett Allen | $37 → $15 | 26 → 80 |
| Alperen Sengün | $1 → $24 | 333 → 54 | Luke Kornet | $18 → $1 | 65 → 341 |
| Jalen Brunson | $8.70 → $29 | 94 → 34 | Tyrese Haliburton | $73 → $48 | 4 → 10 |

One sentence for the table: **the eleven-category board loved efficient low-volume
rim-runners and taxed high-usage stars, and the nine-category board does the opposite.**
Jaren Jackson Jr. is the cleanest case in the pool — a high-foul, high-miss volume scorer
who was literally unrosterable at eleven and is a top-35 player at nine.

## Calibration returns to the phase 8 regime, and it is already measured

S5 asked why β was 1.13 when phase 8 measured 0.903, and answered it by re-scoring **the
same 800 rosters** with two categories dropped. That experiment is exactly this revert,
run ahead of time:

| rosters | categories | β |
|---|---|---:|
| harness drafts (phase 8) | nine, as the league was | 0.9030 |
| harness drafts, S5 | eleven | 1.1251 |
| **same rosters, re-scored** | **drop `pf`, `fgmi`** | **0.9142** |
| same rosters, re-scored | drop `stl`, `blk` | 1.0747 |

**No new run is needed to know where β lands: 0.914.** The engine over-states roster
separation by ~9% again, as it did at nine categories before, and the count was never the
cause — dropping two *ordinary* categories leaves β at 1.075.

**This demotes S7's largest item.** "Category covariance by MVN + quasi-Monte Carlo" was
promoted to "the largest measured calibration error in the model" because `pts`/`fgmi`
correlate at −0.94 and the Poisson-binomial DP treats categories as independent trials.
Those two columns are gone, and phase 10's Finding 2 measured the rest directly: the DP's
mean absolute independence error is **0.031 at nine** against 0.015 at eleven. So the
error is *larger* at nine in the DP, and *smaller* in the β sense — those are two
different statistics and it is worth not confusing them. Either way it is back to being
an ordinary item on a list rather than the headline.

**The league also gets less random, which helps.** Finding 4 measured win-probability
spread sd at 0.221 (nine) against 0.155 (eleven) — eleven categories made every edge ~30%
smaller. Reverting gives the spread back, so phase 9's deficit is a *smaller* share of the
achievable spread than it was. The open problem got easier.

## Punting is weaker again, and the menu was re-measured rather than remembered

`backend/scripts/check_punt_menu.py` is new and is the instrument behind the menu. One
punt seat snake-drafts against fifteen balanced seats, rosters disjoint, position maximums
enforced, scored by the resample scorer on real joint weekly outcomes, differenced inside
its own league and averaged over draft positions. 8 rotations × 3,000 weeks:

```
  build             vs balanced field       sd   on menu
  Punt REB                  +0.1249   0.0295   -
  Punt FT%                  +0.1140   0.0299   yes
  Punt 3PM                  +0.0851   0.0490   yes
  Punt FT%+TO               +0.0832   0.0237   yes
  Punt TO                   +0.0518   0.0508   yes
  Punt PTS                  +0.0388   0.0299   yes
  Punt FG%+AST              +0.0287   0.0249   yes
  Punt BLK                  +0.0248   0.0521   -
  Punt AST                  +0.0215   0.0303   yes
  Punt FG%                  +0.0205   0.0340   yes
  Punt STL                  +0.0031   0.0863   -
```

Four readings, and the fourth is the one that changed a decision.

1. **Every shipping build is positive.** No menu entry is actively harmful at nine.
2. **`Punt PTS` is restored, and on evidence rather than by reverting.** It clears its own
   sd (+0.0388 against 0.0299). Phase 10 retired it because FGMI cancelled ~93% of the
   points signal, so conceding PTS surrendered a category for almost nothing. Without
   FGMI that reasoning is simply void. The retirement is encoded as
   `Strategy(..., incoherent_with=("fgmi",))` rather than as a menu edit, so a future
   category change cannot silently reinstate a build the evidence retired — or silently
   keep it retired for a reason that no longer applies.
3. **`Punt REB` tops the table for the third time** — at nine before phase 10, at eleven,
   and now at nine again under a different instrument. Three replications across two
   category counts is what makes it a property of *this pool's rebounding depth* rather
   than a finding about any rule. It stays off the menu; a slot for it would dress up a
   pool artefact as a strategy.
4. **`Punt AST`, `Punt FG%` and `Punt TO` do not clear their own sd** and are kept anyway.
   §12's rule runs in both directions: nothing moves on an interval straddling zero, and
   that includes deleting something. They name real archetypes and cost nothing to carry.

⚠️ **The magnitude class here is NOT comparable to phase 10's +0.010.** That was a
different construction. This one measures against a *homogeneous* balanced field — fifteen
seats drafting the identical value order — which flatters punting, because a differently
shaped roster sweeps its contested categories against fifteen near-identical opponents. A
first cut of the script was worse still: seating every build at once, it read Balanced
**last** and a single punt at +0.145, which answers "which build wins a room full of
punters" and not the question the menu asks. **Read the ordering and the sd, not the
level.**

## RE-MEASURED: N=200 paired, at nine categories

Run on 2026-09-22, `--n 200 --jobs 8 --label nine_cat`, 80.6 minutes. Every phase 12
number was an eleven-category number; these replace them.

| | eleven (S5) | **nine** |
|---|---:|---:|
| resample delta | +0.0158 | **+0.1461** |
| 95% CI | [+0.0015, +0.0301] | **[+0.1301, +0.1621]** |
| SEM | 0.0072 | 0.0081 |
| beat own control | 56% | **92%** |
| mean rank | 7.7/16 | **2.1/16** |
| dead last | 5 of 200 | **0 of 200** |
| spend | $200 (min $193) | $195 (min $152) |
| legal starting five | 41% (control 68%) | **89%** (control 96%) |

**The seat went from marginally better than a price-taking bot to decisively better.**
Parametric agrees in sign and magnitude (+0.1649 [+0.1472, +0.1826]).

**Achievable spread does not explain it.** Finding 4 measured win-probability spread at
sd 0.221 over nine categories against 0.155 over eleven, so edges are ~43% wider here.
Normalising anyway: 0.0158/0.155 = 0.10 at eleven against 0.1461/0.221 = **0.66** at
nine. Still a factor of 6.5. The likeliest reading is that S1–S4 — the continuation
frontier, the valuation/clearing split, the lineup rule — were designed and validated in
the league where punting is weak and every edge is compressed, and they convert far
better in the league the engine is actually playing.

**The legality confound is largely gone, which makes this delta cleaner as well as
bigger.** S5's warning was that a share of +0.0158 was bought with coverage the harness
does not charge for: the engine fielded a legal five in 41% of drafts and the illegal
rosters scored *better* (+0.0231 against +0.0053). At nine it is 89% against the control's
96%, and the residual gap is +0.1560 (n=22) against +0.1448 (n=178) — illegal is 1.08x
better over 11% of drafts, where it was 4.4x better over 59% of them. The uncharged
currency has gone from a majority of the result to a rounding error on it.

**Two of S5's findings did NOT survive the category change, and this is the point of
re-measuring rather than carrying numbers forward:**

1. **Price concentration is dead as a diagnosis.** S5's sharpest lead was
   `corr(top-3 spend, delta) = -0.298` — the seat's remaining failure mode was buying
   three players in the sixties and filling with minimum bids. At nine it is **+0.065**,
   which is nothing. The tail it described does not exist here.
2. **Budget passivity is faintly back.** `corr(spend, delta)` was −0.088 at eleven with
   the seat spending $200 in effectively every draft; it is now **+0.210** on $195 mean
   with a $152 minimum. The 19 drafts that spent $150–180 return +0.0942 at rank 4.1
   against +0.1515 at rank 1.9 for the rest. This is phase 8/9's diagnosis reappearing in
   miniature — not the same failure, but the same direction, and the one lead phase 14
   inherits. `corr($1 fills, delta) = -0.260` says the same thing from the other end.

WTP collapse also rose — 33.9% of crossings at $0 against 23.9% at eleven, 35.1% of bids
submitted at $0 — but it is not costing what phase 9 measured, because the seat still
spends $195 and still finishes 2.1/16.

**What the room pays, which is where the edge comes from.** Clearing price over market
price runs median 1.41 on the first ten lots, 1.37 on lots 10–30, 1.27 on 30–70 and
**0.84** on lots 70–144. The simulated room overpays for stars and underpays for the
middle, and the engine's bid/market sits at a median of 0.33. Any future "the engine will
not buy stars" finding has to be read against that 1.41, not against the board.

**Builds.** Balanced led in 160 of 200 drafts (+0.1344); Punt FT% in 21 (+0.2034) and
Punt 3PM in 18 (+0.1918). The engine commits to a punt rarely and does better when it
does — which is consistent with `check_punt_menu.py` and worth a look, but n=21 and n=18
against a self-selected subset is not yet a finding.

**A read that did not survive its own check, recorded because it was nearly written up.**
Giannis appears in three of the ten worst drafts, which invited the obvious story — the
README's documented wart is that a linear aggregate charges his FT% in full and the board
under-rates him. The correlation says the opposite: he is owned in **76 of 200** drafts at
**+0.1741 against +0.1289** without him. He shows up in the worst drafts because he shows
up in 38% of all drafts. The only mild negative among frequently-owned players is Kel'el
Ware (−0.0376, n=46), an eleven-category darling whose price fell $51 → $32.

### The summary now records the league it was measured in

`as_dict` writes a `league` block — categories, threshold, teams, budget, roster spots,
contributors. Until now this repo's rule that *a number carries the category count it was
measured at* lived only in prose, through two rule changes.

The concrete failure it closes: both runs use seeds 0–199, so `compare_harness.py` will
difference them seed by seed and print `B minus A = +0.1298, 95% CI [+0.1175, +0.1421],
significant`. That number conflates how much better the engine got with how much more
there is to win, and it is not what the script was built for.

**Its own safety check does not catch this, which is the part worth knowing.** The check
is "the control seat must difference to ~0", and across the category change it reads
**−0.0005** and looks like a pass. It is vacuous: the control is a price-taking bot in a
room of price-taking bots, so the field is symmetric and its win rate is pinned near 0.50
under *any* category set. A statistic that is 0.50 by construction in both arms cannot
detect that the ruler moved. `compare_harness.py` therefore refuses on a category
mismatch, with `--across-leagues` to force it; runs predating the `league` block report as
unverifiable rather than being assumed compatible. The two runs above predate it, and
their configurations are recorded here instead.

## What was kept rather than deleted

`projections/pf.py`, `backend/data/pf_rates.json`, `build_pf_rates.py`,
`DISPERSION["pf"]` and `DISPERSION["fgmi"]`, the `pf` column in `sim/gamelogs.py`, and the
eleven-category entries in the punt menu. All inert, all kept.

Three reasons, in order of weight. The fit behind them is real and **FITTED** — the repo's
own rule is that a fitted constant is refit from data or left alone, and deleting one to
tidy a dict is how a rebuild acquires a GUESS. Rebuilding `pf_rates.json` needs two
seasons of gitignored logs plus a network call. And **the league has now changed its
category set twice in five days**, so the cost of being wrong about "it will never come
back" is a week of work.

The one thing that did change: a missing `pf_rates.json` is now **fatal only if `pf` is
actually scored**. Refusing to boot on draft night over an optional table for an unscored
category is the exact failure the "accelerator, never a dependency" rule exists to
prevent. Keeping `pf` in `gamelogs.py`'s column set is deliberate for the same reason —
the on-disk log cache validates its stored column *names*, so leaving it there keeps one
cache valid under both configurations instead of forcing a refetch on every flip.

## Invariants

Unchanged and re-checked: fit delta exactly 0 at pick 0; the inflation ticker exactly 0%
pre-draft; `mean(percentage impact)` exactly 0; `P(A beats B) + P(B beats A) == 1` to
1e-12 over all 240 pairs; settings read at call time; λ pooled over a board.

`contributors = 9` and `κ = 18/17` are **unchanged and unrelated**. They come from S3's
measurement of the daily lineup cap against the real 2026-27 slate, which is a fact about
roster spots and game days and has nothing to do with how many categories are scored.

New, and pinned by tests:

- the default category set is the **nine the league scores**, not `ALL_CATEGORIES` — that
  tuple is the validation universe and using it as the default is what would make a fresh
  install price an eleven-category league;
- re-adding `pf` and `fgmi` is **one settings edit**: the threshold moves 5 → 6, `Punt PF`
  appears and `Punt PTS` withdraws, with no restart;
- **no two builds in the active menu concede the same set** — the generalised form of the
  duplicate-Balanced bug.

---

# Phase 14 — The live layer stops treating a week as nine coin flips ✅ (2026-10-07)

**Why.** Leaguemates' models put this league's best team at ~62% against the field; this
one said 70.2%, put the worst team in the 30s, and swung trade deltas far harder. The top
three agreed. An audit (2026-10-06) found the gap was not one bug but three variance
sources the live layer could not see, all overstating confidence in the same direction,
and every in-repo check was blind to them because every scorer — the resample one
included — rescales to the projections and shares the independence assumption's inputs.

## What was measured before anything changed

On the live 20×7, nine-category league, against real 2025-26 player-weeks:

| check | result | reading |
|---|---|---|
| per-category win probability, model vs real weeks | slopes 0.95–1.04 | the per-category layer was **fine** |
| matchup (≥5 of 9), model vs real JOINT weeks | slope **0.77** | the DP's independence overstated every edge by ~⅓ |
| same, with the DP fed the real marginals | slope 0.79 | the error is the independence, not the marginals |
| per-game rate, regressed carry-forward → next season | rel. error ~20%, GP r = **0.20** | projections were treated as exact |
| missed games in spells ≥ 4 games | **70%** | absences are clustered, and long ones get a pickup |

`gp/82` with no replacement also moved rankings more than anything else: rank correlation
0.72 against a per-game ranking, with teams moving up to ten places.

## What changed

**One object replaces the per-category variances**: each player's weekly box score — the 12
raw stats in `variance.RAW_STATS` — as a mean vector and a 12×12 covariance. Players are
independent, so a team's covariance is the sum of its players' matrices exactly as its mean
is the sum of their means; the subtract-and-add swap and every vectorised candidate batch
survive. Categories are derived from team totals at the end by the delta method
(`winprob.category_moments`), which reproduces phase 12's S4 schedule-composition term as
a special case rather than as three bolted-on accumulators.

A player's week (`variance.weekly_covariance`):

```
active week   E = E[G] r        Cov = E[G] S  +  Var[G] r rᵀ  +  E[G²] Ω
mixture       pi = (1 − a) · s                     long absence → the wire plays the slot
              mean = (1 − pi) m_p + pi m_r
              cov  = (1 − pi) C_p + pi C_r + pi (1 − pi)(m_p − m_r)(m_p − m_r)ᵀ
```

`S` is the fitted per-game covariance (weekly-conditional), `Var[G] r rᵀ` is the schedule
term the old layer had but kept only on the diagonal, `Ω` is projection error. GP
uncertainty needs no term of its own: a Bernoulli whose probability is uncertain is a
Bernoulli at its mean, for one week.

**The matchup** (`winprob.matchup_grid`): the nine category differences are jointly Normal;
their correlation is approximated by ONE shared factor (one-step principal-axis factoring),
and given the factor the categories are independent, so the existing DP runs conditionally
at each Gauss–Hermite node and the results are averaged. Marginals stay exactly Φ(z);
`P(A beats B) + P(B beats A) = 1` stays exact; identity correlation reproduces the old DP to
1e-16.

## Fitted constants (`backend/data/covariance_fit.json`, `build_covariance_fit.py`)

| quantity | value | check it passed |
|---|---|---|
| weekly dispersion | PTS 4.10, REB 1.80, AST 1.62 … (5–25% above `DISPERSION`) | same estimator run per GAME reproduces `DISPERSION` to 0.0003 |
| makes-luck dispersion | FG 0.93, FT 1.05 | binomial, as theory says |
| stat correlation | e.g. shooting luck × PTS 0.54 | replicated on 2024-25 within 0.04 everywhere |
| replaceable share | 0.588 | 0.599 / 0.577 in the two seasons; at a 2-game reaction lag (GUESS) |
| carry-forward error | per-game sd PTS 3.5, REB 0.84, AST 0.97 | absolute error flat across minutes tiers; relative error halves for stars |
| projection skill | 0.678 | efficient-forecaster identity: Var(T−CF) = Var(H err) + Var(H−CF) |

The pooled correlation came out with one eigenvalue at −0.002 — not noise: PTS is an exact
linear combination of the shooting stats, so the coordinates are collinear and pairwise
pooling need not give a valid matrix. It is projected to the nearest valid one (largest
change 0.002), which a test caught before it shipped.

## Alternatives measured and rejected

- **Plain PCA loadings** — equal accuracy on real rosters, wrong limit: near-identity R hands
  one category the whole factor and the quadrature integrates a step function.
- **SMC starting communalities** — the textbook choice; no more accurate against an exact
  multivariate-Normal answer (mean error 0.0036 vs 0.0039 for max-|r|) and needs a matrix
  inverse per pair, which was a quarter of the runtime.
- **Two factors** — worst-case error 0.0097 vs 0.0139, at 7× the cost.
- **Relative projection error** — fit is clean but heteroscedastic by minutes tier; would
  overstate star uncertainty by ~2×.
- **Re-fitting the G-score layer** — it is a ranking prior for a finished draft; re-fitting
  re-prices that board for no win-probability gain. `weekly_stats` is deliberately unchanged
  and `variance.py` says why the two layers may now diverge (fit delta is Model B vs Model B).

## Results

`check_calibration.py`, like for like (projection error and absences off, since the
resample has neither):

| scorer | slope vs real joint weeks | mean \|err\| | worst |
|---|---|---|---|
| independent DP (phase 13) | 0.801 | 0.0254 | 0.075 |
| **phase 14** | **1.027** | **0.0088** | **0.034** |

The live league, same state, old code vs new: spread (sd of vs-field) **0.080 → 0.049**;
top three 66.9 / 62.4 / 60.6 → 62.7 / 57.9 / 56.7 (same three, same order); bottom
37.5 → ~43. Rank moves come mostly from availability: the kim clan 5 → 10, mippers 9 → 6,
arib 6 → 4. Mean |Δ vs field| over eight realistic one-for-ones: **0.59×** the old.

Punt normalisation now depends on WHICH category is conceded: at pick 0 Punt PTS 0.988,
REB 1.005, 3PM 1.026, FT% 1.088, TO 1.229, where independence made every single punt
1.125. PTS is the most redundant with the shared factor; TO moves against it.

## What it cost

The matchup does ~12 conditional DPs plus a normal CDF per node instead of one DP. After
a count-first capped DP (5× on its own), power iteration in place of `eigh`, node pruning
and a shared prefix/suffix DP across punt masks (exact, pinned by a test), the draft-time
pricing paths run **~3.5–4× slower**: full suite 18 → ~65 minutes, the WTP-heavy
`test_trades` fixture 40 → 150 s. A locked-draft snapshot — the in-season path — is ~3 s.
If next season's draft night needs it faster, the lever is the WTP frontier's number of
objective calls, not the matchup.

## Open, and stated rather than hidden

- **Projection skill is the optimistic end.** Efficiency credits any noise in Hashtag's
  departures from carry-forward as skill.
- **One-factor approximation error**: mean 0.0035, worst ~0.016 against exact MVN.
- **Mid-draft trade analysis.** Fourteen empty bystanders are identical imputed rosters,
  and the analyzer re-fits them after a trade. Giving Jokic away for nothing on the trades
  fixture: −0.182 with the league held still, **+0.008** in the payload, because the clones'
  best response to the new superteam moved (+0.03 in phase 13, +0.19 now). The sign test now
  asserts the held-still effect and the top-weighted column. Whether empty bystanders
  should re-plan at all is a product decision, not a modelling one; post-draft it does not
  arise (nobody has an open slot unless on IR).
- **Not modelled**: players on the same NBA team share a schedule; the replacement tier is
  static (ranks 141–160 by baseline value); the 2-game IR reaction lag is a GUESS.
- **Retired**: `check_pct_variance.py` and the harness's `--no-schedule-term` ablation —
  the columns they zeroed no longer exist, and zeroing their old positions would have
  silently corrupted the covariance. Every harness number in phases 8–13 was measured
  under the old engine.
