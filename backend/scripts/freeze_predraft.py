#!/usr/bin/env python3
"""Freeze the pre-draft board for the season helper's Pre-draft tab, by hand.

A draft exported from the draft helper already carries this board, and importing it
writes it. This script is for rebuilding it from an archived projections file.

    python backend/scripts/freeze_predraft.py [PROJECTIONS_FILE]

PROJECTIONS_FILE defaults to the save that was live during the 2026-09-28/29 auction,
`backend/data/hashtag_projections_2026-09-16.html`. Pass a different file only if you are
freezing a different auction.

It runs the Draft tab's own snapshot at an EMPTY draft, under a temporary UNLOCKED copy of
the current league settings, so the values are the pick-0 ones. Your real settings and
draft log are never read for state and never written. Values use the current settings'
teams, roster size and categories, so re-freeze before changing those, not after.

Reads the SEASON store's settings and writes `backend/data/season/predraft_snapshot.json`
(gitignored: it is the paid projections in another format).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DATA = ROOT / "backend" / "data"
DEFAULT = DATA / "hashtag_projections_2026-09-16.html"

source = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
if not source.exists():
    sys.exit(f"projections file not found: {source}")

# All three must be set before anything is imported: the paths are read at call time,
# but `get_settings` caches its first read.
scratch = Path(tempfile.mkdtemp(prefix="freeze_predraft_"))
SEASON = DATA / "season"
settings = json.loads((SEASON / "settings.json").read_text())
settings["draft_locked"] = False
(scratch / "settings.json").write_text(json.dumps(settings))
os.environ["FBB_SETTINGS_PATH"] = str(scratch / "settings.json")
os.environ["FBB_DRAFT_LOG_PATH"] = str(scratch / "draft_log.jsonl")   # empty: pick 0
os.environ["PROJECTIONS_PATH"] = str(source)
os.environ["FBB_PREDRAFT_PATH"] = str(SEASON / "predraft_snapshot.json")
sys.path.insert(0, str(ROOT))

from backend.fbb.api.predraft import build_snapshot, write_snapshot  # noqa: E402
from backend.fbb.pricing.board import static_board  # noqa: E402

payload = build_snapshot(static_board(), source=source.name)
path = write_snapshot(payload)
print(f"froze {len(payload['board'])} players from {source.name}")
print(f"settings: {payload['settings']}")
print(f"wrote {path}")
