# Reference: how each part behaves, and why

The detail behind the [README](../README.md): how the live projections, the tabs, the draft
handoff and the ESPN sync work, how to check the model, and the API. The model itself is in
[MODEL_BRIEF.md](MODEL_BRIEF.md), and its build history is in [PLAN.md](PLAN.md).

Measurements quoted here were taken on the author's league (20 teams, 7 roster spots, nine
categories, $200) unless they say otherwise. They will differ for yours.

## Live projections (season helper)

**The season helper's stats update themselves every day.** It takes the saved Hashtag page
as the preseason projection and folds in every game played this season, from the NBA
stats API (`nba_api`'s `PlayerGameLogs`: one request for the whole season). A background
thread in the app refetches once a day, shortly after **8 AM** (the same rollover ESPN and
the Matchup sim use, by when every game of the night before is final), then rebuilds the
board, so waivers, trades, the League Board, Player stats and the Matchup sim all move
with it. The Waivers tab's **Left** column -- games each player's team has left in the
current matchup week -- rolls over at the same 8 AM.

**And game by game in between.** Every 5 minutes while games are on, the app checks the
NBA scoreboard (stats.nba.com `ScoreboardV3`); when a game goes Final and its box scores
reach the logs, that game is over everywhere within minutes, not at 8 AM: the Matchup sim
fixes each player's real line (a dashed box; a rostered player with no line is a DNP,
"–") and simulates only what is left, the Waivers tab's Left drops it, and the
projections fold it in. At 8 AM the day hands over to ESPN's own box scores as before.
Live, in-progress stats are not used: a game counts once it is final. The header says through which day: **Stats thru Oct 24**. The draft helper, the frozen
pre-draft board ("board $") and every offline script keep the projections exactly as saved.

How a player's line moves is a Bayesian update built entirely from constants already
fitted in `covariance_fit.json` -- the projection's error (Omega) against per-game noise
-- so there is no "trust recent games this much" knob. Noisy stats (steals, blocks) move
slowly; role-driven ones (attempts, points) faster; correlated stats move together. The
player's projection error shrinks as he plays, plus a fitted in-season drift term, and the
win probabilities use that. Details in `backend/fbb/projections/live.py`.

**Backtested** on 2025-26 (153 regulars, a carry-forward prior from 2024-25):

```bash
.venv/bin/python backend/scripts/check_live_update.py [--min-mpg 12]
```

Mean squared error against each player's rest of season, relative to the projection alone:
0.84 after 1 game, 0.72 after 3, 0.61 after 10, 0.53 after 30. The season-so-far
average alone is 7.1, 2.9, 1.1 and 0.66 -- far worse early, and still worse at 30 games.
The fitted Omega is also checked for calibration: scaling it by 0.5 or 2 does worse at
every checkpoint, so the update moves neither too fast nor too slow on early games.

**A trade restarts the update.** A traded player's games on his old team are not pooled
with his new ones: his line at the trade date becomes the starting point, with the full
preseason uncertainty, and only new-team games move it from there. On every one-move
trade of 2025-26 and 2024-25 (19 and 24 players) this cut the error against his rest of
season to 0.82 / 0.86 of pooling after 3 games on the new team, 0.86 / 0.80 after 10.
A role change without a trade is still pooled.

**Every player is on the team the NBA lists him on today.** The NBA's player index is
fetched every morning with the logs (`nba_rosters_<season>.json`), so a signing, trade or
release moves a player's schedule the day it happens, not once he plays for someone new.
A player on no roster (waived, or unsigned all season) shows as **FA** and plays no games
in the Matchup sim or the games-left counts. A game logged since that morning's fetch
outranks it. His season value is unchanged: Hashtag's GP still stands until a re-save.

Not updated: **games played** (Hashtag's GP stays the durability forecast -- injuries still
reach the model through the IR flag and a re-save), and players missing from the saved
page. Re-saving the Hashtag page mid-season still works and is still worth doing after
big injury news: the new page becomes the prior and this season's games are folded into
it again.

## Projected fouls

**Not scored right now.** The league dropped PF on 2026-09-22, so nothing below affects a
price today. It is kept, and kept working, because the league scored fouls from 2026-09-18
to 2026-09-22 and the fit behind it cost two seasons of game logs. Re-activating it is a
Settings-tab edit.

PF was the only scored category with no projection source. Hashtag does not publish it,
DARKO does not offer it, and ESPN — the league's own provider, so the likeliest place to
look — projects fifteen quantities for 2026-27 without fouls among them. So it is modelled:

```
pf/game  =  shrunk PF/36  ×  projected MPG / 36
```

