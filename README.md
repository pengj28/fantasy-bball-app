# Fantasy Basketball App

A local, single-user tool for a 16-team, $200 auction, 9-category **Head-to-Head Most
Categories** league. Five tabs:

| Tab | What it does |
|---|---|
| **My Team** | Roster, projected stats, category strengths, position coverage |
| **Draft Helper** | Live auction pricing — market price, personal max bid, punt standings |
| **League Board** | All-pairs matchup win probabilities across every team |
| **Trade Analyzer** | How a proposed trade moves the league board |
| **League Settings** | Team count, roster spots, budget, position rules — all live-editable |

The modelling rests on Rosenof's G-score ([arXiv:2307.02188]) and H-score
([arXiv:2409.09884]) papers, extended with a per-player weekly variance model that the
papers explicitly leave as future work. `REBUILD_PROMPT.md` is the specification;
[`docs/PLAN.md`](docs/PLAN.md) is the build plan — project rules, what is done, what is
left, and where this build deliberately departs from the spec.

**Build state: the static layer works, the live layer does not exist yet.** The board
prices every player pre-draft, but there is nothing to run in a browser — see the plan.

[arXiv:2307.02188]: https://arxiv.org/abs/2307.02188
[arXiv:2409.09884]: https://arxiv.org/abs/2409.09884

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Getting the projections

The stats source is a **saved copy** of the Hashtag Basketball projections page, not an
API call. The full table is behind a $2.50/mo Patreon tier, and the page is an ASP.NET
WebForms GridView whose filters are `__VIEWSTATE` post-backs rather than query params —
so scraping it would mean storing a session cookie and replaying post-backs, which is
brittle and pointless for a table refreshed by hand a few times a year.

Log in at <https://hashtagbasketball.com/fantasy-basketball-projections> and set:

| Filter | Value | Why it matters |
|---|---|---|
| **Show** | **All** | Anything else truncates the pool and wrecks replacement level |
| **Min GP** | 0 | Keeps fringe players in the reference pool |
| Position | All | |
| Team | All | |
| **Data From** | Rest of Season Projections | |
| **Based On** | **Averages** | Totals are ~70× too large and otherwise look valid |
| **Pos & ADP** | **ESPN** | The real auction runs on ESPN; eligibility genuinely differs by provider |
| Categories | all ticked | Makes/attempts are mandatory — a bare percentage is unusable |

Save as HTML-only to `backend/data/hashtag_projections.html`.

**Then verify it before you trust it:**

```bash
.venv/bin/python backend/scripts/check_import.py
```

A wrong filter mostly still *parses* — that is the danger. The script reports row count,
per-position depth, per-game vs totals, and every name that failed identity resolution,
split into genuine rookies (expected) and probable spelling variants (need an alias).

## Checking the board

Once the pool imports cleanly, look at what it prices:

```bash
.venv/bin/python backend/scripts/check_board.py
```

This is a required step, not a convenience. Three of this system's worst bugs were
invisible to unit tests and to reading the formulas, and obvious within thirty seconds of
looking at an actual board. The script checks the reference shape — ~144 of ~430 players
clear replacement (exactly the league roster-spot count), the top of the board is the
consensus top-5 at roughly $75–115, the tail bottoms out at $1 — and then prints the
board so you can judge the names yourself.

It also prints each category's week-to-week noise as denominator inflation over a plain
Z-score. If any category shows ~1.00 there, units have slipped somewhere and the
G-scores have silently collapsed into Z-scores.

## Tests

```bash
.venv/bin/python -m pytest backend/tests/ -q
```

## Layout

The target shape, with what is actually built marked. Empty directories are placeholders
for phases that have not started — see [`docs/PLAN.md`](docs/PLAN.md).

```
backend/fbb/
  constants.py      built    constants by provenance: fitted / structural / guess
  settings.py       built    runtime-mutable league config, read at call time
  projections/      built    source adapters, identity resolution, overrides, pool
  model/            partial  variance + G-scores built; win prob, objective,
                             punt layer are phases 3-4
  pricing/          partial  replacement, VOR, exchange rate, market price built;
                             additive-lambda bids and max bid are phase 5
  league/           empty    event-sourced draft log, roster derivation, matching
  api/              empty    FastAPI snapshot + mutation endpoints
frontend/           empty    Vite + React
backend/scripts/    built    check_import.py, check_board.py
```

## Notes

- The saved projections page is **gitignored** — it is paid content, don't redistribute it.
- ESPN cookies (`SWID` / `espn_s2`) must never be committed. `.env` is gitignored.
