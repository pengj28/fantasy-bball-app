# Rebuild Brief — Fantasy Basketball Auction Valuation Engine

**Read this as a specification to re-derive, not a codebase to transcribe.** You are being
asked to rethink and rebuild the modelling layer of a live auction-draft helper. Everything
below is either (a) a hard constraint of the league, (b) a modelling decision that was reached
by research and is explained with its justification, (c) a constant with stated provenance
(fitted from data vs. guessed), or (d) a landmine that was hit in practice and cost real
debugging time. You may replace any decision in category (b) if you can argue the replacement
is better against the stated objective — but you must not silently discard (a), and you must
not re-introduce (d).

There is an unresolved problem at the end (§12). Fixing it is the point of the rebuild.

---

## 1. What the system is

A **single-user, local, single-draft** tool used live during an 11-category head-to-head auction
draft. The human runs the real auction on the ESPN app; this tool sits beside it. After every
player in the room is bought, the operator types the (player, team, price) into this tool, and
the tool re-prices **every remaining player** with:

- a **market price** (what the room should pay),
- a **max bid** (the operator's personal walk-away price),
- a **⭐ star** flag (this player fits *your* build better than their raw rank suggests),
- a **green bargain** highlight (you can likely get them well under what they're worth to you),
- live **punt-strategy standings** (which build your roster is drifting toward).

Out of scope, permanently: multi-user, multiple leagues, in-season management, schedule-aware
daily lineup optimization, nomination strategy advice, and injury/bench-rotation modelling.

---

## 2. Fixed league configuration (hard constraints — do not redesign)

| Setting | Value |
|---|---|
| Format | H2H **Each Category**; weekly matchup vs one opponent; **win = take ≥5 of 9 categories** |
| Categories (9) | FG%, FT%, 3PM, PTS, REB, AST, STL, BLK, TO (**TO: lower is better**) |
| Teams | 20 |
| Budget | $200/team ($4,000 total), minimum bid $1 |
| Roster | **7 spots, all active every day, all contribute.** No bench, so there is no lineup decision to model. 2 IR slots exist and are NOT modelled |
| Lineups | Daily |
| Position rules | ≥1 of each main position (PG, SG, SF, PF, C); **max 3 C**. Five minimums against seven spots leaves **two** flex slots |

Make teams/budget/roster-spots runtime-mutable settings (read at call time, never copied at
import time), but ship these as defaults.

> **AMENDMENT, 2026-09-25 — the league is 20 x 7, and the table above now says so.**
> This spec was written for 16 teams x 9 spots. Both numbers have moved since, in two
> separate edits, and the table is restored to the live league rather than left as an
> archaeology exercise — the same treatment the category amendment below gets.
>
> **Roster: 9 → 7.** The two bench slots and the 7-active/day cap are both gone; seven
> spots open daily and seven players fill them, so `contributors = roster_spots = 7` is
> exact rather than measured. The old 9-spot rule made the daily cap a real modelling
> question and it was measured rather than guessed: the true cost of the cap was 0.20% of
> roster VOR, about 22x less than the naive "the bottom two sit all week" reading. See
> MODEL_BRIEF §5 and §19.4. Any `9-man roster` or `full 9-man` phrasing later in this
> document is describing the old shape.
>
> **Teams: 16 → 20, on 2026-09-24.** One settings edit and nothing else. Sweeping `teams`
> from 6 to 30 found the board structurally invariant with replacement landing on
> `teams x roster_spots` at every count (MODEL_BRIEF §20.15), which is why this is a
> configuration change rather than a modelling one.
>
> **Two derived numbers a re-implementer will want to check against.** At 20 x 7 on the
> current pool: `κ = 2N/(2N-1) = 14/13 ≈ 1.0769`, replacement searches to rank 46 with 142
> players clearing against a target of 140, spendable budget $3,860 of $4,000 at $17.82 per
> unit of VOR, and the feasibility cap at pick 0 is $194. **Every one of those is derived
> from settings at call time** — none is a constant, and a rebuild that hardcodes any of
> them has reintroduced landmine 8. The `$3,200 total` and `κ = 18/17` figures that used to
> appear in this spec were exactly that mistake surviving a rule change.
>
> The `11-category` framing in §1 and the `P(≥6)` threshold in the blocks below are a
> SEPARATE stale shape; see the category amendment immediately following.

> **AMENDMENT, 2026-09-22 — REVERTED. The league is back to nine categories.** PF and
> FGMI were scored for four days and are gone; the threshold is `≥5 of 9` again and the
> table above is restored to what this spec was originally written for. The amendment
> below is kept in full rather than deleted, because it is the record of what an
> eleven-category league does to this model and the league has now changed its mind twice.
>
> **The revert cost one settings edit.** `categories` is a league setting read at call
> time and `categories_to_win` is derived as `n // 2 + 1`, so nothing in this spec needed
> re-patching in either direction. Read every `P(≥6)` and `of 11` in the amendment blocks
> below as describing the eleven-category configuration specifically, not the live one.
> The modelling consequences of the revert are in [`docs/PLAN.md`](docs/PLAN.md) Phase 13;
> the headline is that the two boards rank players differently enough that the top-60 rank
> correlation between them is **0.205**.

> **AMENDMENT, 2026-09-18 — the league added two categories.** This spec was written for
> the 9-category configuration above; the league now also scores **PF** (personal fouls
> committed) and **FGMI** (field goals missed, `FGA − FGM`), both **lower is better**, and
> the threshold moves to **≥6 of 11**. Eleven is still odd, so a drawn matchup remains
> impossible and every complementarity invariant in this spec survives unchanged.
>
> This is a change to a category-(a) hard constraint, so it is recorded here at the source
> rather than patched downstream. Every `P(≥5)` in the sections below now reads `P(≥6)`,
> and every `9` that counts *categories* now reads `11`; the `9`s that count **roster
> spots** are unrelated and were left alone. What the amendment does **not** do is re-derive the
> modelling consequences, which are large and measured: see
> [`docs/PLAN.md`](docs/PLAN.md) Phase 10. The headline is that FGMI is ~99% collinear
> with PTS and FG%, so adding it is close to *deleting points as a category* rather than
> adding one.

**Consequences that drive the whole model:**

- 16 × 9 = **144 rostered players** → replacement level is very low; the projection pool must go
  ~200+ deep and every rostered player has real value.
- Daily lineups → **durability matters**; use a season-rate approximation (per-game rate ×
  expected games), no NBA schedule modelling.
- Position constraints → replacement level must be computed **per position** (VOR-style).

**Objective function:** maximize weekly matchup wins, **weighted toward beating the top teams**
— not average-opponent win rate, which you can inflate by farming weak teams.

---

## 3. Data source contract — the Hashtag Basketball HTML file

The stats source is a **saved copy of a web page**, at `backend/data/hashtag_projections_2026_27.html`.
Not an API call. This is deliberate and is not a limitation to "fix":

- The full table is behind a $2.50/mo Patreon tier.
- The page is an **ASP.NET WebForms GridView** whose filters are `__VIEWSTATE` post-backs, not
  query params. Scraping it means storing a session cookie and replaying post-backs — brittle,
  and pointless for a table refreshed by hand a handful of times before draft day.
- A saved file is a deterministic local artifact and no credential ends up in the repo.

### 3.1 Required page filter settings (document these for the human)

Open <https://hashtagbasketball.com/fantasy-basketball-projections> logged in, then set:
**Show → All**, **Min GP → 0**, **Position → All**, **Team → All**, **Data From → 2026-27 Rest
of Season Projections**, **Based On → Averages**, **Pos & ADP → ESPN** (the real auction runs on
ESPN, so ESPN eligibility is the one that binds, and it genuinely differs from the default
provider). Leave every category in the Categories panel **on**. Save as HTML-only.

### 3.2 Parsing rules

- The table is `<table id="ContentPlaceHolder1_GridView1">`. Use a stdlib HTML parser; this is
  one known table, not general-purpose soup — do not add a scraping dependency for it.
- **Key columns by header text, never by index.** The site's category checkboxes add and remove
  columns; a fixed index silently reads the wrong stat the moment a box is ticked. Required
  headers: `PLAYER`, `POS`, `GP`, `FG%`, `FT%`, `3PM`, `PTS`, `TREB`, `AST`, `STL`, `BLK`, `TO`.
  A missing header must raise with a message naming the missing column.
- The PLAYER cell contains **two anchors** (full name + a mobile abbreviation) plus tooltip
  markup; flattening the cell yields `"Nikola JokicN.Jokic"`. Capture anchor text separately and
  take the **first anchor**.
- The GridView **repeats its header every 12 rows as ordinary bold `<td>`s**, not `<th>`s. Skip
  rows whose cell texts equal the header labels (and skip any `<th>` repeat too).
- **Makes/attempts are mandatory.** Hashtag prints `0.573(10.5/18.3)` in the FG%/FT% columns —
  parse `(makes/attempts)` with a regex and **raise** if absent. A percentage-only source is
  disqualified from this system entirely (see §4.4).
- **POS separator differs by provider**: the default view writes `PF/C`, the ESPN view writes
  `PG,SG`, and ESPN carries three-position combos (`SG,SF,PF`). Accept `[,/]` and uppercase.

> **AMENDMENT — the source has no PF column, and this is the only hard blocker in the
> rule change.** The saved page's headers are, in order: `R#, PLAYER, ADP, POS, TEAM, GP,
> MPG, FGM, FG%, FTM, FT%, 3PM, 3P%, PTS, DREB, OREB, TREB, AST, STL, BLK, TO, DD, A/TO,
> TOTAL`. **Fouls are not projected by Hashtag at all**, at any filter setting.
>
> FGMI is free — `FGA − FGM`, and FGA is already parsed out of the FG% cell's parenthetical,
> so no new column is needed. PF has to be **modelled**, and the measurement says how.
> Predicting each player's next-season PF/game from the prior season (n = 305 with ≥30 games
> and >300 minutes in both):
>
> | Model | RMSE | r |
> |---|---|---|
> | **PF/min × projected MPG** | **0.335** | **0.859** |
> | carry-forward PF/g, shrunk ×0.676 | 0.447 | 0.670 |
> | carry-forward PF/g, raw | 0.490 | 0.670 |
> | league mean (no player info) | 0.598 | — |
>
> **Fouls are a per-minute trait, not a per-game one.** PF/min carries year to year at
> r = 0.786 while PF/game carries at only 0.670 — the per-game number moves mostly because
> *minutes* moved. So the model is `PF/g = shrunk(PF per minute) × projected MPG`, with the
> fitted per-minute shrinkage slope **0.747**.
>
> **The projected-MPG input is already on the page and currently thrown away** — the `MPG`
> column above parses cleanly for 430 of 463 rows (the 33 rejects are the GridView's repeated
> header rows). Parsing it is the whole ask.
>
> Two things make this acceptable rather than a compromise: (i) at r = 0.859 the modelled PF
> is **more predictable than turnovers are** — TOV's own year-over-year carry is r = 0.810,
> and TOV has a real projection source; and (ii) PF has the second-lowest discrimination of
> the eleven categories (§4.5), so it is the category least sensitive to projection error in
> the first place.
>
> **Coverage is 383 of 428 pool players (89%).** The 45 misses are exactly two groups and
> both are expected: genuine rookies and players who missed all of 2025-26. The fallback is
> a **positional PF/36 prior**, measured as PG 2.73, SG 2.80, SF 2.84, PF 3.08, C 3.61
> (league mean 3.09, sd 0.87). Position explains only ~15% of PF/36 variance, so this is
> honestly a fallback and not a model — it beats the league mean, and it must be **visibly
> flagged in the UI**.
>
> By board rank the gap is 1 in the top 30, 3 in the top 60, 6 in the top 100 and **8 inside
> the 144-player rostered tier**: Haliburton #11, Irving #37, Kessler #43, Lillard #69,
> Boozer #82, VanVleet #98, Wilson #122, Jefferson #134. Kessler is the expensive case — a
> $27 centre, and centres are the position fouls actually move — so his PF wants a hand
> override rather than the prior.
>
> **Sources were surveyed, not assumed.** Hashtag projects no fouls at any filter. **ESPN --
> the league's own provider -- does not either**, verified against 348 projected blocks in
> their 2026-27 API (stat id 9 is absent from every one). DARKO does not offer it.
> Basketball-Reference's 2026-27 Simple Projection System *does*, per-36, for 579 players --
> but it agrees with a shrunk prior-season PF/36 at **r = 0.965**, so it is the same model
> independently built rather than new information, and it excludes true rookies by
> construction.
>
> **A four-step cascade reaches 92% real data on the 428-player pool:** 2025-26 logs (375),
> then 2024-25 logs for players who missed last season (+12 -- this is what rescues
> Haliburton, Irving, Kessler, Lillard and VanVleet), then BBRef SPS (+5), then the
> positional prior (36). **Only 3 players inside the 144-man rostered tier end up on the
> prior, and all three are genuine rookies** worth $17 of board value combined.
>
> **Architectural consequence, and it is not small.** The game logs are currently
> harness-only, gitignored, and a missing cache merely degrades the harness. Sourcing PF from
> them makes that cache a **draft-day dependency of the board itself**, which changes the
> "one command, one URL" promise in the README and adds a new way for draft night to break --
> and the cascade needs *two* seasons, doubling it. The resolution is to precompute: one
> small committed `pf_rates.json` (~390 floats, public derived data, regenerated by script),
> so the draft-day path reads the repo and nothing else.

### 3.3 Loud guards (wrong filters mostly still parse — make the failures scream)

- **`MIN_PLAYERS = 200`**: the site's Show filter defaults to Top 30. A 30-row table parses fine
  and silently destroys every replacement level and every price. Raise with "set Show to All".
- **`MAX_PLAUSIBLE_PPG = 60`**: the "Based On" selector can emit season **totals**, which look
  superficially valid but are ~70× too large. No player has averaged 51 PPG; anything above 60
  is unambiguously a totals table. Raise with "set Based On to Averages".
- Ship a **`check_import` script** that reports row count, per-position depth, per-game vs
  totals, and every name that failed identity resolution — split into (i) players the NBA API
  has never heard of (rookies, expected, nothing to do) and (ii) probable spelling variants of
  established players (these need an alias entry). This script is what makes a wrong save loud.

### 3.4 Player identity

Canonical key is the **NBA `PERSON_ID`**, joined from Hashtag's names.

- **Fold accents** (NFKD, drop combining marks): the NBA's static list spells names natively
  (`Jokić`, `Porziņģis`), English fantasy sites almost never do. 26 active names carry
  diacritics, several are first-rounders. Also lowercase, strip `.`/`'`, map `-`→space, strip
  generational suffixes (`Jr.`, `Sr.`, `II`, `III`, `IV`), collapse whitespace.
- **Active players win every collision.** The static list spans league history and suffix-stripping
  creates 51 shared normalized names, 9 of them between a retired and an active player
  (`Tim Hardaway` / `Tim Hardaway Jr.`, `Jaren Jackson` / `Jaren Jackson Jr.`). Whoever landed
  last used to win, which is arbitrary — a projection for Jaren Jackson Jr. resolving to a guard
  who retired in 2002 then matches nothing in any current-season data.
- **Manual alias table** (`data/name_aliases.json`, alt spelling → canonical full name) for the
  rest.
- **Alias suggestions must be conservative**: suggest only when the surname matches exactly
  **and** the given names are prefixes of one another (`Nic`/`Nicolas`, `Alex`/`Alexandre`).
  Plain string similarity is unsafe — "Caleb Wilson" (a 2026 rookie) scores 0.85 against "Jalen
  Wilson" (a real, different player), and taking that suggestion grafts one player's projections
  onto another's identity.
- **Rookies get a stable synthetic id.** An incoming draft class is absent from the NBA static
  list at *every* version. Dropping a projected top-30 rookie off the board is far worse than
  carrying them without a league id — nothing downstream needs a real id (it is only a join key,
  and the only thing it joins to, the historical game log, has no rows for a rookie anyway, so
  they correctly fall back to the pool-wide parametric τ). Derive the id as
  **CRC32 of the normalized name**, offset into a range above every real id (e.g. base
  900,000,000). **Name-derived, not positional** — the draft log persists ids, so re-saving the
  page mid-draft with one extra rookie must not renumber everyone after them. Probe
  deterministically on the ~0.2% collision.

### 3.5 Canonical projection schema and the layers above it

One frozen record per player, **per-game rates** except `gp` (a season total):

```
person_id, name, positions,
gp, fgm, fga, ftm, fta, fg3m, pts, reb, ast, stl, blk, tov
```

**There is deliberately no FG%/FT% field.** Percentages are always derived from makes/attempts
downstream. Never store, blend, or value a raw percentage.

Above the adapter, in order:

1. **Pluggable multi-source blend**, weighted, **at the component level** — blend FGM and FGA
   separately, then derive FG%. Renormalize weights when a source lacks a player. (Only Hashtag
   is wired up; DARKO/COMET drop in behind the same interface.)
2. **GP shrinkage — OFF for this source.** A shrinkage step exists to convert a raw *actual*
   game count into a forecast (empirically fitted: only ~49% of a player's deviation from league
   mean GP carries to the next season; slope 0.486 of 2025-26 GP on 2024-25 GP, r=0.461, n=464).
   Hashtag's GP column **already is a forecast** — they have priced in age, injury history and
   load management. Applying shrinkage again double-counts the regression and flattens exactly
   the durability spread this source is being paid for. Keep the module; keep it disabled behind
   a named flag; turn it on only if a source whose `gp` is a historical count re-enters.
3. **Manual per-player override layer**, applied **after** blending and **after** shrinkage (an
   explicit override is the user's final word and must not be shrunk back toward the mean).
   Partial per-field edits keyed by person_id. **Unknown field names must raise, not be ignored**
   — a typo that silently does nothing is the worst possible failure mode on draft day.

**Percentage rounding, accepted knowingly:** Hashtag prints makes/attempts to one decimal, so
FG%/FT% re-derived from them drift from the displayed percentage by ≤0.0035 (FG) and ≤0.0126
(FT). This is still the right trade — the model aggregates percentages by attempt-weighting,
which *needs* volumes, and a ±0.05-attempt error largely cancels across nine roster slots.

---

## 4. Mathematical foundation

Core reference: **Rosenof, "Static quantification of player value for fantasy basketball",
arXiv:2307.02188** — G-score derivation, the H2H win-probability model, and the percentage-stat
treatment. The engine extends it from static/linear to a live, threshold-aware, opponent-specific
model (called "Model B" below).

### 4.1 Category win probability (the atom)

A team's weekly total in a category is a sum over its active players' contributions, so by CLT
it is approximately Normal. For your team `T` vs opponent `O`:

```
diff_c   = μ_c(T) − μ_c(O)
var_c    = Σ_{q∈T} τ_c(q)² + Σ_{q∈O} τ_c(q)²
P(win c) = Φ( diff_c / √var_c )              # flip the sign of diff for TO
```

Everything else in the system is how you compute `μ`, `τ`, who is in `O`, and how the 9 `P(win c)`
become a decision. Use a **vectorized normal CDF** (`scipy.special.ndtr`); bare NumPy has no
vectorized Φ. Guard `var_c == 0` (a team with literally nobody attempting free throws) by
returning a neutral 0.5 rather than dividing by zero.

### 4.2 The threshold objective (this is the crux — do not replace it with Σ p_c)

A matchup is won by taking **≥6 of 11** categories: the number of categories won is
**Poisson-binomial** (independent Bernoullis with *different* p). Compute exactly via an 11-step DP:

```
dist[0] = 1
for each category c:  dist'[j] = dist[j]·(1−p_c) + dist[j−1]·p_c
P(matchup win) = Σ_{j≥6} dist[j]
Objective      = top-weighted average over opponents of P(matchup win vs O)
```

Vectorize the DP over a whole `(candidates, opponents, 11)` batch — it is 11 vectorized steps, not
`candidates × opponents` separate DPs.

Maximizing `Σ p_c` is **not** the same as maximizing `P(≥6)`. The threshold is what produces:
diminishing returns once `p_c → 1`; huge value in pushing a coin-flip from 0.50 → 0.75; and
**punting** (conceding 4–5 categories to push the other 6–7 toward 1) emerging as optimal
*automatically* rather than being hard-coded.

> **AMENDMENT — the independence assumption got BETTER, so the DP survives intact.** The
> obvious worry about two new correlated categories is that "independent Bernoullis" breaks
> down. Measured, it does the opposite. Taking 16 real rosters, resampling real player-weeks,
> and comparing the Poisson-binomial tail against the **true joint** outcome at the same
> marginal `p_c`:
>
> | | bias | mean abs error | max abs error |
> |---|---|---|---|
> | 9 cats, ≥5 | −0.0074 | 0.0310 | 0.0784 |
> | **11 cats, ≥6** | **−0.0035** | **0.0148** | **0.0490** |
>
> The error **halves**. The reason is structural: the 9-category set was one big positively
> correlated block (PTS/AST/3PM/STL/REB) opposed by a single negative (TO), so the
> categories-won count was over-dispersed relative to independence. Adding two more negatives
> *balances* the correlation structure, and the positive and negative off-diagonals now
> largely cancel in the variance of the sum.
>
> This is worth stating plainly because it is the one place the rule change makes the
> existing maths *more* valid rather than less: **do not replace the DP.** For the record,
> the strongest category-outcome correlations under 11 cats are `pts×fgmi −0.667` (now the
> strongest pair in the league, ahead of the old `pts×tov −0.551`), `tov×fgmi +0.540`,
> `ast×fgmi −0.530`, and `pf` correlating −0.23…−0.39 against the positive block. Mean
> off-diagonal |corr| is 0.237.

### 4.3 G-score — the static seed

Per-category, for counting stat M:

```
G_M(q) = ( μ_M(q) − μ̄_M ) / √( σ_M² + κ·τ_M² )
```

- `μ_M(q)`: the player's **weekly** mean; `μ̄_M`: the reference-pool mean.
- `σ_M`: **player-to-player** SD across the reference pool (this alone is the classic Z-score).
- `τ_M`: **week-to-week** SD (see §4.5).
- `κ = 2N/(2N−1)` with N = 7 contributors ≈ 1.077 (finite-team correction).
- **Z-score is the τ = 0 special case.** G-scores down-weight high-variance categories because
  week-to-week noise makes them less reliable to win in H2H — provably better than Z for H2H.
- **TO is negated.** Under the 11-category amendment, **PF and FGMI are negated too.**

> **AMENDMENT — FGMI is not a new category, it is a re-weighting of two old ones.**
> Measured on the real 428-player pool (`n = 383` with a PF join), regressing FGMI's
> G-score on **only** PTS and FG%:
>
> ```
> G_fgmi = −0.928·G_pts + 0.563·G_fgpct + 0.007        R² = 0.9893
> residual sd 0.080 against a category sd of 0.776 — 10% of the signal is new
> ```
>
> Algebraically this is forced rather than coincidental: `FGMI = FGA − FGM`, the FG% impact
> quantity is `∝ FGM − p̄·FGA`, and PTS is `≈ 2·FGM + FG3M + FTM`. All three live in the
> two-dimensional `(FGM, FGA)` span, so the third is a linear combination of the other two
> up to the free-throw and three-point residue.
>
> **The consequence is the single most important fact about this rule change.** In the
> linearised aggregate `Σ_c G_c`, adding FGMI is equivalent to changing the weights:
>
> | Category | 9-cat weight | 11-cat effective weight |
> |---|---|---|
> | PTS | 1.000 | **0.072** |
> | FG% | 1.000 | **1.563** |
> | PF | — | 1.000 (of which ~0.58 is new information) |
> | everything else | 1.000 | 1.000 |
>
> So the league has not added two categories to a points-scoring game; it has **very nearly
> deleted points and paid for it in field-goal efficiency.** Three independent checks agree:
> `corr(agg₁₁, agg₉) = 0.921`, but `corr(agg₁₁, agg₁₁ with BOTH pts and fgmi deleted) =
> 0.989`, and `corr(agg₁₁, the explicit reweighting above) = 0.999`.
>
> **This is not a bug to correct — it is what the scoring system means.** Every extra point
> arrives with extra missed shots, so a player's marginal value genuinely is near-independent
> of their point total at fixed efficiency. But it does mean the aggregate G-score is a
> *weaker* general-value sort key than it was, because it now nearly cancels its own
> highest-variance category. Everywhere the code leans on `aggregate` / `baseline_value` as
> a ranking proxy — replacement level, `top_contributors`, the punt end-state `build_score`,
> imputation stand-ins, opponent inference — inherits that distortion, and **nothing
> errors**. See [`docs/PLAN.md`](docs/PLAN.md) Phase 10.
- Aggregate G-score = `Σ_c G_c(q)`. The paper proves `E[cats won] = ½[9 + const·Σ G_c]`, so the
  aggregate is exactly the **linearized** player value. Use it as a seed, a sanity check, and as
  the sort key wherever the full objective would be circular — never as the final live value.

**Units discipline (a real trap):** μ, σ and τ must all be **weekly**. Feeding season totals into
the same ratio as a week-to-week SD makes τ numerically negligible against σ, which collapses the
G-score into a plain Z-score and silently deletes the entire reason for using G-scores.

**Reference-pool bootstrap (a real bug, caught by sanity-checking the board):** scoring the full
~580-player pool against its own mean includes garbage-time and two-way players, drags down the
"average player", and badly miscalibrates replacement level — only 45 of 582 players cleared
replacement instead of ~144. Fix with a **one-pass bootstrap**: prelim-score everyone against the
full pool, take the **top 200** by preliminary aggregate, recompute μ/σ/τ from just that subset,
rescore everyone against it. One pass settles; the fringe of the top 200 is not sensitive to which
exact players anchor the statistics.

### 4.4 Percentage categories — volume weighting

A player's effect on your team's **aggregate** FG%/FT% depends on their **attempt volume**, not
their raw rate. Score the volume-weighted impact quantity:

```
i_P(q) = ( a_P(q) / ā_P ) · ( p_P(q) − p̄_P )
G_P(q) = i_P(q) / √( σ_i² + κ·τ_i² )
```

where `a` = attempts (weekly), `ā` = reference-pool mean weekly attempts, `p̄` = the
**volume-weighted** reference-pool percentage (Σmakes/Σattempts, not a mean of percentages).
`mean(i) ≈ 0` by construction.

τ for a percentage category was not given a formula anywhere in the literature used; derive it
from **binomial sampling variance of a week's makes**:
`Var(i_week) ≈ attempts_week · p(1−p) / mean_attempts_week²`.

Consequence to keep intact: a 90% FT shooter at 2 FTA/game is ≈ neutral; the same shooter at
9 FTA/game is category-defining.

For the live team model, a percentage category's `μ_c(T)` is the team aggregate
`Σ makes / Σ attempts` — adding a player shifts numerator and denominator together.

### 4.5 The weekly variance model (get this right — it was the single biggest pure-math error)

An earlier version treated a week as exactly 3.4 i.i.d. Poisson games. Two stacked underestimates:

**(a) Schedule variance was omitted entirely.** Real weekly game counts range 2–5. Correct weekly
variance is `E[G]·Var_game + Var[G]·r²`, and the second term **dominates** for high-rate stats:
for 30 PPG with Var[G] ≈ 0.59 that is `0.59·900 ≈ 531` from schedule vs `3.28·30·φ` from per-game
noise. About four-fifths of PTS variance was missing.

**(b) Poisson under-dispersion.** Points arrive in 2s and 3s; REB/AST are mildly over-dispersed.
Per-game variance is `φ_c · rate`, not `rate`.

Both were then **fitted from a full season of real per-game logs**, replacing guesses:

```
GAMES_PER_WEEK      = 3.28     # mean of real (team, ISO-week) game counts
GAMES_PER_WEEK_VAR  = 0.592    # sample variance of the same
DISPERSION (φ_c)    = pts 3.301, reb 1.490, ast 1.320, fg3m 1.201,
                      stl 1.093, blk 1.128, tov 1.050,
                      pf 0.945, fgmi 1.207          # 11-cat amendment
```

> **AMENDMENT — the two new φ, fitted by the same method, 2025-26 logs.** The published
> seven were **refit first as a method check** and all seven came back to three decimals at
> the `gp ≥ 15` cutoff, so the two new numbers are FITTED on the same footing, not guesses.
> Stability across cutoffs of 10/15/20/30 games is ~1%, matching the original fit.
>
> - **`φ_pf = 0.945` is the first and only UNDER-dispersed category in the league.** Fouls
>   are capped at 6 per game by rule, which truncates the upper tail and pulls the variance
>   *below* Poisson. Fouls are therefore the least noisy category week to week.
> - **`φ_fgmi = 1.207`** sits alongside 3PM — mildly over-dispersed, unremarkable.
>
> **But low noise does not make PF winnable,** and this is the trap. What the G-score
> denominator actually cares about is `σ/√(σ² + κτ²)` — the share of a category's
> player-to-player spread that survives weekly noise. Measured over 459 players and 9,383
> real player-weeks:
>
> | | ast | pts | fgmi | reb | fg3m | tov | blk | **pf** | stl |
> |---|---|---|---|---|---|---|---|---|---|
> | σ/denom | .824 | .823 | .816 | .790 | .749 | .726 | .677 | **.612** | .571 |
>
> PF is second-*worst*: players barely differ in fouls relative to how much fouls bounce
> around week to week, so PF G-scores are compressed and PF is close to a coin flip for
> everyone. FGMI, by contrast, is third-*best* — because it is mostly shot volume, which is
> the most separable thing in basketball.
>
> **Net effect on the league: it gets more random.** Scoring 16 real rosters against each
> other on resampled real player-weeks, the spread of matchup win probability across all 120
> pairs falls from **sd 0.221 (9 cats, ≥5)** to **sd 0.155 (11 cats, ≥6)** — a 30% compression
> — with range narrowing from 0.085–0.881 to 0.150–0.774. The *ordering* of teams barely
> moves (rank corr 0.968); the size of every edge shrinks. Good drafting buys ~30% less than
> it used to, which makes §12's open problem **harder**, not easier: the same absolute engine
> error is now a larger share of the achievable spread.

Fit φ as a **pooled quasi-Poisson dispersion**: each player's within-season residual sum of
squares around **their own** mean rate (so between-player skill variance never enters), summed and
divided by `Σ mean_i·(n_i − 1)`, excluding players under ~15 games. It was stable to ~1% across
minimum-games cutoffs of 10/15/20/30. Note that PTS came out **noisier** than the literature-
informed guess (3.30 vs an assumed 2.0), which flips the naive intuition that high-volume
categories are the most reliable to win — that ordering drives the punt calculus, so it matters.

**Availability enters here, linearly.** Each scheduled game is played with probability
`a = gp/82`, so by the law of total variance:

```
E[G_played]   = E[G]·a
Var[G_played] = Var[G]·a² + E[G]·a·(1−a)
```

and for a player at per-game rate `r`:

```
E[week]   = E[G_played]·r
Var[week] = E[G_played]·φ_c·r + Var[G_played]·r²
```

Variances add across independent players (different NBA teams have ~independent schedules).

**Percentage categories deliberately omit the schedule term**: a heavy or light week moves a
player's makes and attempts *together*, so game-count fluctuation mostly cancels in the team
ratio; percentage noise is dominated by binomial shooting variance, not the calendar. Treat each
player's weekly attempts as fixed at their expected value (deterministic denominator) — attempts
vary far less week-to-week than makes do.

**τ per player:** use the parametric formula above as the default, and **override with empirical
τ** (real week-to-week SD of observed weekly totals from historical game logs, bucketed by ISO
Monday–Sunday weeks) for any player with ≥8 weeks of sample. Eight weeks is a practical floor,
not a derived one; it also naturally restricts empirical τ to rotation players, which is what
"the top ~150" really means — no separate rank cutoff needed. Percentage categories stay
parametric (their τ depends on pool-wide anchors computed once per scoring pass, so an
apples-to-apples empirical replacement would need to reuse those same anchors per sampled week —
a deliberate scope cut).

**Durability: keep it linear everywhere.** `baseline_value = weekly_gscore × (gp/82)^1.0`, and the
live layer already uses linear availability via `E[G_played]`. An earlier version used `√(gp/82)`
in the static layer only, as noise-damping against a bad-luck injury year — that made the two
layers disagree exactly at fragile stars, where it matters most, and it showed up as a phantom
positive fit-delta signal on injury-prone players. The principled resolution is: **noise-damping
belongs in the input (GP shrinkage), expectation math in the output stays linear.** Since Hashtag
already supplies a forecast GP (§3.5), neither damping applies here.

Also: **do not apply an availability factor inside the G-score itself.** G-scores rate a player's
generic *playing* week; durability is applied exactly once, afterward. Applying it in both places
punishes low-GP players twice.

---

## 5. Model B — the live valuation layer

### 5.1 Two layers, one model

1. **Baseline (static, pre-draft):** aggregate G-score, balanced strategy → seeds the board,
   feeds VOR/replacement/market pricing, and defines "pre-draft baseline value".
2. **Live (Model B):** after every purchase, each remaining player's **marginal value** = the
   increase in the objective (`P(≥6)`, top-weighted over opponents) they give **your** roster.
   Context-awareness, diminishing returns, punts and opponent-awareness all fall out of this.

Baseline and live must be **the same model at two draft states**, which is what keeps fit-delta
(§8) internally consistent.

### 5.2 Opponent modelling and empty-slot imputation

Every team (including yours) is projected to a **final 9-man roster**: actual purchases + a
**budget-appropriate stand-in** for each unfilled slot.

- Stand-in target value = `(remaining budget − $1·(other unfilled slots)) / unfilled` converted
  to value units at the **frozen pre-draft exchange rate** — not the live rate. Using the live
  rate is circular (the live rate needs remaining VOR, which needs imputed rosters, which need a
  rate).
- The stand-in is the **real undrafted player whose baseline value is nearest that target** —
  not a synthetic archetype. Reusing a real player's category profile is simpler than inventing an
  average stat line, and it gets replaced by real picks as the draft proceeds. Binary-search a
  value-sorted undrafted list and search outward for the nearest acceptable candidate.
- Imputation is **per-team independent** (teams may "impute" the same stand-in) — these are a
  statistical "what a player at this price looks like", not a reservation. This independence is
  what makes re-imputing a single team cheap, which §7.3's lookahead depends on.
- **Contributing lineup = top 7 of the 9 by baseline value** (bench sits). No real starter/bench
  slot data exists. A consequence, not a bug: once a team's top 7 are locked in, an 8th/9th
  player's marginal value is genuinely ~0.

**Top-team weighting:** rank opponents by projected completed-roster **strength** (sum of
baseline values over the full 9), z-score those strengths across the other 15 teams, and take a
**softmax with β = 1.5**. Early in the draft imputed rosters are near-identical, so z ≈ 0 for
everyone and the softmax comes out flat — the "flat prior early, sharpens later" behavior falls
out for free, no separate schedule needed.

**Rank opponents by the G-score baseline, not by Model B.** The literal spec said "Model B value",
but that is circular: ranking opponents requires an opponent set, which is what is being ranked.
The G-score aggregate is the paper's own linearized approximation of the same objective, so this
is principled, not a shortcut.

### 5.3 Marginal value

For team T and candidate C:

```
marginal(T, C) = objective( T's projected roster + C ) − objective( T's projected roster )
```

where `objective(R) = Σ_O weight(O) · P(≥6 | R vs O)` over the other 15 projected teams.

- **Both sides are imputed.** Your own base must be the **projected (imputed-filled)** roster, not
  actual-picks-only. See §11 landmines 1 and 2 — this was fixed twice and both fixes matter.
- De-dupe the candidate against the base first: if C is already sitting in your roster as an
  imputed stand-in, buying them changes nothing about the projected lineup and their marginal
  value is legitimately ~0.
- Adding C means recomputing the top-7 lineup with C inserted and the displaced player dropped —
  so C's value is **what they add over the stand-in they displace**.
- Compute per team as one vectorized pass over every `(candidate, opponent)` pair:
  shape `(C, 15, 9)` through Φ and the DP. The Python lineup-building loop is the actual hot
  spot, not the math.
- Support an `excluded_categories` argument that zeroes those categories' win probabilities
  **before** the DP (i.e. treats them as conceded). This one parameter is how the punt ensemble
  reuses this function unchanged instead of being a parallel engine.
- Provide a **multi-exclusion-set** variant: the per-`(team, candidate)` lineup stats and Φ
  evaluations do not depend on which categories are excluded — only the post-Φ mask and the DP
  do. Build once, re-mask per strategy: the punt ensemble becomes 1 full pass + one cheap DP
  re-runs.

### 5.4 The neutral pre-draft baseline state

The Model-B "pre-draft baseline value" that fit-delta subtracts is **not** an empty room. Run the
same machinery at a state where **every team's roster is its own fully-imputed 9 at full budget**.
At that state every team is symmetric, so one team's row is valid for all — and it is
draft-independent, so cache it.

---

## 6. Punt-strategy ensemble

A "punt strategy" is a **subset of the categories you are contesting**. It reuses Model B with
the punted categories excluded; it is not a second engine.

**Menu** (single and double punts only; research consensus is to stop at ~3 conceded
categories, which this menu never reaches): Balanced, Punt FT%, Punt FG%, Punt AST, Punt 3PM,
Punt TO, Punt PTS, Punt FT%+TO, Punt FG%+AST. Menu contents are a named tuning knob.

> **AMENDMENT, 2026-09-22 — the menu above is the live one again, plus one mechanism.**
> With PF and FGMI unscored, every build below that concedes one of them contests all nine
> — which *is* Balanced. A duplicate of Balanced in the menu is not inert: the two split
> the viability softmax, so Balanced's blend weight is halved by a copy of itself and every
> price moves. `active_menu()` therefore filters the menu by the live category set at call
> time, and the eleven-category entries stay in the tuple as inert rows.
>
> **Punt PTS is restored, and re-measured rather than assumed** (+0.0388 against its own
> sd of 0.0299, `backend/scripts/check_punt_menu.py`, 8 draft positions × 3,000 weeks).
> Its retirement below was correct *because FGMI cancelled it*, so the reasoning is void
> once FGMI is unscored — and that conditionality is now encoded as
> `Strategy("Punt PTS", ("pts",), incoherent_with=("fgmi",))` rather than as a menu edit,
> so neither direction of a future category change can silently get it wrong.
>
> **Punting is ~7x weaker at nine than at eleven**, which is the same finding below read
> backwards: two conceded of nine is a much stronger commitment than two of eleven. The
> ensemble's job at nine is closer to "stay balanced, tilt a little" than "pick a lane".

**Amended for 11 categories.** Two conceded categories out of 11 is a materially weaker
commitment than two out of 9, and the measured punt lift roughly septupled (best single
punt went from +0.010 to +0.072 win rate against a league-average field, scored on real
joint weekly outcomes). The menu therefore has to cover the new builds the rule change
creates, and at least one triple:

- **Punt FGMI** — the volume-scorer build, and a top-tier one (+0.058). Conceding field
  goals missed is what buys back the high-usage, low-efficiency scorers that the category
  was added to tax. This is the single most important addition.
- **Punt FG%+FGMI** (+0.049) — FG% and FGMI are the two directions in the same
  `(FGM, FGA)` plane, so conceding both concedes *shooting efficiency entirely* and makes
  volume free. The most internally coherent double punt on the board.
- **Punt PF**, and **Punt TO+PF** — the two cheap negatives together; PF is the only one
  of the eleven that carries genuinely new information (R² 0.42 on the other ten, the
  lowest in the league), so it is also the only one whose concession is nearly free.
- **Retire or demote Punt PTS.** Under 11 categories, FGMI already cancels ~93% of points
  (see §4.3 amendment), so conceding PTS outright now surrenders a category for almost no
  gain in the rest of the build — it dropped out of the top-9 builds entirely.

**Viability score** per strategy, from three components, each z-scored across the menu:

1. **Roster fit (weight 0.70)** — `P(≥6 of contested)` evaluated at a **strategy-consistent
   projected FINAL roster**: your actual picks plus unfilled slots filled with the best
   *affordable* undrafted players **for that build** (highest sum of contested-category G-scores
   among players within 1.15× of the slot's equal budget share at the frozen rate), falling back
   to nearest-value stand-ins if the build runs out of affordable fits — which is itself signal,
   a build with no affordable talent left converges to the generic roster and stops out-scoring
   anyone.
   **Why end-state and not current roster (a real structural bug):** evaluating `P(≥6)` with
   punted categories zeroed *at a fixed current roster* is mechanically anti-punt — zeroing
   categories can only lower `P(≥6)`, so **Balanced dominates every punt on this component,
   always**. The upside of punting exists only in *future* picks, which a current-roster
   evaluation cannot see. The question a punt decision actually asks is "if I commit to this
   build and finish the draft accordingly, what is my end-state win probability?"
2. **Remaining supply (weight 0.15)** — total positive build-relevant G-score still on the board
   among undrafted, rosterable-tier (VOR > 0) players, summed over contested categories only.
3. **Opponent contestedness (weight 0.15)** — z-score each category's projected team μ across
   every team in the league (so PTS and BLK compare like-for-like), flip sign for TO, take the **top-weighted**
   average over contested categories, and **negate**: high score = the top teams are weak there =
   good opportunity.

**Why weights are 0.70 / 0.15 / 0.15 and not equal thirds:** roster fit is the only component
that is actually a function of *your* roster; supply and contestedness are near-identical for
every team in the league at a given moment, so equal weighting lets two roster-agnostic signals
outvote the one personalized one. Concretely, TOV's G-score is strongly negatively correlated
with the sum of every other category's G-score (empirically r ≈ −0.5 to −0.8 across pool tiers),
so "remaining supply" for any TOV-punting build is mechanically inflated on *every* draft
regardless of who has been picked. Validation used 4 hand-built rosters (a balanced-star control
plus one deliberately extreme roster per punt archetype): equal weighting put an obviously-wrong
strategy at #1 for 2 of the 4; this weighting got all 4 right. Keep `FIT + 2·REST = 1`.

**Blend:** temperature-annealed softmax over viability, temperature linear in league-wide roster
fill fraction from **3.0 → 0.4**. High temperature early (blend ≈ uniform, balanced board, you
don't know your build yet) → low temperature late (concentrates on the leading build(s), board
sharpens). Both endpoints are explicitly un-derived knobs.

**Manual punt lock = a hard filter**: keep only strategies whose punt set is a **superset** of the
locked categories (locking `{TO}` keeps both Punt TO and Punt FT%+TO), renormalize the softmax
over survivors. The manual overlay and the ensemble are the same mechanism. Raise if no menu entry
is consistent with the lock.

**Slope normalization (essential — without it the whole board underbids):** marginal values under
a punt strategy live on a systematically **smaller scale** than Balanced ones, because conceding
categories flattens the `P(≥6)` tail's slope. Blending raw per-strategy marginals therefore
deflates the ensemble's *level* below the Balanced values every other team is priced with;
personal fit then sits below 1 for nearly every player and you underbid the entire board (in
simulation the engine seat finished ~14/16 with $150 unspent doing exactly this). Fix: rescale
each strategy's marginals by **(Balanced slope / strategy slope)** before blending, where slope is

```
Σ over contested c of  top-weighted  dP(≥6)/dp_c ,   and  dP(≥6 of 11)/dp_c = P(exactly 5 of the OTHER 10)
```

computed at your current projected roster. This equalizes what an average stat bump is worth
across strategies while preserving each strategy's relative player ordering. It is a first-order
correction and the slope proxy is a legitimate candidate for refinement.

*Measured, so you don't have to re-litigate it:* the worry that the Balanced-slope anchor inflates
late in a committed punt was tested by greedily drafting an increasingly committed Punt FT%+TO
roster (1/3/5/7/9 picks). The normalization factor went 1.109 → 0.872 → 0.662 → 0.776 → 0.859 —
it dips at moderate commitment and recovers, staying in a ~0.66–1.11 band. No runaway inflation.
One build, one policy, other teams static — not a proof, but a measurement, not a guess.

**Expose the unsummed per-strategy normalized marginals** (not the raw ones) so the UI can show
"strong Punt-FT% target / weak Balanced" chips per player instead of a silent bend.

**Opponent build inference:** opponents were valued Balanced forever, which is wrong late. Infer
each opponent's implied build cheaply: sum each category's G-score across their **real** roster
only (never imputed stand-ins — those are generic by construction and wash the signal out), pick
the menu entry whose punt set is their weakest categories, and require ≥3 real picks plus a
margin (≈1.0 summed G-score) over Balanced before crowning it. Price that opponent's bids with
that strategy's normalized marginals.

---

## 7. Win-units → dollars

Model B produces win-units (`ΔP(matchup win)`). The board shows dollars.

### 7.1 Position-aware replacement and VOR

Replacement value must be **per position** because of the position constraints.

**Calibrate the rank by binary search, don't hand-pick it.** The naive reading ("≥1 starter per
position" → rank = teams × 1) cleared only ~45 of 582 players — the rule is a *minimum*, not real
demand. Instead, binary-search the smallest per-position rank threshold that puts
`teams × roster_spots` (= 144) players over replacement at *any* eligible position, accounting
for multi-position overlap. Qualifying count is monotone in rank, so the search is valid. This
self-calibrates when the pool or eligibility mapping changes.

A multi-position-eligible player is compared against the eligible position with the **lowest**
replacement level — standard flex convention; a player is never penalized for being eligible at
more spots.

**Replacement levels stay static**, computed once from the full pool. Recomputing them from a
shrinking undrafted-only pool would make the positional floor gyrate with the arbitrary order
players happen to get bought in, which is not what "replacement level" means.

### 7.2 Exchange rate and emergent inflation

```
$/unit = (total remaining budget across all teams − $1 per still-required slot)
         ÷ (total remaining value-over-replacement in the undrafted pool)
market_price(p) = max($1, VOR(p) × $/unit)
```

Only the numerator and denominator are live; replacement levels are not. If the room overpays
early, `$/unit` rises and everyone left gets pricier — **real auction inflation, emergent, with no
separate inflation module.** Surface the live rate vs the pre-draft rate as a ticker ("room
running +14%") — it is a directly actionable buy-now-or-wait signal and it is already computed.

Keep **two** rates: the **frozen pre-draft rate** (used by all imputation, to avoid circularity)
and the **live rate** (used to price the board).

### 7.3 The bid: three generations, and what to keep

**Generation 1 — multiplicative fit (`market × mv_you / mv_avg`). Do not use. It is ill-conditioned.**
Where marginals ≈ 0 — exactly the imputation stand-in tier, baseline ~1.3–1.7, market $30–42 —
you get 0/0 ratios that collapse bids to single digits, while a sign flip in the noise bids full
market. Live example from the app's own board: Steph Curry's max bid came out to $5 against a $45
market price.

**Generation 2 — additive λ. Keep this for OPPONENT bids.**

```
bid(T) = max(0, market + λ·( mv(T) − max(mv_avg, 0) ))     capped by T's budget feasibility
λ      = Σ market  /  Σ positive average-marginal-value   over the relevant board  (ONE global λ)
```

The whole fix is **pooling λ globally** instead of dividing by each player's own average. The
semantics come out right in all three regimes: a substitutable player (mv ≈ avg) bids ≈ market
regardless of how small both numbers are; a genuine premium adds dollars; a genuinely **negative**
own-marginal (a fragile star you don't need) still collapses the bid. Compute λ once per board
snapshot.

**Generation 3 — price-aware willingness-to-pay curve. Use this for YOUR OWN bid.**
Marginal values are computed price-blind, but buying a player at $100 vs $60 leaves different
budget for your remaining slots, so worth-to-you is a **declining curve in price** and "max bid"
is where it crosses zero:

```
wtp(P) = P(win | roster + C, budget − P)  −  P(win | roster, budget)
max_bid = the P where wtp crosses 0
```

Implementation that works:
- Re-impute **only your own team** at `budget − P` for each trial price (this is why per-team-
  independent imputation matters), holding opponents at their current projected rosters — this
  answers "what is C worth to *your* budget", not a full re-equilibration of the board.
- Exclude C from being picked as their own stand-in for one of your other slots.
- Sample a **small fixed grid (9 points)** across `[0, feasibility cap]`, then **isotonic-regress
  the samples to be non-increasing** (pool-adjacent-violators) before interpolating the crossing.
- **Do not use adaptive bisection.** The true trend is non-increasing, but each sample comes from
  re-picking a *specific real undrafted player* as a stand-in — a discrete lookup. A small price
  change can swap in a different real player at a value-tier boundary, and that player's own
  quirks (e.g. a low-GP star with a negative live marginal despite a high static baseline) make
  win-prob **hop** independent of price. Bisection trusts monotonicity at every step, locks onto
  one bad sample, and returns $0 for an obviously valuable player. This was caught live on
  Embiid.
- Run the expensive lookahead only for your own seat. Running it for all 15 opponents × every
  candidate multiplies the per-refresh cost ~16× for a number nobody reads; a same-order estimate
  (generation 2) is plenty for a ceiling check.

**Two caps on the final number:**
- **Budget feasibility:** you must retain ≥$1 for every *other* unfilled required slot, so the
  most you can spend on this pick is `budget − $1 × (unfilled − 1)`. A full roster cannot bid.
- **Opponent-budget ceiling:** never more than `$1 above the highest bid any single opponent
  could rationally make` (their generation-2 bids, each capped by their own feasibility).

**The output is a walk-away price, not a bidding policy.** Say so in the UI. In simulation, a seat
that literally bids its max-bid output loses nearly every contested lot, because the opponent
ceiling caps you at modeled-others + $1 and *any* opponent-model error makes that cap lose. Fine
for a human in an ascending auction; fatal as a sealed bid.

---

## 8. Highlighting — two separate signals, never blended

- **Fit delta = live personal value − Model-B neutral-state baseline value.** Positive → your
  build made this player worth more to you than their raw ranking (a *target*); negative →
  redundant or a trap for your build. **Both arguments must be Model-B win-units.** Subtracting
  the G-score-based `baseline_value` here is meaningless — different model, different units.
  **UI: ⭐ star.**
- **Market bargain = your max bid − market price.** Large positive → obtainable well under their
  worth to you. **UI: green row tint.**
- The strongest signal is a player that is **both** starred and green. Do not collapse them into
  one number.

**Thresholds (all display-side, all deliberate):**
- "High" fit delta has no server-side cutoff — fit delta is a signed float and "high" is inherently
  relative to what is on the board right now. Compute the **90th percentile of positive fit deltas
  among visible rows**.
- Bargain highlight requires **≥ $3**, not > $0. The opponent-budget ceiling mechanically hands
  you a `+$1` "bargain" on ~every player you out-value the field on ("you can always outbid the
  room by a dollar") — ~140 rows showed exactly +$1.0. That is an artifact, not a deal.
- Per-strategy chips require clearing Balanced by ≥ 0.03 normalized win-units, so float noise
  doesn't produce chips.

---

## 9. Live draft mechanics

### 9.1 State model — event-sourced, append-only

The **only** source of truth is an ordered log of purchase ops `(kind, event_id, player, team,
price)` with kinds `record` / `edit` / `delete`, persisted as JSON lines, appended on every entry.
Rosters, budgets, the board and every valuation are **derived by replay**. This gives, nearly free:

- **Undo** = drop the last purchase, re-derive.
- **Edit-any** = amend or delete *any* past event ("that was $34, not $43") + replay. Order is
  preserved because an edit updates in place.
- **Crash recovery** = replay the file on restart, exactly where you were.
- **Audit** = a steppable draft history.
- **Export/import** the log as a one-button backup — crash insurance beyond the append-only file.

Full re-derivation per mutation is cheap. Do not build incremental-update machinery.

**Hard constraints enforced on purchase** (true physical constraints of the real auction): valid
team, price ≥ $1, player not already drafted, roster not full, sufficient budget.
**Position eligibility is deliberately NOT enforced** — the real league lets you buy whoever you
want and sort the lineup out later, so eligibility is *advice* (surfaced as position gaps), not a
constraint.

### 9.2 Recompute flow and caching

One shared computation behind **one snapshot endpoint** — board, teams, strategy standings,
category strengths, history, and both exchange rates. An earlier per-endpoint split ran the
punt ensemble twice per refresh and the pool pipeline three times (~1s → a few hundred ms
after merging).

Cache what is **draft-state-independent** (pool, G-scores/baselines, replacement levels, VOR,
frozen rate, the neutral-state Model B pass), keyed on projections-file/overrides mtime + league
shape. Cache empirical τ once per process. Key everything else on a draft-log version counter.

**Performance budget:** ~150 available players × ~9 strategies × 15 weighted opponents × (9 Φ +
an 11-step DP) is a few million cheap float ops — sub-second in NumPy if you vectorize across
players and opponents. Full re-derive after every event is fine.

### 9.3 What-if preview

Support a **preview purchase** `(person_id, price)` that overlays the team state for one
computation only and never touches the log. Because every downstream piece reads the same
overlaid state, the whole view answers "what would everything look like after this purchase" for
free — no preview-specific code path. This is also the natural UI face of the WTP curve.

### 9.4 Category-strengths panel — one deliberate inconsistency

The strengths panel (11 bars, current `p_c` per category) uses your **projected (imputed-filled)**
roster and a single synthetic top-weighted average opponent. This deliberately breaks the
marginal-value layer's rules — but an actual-picks-only roster makes the panel unreadable early
(one drafted star vs a full 9-man opponent shows ~0% in every counting category and ~100% in TOV,
because fewer players means fewer turnovers, which reads as a bug). Symmetric imputation starts
every bar near 50% and lets each pick pull its categories off the coin flip. **Display only —
never let this path touch pricing.**

### 9.5 Live entry ergonomics (this is load-bearing, not polish)

Manual keyboard-driven entry of (player, team, price) is the mandatory core — you must never fall
behind the room. Typeahead on 2–3 characters with **accent-folded matching on both sides**
("jokic" must match "Nikola Jokić" — guaranteed mid-auction fumble otherwise), team selector
defaulting to the nominating team, price field, one-key confirm, prominent hotkey undo, and
**clicking a board row stages that player into the entry slot** (kills the see-them-on-the-board →
retype-their-name loop). Also: a recent-picks list with edit/delete (the backend supports edit-any;
without UI, a mis-entered price 3 picks back means undoing 3 good entries), purchase prices shown
on rostered players, a "my roster" strip (slots left, budget left, max possible single bid,
uncovered positions), position filter chips, and a default board filter to VOR > 0 (~144 rows, not
581).

Auto-ingesting the ESPN draft feed (`cwendt94/espn-api`, private leagues via SWID/espn_s2) is
viable as an **optional accelerator layered on top** — never a dependency. A scraper that breaks
mid-draft cannot be the input path.

---

## 10. Position rules, end to end

- **Coverage is a bipartite matching problem, not a count.** "≥1 of each main position" is true
  iff a valid assignment of 5 **distinct** roster players to the 5 position slots exists. Use
  Kuhn's algorithm (5 positions × ≤9 players — exact, trivially small). A naive per-position
  "does at least one eligible player exist" count over-credits a roster: a dual-eligible swingman
  can only fill one slot. The same matching, run partially, gives the real "which positions do I
  still need" answer.
- **Max 3 C** as a count of C-eligible rostered players (this project does not track daily lineups,
  so this stands in for "don't hoard bigs who can't play anywhere else").
- **Steer imputation and end-state fills** toward the rules with a cheap sequential heuristic:
  when remaining slots ≤ uncovered positions, force the next pick to an uncovered position;
  otherwise exclude C-eligible players once at the cap; fall back to unconstrained if the thin
  late pool has no acceptable candidate. A stand-in exercise does not need to be exactly legal at
  every intermediate step, and running a bipartite match per candidate per slot is needless
  overhead for a search that converges to a legal roster in practice. Use the exact matching where
  an exact verdict matters (purchase validation, UI coverage lights).
- Hashtag's ESPN view gives **real PG/SG/SF/PF/C tokens**, which is what makes all of this work.
  Keep a coarse Guard/Forward→main-position fallback only for legacy sources: a pure letter is
  eligible at both its main positions, a swing combo at the two positions it bridges.

---

## 11. Landmines — every one of these was a real bug, found by running the thing

Do not re-introduce any of these. Several are invisible to unit tests and to reading the formulas;
they were only caught by running a mock draft and eyeballing whether the numbers moved sensibly.

1. **An all-empty room is degenerate; the fit-delta baseline must be NEUTRAL.** A team with 0 real
   players nets ~0 win probability against a full 9-man imputed opponent no matter who is added,
   so fit delta collapsed to ≈ live value for every player — a useless signal. Anchor the baseline
   pass on each team's **fully-imputed 9-man roster**.
2. **Marginal value against an *empty slot* is the wrong counterfactual.** With actual-picks-only
   bases, one pick in, every marginal value was ~1e-5 and fit delta was uniformly negative junk.
   The alternative to buying player C is the **budget-appropriate stand-in that slot would
   otherwise get**. Using the projected roster as your own base fixes this *and* makes
   `live ≡ baseline` at pick 0, so fit delta starts at exactly 0 and grows only as real picks
   differentiate you. It also deleted an entire confidence-blend hack that existed to paper over
   the degeneracy.
3. **Zero real picks ≠ zero willingness to pay.** Taking `marginal ≈ 0` literally as "$0
   valuation" collapsed the opponent-budget ceiling early in the draft — Curry's max bid came out
   $5 against a $45 market price. (Fixed properly by #2 + the additive-λ form; the historical
   confidence-blend patch is obsolete.)
4. **The 0/0 fit ratio** (§7.3 generation 1) — pooled λ, not per-player λ.
5. **Punt-strategy marginals deflate the blend's scale** (§6 slope normalization) — this
   silently underbid the entire board and left $150 unspent in simulation.
6. **Current-roster punt fit is mathematically anti-punt** (§6 roster fit) — Balanced always won,
   so standings drifted instead of committing.
7. **The G-score reference pool must be bootstrapped** (§4.3) — otherwise replacement level is
   badly miscalibrated and only ~45 players clear it.
8. **Replacement rank must be calibrated, not assumed** (§7.1).
9. **Weekly units inside the G-score ratio** (§4.3) — season totals make τ vanish and silently
   turn G-scores into Z-scores.
10. **Schedule variance is the dominant variance term for high-rate categories** (§4.5) — omitting
    it pushes every `p_c` toward 0/1, makes `P(≥6)` overconfident, and gets the *relative*
    reliability of categories backwards (PTS/REB look more winnable than they are), which
    distorts the punt calculus.
11. **Durability must be linear in both layers** (§4.5) — sqrt in one and linear in the other
    produces a phantom positive fit-delta signal on fragile players.
12. **Do not apply GP shrinkage to an already-forecast GP column** (§3.5) — it double-counts the
    regression and flattens the durability spread you are paying the source for.
13. **The WTP curve is not smooth; don't bisect it** (§7.3) — isotonic-smooth a fixed grid.
14. **The `+$1` bargain artifact** (§8) — the opponent ceiling makes ~every out-valued player show
    a $1 "bargain".
15. **Accent folding on both sides of every name comparison** (§3.4, §9.5).
16. **Active players must win name collisions** (§3.4).
17. **Rookie ids must be name-derived, not positional** (§3.4) — the draft log persists ids.
18. **Column lookup by header text, not index** (§3.2) — category checkboxes move columns.
19. **A `<td>`-based repeated header row every 12 rows** (§3.2).
20. **Percentages are never blended, stored, or valued directly** (§3.5, §4.4).

---

## 12. The open problem — this is what the rebuild is for

The engine has been measured against a self-play harness, and **it currently loses**.

Setup: 15 price-taking bots buy at live market price × (1 + noise, σ=0.15) × (stars-early
premium 1.15 tapering over the top 15% by value) × (position-need premium 1.08) × (a 35%-likely
persistent mild punt lean, 0.10 discount), clamped to budget feasibility; the winner pays
second-highest willingness + $1; nominations go highest-remaining-market-price first among a
noisy top-5. One seat instead follows the engine. **Paired seeds** (common random numbers: the
same seed drives an engine run and an all-bot control run, isolating the delta from seed-to-seed
pool variance).

**Result at N=200 paired trials, with two independent scorers:**

| Scorer | Mean delta | SEM | 95% CI |
|---|---|---|---|
| Parametric (the same variance model the engine optimizes) | **−0.0295** | 0.0103 | [−0.0496, −0.0094] |
| Resample (real player-weeks resampled from game logs, counts category wins directly) | **−0.0338** | 0.0078 | [−0.0491, −0.0185] |

Both CIs exclude zero and agree in sign and magnitude, so this is **not** the parametric scorer
grading its own homework. An earlier informal "engine beats bots 0.54 vs 0.50" was N=4 and did not
survive; an N=50 paired re-test straddled zero; N=200 is where it turned significantly negative.

**What has already been ruled out:** budget passivity. Across 20 diagnostic single drafts the
engine spends **$198–200 of $200 in effectively every draft** — this is not money left on the
table. What those drafts show instead is a **wide, somewhat bimodal final-rank distribution**
(1/16 to 16/16, with 3 of 20 dead last, mean 9.4/16) — the failure mode looks like *"occasionally
drafts a genuinely bad roster"*, not *"reliably slightly worse"*. N=20 is too small to call that
tail systematic with confidence, but it is a specific lead.

**A knob sweep has also already been run and produced nothing.** Every tested value of
`TOP_TEAM_WEIGHT_BETA` (0.75/1.5/3.0), the end-state affordability tolerance (1.0/1.15/1.3), the
viability weight pair (0.5/0.7/0.9) and the temperature endpoints produced a 95% CI straddling
zero at N=10/config. Notable but not actionable: the current defaults landed at the most-negative
delta in 3 of 4 sweeps. **Tuning constants against under-powered noise is indistinguishable from
placebo — do not do it.**

**Named suspects, in the order they were ranked before the regression was confirmed:**

1. The **WTP curve is only a 9-point price grid** — a scoped approximation of the real
   "optimally complete the roster" lookahead, never validated as sufficient.
2. **Harness bot realism** — a deliberately simple market, not adversaries. A negative delta vs a
   weak-but-unbiased market is still a real finding, but the bots' price-taking behavior plus
   second-price settlement may interact with the engine's walk-away semantics in a way that
   punishes it structurally.
3. **Category correlations** — the Poisson-binomial DP assumes the 9 outcomes are independent, but
   a big minutes week lifts PTS/REB/AST/STL/TO together. Measured once via Monte Carlo with a
   shared per-team volume factor: gaps of ~±0.02–0.03 win-prob on tested matchups. Real but small;
   independence stays acceptable — ranked *below* fixing marginal distributions.
4. The **slope-normalization proxy** (§6) is explicitly first-order.
5. **Bimodality** suggests a *tail* pathology (a specific punt lock, a nomination-order effect, a
   player-pool pathology) rather than a uniform mispricing — diagnose the tail, don't average it
   away.

**Your mandate:** diagnose the *mechanism* before changing pricing. Form a hypothesis, test it
cheaply (per-draft logging of punt standings, nomination order, and which purchases the bad
drafts share), and only then decide whether the fix is a scoped patch or a genuine redesign of the
bid model. You are explicitly allowed to conclude that a piece of §5–§7 should be rebuilt
differently — that is the point of the exercise. You are not allowed to declare victory on
intuition.

---

## 13. Validation you must build alongside the model

1. **Math-invariant unit tests** (~40): reference-pool G-scores mean ≈ 0; `P(A beats B) +
   P(B beats A) = 1` per category; the Poisson-binomial tail matches brute-force enumeration;
   record→undo→replay roundtrip; a zero-stat player's marginal value ≤ 0; the parser rejects a
   30-row table, a totals table, and a percentage-only column; identity resolution picks the
   active player on a suffix collision.
2. **The self-play harness, paired-seed by default**, with confidence intervals, at N ≥ 50 and
   preferably N ≥ 200. Report SEM and a 95% CI on every number. Treat any single-run comparison
   as noise.
3. **An independent scorer** that does not share the engine's variance model — resample real
   player-weeks from game logs and count category wins directly. A shared miscalibration between
   optimizer and evaluator is invisible; this is the only thing that breaks the circularity.
4. **Sanity-check the board by eye** after every structural change. Three of this system's worst
   bugs (landmines 1, 2, 3) were invisible to formulas and unit tests and obvious within 30
   seconds of looking at actual `/board` JSON. Known-good reference shape on a sane pool: ~144 of
   ~580 players clear replacement (exactly the league roster-spot count), the top of the board is
   the consensus top-5 fantasy players at roughly $75–115, and the tail bottoms out near $1.

---

## 14. Constant provenance — know which numbers are earned and which are guesses

**Fitted from data (do not change without refitting):**
`GAMES_PER_WEEK 3.28`, `GAMES_PER_WEEK_VAR 0.592`, `DISPERSION {pts 3.301, reb 1.490, ast 1.320,
fg3m 1.201, stl 1.093, blk 1.128, tov 1.050}`, `GP_SHRINKAGE_WEIGHT 0.486`.

**Structural / derived (changing these changes the model's meaning):**
`N_CONTRIBUTORS 7`, `κ = 2N/(2N−1) ≈ 1.077`, `MATCHUP_CATEGORIES_TO_WIN 5`,
`DURABILITY_EXPONENT 1.0`, `REFERENCE_POOL_SIZE 200`, `MAX_CENTERS 3`, `MIN_BID 1`.

**Validated by targeted experiment, not by the harness:**
`VIABILITY_FIT_WEIGHT 0.70` / `VIABILITY_REST_WEIGHT 0.15` (4 hand-built rosters).

**Explicit guesses — every one of these is an open tuning knob, and none has ever shown a
statistically significant effect:**
`TOP_TEAM_WEIGHT_BETA 1.5`, `PUNT_TEMPERATURE_HIGH 3.0` / `LOW 0.4`,
`END_STATE_AFFORDABILITY_TOLERANCE 1.15`, `MIN_WEEKS_FOR_EMPIRICAL_TAU 8`,
`MIN_PICKS_FOR_INFERENCE 3`, opponent-strategy `FIT_MARGIN 1.0`, WTP `GRID_POINTS 9`,
`FIT_DELTA_STAR_PERCENTILE 0.90`, `BARGAIN_HIGHLIGHT_MIN $3`, `STRATEGY_FIT_THRESHOLD 0.03`,
the strategy menu's exact contents, and the top-team weighting *shape*.

---

## 15. Architecture, if you want the shape that worked

Single-user + local ⇒ exactly one client ⇒ **no WebSockets, no realtime infra**. "Live update" =
submit purchase → backend recomputes → the one screen re-renders, over localhost REST.

```
projections/   adapter interface, the Hashtag HTML adapter, component-level blend,
               identity map + aliases + synthetic ids, GP shrinkage, overrides
model/         G-scores, σ/τ estimation (parametric + empirical), team totals,
               category win-prob, Poisson-binomial DP, Model B marginal value,
               opponent imputation + top-weighting, punt ensemble, position rules
pricing/       replacement levels, VOR, exchange rate, additive-λ bids, WTP curve,
               max bid + caps, fit delta & market bargain
draft/         event log, replay, roster/budget derivation, settings
api/           one snapshot read endpoint + purchase/undo/edit/delete/settings/overrides
sim/           self-play harness, paired-seed mode, resample scorer, knob sweeps
```

Frontend: plain JS/JSX (no TypeScript), no state library — component state plus a thin fetch
layer. Board shows **raw projected per-game stats** (FG%/FT% as volume-weighted `.583`-style
percentages), not z-scores — z-scores mean nothing to a human scanning mid-auction and stay
backend-only for the valuation columns.

---

## 16. How to proceed

1. Rebuild the data layer first and verify the pool loads with real depth and real positions —
   nothing downstream is meaningful without it.
2. Rebuild the static layer (G-scores → replacement → VOR → market prices) and check it against
   §13.4's known-good board shape.
3. Rebuild the live layer (imputation → Model B → ensemble → bids) and check fit delta is exactly
   0 at pick 0.
4. Stand up the harness **before** tuning anything.
5. Then, and only then, attack §12.

Report honestly. "Measured and currently unfavorable" is a legitimate state to hand back; a
number that was never re-validated after the fixes that landed under it is **unvalidated**, not
validated.
