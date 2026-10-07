"""Phase 12's S5, question 2: why is beta ~1.03 when phase 8 measured 0.903?

NOTE, 2026-09-22: the league reverted to nine categories, so `--drop pf,fgmi` now
re-creates the LIVE configuration from an eleven-category log rather than a hypothetical
one. Its answer -- beta 0.9142 against 1.1251 at eleven -- is therefore the calibration
that currently applies, and phase 13 quotes it as such rather than re-running it. Run it
WITHOUT `--drop` against a nine-category log once one exists.

    .venv/bin/python backend/scripts/check_beta_drafts.py out/drafts_walk_away.jsonl
    .venv/bin/python backend/scripts/check_beta_drafts.py out/drafts_walk_away.jsonl --drop pf,fgmi

Phase 8 fitted `resample = 0.903 x parametric + 0.052` over 800 team-scores and read it as
"the engine's own variance model overstates how different two rosters are by about 9%".
S4's gate re-fitted it and got beta ~1.03 -- the sign flipped -- and could not say which of
two differences was responsible:

    (a) the league went from NINE categories to ELEVEN, and
    (b) that script deals RANDOM PARTITIONS where phase 8 used HARNESS DRAFTS.

This script breaks the confound by moving one axis at a time. It rebuilds the league state
from a harness run's per-draft log -- real finished drafts, phase 8's roster design -- and
fits beta on them, so against `check_pct_variance.py` it isolates (b). Run it again with
`--drop pf,fgmi` and it re-scores THE SAME ROSTERS under the nine categories phase 8 had,
which isolates (a). Nothing is re-drafted in that second pass: the rosters are held fixed
on purpose, so the only thing moving is the scorer's dimensionality.

`--drop` writes a derived settings file to a temp directory and points FBB_SETTINGS_PATH at
it BEFORE anything in `backend` is imported. Your own settings.json is never touched.

WHY THE LINEUP RULE MAKES THE SECOND PASS CLEAN. Under S3, `contributors == roster_spots`,
so the contributing lineup is every player a team owns and no selection depends on the
category set. A nine-category re-score therefore grades the same nine players it would
have graded, and the only difference is which categories the matchup counts.

PHASE 14 RETIRED THE S4 ARM. It was built by zeroing three schedule accumulators, and
those columns no longer exist: the live layer now carries a full raw-stat covariance and
S4's term falls out of the delta method rather than being stored separately, so there is
nothing to zero. One parametric arm remains -- the current model -- and beta is fitted on
it. Only the PARAMETRIC side ever moves; `resample.py` draws real player-weeks and shares
no variance model, which is the entire reason it can adjudicate anything here.

READ BETA AGAINST WHAT THE RESAMPLE CAN SEE. It rescales real weeks to the projections, so
it has no projection error and no fully-missed weeks, and the full model now carries
both. A beta below 1 is therefore partly the model being RIGHT about variance the scorer
cannot see. `check_calibration.py` compares like with like.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parents[2]


def _apply_drop() -> list[str]:
    """Honour `--drop a,b` by deriving a settings file, before backend is imported."""
    dropped: list[str] = []
    for i, arg in enumerate(sys.argv):
        if arg == "--drop" and i + 1 < len(sys.argv):
            dropped = [c.strip() for c in sys.argv[i + 1].split(",") if c.strip()]
        elif arg.startswith("--drop="):
            dropped = [c.strip() for c in arg.split("=", 1)[1].split(",") if c.strip()]
    if not dropped:
        return []

    live = Path(os.environ.get("FBB_SETTINGS_PATH",
                               _ROOT / "backend" / "data" / "settings.json"))
    payload = json.loads(live.read_text())
    payload["categories"] = [c for c in payload["categories"] if c not in dropped]
    path = Path(tempfile.mkdtemp(prefix="fbb-beta-")) / "settings.json"
    path.write_text(json.dumps(payload))
    os.environ["FBB_SETTINGS_PATH"] = str(path)
    return dropped


DROPPED = _apply_drop()

sys.path.insert(0, str(_ROOT))

from backend.fbb.league.events import Purchase                   # noqa: E402
from backend.fbb.league.state import derive                      # noqa: E402
from backend.fbb.pricing.board import static_board               # noqa: E402
from backend.fbb.settings import get_settings                    # noqa: E402
from backend.fbb.sim.gamelogs import (                           # noqa: E402
    DEFAULT_SEASON, GameLogsUnavailable,
)
from backend.fbb.sim.resample import build_donors, resample_scores  # noqa: E402
from backend.fbb.sim.scorer import parametric_scores               # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("log", type=Path, help="drafts_<label>.jsonl from run_harness --log")
    ap.add_argument("--drafts", type=int, default=50,
                    help="drafts to fit on; 50 x 16 teams = 800 team-scores, which is "
                         "phase 8's sample size")
    ap.add_argument("--weeks", type=int, default=2000)
    ap.add_argument("--season", default=DEFAULT_SEASON)
    ap.add_argument("--drop", default="",
                    help="categories to re-score WITHOUT (handled before import)")
    args = ap.parse_args()

    settings = get_settings()
    board = static_board()

    try:
        donors = build_donors(board)
    except GameLogsUnavailable as exc:
        print(exc)
        return 1

    rows = [json.loads(line) for line in args.log.read_text().splitlines() if line]
    rows = rows[: args.drafts]
    if not rows:
        print(f"no drafts in {args.log}")
        return 1

    print(f"{len(rows)} finished drafts from {args.log.name}, "
          f"policy {rows[0]['policy']!r}")
    print(f"scored at {len(settings.categories)} categories: "
          f"{', '.join(settings.categories)}")
    if DROPPED:
        print(f"RE-SCORE: {', '.join(DROPPED)} dropped. The rosters are unchanged -- "
              f"these are the\n          same drafts, graded on fewer categories.")
    print()

    parametric: list[float] = []
    resampled: list[float] = []
    reproduced: list[float] = []

    for row in rows:
        purchases = tuple(
            Purchase(event_id=i, person_id=p["person_id"], team=p["team"],
                     price=p["price"])
            for i, p in enumerate(row["purchases"])
        )
        state = derive(purchases)
        teams = tuple(state.teams)

        modelled = parametric_scores(board, state)
        parametric.extend(modelled.win_rate[name] for name in teams)
        scores = resample_scores(board, state, donors,
                                 weeks=args.weeks, seed=row["seed"])
        resampled.extend(scores.win_rate[name] for name in teams)
        # The per-draft record does not name the seat -- it only ever logs one -- so
        # the reconstruction check reads the seat from settings, the same way the
        # harness did when it wrote the record.
        reproduced.append(abs(scores.win_rate[row.get("team", settings.my_team)]
                              - row["engine"]["resample"]))

    x = np.array(parametric)
    y = np.array(resampled)

    print(f"{len(y)} team-scores, {args.weeks} resampled weeks per draft\n")
    beta, intercept = np.polyfit(x, y, 1)
    corr = float(np.corrcoef(x, y)[0, 1])
    print(f"  beta {beta:.4f}   intercept {intercept:.4f}   corr {corr:.4f}")

    print()
    print("  for comparison, holding one axis at a time:")
    print("    phase 8       NINE cats, harness drafts, 800 scores:  beta 0.9030")
    print("    S4's gate    ELEVEN cats, random partitions, 800   :  beta 1.0345")
    print(f"    this run     {len(settings.categories):>2} cats, harness drafts, "
          f"{len(y):>3} scores  :  beta {beta:.4f}")

    print()
    print(f"  spread of parametric scores: {x.std():.5f}")
    print(f"  spread of resampled scores : {y.std():.5f}")

    # A gate on the RECONSTRUCTION, not on beta. Beta is the finding; what has to be
    # true for the finding to mean anything is that the state rebuilt from the log is
    # the state the harness scored. Re-scoring at a different category count grades a
    # different quantity, so the check only applies to the pass that did not drop any.
    print()
    worst = max(reproduced)
    if DROPPED:
        print(f"  reconstruction check skipped: this pass scores "
              f"{len(settings.categories)} categories, the log holds "
              f"{len(settings.categories) + len(DROPPED)}.")
    else:
        print(f"  rebuilt-state check: worst |recomputed - logged| over the seat's own "
              f"resample score = {worst:.2e}")
        if worst > 1e-9:
            print("\nFAILED: the state rebuilt from the log does not reproduce the "
                  "score the harness\nrecorded, so everything above is fitted on the "
                  "wrong rosters.")
            return 1

    print()
    print("=" * 78)
    print("Reported, not gated. Beta is one statistic of one roster design; what this "
          "script\nbuys is that the two candidate causes are now separated, and the "
          "table above says\nwhich of them moves it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
