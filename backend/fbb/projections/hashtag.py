"""Adapter for a saved Hashtag Basketball projections page.

The source is a SAVED COPY of a web page, not an API call, and that is deliberate:
the full table sits behind a paid Patreon tier, and the page is an ASP.NET WebForms
GridView whose filters are __VIEWSTATE post-backs rather than query params. Scraping it
would mean storing a session cookie and replaying post-backs -- brittle, and pointless
for a table refreshed by hand a handful of times before draft day. A saved file is a
deterministic local artifact and no credential ends up in the repo.

REQUIRED PAGE FILTERS (set these before saving, or the guards below will fire):
    Show           -> All            (defaults to Top 30; 200/300/400 also truncate)
    Min GP         -> 0
    Position       -> All
    Team           -> All
    Data From      -> <season> Rest of Season Projections
    Based On       -> Averages       (NOT totals)
    Pos & ADP      -> ESPN           (the real auction runs on ESPN, and eligibility
                                      genuinely differs between providers)
    Categories     -> all ticked
Save as HTML-only.

MPG IS REQUIRED, and it is the one column here that is not a scored category. Since the
league added PF, projected minutes are the input the foul model multiplies its per-minute
rate by, so a save without MPG cannot price fouls at all. It sits in the default column
set, so this is a guard rather than an extra step.
"""
from __future__ import annotations

import os
import re
from html.parser import HTMLParser
from pathlib import Path

from .schema import PlayerProjection

TABLE_ID = "ContentPlaceHolder1_GridView1"

#: Hashtag header text -> our internal field name. Columns are keyed by HEADER TEXT and
#: never by index: the site's category checkboxes add and remove columns, so a fixed
#: index silently reads the wrong stat the moment a box is ticked.
_COLUMN_MAP = {
    "PLAYER": "name",
    "POS": "positions",
    "GP": "gp",
    "MPG": "mpg",
    "FG%": "fg",
    "FT%": "ft",
    "3PM": "fg3m",
    "PTS": "pts",
    "TREB": "reb",
    "AST": "ast",
    "STL": "stl",
    "BLK": "blk",
    "TO": "tov",
}
REQUIRED_HEADERS = tuple(_COLUMN_MAP)

_OPTIONAL_COLUMNS = {"ADP": "adp", "TEAM": "team"}

#: Hashtag prints percentage cells as `0.573(10.5/18.3)`. The parenthesised
#: makes/attempts are MANDATORY -- see schema.py for why a percentage-only source is
#: disqualified outright. The leading percentage is optional to the pattern, so a cell
#: printed without one still parses (on its makes, as before).
_MAKES_ATTEMPTS = re.compile(
    r"(?:([0-9]*\.?[0-9]+)\s*)?\(\s*([0-9]*\.?[0-9]+)\s*/\s*([0-9]*\.?[0-9]+)\s*\)"
)

#: ESPN writes `PG,SG`; the default provider writes `PF/C`. Accept either.
_POSITION_SPLIT = re.compile(r"[,/]")

#: A blank POS cell on a handful of deep-fringe players is normal in a full-depth
#: export -- a two-way player at 8 MPG may have no eligibility assigned yet. Above this
#: fraction it is not stragglers, it is a broken POS column (usually the wrong Pos & ADP
#: provider), and that must fail loudly rather than quietly shrink the pool.
MAX_BLANK_POSITION_FRACTION = 0.05

#: The Show filter defaults to Top 30. A 30-row table parses perfectly and silently
#: destroys every replacement level and therefore every price on the board.
MIN_PLAYERS = 200

#: The "Based On" selector can emit season TOTALS, which look superficially valid but
#: are ~70x too large. No player has ever averaged 51 PPG, so anything above this is
#: unambiguously a totals table rather than an improbable projection.
MAX_PLAUSIBLE_PPG = 60.0

#: Exact row counts the Show dropdown can produce: 50 / 100 / Top 200 / 300 / 400 / All.
#: MIN_PLAYERS alone does NOT catch a "Top 200" save -- 200 is not < 200, so a truncated
#: table sails through the one guard written to stop it. Landing on one of these counts
#: exactly is overwhelming evidence of truncation rather than coincidence: a genuine
#: "All" export lands on an arbitrary number (~580), never a round dropdown value.
SHOW_FILTER_SIZES = frozenset({50, 100, 200, 300, 400})


class ProjectionSourceError(Exception):
    """Raised when the saved page is unusable. Messages name the filter to fix."""


class _Cell:
    __slots__ = ("chunks", "anchors")

    def __init__(self) -> None:
        self.chunks: list[str] = []
        self.anchors: list[str] = []

    @property
    def text(self) -> str:
        return re.sub(r"\s+", " ", "".join(self.chunks)).strip()


