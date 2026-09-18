"""Phase 8: the self-play harness. Section 13.2-13.3, section 16.4.

THIS PACKAGE EXISTS SO THAT NOTHING ELSE GETS TUNED WITHOUT IT. `docs/PLAN.md` states
the rule plainly: no constant marked GUESS moves until there is a paired-seed harness
with confidence intervals to judge the change by. Section 12 records what happens
otherwise -- a full sweep of every guess produced nothing but CIs straddling zero at
N=10/config, which is indistinguishable from placebo.

Four pieces, and the third one is the one that matters:

  bots.py      the price-taking market of section 12, exactly as specified
  auction.py   the auction loop -- nomination, sealed second-price settlement, in-memory
               draft state that never touches the real log
  scorer.py    the PARAMETRIC scorer: the engine's own variance model, grading its own
               homework. Cheap, and on its own not trustworthy.
  resample.py  the INDEPENDENT scorer: real player-weeks resampled from real game logs,
               counting category wins directly. This is the only thing that breaks the
               circularity, and section 13.3 is explicit that a shared miscalibration
               between optimiser and evaluator is otherwise invisible.
  harness.py   paired seeds, N trials, SEM and a 95% CI on every number.
"""
