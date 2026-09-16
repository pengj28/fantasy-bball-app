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
papers explicitly leave as future work. `REBUILD_PROMPT.md` is the design record of an
earlier build; `docs/` explains where this one departs from it and why.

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

## Tests

```bash
.venv/bin/python -m pytest backend/tests/ -q
```

## Layout

```
backend/fbb/
  constants.py      model constants grouped by provenance: fitted / structural / guess
  settings.py       runtime-mutable league config, read at call time
  projections/      source adapters, identity resolution, overrides, pool loading
  model/            variance, G-scores, win probability, objective, punt layer
  pricing/          replacement levels, VOR, exchange rate, market price, max bid
  league/           event-sourced draft log, roster derivation, position matching
  api/              FastAPI snapshot + mutation endpoints
frontend/           Vite + React
```

## Notes

- The saved projections page is **gitignored** — it is paid content, don't redistribute it.
- ESPN cookies (`SWID` / `espn_s2`) must never be committed. `.env` is gitignored.
