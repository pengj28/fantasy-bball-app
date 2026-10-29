# The suggested-max-bid board: every modelling choice, end to end

A complete description of the model behind the live auction board in this repo, written to
be handed to an outside reviewer for a second opinion. It states what each layer computes,
*why* it was built that way, which numbers have data behind them, and what has already been
measured to be wrong or discarded.

**Nothing here is aspirational.** Every "measured" claim comes from a run recorded in
`docs/PLAN.md` or a commit message. Where something is a guess, it says so. Where something
was tried and rejected, §19 says what was tried, how it was measured, and what came back.

**Read §19 before §22.** A large fraction of the obvious suggestions have already been
tested and have measurements attached. The most useful review will engage with those
measurements rather than re-propose the idea.

**Status as of 2026-09-22.** The league scored eleven categories from 2026-09-18 to
2026-09-22 and reverted to its original nine. Every number in this document is a
**nine-category** number unless explicitly labelled otherwise. This repo's standing rule is
that a number carries the category count it was measured at; two rule changes in five days
is why.

---

## 0. The league, which is fixed and not up for redesign

- 20 teams, $200 auction budget each, $1 minimum bid, **7 roster spots**.
- **Head-to-Head, Most Categories.** You win a week by taking a majority of categories.
- **9 categories:** FG%, FT%, 3PM, PTS, REB, AST, STL, BLK, TO. One is negated (TO — lower
  is better). Majority = `9 // 2 + 1` = **5 of 9**, derived from the active set at call
  time, never stored as a constant.
- **No bench.** All seven rostered players are active every day, so there is no lineup
  decision and `contributors = roster_spots = 7` is exact rather than measured. Under the
  previous rules — nine rostered against seven daily slots — it was a measurement; see §5
  and §19.4 for what that cost and why the number was 9 and not 7.
- Position minimums PG/SG/SF/PF/C ≥ 1; the remaining **two** slots take any position.
  `coverage` checks this exactly, as a bipartite matching, because a dual-eligible swingman
  can only fill one slot. A separate max of 3 centres (counting *eligibility*, so a PF/C
  counts against it) is **not a league rule** — see §20.10.
- The category count must be **odd** — settings validation refuses an even set, because
  every complementarity invariant in the codebase assumes ties are impossible.
- **2 IR slots**, which the model does not represent and which are not a settings field.
  Availability already discounts a player's *production* for games missed; what an IR slot
  changes is that the roster spot they occupy while out stops being fully consumed — §20.22.

`categories`, `teams` and `roster_spots` are runtime settings read at call time. The
9 → 11 → 9 category round trip cost one settings edit. The 9 → 7 roster change cost one
settings edit plus 24 test assertions that had written the old league size down as a
literal; the model itself needed no change, and those tests now read the number from
settings so it cannot happen a third time. The **16 → 20 team change on 2026-09-24** cost one
settings edit and nothing else. Roster spots did not move: this league has run seven since
the 9 → 7 edit, and §20.15's sweep from 6 to 30 teams is why the team count alone was
expected to be free.

**What an edit does not do is re-measure**, and this is the single most important thing to
know when reading the numbers below. §20.13 tracks it. Derived quantities — κ, replacement
rank, the exchange rate, the feasibility cap — follow a settings edit on their own and are
quoted here at the live 20 × 7 shape. Measured quantities do not, and every one keeps the
league it was taken at. **The harness has now been run at the live 20 × 7**: N=200 paired,
seeds 0–199, **+0.1238 resample, 95% CI [+0.1093, +0.1383]** (§20.23). The other two columns
are +0.0879 at 16 × 7 (§20.8, §20.14) and +0.1380 at the unadopted 20 × 8 (§20.20); none of
the three is differenceable against another.

---

## 1. The pipeline

```
Hashtag projections (saved HTML)
  → identity resolution → (PF model, inert) → manual overrides     [pool.py]
  → weekly mean/variance per player per category                   [variance.py]
  → G-scores (static per-category value)                           [gscore.py]
  → aggregate G-score × availability = baseline_value
  → per-position replacement level → VOR                           [replacement.py]
  → exchange rate $/win-unit → market_price                        [market.py]
                                      ──── static, cached, never moves ────
  → draft state (append-only log, fully re-derived)                [state.py]
  → all 20 rosters imputed to 7 players                            [imputation.py]
  → Model B: marginal value = Δ P(win ≥5 of 9 | top-weighted)      [marginal.py, winprob.py]
  → punt ensemble: 8 builds, viability-weighted, slope-normalised  [punt.py]
  → fit delta (live blend − neutral blend)                         [live.py]
  → opponent bids (gen 2) → expected clearing price                [bids.py]
  → continuation frontier → WTP curve in price → zero crossing     [wtp.py]
  → MAX BID = min(crossing, feasibility cap)
  → expected surplus = max bid − expected clearing price           [live.py]
```

Everything above the dashed line is draft-state-independent and cached on the projection
file's mtime plus a settings version counter. Everything below recomputes on every pick.

**Live board at pick 0, current pool (428 players):** replacement rank 46, 142 clear
replacement, spendable budget $3,860, $17.82 per unit of VOR, feasibility cap $194, top
price $139 (Jokic), $121 (Gilgeous-Alexander), $117 (Wembanyama).

---

## 2. Projection input layer

**Source.** A hand-saved Hashtag Basketball "Rest of Season Projections" page, per-game
averages, with ESPN position/ADP mapping (the real auction runs on ESPN and eligibility
genuinely differs by provider). Parsed by header text, never by column index, because the
site's category checkboxes add and remove columns.

**No percentage is ever stored.** The schema holds `fgm/fga/ftm/fta` and derives FG%/FT% on
read. This is load-bearing: a player's effect on a *team's* aggregate percentage depends on
their attempt **volume**, not their rate. A 90% FT shooter at 2 FTA/game is roughly neutral;
the same shooter at 9 FTA/game is category-defining. Storing a rate would discard exactly
the information the category needs.

**Identity resolution** maps names to NBA person ids, with an alias file for the cases that
fail. Hashtag transliterates inconsistently — it keeps umlauts and drops other diacritics —
so matching is accent-folded.

**Manual overrides** (`overrides.json`) are the operator's final word and are applied last.
Field names are validated on both the file path and the direct-dict path; a typo that
silently does nothing is the worst failure mode on draft day.

**GP is not shrunk.** `GP_SHRINKAGE_ENABLED = False`. Hashtag's GP column is already a
forecast — they price in age, injury history and load management — so shrinking it again
double-counts the regression and flattens the durability spread the source is being paid
for. The fitted shrinkage weight (0.486) is retained for a source that supplies a
*historical* game count instead.

**Fouls (`pf`) are modelled, not sourced, and are currently inert.** No public system
projects fouls — Hashtag, DARKO and ESPN were all checked. `projections/pf.py` models
`pf/game = shrunk PF/36 × projected MPG / 36` from a committed rate table. It is kept and
maintained but nothing prices off it while the league scores nine categories. See §19.27.

---

## 3. Weekly moment model

The unit of the league is a **week**, so every value is a weekly moment, not a per-game one.

For a counting category with per-game rate `r`, a week is a random number of games each
contributing a quasi-Poisson draw:

```
E[week]   = E[G] · r
Var[week] = E[G] · φ_c · r  +  Var[G] · r²
```

`E[G]` and `Var[G]` come from a fitted games-per-week distribution — **GAMES_PER_WEEK =
3.28, GAMES_PER_WEEK_VAR = 0.592**, both fitted from a real season of (team, ISO-week) counts
— thinned by an availability argument `a`:

```
E[G_played]   = E[G] · a
Var[G_played] = Var[G] · a²  +  E[G] · a · (1 − a)
```

**Which `a` is passed is the whole point, and the two layers pass different ones.** The
**static** G-score layer passes `a = 1.0` — a generic *playing* week — and applies durability
once, afterwards, as `baseline_value = aggregate · (gp/82)`. The **live** layer passes the
real `a = gp/82`, because a projected roster needs expected production rather than
per-playing-week rates. Applying `a` in both places would punish low-GP players twice; that
is landmine 11, and `weekly_stats(availability=None)` is what keeps the static layer clean.
A reviewer reading §3 and §4 together has filed this as a double-count once already — see
§19.28 for the measurement that closes it.

The `Var[G] · r²` term **dominates** weekly variance for high-rate categories — schedule
density matters more than shooting variance for a 30-point scorer.

Note what this division of labour means: **the static seed has no per-player variance
channel at all.** `τ_c²` in §4 is a *pool average*, one scalar per category, so the G-score
denominator is identical for every player and a G-score is a plain affine rescaling of the
weekly mean. Durability reaches the static value through the mean only. Per-player weekly
variance — including the thinning term above, which peaks at `a = 0.5` — enters exactly once,
in the live layer's win probability. That is a deliberate split, not an oversight.

**Dispersions φ_c are FITTED**, as each player's within-season residual sum of squares around
*their own* mean rate, so between-player skill variance never enters:

```
pts 3.301   reb 1.490   ast 1.320   fg3m 1.201
stl 1.093   blk 1.128   tov 1.050   (pf 0.945, fgmi 1.207 — inert)
```

Note PTS came back far noisier than the literature-informed guess (3.30 against an assumed
2.0). That **flips the naive intuition** that high-volume categories are the most reliable
to win, and that ordering drives the entire punt calculus.

**Percentage categories** are modelled as `sum(makes)/sum(attempts)` over the lineup, and a
player's contribution enters through attempt volume. A first-order variance term for
schedule composition is included — see §19.13.

### 3a. Phase 14: the live layer carries a full covariance

Everything above still describes the **static** G-score layer. Since phase 14 the **live**
layer — every win probability, marginal value, trade and pickup delta — is computed from a
different object: each player's weekly box score (12 raw stats) as a mean vector and a
12×12 covariance, summed over the lineup, with categories derived from team totals by the
delta method and the matchup computed with categories correlated through one shared
factor (`winprob.matchup_grid`). Three measured defects drove it, on the live 20×7 league:

| defect | measured | fix |
|---|---|---|
| categories treated as independent in the DP | real joint spread **0.77×** the model's | one-factor conditional DP, Gauss–Hermite |
| projections treated as exact | carry-forward per-game sd PTS 3.5, correlated across stats; Hashtag keeps 0.68 of it | additive `E[G²]·Ω` term |
| missed games all zeros, iid | 70% of missed games in spells ≥ 4; 59% replaceable at a 2-game lag | Bernoulli long-absence mixture with a wire replacement |

Plus one the old fit could not see: per-game dispersion fitted on **weeks** comes out
5–25% above `DISPERSION` (games inside a week are correlated). Fitted constants live in
`backend/data/covariance_fit.json`; `docs/PLAN.md` phase 14 has the derivations and checks.

---

## 4. Static value: G-scores

A G-score is a Z-score that additionally discounts categories that swing week to week:

```
G_c(player) = (weekly_mean_c − anchor_mean_c) / sqrt(σ_c² + κ · τ_c²)
```

where `σ_c` is the *between-player* spread of weekly means and `τ_c` is the *within-player*
week-to-week noise. With `τ = 0` this reduces exactly to a Z-score; the test suite asserts
that identity. `κ = 2N/(2N−1)` with `N = contributors = 7`, so **κ = 14/13 ≈ 1.0769**, a
finite-team correction for the player contributing their own variance.

**The anchors are bootstrapped.** Pass 1 scores everyone against the full pool to get a
ranking; pass 2 re-derives the anchors from the top `REFERENCE_POOL_SIZE = 200` and rescores.
Scoring the full ~430-player pool against its own mean drags the "average player" down and
miscalibrates replacement badly — only ~45 of 582 cleared replacement instead of ~144. One
pass settles.

**Percentage impact uses a volume-weighted `p̄`**, which is forced rather than chosen:

```
Σ_q a_q (p_q − p̄) = Σ_q makes_q − p̄ · Σ_q attempts_q = 0   ⟺   p̄ = Σmakes/Σattempts
```

so the percentage G-scores need no centering term. A mean-of-percentages anchor breaks this
identity by many orders of magnitude; see §19.18.

**Availability is applied exactly once**, afterwards and linearly, as the live layer's
absence mixture carried into G units (§20.28):
`baseline_value = a·aggregate + (1−a)·[s·G_wire + (1−s)·G_empty]`, with `a = gp/82` and `s`
the fitted replaceable share (0.588). A full-health player is worth exactly his aggregate.
See §19.17 for why linear.

**`aggregate = Σ_c G_c` is the linearised seed**, following Rosenof's linearity result. It
is a sort key and a bootstrap, never the final live value. Its known defect — unbounded
charging of extreme single-category weakness — is §20.2.

---

## 5. Contributors, the lineup rule

`contributors = roster_spots = 7`. **Every rostered player contributes**, and under the
current rules that is exact. There is no bench: seven slots open daily and seven players
fill them, so nothing is ever sat and there is no lineup decision to model. A player
contributes on every day their real team plays, which is what §3's games-per-week model
already says.

**It was a measurement before it was a tautology, and the history is the reason to trust
it.** Under the previous rules — nine rostered against seven daily slots — an early build
read the cap as "the bottom two sit all week" and discarded **4.49% of roster VOR**. Measured
against the real 2026-27 NBA slate over 4,000 random rosters
(`backend/scripts/check_lineup.py`), the true cost was **0.92% of player-games and 0.20% of
roster VOR**, about **22× less**, because you sit your weakest *available* player and never
an average one. At 0.20% a congestion haircut sat an order of magnitude below the harness's
SEM of ~0.008, so none was added — the honest model of a 0.2% effect is zero. So
`contributors = roster_spots` was already the right answer at nine, and the daily cap it was
approximating has now gone away entirely.

It stays configurable because a league with more roster spots than daily slots would
genuinely lose something to the cap. Re-run `check_lineup.py` rather than guessing.

**What replaced it as the binding constraint is position.** Five minimums against seven
spots leaves two flex slots, where nine left four, and that tightening is where the roster
change actually shows up in the model — see §20.11 and §20.12.

---

## 6. Replacement level and VOR

Replacement level is **calibrated by search, per position**, not assumed. The rank at which
a position's replacement level sits is found by requiring that the number of players
clearing replacement league-wide equals `teams × roster_spots = 140`. Currently rank **46**,
with 142 clearing. (At 16 × 7 it was rank 37 with 115 clearing, and at 16 × 9 rank 47 with
145; the target is read from settings and the search re-runs, so this followed both the
roster change and the team change without a code edit.)

Reading `position_minimums` as demand puts replacement wildly off, which is why the search
exists. A player is measured against the **lowest** replacement level among the positions
they are eligible at.

`VOR = baseline_value − player_replacement_level`.

---

## 7. Market price and inflation

```
$/unit = spendable_budget / Σ(positive VOR)
market_price = VOR × $/unit
```

`spendable_budget = total_budget − (roster spots that must be filled at $1)` = $3,860 of
$4,000 currently, giving **$17.82 per unit of VOR**.

The **frozen** rate is computed once pre-draft and used forever by the imputation layer;
using the live rate there would be circular. The **live** rate recomputes as players leave
the pool and money leaves the room. The inflation ticker is their ratio: positive means the
room has been thrifty and talent is about to get expensive. It reads **exactly 0%** pre-draft
and a room paying par leaves it there — both asserted by tests.

---

## 8. Draft state

An **append-only event log**, fully re-derived on every read. A purchase is an event; an
edit mutates the value and leaves the key in place, so correcting "$34, not $43" does not
reorder the draft. Every mutation replays the whole log and re-checks the resulting state,
so a correction that would put a team over budget or past its roster spots comes back
refused with the domain layer's own sentence.

Rosters are keyed by team **name**, deliberately: a log you can read and correct by hand is
worth more than one full of surrogate keys. The cost is that renaming a team must move its
picks in one operation, or the next derivation refuses the whole draft.

---

## 9. Imputation — the structural core of the live layer

Every one of the 20 teams is projected to a **full 7-man roster** by filling empty slots
with real undrafted players priced at a sequential budget walk-down. A team that has spent
big gets cheaper stand-ins, because that money is genuinely gone.

This exists to prevent a specific class of bug. Evaluating win probability against
*actual* picks only makes every team look catastrophically incomplete early, every counting
category reads ~0% and turnovers ~100%, and the whole board becomes noise. Imputing both
sides is what makes pick-3 and pick-90 comparable.

Stand-ins are **real undrafted players**, never synthetic archetypes, and never someone
already bought. At $200 across 7 slots the pick-0 bodies run $1.77–$42.60, mean $28.09.

**At pick 0 all 20 projected teams are bitwise identical**, which is the property that makes
the neutral baseline exact (§11).

---

## 10. Model B — the marginal value of a player to *your* roster

The objective is **not** a linear sum of category win probabilities. It is the probability
of taking a **majority** of categories in a weekly matchup:

```
U(roster) = Σ_opponents w_opp · P(win ≥ 5 of 9 against that opponent)
```

Per-category win probability comes from a normal approximation on the difference of two
teams' weekly totals; the majority probability comes from a **Poisson-binomial DP** over the
per-category probabilities. Opponents are weighted by projected strength through a softmax
(`TOP_TEAM_WEIGHT_BETA = 1.5`) — you are playing a league, not an average.

The majority threshold is the single assumption that justifies the threshold objective over
a linear sum. It is also what makes the objective **composition-sensitive**: a roster that
wins five categories comfortably beats one that wins four by a mile and loses five narrowly,
and a linear sum cannot express that.

`marginal(player) = U(roster + player) − U(roster)`, evaluated against the strategy-consistent
projected roster, with the player displacing the weakest lineup member they beat.

---

## 11. The continuation frontier (what a max bid is computed against)

This replaced the previous "completion rule" and is the largest structural change in the
model's history. See §19.9 for what it replaced and why.

For a candidate at price `P`, the model must answer: *what roster do I end up with if I buy
him at `P`, and what if I don't?* That requires completing the roster under a budget
constraint, at every point on a price grid.

The frontier is built by choosing completions **for objective value** and then taking a
**running maximum over the budget grid**. That is monotone in remaining budget *by
construction* — any completion affordable at `B` is affordable at `B' > B` — which is a
feasible-set argument, not a smoothing step. It retires the isotonic/PAVA post-hoc fix
entirely (§19.8).

The gate: `check_continuation.py` sweeps $200 down to $40 in $5 steps and counts
non-monotone budget steps. Re-run at nine categories on 2026-09-22:

| completion rule | inversions | worst | objective at $200 | at $40 |
|---|---:|---:|---:|---:|
| nearest-price (the old rule) | 15 of 32 | +0.1244 | 0.396 | 0.047 |
| by `baseline_value` | 13 of 32 | +0.1101 | 0.390 | 0.142 |
| objective-greedy | 9 of 32 | +0.0542 | 0.514 | 0.155 |
| **frontier (implemented)** | **0 of 32** | **0.0000** | **0.514** | 0.152 |

Two things to read there. The frontier is exactly monotone, by construction rather than by
smoothing. And **objective-greedy alone is not enough** — it still inverts on 9 of 32 steps;
the running maximum is what closes it.

---

## 12. The punt ensemble

A "punt strategy" is a **subset of the categories you are contesting**. It reuses Model B
with the punted categories excluded — one `excluded_categories` argument, not a second
engine.

### The active menu (8 builds, filtered at call time)

```
Balanced, Punt FT%, Punt 3PM, Punt TO, Punt REB, Punt PTS, Punt FT%+TO, Punt FG%+AST
```

`Punt FG%` and `Punt AST` were removed on 2026-09-23 — 95% intervals entirely below zero
at nine categories and seven spots, §20.14. The entries that fail the menu's sd rule keep
their places, because their intervals straddle zero and §19.12's rule cuts both ways.

**Re-measured and re-curated at the live 20 × 7 on 2026-09-28 (§20.25).** Nothing shipped was
convicted, so nothing was removed. `Punt REB` was ADDED: second of eleven builds at
+0.0935 [+0.0600, +0.1270], the only non-menu build clearing both the CI and the sd rule,
against five shipped builds that score below it. Its paired A/B is delta-neutral
(+0.0003 [−0.0087, +0.0093]) so this is not a win-rate improvement — the table decides
membership and the A/B confirms it costs nothing. Also there: `Punt AST`'s removal is
confirmed at a second shape while **`Punt FG%`'s flipped sign** and is now off on the sd rule
rather than on conviction.

The menu in code is a **superset** carrying eleven-category entries (Punt PF, Punt FGMI,
Punt FG%+FGMI, Punt TO+PF) that are inert while those categories are unscored.
`active_menu()` filters by the live category set at call time.

**This filtering is not cosmetic.** A build conceding a category the league does not score
contests everything — it *is* Balanced under another name — and left in the menu it is a
duplicate that splits the viability softmax with Balanced, halving Balanced's blend weight
against a copy of itself and moving every price.

`Punt PTS` carries `incoherent_with=("fgmi",)`: it is coherent at nine and was measured
incoherent at eleven, and encoding the condition means neither direction of a future
category change can silently get it wrong.

Menu contents are a **named tuning knob**. `backend/scripts/check_punt_menu.py` re-measures
it under whatever the league currently scores.

### Two structural bugs this layer is designed around

**Current-roster punt fit is mechanically anti-punt.** Evaluating `P(≥5 of contested)` with
punted categories zeroed *at a fixed current roster* can only lower the number — zeroing
probabilities cannot raise a tail. So Balanced dominates every punt on that component,
always, and the standings drift instead of committing. The upside of punting exists only in
**future** picks. Roster fit is therefore evaluated at a strategy-consistent projected
**final** roster.

