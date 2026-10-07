"""Model constants, grouped by provenance.

REBUILD_PROMPT.md section 14 insists on knowing which numbers are earned and which are
guesses. That distinction is load-bearing: section 12 records that a full sweep of every
GUESS constant produced nothing but confidence intervals straddling zero, and concludes
that tuning constants against under-powered noise is indistinguishable from placebo.
Keeping the tiers visibly separate is what stops a future reader from "tuning" a FITTED
constant, which would silently invalidate the fit behind it.

FITTED       -- refit from data or leave alone
STRUCTURAL   -- changing it changes what the model MEANS
EXPERIMENT   -- real but narrow evidence; keep unless you redo the experiment
GUESS        -- open knobs, none ever significant; do not tune against noise
"""

# ---------------------------------------------------------------------------
# FITTED — derived from a full season of real per-game logs. Do not change
# without refitting from data; these are not preferences.
# ---------------------------------------------------------------------------

#: Mean games per (team, ISO-week) across a real season.
GAMES_PER_WEEK = 3.28

#: Sample variance of the same. Real weekly game counts range 2-5, and this term
#: DOMINATES weekly variance for high-rate categories -- see model/variance.py.
GAMES_PER_WEEK_VAR = 0.592

#: Pooled quasi-Poisson dispersion phi_c, fitted as each player's within-season
#: residual sum of squares around THEIR OWN mean rate (so between-player skill
#: variance never enters), summed and divided by sum(mean_i * (n_i - 1)).
#:
#: Note PTS came out far noisier than the literature-informed guess (3.30 vs an
#: assumed 2.0). That flips the naive intuition that high-volume categories are the
#: most reliable to win, and that ordering drives the entire punt calculus.
#:
#: `pf` and `fgmi` were fitted the same way when the league went to 11 categories, and
#: the method was validated before it was trusted: all seven numbers above were REFIT
#: from scratch first and every one reproduced to three decimals at gp >= 15. Both are
#: stable to ~1% across 10/15/20/30-game cutoffs.
#:
#: BOTH ARE UNUSED WHILE THE LEAGUE SCORES NINE CATEGORIES, and both stay anyway. They
#: are FITTED numbers with a real data fit behind them, the league scored those categories
#: from 2026-09-18 to 2026-09-22 and could again, and re-deriving them costs two seasons
#: of gitignored game logs. Deleting a fit to tidy a dict is how a rebuild gets a GUESS.
#:
#: PF comes back UNDER-dispersed (phi < 1), which is not an artefact -- fouls are capped
#: at 6 by rule, so the upper tail a Poisson would predict cannot happen. Low noise does
#: NOT make PF winnable, though: what decides that is sigma/sqrt(sigma^2 + kappa*tau^2),
#: the share of PLAYER spread surviving weekly noise, and PF was second-worst of the
#: eleven at 0.612 (ast .824, pts .823, fgmi .816 ... pf .612, stl .571). Players barely
#: differ in fouls relative to weekly bounce.
DISPERSION = {
    "pts": 3.301,
    "reb": 1.490,
    "ast": 1.320,
    "fg3m": 1.201,
    "stl": 1.093,
    "blk": 1.128,
    "tov": 1.050,
    "pf": 0.945,
    "fgmi": 1.207,
}

#: Shrinkage on a player's PF/36 deviation from the league mean, carrying one season
#: forward: `shrunk = mean + 0.747 * (raw - mean)`.
#:
#: Fouls are a PER-MINUTE trait, and that is the whole reason this works. PF/min carries
#: year to year at r = 0.786 while PF/GAME carries at only 0.670 -- the per-game number
#: moves whenever MINUTES move, so it is the wrong thing to carry. Predicting next-season
#: PF/game (n = 305): shrunk PF/36 x projected MPG gives RMSE 0.335 / r = 0.859, against
#: 0.447 for a shrunk per-game carry-forward and 0.598 for the league mean.
#:
#: Independently corroborated: Basketball-Reference's own SPS 2026-27 foul projections
#: agree with this construction at r = 0.965, with an implied shrinkage of ~0.85 against
#: this 0.747. That is a second party arriving at the same model, which is why the BBRef
#: file is optional rather than load-bearing -- see `projections/pf.py`.
PF_RATE_SHRINKAGE = 0.747

