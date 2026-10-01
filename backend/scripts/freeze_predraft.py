#!/usr/bin/env python3
"""Freeze the pre-draft board for the Pre-draft tab.

    python backend/scripts/freeze_predraft.py [PROJECTIONS_FILE]

PROJECTIONS_FILE defaults to the save that was live during the 2026-09-28/29 auction,
`backend/data/hashtag_projections_2026-09-16.html`. Pass a different file only if you are
freezing a different auction. Values are computed under the CURRENT league settings, so
run this before changing categories or roster size, not after.

Writes `backend/data/predraft_snapshot.json` (gitignored: it is the paid projections in
another format). Reads the draft log; never writes it.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT = ROOT / "backend" / "data" / "hashtag_projections_2026-09-16.html"

source = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
if not source.exists():
    sys.exit(f"projections file not found: {source}")
# Must be set before the board is built: `_default_path` reads it to choose the file.
os.environ["PROJECTIONS_PATH"] = str(source)
sys.path.insert(0, str(ROOT))

from backend.fbb.api.predraft import build_snapshot, write_snapshot  # noqa: E402
from backend.fbb.league.events import get_draft_log  # noqa: E402
from backend.fbb.pricing.board import static_board  # noqa: E402

payload = build_snapshot(static_board(), get_draft_log().events, source=source.name)
path = write_snapshot(payload)
drafted = sum(1 for p in payload["players"] if p["drafted_by"])
print(f"froze {len(payload['players'])} players from {source.name}")
print(f"auction result: {drafted} drafted, cut at {payload['auction_end']}")
print(f"settings: {payload['settings']}")
print(f"wrote {path}")