Fouls are a **per-minute** trait, which is why the two halves are split. PF/36 carries
year to year at r ≈ 0.76 while PF/*game* carries at only ≈ 0.67 — the per-game number
moves whenever minutes move. Predicting the following season, this construction lands at
RMSE 0.335 / r = 0.859, against 0.447 for a shrunk per-game carry-forward. That is better
than TOV's own year-over-year carry (0.810), a category that *does* have a projection
source.

The table is **precomputed and committed** (`backend/data/pf_rates.json`, ~37 kB), because
fitting it needs two seasons of gitignored game logs and a network call. Draft day reads
the repo and nothing else — the same rule the ESPN feed lives under.

```bash
.venv/bin/python backend/scripts/build_pf_rates.py     # network; run once a season
```

Coverage on the current pool is 387/428 (90%): 375 from last season's logs, 12 from the
season before for players who missed a year — that rung is what rescues returning stars
like Haliburton — and 41 on a positional prior. Inside the 144-player rostered tier only
**five** fall back to the prior, carrying $35 of board value between them — and all five
turn out to have no NBA person id at all, i.e. they are players the league has never
seen. That is a satisfying check on the cascade: the set it cannot model and the set no
source *could* model are the same set. When fouls are scored they render with a `?` on the
board and are counted in the footer; when they are not, the column and the flag are both
absent, because a "we guessed" warning about a number that cannot move a price is noise on
the one screen that must not have any. Fouls move centres most (C 3.53 PF/36 against PG
2.81), so a guessed rate on a rookie big is the one worth correcting by hand in
`overrides.json` — `pf` is an overridable field.

A missing `pf_rates.json` is **fatal only when fouls are scored**. Otherwise the pool
loads without it, which is the point: refusing to boot on draft night over a table that
needs a network call to rebuild, for a category nobody scores, is the exact failure the
"never depend on an optional input" rule exists to prevent.

## Checking the board

Once the pool imports cleanly, look at what it prices:

```bash
.venv/bin/python backend/scripts/check_board.py
```

This is a required step, not a convenience. Three of this system's worst bugs were
invisible to unit tests and to reading the formulas, and obvious within thirty seconds of
looking at an actual board. The script checks the reference shape — about as many players
clear replacement as the league rosters (142 against a target of 140 at 20 × 7), the top of
the board is the consensus top-5 at roughly $69–139, the tail bottoms out at $1 — and then
prints the board so you can judge the names yourself.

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
ticker reads 0%, that walk-away is not capped by expected clearing, and that the old
mechanical `market + $1` max-bid artifact is gone. It also prints the **noise floor of the
willingness-to-pay curve**, measured on candidates who cannot affect your lineup and whose
curves must therefore be identical. Since Phase 12's S3 made the lineup the whole roster,
no candidate is lineup-inert and that floor is reported as `n/a` rather than silently
skipped.

Three more, none of which needs to run on draft day:

```bash
.venv/bin/python backend/scripts/check_continuation.py   # S1: the frontier is monotone
.venv/bin/python backend/scripts/check_lineup.py         # S3: what the 7-slot cap costs
.venv/bin/python backend/scripts/check_calibration.py    # phase 14: matchups vs real joint weeks
```

`check_lineup.py` needs the schedule cache, which is one command and one network call:
`.venv/bin/python backend/scripts/fetch_schedule.py`. `check_calibration.py` needs the
game-log cache from `fetch_game_logs.py`.

### The covariance fit

Every win probability in the app is computed from `backend/data/covariance_fit.json`, which
is committed: weekly per-game noise and its correlation between stats, how often an absence
is long enough to cover from the wire, and how far projections land from the season they
forecast. Refit it only when a new season of game logs exists:

```bash
.venv/bin/python backend/scripts/fetch_game_logs.py --season 2025-26
.venv/bin/python backend/scripts/fetch_game_logs.py --season 2024-25
.venv/bin/python backend/scripts/build_covariance_fit.py
```

The script refuses to write if its estimator fails to reproduce the fitted `DISPERSION`
constants, which is the check that it is measuring what it claims to. Phase 14 in
`docs/PLAN.md` explains every part of it.

## Reading the draft board

**What to trust on the board, and what not to.** Market price is the stable reference.
The **walk-away** column is your roster's intrinsic WTP crossing, not an opening bid;
**expected clear** estimates what the strongest rival may make you pay; **surplus** is the
difference. **A `—` means no signal, not "worth nothing"** — use market price for those
players. The ⭐ (fits your build) and green tint (at least one auction increment of expected
surplus) are separate signals and stay useful.

Before the first pick, **51 of 142 rows render as `—`**, and where they sit matters more
than the count: every player above $50 is priced (0 of 20 blank), 6 of 47 are blank in the
$25–50 band, 13 of 35 in $12–25, and 32 of 40 below $12. So the blanks are concentrated
exactly where a blank costs you nothing — pay market for a $2 player — and the expensive
tier that actually decides a draft is fully priced and close to market: Jokić $132 against
a $139 market, SGA $112 against $121, Wembanyama $100 against $117.

⚠️ **The middle of the board is compressed, though, and that is the live weakness.** The 26
players spanning ranks 5 through 30 are priced inside **$14.19** of each other, against
$51.76 at 16 × 7 — so the walk-away column separates the top tier well and the middle tier
poorly. MODEL_BRIEF §20.20 measures why across four league shapes and §20.21 records that the
punt-menu edit moved every one of these figures: the compression is a search artefact of
`OPTION_POINTS`, the number of budget levels the completion generators run at, and it widens
sharply when that ladder is refined. Treat close walk-aways in the middle as ties rather
than as a ranking.

⚠️ The blank rate moved once before, under Phase 12's S3: at the old `contributors = 7`
only 1 of 145 was blank, but that board also called 139 of 145 players a bargain and valued
the top nine at $890 against a $200 budget. **S5's harness run adjudicated that**, and the
post-S3 board wins: the seat spends its whole budget and beats its own control, where the
pre-S1 build could not spend $200 at all. The blanks do not starve it.

**The board shows the whole pool — all 428 — and marks the 286 below replacement in red
rather than hiding them.** It used to default to the rosterable tier, which was right for
draft night and wrong the rest of the time in two ways: a hidden row is indistinguishable
from a player who is not in the projections at all, and the `#` column then skipped
numbers, because rank is over the whole pool while replacement is **per position**. Those
missing ranks track whichever positions run DEEP at the searched rank, and at 20 × 7 the
bars run SG −0.542, PF −0.773, SF −0.825, C −0.975, PG −1.118. A lower bar is easier to
clear, so point guard and centre clear freely while the 46th-best shooting guard is a
genuinely better player than the 46th-best point guard. Of the top 200 by baseline value the
58 that do not clear have their bar set mostly by **SF** (27 of 58) and **PG** (15). The
`VOR > 0` chip still filters to the 142 that clear replacement, one click away.

A red row is still draftable. It means a freely available player at that position is worth
as much, so he prices at the $1 floor and no walk-away curve is run for him — which is why
those rows are blank in the walk-away column for a completely different reason than a
collapsed curve.

**Every column sorts.** Click a header for descending, again for ascending, a third time
back to board order. Blank walk-aways sort **last in both directions** — a blank is "no
signal", not `$0`, and letting those rows collect at the bottom of an ascending sort as if
they were dollar players is the exact misreading the blank exists to prevent. Each row
also carries its player's **NBA team** beside the name, which is how a room actually refers
to people mid-auction.

**Every row is draftable.** No position rule refuses a purchase. There used to be one:
`position_maximums = {"C": 3}` made a fourth centre-eligible player a refusal, and the
board greyed the row out and marked it `C FULL`. That cap was **this project's own
GUESS-tier guard against hoarding bigs, never a league rule** — the league requires one
eligible body at each main position and nothing more — and it was strictly *stricter* than
legality: a roster of C, C, PF/C, PF/C, PG, SG, SF matches all five minimums, the league
would happily field it, and the cap refused it. It was retired when the draft concluded and
the tool became a season-long H2H model. Position *minimums* are unchanged and were always
advice: a roster with no centre yet is mid-draft, not illegal, so the gaps show up as a
`needs PG, SF` light and never as a refusal.

The **Spread** column is how much the punt builds disagree about a player, with a mark
beside it saying which kind of zero a zero is: `=` already in your projected roster, `·`
does not improve your lineup at any price, `!` the builds disagree and their mean cancelled.
Only `!` is coloured, because it is the only one where the displayed value misleads. Spread
is a caveat on the number and is deliberately never priced into it.

## Rosters — the room's bookkeeping

A tab showing **all sixteen rosters at once**, live, and every pick on them editable. The
draft screen deliberately shows one roster — yours — because mid-auction you cannot afford
to go looking; this is the other job, for the moment somebody misheard a price or a lot got
recorded against the wrong team.

- **Click a team name to rename it.** Renaming moves that team's picks with it, in one
  operation. That matters more than it sounds: the draft log keys rosters by *name*, so
  renaming a team in settings alone orphans every purchase it owns and the next state
  derivation refuses the whole draft. Names were still the right choice for the log — one
  you can read and correct by hand is worth more than one full of surrogate keys — so the
  cost is paid in the one place that changes a name.
- **Click a price to correct it**, on any team's pick.
- **Move a pick to the team that actually won it** with the dropdown beside it.
- **Delete any pick**, or undo the last one.
- **Park an injured player on IR**, two slots per team, with the `IR` button on his row.
  He moves into the card's **injured reserve** block, struck through, and an `activate`
  button brings him back. Empty slots are always drawn, so "how many have I got left" is
  something you can see rather than count.

**An IR'd player contributes to nothing.** He is still owned — nobody else can buy him —
and still paid for, but he holds no active roster spot and appears in no lineup, no
category total, no matchup probability and no trade analysis. The spot he vacates is
**open**, and the season model fills it from the undrafted pool exactly as it fills any
other vacancy, which is what actually happens in-season: you IR somebody and stream a
replacement. So the League board stops reading all-real the moment anyone is hurt, and its
per-row real/imputed split says by how much.

Two pieces of arithmetic are worth stating because they look like one number and are two.
The money for an injured man is **already spent**, so the slot he leaves carries no new
commitment — otherwise an IR move would fail with *"has spent $200 and still needs 1 player
at the $1 minimum"* on every team that used its budget properly, which at the live 20 × 7
is 18 of 20 teams. And IR slots sit **outside** `roster_spots`, so seven active plus two on
IR is legal at seven spots.

Mechanically it is not a new operation at all: IR is an `edit` carrying `ir`, posted to the
same endpoint as a price correction, so it inherits edit-any's full replay-and-recheck, the
undo stack, the audit trail and export/import without a line of new machinery. The
two-slot cap is enforced in `check_state` like every other roster rule.

Nothing here re-implements a rule. Every edit replays the whole log and re-checks the
resulting state, so a correction that would put a team over budget or past its roster spots
comes back refused with the backend's own sentence — moving a player onto a full team says
"Team 2 has 8 active players, more than the 7 roster spots available", and that is what
lands on screen. A third player into two IR slots is refused the same way.

## The draft handoff

**Export to season** (draft helper header) builds one JSON file:

- the league's **settings** — team count and names, roster shape, budget, categories,
  your seat;
- every **purchase in draft order** — player (with his name, for a human reading the
  file), team, price, IR flag;
- the **board as it stood at pick 0**, frozen. The season helper's Rosters tab's
  "board $" is built from it. Only the draft helper can build it honestly:
  it is the auction's own board, from the projections it auctioned on.

It works at any fill and says how full the draft is first — a real auction can end with a
team a man short, and the season fills that slot from the wire. Corrections made
mid-auction are not in it: the season starts from the auction's **result**, and the
draft helper keeps the history.

**Import draft** (season helper header, or the "Start this league" card on an empty
league) is two steps. Choosing the file runs a **dry run** that validates the whole bundle
— every budget, roster-spot, IR and ownership rule — against the bundle's *own* league
and shows what would happen. Only the second click writes. Importing **replaces** this
league's settings and rosters, so:

- it is refused over a league with rosters unless you confirm the replacement (the
  button says how many entries it replaces);
- the replaced settings, log and frozen board are copied to
  `backend/data/season/backups/pre-import-<timestamp>/` first;
- an ESPN link whose team names the new league does not have is flagged, and players the
  season app's projections do not cover are named rather than shown as ids.

The file carries the frozen board, which is the paid projections in another format, so
`draft-handoff-*.json` is gitignored. Keep it out of the repo directory anyway.

**There is no "Conclude draft" button any more.** `LeagueSettings.draft_locked` used to be
a latch flipped in the one shared app. With two apps it is a fact about which app is
running, pinned at startup: the draft helper is always mid-auction (purchases cost at
least the minimum bid), the season helper always post-draft ($0 signings, trades,
exclusive waiver stand-ins). The settings endpoint refuses to change it in either.

## Waiver wire — every free agent, priced in win probability

A tab listing every undrafted player, scored as **what he would add to your team
specifically**. The draft board answers "what should I pay"; once the auction is over
there is no price, so this page drops the dollar columns entirely and reports the only
currency left.

- **Win %** — the change in the fraction of weeks you win, averaged over the other teams.
  The headline number.
- **Obj** — the same change under top-team weighting. This is the quantity the engine
  actually maximises, so trust it when the two disagree; they disagree exactly when a
  player helps you farm the weak teams.
- **One column per category** — the change in your chance of taking that category off an
  average opponent. This is the real "fit": a single number cannot say *why* a pickup
  helps, and "who patches my blocks without wrecking my assists" is the actual decision.

**The counterfactual is a player, not an empty slot**, and it is why these numbers are
small rather than flattering. Your roster is projected full, so a pickup means he joins
and your weakest man drops out — his value is what he adds *over the player he displaces*.
If an IR move has opened a slot, the comparison is against the best free agent that slot
would otherwise have got, which is the genuinely decision-relevant number. Measuring
against nothing would make every pickup look like a windfall; that is landmine 2 from
`imputation.py` wearing a different hat.

**Most of the wire is hidden by default, and the footer says how much.** At the live
20 × 7, 262 of 290 free agents score *exactly* zero: they cannot displace the weakest man
in a seven-man lineup, and a player who does not crack the lineup adds nothing to a weekly
total. That is a real answer rather than a missing one, but it is also 262 rows of `0.0`
between you and the eight that matter, so they fold away with a count and a "show them".

Two kinds of zero are marked rather than left to be guessed at. **`assumed`** means the
projection already expects you to sign him — he is the stand-in filling your open slot, so
signing him changes nothing about the projected lineup. **`bench`** means he would not
crack your lineup at all. They render identically as zero and mean opposite things.

## After the draft

Two tabs that are no use during the auction and the point of the tool afterwards.

**League board.** Every team against every other team: `P(win the week)` for all 240
ordered pairs, plus each team's per-category win probabilities against the field. Two
summary columns, and they answer different questions — **vs field** is the plain mean over
the other fifteen ("who is best"), **top-weighted** is the same numbers weighted toward
the strong teams, which is the objective the pricing engine actually maximises. A blank
cell is a team against itself; it computes to 50% by construction and means nothing.

Until the draft finishes, most of the grid is imputation — every roster is filled to nine
with budget-appropriate stand-ins — so the panel states how many spots are stand-ins
rather than presenting a forecast as a standing.

**Trade analyzer.** Tick players on two rosters and it re-scores the whole league, not
just the two teams. Nothing is recorded. Uneven trades are answered rather than refused:
the short side is filled from the undrafted pool, which post-draft means a minimum-bid
player — the waiver wire, which may be generous, and the panel says so.

Two columns behave differently and the panel says which is which. **Δ vs field sums to
zero** across the league — a matchup that got easier for someone got harder for someone
else — which is why teams outside the trade move at all. **Δ top-weighted does not sum to
zero, and that is not a bug**: it re-weights each team's opponents by how strong they are,
so a trade that concentrates talent re-points everyone's weighting at a different
opponent. A bystander whose own matchups barely moved can lose several points because the
best team in the league changed identity underneath them. That is the objective doing its
job; the measurement behind it is in [`docs/PLAN.md`](PLAN.md).

**Matchup sim.** Pick two teams and a week; every player's row is that week's seven
days, with the days his NBA team plays switched on (from the cached 2026-27 schedule —
`fetch_schedule.py`, which the season helper reruns every morning, because the NBA moves
games and fills its Cup slots in-season). Switch a day off to sit him. Then simulate 1, 10, 100, 1,000 or
10,000 weeks: the page reports each side's win / tie / loss share overall and per
category, the spread of final scores, and up to 20 sampled weeks as full box scores,
per game. Every sampled line is a real one — makes within attempts, threes within makes,
points exactly 2·FGM + 3PM + FTM — and a player's stats move together through the fitted
covariance (`backend/fbb/sim/week.py`). The **closed form** column is the board's own maths
on the same week; with ties split, the simulation should match it to within Monte Carlo
error, and `tests/test_simulator.py` pins that. A tied category is a tie and the week goes
to whoever wins more categories, as on ESPN. Writes nothing.

**With an ESPN league linked, the sim plays the real schedule.** The week picker becomes
ESPN's matchup periods, each with its 10 real pairings above the lineups. Yours loads
first, and any pairing loads with one click. **Simulate every matchup** runs the whole
week's slate at 1,000 runs each. **A matchup in progress starts from its real score:**
finished days show each player's actual box score instead of a toggle, the "so far" table
gives the category score as it stands, and only the days left are simulated. Finished
means before today once it is past **8 AM** local time. Each finished day is fetched from
ESPN once and cached in `backend/data/season/espn_matchups.json` (gitignored), so the page makes
at most one new ESPN request per morning. Stats count for whoever was in a team's active
lineup that day, including players since traded or dropped, which is how ESPN scores it.
**Days left count for the roster in effect that day, too.** A player in an accepted trade
ESPN has not processed, or in a move made after today's lock, has a row on both teams,
each playable only on its own days (⇄ marks the others), and a note under the lineup
says when he switches.

ESPN does not publish which days a matchup covers. The calendar is Monday–Sunday weeks,
with the first running from opening night to its Sunday. In 2026-27 that leaves one week
too many, so the two weeks around the All-Star break (Feb 15–28) form one matchup. That
period is marked **inferred** until ESPN credits it a day of its second week, and the
calendar switches to whichever merge agrees with the days ESPN has credited so far.

## ESPN sync — trades, pickups, drops and IR moves, mirrored

A panel at the top of the season helper's **Rosters** tab links this tool to a real ESPN league, and from
then on the rosters here follow ESPN's: a trade, a waiver claim, a free-agent add, a drop
or an IR move made on ESPN shows up here without being retyped. It works for any ESPN
fantasy basketball league in any season. The league id, the season and the team links are
data, so next year's league, or a different one, means entering a new id.

**Linking a league.** Enter the league id (the number after `leagueId=` in the league's
URL) and, for a private league, your `espn_s2` and `SWID` cookies. To get them: in a
logged-in browser, open the developer tools → Application → Cookies → espn.com. They are
stored in `backend/data/season/espn_credentials.json`, which is gitignored; `ESPN_S2` /
`ESPN_SWID` environment variables override the file. The season defaults to the current
one. **ESPN numbers a season by the year it ends, so 2026-27 is `2027`.** Then link each
ESPN team to a team here, once. Exact and truncated names are pre-filled as suggestions.
Links key on ESPN's team id, so a leaguemate renaming their team on ESPN changes nothing.

**A different league, from scratch.** On an empty league, **Set this league up from ESPN**
takes the team count, names, roster spots, IR slots, starters, auction budget and (for a
category league whose stats this model supports) the categories from ESPN. It links every
team, and the next sync imports the rosters. Draftees still on the team that bought them
come in at their real auction price; everyone else comes in at $0.

**How it runs.** Opening the app syncs at once, then every five minutes while it is open.
**Sync now** forces one. A sync **diffs ESPN's current rosters against the log** rather
than reading the transaction feed. That makes it idempotent, so running it twice changes
nothing the second time. It also self-heals: miss a week and the next sync catches up.
What it writes are ordinary log events, the same ones the manual buttons write:

| On ESPN | Here |
|---|---|
| Trade leg, or an add paired with a drop | one `edit` of that roster slot's player; the slot keeps its auction price |
| Unpaired drop | `delete` |
| Unpaired add (e.g. into a slot an IR move opened) | `record` at $0 |
| IR move | `edit` of `ir` |

With **apply automatically** on (the default), a sync with nothing that needs you is written
straight away. Off, it waits for an **Apply** button. **A sync with any problem never
applies, and it applies all-or-nothing**, because a half-applied trade is a corrupt
league. The problems that block a sync:

- **An ESPN name that might be a projected player** but is not an exact match: same
  surname, and either no NBA id or a projected namesake whose id is synthetic. You choose
  once, either "same as …" or "a different player", and the answer is remembered. The
  matcher never guesses, because a wrong guess grafts one player's projection onto
  another's slot and looks like an ordinary number.
- **An unlinked team**, or ESPN rosters this league's settings cannot hold.
- **Auction mode.** The sync exists only in the season helper, which is always
  post-draft, so the auction itself can never depend on ESPN.

**An accepted trade moves nobody until ESPN processes it.** ESPN holds an accepted trade
for a 24-hour review, and until then the players' games count for their old teams. So the
rosters here follow ESPN, and a trade recorded early is reverted until it goes through.
The panel lists each held trade with when it processes, and the Matchup sim switches its
players over from that day (the same day if it processes before 7 PM ET, else the next; a
guess about ESPN's lock, see `client.TRANSACTION_CUTOFF_HOUR`). A veto just drops the
line. Unaccepted offers are ignored. A pending **waiver claim** is private to its team, so
one recorded here early is also undone until ESPN processes it.

**A rostered player with no projection** (a midseason signing Hashtag does not cover) is
added under his NBA id and tagged **no projection** on the Rosters tab. His slot is
modelled as a waiver-wire stand-in until a projections refresh includes him, and then the
next sync picks him up on its own.

**ESPN being down or a cookie expiring costs the sync and nothing else.** Nothing on the
read path calls ESPN; the panel shows the error and every other tab works as before. With
the sync on, **ESPN is the source of truth for rosters**. A pickup signed here but not yet
on ESPN is undone by the next sync, so make the move on ESPN and let it arrive. The
Waivers tab's analysis is unaffected. Before the first sync ever writes, the log is copied
to `backend/data/draft_log.pre-espn-sync.jsonl`. Design and decisions:
[`docs/espn-integration.md`](espn-integration.md).

## The self-play harness

Phase 8. **This exists so that nothing else gets tuned without it** — every constant in
`constants.py` marked GUESS stays where it is until there is a paired-seed measurement
with a confidence interval to judge a change by.

```bash
.venv/bin/python backend/scripts/fetch_game_logs.py      # once, ~1s, one request
.venv/bin/python backend/scripts/run_harness.py --n 200 --jobs 8 --log out/ --progress out/
.venv/bin/python backend/scripts/watch_harness.py out/   # in another terminal
```

A paired trial costs about four minutes of one core after Phase 12's S1, so N=200 is
thirteen hours serially. `--jobs` spreads the seeds over worker processes and **changes no
number** — every RNG stream is keyed on the seed, so a trial is a pure function of it, and
the trials are sorted back into seed order before anything reads them (verified: `--jobs 2`
reproduces the serial run's four headline figures exactly).

`--progress DIR` rewrites a small heartbeat file after every finished trial and
`watch_harness.py DIR` renders it — a bar, the measured seconds per trial, the clock time
it expects to finish at, and the delta **with its interval so far**, because at trial 60 of
200 the question is never only how far in it is. `--once` prints a single snapshot,
`--expect N` accounts for runs that are queued but have not started. A run whose heartbeat
goes quiet is flagged `STALLED?` rather than silently predicting a future it no longer has.

It runs N **paired** trials. The same seed drives one draft with the engine in your seat
and one with a price-taking bot there, and the *difference* is the measurement — seed-to-
seed variation in a draft dwarfs the effect being measured, so pairing is what makes the
number readable at all. Fifteen bots buy at live market price with noise, a stars-early
premium, a position-need premium and an occasional mild punt lean; the winner pays
second-highest + $1.

Two scorers, and the second one is the point:

| Scorer | What it does | What it is for |
|---|---|---|
| **parametric** | the engine's own weekly variance model | cheap, exact — and grading its own homework |
| **resample** | real player-weeks from real game logs, counting category wins directly | breaks the circularity: a miscalibration shared by optimiser and evaluator is otherwise invisible |

The resample scorer needs the game-log cache, which is **gitignored** (public NBA data,
derived, one command to rebuild). Without it the harness runs parametric-only and says
so — a result from that alone is not a verdict.

`--no-schedule-term` runs the whole thing with S4's schedule-composition variance zeroed,
in the engine and in the parametric scorer, and `compare_harness.py` differences two runs
seed by seed — the A/B that measured the term as behaviourally live (the arms bought the
same nine players in 25 of 200 drafts) and operationally inert (+0.0012, CI [−0.0091,
+0.0115]). Only the resample scorer is comparable across those arms; zeroing the term
changes the parametric ruler itself.

`--policy` picks how the engine's board becomes a bid. `walk_away` is the uncapped WTP
crossing the app now puts on screen; `crossing` is retained as a historical alias so the
Phase 12 S2 falsification command stays reproducible; `additive` bids market plus a fit
premium. See `backend/fbb/sim/seats.py` for the semantics.

Every number comes back with a SEM and a 95% CI, and `--log DIR` writes a per-draft JSONL
carrying punt standings, nomination order, every purchase and every bid the engine made —
which is what a *mechanism* gets diagnosed from.

## Running it

Build the frontend once, then each app is one process on one port:

```bash
cd frontend && npm install && npm run build && cd ..
.venv/bin/python -m uvicorn backend.fbb.api.season_app:app --port 8000   # season helper
.venv/bin/python -m uvicorn backend.fbb.api.draft_app:app --port 8001    # draft helper
```

Or `./reload.sh` (both), `./reload.sh season`, `./reload.sh draft`: it rebuilds the
frontend and restarts the named servers in the background (logs in `out/season.log`,
`out/draft.log`). It restarts the backend too, because a new bundle against an old backend
silently misses any new payload field. A failed build leaves the running servers up.

The frontend is one Vite multi-page build: `frontend/draft/index.html` and
`frontend/season/index.html`, sharing `src/shared/`. Each backend mounts `frontend/dist`
and answers `/` with its own page — mounted last, so it can never shadow an `/api` route.

**Where state lives.** `backend/fbb/workspace.py` points each app at its own store,
`backend/data/draft/` or `backend/data/season/`; shared inputs (projections, overrides,
fitted tables, caches) stay in `backend/data/`. The first time an app starts without a
store, it builds one from the pre-split single-app files in `backend/data/`: the season
store is a **copy** of them (they were the live season), the draft store is the same
league shape with an empty log. The originals are left in place; delete them once you are
happy. Scripts that read "the league" (`check_calibration.py`,
`check_roster_vs_projections.py`, `freeze_predraft.py`) read the season store.

For frontend work, run Vite and let it proxy that app's API:

```bash
.venv/bin/python -m uvicorn backend.fbb.api.season_app:app --reload --port 8000
cd frontend && npm run dev:season        # http://localhost:5173/season/
.venv/bin/python -m uvicorn backend.fbb.api.draft_app:app --reload --port 8001
cd frontend && npm run dev:draft         # http://localhost:5174/draft/
```

**Live entry is keyboard-first**, because falling behind the room makes every number on
screen stale. Type 2+ characters of a name, arrow to the row, Enter stages the player and
moves the cursor to the price, type the price, Enter records it. `/` refocuses search from
anywhere, `⌘Z`/`Ctrl-Z` undoes. Clicking any board row stages that player. Typeahead is
accent-folded on both sides, so `sengun` finds *Alperen Sengün* and `jokić` finds the
pool's bare *Nikola Jokic*.

### The API

**Draft helper** (`api/draft_app.py`). One read endpoint returns everything the screen needs — board, teams, strategy standings,
category strengths, history and both exchange rates — because splitting it per panel
previously ran the punt ensemble twice and the pool pipeline three times per refresh.
Every mutation returns that same full snapshot, so a purchase is one round trip.

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/snapshot?team=&locked=` | Everything. `locked` is a comma-separated punt lock |
| `POST` | `/api/preview` | What-if a purchase, **without touching the log** |
| `GET` | `/api/handoff` | The draft as the bundle the season helper imports; writes nothing |

**Season helper** (`api/season_app.py`). `GET /api/league` is the rosters without the
board — no punt ensemble — and every roster write returns it. Each analysis tab has its
own endpoint:

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/league?team=` | Every roster, the league settings, the history |
| `POST` | `/api/handoff` | Import a draft bundle (`dry_run`, `replace`) |
| `GET` | `/api/matchups?team=` | League board: all-pairs matchup win probabilities |
| `GET` | `/api/waivers?team=&drop=` | Every free agent, scored for one roster |
| `POST` | `/api/trade`, `/api/pickup` | Score a trade or a pickup, **without touching the log** |
| `POST` | `/api/trade/execute` | Record a trade |
| `GET` | `/api/simulator?week=` | Matchup sim: every lineup and each player's games that week |
| `POST` | `/api/simulate`, `/api/simulate/week` | Play a week as box scores, **without touching the log** |
| `GET` | `/api/predraft` | The frozen pick-0 board the handoff brought |
| … | `/api/espn/*` | The ESPN link and sync |

**Both** (`api/common.py`), each against its own store: `POST /api/purchase` (an auction
purchase in the draft helper, a $0 signing in the season helper — the same rule reads the
app's mode), `/api/undo`, `/api/edit`, `/api/edits`, `/api/delete`, `/api/rename`,
`GET`/`POST /api/settings`, `/api/export` + `/api/import` (a backup of that app's own
log), `/api/health`.

A full re-derive after a purchase is ~290 ms; a repeat read is ~3 ms off a one-slot memo.
Rejections come back as 400s carrying the domain error's own sentence, which is better UI
copy than any code the API could invent.

## Tests

```bash
.venv/bin/python -m pytest backend/tests/ -q   # ~360 tests
cd frontend && npm test                        # 20 tests, node's built-in runner
```

The frontend tests cover accent folding against real pool spellings and the display
helpers behind the league board's colour — the two pieces of frontend logic that are
correctness problems rather than layout problems.

## Layout

The target shape, with what is actually built marked. Empty directories are placeholders
for phases that have not started — see [`docs/PLAN.md`](PLAN.md).

```
backend/fbb/
  constants.py      built    constants by provenance: fitted / structural / guess
  settings.py       built    runtime-mutable league config, read at call time
  workspace.py      built    which store this process uses: data/draft/ or data/season/
  handoff.py        built    the draft -> season bundle: build, validate, import
  projections/      built    source adapters, identity resolution, overrides, pool
  model/            built    variance, G-scores, win prob, Poisson-binomial objective,
                             imputation, marginal value, punt ensemble
  pricing/          built    replacement, VOR, both exchange rates, market price,
                             additive-lambda opponent bids, the WTP curve, highlighting
  league/           built    event-sourced draft log, roster derivation, matching
  api/              built    draft_app.py and season_app.py, two FastAPI apps;
                             common.py, the ledger routes both share; snapshot +
                             strengths (draft); league board, trades, waivers, sim,
                             ESPN (season). Display only, never imported by
                             pricing/ or model/
  sim/              built    price-taking bots, the auction loop, paired-seed harness,
                             parametric scorer + independent resample scorer,
                             week.py: sampled box-score weeks for the matchup sim
frontend/           built    Vite + React, two pages: src/draft/ (board, entry bar,
                             sidebar, export), src/season/ (waivers, league board,
                             trades, sim, pre-draft, ESPN, import), src/shared/
                             (rosters, settings, board table, fetch layer)
backend/scripts/    built    check_import.py, check_board.py, check_bids.py,
                             check_punt_menu.py, fetch_game_logs.py,
                             build_pf_rates.py, run_harness.py
```

## Notes

- The saved projections page is **gitignored** — it is paid content, don't redistribute it.
- Game logs for finished seasons and the NBA schedule are committed, so a fresh clone runs
  without a network call. The season in progress is ignored: the season helper refetches it.
- `backend/data/` is ignored by default, and `.gitignore` lists the public files by name. A
  new file there stays private until it is added to that list.
- `nba_players.json` is a snapshot of the NBA's player index (name, position, team). Only
  `build_free_projections.py` reads it. `FBB_STORES_DIR` moves both apps' stores, which is
  how `demo.sh` runs a second league beside a real one.
- `backend/data/pf_rates.json` **is** committed, and deliberately so. It is derived public
  data like the game logs, but unlike them the *draft* needs it, and a draft-day
  dependency on a gitignored cache plus a network call is exactly the failure this repo
  keeps designing away from. Regenerate it with `build_pf_rates.py`, do not hand-edit it;
  per-player corrections belong in `overrides.json`.
- ESPN cookies (`SWID` / `espn_s2`) must never be committed. `.env` and
  `backend/data/season/espn_credentials.json` are gitignored, as is the link itself (`espn.json`).
