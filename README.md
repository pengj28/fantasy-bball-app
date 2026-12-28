# Fantasy Basketball Helper

Two local web apps for **head-to-head category leagues**: one prices players during your
auction draft, the other helps you run your team for the rest of the season.

Everything runs on your own computer. If your league is on ESPN, the season app keeps its
rosters in sync by itself.

![The league board: every team's chance of winning each category](docs/images/league-board.png)

*Screenshots show the made-up demo league. You can run it yourself in one command.*

**Contents:** [Try it](#try-it-in-one-command) · [What it does](#what-it-does) ·
[Will it work for my league?](#will-it-work-for-my-league) ·
[Set it up](#set-it-up-for-your-league) · [Draft day](#draft-day) ·
[During the season](#during-the-season) · [Troubleshooting](#troubleshooting)

## Try it in one command

You need [Python 3.10+](https://www.python.org/downloads/) and
[Node.js 20+](https://nodejs.org), on macOS or Linux. On Windows, use
[WSL](https://learn.microsoft.com/windows/wsl/install).

```bash
git clone https://github.com/pengj28/fantasy-bball-app.git
cd fantasy-bball-app
./demo.sh
```

This starts both apps on a 10-team demo league, with no ESPN account or projections needed:

- Season helper: <http://127.0.0.1:8010>
- Draft helper, partway through an auction: <http://127.0.0.1:8011>

Click anything you like. Each run of `./demo.sh` starts the demo over, and it never touches
a real league you have set up. Stop it with `./demo.sh stop`.

## What it does

### Draft helper

![The draft board in the middle of an auction](docs/images/draft.png)

Record each sale as it happens, and the board re-prices everyone still available.

| On screen | What it tells you |
|---|---|
| **$** | The going rate for that player in your league |
| **Walk-away** | The price where he stops being worth it **for your roster**. A `—` means no estimate, so go by **$** |
| **Clear** | What the room will probably make you pay |
| **Surplus** | Walk-away minus clear. Rows with a clear surplus are tinted green |
| **Build** | Which categories your roster is best placed to give up ("punt") |
| **Category strengths** | How your roster does in each category against an average team |

**What-if** shows the whole board as it would look after a purchase, without recording it.
The **Rosters** tab shows every team, where you can fix a price or move a player.

### Season helper

**Rosters.** Every team in the league, IR included. The ESPN sync lives here too.

![Every roster in the league](docs/images/rosters.png)

**League board.** Each team's chance of beating every other team, and of winning each
category. (Pictured at the top.) It can also show the league with every injured player back.

**Matchup sim.** Pick two teams and a week, then play it up to 10,000 times using the real
NBA schedule. Click a day to sit a player. With ESPN linked, a week in progress starts from
its actual score.

![A simulated matchup](docs/images/matchup-sim.png)

**Waivers.** Every free agent, ranked by how much he would raise *your* chance of winning,
with the best player to drop for him. You can look at the rest of the season or at one
matchup.

![Free agents ranked by win probability added](docs/images/waivers.png)

**Trades.** Tick players on two teams to see what the trade does to both, category by
category, and to everyone else.

![A trade analysed](docs/images/trades.png)

**Player stats.** Sort, filter and compare every player. Once games start, projections
update daily with real results.

![The player table](docs/images/player-stats.png)

**Standings/bracket.** Your ESPN standings and a playoff bracket you can fill in. Needs ESPN
linked.

## Will it work for my league?

| Your league | Supported? |
|---|---|
| Head-to-head, most categories wins the week | **Yes**, this is what it is built for |
| Head-to-head, each category counts | Partly. Per-category chances are right, but the overall "win %" means winning the most categories |
| 5, 7, 9 or 11 categories from FG%, FT%, 3PM, PTS, REB, AST, STL, BLK, TO, PF, FGMI | **Yes** |
| An even number of categories, or others such as double-doubles or A/TO | No |
| Points or roto | No |
| Any team count, roster size, budget or number of IR slots | **Yes**, in Settings |
| Auction draft | **Yes**, both apps |
| Snake draft | Season helper only |
| ESPN | **Yes**, rosters sync automatically |
| Yahoo, Sleeper, Fantrax and others | Yes, but you record moves by hand |

## Set it up for your league

### 1. Install

```bash
./setup.sh
```

The first run installs everything, then stops and asks for projections.

### 2. Add projections

The apps need a table of projected stats. It isn't included, because the good one is paid.

**Recommended: Hashtag Basketball** (a low-cost Patreon tier). Log in at
[hashtagbasketball.com/fantasy-basketball-projections](https://hashtagbasketball.com/fantasy-basketball-projections)
and set these filters:

| Filter | Set to |
|---|---|
| Show | **All** |
| Min GP | 0 |
| Position, Team | All |
| Data From | Rest of Season Projections |
| Based On | **Averages** |
| Pos & ADP | **ESPN** |
| Categories | every box ticked |

Save the page as **HTML only** to `backend/data/hashtag_projections.html`. It is paid
content, so don't share or commit it; the repo is set up to ignore it.

**Free: last season's averages.** This knows nothing about rookies, injuries or new roles, so
it is weak for a draft. It is more useful during the season, when real games correct it.

```bash
.venv/bin/python backend/scripts/build_free_projections.py --out backend/data/hashtag_projections.html
```

### 3. Start the apps

```bash
./setup.sh
```

It checks the projections, tells you if a filter was wrong, and starts both apps:

- Season helper: <http://127.0.0.1:8000>
- Draft helper: <http://127.0.0.1:8001>

From then on, use `./reload.sh` to start or restart them and `./reload.sh stop` to stop.

### 4. Enter your league

**Drafting by auction with this app?** Do this in the draft helper:

1. Open **Settings** and fill in your league. Hover a field if its name isn't clear.
2. Open **Rosters** and click each team's name to rename it. You record sales by team name,
   so do this before the draft.

<img src="docs/images/settings.png" alt="The League settings form" width="340">

**Already drafted on ESPN?** Do this in the season helper, and skip the draft helper:

1. On the **Rosters** tab, enter your league id. It is the number after `leagueId=` in your
   league's web address.
2. If your league is private, also enter your `espn_s2` and `SWID` cookies
   ([how to find them](#finding-your-espn-cookies)).
3. Click **Connect**, then **Set this league up from ESPN**. That brings in the teams,
   settings and rosters.
4. Check **Settings**, especially **My team** and the categories.

**Not on ESPN?** Enter your league in the draft helper as above, record who owns whom on its
draft tab ($1 each works), then follow [After the draft](#after-the-draft).

### Finding your ESPN cookies

1. Log in to ESPN in your browser and open your league.
2. Open the developer tools (F12, or Cmd+Option+I on a Mac).
3. Go to **Application** (Chrome, Edge) or **Storage** (Firefox), then **Cookies**, then
   `espn.com`.
4. Copy the values of `espn_s2` and `SWID`, including the curly braces in `SWID`.

These work like a password to your ESPN account, so never share them. The app keeps them in
a file on your computer and sends them only to ESPN.

## Draft day

**The night before,** save a fresh projections page and check it:

```bash
.venv/bin/python backend/scripts/check_import.py
./reload.sh draft
```

**For each sale:** type part of the player's name, pick him with the arrow keys and Enter,
choose the team, type the price, and press Enter.

| Need to | Do this |
|---|---|
| Undo the last sale | Cmd+Z or Ctrl+Z |
| Fix an older one | **edit** in Recent Picks |
| Jump back to the search box | `/` |
| Recover from a crash or restart | `./reload.sh draft`; every sale is already saved |

### After the draft

1. In the draft helper, click **Export to season** and save the file.
2. In the season helper, click **Import draft** and choose it.
3. If you use ESPN, link the league on the **Rosters** tab and match up the team names.

The export contains your projections, so keep it private too.

## During the season

- **ESPN rosters** sync when you open the season helper and every five minutes while it is
  open. Real moves belong on ESPN: a trade recorded only here is undone by the next sync.
- **Stats** update while the season helper is running, as NBA games finish.
- **After big injury news,** save a new projections page over the old one. To see how it
  affects your league first, run
  `.venv/bin/python backend/scripts/check_roster_vs_projections.py NEW_FILE.html`.

**Starting a new season:** save new projections, change `DEFAULT_SEASON` in
`backend/fbb/sim/schedule.py`, and run `.venv/bin/python backend/scripts/fetch_schedule.py`.
For a blank draft, stop the apps and move `backend/data/draft/` somewhere safe.

## Troubleshooting

| Problem | Fix |
|---|---|
| "No projections file" | Do [step 2](#2-add-projections). The file name and folder must match exactly |
| `check_import.py` reports FAIL | It names the filter to change. Fix it and save the page again |
| "Port 8000 is in use by another program" | `SEASON_PORT=8100 DRAFT_PORT=8101 ./reload.sh` |
| ESPN refuses the cookies | They expire. Copy fresh ones |
| ESPN sync says **needs you** | Open **Rosters**. It is asking you to link a team or confirm a player |
| "Set this league up from ESPN" is missing | It appears only while the league has no players |
| Settings refuses your categories | The number of categories must be odd |
| Something else | The logs are in `out/season.log` and `out/draft.log` |

## Your data

Your league, cookies and projections stay in `backend/data/`, which git ignores apart from a
short list of public files. To back up your league, copy `backend/data/season/` and
`backend/data/draft/`. If you fork this repo, keep those rules in `.gitignore`.

## For developers

FastAPI and NumPy behind a React frontend.

```bash
.venv/bin/python -m pytest backend/tests -q   # slow; pass a file name to run one part
cd frontend && npm test
```

- [docs/REFERENCE.md](docs/REFERENCE.md): how each feature behaves, the API, the code layout
- [docs/MODEL_BRIEF.md](docs/MODEL_BRIEF.md): how the numbers are calculated
- [docs/PLAN.md](docs/PLAN.md): build history and measurements
- [AGENTS.md](AGENTS.md): working rules for this repo

The model builds on two papers by Zach Rosenof:
[arXiv:2307.02188](https://arxiv.org/abs/2307.02188) and
[arXiv:2409.09884](https://arxiv.org/abs/2409.09884).