**Punt marginals deflate the blend's scale.** Conceding categories flattens the tail's
slope, so a punt strategy's marginals live on a systematically smaller scale. Blending them
raw drags the ensemble's level below the Balanced values every other team is priced with,
personal fit sits under 1 for nearly every player, and you underbid the whole board — in
simulation, a seat doing exactly this finished ~14th of 16 with $150 unspent. Each strategy's
marginals are therefore rescaled by `Balanced slope / strategy slope` before blending, which
equalises what an average stat bump is worth across builds while preserving each build's
relative player ordering. Normalisation factors are asserted to stay in a bounded band.

### Viability and blend weights

Three z-scored components: **roster fit** (0.70), **remaining supply** (0.15),
**contestedness** (0.15). `FIT + 2·REST = 1` is asserted.

The weighting is structural, not tuned. Roster fit is the only component that is a function
of *your* roster; supply and contestedness are near-identical for every team at a given
moment, so equal weighting lets two roster-agnostic signals outvote the one personalised
one. Concretely, TO's G-score correlates strongly negatively with the sum of every other
category's, so "remaining supply" for any TO-punting build is mechanically inflated on every
draft regardless of who has been picked. Validation was 4 hand-built rosters: equal
weighting put an obviously-wrong strategy at #1 for 2 of 4; this weighting got all 4 right.

Blend weights are a softmax on viability with a temperature annealed linearly in league-wide
fill fraction, `PUNT_TEMPERATURE_HIGH = 3.0 → PUNT_TEMPERATURE_LOW = 0.4`. **Both endpoints
are explicitly underived.** High temperature early means the blend is near-uniform — you do
not know your build yet — and low temperature late concentrates on the leading build(s).

### Why a weighted mean, and not the best build

The blend is **shaped like the first-order term of the correct functional**. If "which build
will I end up in" is a soft choice with temperature `T`, the right value is a smooth maximum:

```
LSE_β(base + Δ) − LSE_β(base) = Σ_s w_s Δ_s + (β/2)·Var_w(Δ) + O(Δ³),  β = 1/T
                                \____________/
                                 what the code resembles
```

The second-order term is exactly the strategy dispersion the board *displays* and
deliberately does not price (§19.15).

**The correspondence is an analogy, not a derivation, and the earlier wording overclaimed
it.** A literal LSE expansion requires `w_s = softmax(β · base_s)` over the *raw* build
utilities and `Δ_s` raw alongside them. The code does neither:

- `w_s = softmax(viability_s / T)` where `viability = 0.70·z(fit) + 0.15·z(supply) +
  0.15·z(contested)`. Only `fit` is a function of `base_s`, the z-scoring is an affine
  rescale fitted per board rather than the identity, and `supply` and `contested` have no
  place in the expansion at all.
- `Δ_s` is slope-normalised by `Balanced slope / strategy slope` before blending.

So the implemented object is a weighted mean **motivated** by the expansion, with two
empirically motivated corrections: the viability composite, which exists because raw fit
alone ranked an obviously-wrong build #1 on 2 of 4 hand-built rosters, and slope
normalisation, which exists because blending raw punt marginals underbids the whole board
(a seat doing exactly that finished ~14th of 16 with $150 unspent). Both are justified by what
they fix, not by the expansion. Either an explicitly transformed utility should be defined
whose LSE *is* this expression, or the LSE should be demoted to what it actually is here —
the reason a weighted mean rather than a max is the right *shape*. §19.1 is the measurement
that rules out the max; nothing yet rules in these specific weights.

---

## 13. Fit delta and the two highlights

`fit_delta = live blend − neutral blend`, where the neutral baseline is the same machinery
evaluated at the symmetric pick-0 state. At pick 0 the two are the same array, so **fit
delta is exactly 0 for every candidate** — not approximately, exactly.

Two highlights, **never blended**:

- A **star** means your build has made this player worth more to you than their raw ranking
  (top decile of positive fit deltas among visible rows).
- A **green tint** means expected surplus covers at least one legal auction increment.

A row that is both is the strongest thing on the board, and collapsing them into one number
would destroy exactly that.

**Three zeroes that render identically and mean different things** are separated by a
`value_note`, at pick 0 over 428 rows:

| note | rows | meaning |
|---|---:|---|
| `no_lineup_gain` | 339 | worse than the weakest body the budget already buys |
| `None` | 79 | an ordinary value |
| `already_there` | 9 | in your projected roster; buying him changes nothing |
| `builds_disagree` | 1 | the mean cancelled; the builds did not agree |

A **Spread** column shows `strategy_sensitivity = sqrt(Σ_s w_s (Δ_s − Δ̄)²)`, the
weight-weighted SD of the per-build marginal. Only `builds_disagree` is coloured, because it
is the only case where the displayed number is *misleading* rather than merely uninformative.

---

## 14. Opponent bids (generation 2) and expected clearing

Opponent willingness is modelled by fitting, **over a whole board**, a single pooled
exchange rate λ from each opponent's remaining budget and remaining need, then pricing every
candidate through it. **λ must be pooled** — fitting per player degenerates into a
generation-1 model that simply re-reads market price and adds noise, which is measurably
catastrophic (§19.6).

`expected_clearing_price = strongest modelled opponent bid + one auction increment`.

This is displayed as its own column. It is **not** a cap on your own valuation — see §19.5.

---

## 15. The willingness-to-pay curve and the max bid

For each candidate, the model sweeps price over a grid — **one sample per whole dollar of
the feasibility cap**, because that is the resolution a bid is denominated in (§20.8) — and
computes

```
wtp(P) = P(win | roster + candidate, budget − P) − P(win | roster, budget)
```

using the continuation frontier of §11 on both sides. The **zero crossing** is the walk-away
price: the price at which the candidate stops being worth it to you.

```
MAX BID = min(zero crossing, feasibility cap)
```

The feasibility cap is what you can actually spend and still fill your roster ($194 at pick
0). The opponent ceiling is **not** applied here.

**A collapsed curve is not a valuation of zero.** If the curve is already at or below zero
at `P = $0`, the lookahead returned *no signal*. Those render **blank**, never "$0" — at
pick 0 that is **51 of 142** curves at 20 × 7, against 48 of 145 at nine spots; §20.20 and
§20.21 are why it moved. Phase 8 measured the cost of reading those as
valuations: a seat that does bids nothing on 57% of lots, leaves $56 of $200 unspent and
loses by 0.038 of win rate at N=200. A genuinely *low* walk-away ($3 on a $40 player) is
real signal and still prints, because that one means "trap for your build".

---

## 16. What updates after each pick — and what deliberately does not

**Updates:** draft state, all 16 imputed rosters, every marginal, the punt standings and
blend weights, fit delta, the live exchange rate and inflation, opponent budgets and λ,
every WTP curve.

**Does not update:** G-scores, replacement level, VOR, `market_price`, the frozen exchange
rate. These are the *static seed*. Recomputing them mid-draft would make the board's
reference frame move under the operator, and the imputation layer's conversions would become
circular.

---

## 17. Constants, by provenance

`backend/fbb/constants.py` groups every constant into four tiers, and the separation is
load-bearing: a full sweep of every GUESS constant produced nothing but confidence intervals
straddling zero, so tuning them against under-powered noise is indistinguishable from
placebo.

- **FITTED** — `GAMES_PER_WEEK 3.28`, `GAMES_PER_WEEK_VAR 0.592`, the seven `DISPERSION`
  values, `PF_RATE_SHRINKAGE 0.747`, `GP_SHRINKAGE_WEIGHT 0.486`. Refit from data or leave
  alone.
- **STRUCTURAL** — `REFERENCE_POOL_SIZE 200`,
  `GP_SHRINKAGE_ENABLED False`, `GAMES_IN_SEASON 82`. Changing these changes what the model
  *means*.
- **EXPERIMENT** — `VIABILITY_FIT_WEIGHT 0.70` / `VIABILITY_REST_WEIGHT 0.15`. Real but
  narrow evidence (4 hand-built rosters); it justifies keeping them, not treating them as
  fitted.
- **GUESS** — `TOP_TEAM_WEIGHT_BETA 1.5`, `PUNT_TEMPERATURE_HIGH/LOW 3.0/0.4`,
  `END_STATE_AFFORDABILITY_TOLERANCE 1.15`, `OPPONENT_FIT_MARGIN 1.0`,
  `STRATEGY_FIT_THRESHOLD 0.03`, `MIN_PICKS_FOR_INFERENCE 3`, `FIT_DELTA_STAR_PERCENTILE
  0.90`, `MIN_WEEKS_FOR_EMPIRICAL_TAU 8`. Every one is an open knob and none has ever shown
  a significant effect.

Two constants are **dead and kept as markers**: `N_CONTRIBUTORS = 7` (nothing reads it; the
live value is 9 from settings) and `MATCHUP_CATEGORIES_TO_WIN = 5` (replaced by a derived
property; see §19.26).

---

## 18. The self-play harness, and what it currently measures

**Design.** 15 price-taking bots with persistent per-player tastes, paired seeds (common
random numbers across four separate RNG streams), N = 200. The same seed drives one draft
with the engine in the seat and one with a bot there; the difference is the measurement.

**An independent resample scorer** shares no variance model with the engine: real
player-weeks drawn from real game logs, donor weeks rescaled so expected production *is* the
projection. This is what stops the engine being graded by its own assumptions.

### Current result — N=200 paired, nine categories, **seven roster spots**, 2026-09-23

Re-measured after the roster shrank, which is what §20.13 said had to happen before any
number here could be quoted. Three N=200 runs now share these 200 seeds: one on each side of
§20.7's frontier fix, and one on the far side of §20.8's dollar-resolved price grid. The
rightmost column is the shipped engine.

| | eleven | nine spots | 9-pt grid, 9 builds | $1 grid, 9 builds | **$1 grid, 7 builds (current)** |
|---|---:|---:|---:|---:|---:|
| resample delta | +0.0158 | +0.1461 | +0.0790 | +0.0765 | **+0.0879** |
| 95% CI | [+0.0015, +0.0301] | [+0.1301, +0.1621] | [+0.0676, +0.0905] | [+0.0653, +0.0877] | **[+0.0764, +0.0994]** |
| parametric delta | +0.0136 | +0.1649 | +0.0902 | +0.0876 | **+0.0991** |
| beat own control | 56% | 92% | 84% | 79% | **85%** |
| mean rank | 7.7/16 | 2.1/16 | 3.4/16 | 3.5/16 | **2.7/16** |
| dead last | 5 of 200 | 0 of 200 | 0 of 200 | 0 of 200 | **0 of 200** |
| spend | $200 (min $193) | $195 (min $152) | $198 (min $183) | $198 (min $182) | **$197 (min $142)** |
| legal starting five | 41% (control 68%) | 89% (control 96%) | 84% (control 86%) | 81% (control 86%) | **76%** (control 86%) |

⚠️ **THE LEAGUE IS NO LONGER 16 × 7, SO THIS TABLE IS NOT THE LIVE COLUMN.** On 2026-09-24
the team count went to 20 and the roster stayed at seven. §20.23 re-measures the shipped
engine at the live **20 × 7**: **+0.1238 resample, 95% CI [+0.1093, +0.1383]**, rank 2.77/20,
beat its own control in 90% of drafts, legal five 76% against a control of 83%. The table
above is kept in full because the two A/Bs in it are on one set of 200 seeds at one league
shape, which is the only way they are readable — but quote §20.23 for what the board does
now. §20.20's +0.1380 is a third shape (20 × 8) that was measured while it was expected and
never adopted. **None of the three is differenceable against another**, for §20.13's reason.

The last three columns are two A/Bs on the same 200 seeds, not re-measurements. The
dollar-resolved price grid was **−0.0025, 95% CI [−0.0119, +0.0069]** (§20.8) and the
seven-build menu was **+0.0114, 95% CI [+0.0023, +0.0206]** (§20.14) — the second is the
only change in this sequence to move the outcome at all. Quote the rightmost column; it is
the one the shipped board produces. **Read the bottom two rows with it**: the menu edit cost
a significantly worse spend tail and 5 points of legality, and §20.18 is that entry.

**THE EDGE ROUGHLY HALVED WHEN THE ROSTER SHRANK, and that is the headline.** +0.1461 was
not wrong, it was a measurement of a different league — and §20.13 was right that quoting it
was indefensible. Seven spots against sixteen teams leaves 112 rostered players instead of
144, so the pool is shallower, the field's rosters are stronger relative to replacement, and
there is less room for the engine's advantage to compound. Mean rank moves 2.1 → 3.4.
*(That comparison is the roster change alone, which is what it is for. §20.14's menu edit
has since recovered part of the gap: the shipped arm reads +0.0879 at rank 2.7.)*

**The engine is still decisively better than a price-taking bot**, on a 95% interval nowhere
near zero, in 85% of paired trials, and it is never last.

**Budget passivity (§20.1) did not survive the roster change either, and the fix is not why.**
*(Two later changes moved that tail in opposite directions and the net is negative: the
dollar-resolved grid took drafts under $190 from 11 → 6 on +$0.89 (§20.8), and the
seven-build menu took them back to 11 on −$1.17 with a $142 minimum (§20.18). Both
intervals exclude zero.)*
`corr(spend, delta)` is **−0.029** at seven spots measured on the UNFIXED engine, against
+0.210 at nine. It was already gone before §20.7's fix landed. Only 11 of 200 drafts spend
under $190 and they return +0.0760 against +0.0798 for the rest — a gap of 0.004 where nine
spots showed 0.057. §20.1 was a nine-spot phenomenon.

**The engine is now decisively better than a price-taking bot.** It was *worse* than one at
nine categories in phase 8 (−0.0381), and marginally better at eleven. The intervening work
is S1 (the continuation frontier), S2 (removing the opponent ceiling), S3 (the lineup rule)
and S4 (the percentage variance term).

**Wider edges do not explain it.** Win-probability spread is sd 0.221 over nine categories
against 0.155 over eleven, so edges here are ~43% wider. Normalising: **0.10** of achievable
spread at eleven against **0.66** at nine — still a factor of 6.5.

**Where the edge comes from.** The simulated room overpays for stars: clearing over market
runs median **1.41×** on the first ten lots, 1.37× on lots 10–30, 1.27× on 30–70 and
**0.84×** on lots 70–144. The engine's bid/market sits at a median of 0.33. Any "the engine
will not buy stars" finding must be read against that 1.41, not against the board.

### Harness limitations, stated rather than buried

- **The bots are a market, not adversaries.** Losing to them is a real finding; beating them
  is weaker evidence than it looks. *Partly closed 2026-09-23 (§20.19):* the engine has now
  been measured in seven differentiated rooms, and the edge is **+0.0844 [+0.0692, +0.0996]**
  against fifteen opponents who bid the model's own prices with no stars premium — against
  +0.0854 in the price-taking room. It survives the hardest market that could be built out
  of non-planning opponents. It has still never faced one that plans a budget or bids to
  deny a rival.
- **Positional legality is not scored.** At seven spots the shipped engine fields a legal
  five in **76%** of drafts against the control's 86%. It has drifted down across two
  consecutive A/Bs — 84% → 81% → 76% — on paired differences that both straddle zero
  (§20.8, §20.18), so the trend is suggestive and not established. Both sides got worse when
  the roster shrank, which is §20.12's 18.8% arriving in the harness. **And it reverses when
  the roster grows: at eight spots the engine reads 88% against its control's 89%, and the
  deficit is gone** (§20.20), so the gap is a function of how many flex slots sit behind the
  five minimums rather than something the engine is doing wrong. At nine spots the figures were 89%
  against 96%, and the illegal rosters scored slightly *better* (+0.1560, n=22, against
  +0.1448, n=178), so a sliver of the delta is still paid in a currency the harness does not
  collect.
- Players are resampled independently, so a league-wide light-schedule week is not
  reproduced.
- **SEM is ~0.008**, so any change worth less than ~0.02 of win rate is not detectable at
  N=200.
- The room's overpayment for stars means the break-even price of a star is **not answerable
  with this harness** — three separate attempts failed structurally, not for want of samples
  (§19.19).

---

## 19. Considered, tested, and discarded

This is the section most likely to save a reviewer time. Each entry says what was proposed,
how it was measured, and what came back.

### Rejected on measurement

**19.1 — Price each player at their BEST punt build (`max_s Δ`).**
*Proposal:* value a player at their maximum marginal across builds, since that is what they
are worth if you commit to their best build.
*Method:* 96 picks on the real board, compared against the decision-theoretic object
`E[max_s U(roster+p,s)] − E[max_s U(roster,s)]`.
*Result:* `max_s Δ` overstates by **322% on average** and is an upper bound on *every single*
candidate. Rank correlation with the true object **0.863** against the current blend's
**0.965**; mean rank gap 9.1 places against 4.8.
*Why:* it credits a player with the full improvement under their best build while ignoring
that you could have switched to that build *without* them and banked part of it. Pricing off
it would systematically overbid the whole board — the one failure mode a draft cannot
absorb. **The current blend is already much closer to the right answer than the proposed
replacement.**

**19.2 — The "draft bigs, punt the guard categories" build.**
*Proposal:* the natural reading of the eleven-category findings was that centres were the
only group that gained, so load up on low-foul bigs and punt 3PM/FT%/AST.
*Method:* greedy contested-G-score builds scored on real joint weekly outcomes against 16
league-average opponents.
*Result:* the **worst** build measured, **−0.252** against Balanced. Two reasons, and the
second is the interesting one: (a) it is illegal — the optimiser wants 7 centres and the cap
is 3 eligible; (b) the build fights itself, conceding three categories specifically to load
up on bigs and then still having to contest PF, the one category bigs are structurally worst
at. Conceding three categories to win a set containing your own archetype's weakest is
incoherent, and −0.252 is that incoherence being priced.

**19.3 — `--policy additive`: bid your own generation-2 number.**
*Result:* **−0.329** delta, dead last in **175 of 200** drafts. Closed off. The mechanism is
the pooled-λ argument in §14 — an additive per-player bid degenerates into re-reading market
price with noise.

**19.4 — The top-7 contributor rule.**
*Proposal (original):* 7 daily slots of a 9-man roster means the bottom 2 sit all week.
*Method:* 4,000 random rosters against the real 2026-27 NBA slate (`check_lineup.py`).
*Result:* the real cost of the daily cap is **0.92% of player-games and 0.20% of roster
VOR**. The old rule discarded **4.49%**, about **22× too much**, and zeroed 88% of the board.
Changed to `contributors = 9`. No congestion haircut was added, because 0.20% is an order of
magnitude below the harness's SEM and the honest model of a 0.2% effect is zero.

**19.5 — The opponent ceiling on `max_bid`.**
*Proposal (original):* cap your walk-away price by what you think others will pay.
*Result:* it sat below the crossing on 12.3% of lots and dropping it moved the delta from
−0.0381 to **−0.0180** (+0.020, measured) with the dead-last tail falling 21 → 12 of 200.
Capping your own valuation by your model of what others will pay loses every lot that model
underrates. Removed; the quantity survives as the displayed `expected_clearing_price`.
*Knock-on:* `BARGAIN_HIGHLIGHT_MIN = $3` existed **only** because the ceiling mechanically
returned `market + $1` on every player you out-valued, producing ~140 phantom bargains.
Removing the ceiling killed the artifact (0 of 145 walk-aways equal `market + $1`, previously
101 of 145) and the $3 threshold lost its justification. It was **re-derived**, not
inherited: green now means surplus covers one legal increment, read from `min_bid`.

**19.6 — Generation-1 opponent modelling (per-player λ).**
*Result:* degenerates into re-reading `market_price` and adding noise. λ must be pooled over
a board. Asserted by a test, because it is an easy regression to reintroduce.

**19.7 — The "selection-slack asymmetry".**
*Claim (phase 5):* the base state fills 9 and discards 2 while the alternative fills 8 and
discards 1, creating an asymmetric slot penalty.
*Method:* direct measurement in phase 11 (M3).
*Result:* **false, and phase 5's own wording is withdrawn.** Both states hold nine players,
contribute seven and discard two; slot scarcity was modelled correctly all along. A
reviewer's advice "do not remove the slot-consumption penalty" was right in spirit but there
was no penalty to remove. Classified as a *documentation* error, not a modelling one.

**19.8 — Isotonic regression / PAVA to enforce WTP monotonicity.**
*Proposal:* the continuation value was non-monotone in budget, so project it onto the
monotone cone.
*Result:* **retired entirely.** S1's frontier is monotone *by construction* via a
feasible-set argument (any completion affordable at `B` is affordable at `B' > B`), so a
post-hoc smoothing step is treating a symptom. The isotonic tests were retired with it.

**19.9 — The nearest-price completion rule.**
*Claim (original):* complete the roster with players whose prices match the remaining budget.
*Method:* phase 12's M8, sweeping budget on the real board.
*Result:* **this was the largest single defect in the model.** Nearest-price completion is
badly suboptimal — at eleven categories, objective **0.500 against 0.659** for an
objective-greedy completion at the same budget, widening to **0.337 against 0.584** at $100.
Worse, the threshold objective is acutely sensitive to category *composition*, and a
price-matched completion's composition jumps discontinuously as the budget moves: **17 of 32
budget steps rose**, worst +0.146 — twice the best single punt then available.