#: THE LIVE LAYER'S COVARIANCE IS FITTED TOO, and it lives in a committed artifact rather
#: than here because it is three 12x12 matrices: `backend/data/covariance_fit.json`,
#: written by `backend/scripts/build_covariance_fit.py` from two seasons of game logs.
#: Same rule as everything in this tier -- refit it from data or leave it alone. What it
#: holds, and the check each part passed before it was trusted:
#:
#:   weekly dispersion + correlation   per-game noise as it shows up in a WEEK. The fit
#:                                     reproduces every DISPERSION value above to three
#:                                     decimals when run per game, then comes out 5-25%
#:                                     higher per week: games inside a week are positively
#:                                     correlated (minutes trends, hot hands). Replicated on
#:                                     2024-25 to within 0.04 on every correlation.
#:   replaceable absence share         share of missed games that fall in spells long
#:                                     enough to IR the player and stream a replacement.
#:   projection error + skill          how far a season's per-game line lands from its
#:                                     forecast, and how much of that Hashtag removes.
#:
#: DISPERSION above stays the G-score layer's input; see `model/variance.py` for why the
#: two layers now carry different per-game noise on purpose.

#: Slope of 2025-26 GP on 2024-25 GP (r=0.461, n=464): only ~49% of a player's
#: deviation from league-mean GP carries to the next season. Used ONLY when a source
#: supplies a historical game count rather than a forecast -- see GP_SHRINKAGE_ENABLED.
GP_SHRINKAGE_WEIGHT = 0.486

# ---------------------------------------------------------------------------
# STRUCTURAL — changing these changes what the model MEANS, not how well it is
# tuned. They encode league rules or mathematical definitions.
# ---------------------------------------------------------------------------

#: DEAD. Nothing reads this, and it has not been the live value since phase 12's S3
#: measured the daily lineup cap and set `contributors = roster_spots = 9`. Kappa comes
#: from `get_settings().contributors`, at call time, like every other league setting.
#:
#: Kept only as a marker: a constant that says "players contributing to a weekly total"
#: and reads 7 is exactly the stale-import trap `settings.py` opens by warning about, and
#: a reader who finds it and believes it would be wrong in a way nothing would flag.
N_CONTRIBUTORS = 7

#: DEPRECATED as a value, kept as a floor. Use `get_settings().categories_to_win`.
#:
#: This was 5, hardcoded, and correct for exactly as long as the league had 9 categories.
#: On 2026-09-18 the league added PF and FGMI, and a constant that silently means
#: ">=5 of however many categories happen to be active" is a live mispricing waiting to
#: happen: at 11 categories it asks for a bare plurality instead of a majority, and
#: NOTHING ERRORS.
#:
#: The league reverted to 9 on 2026-09-22, which is the case FOR the derived version
#: rather than against it. A hardcoded 5 would have been right, then wrong, then right
#: again, with nothing in between to say which. Nothing reads this constant any more.
#:
#: The league rule is not "five". It is **most categories** -- so the threshold is
#: derived from the active category set (`n // 2 + 1`) and read at CALL time, like every
#: other league setting. That also closes the class of bug where the threshold and the
#: category count disagree after a Settings-tab edit. The defensive `min(threshold, n)`
#: in `poisson_binomial_tail` was always a hint that this coupling wanted expressing.
#:
#: The majority threshold is the single assumption that justifies the threshold objective
#: over a linear sum of category win probabilities -- see model/winprob.py.
MATCHUP_CATEGORIES_TO_WIN = 5

#: Availability enters expectation math linearly, in BOTH the static and live layers.
#: An earlier build used sqrt() in the static layer only; the two layers then disagreed
#: exactly at fragile stars, producing a phantom positive fit-delta on injury-prone
#: players. Noise-damping belongs in the input (GP shrinkage), not the output.
DURABILITY_EXPONENT = 1.0

#: Size of the bootstrapped G-score reference pool. Scoring the full ~580-player pool
#: against its own mean drags down the "average player" and miscalibrates replacement
#: level badly (only ~45 of 582 cleared replacement instead of ~144).
REFERENCE_POOL_SIZE = 200

#: Hashtag's GP column is ALREADY a forecast -- they price in age, injury history and
#: load management. Applying shrinkage again double-counts the regression and flattens
#: exactly the durability spread this source is being paid for.
GP_SHRINKAGE_ENABLED = False

#: Games in an NBA regular season, for the availability rate a = gp / GAMES_IN_SEASON.
GAMES_IN_SEASON = 82

#: Gauss-Hermite nodes for the one-factor integral in `winprob.matchup_grid`. A NUMERICAL
#: setting, not a modelling one: it only controls how exactly the integral is evaluated,
#: and cost is linear in it -- every node is one conditional DP for every candidate
#: against every opponent, in the pricing layer's innermost loop.
#:
#: Measured against 64 nodes on a 300-candidate batch of the live league, as the worst
#: error in a candidate's marginal value (typical |value| 0.066): 8 nodes 0.012, 12 0.0037,
#: 16 0.0013, 24 0.0002. Sixteen keeps that near 2% of a typical value -- and costs only
#: twelve DPs, because the four outermost nodes are pruned (see `winprob`). The one-factor
#: approximation itself is off from an exact multivariate Normal by ~0.0035 on average,
#: so finer quadrature than this buys precision the model does not have.
MATCHUP_QUADRATURE_NODES = 16

