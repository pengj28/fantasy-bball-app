# The suggested-max-bid board: every modelling choice, end to end

A complete description of the model behind the live auction board in this repo, written
to be handed to an outside reviewer for a second opinion. It states what each layer
computes, *why* it was built that way, which numbers have data behind them, and what has
already been measured to be wrong. Nothing here is aspirational: every "measured" claim
comes from a run that is recorded in `docs/PLAN.md` or a commit message.

---

## 0. The league, which is fixed and not up for redesign

- 16 teams, $200 auction budget each, $1 minimum bid, 9 roster spots.
- **Head-to-Head, Most Categories.** You win a week by taking a majority of categories.
- **11 categories** (added PF and FGMI on 2026-09-18): FG%, FT%, 3PM, PTS, REB, AST,
  STL, BLK, TO, PF, FGMI. Three are negated (TO, PF, FGMI — lower is better).
  Majority = `11 // 2 + 1` = **6 of 11**, derived from the active set at call time, never
  stored as a constant.
- Daily lineups, 7 active players per day. So of a 9-man roster, the model treats the
  **top 7 as contributors** and the bottom 2 as non-contributing.
- Position minimums PG/SG/SF/PF/C ≥ 1, max 3 centres. These are *minimums*, not demand.
- The category count must be **odd** — settings validation refuses an even set, because
  every complementarity invariant in the codebase assumes ties are impossible.

## 1. The pipeline

```
Hashtag projections (saved HTML)
  → identity resolution → PF model → manual overrides          [pool.py]
  → weekly mean/variance per player per category               [variance.py]
  → G-scores (static per-category value)                       [gscore.py]
  → aggregate G-score × availability = baseline_value
  → per-position replacement level → VOR                       [replacement.py]
  → exchange rate $/win-unit → market_price                    [market.py]
                                                  ──── static, cached, never moves ────
  → draft state (append-only log, fully re-derived)            [state.py]
  → all 16 rosters imputed to 9 players                        [imputation.py]
  → Model B: marginal value = Δ P(win ≥6 of 11 | top-weighted) [marginal.py, winprob.py]
  → punt ensemble: 12 builds, viability-weighted, slope-normalised  [punt.py]
  → fit delta (live blend − neutral blend)                     [live.py]
  → opponent bids (gen 2) → expected clearing price            [bids.py]
  → willingness-to-pay curve in price → zero crossing          [wtp.py]
  → MAX BID = min(crossing, feasibility cap)
  → expected surplus = max bid − expected clearing price       [live.py]
```

Everything above the dashed line is draft-state-independent and cached on the projection
file's mtime plus a settings version counter. Everything below recomputes on every pick.

---

## 2. Projection input layer

**Source.** A hand-saved Hashtag Basketball "Rest of Season Projections" page, per-game
averages, with ESPN position/ADP mapping (the real auction runs on ESPN and eligibility
genuinely differs by provider). Parsed by header text, never by column index, because the
site's category checkboxes add and remove columns.

**No percentage is ever stored.** The schema has `fgm/fga/ftm/fta` and derives FG%/FT% on
read. This is load-bearing: a player's effect on a *team's* aggregate percentage depends
on attempt **volume**, not on their own rate, so storing a bare percentage throws away the
information that makes percentage categories tractable. A source that can't supply
makes/attempts is disqualified.

**FGMI is derived**, `fga - fgm`, as a property rather than a field, so no override or
fixture can put it out of step with its own definition.

**PF is modelled, not sourced.** No public projection system forecasts fouls — Hashtag,
DARKO and ESPN (who run this league's scoring) were all checked. The model:

```
pf/game = shrunk PF/36 × projected MPG / 36
shrunk  = league_mean + 0.747 × (raw_PF/36 − league_mean)
```

The split is the whole trick: PF/36 carries year-to-year at r = 0.761–0.786, PF/game only
at 0.665–0.670, because the per-game number moves whenever minutes move — carrying it
forward smuggles in a stale minutes forecast. Measured against the next season (n=305):
RMSE 0.335 / r = 0.859, vs 0.447 for a shrunk per-game carry and 0.598 for the league
mean. That r beats TO's own year-over-year carry (0.810), a category *with* a source.
Basketball-Reference's SPS foul projections independently agree at r = 0.965.

The rate table is **precomputed and committed** (37 kB JSON) rather than fitted at
runtime, because fitting it needs two seasons of gitignored game logs plus a network call,
and draft night must not depend on that. Coverage is 387/428; inside the 144-man rostered
tier only five players fall back to a positional prior, and all five have no NBA person id
at all. Prior-sourced rows are flagged with a `?` on the board and counted in the footer.

**GP shrinkage is OFF.** Hashtag's GP column is already a forecast (they price in age,
injury history, load management), so shrinking it again double-counts the regression and
flattens exactly the durability spread the source is being paid for. The shrinkage
constant (0.486) exists for sources that publish a historical game count instead.

**Manual overrides are applied last**, after everything else, and unknown field names
raise rather than being ignored — a typo'd override that silently does nothing is the
worst failure mode available here.

---

## 3. Weekly moment model

Everything downstream is about *a week*, because the league is weekly H2H. Two sources of
randomness compose.

**Schedule variance.** A week is not a fixed number of games; real (team, ISO-week) counts
range 2–5. Fitted from a full season: `GAMES_PER_WEEK = 3.28`, `GAMES_PER_WEEK_VAR =
0.592`. With availability `a = gp/82`:

```
E[G_played]   = 3.28 · a
Var[G_played] = 0.592 · a²  +  3.28 · a · (1 − a)
```

The second term is binomial thinning — a player who misses a fifth of their games has
week-to-week variance even on a perfectly regular schedule.

**Counting categories.** For per-game rate `r`:

```
E[week]   = E[G] · r
Var[week] = E[G] · φ_c · r  +  Var[G] · r²
```

The `Var[G] · r²` term **dominates** for high-rate categories — for a 30 PPG player it
contributes 0.59 × 900 = 531 against ~3.28 × 30 × φ from per-game noise. An earlier build
omitted it entirely, which meant ~⅘ of PTS variance was missing and every category win
probability was pushed toward 0/1.

**Quasi-Poisson dispersion `φ_c`**, fitted as each player's within-season residual sum of
squares around *their own* mean rate (so between-player skill variance never enters):

| pts | reb | ast | fg3m | stl | blk | tov | pf | fgmi |
|---|---|---|---|---|---|---|---|---|
| 3.301 | 1.490 | 1.320 | 1.201 | 1.093 | 1.128 | 1.050 | 0.945 | 1.207 |