Re-run at nine categories (§11's table) it reproduces: **15 of 32** inversions, worst
+0.1244, and objective 0.396 at $200 against the frontier's 0.514. Replaced by §11's
frontier.

**19.10 — Completing the roster by `baseline_value` instead.**
*Result:* buys almost nothing — objective **0.519** against nearest-price's 0.500 and the
objective-greedy 0.659. A linear G-score aggregate does not optimise a composition-sensitive
tail probability, which is the same defect as §20.2 arriving from another direction.

**19.11 — Fixing the WTP curve by tuning `GRID_POINTS`.**
*Result:* rejected. The grid was never the problem; the continuation value was incoherent.
Raising resolution would have made a wrong function smoother.
*Still correct, and superseded on a question it was not asked (§20.8, 2026-09-23).* That
verdict was about a knob that then did two jobs, in an architecture where the frontier was
wrong. The frontier is now coherent, and the knob has been split. Neither half is "tuned":
price resolution is now derived from the dollar, and option supply is measured and
deliberately left at 9.

**19.12 — Tuning the GUESS constants.**
*Method:* full sweep at N=10 per configuration, plus a later second attempt.
*Result:* **every 95% CI straddled zero.** All eight are frozen. Section 12's rule — nothing
moves on an interval straddling zero — has now survived two attempts to find a knob worth
turning.

**19.13 — The percentage schedule-composition variance term (kept, but its falsification
failed).**
*Proposal:* the justification for omitting schedule variance on percentage categories —
makes and attempts move together, so it cancels — is valid for one player's own percentage
and **false for a team ratio over heterogeneous shooters**.
*Method:* first-order term on the real projected lineup, then an N=200 A/B with the term
zeroed in both the engine and the parametric scorer.
*Result:* the variance is real and sizeable (FG% +10.1%, FT% **+17.4%** — FT% is worse
because FT shooters are far more heterogeneous). But the A/B moved the resample delta by
**+0.0012, 95% CI [−0.0091, +0.0115]** — it straddles zero. The two arms bought the **same
nine players in only 25 of 200 drafts**, so the term changes *what the engine buys* in seven
drafts out of eight and changes the *outcome* in none.
*Decision:* **kept.** It is a correct variance that was genuinely missing, it cancels exactly
for identical shooters (2.8e-14), and §12's rule runs in both directions — nothing moves on
an interval straddling zero, and that includes deleting something.

**19.14 — `Punt REB` on the menu.**
*Result:* it has topped the punt table **three times** — at nine categories before the
eleven-category change, at eleven, and at nine again afterwards under a different instrument
(+0.1249, sd 0.0295). Three replications across two category counts is what makes it a
property of **this pool's rebounding depth** rather than a finding about any rule. Kept off
the menu; a slot for it would dress up a pool artefact as a strategy.

**19.15 — Pricing strategy dispersion as a premium.**
*Proposal:* reward players who stay useful across many builds, since flexibility has option
value.
*Result:* the instinct is right and it is exactly the second-order term of the LSE expansion
in §12 — but §19.1 already measured what happens when strategy dispersion is turned into a
price. Dispersion is **displayed** as a Spread column and deliberately **never priced**.

**19.16 — Tuning `BARGAIN_HIGHLIGHT_MIN` against a snapshot.**
*Result:* rejected on principle after §19.5. The threshold was re-derived from `min_bid`
rather than re-tuned; the broad resulting signal (121 of 145 rows green) is an honest display
verdict, not a reason to fit another threshold to one board.

**19.17 — `sqrt()` durability in the static layer.**
*Result:* removed. The static layer used `sqrt(availability)` while the live layer used it
linearly; the two then disagreed exactly at fragile stars, producing a **phantom positive
fit-delta on injury-prone players**. Noise-damping belongs in the input (GP shrinkage), not
the output. Linear in both. (`DURABILITY_EXPONENT` itself is gone since §20.28: the
static layer's durability is now the live layer's mixture, which is linear by construction.)

**19.18 — A mean-of-percentages anchor.**
*Result:* rejected; it breaks the centering identity in §4 by more than six orders of
magnitude. The test suite asserts the *gap* between the two rather than an absolute figure,
so nobody can "simplify" `p̄` into a plain average later.

**19.19 — Measuring a star's true break-even price in the harness.**
*Method:* three separate attempts.
*Result:* **all three failed, structurally rather than for want of samples.** Once the
fifteen opponents hold the expensive players, your seat's budget never binds, so the price of
Jokic stops affecting which other players you can buy and the sweep goes flat. A greedy fill
instead jumps between discrete rosters and produces a non-monotone curve ($80 beating $60,
$165 beating $150). The honest statement is that a star's break-even price is **unmeasured**,
not confirmed.

**19.20 — Comparing two harness runs across a rule change.**
*Result:* `compare_harness.py` will difference the nine- and eleven-category runs seed by
seed — both used seeds 0–199 — and print `+0.1298, 95% CI [+0.1175, +0.1421], significant`.
That conflates *how much better the engine got* with *how much more there is to win*.
**Its own safety check does not catch this**, which is the part worth knowing: the check is
"the control seat must difference to ~0", it reads **−0.0005**, and it is **vacuous** — the
control is a price-taking bot in a room of price-taking bots, so the field is symmetric and
its win rate is pinned near 0.50 under *any* category set. A statistic that is 0.50 by
construction in both arms cannot detect that the ruler moved. The summary now records its
league and the script refuses a category mismatch.

**19.21 — Two strategy chips on the board row.**
*Result:* cut to one when eleven categories overflowed the table, restored when the columns
came back, then **reverted after looking at it**. Two chips fit — zero overflow — but they
fit by eating the PLAYER column ("Karl-Anth…", "Donovan …", "Cooper F…"), and what they buy
is near-redundant: the second chip is overwhelmingly `FT%+TO` beside `TO`, because a single
punt and the double punt containing it want the same players. Now a display judgement rather
than the width compromise it started as.

**19.22 — "Giannis is the problem" in the nine-category harness.**
*Observation:* he appears in three of the ten worst drafts, which fits the documented wart
that a linear aggregate over-charges his FT%.
*Method:* correlation over all 200 drafts.
*Result:* **the opposite.** Owned in **76 of 200** drafts at **+0.1741 against +0.1289**
without him. He shows up in the worst drafts because he shows up in 38% of all drafts.
Recorded because the story was good enough that someone will reach for it again.

### Deferred or blocked, with the reason

**19.23 — Separating intrinsic value from acquisition cost.**
*Verdict:* agree in principle, **blocked on data and on a circularity**. There is no
historical auction data in the repo. Worse, the harness's bots derive willingness *from*
`market_price`, so introducing a clearing-price model without changing the bots grades the
engine against its own assumption — and changing the bots makes the room something we
invented to match the model. Neither is a clean test.

**19.24 — Replacing `sum(G)` with a contextual static value.**
*Verdict:* partially agree, deferred. `E_R[U(R+p) − U(R)]` is circular in the current
architecture — a static value is needed to build the rosters `R` it is measured against — and
under the old lineup rule it was degenerate, with 88% of those marginals exactly zero. The
lineup fix (§19.4) removes the degeneracy, so the fixed point becomes reasonable to iterate
offline once per projection update. Revisit then.

**19.25 — Category covariance by MVN + quasi-Monte Carlo.**
*Status:* **demoted by the revert.** At eleven categories this was the largest measured
calibration error in the model: `pts`/`fgmi` correlate at −0.94 across team strengths, the DP
treats categories as independent trials, and adding duplicate coin flips pulled the tail
toward 0.5 — β moved from 0.90 to 1.13 because of those two columns specifically. They are
gone. At nine categories the DP's mean absolute independence error is 0.031 (against 0.015 at
eleven — note these are two different statistics and it is worth not confusing them), and the
estimated effect on win rate is ±0.02–0.03, at the edge of what N=200 can resolve.
*A correction owed:* an earlier version of this brief justified the concern with "PTS and
FGMI are ~94% anti-correlated". That is a **cross-player** correlation of G-scores; the DP's
assumption is about **weekly category outcomes conditional on two fixed rosters**, a
different object. The relevant evidence is the team-week measurement.

**19.26 — A hardcoded majority threshold.**
`MATCHUP_CATEGORIES_TO_WIN = 5` was correct for exactly as long as the league had nine
categories. At eleven it silently asks for a plurality instead of a majority and **nothing
errors** — it just misprices the whole board. Replaced by `get_settings().categories_to_win =
n // 2 + 1`, read at call time. The league then went 9 → 11 → 9 in five days: the hardcoded
value would have been silently right, then silently wrong, then silently right again.

**19.27 — Deleting the foul model after the revert.**
*Decision:* **kept, inert.** `projections/pf.py`, the committed rate table,
`DISPERSION["pf"]` and `DISPERSION["fgmi"]` all remain. They are FITTED numbers with a real
data fit behind them; rebuilding the table needs two seasons of gitignored logs plus a
network call; and the league changed its category set twice in five days. One thing did
change: a missing rate table is now fatal **only if `pf` is actually scored**, because
refusing to boot on draft night over an optional table for an unscored category is the exact
failure the "accelerator, never a dependency" rule exists to prevent.

### Raised in review and falsified

**19.28 — "Availability is applied twice" (§3 against §4).**
*Claim:* §3 folds `gp/82` into the weekly mean through expected games played, and §4 then
multiplies `aggregate` by `gp/82` again — a real static/live inconsistency if the code
matches the prose.
*Method:* halve one player's `gp` on the real pool and re-score; separately, ratio the live
weekly moments against the generic ones.
*Result:* **false, and it is the prose that was wrong.** Halving `gp` leaves `aggregate`
unchanged at a ratio of **1.000000** — exactly, because `score_pool` calls
`weekly_stats(availability=None)`, so every static G-score is computed at `a = 1.0`. The
`baseline_value` ratio is **0.500000**, exactly the availability ratio: linear, once. In the
live layer the weekly *mean* ratio is **0.87805 = a** exactly. The weekly *variance* ratio is
**1.1738**, above `a² = 0.7710`, and that gap is the thinning term `E[G]·a·(1−a)` doing its
job, not a second application — a player who misses a fifth of their games has genuinely
noisier weeks.
*Standing:* `test_gscore.py::test_durability_is_applied_once_and_linearly` and
`test_variance.py::test_availability_enters_the_mean_linearly` already asserted this; the
review found a documentation defect that the test suite had already fenced off in code.
§3 has been rewritten to name which layer passes which `a`.

**19.29 — "The punt blend is the first-order term of an LSE."**
*Claim:* the implemented weights come from a separate viability score and the marginals are
slope-normalised before blending, so the code is not literally the first-order term of an
LSE over the raw matchup utilities.
*Result:* **the claim is correct and the brief overclaimed.** `w_s = softmax(viability/T)`
with `viability = 0.70·z(fit) + 0.15·z(supply) + 0.15·z(contested)`; a literal expansion
needs `softmax(β·base_s)` over raw build utilities, and two of those three components are
not functions of `base_s` at all. Reclassified in §12 as an analogy with two empirically
motivated corrections. **No code changed** — both corrections are justified by the failures
they fix, and §19.1 independently rules out the alternative shape. This is a derivation
defect, in the same class as §19.7.

---

## 20. What is still known to be wrong

**20.1 — GONE AT SEVEN SPOTS, and the fix is not why.** *Re-measured 2026-09-23 on the
UNFIXED engine at seven roster spots: `corr(spend, delta)` = **−0.029**, against the +0.210
below. Only 11 of 200 drafts spend under $190, returning +0.0760 against +0.0798 for the
rest — a gap of 0.004 where nine spots showed 0.057. The symptom did not survive the roster
change, and it was already absent before §20.7's fix landed, so the fix cannot be credited
with it. Everything below is kept unedited as the nine-spot record, because it is what the
fix was aimed at and because §20.15's causal chain was built on it. The honest reading is
that §20.1 was a nine-spot phenomenon and §20.7 was a real defect found while chasing it.*

`corr(spend, delta)` moved from −0.088 at
eleven categories to **+0.210** at nine, on $195 mean spend with a $152 minimum. The 19
drafts spending $150–180 return +0.0942 at rank 4.1 against +0.1515 at rank 1.9 for the rest.
This is phase 8/9's diagnosis reappearing in miniature — not the same failure, but the same
direction. `corr($1 fills, delta) = −0.260` says it from the other end. **This is the single
sharpest open lead.**

Related: WTP collapse rose again — **33.9%** of crossings at $0 against 23.9% at eleven,
35.1% of bids submitted at $0. It is not costing what phase 9 measured, because the seat
still spends $195 and finishes 2.1/16, but the two numbers are plainly connected.

**The 33.9% is not one pathology, and `check_wtp_collapse.py` splits it.** A collapsed
curve has four possible causes and they want opposite fixes, so the script buckets them by
the Model B flags `live.py` already trusts for `value_note`. At pick 0, of 48 collapsed
curves out of 145 priced:

| bucket | n | meaning |
|---|---:|---|
| `inert` | 37 | cannot out-value the weakest body already projected — **correctly zero** |
| `slot-cost` | 11 | out-values it, and the frontier still finds no better roster |
| `standin` | 0 | already in the projected roster |
| `infeasible` | 0 | nothing affordable — a hard failure, and there are none |

So **77% of the pick-0 collapse is the model being right**: a roster spot is scarce and
those players cannot improve the nine at any price. Only 11 of 145 rows are ambiguous, and
`slot-cost` is not automatically a defect either — it is where the linear seed and the
composition-sensitive objective disagree, which is §20.2 arriving from another direction.
Mid-draft the split is worse (at seed 1, 62 of 70 `slot-cost` after one pick), so the
honest figure is "77% explained at pick 0, much less later", not a single number.

Do not read `WtpCurves.contributes` for this. It has been **dead since §19.4**: it asks
whether the candidate is in `top_contributors(roster, ...)`, and with
`contributors == roster_spots == 9` every member of a nine-man roster qualifies. It has
been unconditionally True ever since and separates nothing.

**20.2 — The linear aggregate over-charges extreme single-category weakness.** Giannis has
`G_ft% = −3.63` in a category whose pool spread is **0.44**. A linear sum charges all 3.63;
the threshold objective cannot lose a category more than once. Measured at nine categories:
board rank **24** ($36), true marginal rank **28 balanced** but **#5 under Punt FT%** and
**#5 under Punt FT%+TO**.

*This is much milder than it was at eleven categories*, where the board said #44/$22 against
a true #24 balanced and #3 under Punt FT%. And the display failure that made it actionable is
**gone**: Giannis now renders with an FT% chip and carries the **highest strategy sensitivity
on the board** — 0.0837 against a median of 0.0000, ahead of Jokic (0.0727) and Doncic
(0.0666) — so the screen says "this pick decides your build" where it used to say nothing. The remaining gap is the seed's, not the display's.

**20.3 — Price concentration is dead as a diagnosis, and that is worth noting as a
correction.** The previous brief's sharpest open lead was `corr(top-3 spend, delta) = −0.298`
— the seat buying three players in the sixties and filling with minimum bids. At nine
categories it is **+0.065**, i.e. nothing. It did not survive the category change.

**20.4 — Positional legality is still unscored**, and the residual still runs the wrong way
(§18).

**20.5 — The PF model is more minutes-coupled than reality** (inert, but recorded). Matched
on MPG band, `corr(PF/g, MPG)` runs 0.46–0.79 in the model against 0.28–0.60 in the data,
because shrunk PF/36 has sd 0.606 against a real 0.860. That is statistically correct — a
conditional expectation *should* have less spread — but it means the model would understate
how much fouls separate players if they were ever scored again.

**20.6 — `market_price` is a prediction about the ROOM, and the room is not running this
model.** Your leaguemates are looking at ESPN values. Treat the column as "what he is worth
under these rules", not "what he will cost".

**20.7 — FIXED 2026-09-22. The continuation frontier was not finding the maximum, and
§11's gate could not see it.** The diagnosis below is kept in full because §20.1, §20.9 and
the collapse rate were all readouts of it, and because the fix is a one-line argument that
only makes sense against the measurement that motivated it. **What changed, and the
evidence, is at the end of this entry.**

The frontier is a running maximum over a generated option set. `check_continuation.py`
asserts that the result is monotone in budget — which the running maximum guarantees by a
feasible-set argument, so **the gate passes by construction and has never been capable of
failing.** It says nothing about whether the maximum is any good.

It is not. §9's imputation roster is affordable at the same budget and therefore sits inside
the feasible set the frontier is maximising over, so the frontier should never score below
it. Measured by `check_wtp_collapse.py`:

| state | Balanced gap | blended gap (what ships) |
|---|---:|---:|
| pick 0, $200, 9 slots | **+0.01397** | **−0.02382** |
| 1 pick, $134, 8 slots (seed 1) | −0.06863 | −0.02791 |
| 3 picks, $46, 6 slots (seed 1) | −0.02591 | −0.00702 |

Pick 0 under Balanced is the only cell where the frontier wins — and it is the only cell
the gate measures. Everywhere else greedy construction loses to a sequential budget
walk-down that never consults the objective at all. The gap is a constant offset sitting
under every WTP curve at that state, and it is not a grid artefact: it is unchanged at 9,
17, 33 and 65 budget points.

**THE FIX, AND WHY IT IS SOUND RATHER THAN A TUNING.** `imputation_seeds` hands the
frontier two families of fixed-cost option it was not generating for itself: your own
projected roster — the literal roster `base_score` subtracts — and §9's sequential
walk-down rerun at every budget on the price grid. `wtp.py` has argued since phase 12's S3
that adding options can only raise a maximum and that fixed-cost additions leave the nested
feasible set untouched, so this cannot disturb §11's monotonicity, and the gate confirms it:
frontier still **0 of 32** inversions. The walk-down is not a better generator than greedy.
It is *differently* wrong, which is the only useful property a second generator has when
the first one is myopic and path-dependent through the per-slot budget split.

Measured at seven spots, sixteen teams, seed 1 — the three states §20.7 was diagnosed on:

| state | Balanced gap | blended gap (ships) | collapse |
|---|---:|---:|---:|
| pick 0 | −0.04226 → **+0.00000** | +0.07249 → +0.07249 | 8.9% → **6.2%** |
| 1 lot gone | −0.04225 → **+0.00000** | +0.07431 → +0.07431 | 8.1% → **6.3%** |
| 3 lots gone | −0.04168 → **+0.00000** | −0.01331 → **+0.00000** | 44.0% → **8.3%** |

**And it reproduces across §20.15's team sweep, which is the evidence that matters**,
because that sweep is where the mechanism was established at r = −0.883. Pick 0, seven
spots, blended objective:

| teams | gap before | gap after | collapse before | collapse after | suspect after |
|---:|---:|---:|---:|---:|---|
| 6 | −0.10276 | **+0.00000** | 93.3% | **24.4%** | 5 of 11 |
| 9 | −0.14659 | **+0.00000** | 96.9% | **12.3%** | 5 of 8 |
| 12 | −0.03744 | **+0.00000** | 25.9% | **1.2%** | 0 of 1 |
| 16 | +0.07249 | +0.07249 | 8.9% | **6.2%** | 4 of 7 |
| 20 | −0.09093 | **+0.00000** | 38.0% | **32.4%** | 43 of 46 |
| 24 | +0.07531 | +0.07531 | 6.4% | 6.4% | 1 of 11 |

Every negative gap is now exactly zero, and **the two counts that were already positive are
unchanged bitwise** — 16 and 24 teams are the cells where greedy already beat the
imputation, and the seeds are additions to a maximum, so they cannot move a winning answer.
That is the signature of an additive fix rather than a re-tuning, and it is the strongest
single piece of evidence that this is a search fix and not a model change.

**WHAT THE OPERATOR ACTUALLY SEES, which is less than the tables above suggest.** At the
shipped league — sixteen teams, pick 0, `GRID_POINTS = 9` — the continuation value `V(b)`
is *unchanged at every budget point*, because sixteen teams is one of the two cells where
greedy already beat §9's imputation. The median walk-away is unchanged at **$41.82** and
the mean moves $45.55 → $45.88. What moves is the median candidate's free marginal value,
**+0.04688 → +0.05399 (+15%)**, and the collapse rate, 8.9% → 6.2%. So the fix is felt in
the tail of the board rather than at the top of it: the players the board was pricing at
zero, at this league shape, and the players it was pricing at all, at the other five.

The cost is **+52% in the WTP layer** at pick 0 — 4.09s to 6.22s per refresh — for roughly
ten more options per family. That is the number to watch if `GRID_POINTS` is ever raised,
because the two multiply: at 33 points the same state goes 15.4s to 22.7s.

**THE A/B: IT IS DELTA-NEUTRAL, ON A TIGHT INTERVAL.** Two N=200 runs on the same 200 seeds,
one on each side of the fix, differenced seed by seed:

| | resample |
|---|---|
| unfixed minus fixed, engine seat | **+0.0006**, SEM 0.0026, 95% CI [−0.0045, +0.0056] |
| unfixed minus fixed, control seat | +0.0000 (identical, as it must be — bots never call `wtp.py`) |
| drafts where the two arms bought the same roster | 123 of 200 |

So the fix **changed the roster in 77 of 200 drafts and changed the outcome in none the
harness can resolve.** The paired SEM is 0.0026 against 0.0059 for either arm alone, so this
is a sharp null rather than an underpowered one: any effect is smaller than ±0.005.

Two things did move, both small. The engine's worst underspend goes **$147 → $183** and the
count of drafts finishing under $180 goes 2 → 0, which is §20.1's symptom in the tail rather
than in the correlation — on n=2, so suggestive at most. And mean spend goes $197 → $198.

**The case for keeping it is therefore soundness, not win rate**, and it should be read that
way. A maximum that loses to a point inside its own feasible set is a defect whatever the
scoreboard says; §21's invariants are all bugs that already happened rather than effects that
were measured. The board also prices 3 more of 112 rows above zero at the shipped league
shape, and prices a *majority* of the board above zero at several others — see the ablation
below, which is the part that matters if `teams` is ever edited.

**WHICH HALF OF THE SEEDING EARNS ITS COST.** The two families do different jobs at different
league shapes, and neither is redundant. Pick 0, collapse rate and median walk-away:

| league | off (pre-fix) | projected roster only | walk-down only | both (shipped) |
|---|---|---|---|---|
| 9 teams | 96.9%, $0.00 | **16.9%, $39.06** | 83.1%, $0.00 | 12.3%, $40.00 |
| 16 teams | 8.9%, $41.82 | 8.9%, $41.82 | **6.2%, $41.82** | 6.2%, $41.82 |
| 20 teams | 38.0%, $7.71 | **32.4%, $17.97** | 38.0%, $7.71 | 32.4%, $17.97 |
| seconds @ 16 | 2.73 | 2.69 | 3.91 | 3.96 |