#: Ceiling on a category's loading-squared on the shared factor, so every category keeps at
#: least 5% idiosyncratic variance. Without it a category almost entirely explained by the
#: factor turns its conditional win probability into a step function, which a fixed set of
#: quadrature nodes integrates badly. Never binds on real rosters (min residual 0.11).
MAX_FACTOR_COMMUNALITY = 0.95

# ---------------------------------------------------------------------------
# VALIDATED BY TARGETED EXPERIMENT — not by the self-play harness, and not guesses
# either. A separate tier because the evidence behind them is real but narrow:
# it justifies keeping them, not treating them as fitted.
# ---------------------------------------------------------------------------

#: Weight on the roster-fit component of a punt strategy's viability score.
#:
#: NOT equal thirds, and the reason is structural rather than tuned. Roster fit is the
#: only one of the three components that is actually a function of YOUR roster; supply
#: and contestedness are near-identical for every team in the league at a given moment,
#: so equal weighting lets two roster-agnostic signals outvote the one personalised one.
#: Concretely, TOV's G-score correlates strongly negatively with the sum of every other
#: category's (empirically r = -0.5 to -0.8 across pool tiers), so "remaining supply" for
#: any TOV-punting build is mechanically inflated on EVERY draft regardless of who has
#: been picked.
#:
#: Validation was 4 hand-built rosters -- a balanced-star control plus one deliberately
#: extreme roster per punt archetype. Equal weighting put an obviously-wrong strategy at
#: #1 for 2 of the 4; this weighting got all 4 right.
VIABILITY_FIT_WEIGHT = 0.70

#: Weight on EACH of the two roster-agnostic components (supply, contestedness).
#: The invariant FIT + 2*REST = 1 is asserted by the test suite.
VIABILITY_REST_WEIGHT = 0.15

# ---------------------------------------------------------------------------
# GUESS — every one of these is an open tuning knob and NONE has ever shown a
# statistically significant effect. Section 12 swept them at N=10/config and every
# 95% CI straddled zero. Do not tune these against noise.
# ---------------------------------------------------------------------------

#: Softmax sharpness when weighting opponents by projected roster strength.
TOP_TEAM_WEIGHT_BETA = 1.5

#: Team games a manager loses at the start of an absence before knowing it is long enough
#: to IR the player and pick somebody up. Input to the REPLACEABLE share in
#: `covariance_fit.json`, which is otherwise measured: with this lag at 1, 2 and 3 games the
#: share comes out 0.71, 0.59 and 0.50 (2025-26 and 2024-25 averaged). Two is a judgement
#: about how fast this league reacts to injury news, nothing more.
IR_REACTION_LAG_GAMES = 2

#: Minimum weeks of real game-log history before empirical tau replaces parametric tau.
MIN_WEEKS_FOR_EMPIRICAL_TAU = 8

#: Real picks required before crowning an opponent's inferred punt build.
MIN_PICKS_FOR_INFERENCE = 3

#: Summed G-score margin an inferred opponent build must clear over Balanced.
OPPONENT_FIT_MARGIN = 1.0

#: Display-side: percentile of positive fit deltas among VISIBLE rows that earns a star.
FIT_DELTA_STAR_PERCENTILE = 0.90

#: Softmax temperature on punt viability, annealed linearly in league-wide roster fill
#: fraction from HIGH (empty board) to LOW (full board). High temperature early means the
#: blend is near-uniform -- you do not know your build yet, so the board stays balanced;
#: low temperature late concentrates on the leading build(s) as the board sharpens.
#: BOTH ENDPOINTS ARE EXPLICITLY UN-DERIVED.
PUNT_TEMPERATURE_HIGH = 3.0
PUNT_TEMPERATURE_LOW = 0.4

#: How far above a slot's equal budget share an end-state fill may reach. The end-state
#: roster asks "if I commit to this build and finish the draft accordingly, what do I
#: end up with", so the fills have to be affordable -- otherwise every build reports the
#: end state it would reach with an unlimited budget.
END_STATE_AFFORDABILITY_TOLERANCE = 1.15

#: Display-side: how far a strategy's normalised marginal must clear Balanced before the
#: UI shows a per-strategy chip. Stops float noise from producing chips.
STRATEGY_FIT_THRESHOLD = 0.03