PTS came out far noisier than the literature-informed guess of 2.0. That **flips** the
naive intuition that high-volume categories are the most reliable to win, and that
ordering drives the entire punt calculus. PF is *under*-dispersed (φ < 1) because fouls
are capped at 6 by rule, so the Poisson upper tail cannot happen.

**Percentage categories carry two variances.** Attempts are held deterministic at their
expected value and makes carry binomial variance, `Var(makes) = attempts · p(1−p)`, giving
`Var_shoot(ratio) = Var(Σmakes) / (Σattempts)²`.

Phase 12's S4 added the second. The old claim — that a heavy or light week moves makes and
attempts together so the schedule cancels in a ratio — is true for *one player's* percentage
and **false for a team ratio over heterogeneous shooters**: if your 92% free-throw guard
plays four games in a week your centre plays two, the team's FT% is dragged up, and nothing
cancels because the players being reweighted shoot at different rates. First-order in the
weekly game counts, with `m`/`a` per-game makes and attempts, `V` the variance of a player's
weekly game count, `D = Σ E[G]·a` and `P = N/D`:

```
∂P/∂G_i    = a_i(p_i − P) / D
Var_sched(P) ≈ ( S1 − 2P·S2 + P²·S3 ) / D²
  S1 = Σ m²V      S2 = Σ m·a·V      S3 = Σ a²V
```

All three are plain per-player sums, so this costs three columns per percentage category
and leaves additivity — and the whole vectorised candidate batch — untouched. It is
**exactly zero** when every player shoots the team rate, recovering the old cancellation as
the special case it always was.

Measured at **+3.4% of FG% variance and +3.3% of FT%** on the real top-9 lineup, against
Phase 11's predicted +10.1% and +17.4%; the sizing did not reproduce. Neither did the
calibration evidence behind it — see the note on β below.

**`G_i` is treated as independent across players**, here as everywhere. Two players on the
same NBA team share a schedule exactly, so this understates the term for a roster stacked
on one club. That is a third dependence, distinct from the counting/percentage covariance
the Poisson-binomial DP already assumes away, and neither is modelled.

**Availability enters linearly, exactly once.** `DURABILITY_EXPONENT = 1.0` in both the
static and live layers. An earlier build used `sqrt()` in the static layer only; the two
layers then disagreed precisely at fragile stars and produced a phantom positive fit-delta
on injury-prone players. Noise-damping belongs in the input (GP shrinkage), not the output.

---

## 4. Static value: G-scores

Rosenof, arXiv:2307.02188. For a counting stat M:

```
G_M(q) = ( μ_M(q) − μ̄_M ) / sqrt( σ_M² + κ · τ_M² )
```

- `μ_M(q)` is the player's own weekly mean.
- `σ_M` is player-to-player SD across the reference pool. **That term alone is a Z-score.**
- `τ_M²` is the reference pool's *mean per-player weekly variance*, E[τ²]. Adding it is
  the whole point: a category that swings wildly week to week is less reliable to win in
  H2H, so its leaders deserve less credit. Z-score is the τ = 0 special case.
- `κ = 2N/(2N−1)` with N = 9 contributors ≈ 1.059 (it was 1.077 at N = 7, before phase
  12's S3), a finite-team correction for the
  player being valued contributing their own weekly variance. Second-order.

**σ and τ are category-level pool constants, not per-player.** This is not a
simplification — it is what makes the G-score an *affine function of the player's own
mean within a category*, which is what makes the paper's theorem
`E[cats won] = ½[n + const · Σ_c G_c]` hold. A per-player denominator would break the
linearity and the aggregate would stop being the linearised player value everything
downstream relies on.

**Units discipline.** μ, σ and τ must all be weekly. Feed season totals into the same
ratio and τ becomes numerically negligible against σ, which silently collapses the
G-score back into a plain Z-score. Nothing errors; the numbers just quietly get worse.

**Reference-pool bootstrap.** Scoring the full ~580-player pool against its own mean
includes garbage-time and two-way players, drags down the "average player", and badly
miscalibrates replacement level — only 45 of 582 cleared replacement instead of ~144. So:
pass 1 scores everyone against the full pool purely to get a ranking; pass 2 re-derives
the anchors from the top **200** and rescores everyone against those. One pass settles.

**Percentage categories use a volume-weighted impact quantity:**

```
i_P(q) = ( a_P(q) / ā_P ) · ( p_P(q) − p̄_P )
```

`p̄` **must** be the volume-weighted pool percentage (Σmakes / Σattempts), not the mean of
per-player percentages, because that is what makes `mean(i)` *exactly* zero over the
reference pool: `Σ a_q(p_q − p̄) = Σ makes_q − p̄ Σ attempts_q = 0` by definition. A
mean-of-percentages leaves a systematic offset in every percentage G-score. A test asserts
the identity. Consequence the formula is chosen for: a 90% FT shooter at 2 FTA/game is
roughly neutral; the same shooter at 9 FTA/game is category-defining.

**Aggregation:**

```
aggregate      = Σ_c G_c                          # LINEAR sum of 11 G-scores
baseline_value = aggregate × (gp/82)^1.0
```

`baseline_value` is the sort key for the whole board and the input to replacement/pricing.

> **Known weakness (measured, Finding 11.1).** The linear aggregate over-charges extreme
> single-category weakness. Giannis has `G_ft% = −3.70` in a category whose whole G-score
> spread is 0.45. Attempt-weighting is correct (.627 on 11.0 FTA really is
> category-defining), but a linear sum charges all 3.70, while the actual threshold
> objective **cannot lose a category more than once**. Board says #44 / $22; his true
> marginal rank is #24 balanced and **#3 under Punt FT%**. The punt ensemble is the
> designed remedy and it does see him (+0.108 of objective under Punt FT%) — but the board
> shows him no punt chips for a separate display reason (§12).

---

## 5. Replacement level and VOR

Replacement is computed **per position**, because the league enforces position
constraints: the 40th-best centre is scarcer than the 40th-best guard, and ignoring that
systematically underpays for bigs.

**The rank is calibrated, not assumed.** The naive reading of "at least one starter per
position" gives rank = 16, which cleared only ~45 of 582 players when the league actually
rosters 144. The position rule is a *minimum*, not real demand. So: binary-search the
smallest per-position rank threshold that puts `teams × roster_spots = 144` players over
replacement at any eligible position. The qualifying count is monotone non-decreasing in
rank, so binary search is valid. It self-calibrates when league size or pool depth change.

**Flex convention:** a multi-position player is measured against the **lowest** (easiest)
replacement level among their eligible positions. Never penalised for extra eligibility.
Distinct players are counted, not per-position sums, so a dual-eligible player is one body.

**Replacement levels are static and never recomputed from the shrinking undrafted pool.**
Recomputing live would make the positional floor gyrate with the arbitrary order players
happen to get bought in, which is not what "replacement level" means — it is a property
of the player population, not of who is left.

```
VOR = baseline_value − player_replacement_level
```

---

## 6. Market price and inflation

```
$/unit         = (remaining budget across all teams − $1 × still-required slots)
                 / (remaining POSITIVE VOR in the undrafted pool)
market_price(p) = max($1, VOR(p) × $/unit)
```

The `− $1 per still-required slot` term is what makes the arithmetic honest: every team
must leave a dollar for each unfilled spot, so that money was never biddable.

Only **positive** VOR counts in the denominator. Summing signed VOR would let the long
sub-replacement tail cancel real value and inflate the rate.

**Inflation is emergent, not a module.** Replacement levels are static, so only the
numerator and denominator move; the rate re-solves itself after every purchase and the
live-vs-frozen ratio *is* the buy-now-or-wait ticker. Direction: **overpaying drains the
numerator faster than the denominator, so the rate FALLS.** A rising ticker means the room
is being *thrifty* and the remaining talent is about to get expensive. (The original spec's
prose said the opposite; the formula is right and the prose is wrong.)

**Two rates, not interchangeable.** The **frozen** pre-draft rate is what all roster
imputation converts with, forever. The **live** rate prices the board. Imputation must use
the frozen one or the computation is circular: the live rate needs remaining VOR, which
needs to know who is imputed onto which roster, which needs a rate.

> **Known weaknesses.** (a) `market_price` is a model of **worth**, not of **cost** — the
> room is reading ESPN values and will not price a $140 Jokic, a $50 Kessler or a $1 Jaren
> Jackson Jr. (b) At 11 categories the linear aggregate's spread *compresses* (sd 2.56 →
> 1.52), because PF and FGMI are both negatively correlated with the sum of the other
> nine. Total VOR above replacement fell 38% while Jokic's own fell 20%, so his *share*
> rose 3.52% → 4.57% and a fixed $3,056 hands him more dollars. Every top price is now a
> bigger share of a smaller denominator: shifting replacement rank by ±8 moves the top
> price ±26%, against ±8% at nine categories. Not wrong, but not defensible to the dollar.