The projected-roster seed is **free** — one extra option — and it is the entire rescue at the
catastrophic shapes, where the board was returning a $0.00 median walk-away on 97% of rows.
The walk-down family costs **all** of the +45% and helps only at sixteen teams. So if refresh
latency ever becomes the binding constraint, **the walk-down family is the part to cut**, and
cutting it costs 3 rows of 112 at the shipped shape and nothing else. It is kept because
sixteen teams is the shipped shape and those 3 rows are the only benefit there.

**What did NOT close, and it is the new sharpest lead: twenty teams.** The gap is zero and
the collapse is still 32.4%, 43 of 46 of it in the `slot-cost` bucket — the suspect one.
A zero gap says the frontier is no longer losing to §9; it does not say the frontier is
finding the *maximum*, and §20.15's r = −0.883 was a correlation across cells, not a proof
that the gap was the whole mechanism. At 20 teams it plainly is not. The successor to this
entry is therefore "greedy option supply is still thin at some league shapes", which is
**§20.8's** question — option supply into a maximisation — arriving from the direction
§20.15 thought it had ruled out as second order.

**20.8 — RESOLVED 2026-09-23. It was two effects wearing one knob, and separating them
found a bigger defect than the one being looked for.** `GRID_POINTS` set the price
resolution of the WTP curve *and*, through `budgets = budget_remaining - prices`, the
budget levels the continuation generators ran at. §22.1 named decoupling them as the
change to measure next. `wtp.py` now takes `grid_points` and `option_points` separately,
and the two halves turn out to have nothing in common: one is free and has no direction,
the other is expensive and only ever points up. The old coupled sweep was their sum, which
is why it came out non-monotone and could not attribute itself.

> **Every collapse figure and every dollar in this entry was measured on the NINE-BUILD
> menu, which §20.14 replaced the next day.** The tables are left exactly as they were
> taken — they are the record the reasoning below was built on — but the shipped board now
> reads 16.1% where these say 6.2%, and its median walk-away is $29.74 rather than $41.82.
> **§20.21 is the isolation, and it inverts this entry's shipping decision.**

**PRICE RESOLUTION IS FREE, AND THE SHIPPED NINE POINTS WERE BADLY WRONG PER ROW.** Held at
nine generation levels and swept alone, at pick 0, sixteen teams, seven spots:

| price samples | collapsed | median bid | mean bid | seconds |
|---:|---:|---:|---:|---:|
| **9 (was shipped)** | 6.2% | $41.82 | $45.88 | 4.02 |
| 17 | 6.2% | $37.84 | $45.00 | 4.02 |
| 33 | 6.2% | $43.17 | $46.80 | 4.02 |
| 65 | 6.2% | $42.80 | $47.19 | 4.05 |
| 129 | 6.2% | $42.62 | $47.05 | 4.05 |
| 257 | 6.2% | $42.53 | $46.84 | 4.07 |

**Collapse is exactly invariant, and structurally so**: a curve collapses when `raw[:, 0]`
is at or below zero, `prices[0]` is $0 at every resolution, so the collapse rate cannot
depend on this knob at all. The median wanders $37.84 to $43.17 with no direction and
settles by 65. And the whole column costs $0.05 of wall clock, because price samples only
add a masked max per candidate — they generate nothing.

That table is also the reason this sat undiagnosed. **The board-level summary was fine the
whole time and the individual rows were not.** Against a 1025-sample reference, same option
set:

| price samples | mean abs error | worst row | rows off > $1 | rows off > $5 |
|---:|---:|---:|---:|---:|
| **9** | **$5.33** | **$21.34** | **90 of 112** | **54 of 112** |
| 17 | $3.08 | $9.73 | 79 | 24 |
| 33 | $1.69 | $5.65 | 62 | 4 |
| 65 | $0.84 | $2.65 | 40 | 0 |
| 129 | $0.52 | $1.33 | 13 | 0 |
| 257 | $0.20 | $0.57 | 0 | 0 |

Josh Giddey read $49.52 against $70.86. Jayson Tatum $73.07 against $93.97. **Paul George
read $21.44 against $1.87** — the board inviting a bid of twenty-one dollars on a player
worth two. The errors are two-sided, so they cancel almost perfectly in the median, and the
collapse/median/mean table above shows a $0.71 discrepancy while half the board is wrong by
more than five dollars. An instrument reporting only aggregates could not have found this,
and the previous entry here reported only aggregates.

The mechanism is not subtle once stated. Nine samples across a ~$194 cap bracket the
crossing to about $24, and `zero_crossing` then draws a **straight line** across that
bracket. The frontier is not a line across $24 of price; it is a staircase that only moves
when another option becomes affordable, and this entry's own earlier measurement found
$30-wide plateaus in `V(b)`. Interpolating a staircase across a quarter of its plateau
width is the error above.

**FIXED, and the fix is a statement about the auction rather than a tuned number.** The
default is now `DOLLAR_RESOLVED`: one price sample per whole dollar of the feasibility cap,
computed from the cap at call time rather than from a constant, so it follows `budget` and
`roster_spots` without capturing either and shrinks by itself as the cap falls late in a
draft. Bids are whole dollars — `sim/seats.py` casts with `int()` and no auctioneer takes
cents — so there is nothing finer worth resolving and no interpolation error a bidder could
act on. At pick 0 that is 195 samples and 4.17s against 4.02s.

This is **not** the thing §19.12 forbids. That rule is against tuning a knob to a
win-rate sample whose interval straddles zero. This is a discretisation error measured
directly against a converged reference, deterministic, and repaired by sampling at the
resolution the answer is denominated in. It is kept on the same grounds §20.7 was: a board
that prints $21.44 where its own model says $1.87 is wrong whatever the scoreboard says.

**A/B'd, and it is delta-neutral.** N=200 paired on the same seeds as §20.7's pair, the
9-point arm being the `seeded_7spot` run §18 already carried. Resample, new minus old:
**−0.0025, SEM 0.0048, 95% CI [−0.0119, +0.0069]**. The control seat is **+0.0000** across
the arms, bitwise, which is the check that the design is sound — bots never call `wtp.py`.

It is a null on a knob that is anything but inert. The engine's bid **moved on 75.1% of
shared lots**, mean absolute move **$7.38**, largest $126, and only 8 of 200 drafts ended
with the same seven players. So this changed nearly every draft and changed no outcome, the
same shape §20.7's fix produced and for the same reason: the room is a price-taking market,
and being right about a walk-away price only pays when somebody contests it.

Two secondary effects, one significant and one not:

  * **The seat spends more, and the underspend tail halves.** Paired spend **+$0.89, 95% CI
    [+$0.24, +$1.53]** — small, but the interval excludes zero. Drafts finishing under $190
    fall **11 → 6**. That is §20.1's symptom in the tail, moving the right way, and it is
    the first thing to have moved it at seven spots.
  * **Legal starting five reads 81% against 84%**, paired difference −0.035, 95% CI
    [−0.105, +0.035]. That straddles zero and is noise at this N, but the point estimate
    points the wrong way and §20.12 is open, so it is recorded rather than rounded off. A
    finer price grid buys more expensive players, and position is the binding constraint at
    seven spots.

**OPTION SUPPLY IS THE EXPENSIVE ONE, IT IS REAL, AND IT DOES NOT CLOSE TWENTY TEAMS.**
Swept alone with the price grid held at nine, pick 0. `options` is `len(standin_pool)`, the
number of distinct players appearing in any generated completion:

| teams | knob | 9 | 17 | 33 | 65 | 129 |
|---|---|---:|---:|---:|---:|---:|
| **16** | collapsed | 6.2% | 5.4% | 3.6% | 3.6% | 3.6% |
| | median bid | $41.82 | $42.52 | $42.52 | $48.17 | $48.17 |
| | options / secs | 87 / 4.0 | 98 / 7.7 | 103 / 14.8 | 105 / 26.7 | 106 / 62.9 |
| **20** | collapsed | 32.4% | 32.4% | 32.4% | 26.1% | — |
| | median bid | $17.97 | $17.97 | $17.97 | $20.19 | — |
| **11** | collapsed | 43.0% | 39.2% | 39.2% | 39.2% | — |
| | median bid | $27.63 | $29.41 | $29.41 | $29.41 | — |
| **30** | collapsed | 40.5% | 40.5% | 40.5% | 30.5% | — |
| | median bid | $9.98 | $24.53 | $24.69 | $24.72 | — |

Every column moves the right way and the cost is linear in the knob — 4.0s to 62.9s at
sixteen teams for a knob that buys 19 extra players' worth of option supply. Thirty teams
is where it is worth most: the median walk-away goes **$9.98 to $24.53 for one doubling**,
which is the shape §20.15 flagged as having the most obviously broken median.

**Twenty teams is the answer §22.1 wanted and did not get.** That cell holds 32.4% collapse
flat across 9, 17 and 33 generation levels and only reaches 26.1% at 65, by which point a
refresh costs 56 seconds. So option supply is a genuine mechanism and it is **not** the
explanation for twenty teams; the suspect §22.1 named is confirmed as real and convicted of
something smaller than it was charged with. Whatever holds that cell at a third of its rows
collapsed on a baseline gap of exactly zero is still unidentified.

**NOT SHIPPED.** `OPTION_POINTS` stays at 9. Raising it to 33 costs +270% on a board refresh
for a 2.6-point collapse improvement at the shipped shape, and shipping it in the same
window as the dollar-resolved price grid would make both unattributable — the rule §20.14
was held to. The knob exists, it is named, and it is measured; raising it is a decision
with a stopwatch attached, and the honest order is to A/B the free change first.

*Superseded 2026-09-24 on the price, not the principle (§20.21).* "2.6 points of collapse"
was a nine-build number. On the board that ships, 17 levels alone buy **7.2 points** and
**$4.79 of median walk-away**, which is a different trade from the one declined here. The
last sentence still stands and is now the live instruction: **A/B it rather than edit it.**


**20.9 — EXPLAINED, and it was §20.7. A mid-draft state with 54% collapse and a $0 median
walk-away**, unchanged at every grid resolution from 9 to 129 (seed 1, one pick in, $134
left, 8 slots). Whatever was happening there was not the grid and not pick-0 behaviour, and
it was a sharper instance of §20.1 than pick 0 was.

It was the baseline offset. The seven-spot analogue of that state — seed 1, three lots
gone — was the one state of three carrying a **negative blended gap** (−0.01331), and the
one state of three with a catastrophic collapse rate (44.0%). Seeding the frontier took the
gap to zero and the collapse to 8.3% in the same step, which is what §20.15's r = −0.883
predicted would happen, and it is why the grid could never move it: a constant offset under
every curve does not care how finely the curve is sampled.

**20.10 — `position_maximums = {"C": 3}` is now stricter than the league rule, and
binding.** The league requires one of each main position and nothing else; `coverage`
checks exactly that, by bipartite matching. The centre cap is a GUESS-tier guard against
hoarding bigs who cannot play anywhere else, and it refuses rosters the league allows: C,
C, PF/C, PF/C, PG, SG, SF matches all five minimums and is perfectly legal, but counts four
players eligible at centre. At nine spots with four flex slots that was a corner case. At
seven, with two, it is a live one. Measured across eight simulated drafts, **zero** of the
illegal rosters were illegal because of the cap — every one failed the minimums matching —
so the cap is currently costing legality rather than protecting it. ~~Unresolved: it is a
real strategic guard, and removing it needs a measurement rather than an argument.~~

**RESOLVED 2026-09-29 by removal, and the resolution is a decision rather than a
measurement — which this entry should be read as recording, not as claiming.** The draft
concluded and the tool became a season-long H2H model, at which point the cap guards
nothing: it existed to stop a *drafting* seat hoarding bigs, and there is no drafting seat
any more. `position_maximums` is gone from settings, `validate_purchase` no longer takes a
position resolver at all, and with it went `positions_at_maximum`, `blocks_addition`, the
per-row `blocked_by` field, the `over_center_cap` lights and the auction's who-may-bid
filter. The minimums are untouched and remain advice.

**It moved one measured number, and only through the imputation.** The cap also fed
`slot_guidance.exclude`, which barred a team already holding three centres from imputing
any more. `test_fit_delta_steers_away_from_what_you_already_have` was reading that: its
"stockpile blockers" arm is three centres, so under the cap it completed all-guard against
a control arm free to take a big, and the rebounding gap the test attributed to roster
composition was substantially the gap between a completion *forbidden* to add a big and one
allowed to. Same board, same arms, across the change:

| | blk | reb | ast | pts |
|---|---:|---:|---:|---:|
| with cap | −0.356 | −0.308 | +0.405 | −0.088 |
| without | −0.265 | **+0.001** | +0.849 | +0.619 |

`blk` and `ast` survive and strengthen; `reb` is dropped from the test rather than
re-thresholded, because +0.001 is not a weaker claim than −0.308, it is no claim. This is
the same class of entry as §20.11.

**20.11 — Positional forcing now competes with category composition in the fit delta.**
With five minimums against seven spots, a roster three deep at one position has every
remaining pick forced. `test_fit_delta_steers_away_from_what_you_already_have` measures the
consequence: stockpiling three elite shot-blockers leaves four positions uncovered and four
picks left, so the swing partly measures which guard fills a mandatory slot rather than
which category is thin. Three of its four correlations survive unchanged (blk −0.356, reb
−0.308, ast +0.405); `pts` moved from +0.447 to −0.088 and is no longer asserted, because
points is the category most tightly bound to the guard/big archetype the forcing selects
on.

This is **not** a defect. The model is correctly pricing a constraint that got much tighter.
It is recorded because it changes how the board should be read: at seven spots a low fit
delta on a good player is often positional, not categorical, and the tool does not currently
say which.

**20.12 — Position minimums are still advisory, and the premise for that has expired.**
`validate_purchase` enforces position MAXIMUMS and leaves MINIMUMS as advice, on the stated
grounds that "a roster with no centre yet is mid-draft, not illegal" — a minimum can be
fixed by a later pick, a maximum cannot be unwound. That reasoning held with four flex
slots. With two it does not: a roster can reach a state where the uncovered positions
outnumber the picks remaining, and from there no sequence of purchases makes it legal.

Measured over eight simulated drafts (128 rosters):

| | roster_spots = 9 | roster_spots = 7 |
|---|---:|---:|
| legal completed rosters | 121/128 (94.5%) | **104/128 (81.2%)** |
| became unsalvageable mid-draft | 7 (5.5%) | **24 (18.8%)** |
| of those, doomed on the final pick | 6 of 7 | 22 of 24 |

The fix is cheap and well-defined, because `slot_guidance` **already computes the
condition** — it forces the issue inside imputation when `remaining_slots <=
len(uncovered)`. Nothing enforces it at the draft board. Refusing a purchase after which
`len(uncovered) > unfilled` would catch every case above, and since 22 of 24 happen on the
final pick, an alternative is always available at the moment of refusal. **Not implemented**:
turning a minimum into a refusal is a real change to what the app will let the operator
record, and §9.1's argument for keeping it advisory deserves to be overturned deliberately
rather than in passing.

**20.13 — Every empirical number in this brief predates the seven-man roster.** The harness
result (+0.1461), the collapse decomposition, §20.7's frontier gaps and §20.8's grid table
were all measured at nine spots. The structure survived the change — 370 tests pass, the
continuation gate passes, invariants 1 and 2 hold exactly — but the magnitudes did not:

| | nine spots | seven spots |
|---|---:|---:|
| replacement rank | 47 | **37** |
| players clearing replacement | 145 | **115** (target 112) |
| most expensive player | ~$108 | **~$148** |
| WTP collapse at pick 0 | 33.1% | **8.9%** |
| §20.7 frontier gap, Balanced | +0.014 | **−0.042** |
| §20.7 frontier gap, blended | −0.024 | **+0.072** |
| best punt build | Punt FT% +0.1249 | **Punt FT% +0.1405** |

Two things worth reading there. The board is **more top-heavy**: the same $3,200 chases 112
spots instead of 144, so a star costs about 37% more. And §20.7 reproduces with the signs
swapped — the frontier still loses to §9's imputation at some states, but now under the
Balanced objective rather than the blended one. That strengthens §20.7 rather than weakening
it: the defect is that greedy construction is unreliable, and which objective exposes it is
incidental.

**RESOLVED 2026-09-23. The harness has been re-run at seven spots**, twice — once on each
side of §20.7's fix, 200 paired trials each on the same seeds. The shipped engine returns
**+0.0790 resample, 95% CI [+0.0676, +0.0905]**, mean rank 3.4/16. So +0.1461 was indeed a
number about a league that no longer exists, and the real figure is roughly **half** of it.
§18 now carries the seven-spot column and the STALE banner is gone. The fix itself is
delta-neutral on a paired interval of ±0.005; see §20.7.

**EXTENDED 2026-09-25 — and the shape that went live is NOT the one §20.20 measured.**
On 2026-09-24 `settings.json` went from 16 teams to **20 teams, roster spots unchanged at
seven**. §20.20 had just measured 20 × **8** end to end as the expected shape. It is not the
adopted one, so §20.20's headline column describes a league that does not exist, and the
**20 × 7** columns inside its own two sweep tables are the live ones: 142 rows priced, 35.9%
collapsed, $14.19 across ranks 5–30, 132/160 legal completed rosters. Those four cells were
re-derived from the live pool on 2026-09-25 and reproduce exactly.

**THE DESCRIPTIVE SECTIONS NOW READ AT 20 × 7.** §0, §1, §4, §6, §7, §9 and §15: κ = 14/13,
replacement rank 46 with 142 clearing against a target of 140, spendable $3,860 of $4,000 at
$17.82 per unit of VOR, feasibility cap $194, imputation to a full 7-man roster, stand-ins
running $1.77–$42.60, and 51 of 142 pick-0 curves collapsed where §15 still said 48 of 145.
Several of those were **nine**-spot numbers that had outlived two league changes — κ = 18/17
and the $13.62 exchange rate were wrong before the team count ever moved.

**THE AUDIT MATTERED MORE THAN THE EDIT.** A second-opinion review read the stale κ, the
$3,056 budget and the $192 cap and asked whether they were *hardcoded values* rather than
stale prose — the right question, and the expensive one to get wrong. They are not. Every one
is derived from `get_settings()` at call time: κ in `settings.py`, the budget and rate in
`market.py`, the cap from `DraftState`. `N_CONTRIBUTORS = 7` in `constants.py` is the only
league-shaped literal left in the model layer and nothing reads it, which is why it is kept
and labelled dead. The prose had drifted; the code had not. Checked before anything was
edited, which is why this is a documentation commit and not a model commit. The reviewer also
derived κ = 14/13 for seven contributors independently, and that is now the shipped value.

**WHAT WAS DELIBERATELY NOT CHANGED, AND THIS IS THE RULE.** Nothing measured. §18's harness
columns, the nine-vs-seven table above, §20.14's punt measurements and §20.20's 20 × 8 run all
keep the league they were taken at. A derived quantity follows a settings edit; a measured
one does not, and relabelling one to match the current league is how a brief starts lying.
Two bare ranks in §12 and §13 went from "~14/16" to "~14th of 16" for 8e21cbc's reason.

**AND THE GAP THIS OPENED IS NOW CLOSED (§20.23).** There was no harness number at 20 × 7 —
the shipped +0.0879 was 16 × 7 and the +0.1380 was the unadopted 20 × 8. §20.15's sweep of
`teams` 6–30 found the board structurally invariant with replacement landing on
`teams × roster_spots` every time, which was the reason to expect the team count to be close
to free, but it measured invariants rather than win rate. The paired N=200 run has now been
done: **+0.1238, 95% CI [+0.1093, +0.1383]**.

**20.14 — The punt menu needs re-curating at seven spots.** `check_punt_menu.py` re-measured:

| build | vs balanced field | sd | on menu |
|---|---:|---:|---|
| Punt FT% | +0.1405 | 0.0272 | yes |
| Punt 3PM | +0.0918 | 0.0640 | yes |
| Punt FT%+TO | +0.0847 | 0.0270 | yes |
| Punt REB | +0.0710 | 0.0472 | — |
| Punt PTS | +0.0342 | 0.0607 | yes |
| Punt TO | +0.0153 | 0.0448 | yes |
| Punt FG%+AST | +0.0026 | 0.0151 | yes |
| Punt FG% | −0.0157 | 0.0311 | yes |
| Punt AST | −0.0264 | 0.0216 | yes |

By the script's own stated rule — a build earns a slot only if it beats the field by more
than its own sd — **five of the eight current menu members now fail**, two of them with a
negative point estimate.

**RE-MEASURED AT FULL PRECISION 2026-09-22, and the verdict survives.** The table above was
taken at the script's default of FOUR draft-position rotations, and the script's docstring
wrongly claimed the default was one rotation per build — so the menu was about to be
curated against an sd estimated from four numbers, which is the placebo §17 forbids. Re-run
at `--rotations 16 --weeks 4000`, every seat in a sixteen-team league measured exactly once
and the resample noise halved:

| build | vs balanced field | sd | sem | 95% CI | > sd | CI > 0 | on menu |
|---|---:|---:|---:|---|---|---|---|
| Punt FT% | +0.1234 | 0.0330 | 0.0085 | [+0.1067, +0.1402] | yes | yes | yes |
| Punt 3PM | +0.0842 | 0.0449 | 0.0116 | [+0.0614, +0.1069] | yes | yes | yes |
| Punt FT%+TO | +0.0670 | 0.0270 | 0.0070 | [+0.0533, +0.0806] | yes | yes | yes |
| Punt REB | +0.0601 | 0.0505 | 0.0130 | [+0.0346, +0.0857] | yes | yes | — |
| Punt STL | +0.0233 | 0.0633 | 0.0163 | [−0.0088, +0.0553] | no | no | — |
| Punt PTS | +0.0169 | 0.0364 | 0.0094 | [−0.0015, +0.0353] | no | no | yes |
| Punt TO | +0.0087 | 0.0427 | 0.0110 | [−0.0129, +0.0303] | no | no | yes |
| Punt FG%+AST | −0.0015 | 0.0202 | 0.0052 | [−0.0117, +0.0087] | no | no | yes |
| Punt BLK | −0.0103 | 0.0623 | 0.0161 | [−0.0418, +0.0212] | no | no | — |
| Punt FG% | −0.0183 | 0.0301 | 0.0078 | [−0.0335, −0.0030] | no | no | yes |
| Punt AST | −0.0296 | 0.0286 | 0.0074 | [−0.0441, −0.0151] | no | no | yes |

