"""Model constants, grouped by provenance.

REBUILD_PROMPT.md section 14 insists on knowing which numbers are earned and which are
guesses. That distinction is load-bearing: section 12 records that a full sweep of every
GUESS constant produced nothing but confidence intervals straddling zero, and concludes
that tuning constants against under-powered noise is indistinguishable from placebo.
Keeping the three tiers visibly separate is what stops a future reader from "tuning" a
FITTED constant, which would silently invalidate the fit behind it.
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
DISPERSION = {
    "pts": 3.301,
    "reb": 1.490,
    "ast": 1.320,
    "fg3m": 1.201,
    "stl": 1.093,
    "blk": 1.128,
    "tov": 1.050,
}

#: Slope of 2025-26 GP on 2024-25 GP (r=0.461, n=464): only ~49% of a player's
#: deviation from league-mean GP carries to the next season. Used ONLY when a source
#: supplies a historical game count rather than a forecast -- see GP_SHRINKAGE_ENABLED.
GP_SHRINKAGE_WEIGHT = 0.486

# ---------------------------------------------------------------------------
# STRUCTURAL — changing these changes what the model MEANS, not how well it is
# tuned. They encode league rules or mathematical definitions.
# ---------------------------------------------------------------------------

#: Players contributing to a weekly total. Feeds the kappa finite-team correction.
N_CONTRIBUTORS = 7

#: Categories needed to win a Head-to-Head Most Categories matchup (>=5 of 9).
#: CONFIRMED against the user's ESPN league settings 2026-09-15. This is the single
#: assumption that justifies the threshold objective over a linear sum of category
#: win probabilities -- see model/objective.py.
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

# ---------------------------------------------------------------------------
# GUESS — every one of these is an open tuning knob and NONE has ever shown a
# statistically significant effect. Section 12 swept them at N=10/config and every
# 95% CI straddled zero. Do not tune these against noise.
# ---------------------------------------------------------------------------

#: Softmax sharpness when weighting opponents by projected roster strength.
TOP_TEAM_WEIGHT_BETA = 1.5

#: Minimum weeks of real game-log history before empirical tau replaces parametric tau.
MIN_WEEKS_FOR_EMPIRICAL_TAU = 8

#: Real picks required before crowning an opponent's inferred punt build.
MIN_PICKS_FOR_INFERENCE = 3

#: Summed G-score margin an inferred opponent build must clear over Balanced.
OPPONENT_FIT_MARGIN = 1.0

#: Display-side: percentile of positive fit deltas among VISIBLE rows that earns a star.
FIT_DELTA_STAR_PERCENTILE = 0.90

#: Display-side: minimum (max_bid - market_price) to earn a green bargain tint.
#: NOT > 0. The opponent-budget ceiling mechanically hands back a "+$1 bargain" on
#: ~every player you out-value the field on; ~140 rows showed exactly +$1.0. Artifact.
BARGAIN_HIGHLIGHT_MIN = 3.0