class _GridViewParser(HTMLParser):
    """Pulls the one known GridView table out of the saved page.

    Uses the stdlib parser on purpose: this is a single known table, not general-purpose
    soup, and it does not justify a scraping dependency.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[_Cell]] = []
        self._in_table = False
        self._table_depth = 0
        self._row: list[_Cell] | None = None
        self._cell: _Cell | None = None
        self._anchor_depth = 0
        self._anchor_chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "table":
            if not self._in_table and attrs.get("id") == TABLE_ID:
                self._in_table = True
                self._table_depth = 1
            elif self._in_table:
                self._table_depth += 1  # nested table inside a cell
            return
        if not self._in_table:
            return
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = _Cell()
            self._row.append(self._cell)
        elif tag == "a" and self._cell is not None:
            self._anchor_depth += 1
            if self._anchor_depth == 1:
                self._anchor_chunks = []

    def handle_endtag(self, tag):
        if not self._in_table:
            return
        if tag == "table":
            self._table_depth -= 1
            if self._table_depth == 0:
                self._in_table = False
            return
        if tag == "a" and self._anchor_depth > 0:
            self._anchor_depth -= 1
            if self._anchor_depth == 0 and self._cell is not None:
                text = re.sub(r"\s+", " ", "".join(self._anchor_chunks)).strip()
                if text:
                    self._cell.anchors.append(text)
        elif tag in ("td", "th"):
            self._cell = None
        elif tag == "tr":
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.chunks.append(data)
            if self._anchor_depth > 0:
                self._anchor_chunks.append(data)


def _norm_header(text: str) -> str:
    return re.sub(r"\s+", "", text).upper()


def _parse_float(raw: str, *, field: str, player: str) -> float:
    cleaned = raw.strip()
    try:
        return float(cleaned)
    except ValueError:
        raise ProjectionSourceError(
            f"could not read {field!r} for {player!r}: {raw!r} is not a number"
        )


def _parse_makes_attempts(raw: str, *, field: str, player: str) -> tuple[float, float]:
    match = _MAKES_ATTEMPTS.search(raw)
    if not match:
        raise ProjectionSourceError(
            f"{field} cell for {player!r} has no (makes/attempts): {raw!r}. "
            f"Tick every box in the Categories panel -- the model attempt-weights "
            f"percentage categories and cannot use a bare percentage."
        )
    pct, makes, attempts = match.groups()
    # MAKES COME FROM THE PRINTED PERCENTAGE, NOT THE PRINTED MAKES. Both volumes are
    # rounded to one decimal, which is harmless for a starter (10.5/18.3 is .574 against
    # a printed .573) and destroys the rate for a low-volume shooter: Sam Hauser's FT
    # cell is `0.875 (0.3/0.3)`, which read as 100%, and Hugo Gonzalez's `0.489
    # (0.2/0.5)` as 40%. The percentage is printed to three places, so it is the
    # precise number, and pct x attempts keeps the attempts the cell states.
    if pct is not None:
        return float(pct) * float(attempts), float(attempts)
    return float(makes), float(attempts)


#: The projections page's byline, `Updated:</strong> 30 September 2026 by ...`.
_UPDATED = re.compile(r"Updated:(?:\s|<[^>]*>)*(\d{1,2}\s+[A-Za-z]+\s+\d{4})")


def updated_on(path: str | Path):
    """The date Hashtag says these projections were last updated, or None if the page
    does not say (or is not a Hashtag page). The live update folds in only games from
    this day on (`pool._load_cached`): a page saved mid-season already reflects the
    games before it."""
    from datetime import datetime

    try:
        found = _UPDATED.search(Path(path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    if not found:
        return None
    try:
        return datetime.strptime(" ".join(found.group(1).split()), "%d %B %Y").date()
    except ValueError:
        return None


def parse_projections(
    path: str | Path, *, skipped: list[str] | None = None
) -> list[PlayerProjection]:
    """Parse a saved Hashtag page into canonical projections.

    Person IDs are NOT assigned here -- identity resolution is a separate concern and
    lives in `identity.py`. Records come back with `person_id=0` as a placeholder.

    Pass `skipped` to receive the names of players dropped for having no position
    eligibility. They are genuinely unrosterable rather than mis-parsed, but dropping
    anything silently is how a pool quietly shrinks, so the names stay available.
    """
    path = Path(path)
    if not path.exists():
        raise ProjectionSourceError(
            f"No projections file at {path}. Save the Hashtag Basketball projections page "
            f"there (README, \"Getting the projections\"), then restart the app."
        )

    parser = _GridViewParser()
    parser.feed(path.read_text(encoding="utf-8", errors="replace"))

    if not parser.rows:
        raise ProjectionSourceError(
            f"no table with id={TABLE_ID!r} found in {path.name}. Save the page as "
            f"HTML-only from the projections page while logged in."
        )

    header_cells = parser.rows[0]
    headers = [_norm_header(c.text) for c in header_cells]

    missing = [h for h in REQUIRED_HEADERS if _norm_header(h) not in headers]
    if missing:
        raise ProjectionSourceError(
            f"missing required column(s) {missing} in {path.name}. Found: {headers}. "
            f"Tick every box in the Categories panel and re-save."
        )

    index = {field: headers.index(_norm_header(h)) for h, field in _COLUMN_MAP.items()}
    optional = {
        field: headers.index(_norm_header(h))
        for h, field in _OPTIONAL_COLUMNS.items()
        if _norm_header(h) in headers
    }
    header_set = set(headers)

    players: list[PlayerProjection] = []
    seen_names: set[str] = set()
    no_position: list[str] = []

    for row in parser.rows[1:]:
        texts = [c.text for c in row]

        # The GridView repeats its header every 12 rows as ordinary bold <td>s rather
        # than <th>s, so they arrive looking exactly like data rows.
        if {_norm_header(t) for t in texts if t} <= header_set and len(texts) >= 3:
            continue
        if len(row) <= max(index.values()):
            continue

        name_cell = row[index["name"]]
        # The PLAYER cell holds two anchors -- full name plus a mobile abbreviation --
        # wrapped in tooltip markup. Flattening yields "Nikola JokicN.Jokic", so take
        # the first anchor rather than the cell text.
        name = name_cell.anchors[0] if name_cell.anchors else name_cell.text
        if not name:
            continue
        if name in seen_names:
            continue
        seen_names.add(name)

        fgm, fga = _parse_makes_attempts(
            texts[index["fg"]], field="FG%", player=name
        )
        ftm, fta = _parse_makes_attempts(
            texts[index["ft"]], field="FT%", player=name
        )

        positions = tuple(
            tok.strip().upper()
            for tok in _POSITION_SPLIT.split(texts[index["positions"]])
            if tok.strip()
        )
        if not positions:
            # Cannot fill any roster slot, so carrying them would only pollute the
            # reference pool and the per-position replacement search.
            no_position.append(name)
            continue

        adp_raw = texts[optional["adp"]].strip() if "adp" in optional else ""
        players.append(
            PlayerProjection(
                person_id=0,
                name=name,
                positions=positions,
                gp=int(_parse_float(texts[index["gp"]], field="GP", player=name)),
                mpg=_parse_float(texts[index["mpg"]], field="MPG", player=name),
                fgm=fgm,
                fga=fga,
                ftm=ftm,
                fta=fta,
                fg3m=_parse_float(texts[index["fg3m"]], field="3PM", player=name),
                pts=_parse_float(texts[index["pts"]], field="PTS", player=name),
                reb=_parse_float(texts[index["reb"]], field="TREB", player=name),
                ast=_parse_float(texts[index["ast"]], field="AST", player=name),
                stl=_parse_float(texts[index["stl"]], field="STL", player=name),
                blk=_parse_float(texts[index["blk"]], field="BLK", player=name),
                tov=_parse_float(texts[index["tov"]], field="TO", player=name),
                adp=float(adp_raw) if adp_raw else None,
                team=texts[optional["team"]].strip() if "team" in optional else None,
            )
        )

    total = len(players) + len(no_position)
    if total and len(no_position) / total > MAX_BLANK_POSITION_FRACTION:
        raise ProjectionSourceError(
            f"{len(no_position)} of {total} rows have an empty POS cell "
            f"({100 * len(no_position) / total:.0f}%). That is a broken POS column, not "
            f"stragglers -- set Pos & ADP to ESPN and re-save. "
            f"Examples: {no_position[:5]}"
        )
    if skipped is not None:
        skipped.extend(no_position)

    _assert_usable(players, path)
    return players


def _assert_usable(players: list[PlayerProjection], path: Path) -> None:
    """Loud guards. A wrong filter mostly still parses, so the failures must scream."""
    allow_truncated = os.environ.get("PROJECTIONS_ALLOW_TRUNCATED") == "1"
    if len(players) in SHOW_FILTER_SIZES and not allow_truncated:
        raise ProjectionSourceError(
            f"{path.name} holds exactly {len(players)} players, which is one of the "
            f"Show dropdown's truncation options ({sorted(SHOW_FILTER_SIZES)}). Set "
            f"Show to All and re-save.\n\n"
            f"Why this matters: the G-score reference pool is bootstrapped by taking "
            f"the top {MIN_PLAYERS} of the FULL pool and recomputing the pool "
            f"statistics from that subset. On a {len(players)}-row table that step "
            f"becomes a no-op, and replacement level lands far too high -- so every "
            f"VOR and every market price on the board is compressed.\n"
            f"Set PROJECTIONS_ALLOW_TRUNCATED=1 to override during development."
        )

    if len(players) < MIN_PLAYERS:
        raise ProjectionSourceError(
            f"only {len(players)} players in {path.name}, need >= {MIN_PLAYERS}. "
            f"Set the Show filter to All and re-save. A truncated table parses fine "
            f"and silently destroys every replacement level and every price."
        )

    peak = max(players, key=lambda p: p.pts)
    if peak.pts > MAX_PLAUSIBLE_PPG:
        raise ProjectionSourceError(
            f"{peak.name} projected at {peak.pts} PTS -- above {MAX_PLAUSIBLE_PPG}, so "
            f"this is a season-TOTALS table, not per-game. Set Based On to Averages "
            f"and re-save."
        )