**The two rules now agree on every row**, which they did not at four rotations, and that
agreement is the result. The same five builds fail, and the case against two of them has
hardened from "negative point estimate" to **a 95% interval entirely below zero**: `Punt
FG%` and `Punt AST` are not ambiguous entries, they are builds that lose to Balanced
robustly across every draft position.

One correction to the entry above: §12's duplicate-Balanced argument is about a build that
*contests every scored category*, which is Balanced under another name and mechanically
halves Balanced's softmax weight. A build that merely *performs* like Balanced is not that
— it concedes a real category and selects genuinely different players. The cost of carrying
it is the weaker one: finite softmax mass diluted away from builds that pay. Real, but not
the mechanism §12 describes, and the distinction matters because only the first one is a bug.

**ACTED ON 2026-09-23.** `Punt FG%` and `Punt AST` are removed from `STRATEGIES`. The two
with intervals entirely below zero, and only those two: `Punt PTS`, `Punt TO` and
`Punt FG%+AST` also fail the sd rule and all three keep their places, because a straddling
interval is not a conviction and §19.12's rule cuts in both directions. The active menu goes
from nine builds to seven. The measurement is nine-category, and punting is ~7× stronger at
eleven, so `punt.py` carries a standing instruction to re-measure rather than reinstate if
the league re-adds PF and FGMI.

**Removing them broke a simulated auction, and that is §20.17** — the two entries were
holding a latent defect shut.

**A/B'd, and it is the only change in this sequence that moved the outcome.** N=200 paired
against the `dollar_grid_7spot` arm, resample: **+0.0114, SEM 0.0046, 95% CI [+0.0023,
+0.0206]**. Control seat +0.0000 bitwise. Mean rank **3.5 → 2.7** (paired −0.76, CI [−1.29,
−0.23]), beat own control 79% → 85%, and only 3 of 200 drafts ended with the same seven
players.

The mechanism is visible before the harness runs. At pick 0 the two removed builds were
carrying **20.4% of the blend mass** — `Punt FG%` 0.1058 and `Punt AST` 0.0982 of a
nine-build softmax — and that mass now goes to the survivors, most of it to the two builds
at the top: `Punt FT%` 0.1751 → 0.2105 and `Balanced` 0.1529 → 0.1870. A fifth of the
blend was being spent pricing the board through two builds measured to lose to the field.
§12's "finite softmax mass diluted away from builds that pay" was the right account of the
cost, and this is what undiluting it is worth.

**IT IS NOT FREE, AND BOTH COSTS ARE IN THE BOTTOM OF §18's TABLE.** See §20.18.

A note for §19.14: **`Punt REB` did not top the table this time**, dropping to fourth at
both precisions (+0.0710 at n=4, +0.0601 at n=16, CI [+0.0346, +0.0857]). Three replications
at nine spots made it look like a property of this pool's rebounding depth; a fourth and
fifth at seven say it was a property of the pool *and* the roster size. That supports keeping
it off the menu, and it is the first evidence on that question that did not come from a
nine-man league. It also passes both rules comfortably, so "keep it off" is now a live
decision rather than a settled one.

**20.15 — `teams` is a pure config change, and sweeping it turned §20.7 into the single
explanation for §20.1.** Nothing in the model is fitted to league structure — the FITTED
constants come from NBA game logs — so changing the number of teams needs no re-fit. Swept
from 6 to 30, even and odd, the board builds, the auction completes with every lot sold, and
all four structural invariants hold exactly at every count: fit delta 0 at pick 0, inflation
0%, complementarity to 1e-12 over all `N(N-1)` ordered pairs, and all teams bitwise
identical at pick 0. Replacement lands on `teams × roster_spots` every time. Runtime grows
gently (1.6s at 6 teams to 4.6s at 24).

**The WTP layer is a different story, and it is not about team count.** Collapse at pick 0
swings from 6.4% to 96.9% across the sweep, non-monotonically — and it tracks §20.7's
baseline gap almost exactly:

| teams | blended gap | collapse | of which `slot-cost` |
|---:|---:|---:|---|
| 6 | −0.10276 | 93.3% | 36 of 42 |
| 9 | −0.14659 | 96.9% | 57 of 63 |
| 12 | −0.03744 | 25.9% | 14 of 22 |
| 16 | +0.07249 | 8.9% | 6 of 10 |
| 20 | −0.09093 | 38.0% | 51 of 54 |
| 24 | +0.07531 | 6.4% | 1 of 11 |

**r = −0.883.** Where the frontier loses to §9's imputation the board collapses, and the
collapse lands almost entirely in the *suspect* bucket rather than the correct one — at 9
teams, 57 of 63 collapsed curves are players who **do** out-value the weakest projected body
and still cannot be built around. Where the frontier wins, collapse is small and mostly
`inert`, which is the model being right.

This supersedes the two-mechanism framing in §22.1. §20.8's grid effect is real but second
order; **§20.7 is the mechanism**, and §20.1, §20.9 and the collapse rate are all readouts of
it. It also explains why §20.9's mid-draft state was grid-insensitive: the grid was never
what was wrong there.

*Update 2026-09-22, and it is a partial retraction of the sentence above.* §20.7 is fixed,
and re-running this sweep against the fix drives every negative gap in the table above to
exactly zero while leaving the two positive cells bitwise unchanged. Collapse falls with it
at four of six counts — but **not at twenty teams**, which holds 32.4% against 38.0% on a
gap of zero, with 43 of its 46 collapsed curves still in the suspect bucket. So the
correlation was real and the mechanism was real, and "§20.7 is *the* mechanism" was one cell
too strong. A zero gap means the frontier no longer loses to §9's imputation; it does not
mean the frontier has found the maximum. The full before/after table is at the end of
§20.7.

The practical consequence for the operator, **corrected 2026-09-23**: editing `teams` in the
League Settings tab is free *for the static board* and **not** for the max-bid column. The
original wording here said simply "editing `teams` is free", which the sweep below does not
support once the WTP layer is included. The edit mechanics are sound — resizing preserves
custom team names, appends generic ones when growing, truncates from the end when shrinking,
and **refuses** rather than silently dropping your seat if `my_team` would fall off the end
— and the test suite reads its own settings path, so only changing the shipped *default* in
`settings.py` would touch tests.

Re-swept 4 to 30 teams against the seeded frontier (§20.7), the split is clean:

| teams | 4 | 6 | 8 | 9 | 11 | 12 | 16 | 20 | 24 | 30 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| replacement rank | 30 | 45 | 56 | 65 | 79 | 85 | 112 | 142 | 171 | 210 |
| `teams × roster_spots` | 28 | 42 | 56 | 63 | 77 | 84 | 112 | 140 | 168 | 210 |
| **WTP collapse at pick 0** | 20.0% | 24.4% | 17.9% | 12.3% | **43.0%** | 1.2% | 6.2% | **32.4%** | 6.4% | **40.5%** |

*(The collapse row is a NINE-BUILD measurement — §20.21. Re-taken on the shipped menu the
sixteen-team cell reads 16.1% and the twenty-team cell 35.9%. The replacement-rank and
invariance rows are menu-independent and stand as measured.)*
| **median walk-away** | $47.63 | $15.24 | $16.29 | $40.00 | $27.63 | $46.38 | $41.82 | $17.97 | $60.71 | $9.98 |
| seconds to build | 1.5 | 1.6 | 2.1 | 2.4 | 2.8 | 3.2 | 4.5 | 5.9 | 7.3 | 9.7 |

Exact at **every** count in that sweep, and therefore left out of the table rather than
repeated across it: fit delta at pick 0 is `0.00e+00`, inflation at pick 0 is `0.000`, all
teams hold a bitwise-identical projected roster at pick 0, and the auction sells every one
of `teams × roster_spots` lots.

So the **ranking and the dollar values are invariant** and the **max bid is not**: collapse
swings non-monotonically from 1.2% to 43.0%, and the median walk-away from $9.98 to $60.71,
with no pattern in team count. Sixteen is one of the good shapes. §20.7's fix moved several
of these enormously — nine teams was 96.9% collapse on a $0.00 median before it — but it did
not make the layer invariant, and that is §20.8's question, not this entry's.

**One further hazard, and it is the only one that can cost recorded state: do not resize
mid-draft.** `update_settings` accepts the edit; `derive()` then raises `DraftError: purchase
N belongs to unknown team` on every subsequent read, because the picks reference seats that
no longer exist. The refusal is at state-read time rather than edit time, so the app appears
to accept the change and breaks afterwards. It is recoverable — set `teams` back and every
pick is still attached — but the custom names on the truncated seats are regenerated as
`Team N` and are not restored by the round trip.

One thing does degrade with team count, and it is the §20.12 problem again: completed bot
rosters are legal 6/6 at six teams and 18/24 at twenty-four. More teams means a thinner pool
means position minimums are harder to cover.

**20.16 — `CompletionOption.budget` is a generation artefact, and one code path spends it
like money.** Found 2026-09-23 by the monotonicity assertion added with §20.8's decoupling,
which is the only reason it is here: the check was written to confirm something obvious and
it failed.

The claim it tests is the one `wtp.py` has rested on since phase 12's S3 and the one that
justified §20.7's seeds — *adding options can only raise the frontier*. The generation
ladders nest exactly (9, 17, 33, 65 and 129 samples are 8, 16, 32, 64 and 128 intervals, and
the coarse budget levels are present **bitwise** in the fine ones), and the generated roster
sets nest with them: verified 18 → 34 → 62 → 105 → 152 distinct shared completions at
sixteen teams with **zero** rosters lost at any step. So the maximum should not have been
able to fall anywhere. It fell at 3 points of 1008 between 65 and 129.

All three are on the collision path, and the mechanism is one line —
`imputation.py`'s `replacements_for_completion`:

```python
budget_left = option.budget - spent      # the level it was GENERATED at
```

`option.budget` records which budget level happened to produce that roster. Every other
consumer uses `option.cost`, the real frozen-price cost, which is intrinsic to the roster.
This path uses `budget` as spending money for choosing the final body when the candidate is
already one of the stand-ins. `completion_options` iterates budgets ascending and
first-wins, so a roster is stamped with the **lowest** level that generates it — and a finer
ladder can find a lower one. Measured: 7 of 18 shared completions carry a different
`option.budget` at 129 levels than at 9, and **every one of them is lower**. A lower stamp
means less money for the replacement body, a worse body, and a lower score for a roster that
is otherwise identical.

**Severity: real, narrow, and currently two cents.** The falls are 0.013, 0.005 and 0.003
in objective units — not dollars — and all three are at curve points **already below zero**,
so they cannot create a crossing. One walk-away price moved: Neemias Queta, $48.76 → $48.74. Nothing else on the
board changed, and 14 bids rose in the same step.

**Why it does not touch §20.7.** `merge_options` is first-wins and the seeds are passed
second, so `imputation_seeds` can never displace a `completion_options` roster or restamp
its budget. The seeds add rosters and change no existing one. The feasible-set argument
holds for that change specifically; what §20.8's sweep broke is the *general* claim that any
enlargement of the option set is safe.

**NOT FIXED, and the fix is not obvious enough to do quietly.** The tempting one-liner is
`option.cost - spent`, which is intrinsic and ladder-independent — but it evaluates to
exactly `price[candidate]`, i.e. "the swap may spend precisely the stand-in's market price
and no more". That is a coherent rule and it is a *different* rule from today's, strictly
tighter at most states, so it would lower some rosters and is a model change rather than a
repair. The alternative — stamp each roster with the highest generating level — is still
ladder-dependent and merely fails in the other direction. This wants deciding on the
argument, not patched to make an assertion pass, and at two cents it is not urgent. What is
recorded here is that the invariant has a known hole and where.

The assertion itself is kept: `check_dollar_value.py --option-sweep` prints
`frontier monotone in option supply: YES/NO` and is the instrument that found this.

**20.17 — `infer_opponent_strategy` priced opponents off the UNFILTERED menu, and only sort
stability hid it.** Found 2026-09-23 by deleting `Punt FG%` in §20.14: a simulated auction
then died with `ValueError: unknown category/categories to exclude: ['fgmi']`.

`Strategy.contested()` cannot subtract a category the league does not score, so at nine
categories several superset entries are **exact aliases** of active ones:

| superset entry | at nine categories it is |
|---|---|
| `Punt FG%+FGMI` | `Punt FG%` |
| `Punt TO+PF` | `Punt TO` |
| `Punt PF`, `Punt FGMI` | `Balanced` |

`active_menu()` exists to strip these and `punt_ensemble` calls it on every call. But
`infer_opponent_strategy` — and `opponent_bids` through it — defaulted `menu` to the raw
`STRATEGIES` tuple and never filtered. An alias and its original therefore tie on **every**
roster, `sorted` is stable, and the scored entry won by its earlier position in the tuple.
The bug was invisible for exactly as long as `Punt FG%` sat above `Punt FG%+FGMI` in the
literal. Deleting it handed the tie to the eleven-category twin, whose punt set contains
`fgmi`, and `exclusion_masks` — which raises on unknown categories by design, precisely so a
typo cannot silently punt nothing — did its job three call frames down.

