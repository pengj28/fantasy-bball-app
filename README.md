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

**Build state: the backend is complete and serves over localhost REST; the UI is next.**
The board prices every player live — market price, personal max bid, punt standings,
fit-delta and bargain highlights — and one measured weakness in the max-bid curve is
documented in the plan. See [`docs/PLAN.md`](docs/PLAN.md).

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

## Checking the live board

Phases 3-5 add everything that depends on draft state. The third check script prices the
whole board for your seat and reports the reference shape:

```bash
.venv/bin/python backend/scripts/check_bids.py
```

It verifies that fit delta is exactly zero before the first pick, that the inflation
ticker reads 0%, and that the `+$1` opponent-ceiling artifact is never highlighted as a
bargain. It also prints the **noise floor of the willingness-to-pay curve**, measured on
candidates who cannot affect your lineup and whose curves must therefore be identical.
That floor is currently large relative to the signal — read it before trusting any single
max bid, and see the Phase 5 section of the plan for what is known about why.

## Running the API

```bash
.venv/bin/python -m uvicorn backend.fbb.api.app:app --reload --port 8000
```

One read endpoint returns everything the screen needs — board, teams, strategy standings,
category strengths, history and both exchange rates — because splitting it per panel
previously ran the punt ensemble twice and the pool pipeline three times per refresh.
Every mutation returns that same full snapshot, so a purchase is one round trip.

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/snapshot?team=&locked=` | Everything. `locked` is a comma-separated punt lock |
| `POST` | `/api/preview` | What-if a purchase, **without touching the log** |
| `POST` | `/api/purchase` | Record a purchase |
| `POST` | `/api/undo` | Take back the last one |
| `POST` | `/api/edit` | Amend **any** past purchase, not just the last |
| `POST` | `/api/delete` | Remove one purchase |
| `GET`/`POST` | `/api/settings` | Read or edit league config, then re-derive |
| `GET`/`POST` | `/api/export`, `/api/import` | One-button backup and restore |

A full re-derive after a purchase is ~290 ms; a repeat read is ~3 ms off a one-slot memo.
Rejections come back as 400s carrying the domain error's own sentence, which is better UI
copy than any code the API could invent.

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
  model/            built    variance, G-scores, win prob, Poisson-binomial objective,
                             imputation, marginal value, punt ensemble
  pricing/          built    replacement, VOR, both exchange rates, market price,
                             additive-lambda opponent bids, the WTP curve, highlighting
  league/           built    event-sourced draft log, roster derivation, matching
  api/              built    one snapshot endpoint, mutations, strengths panel
frontend/           empty    Vite + React
backend/scripts/    built    check_import.py, check_board.py, check_bids.py
```

## Notes

- The saved projections page is **gitignored** — it is paid content, don't redistribute it.
- ESPN cookies (`SWID` / `espn_s2`) must never be committed. `.env` is gitignored.