---

## 7. Draft state

Append-only event log, **fully re-derived on every mutation**. 16 × 9 = 144 purchases;
folding that list is free next to the valuation pass, and incremental updates are exactly
where event-sourced systems grow bugs that appear only after an edit to an old event.

Per team: `max_bid = budget_remaining − min_bid × (unfilled − 1)`, and 0 for a full roster.

**Only physical constraints are enforced** (can't buy an owned player, can't spend money
you don't have). **Position eligibility is deliberately not enforced** — the real league
lets you buy anyone and sort the lineup out later, so eligibility is surfaced as advice.

`fill_fraction()` (league-wide roster fill, 0→1) is what the punt temperature anneals on.

---

## 8. Imputation — the structural core of the live layer

**Every team is projected to a full 9-man roster, including yours.** Real picks plus
budget-appropriate stand-ins. This fixes two failures that each killed an earlier build:

1. **Marginal value against an empty slot is the wrong counterfactual.** With
   actual-picks-only rosters, one pick in, every marginal came out around 1e-5 and fit
   delta was uniformly negative junk. The alternative to buying player C is not "nothing";
   it is the budget-appropriate stand-in that slot would otherwise get.
2. **An all-empty room is degenerate.** A team with 0 real players nets ~0 win probability
   against a full 9-man opponent no matter who is added, so fit delta collapsed to roughly
   "live value" for everyone — not a signal at all.

**The stand-in is a real undrafted player**, not a synthetic average line. Slot target:

```
target = (budget_left − min_bid × (slots_left − 1)) / slots_left     # ≥ min_bid
```

worked sequentially, subtracting each stand-in's **frozen** price from `budget_left`, so
an expensive first stand-in leaves cheaper ones behind it. Conversion uses the frozen price
(circularity, §6). Selection is a bisect into the price-sorted available list, then walk
outward to the nearest player that passes position guidance; a second unconstrained pass
runs if the thin late pool has nothing acceptable, because imputing an awkward roster is
better than imputing none.

**Imputation is per-team independent** — it is a statistical "what a player at this price
looks like", not a reservation, and two teams may impute the same player. That
independence is what makes re-imputing a *single* team cheap, which the entire
willingness-to-pay lookahead depends on.

**Lineup = the whole roster, since phase 12's S3.** `contributors = roster_spots`, measured
rather than assumed: against the real 2026-27 NBA calendar the daily 7-slot cap costs
**0.915% of player-games and 0.201% of roster VOR**, while the old top-7-of-9 rule discarded
**4.493%** of VOR — 22× the effect it was approximating. No congestion haircut is applied;
0.2% is an order of magnitude below the harness's SEM. The retired rule and its stated
consequence follow, because they explain findings recorded below: once a team's top 7 were
locked in, an 8th or 9th player's marginal value was
genuinely ~0.

**Strength = sum of baseline value over the full roster** (not the lineup), used only for
opponent weighting.

**Consequence worth naming:** because your own base is the projected roster, `live ==
baseline` at pick 0, so **fit delta is exactly 0 before the first pick** and grows only as
real picks differentiate you. That identity is the phase checkpoint, and the neutral
anchor is built by running this same code on an *empty draft* rather than a special-cased
path, so the identity is true by construction rather than by coincidence.

**Opponent weighting.** `softmax(1.5 × z(strength))` over the 15 opponents. The objective
is "beat the top teams", not "beat the average team" — an average-opponent win rate can be
inflated by farming weak teams, which wins nothing in a league that pays out for finishing
high. The "flat prior early, sharpens later" behaviour costs nothing extra: at pick 0 every
imputed roster is near-identical, so every z-score is ~0 and the softmax is flat by itself.

`safe_zscore` is used, not a bare z-score: at pick 0 all 16 projected teams are *bitwise
identical*, and `values.std(axis=0)` on identical 2-D data returns ~1e-14 rather than 0
(NumPy's strided reduction is not bitwise exact). A `spread > 0` guard passes on that dust
and turns float noise into ±1 z-scores. The guard is relative: `spread > 1e-9 × scale`.

---

## 9. Model B — the marginal value of a player to *your* roster

```
marginal(T, C) = objective(T's projected roster + C) − objective(T's projected roster)
objective(R)   = Σ_O weight(O) · P(≥6 of 11 categories | R vs O)
```

**Category win probability.** A team's weekly total in a category is a sum over its 7
active players, so by CLT it is approximately Normal:

```
diff_c   = μ_c(T) − μ_c(O)
var_c    = Σ_{q∈T} τ_c(q)²  +  Σ_{q∈O} τ_c(q)²
P(win c) = Φ( diff_c / sqrt(var_c) )          # sign flipped for TO, PF, FGMI
```

**The threshold objective is the crux of the entire system.** The number of categories won
is Poisson-binomial (independent Bernoullis with different p), computed **exactly** by an
11-step DP. Maximising `Σ p_c` is *not* the same thing, and the difference is where all the
interesting behaviour comes from:

- diminishing returns once `p_c → 1` (a category you already win is worth nothing more);
- huge value in pushing a coin flip from 0.50 to 0.75;
- **punting emerges as optimal automatically** rather than being hard-coded — conceding
  4–5 categories to push the other 6–7 toward certainty genuinely maximises P(≥6).

**Additivity is why this is fast.** Every quantity a team needs (summed means, variances,
makes, attempts, shooting variance) is a *sum* over lineup players, so a player is one row
of additive numbers and swapping one player is a vectorised subtract-and-add. A whole
`(candidates × opponents × categories)` grid goes through Φ in one call, and the DP is 11
array operations over the whole grid.

**What "adding C" means.** The roster is already full at 9 and only the top 7 contribute.
So buying C means C joins and **the weakest current contributor drops out of the lineup**:
C's value is what they add *over the stand-in they displace*, not over nothing. If C would
not crack the top 7, their marginal value is legitimately exactly 0 (not approximately —
the unchanged base is carried through the identical code path as a zero-delta row, because
`sum(win*weights)` and `win @ weights` accumulate differently and disagreed by an ULP,
scoring a non-displacing candidate at 5.6e-17).

**Two separate cases both produce exactly 0**, and this matters (see §12 and §17):
- `already_there`: the candidate is already a stand-in on your projected roster, so buying
  them changes nothing — "we already assumed you get him";
- the displacement gate: `baseline[C] ≤ baseline[weakest contributor]` — "he does not
  improve your lineup".

**One cheap trick that shapes the architecture.** Per-(team, candidate) lineup stats and
every Φ evaluation are independent of which categories a strategy punts — only the
post-Φ mask and the DP depend on that. So the punt ensemble is **one full pass plus one
cheap DP re-run per build**, not one pass per build.

---

## 10. The punt ensemble

A "punt strategy" is nothing more than **a subset of the categories you are contesting**.
It reuses Model B with an `excluded` mask; it is not a second engine.

### The menu (a named tuning knob, rewritten for 11 categories)

| Build | Punts | Why it earns a slot |
|---|---|---|
| Balanced | — | the anchor everything else is normalised against |
| Punt FT% | ft_pct | classic |
| Punt FG% | fg_pct | classic |
| Punt AST | ast | classic |
| Punt 3PM | fg3m | classic |
| Punt TO | tov | classic |
| Punt PF | pf | cheapest concession available (see below) |
| Punt FGMI | fgmi | **+0.058**, the important addition |
| Punt FT%+TO | ft_pct, tov | classic double |
| Punt FG%+AST | fg_pct, ast | classic double |
| Punt FG%+FGMI | fg_pct, fgmi | **+0.049**, most coherent double available |
| Punt TO+PF | tov, pf | two cheapest concessions |

Single and double punts only — research consensus is to stop at ~3 conceded categories.

**Punting got ~7× stronger at 11 categories**, and the menu had to change: greedy 7-man
builds scored on real joint weekly outcomes moved from a best single punt of **+0.010**
(spread 0.137) at nine categories to **+0.072** (spread 0.278) at eleven. Two conceded of
eleven is a far weaker commitment than two of nine.

- `Punt FGMI` matters because FGMI is ~99% a re-weighting of PTS and FG% rather than new
  information — the category exists to tax inefficient volume, so conceding it buys back
  precisely the high-usage scorers it was added to punish.
- `Punt PF` is cheap because what decides whether a category is *winnable* is
  `σ / sqrt(σ² + κτ²)` — the share of **player** spread surviving weekly noise. PF ranks
  second-worst of eleven at **0.612** (ast .824, pts .823, fgmi .816 … pf .612, stl .571).
  Players barely differ in fouls relative to weekly bounce.
- `Punt PTS` was **retired**: FGMI already cancels ~93% of the points signal, so conceding
  PTS outright now surrenders a whole category for almost nothing.
- `Punt REB` was **deliberately not added** despite topping the table at both nine and
  eleven categories — that makes it a property of this pool's rebounding depth, not a
  finding about the rule change, and a menu entry would dress up a pool artefact as a
  strategy.

### Viability score (how much to believe each build)

```
viability = 0.70 · z(roster_fit) + 0.15 · z(supply) + 0.15 · z(contestedness)
```

**Not equal thirds, and the reason is structural rather than tuned.** Roster fit is the
only component that is a function of *your* roster; supply and contestedness are
near-identical for every team in the league at a given moment, so equal weighting lets two
roster-agnostic signals outvote the one personalised one. Concretely, TO's G-score
correlates strongly negatively with the sum of every other category's (r ≈ −0.5 to −0.8
across pool tiers), so "remaining supply" for any TO-punting build is mechanically
inflated on *every* draft regardless of who has been picked. Validation was 4 hand-built
rosters (a balanced-star control plus one deliberately extreme roster per archetype):
equal weighting put an obviously-wrong strategy at #1 for 2 of 4; this weighting got all 4.

**Component 1 — roster fit, evaluated at a strategy-consistent END STATE.** This is the
single most important design decision in the ensemble. Evaluating `P(≥6 of contested)`
with the punted categories zeroed **at a fixed current roster** can only ever *lower* the
number, because zeroing probabilities cannot raise a tail. So Balanced would dominate every
punt on that component, always, and the standings would drift instead of committing. **The
upside of punting exists only in future picks.** So roster fit asks: "if I commit to this
build and finish the draft accordingly, what is my end-state win probability?" — real picks
plus the best *affordable* undrafted players by build-relevant G-score, where affordable
means ≤ 1.15 × the slot's equal budget share at the frozen rate. Without the budget
ceiling every build would report the end state it would reach with unlimited money, which
is the same end state for all of them. When a build runs out of affordable fits it falls
back to a generic stand-in and stops out-scoring anyone — which is itself signal, not a
failure.

**Component 2 — remaining supply.** Sum of *positive* build-relevant per-category G-scores
still on the board, restricted to the rosterable tier (VOR > 0). Positive-only because a
player who is bad at a category does not reduce the supply of players who are good at it.

**Component 3 — opponent contestedness.** Each category's projected team mean is z-scored
across all 16 teams (so PTS and BLK compare like-for-like), negated categories flipped,
then averaged over the contested columns and top-team-weighted, and the whole thing is
**negated**: a high score means the top teams are weak where you intend to fight.

### Blend weights and temperature

```
weights = softmax(viability / T)
T       = 3.0 + (0.4 − 3.0) × fill_fraction        # linear anneal, BOTH ENDPOINTS GUESSED
```

High temperature early means the blend is near-uniform — you don't know your build yet, so
the board stays balanced. Low temperature late concentrates on the leading build(s).

### Slope normalisation (the bug this layer exists to prevent)

Conceding categories flattens the `P(≥6)` tail's slope, so a punt build's marginal values
live on a **systematically smaller scale** than Balanced ones. Blending them raw drags the
ensemble's level below the Balanced values every other team is priced with, personal fit
sits under 1 for nearly every player, and **you underbid the entire board** — in simulation
the engine seat finished ~14/16 with $150 unspent doing exactly this.

```
slope(s) = Σ_{contested c}  top-weighted  dP(≥6)/dp_c
dP(≥6 of 11)/dp_c = P(exactly 5 of the OTHER 10)
normalization(s) = slope(Balanced) / slope(s)
```

The derivative has a clean closed form because P(≥T) is affine in each `p_c`. It is
"the probability that category c is precisely the one that decides the matchup" — near
zero when a category is locked or lost, largest when the rest of the roster leaves the
matchup on a knife edge. Slopes are evaluated at each strategy's **own masked**
probabilities, because that's the landscape those marginals were computed on. Measured
factors sit in a 0.66–1.11 band with no runaway inflation; a test pins that. This is
explicitly a **first-order proxy** and a named candidate for refinement.

```
blended = weights @ (marginals × normalization)          # the board's personal value
```

> **Researched and rejected (Finding 12).** Two alternatives were measured and both
> declined. (a) *Price each player at their best punt build*, `max_s Δ(p,s)`: strictly
> worse. The decision problem asks for `max_s U(roster+p, s) − max_s U(roster, s)` — the
> best you can do *with* him minus the best you could already do *without* him. `max_s Δ`
> credits a player with the full gain under their best build while ignoring that you could
> have switched to that build without them. At 96 picks: mean +0.0558 vs the current
> blend's +0.0039, rank correlation with the true object 0.863 vs 0.965. It overstates by
> 322% and is an upper bound on **every** candidate, so pricing off it overbids the whole
> board. (b) *An explicit option-value premium*: it turns out **the current blend is
> already the first-order term of the correct functional.** Modelling "which build will I
> end up in" as a soft choice at temperature T, the right value is a smooth maximum, and
> `LSE(base + Δ) − LSE(base) = Σ_s w_s Δ_s + (1/2T)·Var_w(Δ) + O(Δ³)`, whose leading term
> is exactly `weights @ normalized`. The missing second-order term *is* the optionality
> premium, and on the real board it is 1.0–2.4% of the blend at the median and moves at
> most 2 places anywhere. The deciding argument against adding it is **identifiability**:
> it requires summing a fit probability to a slope-normalised marginal, which needs an
> unmeasured conversion constant k, and k (not the data) sets the whole effect — at 64
> picks the count of candidates whose acquisition would change the best build goes 0, 0,
> 37, 177 for k = 0.01, 0.1, 1, 10.

### Opponent build inference

Each opponent is priced under an inferred build, from their **real picks only** (never
imputed stand-ins, which are generic by construction and would wash out the signal).
Requires ≥ 3 real picks and a summed-G-score margin of ≥ 1.0 over Balanced before crowning
anything, because an early roster looks like every build at once. Dropping a category can
only raise the contested sum when that category is a *negative* contribution — i.e.
exactly where the opponent is weak.

### Manual lock

A locked punt set is a **hard filter on the menu** (keeps builds whose punt set is a
superset of the lock), not a separate override path. Locking {TO} keeps both Punt TO and
Punt FT%+TO.

---

## 11. Fit delta and the two highlights

```
fit_delta = blended_live − weights @ (neutral_marginals × normalization)
```

The neutral anchor is **every team fully imputed at full budget** — not an empty room.
Both sides go through the *same* strategy weights and the same slope normalisation, so the
subtraction is between two numbers on one scale. Using the live blend against a
Balanced-only neutral would make fit delta partly a readout of which build is currently
leading — it would move when your standings moved, with no pick having been made.

**Two signals, never blended.** ⭐ (fit delta) says "your build has made this player worth
more than their raw ranking"; green tint (bargain) says "you can get them for less than
they're worth to you". A row that is both is the strongest thing on the board, and
collapsing them into one number destroys exactly that information.

- **Star cutoff** is the **90th percentile of the *positive* fit deltas among visible
  rows** — not a fixed number, because fit delta is a signed float whose scale moves
  through the draft. Negatives are excluded *before* the percentile rather than clipped,
  or a board where most rows are negative (normal once a build is committed) would put the
  90th percentile down among the near-zeros and star half the screen.
- **Bargain cutoff is one legal auction increment.** Green is derived from expected
  surplus (`walk-away − expected clearing`), and the threshold is the league's `min_bid`
  read at call time. The old `$3` guess existed only to suppress a now-retired ceiling
  artifact.
- **Strategy chips** need a build's slope-normalised marginal to clear Balanced by ≥ 0.03,
  so float noise cannot produce a chip.

---

## 12. Opponent bids (generation 2) and expected clearing

```
bid(T)  = max(0, market + λ · (mv(T) − max(mv_avg, 0)))      capped by T's own max_bid
λ       = Σ market / Σ positive mv_avg     over the priced board — ONE global number
expected clearing = max over the 15 other teams' bids  +  $1
```

**Generation 1 is forbidden and this module exists because of how it failed.** Scaling the
market price by a *ratio*, `market × mv_you / mv_avg`, is ill-conditioned exactly where the
board is densest: around the imputation stand-in tier both marginals sit near zero, the
ratio is 0/0, and a sign flip in the noise swings the bid between single digits and full
market. The app once priced Steph Curry's max bid at $5 against a $45 market. The fix is
not a better-conditioned ratio; it is to **stop dividing by a per-player quantity at all**.

Pooling λ makes it a single board-wide exchange rate from win-units to dollars, so a bid is
"market, plus or minus dollars for how unusually well this player fits this team". λ is
restricted to rows the model actually priced (`market > $1`), or the ~280-player $1 tail
would contribute hundreds of dollars of "market" against ~zero marginal and inflate λ.

Each team's marginals are **slope-normalised per team** against Balanced at that team's own
projected roster — the same landmine-5 correction, applied per team, so a team inferred to
be punting isn't read as a structurally passive bidder.

**Expected clearing is a max, not a second-highest and not a sum.** An ascending auction
ends one increment above the last rival still in it, so the binding constraint is the
single strongest opponent bid, each already capped by that opponent's own feasibility.

This is an **acquisition-cost estimate, not a valuation** — running the expensive
lookahead for all 15 opponents would multiply the per-refresh cost ~16×. Phase 12 S2
removed it from `max_bid` and kept it visible under its honest name.

> **Measured: generation 2 is not a submittable bid.** A seat that bids its own gen-2
> number finishes dead last in **175 of 200** drafts, delta −0.329, spending $51 of $200.
> λ is pooled at ~7,000 $/win-unit, so a team whose marginal sits a hair below the board
> average has its bid driven straight through zero. The gen-2 form models *the room's
> maximum*, and a max over fifteen opponents is robust to that; one seat's own number isn't.

---

## 13. The willingness-to-pay curve — where the max bid actually comes from

```
wtp(P)  = P(win | roster + C, budget − P)  −  P(win | roster, budget)
max_bid = the P where wtp(P) crosses zero
```

Marginal values are computed price-blind, but **money spent here is money not spent on the
slots behind this one**. Buying a player at $100 leaves a different roster than buying the
same player at $60, so worth-to-you is a *declining curve in price* and "max bid" is not a
scaled valuation — it is a crossing point.

The curve is affordable because imputation is per-team independent. Opponents stay at
their current projected rosters while the engine generates your completion options **once
per budget point**, independent of the candidate. For candidate C at price P it evaluates
every generated completion whose actual frozen-price cost fits `budget − P` and takes the
best. If C already appears in an option, one best affordable replacement is swapped in.

That construction supplies monotonicity rather than fitting it afterwards:

1. generate objective-greedy completions on the fixed 9-point budget grid;
2. at each budget take the maximum over every generated roster that is actually
   affordable there;
3. linearly interpolate the zero crossing.

Any roster affordable at B is affordable above B, so each larger budget's feasible set
contains the smaller one's. The raw curves are therefore non-increasing by construction.
Phase 12 retired the isotonic/PAVA layer and its non-monotonicity warning; the grid now
generates candidate-independent roster options rather than repeatedly sampling a noisy
price-matched rule.

The grid is the same for every candidate, which is not an approximation — the feasibility
cap depends on your budget and unfilled slots, never on who you're bidding on.

The curve is computed **in the same strategy mixture that prices the rest of the board**
(the ensemble's `weight × normalization` vector is passed in), so the two halves of a row
can't disagree about what build you're drafting.

**Final composition:**

```
max_bid = clip(crossing, 0, feasibility_cap)
feasibility_cap = budget_remaining − $1 × (unfilled − 1)
expected_clearing = max(other_team_bid) + $1
expected_surplus = max_bid − expected_clearing
```

Expected clearing is displayed **beside** the walk-away and never caps it. It is a claim
about the room rather than about your valuation; mixing the two previously converted an
acquisition-cost estimate into a false upper bound on intrinsic value.

**Cost management:** the main continuation search costs ~9 completions per refresh, not
~9 per player. Candidate rows are vector additions followed by one batched objective
evaluation; only candidates already present in an option need a one-body replacement.
The lookahead remains restricted to the rosterable tier (VOR > 0, ~145 of ~430).

**The output is a walk-away price, not an opening bid.** It is now the intrinsic WTP
crossing under your own budget feasibility. Expected clearing says what the model thinks
the room may require; expected surplus is the gap between the two.

**Display rule that is part of the model, not cosmetics:** a crossing of ≤ 0 renders as an
em dash, never as "0". The curve being at or below zero at a price of $0 means the
lookahead returned **no signal**, which is a different claim from "worth nothing". A
genuinely low walk-away ($3 on a $40 player) is real signal and still prints, because that
one means "trap for your build".

---

## 14. What updates after each pick — and what deliberately does not

A purchase appends one event. Then, in order:

1. **Draft state** is re-derived from scratch by folding the whole log.
2. **Live exchange rate** re-solves: remaining budget shrinks by the price paid, unfilled
   slots by 1, remaining positive VOR by that player's VOR. Every `market_price` on the
   board moves. The inflation ticker is the ratio to the frozen rate.
3. **All 16 rosters are re-imputed.** A price-matched reference room is built first, then
   every team is completed objective-greedily against that same frozen room in one
   simultaneous pass. Freezing the reference avoids an order-dependent best-response
   loop while changing the completion rule for every team together.
4. **Opponent strengths** change → **opponent weights** (softmax over z-scored strengths)
   re-sharpen. Early this is near-flat by itself; it sharpens as rosters differentiate.
5. **Category win probabilities** for you vs each opponent are recomputed from the new
   projected lineups.
6. **Marginal values** for every undrafted candidate are recomputed: new base objective,
   new weakest contributor to displace, new `already_there` set.
7. **Punt viability** recomputes all three components: end-state roster fit (with your new
   real picks and a smaller affordable pool), remaining supply (the pool shrank), opponent
   contestedness (the top teams' category profiles moved).
8. **Temperature** drops, because `fill_fraction` rose by 1/144. Weights concentrate.
9. **Slope normalisation** is re-measured at your new projected roster.
10. **Blend** = weights @ normalised marginals → `personal_value`.
11. **Fit delta** = that, minus the *fixed* neutral blend under the *current* weights.
12. **Opponent build inference** re-runs; a team crossing 3 real picks with a ≥1.0 margin
    flips from Balanced to a punt build, which changes their marginals and their bids.
13. **Gen-2 bids** recompute against the new live prices and the new λ; **ceilings** move.
14. **WTP curves** re-run over the rosterable tier at your new feasibility cap.
15. **Highlights** recompute, including the star percentile over the new visible set.

**Frozen by design:** the projections, all G-scores, `baseline_value`, replacement levels,
every VOR, the frozen exchange rate, the neutral-state anchor, and **the board's sort
order** (rows are ranked by static `baseline_value`, not by live personal value — worth
knowing, since it means the live signal is a column, not a re-ordering).

Caching: the static board is keyed on the projection file's mtime plus a settings version
counter; the neutral Model-B pass on board identity plus settings version; the API snapshot
on the draft's **content** (hashing the purchases), not its version counter, because a
version number is only unique within one log.

---

## 15. Constants, by provenance

The repo groups constants into four tiers on purpose, and the tiering is load-bearing:
a full sweep of every GUESS constant produced nothing but confidence intervals straddling
zero, so tuning against this harness's noise is indistinguishable from placebo.

**FITTED** (refit from data or leave alone): `GAMES_PER_WEEK` 3.28, `GAMES_PER_WEEK_VAR`
0.592, the nine `DISPERSION` values, `PF_RATE_SHRINKAGE` 0.747, `GP_SHRINKAGE_WEIGHT`
0.486.

**STRUCTURAL** (changing them changes what the model *means*): `N_CONTRIBUTORS` 7,
majority threshold derived as `n//2 + 1`, `DURABILITY_EXPONENT` 1.0, `REFERENCE_POOL_SIZE`
200, `GP_SHRINKAGE_ENABLED` False, `GAMES_IN_SEASON` 82.

**VALIDATED BY TARGETED EXPERIMENT** (real but narrow evidence — justifies keeping, not
treating as fitted): `VIABILITY_FIT_WEIGHT` 0.70 and `VIABILITY_REST_WEIGHT` 0.15, from the
4-roster test described in §10.

**GUESS** (open knobs, none ever statistically significant): `TOP_TEAM_WEIGHT_BETA` 1.5,
`MIN_WEEKS_FOR_EMPIRICAL_TAU` 8, `MIN_PICKS_FOR_INFERENCE` 3, `OPPONENT_FIT_MARGIN` 1.0,
`FIT_DELTA_STAR_PERCENTILE` 0.90, **`PUNT_TEMPERATURE_HIGH`
3.0 / `PUNT_TEMPERATURE_LOW` 0.4 (both explicitly un-derived)**,
`END_STATE_AFFORDABILITY_TOLERANCE` 1.15, `STRATEGY_FIT_THRESHOLD` 0.03. Plus
`GRID_POINTS = 9` in `wtp.py`, which is a named knob for the same reason.

---

## 16. What has been measured to be wrong

This is the part a reviewer should weigh most heavily. The engine is **worse than a bot**
in self-play, and the mechanism is partly traced.

**The harness.** 15 price-taking bots with persistent per-player tastes, paired seeds
(common random numbers across four separate RNG streams), N = 200, plus an **independent
resample scorer** that shares no variance model with the engine — real player-weeks from
real game logs, donor weeks rescaled so expected production *is* the projection. The two
scorers correlate 0.987, with `resample = 0.903 × parametric + 0.052`: the engine's own
variance model **overstates how different two rosters are by ~9%**.

> ⚠️ **That β no longer reproduces, and the ~9% claim is withdrawn pending S5.** Refitting
> at eleven categories over 800 team-scores gives **β ≈ 1.03**, stable across seeds and
> across `contributors` 7 vs 9 — the parametric scorer now sits slightly *narrow*, not 9%
> wide, and the sign of the miscalibration has flipped. Two differences could explain it and
> this refit separates neither: the league went from nine categories to eleven, and the
> refit deals random partitions where phase 8 used harness drafts. S5 owns the question.
> The figure below is nine-category history like every other number in this section.

| Scorer | Engine (`walk_away`) | Control | Delta | 95% CI |
|---|---|---|---|---|
| Parametric | 0.4562 | 0.5028 | **−0.0466** | [−0.0648, −0.0285] |
| Resample | 0.4656 | 0.5037 | **−0.0381** | [−0.0549, −0.0213] |

Rank 1–16: mean 10.5, **dead last in 21 of 200**. The failure mode is "occasionally drafts
a genuinely bad roster".

**Mechanism 1 — the WTP curve collapses.** At pick 0 on the real pool: **145 of 145** raw
curves are not already non-increasing, and **118 of 145** max bids collapse to $0.
**(Stale — that is a nine-category measurement. The live eleven-category board reports 11
of 145 today. Every figure in this section predates Phase 10 and must be re-measured
before it is acted on; see Phase 12 in `PLAN.md`. S1 has now removed this mechanism: the
implemented frontier reports 0/145 inversions and the genuinely lineup-inert noise floor
is one exact value across 69 rows.)** Over
19,785 real bids in the harness, the crossing is $0 on **57.4%** of lots priced above the
floor. A seat that bids nothing on more than half the lots cannot spend a budget — and
spend is the strongest correlate of the result: **the engine spends $144 of $200**, and
`corr(spend, delta) = +0.535` (under $100 → delta −0.183, rank 14.7; over $180 → delta
+0.049, rank 5.2).

The noise floor is larger than the signal. Candidates who *cannot* crack the top 7 have no
effect on the lineup, so every one of them should return the *same* number. They don't:
`wtp($0)` over them has mean −0.032, sd 0.013, and is systematically **negative**, when
buying a free player who also enriches every remaining slot should be positive. Two
contributors are identified:

1. **A discrete stand-in swap.** Every candidate's curve bends at the *same* grid indices,
   because the stand-in set is a function of the budget, not of the candidate. At $96 the
   imputed roster holds a gp-25 player whose static baseline earns him a lineup spot he
   can't repay in live production; by $120 the price tier drops below him and healthy
   70–80 GP players replace him — so **win probability rises as roster baseline falls**.
2. **A pool-draw asymmetry.** (This repo previously recorded it as a *slot* asymmetry —
   "the base fills 9 and discards 2, the alternative fills 8 and discards 1". That was
   measured in Phase 11 and is **false**: both states hold nine players, contribute seven
   and discard two, so slot scarcity is modelled correctly.) What does differ is the
   number of free draws from the pool, 9 against 8: the base gets one extra chance at a
   lucky stand-in before keeping its best 7. That is genuine optionality, but the discard
   rule inflates it.

3. **A lineup-selection mismatch.** `top_contributors` SELECTS the lineup by
   `baseline_value` while the objective EVALUATES it — two different value functions. Worth
   **+0.0397** of objective at pick 0 against the best 7 of 9. Real, but Phase 12's M7
   showed it is *not* the driver of the hops: removing the selection entirely
   (`contributors = 9`) leaves 16 of 32 budget steps still non-monotone.

4. **The actual driver, per Phase 12's M8: the completion rule selects on PRICE, not on
   value.** The threshold objective is acutely sensitive to category *composition*, and a
   price-matched completion's composition jumps discontinuously as the budget target
   moves. Nearest-price is also badly suboptimal — objective **0.500 against 0.659** for an
   objective-greedy completion at the same budget, widening to 0.337 against 0.584 at $100.
   Completing by `baseline_value` instead buys almost nothing (0.519), because a linear
   G-score aggregate does not optimise a composition-sensitive tail probability.
   Sweeping budget, summed baseline value is monotone (0 inversions of 19) while the
   **objective is not (17 of 32 steps rise, worst +0.146 — twice the best single punt
   available at eleven categories)**. The fix is a completion chosen for value plus a
   running maximum over the budget grid, which is monotone by a feasible-set argument and
   retires PAVA. See Phase 12, S1.

**Mechanism 2 — the opponent ceiling costs about half the remaining gap.** It sits below
the crossing on 12.3% of lots. Dropping it (`--policy crossing`) moves the delta from
−0.0381 to **−0.0180** and the dead-last tail from 21 to 12 in 200. Capping your own
valuation by your model of what others will pay loses every lot that model underrates.

**Mechanism 3 — closed off.** `--policy additive` (bid your own gen-2 number) is a
disaster, −0.329 and dead last 175/200, for the pooled-λ reason in §12.

**Category independence is assumed by the DP and is false**, though the usual evidence
cited for it is the wrong statistic. PTS/FGMI at ~−0.94 and TO/FGMI at +0.811 are
**cross-player** correlations of G-scores; the DP's assumption concerns **weekly category
outcomes conditional on two fixed rosters**, which is a different object. The relevant
measurement is Finding 3's, at the team-week level, and it says the independence error
*halves* at eleven categories. Correlated resampling was estimated at ~±0.02–0.03 of win
rate. (The cross-player figures do say something real — the league is nearer ten
categories than eleven, and a high-usage star now pays three correlated usage taxes close
to automatically — but that is a statement about the rules, not about the DP.)

**PF is more minutes-coupled in the model than in reality.** Matched on MPG band against
real logs, `corr(PF/g, MPG)` runs 0.46–0.79 in the model against 0.28–0.60 in the data,
because shrunk PF/36 has sd 0.606 against a real 0.860 (ratio 0.705). That is statistically
correct — a conditional expectation *should* have less spread than what it estimates — but
it means PF reads inside the model as more a tax on minutes and less a skill than it will
be on the night, and the model therefore **understates** how much fouls separate players.

**Two display failures that are really modelling failures.**
- `already_there` and the displacement gate zero a marginal for **opposite reasons** and
  render identically as a blank row with no chips. The single most famous punt-FT% target
  in fantasy basketball (Giannis) shows *no punt signal* because the imputation already
  projects him onto your roster at $22, so `already_there` fires.
- For a real specialist, the builds disagree so violently that the weighted mean cancels:
  OG Anunoby at pick 0 blends to **−0.00004 against a cross-build sd of 0.053**, a spread a
  thousand times the printed number. The board shows something indistinguishable from
  "worthless" when the truth is "large value whose sign depends on your build".

**Harness limitations, so results aren't over-read.** The simulated room overpays for stars
(median **1.41× market on the first ten lots**, 0.67× on lots 70+, because the lot clears at
the second-highest of sixteen noisy willingnesses) — so *some* of the engine's reluctance to
buy stars is the market being hot rather than the engine being wrong. Positional legality
is unscored. Players are resampled independently, so a league-wide light schedule week
isn't reproduced. The bots are a market, not adversaries: losing to them is a real finding,
beating them would be weaker evidence than it looks. And SEM is ~0.009, so **any change
worth less than ~0.02 of win rate is not detectable at N=200.**

---

## 17. Invariants a redesign must not break

These are asserted by the test suite and each one encodes a bug that already happened.

1. **Fit delta is exactly 0 for every candidate before the first pick**, under any strategy
   weights — because live and neutral are the same array at pick 0.
2. **The inflation ticker reads exactly 0% at pre-draft**, and a room paying par leaves it
   at 0%.
3. `mean(percentage impact)` over the reference pool is **exactly** zero (requires the
   volume-weighted `p̄`).
4. A candidate who cannot crack the top 7 has a marginal of **exactly** 0, not 5.6e-17.
5. All 16 projected teams are bitwise identical at pick 0, so any z-score over them must
   come out exactly 0 (hence `safe_zscore`'s relative tolerance).
6. `P(A beats B) + P(B beats A) == 1` to 1e-12 over all 240 ordered pairs — which requires
   an odd category count.
7. `VIABILITY_FIT_WEIGHT + 2 × VIABILITY_REST_WEIGHT == 1`.
8. Slope-normalisation factors stay in a bounded band (~0.66–1.11), no runaway inflation.
9. Settings are read at **call** time, never captured at import, or a mid-draft settings
   edit is silently ignored.
10. The opponent model is priced over a **board**, not one player — λ must be pooled, or
    generation 2 degenerates into the forbidden generation 1.
11. The `+$1` ceiling artifact is never highlighted as a bargain.

---

> **This section has been superseded.** Phase 11 reordered the priorities and Phase 12
> identified and replaced the completion rule. Read Phase 12 in `docs/PLAN.md` before
> treating these as open questions.

## 18. What a second opinion would be most useful on

Ranked by how much is at stake, and phrased so that "the current design is right" is an
acceptable answer.

1. **The opponent ceiling.** Dropping it is worth ~0.02 of win rate in self-play, but the
   harness's bots overpay for stars by 1.41× early, so part of that gain may be the
   simulated market being hot. How would you separate those two readings?
2. **The linear G-score aggregate as the seed.** It over-charges extreme single-category
   weakness (Giannis, −3.70 in a category with 0.45 of spread) because a linear sum can
   lose a category unboundedly while the threshold objective cannot lose it more than once.
   Is there a bounded aggregate that preserves Rosenof's linearity theorem, or is the punt
   ensemble the right and only remedy?
3. **Category independence in the Poisson-binomial DP.** PTS/FGMI at −0.94 and TO/FGMI at
   +0.811 mean the 11 Bernoullis are far from independent. Worth a Gaussian-copula or
   factor-structure DP, or is the measured ~±0.02–0.03 too small to justify it?
4. **The punt temperature anneal.** Both endpoints (3.0 → 0.4, linear in fill fraction) are
   admitted guesses, and Finding 12 shows the temperature is doing the work option value
   would otherwise require. Is there a principled way to set it — and should the anneal be
   in fill fraction or in something like the entropy of the viability distribution?
5. **Whether the board should sort by live personal value rather than static baseline.**
6. **Displaying a cancelled blend.** A specialist whose builds disagree (blend −0.00004,
   cross-build sd 0.053) currently reads as "worthless". What is the right scalar, or pair
   of scalars, to show instead — and should the *price* use something other than the mean
   in that case, given that `max_s Δ` has already been measured and rejected?