Two things this cost that the crash did not show:

  * **`Punt PF` and `Punt FGMI` are Balanced under another name**, and they were in the
    ranking the whole time. They could never be *crowned* (their contested total equals
    Balanced's, so the margin test rejects them), so this half was inert — but it is the
    duplicate-Balanced bug §12 describes, living in a code path invariant 13 does not
    reach.
  * **Invariant 13 was guarding the wrong object.** It says "no two builds in the *active
    menu* concede the same set", and that was true and enforced. The defect was a caller
    that never asked for the active menu.

**FIXED.** Both call sites now default `menu=None` and resolve to `active_menu()` at call
time — the same call-time rule every other league setting follows, and for the same reason:
a menu captured against one category set outlives the edit that changed it.
`backend/tests/test_punt.py::test_opponent_inference_never_crowns_an_unscored_build` is the
regression guard, and it **constructs** the roster that provokes the alias rather than
hoping a fixture will, because on a roster picked any other way the unfiltered menu behaves.
It asserts the fixture still provokes the old default, so it cannot rot into a test that
passes for the wrong reason.

One consequence worth stating: with `Punt FG%` gone, the four-player FG%-negative roster in
that test infers **Balanced** where it used to infer a single FG% punt. No active build now
means "concede FG% alone", so an opponent whose only visible tilt is FG% reads as balanced
until they give up something else. That is a real narrowing of opponent inference and the
price of §20.14's removal, not a bug.

**20.18 — The seven-build menu buys its edge with a worse spend tail, and possibly with
legality.** Recorded against §20.14's own result, because the A/B that convicted the two
builds also produced two numbers pointing the other way.

**The spend tail is significantly worse.** Paired spend **−$1.17, 95% CI [−$2.14, −$0.20]**,
which excludes zero. Worse in the tail than in the mean: the minimum falls **$182 → $142**,
drafts under $190 go **6 → 11**, and drafts under $180 go **0 → 3**. The dollar-resolved
grid had just moved that tail the other way (§20.8: 11 → 6, +$0.89) and this gives it back
with interest.

The likely mechanism is the same one that makes the edit work. A seven-build blend is
sharper than a nine-build blend, so the seat's preferences are more concentrated, so it is
pickier — and a picky bidder in a room that overpays for stars by 1.41× early ends some
drafts holding cash it could not spend on anything it wanted. That is a hypothesis, not a
measurement; nothing here separates it from the alternative that three drafts went badly.
On n=3 at the bottom of the tail it is not worth a model change, and §20.1's history is a
warning about chasing a tail that turns out to be a phenomenon of one league shape.

**Legality fell 81% → 76% and is not resolved.** Paired difference −0.050, 95% CI [−0.126,
+0.026]. It straddles zero, so at this N it is not distinguishable from noise, and it is
recorded because the point estimate has now pointed down across two consecutive changes
(§20.8's arm was 84% → 81%, also straddling) and §20.12 is open. Two straddles in the same
direction are not a result, but they are a reason to measure legality deliberately rather
than reading it off the end of an unrelated A/B.

**One thing did move the right way, and it is §20.4's.** The residual that "runs the wrong
way" has flipped. In the nine-build arm the *illegal* drafts scored better (+0.0967, n=38,
against +0.0718 legal); in the seven-build arm the *legal* ones do (+0.0925, n=152, against
+0.0734, n=48). So the edge in the shipped arm is not being bought by rosters the harness
declines to penalise, which was the standing worry about quoting it. The sign flipped on
small and uneven subgroups, so this weakens the worry rather than retiring it.

**KEPT.** The two builds were convicted a priori on intervals entirely below zero, the A/B
agrees on an interval entirely above zero, and rank moved three quarters of a place. The
costs are one significant regression in a quantity nothing scores directly and one unresolved
straddle. Recorded rather than netted off.

**20.19 — The edge is not a star-mispricing artefact, and it is not budget patience
either. Seven opponent rooms, measured.** Section 18 has always carried "the bots are a
market, not adversaries" as a limitation with no number attached, and §22 item 4 asks for
the sharpest falsification that does not need historical auction data. `sim/profiles.py`
adds rooms of differentiated opponents and this is what they say. N=100 paired per room,
seeds 0-99, resample scorer, shipped engine.

| room | top-5% clearing | engine | control | delta | 95% CI | won | rank |
|---|---:|---:|---:|---:|---|---:|---:|
| **sharks** | **1.14** | 0.5820 | 0.4976 | **+0.0844** | [+0.0692, +0.0996] | 93% | 3.1 |
| price_takers | 1.38 | 0.5908 | 0.5054 | +0.0854 | [+0.0690, +0.1018] | 83% | 2.8 |
| mixed | 1.19 | 0.6010 | 0.5060 | +0.0949 | [+0.0792, +0.1107] | 88% | 2.7 |
| hoarders | 0.94 | 0.5930 | 0.4960 | +0.0970 | [+0.0791, +0.1150] | 87% | 3.2 |
| hard_punters | 1.37 | 0.6104 | 0.4969 | +0.1135 | [+0.0950, +0.1319] | 91% | 2.7 |
| stars_and_scrubs | 1.80 | 0.6181 | 0.5016 | +0.1164 | [+0.0990, +0.1339] | 87% | 2.2 |
| value_hunters | 0.81 | 0.7630 | 0.4978 | +0.2652 | [+0.2474, +0.2830] | 100% | 1.1 |

**THE HEADLINE IS THE FIRST ROW.** `sharks` is fifteen seats that bid the live market
price with their idiosyncratic error shrunk to 30% and **no stars premium at all** — the
1.41x §18 warns about, removed. Top-tier clearing falls 1.38 -> 1.14. The engine's edge
is **+0.0844 against +0.0854**, two point estimates a thousandth apart on overlapping
intervals, and it wins *more* often (93% against 83%). Whatever the engine is doing, it
is not collecting the room's star premium. That was the single most cited reason to
discount §18's number and it is now measured and rejected.

**THE CONTROL SCORES ~0.50 IN EVERY ROOM** — 0.4960 to 0.5060 across all seven. That is
worth its own line, because it means **none of these archetypes is actually better than a
price-taker at winning categories.** They differ enormously in how they spend and barely
at all in how they finish. It also makes the column comparable: the delta is measured
against the same ~0.50 opponent everywhere, so differences across rooms are differences
in the engine's absolute score, not in the yardstick.

**TWO MECHANISMS WERE TESTED AND ONE DIED.**

*Budget patience — refuted.* The obvious story is that the engine husbands money while the
room blows its budget early, and the rooms do front-load enormously: 47% to 76% of all the
money in a room goes on the first 30 of 112 lots, and 74-90% of seats finish with under $1
per roster spot of slack. But the engine front-loads **harder than they do**, spending 78%
to 89% of its own budget on those same 30 lots, a gap of +4 to +37 points in every single
room. It is not being patient. It concentrates and then fills at the minimum.

*Star arbitrage — real, but not the mechanism.* The engine buys 1.46 to 3.00 top-5%
players depending on the room, and it moves the right way: 1.46 where the room bids stars
to 1.80x, **3.00 at a 44% discount to pre-draft market** where the `value_hunter` cap
stops the room bidding for them at all. That is the price-aware walk-away curve doing
exactly its job. But if it were the *source* of the edge, `sharks` would have compressed
it, and `sharks` did not.

What is left is roster composition — which players, for category coverage, at whatever the
price is. That is consistent with everything above and it is **not directly demonstrated
here**; it is the residual after the two candidates that could be tested were tested.

**`value_hunters` IS A CARICATURE AND SHOULD BE READ AS ONE.** +0.2652, rank 1.1/16, won
100 of 100. The archetype caps every bid at 25% of starting budget, which at seven spots
means the room structurally cannot buy the top ten players near their value, and the
engine takes three of them at a 44% discount. That is a finding about a hard bid cap, not
about the pricing model, and quoting it as evidence of the engine's strength would be
exactly the sin §18's limitations section exists to prevent.

**THE UNCOMFORTABLE FINDING: the build is nearly room-invariant.** The punt ensemble's
leading build at the final state is **Balanced in 86% of drafts pooled over all seven
rooms**, and per room it runs 76% to 93% — including **92% Balanced in a room where all
fifteen opponents are hard punters**. Balanced's own weight sits at 0.53-0.63 throughout.
The engine does not read what the field is building and tilt against it. The mechanism is
visible: at pick 0 every opponent is projected identically (invariant 5), so there is
nothing to differentiate on early, and the ensemble's viability components never look at
opponents' *realised* builds at all — only `infer_opponent_strategy` does, and that feeds
the opponent bid model, not the blend. Whether tilting would pay is untested. What is now
established is that the model currently cannot, and that the assumption was never checked.

**LIMITS OF THIS EXPERIMENT, and the first one is load-bearing:**

  * **No room prices the middle of the board correctly, and none can.** The middle tier
    clears at 0.06-0.21x of market price in every room including `sharks`, because $3,200
    chasing 112 players in nomination order means the money is gone before the middle
    comes up. That is a property of the auction, not of the bots, so "the engine exploits
    a cheap middle" has not been ruled out by anything here.
  * **The `sharp` bot is sharp about value and not about budget allocation.** It bids the
    live price on the lot in front of it and never reserves anything for the slots behind
    it. A genuinely strong opponent would plan a budget across the draft, which is exactly
    what the continuation frontier does, so the engine still holds a structural advantage
    no room removes.
  * **None of these opponents re-plan, model another seat, or bid to deny anybody.** They
    are a market with several minds in it, not good players. Read a win as "survives a
    heterogeneous market".
  * N=100 per room against §18's N=200, so the intervals are wider by about a third.

**20.20 — A prospective 20 × 8 league measured end to end: the model is invariant, the
max-bid column is not, and the number the app puts on screen fell 29% when the menu changed
without anyone measuring it.**

> ⚠️ **THE LEAGUE DID NOT ADOPT THIS SHAPE.** On 2026-09-24 it went to **20 teams × 7
> roster spots** — the team count moved and the roster did not. Everything below that is
> labelled 20 × 8 therefore describes a hypothetical, including the headline collapse figure
> of 55.3% and the $0.88 plateau. **The 20 × 7 cells in the two sweep tables are the live
> ones** (142 rows, 35.9%, $14.19, 132/160 legal), and they were re-derived from the live
> pool on 2026-09-25 and reproduce exactly. §20.13 records this. The entry is kept in full
> because the eight-spot column is what isolates the roster-depth mechanism, and because the
> two instrument defects it found are real at any shape.

The measurement assumed 20 teams × 8 roster spots, all eight active daily with voluntary
benching, plus 2 IR slots. Budget assumed unchanged at $200. Nothing below was run against `backend/data/settings.json`;
every figure is taken through `FBB_SETTINGS_PATH` against a scratch config.

*The live config was 16 × 7 throughout the measurements and was changed through the League
Settings tab afterwards, on the same day.* ⚠️ **That edit set `roster_spots` to 8 and the
league is 7** — the team count was the only thing that should have moved. Caught on
2026-09-25 (§20.13); until it is corrected the app calibrates replacement to 140 rostered
players' worth of demand as 160, which mis-scales every price on the board. Recorded because §20.15's resize
hazard makes the ORDER matter: the draft log replayed to zero purchases at the time, so
`derive()` is clean and nothing was at risk — but the same edit against a log holding picks
on seats that survive is fine only because growing a league APPENDS seats. **Shrinking it
back would truncate from the end, and mid-draft that raises `DraftError` on every
subsequent state read.**

**WHAT IS INVARIANT, AND IT IS EVERYTHING STRUCTURAL.** Measured at 20 × 8:

| | 16 × 7 (shipped) | 20 × 8 (prospective) |
|---|---:|---:|
| inflation at pick 0 | +0.000000 | +0.000000 |
| all teams bitwise identical at pick 0 | yes | yes |
| complementarity, worst ordered pair | 0.000e+00 (240 pairs) | 0.000e+00 (380 pairs) |
| lots sold | 112 of 112 | 160 of 160 |
| replacement clears at | 112 (target 112) | 161 (target 160) |
| continuation gate (§11) | 0 of 32 inversions | **0 of 32 inversions** |
| exchange rate | $19.96 / VOR | $15.78 / VOR |

§20.15's claim that nothing in the model is fitted to league structure holds at the new
shape. The static board is sane — Jokić $127 at the top, a $1 tail, and the allocation
spends $3,843 of the $3,840 the room has. **One settings edit is genuinely all this costs.**

**AND THE OUTCOME MEASURES GET BETTER, WHICH IS THE OPPOSITE OF §20.13.** N=100 paired,
seeds 0-99, `price_takers`, resample scorer:

| | 16 × 7 (shipped, N=200) | **20 × 8 (N=100)** |
|---|---:|---:|
| resample delta | +0.0879 | **+0.1380** |
| 95% CI | [+0.0764, +0.0994] | **[+0.1141, +0.1619]** |
| beat own control | 85% | **93%** |
| mean rank | 2.7/16 | **2.4/20** |
| dead last | 0 of 200 | **0 of 100** |
| spend | $197 (min $142) | $197 (min $174) |
| legal starting five | 76% (control 86%) | **88% (control 89%)** |
| **control seat** | **0.5037** | **0.5145** |

**This is a re-measurement and not an A/B** — two different leagues, so the columns are not
differenceable and §20.13's discipline applies. The bottom row is what makes them readable
side by side: the control is a price-taking bot in a symmetric room, so its score is pinned
near 0.50 by construction at either shape, and it is. The yardstick did not move.

The edge tracks ROSTER SPOTS, and now in both directions: +0.1461 at nine (§18), +0.0790 at
seven, **+0.1380 at eight**. §20.13's explanation predicts exactly this — a deeper roster
means a deeper pool, a field weaker relative to replacement, and more room for an advantage
to compound — and it is worth more than a post-hoc story now that the mechanism has been
run backwards as well as forwards.

**The legality deficit was a seven-spot artefact too.** The engine trailed its control 76%
to 86% at seven spots and §18 records that drift as an open worry; at eight it is 88%
against 89% and the gap is gone. So is the spend tail §20.18 charged the menu edit for —
the minimum goes $142 → $174. Both improve for the reason §20.10 and §20.12 name: five
position minimums against **three** flex slots instead of two.

| | 16 × 7 | 20 × 7 | 16 × 8 | **20 × 8** |
|---|---:|---:|---:|---:|
| legal completed rosters, 8 drafts | 104/128 (81.2%) | 132/160 (82.5%) | 108/128 (84.4%) | **146/160 (91.2%)** |

The 16 × 7 cell reproduces §20.12's published table exactly, which is what makes the rest
of the row trustworthy. §20.12's unsalvageable-roster rate falls 18.8% → 8.8%. The centre
cap (§20.10) binds on zero completed rosters at any of the four shapes.

**WHAT DEGRADES IS THE MAX-BID COLUMN, AND IT IS THE PRODUCT.** WTP collapse at pick 0,
shipped seven-build menu:

| | 16 × 7 | 16 × 8 | 20 × 7 | **20 × 8** |
|---|---:|---:|---:|---:|
| rows priced | 112 | 129 | 142 | 161 |
| collapsed to $0 | 16.1% | 27.9% | 35.9% | **55.3%** |
| distinct dollar answers, non-zero rows | 20 of 94 | 18 of 93 | 17 of 91 | **10 of 72** |
| spread across ranks 5–30 | $51.76 | $24.33 | $14.19 | **$0.88** |

The last row is the finding. At 20 × 8 the board prices **twenty-six consecutive players
inside eighty-eight cents** — Giannis, Tatum, Anthony Davis, Haliburton, Josh Giddey and
Desmond Bane all at $36.3–37.2, against market prices running $33 to $63. The column is a
two-state object: 55% zeros and one plateau.

**THE ZEROS ARE MOSTLY THE MODEL BEING RIGHT. THE PLATEAU IS NOT.** The buckets say 77.5%
of the collapse is `inert` — players who cannot improve the projected roster at any price —
and `check_dollar_value.py` says why in one number: at 20 × 8 the **median free marginal is
−0.00257**, against +0.04399 at 16 × 7. Adding the median above-replacement player to your
projected roster *for nothing* makes it worse. With 161 players clearing replacement and 8
slots, that is arithmetic, not a defect.

The plateau is a search artefact, and the proof is that the two respond to opposite knobs.
Swept at 20 × 8, pick 0:

| OPTION_POINTS | 9 | 17 | 33 | 65 |
|---|---:|---:|---:|---:|
| collapsed | 55.3% | 55.3% | 55.3% | 55.3% |
| spread across ranks 5–30 | $0.88 | $4.21 | $12.57 | **$21.00** |
| top of board | $111.18 | $111.18 | $130.05 | $130.05 |
| board refresh | 7.8s | 10.2s | 29.6s | ~70s |

**Exactly flat on the zeros, and a 24× spread on the dollars.** Option supply cannot move
the collapse rate at this shape and is the whole story behind the flat top. The mechanism
is visible in `V(b)` directly: at 20 × 8 with nine generation levels the continuation value
is a staircase with $15–$20 plateaus ($200→$190, $160→$145, $105→$85, $75→$60), and a
walk-away crossing is where a candidate's marginal equals `V(B) − V(B−P)`. Every candidate
whose marginal lands inside one plateau crosses at the same price.

The two shapes want the knob for different reasons, which is worth stating because it means
one number will not serve both: at 20 × 8 it buys **price resolution at the top** and the
zeros never move, while at the shipped 16 × 7 it buys **coverage** — collapse 16.1% → 8.9%
and rows carrying a price 94 → 102 — on a board whose top already has structure. Reading
"ranks 5–30 spread" as good-in-all-directions would be wrong: at 16 × 7 it FALLS (51.76 →
37.17 → 24.99) because the mid-board rises to meet a top that was already separated.

**NOT AN EDIT. THE A/B IS THE NEXT THING**, for §20.8's reason and §19.12's: a knob raised
because a board looks better is a knob tuned on a reading, and the harness is the instrument
that says whether a flat column costs anything. It may well not — a walk-away flat at $36
in a room that overpays for stars still buys whatever comes cheap, so the scoreboard could
be blind to a defect the operator sees every time they look at the screen. **That asymmetry
is the reason to measure rather than assume, in either direction.**

**TWO INSTRUMENT DEFECTS FOUND BY POINTING THE HARNESS AT TWENTY SEATS, both fixed here.**

  * `format_result` printed `mean X/16` and counted dead last as `ranks == 16`. At twenty
    teams that reports a real count for fourth-from-last and calls it last, and the true
    answer is unrecoverable from the output. `diagnose_harness.py` and `watch_harness.py`
    carried the same literal. This is the **third** time a league size written down as a
    literal has outlived the league — 7439ce0 pulled 24 out of the test suite, f5d87b8
    found `compare_harness.py` printing "the SAME NINE PLAYERS" at a seven-man roster.
    The per-draft record now carries `teams` and `roster_spots` so a log can be read
    without guessing what a rank was out of.
  * **`sharks` stopped being adversarial when resized.** It was a sixteen-long literal
    cycled by `i % len(room)`, so at twenty seats it dealt seat 16 the price-taker again:
    §20.19's "fifteen seats bidding the live market price" became eighteen sharps and a
    stray price-taker, with no assertion depending on the composition. It is now
    structural — seat 0 price-takes, every other seat is a sharp, at any count — and
    **bitwise unchanged at sixteen**, so §20.19's published numbers stand. `mixed` still
    cycles and still drifts (four price-takers of sixteen, five of twenty, `sharp` held at
    two so its share falls 12.5% → 10%); that is a limit of a proportional room rather
    than a bug, and the summary now records the **realised composition** so it is visible
    instead of assumed. Invariant 14 says both halves.

**WHAT IS NOT RE-MEASURED, and it is the one thing that should be before draft day.** The
punt menu was curated at sixteen teams and seven spots (§20.14). The category set is
unchanged at nine, which §12 measures as the dominant term by far, so the prior is that the
verdict holds — but §20.14's own standing instruction is to re-measure rather than assume
across a rule change, and `check_punt_menu.py --rotations 20 --weeks 4000` is what that
costs. **§20.21 is the reason this is not a formality**: the menu is the single input that
moved the whole WTP layer without anyone noticing.

**20.21 — The menu edit moved every WTP collapse figure in this brief, and §20.18 does not
say so.** §20.14 dropped `Punt FG%` and `Punt AST`; §20.18 is the entry that records what
that cost, and it lists a worse spend tail and five points of legality. It does not record
this, which is larger and reaches further: **the blended objective prices every row on the
board, so changing the menu changed the whole WTP layer.** Isolated at the shipped league,
same instrument, same price grid of nine, only the menu differing:

| option levels | 9-build menu (§20.8's table) | shipped 7-build menu |
|---|---|---|
| 9 | 6.2%, median $41.82, mean $45.88 | **16.1%, median $29.74, mean $32.88** |
| 17 | 5.4%, $42.52, $46.97 | 8.9%, $34.53, $38.67 |
| 33 | 3.6%, $42.52, $49.09 | 8.0%, $35.24, $42.14 |

The nine-build column reproduces §20.8's published table row for row — 87, 98 and 103
options included — which is what makes the right-hand column a measurement of the menu and
not of drift. **The median walk-away the app puts on screen fell $41.82 → $29.74, a 29%
cut, and collapse rose 6.2% → 16.1%.** Every appearance of 6.2% and 32.4% in §20.7, §20.8,
§20.15 and §22.1 is a nine-build figure; under the shipped menu the same two cells read
**16.1%** and **35.9%**. The tables are left as they were measured, with this entry named
beside them, for the reason §20.1 is left unedited: they are the record the reasoning was
built on.

**AND IT INVERTS §20.8'S SHIPPING DECISION.** That entry declined to raise `OPTION_POINTS`
because 33 levels bought "2.6 points of collapse" at the shipped shape — 6.2% → 3.6% — for
+270% on a refresh. On the board that actually ships, **17 levels alone buy 7.2 points**
(16.1% → 8.9%) **and $4.79 of median walk-away**, and 33 buys 8.1 points and $5.50. The
trade was evaluated against the one statistic that does not move at twenty teams and was
priced on a board the very next commit replaced. This is not an argument that the knob
should be raised; it is that the measurement §20.8 rested on no longer describes anything.
**The A/B is the next thing, not the edit.**

**20.22 — The league is about to add IR slots and the model has no concept of one.**
`settings.py` says "IR is separate and ignored", which was true when no IR slot existed.
Two of them change a real thing: `baseline_value = aggregate × gp/82` discounts a player's
PRODUCTION for the games they miss, which stays correct, while the roster slot they occupy
while out is priced as fully consumed, which stops being true. A player who can be stashed
costs a slot for the games they play and an IR slot for the rest, so the model **underprices
exactly the players whose availability haircut is largest.**

Sized at 20 × 8: **30 players carry availability below 0.75 and a market price above $1,
holding $549 of the room's $4,000 — 13.7%** — and 28 of them are inside the 160 the league
rosters. The extremes are the archetype: Mark Williams at 10 projected games and $16, Jimmy
Butler at 25 and $18.

**NOT A MODEL CHANGE, AND THE REASON MATTERS.** Hashtag's GP column blends load management
(Kawhi and LeBron both at 60) with genuine long-term absence (Williams at 10), and only the
second is IR-eligible on any given day. The effect is real, its direction is known, and its
size depends on a designation this pool does not carry. Guessing a multiplier here would be
tuning a GUESS constant against a distinction the data cannot make, which §17 forbids.
**The measurement to do first is whether the projection source can be made to say who is
actually out, not what to do about it.** Note the offset, too: if every seat has two IR
slots, the ROOM will bid these players up as well, and `market_price` is a prediction about
the room (§20.6) — so part of this correction arrives on its own.

**Voluntary benching, by contrast, needs nothing.** Seven players against seven daily slots
means `contributors = roster_spots = 7` is exact, and the option to sit someone is an option
the manager may decline. It can only add value, so the model's number is a lower bound,
which is the safe direction. §19.4's measurement — that the true cost of a daily cap was
0.20% of roster VOR, 22× less than the naive reading — is the reason not to build machinery
for it.

**20.23 — The live 20 × 7 league, measured end to end: the engine holds up, the legality
deficit does not close, and it finished dead last once.** §20.13 opened this as the largest
missing piece of evidence in the brief — the shipped number was 16 × 7 and the only 20-team
number was the unadopted 20 × 8. Run 2026-09-25 against the live config: N=200 paired,
seeds 0–199, `price_takers`, policy `walk_away`, 3419s on ten workers.

| | 16 × 7 (was shipped) | **20 × 7 (LIVE)** | 20 × 8 (never adopted) |
|---|---:|---:|---:|
| resample delta | +0.0879 | **+0.1238** | +0.1380 |
| 95% CI | [+0.0764, +0.0994] | **[+0.1093, +0.1383]** | [+0.1141, +0.1619] |
| SEM | 0.0058 | **0.0073** | 0.0120 |
| parametric delta | +0.0991 | **+0.1358** | +0.1649 |
| engine / control | 0.5916 / 0.5037 | **0.6266 / 0.5028** | — / 0.5145 |
| beat own control | 85% | **90%** | 93% |
| mean rank | 2.7/16 | **2.77/20** | 2.4/20 |
| dead last | 0 of 200 | **1 of 200** (seed 25) | 0 of 100 |
| spend | $197 (min $142) | **$197 (min $164)** | $197 (min $174) |
| legal starting five | 76% (control 86%) | **76% (control 83%)** | 88% (control 89%) |
| N | 200 | **200** | 100 |

**THE CONTROL IS 0.5028 AND THAT IS WHAT MAKES THE COLUMN READABLE.** A price-taking bot in
a symmetric twenty-seat room is pinned near 0.50 by construction, and it is, so the yardstick
did not move when the league did. The delta was negative in 19 of 200 trials and the engine
took a top-three finish in 160 of 200.

**THE RUN IS VERIFIED CLEAN, AND IT NEEDED TO BE (§20.24).** A League Settings save clobbered
`roster_spots` back to 8 about forty seconds after this run started. It did not contaminate
it: `_init_worker` calls `static_board()` first and a cold board build reaches
`get_settings()` in 0.87s, so all ten workers had cached 20 × 7 well before the write, and
nothing in the harness re-reads settings. Checked rather than argued — all 200 per-draft
records carry `(teams 20, roster_spots 7)`, all 200 engine rosters hold exactly seven
players, and seeds 0–199 appear exactly once each. That audit is only possible because
8e21cbc put `teams` and `roster_spots` into the per-draft record.

**WHAT THE THREE COLUMNS SAY TOGETHER.** The edge rises with both team count and roster
depth: +0.0879 at 16 × 7, +0.1238 at 20 × 7, +0.1380 at 20 × 8. §20.13's mechanism predicts
the roster-depth direction and §20.15's invariance sweep predicts the team-count one should be
nearly free in structure — it is free in structure and *not* free in win rate, which is worth
saying plainly: more opponents means more chances for a budget-planning engine to out-place a
room that does not plan one, and §18's standing limitation is that no bot plans a budget.
**None of the three columns is differenceable against another.**

**TWO THINGS GOT WORSE AND BOTH ARE RECORDED RATHER THAN NETTED OFF.**

§20.12's LEGALITY DEFICIT IS LIVE AND IT IS A SEVEN-SPOT ARTEFACT, now confirmed at a second
team count. The engine fields a legal starting five in 76% of drafts against a control's 83%.
§20.20 read 88% against 89% and concluded the deficit had closed on its own; it had not — the
**eighth roster spot** closed it, by leaving three flex slots behind the five position
minimums instead of two, and the team count does nothing for it. At the adopted shape there
are still two flex slots and the deficit is the same 76% it was at 16 × 7. §20.12 stays open
and this is now its second independent measurement.

IT FINISHED DEAD LAST ONCE, on seed 25, where every previous run recorded zero. One draft in
200 from a twenty-seat room is not a pathology and the interval is nowhere near zero, but it
is the first time this has happened and burying it would be exactly the selective reading
§19.12 exists to prevent. The seed is named so it can be replayed from
`out/drafts_20x7.jsonl`.

The underspend tail is *better* than the shipped 16 × 7 column — minimum $164 against $142,
14 drafts under $180 — so §20.18's charge against the menu edit is softer at this shape.

**THE REST OF THE BATTERY PASSES AT 20 × 7**, re-run the same day: inflation at pick 0
`+0.000000000`, all 20 projected teams bitwise identical, fit delta exactly 0 over 428 rows,
complementarity `0.000e+00` across all 380 ordered pairs and per category, every pick-0
matchup exactly 0.5, replacement clearing at 142 against a target of 140 (rank 46), the WTP
frontier non-increasing across all 142 curves × 195 price samples, the price grid exactly
whole dollars, and `check_continuation.py` still 0 of 32 inversions while the three retired
completion rules invert 14, 15 and 10 — so that gate is discriminating, not passing
vacuously. `check_board.py` reports PASS.

**20.24 — The League Settings form silently reverts changes made outside it.** Found by
being bitten: `roster_spots` was corrected to 7, and a later save from the open Settings modal
put it back to 8 with nothing said. `frontend/src/components/Settings.jsx` initialises its
`values` state from the `league` prop in a `useState` initialiser, which runs **once at
mount** and is never resynced. `save()` then diffs that stale state against the *current*
`league` prop and sends every field that differs — so a setting changed anywhere else while
the modal is open is not merely missed, it is actively **resurrected as a deliberate edit**.

This is the same class of defect as the three literal-outlives-the-league bugs (7439ce0,
f5d87b8, 8e21cbc) with the direction reversed: instead of code remembering a league the
operator left, the UI reimposes a league the operator already changed. It is worse than those
because it is silent and because it writes the live config.

**IT HAPPENED TWICE, and the second one is the one that proves the mechanism.** The first
clobber put `roster_spots` back to 8 outright. The second was PARTIAL: the form held
`roster_spots` "8" and `contributors` "7", and since contributors matched the live league it
was not sent while roster_spots was — producing **8 spots with 7 contributors**, which
`validate()` accepts (contributors <= roster_spots) and which is not a league that exists.
Nothing errored and the board priced 160 rostered players against a real 140. A partial
write from a stale form is strictly worse than a wholesale one, because the result is a shape
nobody ever chose.

**FIXED 2026-09-25.** The diff now runs against the BASELINE the form was populated from,
held in a ref, rather than against the live prop — so a field the operator never touched is
never sent, whatever happened elsewhere. The form also resyncs when a setting genuinely
changes underneath it, keyed on the *values* rather than on `league`'s object identity:
`league` arrives inside the snapshot and is a fresh object on every poll, so keying the
resync on identity would have reset the form under the operator's fingers several times a
minute — a worse bug than the one being fixed, and the reason the obvious one-line
`useEffect` is wrong here.

The diffing moved to `frontend/src/settings.js` so it could be tested at all: the frontend
suite is bare `node --test`, which cannot import JSX. `settings.test.mjs` pins both
corruptions, and the regression test **executes the old diff-against-live-league path and
asserts that it does resurrect `{roster_spots: 8, contributors: 8}`** — so it is verified
both ways in one assertion and cannot rot into a test that passes for the wrong reason. 20
frontend tests pass.

Two notes worth keeping. The harness was immune to all of this **by accident rather than by
design**: it caches settings per worker at startup, which is why §20.23's run survived a
clobber forty seconds into it. And the audit that proved the run clean was only possible
because the per-draft record carries `teams` and `roster_spots`; that field has now paid for
itself twice.

**20.25 — The punt menu re-measured and re-curated at 20 × 7: nothing is convicted, one
build is added, and one of the 2026-09-23 removals does not survive the league change.**
§20.13 and §20.14 both said the menu had to be re-measured before draft night because it was
curated at 16 × 7. `check_punt_menu.py --rotations 20 --weeks 4000` — every seat in the
twenty-team league sampled exactly once, one punt seat against nineteen balanced ones,
differenced inside its own league and scored by the resample scorer.

| build | vs balanced field | sd | sem | 95% CI | > sd | CI > 0 | on menu |
|---|---:|---:|---:|---|:---:|:---:|:---:|
| Punt FT% | **+0.1065** | 0.0300 | 0.0069 | [+0.0930, +0.1200] | yes | yes | yes |
| **Punt REB** | **+0.0935** | 0.0746 | 0.0171 | [+0.0600, +0.1270] | **yes** | **yes** | **ADDED** |
| Punt TO | +0.0861 | 0.0335 | 0.0077 | [+0.0711, +0.1012] | yes | yes | yes |
| Punt FT%+TO | +0.0574 | 0.0379 | 0.0087 | [+0.0404, +0.0744] | yes | yes | yes |
| Punt 3PM | +0.0416 | 0.0388 | 0.0089 | [+0.0242, +0.0590] | yes | yes | yes |
| Punt PTS | +0.0324 | 0.0390 | 0.0089 | [+0.0148, +0.0499] | no | yes | yes |
| Punt BLK | +0.0283 | 0.0671 | 0.0154 | [−0.0018, +0.0585] | no | no | — |
| Punt FG% | +0.0180 | 0.0341 | 0.0078 | [+0.0027, +0.0334] | no | yes | — |
| Punt FG%+AST | +0.0149 | 0.0265 | 0.0061 | [+0.0030, +0.0269] | no | yes | yes |
| Punt AST | −0.0207 | 0.0371 | 0.0085 | [−0.0374, −0.0040] | no | no | — |
| Punt STL | −0.0417 | 0.1068 | 0.0245 | [−0.0898, +0.0063] | no | no | — |

**NOTHING SHIPPED IS CONVICTED, so this round removes nothing.** Every menu entry has an
interval entirely above zero. `Punt PTS` and `Punt FG%+AST` fail the menu's own sd rule and
keep their places, because failing the sd rule was never the bar for REMOVAL — conviction
needs an interval entirely below zero, and §19.12's rule cuts both ways.

**`Punt AST`'s REMOVAL IS CONFIRMED AT A SECOND SHAPE** (−0.0207, entirely below zero at
both 16 × 7 and 20 × 7). **`Punt FG%`'s IS NOT: it flipped sign**, from −0.0183
[−0.0335, −0.0030] at 16 × 7 to **+0.0180 [+0.0027, +0.0334]** at 20 × 7. It stays off
because it fails the sd rule, but the reason has changed from *convicted* to *unproven*, and
those are different entries in a brief that claims to record why things are where they are.

That also settles something a review asked for without running the experiment it proposed.
The 2026-09-23 A/B measured the two removals TOGETHER, so it established only that removing
both helped; the review asked for a 2 × 2 to attribute it. The standalone numbers now
disagree in SIGN for one of the two at the live shape — so the removals were never
equivalent, and a 2 × 2 at 16 × 7 would have been answering a question about a league that
no longer exists.

**THE ADDITION, AND WHY THE A/B DID NOT DECIDE IT.** `Punt REB` was kept off for a year on
the argument that it topped the table at nine AND eleven categories, making it a property of
this pool's rebounding depth rather than a finding about any rule change. A review pointed
out that pool-specificity is not disqualifying for a helper built for one pool and one draft.
At 20 × 7 it is second of eleven and the only non-menu build clearing both bars, while five
shipped builds score below it.

The paired A/B, N=200 on the same seeds, same room, only the menu differing:

| | 7 builds | 8 builds | B − A, paired |
|---|---:|---:|---|
| resample delta | +0.1238 | +0.1241 | **+0.0003 [−0.0087, +0.0093]** |
| control seat | 0.5028 | 0.5028 | **+0.0000 bitwise** |
| legal starting five | 76.0% | 78.5% | +2.5pp [−4.1, +9.1] |
| resample rank | 2.77/20 | 2.60/20 | −0.185 [−0.71, +0.34] |
| dead last | 1 of 200 | 0 of 200 | — |
| spend | $197 | $197 | +$0.48 [−0.66, +1.62] |

**Every axis straddles zero**, and it changed which seven players were bought in **174 of 200
drafts** while changing the result in none. At SEM 0.0046 an effect needs to be ~0.02 to
surface, so that is the instrument's resolution rather than a finding of no effect — §18's
standing note that anything under ~0.02 is invisible applies directly.

So membership is decided by the table and the A/B is confirmation that it costs nothing,
which is the same order the 2026-09-23 removals used. Keeping `Punt REB` out would mean
carrying `Punt FG%+AST` at +0.0149 and `Punt PTS` at +0.0324 while excluding a build at
+0.0935, on the strength of an argument nobody measured.

**THE STANDING WORRY IS THE SD, AND IT HAS A MECHANISM.** At 0.0746 this is the second most
draft-position dependent build measured; it clears the sd rule by a ratio of 1.25 where
`Punt FT%` clears by 3.5. The reason that matters here rather than in the abstract: the
viability score reads roster fit, remaining supply and contestedness and **nothing about
draft position**, so the blend cannot discount a build whose value is seat-dependent — and
the operator drafts from exactly one seat. Reverting is deleting one entry in `punt.py` and
one assertion in `test_punt.py`.

**THE INSTRUMENT ALSO NEEDED FIXING, and it is the same defect as everything else this
week**: it printed "one punt seat against **fifteen** balanced ones" in a twenty-team league,
and its docstring framed the whole method in sixteen-team terms without saying that
`--rotations <teams>` is what samples every seat once. Both now derive from `seats`. Worth
one more note on method: `--rotations 1` puts the punt seat at **seat 0, first pick in the
snake**, which made all eleven builds read positive (+0.2301 down to +0.0158) on a probe run.
The docstring warns that one rotation mostly ranks draft slots and it is right.

**20.26 — IR exists as ROSTER STATE now; what §20.22 deferred is still deferred, and the
two must not be confused.** §20.22 is about *valuation*: a player who can be stashed
consumes an active slot only for the games they play, so the model underprices exactly the
players whose availability haircut is largest, and it was deferred because Hashtag's GP
column blends load management with genuine long-term absence and the pool does not carry the
designation that separates them. **None of that changed.** That entry stays open, and it is
a draft-day pricing question in a tool whose draft is over.

What was built on 2026-09-29 is the other half, and it is a bookkeeping change rather than a
modelling one: a player can be *put* on IR, and while he is there he contributes to nothing
— no lineup, no category total, no matchup probability, no trade analysis. `TeamState` gained
an `active`/`injured` split and every caller doing CONTRIBUTION arithmetic reads `active`
while every caller doing OWNERSHIP arithmetic keeps reading `purchases`. IR rides the
existing `edit` event carrying an `ir` field, so undo, edit-any, the audit trail and
export/import all cover it without new machinery.

**Three pieces of arithmetic, because they look like one number and are three.** `spent`
counts every purchase (parking a man on IR refunds nothing). `unfilled` counts open ACTIVE
spots, which an IR move *increases*. `unbought` counts spots nobody has ever been paid for,
which an IR move does **not** increase — and the budget commitment in `check_state` counts
that one. Getting this wrong is not subtle: reserving a minimum bid against the slot an IR'd
player vacates makes the move fail with *"has spent $200 and still needs 1 player at the $1
minimum"*, and at the live 20 × 7 that is **18 of 20 teams**, with no way to undo it.

**One latent bug was reachable only once IR existed, and it was measured rather than
reasoned about.** `_objective_impute_slots` used to `break` when a slot had no money behind
it, imputing nobody. That branch was *unreachable* for every legal draft, because
`check_state` guarantees `budget_remaining >= min_bid * unfilled` — instrumenting it across
all 43 states of a full six-team auction fired it **zero** times. IR is the first thing that
reaches it, because IR is the first way to hold an open active slot with no obligation to
buy anyone for it. Left alone, a fully-spent team that IR'd somebody would have silently
played a man short — the opposite of what the vacancy means. The ceiling now floors at
`min_bid`, which is the waiver wire, and being unreachable before means the fix cannot
disturb any pre-IR behaviour.

Measured on the live league: IRing Karl-Anthony Towns ($81) costs −0.1148 `vs_field` and
drops the seat from rank 18 to 20; IRing Jimmy Butler III ($2) **gains** +0.1459 and lifts it
to rank 8, because the best free agent is projected better than Butler is. That second number
is a real signal rather than an artefact, and it is the kind of thing the tab is now for.

**20.27 — The waiver wire is the league board's row zero, asked one player at a time.**
Post-draft the board's dollar columns are dead -- there is no auction, the budget is spent,
and a free agent costs a roster spot rather than money -- so the Waiver tab drops them and
reports the only currency left: the change in YOUR win probability from signing each
undrafted player.

It is the `marginal.py` computation with a different reduction. `marginal_values` collapses
its Phi grid with `@ opponent_weights` and returns the top-weighted objective only; this
page needs the plain mean as well (what a human means by "win percentage") and the
per-category means (the real answer to "fit"), so `api/waivers.py` keeps the same
vectorised core and takes all three off ONE grid. 290 free agents scored in 0.03 s.

TWO THINGS ARE PINNED BECAUSE THEY ARE THE TWO WAYS THIS PAGE LIES WITHOUT LOOKING WRONG.
The unchanged base is asserted equal to `league_board`'s own `vs_field` for the same team
to 1e-12 -- two different code paths to "how good is my team right now", and a plausible
percentage is indistinguishable from a correct one on screen. And a candidate who cannot
crack the lineup must score EXACTLY zero, not 5.6e-17, because the page's default filter
rests on that predicate; row 0 travels the identical code path as every candidate for the
reason `marginal.py` documents.

THE COUNTERFACTUAL IS THE WHOLE DESIGN, and it is landmine 2 restated. A pickup is worth
what he adds OVER THE PLAYER HE DISPLACES -- your weakest starter, or, if an IR move opened
a slot, the stand-in that slot would otherwise get. Measured against an empty slot every
free agent scores positive and the page becomes a ranking of raw talent, which the pool
rank column already gives for free.

AT THE LIVE SHAPE MOST OF THE WIRE IS EXACTLY ZERO: 262 of 290, because seven contributors
against a seven-man roster means a free agent either beats your worst starter or
contributes nothing at all. That is a real answer, and also 262 rows of `0.0` in front of
the eight that matter, so the UI folds them with a count. Worth noting as a consequence of
`contributors = roster_spots` rather than a property of this pool: at nine-against-seven
there was a bench for a marginal pickup to sit on.

**20.28 — FIXED 2026-10-28. The static layer filled every missed game with an AVERAGE
player.** `baseline_value = aggregate × a` is the mixture `a·(his week) + (1−a)·(a G = 0
week)`, and G = 0 is the reference pool's mean — about the **95th** player in 20 × 7, where
the real wire is about the **141st** (aggregate ≈ −1.3) and an empty game is −7.1. So every
absence was understated, and for a below-average line it ran *backwards*: shrinking a
negative aggregate toward zero lifted a 10-game Mark Williams (#98) over a 75-game Randle
(#100). The old comment called this "only the sub-replacement tail"; in 20 × 7 everything
from ~95 to 140 is rostered, so it was not a tail at all.

*Found* by valuing every player as the mean P(win week) of (real team minus one + him)
against the other 19 real teams, through the live layer. Rank correlation with the board
was 0.909; with the fix, **0.975**. Among healthy players it was already 0.989 — nearly all
the disagreement was durability, not category weighting.

*Fix:* the live layer's mixture (§3a), in G units. G is affine in the weekly mean, so the
G-score of the mixture is exactly the weighted mean of three G-scores: his, the wire's (the
tier's average line at its median availability, its own misses empty), and an empty week's
(0 in the percentages, `−mean/denom` in counting, positive in TO). This also closes a
§19.17-style split that phase 14 had reopened: the live layer backed long absences with the
wire while the static layer did not. The wire tier is now chosen ONCE, in `score_pool` —
one bootstrap pass, ranked with every miss empty — and `imputation.replacement_tier` reads
it. Re-picking the tier from the final ranking keeps only 8 of 20 players but moves the
wire's week by 0.07 (−2.40 vs −2.47), so one pass settles.

*Effect on the live board:* fragile players fall (Butler #73 → #208, Porzingis #74 → ~#137,
Mark Williams #98 → #292), durable mid-tier players rise (Randle #100 → #79, Mikal Bridges
#144 → ~#106). Replacement still calibrates at rank 46 with 141 clearing. **Not yet measured
in the self-play harness**: `baseline_value` drives VOR, market price and opponent
imputation, so draft prices for fragile players drop. Re-run the harness before next
season's draft.

*Three tests pinned values the fix moved, and none was a regression.* (1) The completion
optimiser's pick-0 margin over the price-matched roster fell 0.068 → 0.045; scored against
both versions' reference fields the two completed rosters average the same (0.5485 vs
0.546), so the old margin was partly fit to its own mirror field — threshold now 0.03.
(2) "A punt leads at pick 0" was an eleven-category property still holding by 0.0009
(Punt REB 0.1592 vs Balanced 0.1583); now Balanced 0.1691, Punt FT% 0.1510, which matches
the harness's 86% Balanced (§23.6). Restated as "a punt stays within 80% of Balanced".
(3) The exclusive-wire fixture's two teams stopped wanting the same free agent, so its
control assertion fired; the fixture now opens Team 3 and Team 4, which do collide.

**20.29 — FIXED 2026-10-28. Low-volume shooters showed 100% and sub-40% FT%, from two
separate bugs.** Seen on the Player Stats tab: mid free-throw shooters at exactly 1.000 or
under .400, nearly all low-minute players whose preseason lines were normal.

*1. The parser threw away the precise percentage.* Hashtag prints `0.875 (0.3/0.3)`: a
three-place percentage and one-decimal volumes. The parser kept the volumes, so Sam
Hauser's FT read as 100% and Hugo González's `0.489 (0.2/0.5)` as 40%. Makes are now
`printed pct × attempts`. At starter volume the two agree to the third decimal; 13 of 428
preseason lines had an extreme percentage before, 3 after, all of them real.

*2. The live update cannot hold a low-volume shooter's percentage still.* Omega is in
absolute per-game units, fit on 24+ mpg regulars. Its makes error means a ~3-point FT%
error at their ~4 FTA a game; at 0.5 FTA the same absolute error means ~19 points, where two
seasons of logs measure ~4 at every volume. So a couple of games overwrote the prior. And
makes and attempts move separately, so near zero their ratio is anything: three games
without a free throw took a 74% shooter to 0.00/0.02, and `_feasible`'s clip of makes to
attempts printed exact 100%s. FTM is now re-derived from a beta-binomial update of the
percentage, `(K·prior + made) / (K + attempted)`, with `K = φ p(1−p) / σ²` and σ the
percentage error Omega implies at the fit population's RMS FTA (`reference_fta`, 3.994, a
new field in `covariance_fit.json` written by the build script). For a regular that is
exactly the linear update's weight on makes luck; it just cannot run away at low volume.
About 160 attempts at a .780 shooter, 82 at Giannis's .628.

*Free throws only, on measurement.* Replayed on 2025-26 (prior = regressed carry-forward,
as `check_live_update.py`), rest-of-season FT% RMSE weighted by attempts:

| prior mpg | n after | projection | linear update | rate update |
|---|---|---|---|---|
| 8–16 | 3 | 0.081 | 0.181 | **0.079** |
| 8–16 | 20 | 0.082 | 0.092 | **0.072** |
| 16–24 | 5 | 0.071 | 0.102 | **0.070** |
| 24+ | 5 | 0.051 | 0.059 | **0.050** |
| 24+ | 20 | 0.055 | 0.052 | **0.047** |

Worst single FT% miss 0.30 against 0.78. FTM and PTS RMSE equal or better. The same update
applied to FG% LOST from ~10 games for bench players (0.055 against the linear 0.048): shot
mix moves with a role, and the multivariate update learns it through 3PM, REB and attempts.
FT% is pure skill, so the rate update suits it alone.

*Counting stats were checked and are NOT broken.* Bench players do move 2–6× faster than
starters, but the carry-forward error by tier says their projections really are that much
worse in relative terms (FTA ±69%, AST ±77% at 6–12 mpg, against ±21% / ±18% at 32+), and
the linear update beats the projection on FGM and PTS at every checkpoint for 8–16 mpg
players. Omega does overstate absolute ATTEMPT error at the very bottom (FTA sd 0.91
against a measured 0.46 at 6–12 mpg) — recorded, not acted on.

*Live league after the fix:* live FT% ≥ .97 or ≤ .45 went from 14 players to 4, all real
(Mitchell Robinson, Topic, Quaintance, and Essengue, whose source line has no free throws
to shrink toward). Giannis moved #18 → #23 because his FT% is now his 25/42 pulled toward
.628 (.617); the linear update had moved it UP to .631 off rising attempts.

---

## 21. Invariants a redesign must not break

Each is asserted by the test suite and each encodes a bug that already happened. 370 tests
pass.

1. **Fit delta is exactly 0 for every candidate before the first pick**, under any strategy
   weights.
2. **The inflation ticker reads exactly 0%** pre-draft, and a room paying par leaves it there.
3. `mean(percentage impact)` over the reference pool is **exactly** zero.
4. `P(A beats B) + P(B beats A) == 1` to 1e-12 over all 240 ordered pairs — which requires an
   odd category count.
5. All 16 projected teams are bitwise identical at pick 0, so any z-score over them is exactly
   0 (hence `safe_zscore`'s relative tolerance).
6. `VIABILITY_FIT_WEIGHT + 2 × VIABILITY_REST_WEIGHT == 1`.
7. Slope-normalisation factors stay in a bounded band (~0.66–1.11).
8. **Settings are read at call time**, never captured at import.
9. **λ is pooled over a board**, never fitted per player.
10. A candidate who cannot improve the lineup has a marginal of **exactly** 0, not 5.6e-17 —
    and the display treats that as a *note*, not a valuation.
11. The continuation frontier is **monotone in remaining budget** (0 of 32 budget steps,
    `check_continuation.py`). *Read §20.7 before treating this as reassurance:* the running
    maximum makes monotonicity true by construction, so this check passes necessarily and
    has never been able to fail. It is a regression guard against someone replacing the
    frontier, not evidence that the frontier is good.
    The neighbouring claim — *monotone in the SIZE OF THE OPTION SET* — is the one that can
    fail, and does: see §20.16. It is not in this list because it is not currently true.
    `check_dollar_value.py --option-sweep` is where it is checked.
12. The default category set is the **nine the league scores**, not the validation universe;
    re-adding categories is one settings edit and moves the threshold with it.
13. **No two builds in the active menu concede the same set** (the generalised
    duplicate-Balanced bug) — *and every consumer asks for the ACTIVE menu*. §20.17 is what
    the second half costs when it is missing: the invariant held, and a caller that
    defaulted to the unfiltered superset walked straight past it.
14. A harness summary **records the league it was measured in** — and, since §20.19, the
    **opponent room** as well, and since §20.20 the room's **realised composition** rather
    than only its name. The name stopped being sufficient the moment `teams` became a
    setting anyone edits: a room that cycles is a different mixture at a team count that is
    not a multiple of its length. `compare_harness.py` refuses to difference two runs that
    faced different opponents, because its own control-seat safety check cannot catch it:
    both arms of a trial share the room, so the control differences to exactly 0.0000
    across two rooms and the check reads as a clean pass on a meaningless comparison.

---

## 22. What a second opinion would be most useful on

Ranked by what is at stake. "The current design is right" is an acceptable answer to each,
and §19 should be read first — most of the obvious alternatives already have measurements.

**To actually get one, paste §23** — it is a self-contained packet that defines its own terms
and carries the "already rejected" list, so a reviewer with no repo access can answer without
first being told what a G-score is. This section is the long form and stays the record; §23 is
the compressed, ranked version of it.

1. **The frontier still is not finding the maximum, and the baseline offset is no longer
   the reason.** §20.7 is fixed: seeding the option set with §9's imputation roster and its
   walk-down variants drove the baseline gap to zero at every state and every team count
   measured, and collapse fell hard nearly everywhere — 96.9% to 12.3% at nine teams. It
   left the cells where greedy already won bitwise untouched, which is what an addition to
   a maximum is supposed to do.
   What it did not fix is **twenty teams: 32.4% collapse on a gap of exactly zero, 43 of 46
   in the suspect bucket.** That combination is the useful question now, because it cannot
   be the offset and it was not the grid (§20.9 was grid-insensitive for the same reason).
   §20.8's suspect has since been measured and is **not** the answer. Option supply is now
   its own knob and sweeping it alone leaves twenty teams at 32.4% collapse flat across 9,
   17 and 33 generation levels, reaching 26.1% only at 65 — at 56 seconds a refresh. It
   moves other shapes a lot (thirty teams: a $9.98 median to $24.53 for one doubling), so
   the mechanism is real; it simply does not explain this cell. **That leaves twenty teams
   genuinely unexplained**, which is the most useful thing a second opinion could take a
   view on, and it should be taken with §20.16 in hand — the same sweep proved the
   "adding options can only raise the frontier" argument has a hole in it.
   Note that "just bid more" remains not free — the room already overpays for stars by
   1.41× early.

   *Sharpened 2026-09-24 by §20.20, and the cell is now worse and better understood.* At
   twenty teams and EIGHT spots collapse is **55.3%** and it is **exactly flat at 9, 17, 33
   and 65** generation levels — option supply cannot move it at all, where at seven spots
   it at least reached 26.1% by 65. But the bucket mix inverts: 77.5% of it is `inert`
   against 5.9% at twenty-by-seven, and `check_dollar_value.py` gives the reason in one
   number — the **median free marginal is −0.00257**, so the median above-replacement
   player added for nothing makes the projected roster worse. That is not a search failure,
   and it suggests the twenty-team question should be asked at seven spots specifically,
   where the same collapse is 94% `slot-cost`. **What option supply does move is the
   dollars**: the spread across ranks 5–30 goes $0.88 → $21.00 across the same sweep. The
   zeros and the prices are two different problems wearing one statistic, which is the
   same shape of mistake §20.8 found in `GRID_POINTS`.

2. **The linear aggregate as the static seed (§20.2, §19.10).** It over-charges extreme
   single-category weakness, and completing a roster by it buys almost nothing over a
   price-matched completion. Is there a **bounded** aggregate that preserves Rosenof's
   linearity result, or is the punt ensemble the right and only remedy?

3. **The punt temperature anneal.** Both endpoints (3.0 → 0.4, linear in fill fraction) are
   admitted guesses, and the LSE argument in §12 says the temperature is doing the work that
   option value would otherwise require. Is there a principled way to set it — and should the
   anneal run in fill fraction, or in something like the entropy of the viability
   distribution?

4. **Is the engine's nine-category result too good?** **+0.0879**, finishing 2.7/16 and
   never last, is still a large effect. **Both standing reasons to discount it have now
   weakened.** §20.18 records that the legal/illegal residual has flipped, so the edge sits
   with the drafts that field a legal five rather than against them; and §20.19 puts the
   engine in a room of fifteen opponents who bid the model's own prices with no stars
   premium and measures **+0.0844 [+0.0692, +0.0996]**, statistically indistinguishable from
   the price-taking room. What is left of the question is sharper and smaller: **no simulated
   opponent plans a budget across the draft**, and the continuation frontier is precisely a
   budget-allocation device, so the engine holds a structural advantage that no room built so
   far removes. The next falsification is an opponent that reserves money for the slots behind
   the one in front of it.

5. **Should the blend read the room?** §20.19's uncomfortable finding: the ensemble's leading
   build is Balanced in 86% of drafts pooled over seven rooms and **92% in a room where all
   fifteen opponents are hard punters**. The engine does not tilt against what the field is
   building, and it structurally cannot — at pick 0 every opponent projects identically
   (invariant 5) and the viability components never read opponents' realised builds.
   `infer_opponent_strategy` already infers them for the opponent bid model. Should that
   signal reach the blend, and what would stop it chasing noise off three real picks?

6. **Is a sharper blend the right trade, and what should be watching the spend tail?**
   §20.14 removed two builds on intervals below zero and the A/B returned +0.0114, CI
   [+0.0023, +0.0206] — the only outcome move in this round of work. It also cost a
   significant −$1.17 of spend with the minimum falling $182 → $142 (§20.18), and the
   suspected mechanism is the same concentration that produced the win: fewer builds, sharper
   preferences, a pickier bidder that sometimes cannot spend its last dollars. If that is
   right, the menu has a size that trades win rate against spend completeness, and nothing in
   this model currently knows that. Is the answer a smaller menu with a floor on spendability,
   a different anneal (item 3), or is a $142 draft in 200 simply the price of being right more
   often?

7. **Category independence in the DP (§19.25)**, now that the two collinear categories are
   gone and the estimated effect (±0.02–0.03) sits at the edge of what N=200 resolves. Worth
   a Gaussian copula, or is that chasing noise?

8. **Whether the board should sort by live personal value rather than static baseline**, and
   what the right scalar is for a row whose builds disagree (§13) — given that `max_s Δ` has
   already been measured and rejected (§19.1).

---

## 23. A self-contained packet for a second opinion

**Everything from here to the end of the document is written to be pasted into a fresh
reviewer with no access to this repo.** It defines its own terms, carries its own numbers,
and says what has already been tried so a reviewer does not spend their effort
re-proposing it. It is a *summary* — where it and the sections above disagree, the sections
above are the record.

> ⚠️ **The live league is 20 teams × 7 roster spots** as of 2026-09-24 — the team count
> moved and the roster did not. This packet was written when 20 × 8 was expected, so every
> 20 × 8 figure in it (55.3% collapse, the $0.88 plateau, Balanced falling to last) describes
> a shape that was not adopted. Where a 20 × 7 column exists it is the live one. The
> nine-roster-spot literals that used to sit in §4, §7 and §9 (κ = 18/17, "$13.62 per unit of
> VOR", "full 9-man roster", "near $22") were corrected on 2026-09-25 and now read at
> 20 × 7. §20.13 records what changed and what deliberately did not. Every *measured* figure
> in this brief still carries the league it was taken at, and most of them are 16 × 7.

### 23.1 What the system is

A single-user local tool for one **auction** fantasy basketball draft. It shows a board of
players and, for each, a **suggested maximum bid** — the price above which you should walk
away. There is no ML and no training loop: it is a projection source, a statistical value
model, and a decision-theoretic pricing layer. The operator drafts against real humans; the
tool has to be right on draft night, once.

**The league.** Head-to-Head, Most Categories: each week you play one opponent and win by
taking a majority of the scored categories. Nine categories — FG%, FT%, 3PM, PTS, REB, AST,
STL, BLK, TO — with TO negated and two of them (FG%, FT%) being **ratios**, where a player's
effect depends on attempt volume rather than their own rate. Majority is 5 of 9, derived from
the live set at call time. An even category count is refused because every complementarity
identity in the codebase assumes ties are impossible.

**Currently 20 teams × 7 roster spots**, $200 budget, $1 minimum bid, all seven active
daily, plus 2 IR slots the model does not represent (§20.22). The team count moved from 16 on
2026-09-24; the roster has been seven since well before that. A 20 × **8** shape was measured
in §20.20 while it was expected and was **not** adopted, so its figures are hypothetical.
Every league parameter is a runtime setting read at call time, never captured at import.

### 23.2 The pipeline, and the terms a reviewer needs

```
projections (saved HTML)  →  weekly mean/variance per player per category
  →  G-scores  →  aggregate × availability = baseline_value
  →  replacement level (searched)  →  VOR  →  market_price
  →  [live] imputation → Model B marginal → punt ensemble → continuation frontier
  →  willingness-to-pay curve → SUGGESTED MAX BID
```

**G-score.** A Z-score that additionally discounts categories that swing week to week:
`G_c = (mean_c − anchor_c) / sqrt(σ_c² + κ·τ_c²)`, where σ is *between-player* spread and τ
is *within-player* week-to-week noise. With τ=0 it reduces exactly to a Z-score. κ =
2N/(2N−1) for N contributing players — **14/13 ≈ 1.0769 at the live 7 spots**. Anchors are
bootstrapped off the top 200 rather than the full ~430 pool, because scoring everyone
against their own mean drags the "average player" down and miscalibrates replacement badly.
Percentage categories use a volume-weighted `p̄ = Σmakes/Σattempts`, which is forced by an
algebraic identity, not chosen.

**baseline_value** = `Σ_c G_c × (games_played/82)`. The sum is a linearised sort key, not the
final value.

**Replacement level** is *searched*, per position, by requiring that the number of players
clearing it league-wide equals `teams × roster_spots`. **Rank 46 at the live 20×7**, against
rank 37 at 16×7 and rank 52 at the unadopted 20×8.
Reading the league's position minimums as demand instead puts it wildly off. **VOR** =
baseline_value − replacement level at the player's best-eligible position.

**market_price** = VOR × (spendable budget / Σ positive VOR). **This is a prediction about
what the ROOM will pay, not what the player is worth to you** — the two are deliberately
separate objects. **$17.82 per unit of VOR at the live 20×7**, against $19.96 at 16×7.

**Imputation.** Every team, including the opponents, is projected to a *full* roster by
filling empty slots with real undrafted players at a sequential budget walk-down. Without
this, every team looks catastrophically incomplete early, every counting category reads ~0%,
and the board is noise. At pick 0 all teams are bitwise identical, which is what makes the
neutral baseline exact.

**Model B — the objective.** Not a linear sum of category win probabilities, but
`U(roster) = Σ_opp w_opp · P(win ≥ 5 of 9 against that opponent)`. Per-category probability
from a normal approximation on the difference of weekly totals; the majority probability from
a **Poisson-binomial DP** over the nine per-category probabilities (which assumes categories
are independent — see 23.6). Opponents softmax-weighted by projected strength, because you
play a league and not an average. `marginal(p) = U(roster+p) − U(roster)`. The majority
threshold is what makes the objective **composition-sensitive**: winning five comfortably
beats winning four hugely and losing five narrowly, and a linear sum cannot say that.

**The punt ensemble.** A "punt build" concedes a category to win the rest. Eight builds are
active (Balanced, Punt FT%, Punt 3PM, Punt TO, Punt REB, Punt PTS, Punt FT%+TO, Punt
FG%+AST — re-curated at 20 × 7, §20.25); each
gets a **viability** score and a softmax **blend weight**, and every player is priced through
the weighted mean across builds rather than through the single best build. Temperature anneals
3.0 → 0.4 as the roster fills.

**The continuation frontier.** `V(b)` = the objective of the best complete roster you could
still afford on `b` remaining dollars, maximised over a generated set of completions. The
**willingness-to-pay curve** is `wtp(P) = V(B − P) + marginal(candidate) − V(B)`, and the
**suggested max bid (a.k.a. walk-away price)** is where that curve crosses zero. This is the
product. `V` is monotone in budget by construction — a running maximum over a nested
feasible set — so that guard passes necessarily and is a regression test, not evidence.

### 23.3 The evidence: a self-play harness

Nineteen (or fifteen) bot seats with persistent per-player tastes run a simulated auction.
**Paired trials:** the same seed drives one draft with the engine in your seat and one with a
bot there, and the difference is the measurement. Scored by an **independent resample
scorer** that shares no variance model with the engine — real player-weeks drawn from real
game logs, donor weeks rescaled so expected production *is* the projection. That is what
stops the engine being graded by its own assumptions.

| | **20 × 7 (LIVE, N=200)** | 16 × 7 (was shipped, N=200) | 20 × 8 (never adopted, N=100) |
|---|---:|---:|---:|
| engine − control, resample | **+0.1238** [+0.1093, +0.1383] | +0.0879 [+0.0764, +0.0994] | +0.1380 [+0.1141, +0.1619] |
| beat its own control | **90%** | 85% | 93% |
| mean rank | **2.77 / 20** | 2.7 / 16 | 2.4 / 20 |
| dead last | **1 of 200** | 0 of 200 | 0 of 100 |
| spend of $200 | **$197 (min $164)** | $197 (min $142) | $197 (min $174) |
| legal starting five | **76% (control 83%)** | 76% (control 86%) | 88% (control 89%) |
| **control seat score** | **0.5028** | **0.5037** | **0.5145** |

The control row is the check that makes the columns readable: a price-taking bot in a
symmetric room is pinned near 0.50 by construction at every shape, and it is. **The three
columns are different leagues and are NOT differenceable** — a raw delta is worth different
amounts where the achievable spread differs. The middle column is where almost every *other*
number in this packet was measured; the left column is the league the tool will actually be
used in, and 20 × 8 was measured while it was expected and then not adopted.

Two things to be suspicious of in the live column rather than take on trust. It **finished
dead last once** where every earlier run recorded zero — one draft in 200 from twenty seats,
but the first occurrence. And the **legality deficit did not close**: 76% against a control's
83%, which §20.20 had read as fixed at 20 × 8 (88% vs 89%). That turned out to be the eighth
roster spot leaving three flex slots behind the five position minimums, not anything the team
count did, so at the adopted seven-spot shape the deficit is exactly where it was.

**The edge has been attacked and survived twice.** (1) In a room of opponents who bid the
model's own prices with the "stars premium" removed — the strongest non-planning market that
could be built — it reads +0.0844 [+0.0692, +0.0996] against +0.0854 in the price-taking
room. So it is not collecting a star-mispricing spread. (2) The drafts that field a legal
starting five now score *better* than the illegal ones, so it is not being bought in a
currency the scorer ignores.

**Known limits of the harness.** No simulated opponent **plans a budget** across the draft —
they bid on the lot in front of them and never reserve for the slots behind it — and the
continuation frontier is precisely a budget-allocation device, so the engine holds a
structural advantage no room built so far removes. No opponent bids to deny a rival. SEM is
~0.008 at N=200, so anything worth less than ~0.02 of win rate is invisible. Players are
resampled independently, so a league-wide light-schedule week never happens.

### 23.4 What the pending settings change does

**Structurally invariant, exactly.** At 20 × 8: inflation at pick 0 `+0.000000`; all 20
projected teams bitwise identical at pick 0; complementarity `P(A beats B) + P(B beats A) = 1`
to `0.000e+00` across all 380 ordered pairs; the auction sells 160 of 160 lots; replacement
clears at 161 against a target of 160; the frontier gate still returns 0 of 32 budget
inversions. Nothing in the model is fitted to league structure, so this is what should have
been expected — and it is now checked rather than asserted.

**Two things get better.** The legality deficit (engine 76% vs control 86% at seven spots)
closes to 88% vs 89%, and completed-roster legality across simulated drafts goes 81.2% →
91.2%, because five position minimums now leave three flex slots instead of two. The
underspend tail recovers, minimum $142 → $174.

**One thing degrades, and it is the product.** The suggested-max-bid column at 20 × 8:

| | 16 × 7 | 16 × 8 | 20 × 7 | **20 × 8** |
|---|---:|---:|---:|---:|
| rows priced | 112 | 129 | 142 | 161 |
| collapsed to $0 | 16.1% | 27.9% | 35.9% | **55.3%** |
| distinct dollar answers among non-zero rows | 20/94 | 18/93 | 17/91 | **10/72** |
| spread across ranks 5–30 | $51.76 | $24.33 | $14.19 | **$0.88** |

Twenty-six consecutive players are priced within **88 cents** — several genuine stars and
several ordinary starters all at ~$36.5, against market prices from $33 to $63.

**The zeros and the plateau are two different problems.** 77.5% of the zeros are players who
cannot improve your projected roster at any price, and the reason is one number: at 20 × 8 the
**median above-replacement player has a NEGATIVE free marginal** (−0.00257, against +0.04399
at 16 × 7) — adding them for nothing makes your roster worse, because 161 players clear
replacement and you have 8 slots. That is arithmetic. The **plateau** is a search artefact:
sweeping the number of budget levels the completion generators run at (`OPTION_POINTS`) from
9 to 65 leaves collapse at **exactly 55.3%** while the rank-5-to-30 spread goes **$0.88 →
$21.00**. `V(b)` at nine levels is a staircase with $15–$20 flats, and every candidate whose
marginal lands inside one flat crosses at the same price.

**And the blend is not roster-size invariant.** Build weights at pick 0:

| | 16 × 7 | 20 × 7 | **20 × 8** |
|---|---:|---:|---:|
| Punt FT% | 0.2105 | 0.2216 | 0.2024 |
| Balanced | 0.1870 (2nd of 7) | 0.1742 (2nd) | **0.1057 (LAST of 7)** |

It is the eighth roster spot, not the team count, that demotes Balanced from second to last.
The punt menu's curation — which builds earn a seat at all — was measured at 16 × 7 and has
**not** been re-measured at the new shape.

### 23.5 Already measured and rejected — please do not re-propose these

* **Price each player at their best punt build (`max_s Δ`).** Overstates by 322% on average
  and is an upper bound on *every* candidate. The current weighted blend is much closer to
  the decision-theoretic object (rank correlation 0.965 vs 0.863).
* **Complete the roster by nearest price, or by `baseline_value`.** Both replaced by the
  frontier; the nearest-price rule was the largest structural defect in the model's history.
* **Isotonic regression / PAVA to force the WTP curve monotone.** Treating the symptom; the
  frontier's running maximum makes it monotone by construction.
* **Tuning the price grid to fix curve collapse.** The collapse rate is *structurally*
  independent of price resolution (a curve collapses on the $0 sample, which exists at every
  resolution).
* **Tuning any of the GUESS-tier constants.** A sweep of every one produced confidence
  intervals straddling zero. **Standing rule: nothing moves on an interval that straddles
  zero**, and the FITTED constants have real data fits behind them.
* **A hardcoded majority threshold**, a mean-of-percentages percentage anchor, `sqrt()`
  durability, an opponent ceiling on the max bid, per-player opponent λ, and pricing
  strategy dispersion as a premium — all measured and all rejected.
* **Measuring a star's true break-even price in this harness.** Failed structurally three
  times, not for want of samples: the simulated room overpays for stars by 1.41× early, so
  the harness cannot answer it.

### 23.6 Where a second opinion is actually wanted, ranked

1. **The frontier does not find the maximum at large leagues, and option supply is only half
   the story.** At 20 × 8 the collapse rate is flat at 9, 17, 33 *and* 65 generation levels
   while the *dollars* move 24×. So the zeros and the prices are two failures wearing one
   statistic. Is generate-then-maximise the wrong shape here, and is there a formulation
   (knapsack-style, Lagrangian on the budget, anything that reasons about the slot rather
   than enumerating rosters) that gets a smooth `V(b)` without paying 4× the wall clock?
2. **Should the plateau be fixed at all, and how would we know?** Raising option supply is a
   knob that exists and is measured. But a flat walk-away at $36 in a room that overpays for
   stars still buys whatever comes cheap, so the harness may be structurally blind to a
   defect the operator sees every time they look at the screen. **How should a
   decision-support tool be graded when its scoreboard and its readability diverge?**
3. **The linear aggregate `Σ G_c` over-charges extreme single-category weakness** (a player
   who is elite at eight categories and catastrophic at one). Is there a **bounded**
   aggregate that preserves the linearity result the design rests on, or is the punt ensemble
   the right and only remedy?
4. **The blend never reads the room.** The ensemble picks Balanced in 86% of drafts pooled
   over seven opponent archetypes — and 92% in a room where every opponent is a hard punter.
   It structurally cannot tilt against the field: at pick 0 every opponent projects
   identically, and the viability components never read opponents' realised builds. The
   opponent inference already exists for the bid model. Should it reach the blend, and what
   stops it chasing noise off three real picks?
5. **Is the engine's result too good?** +0.1380 at the prospective shape, never last in 100
   drafts out of 20 seats. Both standing reasons to discount it have weakened (see 23.3). The
   sharpest remaining one is that **no opponent plans a budget**. Is that enough to explain
   an effect this size, and what is the cheapest opponent that would falsify it?
6. **Category independence in the Poisson-binomial DP.** The two collinear categories are
   gone and the estimated effect of modelling covariance sits at ±0.02–0.03, right at the
   edge of what N=200 resolves. Worth a Gaussian copula, or is that chasing noise?
7. **Two IR slots are about to exist and the model has no concept of one.** Availability
   discounts a player's *production* for games missed, which stays correct, while the roster
   slot they occupy while injured is priced as fully consumed, which stops being true. 30
   players carry availability below 0.75 and above $1, holding 13.7% of the room's money. The
   complication: the projection source's games-played column blends load management with
   genuine long-term absence, and only the second is IR-eligible. **Is there a principled
   correction here, or is the honest answer that the data cannot support one?**

### 23.7 The rules this project holds itself to

Offered so a recommendation can be shaped to be actionable rather than declined.

1. **Nothing moves on a confidence interval that straddles zero.** A negative point estimate
   is not a conviction.
2. **A number carries the league and category set it was measured at.** Numbers do not
   survive rule changes, and two runs under different rules are not differenceable.
3. **One change per measurement window.** Two model changes at once is how a result becomes
   unattributable.
4. **Constants have provenance** — FITTED (a data fit behind it), STRUCTURAL, or GUESS — and
   tuning a GUESS against a small sample has already been measured to be placebo.
5. **Settings are read at call time**, never captured at import.
6. **Soundness can justify a change that the scoreboard does not.** Two fixes have shipped on
   delta-neutral intervals because a maximum losing to a point inside its own feasible set is
   a defect whatever the win rate says. The converse also holds: a knob is not raised because
   a board *looks* better.
7. This is a solo personal project. Simplicity beats abstraction; an elegant redesign that
   cannot be verified before draft night is worse than a known, measured flaw.
