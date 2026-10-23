# ESPN integration: auto-registering in-season transactions

**Status: BUILT, 2026-10-20.** Phases 1–4 are in `backend/fbb/espn/`, `api/espn.py` and
`EspnSync.jsx`. Phase 0 was measured against a real public ESPN league rather than this
one (no league id or cookies were on hand), and this league's no-op and trade syncs were
measured on a copy of its log with ESPN faked from its own rosters. The places where the
build departs from the plan below, and why, are in **Build notes** at the end. The plan
is kept as written, because its reasoning is still the reasoning.

Originally written 2026-09-29, against `54b36b0`. Every claim about current behaviour was read out of the code and is cited by
file and line; every claim about what a change would do is marked as a prediction until
Phase 0 measures it.

The goal: trades, waiver claims, free-agent adds, drops and IR moves made in the real ESPN
league show up in this tool without being retyped.

---

## 0. The rule this has to live under

`docs/PLAN.md` §564 records ESPN auto-ingest as *deliberately* unbuilt, because spec §9.5
calls it "an optional accelerator" and forbids it becoming a dependency. That rule was
written for draft night, when a failed network call at the wrong second costs a pick.

**The rule survives, and it is now cheap to honour.** The draft is concluded
(`draft_locked`, `54b36b0`) and the tool is a season model. There is no single night that
must not break. So: the sync is additive, it writes only ordinary log events, and when
ESPN is down, the cookie has expired, or a name will not resolve, the tool works exactly
as it does today and manual entry is untouched. Nothing in the read path may acquire an
ESPN dependency.

## 1. Why this is mostly free

`backend/fbb/league/events.py` is an append-only log and **it is the only source of truth
in the system** — rosters, budgets, the board and every valuation are derived by replay.
So "sync from ESPN" reduces to "append the right events", and it inherits undo, the audit
trail, crash recovery and export/import without a line of new machinery.

This is the same argument the IR commit (`d0be548`) made for making `ir` a *field* on an
edit rather than an event kind of its own. The correct instinct for everything below is:
**find the existing operation this transaction already is, rather than inventing one.**

## 2. Decision: reconcile rosters, do not parse the transaction feed

ESPN exposes both. `League.recent_activity()` reads the `kona_league_communication` topic
feed; `League.transactions()` reads `mTransactions2`; `league.teams[].roster` gives current
rosters outright.

**Diff the rosters.** Reasons, in order of weight:

1. **Idempotent and self-healing.** The diff is a function of current ESPN state against
   current replayed state. Run it twice, nothing happens the second time. Miss two days,
   it catches up. A feed reader that drops one message is permanently wrong and has no way
   to know it.
2. **No message-type archaeology.** The feed is numeric `msg_type` ids (178/179/180/239/
   181/244/188) and English strings. Roster membership is a set of player ids.
3. **It is the question we actually ask.** Nothing downstream cares *how* a player arrived
   — `derive` folds purchases. The feed's extra information (ordering, bid amounts) is
   information this league does not use: there is no FAAB.

Pull the feed only if a later phase wants transaction timestamps for the history panel.
That is a nice-to-have and is out of scope here.

## 3. Decision: the transaction vocabulary

This is the heart of the plan. The log's kinds are `record` / `edit` / `delete`, and
`delete` means *"this purchase never happened"* — a typo correction, not a roster
departure. In-season transactions have to be mapped onto that vocabulary deliberately.

| ESPN transaction | Log operation | New code needed |
|---|---|---|
| Trade (N players) | one `edit` per player, `team=` | none |
| Move to / from IR | one `edit`, `ir=` | none |
| Add **paired with** a drop | one `edit`, `person_id=` | none |
| Unpaired drop | `delete` | none, but see §3.3 |
| Unpaired add | `record` at **$0** | §3.2 |

### 3.1 A paired add/drop is one edit, and this is the good news

At 7 roster spots with no bench, almost every in-season move is a swap: the roster is full,
so ESPN makes you drop to add. That is **one `edit` changing `person_id`** — "this roster
slot now holds a different player, at the same price."

Traced through `Draft.edit` → `check_state` (`state.py:290`), a `person_id` swap:

- leaves `filled`, `ir_used`, `spent` and every price untouched, so all four checks pass
  unchanged;
- hits the duplicate-owner guard (`state.py:335`), which correctly refuses adding a player
  another team owns.

**Zero new code, and it preserves `spent`.** That is also the honest reading: your $200 is
sunk and the slot cost what it cost, which is precisely the argument `d0be548` made for IR
refunding nothing.

### 3.2 An unpaired add is $0, and `draft_locked` becomes the mode switch

An unpaired add is real and the waiver page already models it: you IR someone, that opens
an active slot, you sign a free agent into it.

**Today this is impossible, and not because of the sync.** Try it by hand:

- `validate_purchase` (`state.py:258`) checks the lock first and refuses any `record`;
- unlock it and a fully-spent team still fails — `budget_remaining` is 0, and IRing a
  player does not raise `unbought` (`d0be548`, deliberately), so `max_bid` is
  `0 - min_bid * max(0, 0-1)` = **0**, and a $1 signing is refused.

Per `d0be548` that is 18 of your 20 teams. This is an existing hole that the sync merely
walks into first.

**The fix: a free-agent pickup costs $0, and the $1 floor is an auction rule.** The league's
physical fact is that in-season acquisitions are free; `min_bid` is a rule *of the auction*,
and `state.py`'s own docstring says what it enforces are "physical facts of the real
league". Note `PurchaseBody.price` is already `Field(ge=0)` (`app.py:67`) — zero was always
representable at the boundary; only the two floors reject it.

`draft_locked` stops being just a brake and becomes the mode switch:

- **unlocked (auction):** price must be ≥ `min_bid`. A $0 record is a typo, refused.
- **locked (season):** price must be exactly 0. A priced record is an auction entry
  arriving after the auction, refused with the existing "marked concluded" sentence.

One rule replaces two. **The arithmetic already works** — a $0 add into an IR-opened slot on
a $200-spent team: `purchases` 7→8 so `unbought` = `max(0, 7-8)` = 0; `spent` stays 200;
`committed` = 200 + 0 ≤ 200 ✓; `filled` = 7 ≤ 7 ✓; `ir_used` = 1 ≤ 2 ✓; and in
`validate_purchase`, `is_full` is false (an IR move opened the slot) and `price 0 > max_bid
0` is false. It passes both gates with two one-line relaxations.

**The floors move differently, and getting this wrong sets a trap.**

- `validate_purchase` gates *new* entries and is where the mode rule goes.
- `check_state`'s per-purchase floor (`state.py:327`) must accept 0 **unconditionally**.
  Making it mode-dependent means unlocking the draft to fix one price instantly makes every
  $0 pickup illegal and every subsequent edit fail. A $0 purchase already on the books is
  legal history whatever the mode is.

### 3.3 An unpaired drop refunds money it should not, and the harm is in the imputation

A `delete` lowers `spent` and raises `unbought` and `unfilled`. The refund is fictional —
dropping a $30 player does not give you $30.

While locked the lie is mostly inert: it loosens `check_state`'s commitment check (never
tightens it) and `max_bid` gates only $0 adds, which do not care. But it is **not** inert
in one place. `_objective_impute_slots` (`imputation.py:668-678`) derives each open slot's
ceiling from `budget_remaining`, floored at `min_bid`. A phantom $30 refund makes the model
impute a *better* stand-in for that slot than reality allows, because in-season you cannot
spend $30 — you can only take the best free agent.

**Fix, and it is more correct than what exists: when `draft_locked`, every open slot's
ceiling is `min_bid`.** In-season there is no auction, so every vacancy is filled off the
wire. `d0be548` already reached this conclusion for IR-opened slots ("the ceiling now floors
at `min_bid`, which is the waiver wire") — this generalises it from the case that forced it
to the season it belongs to.

The remaining cost is cosmetic: `budget_remaining` and `max_bid` become meaningless
post-draft. Phase 4 relabels the column as auction cost and hides max-bid in season mode.
No model change.

## 4. Decision: identity, and the way this can lie to you

The repo keys on NBA `person_id`, resolved from a name against nba_api's static list. ESPN
returns its own `playerId` and its own spelling. Two distinct failures:

**4.1 `IdentityResolver.resolve` mints a synthetic id for anything it cannot match**
(`identity.py:112-115`). Feed it an unmatched ESPN name and you get a phantom player,
rostered, contributing nothing, looking like a normal roster entry. The `suggest_alias`
docstring immediately below warns about exactly this class of silent error ("Caleb Wilson"
scores 0.85 against "Jalen Wilson").

→ **The sync must never call `resolve`.** It matches against the *pool's existing ids only*
and reports an unmatched name as a blocking problem, with `suggest_alias` candidates
offered for a human to accept. Store accepted matches as an `espn_player_id → person_id`
map so each name is resolved once, by hand, permanently.

**4.2 A player who is not in the pool at all cannot be fixed by better matching.** The pool
is 428 players parsed from the Hashtag page; a midseason callup or 10-day signing is not in
it and has no projection. Today such a roster entry renders as `unknown (12345)` with no
positions (`snapshot.py:110`) and — the part that matters — `imputation.py:567-568` filters
it out with `if p.person_id in index_by_id`, so **his slot silently gets an imputed
stand-in instead**. Not a crash, not a blank; a plausible number computed from a player who
is not on the roster.

→ The diff must classify this as its own outcome — *off-pool acquisition* — name the player,
and say in one sentence that he will be modelled as a wire-quality stand-in until he
appears in a projections refresh. Surfaced, not guessed at. This is the same standard the
waiver page set for its two kinds of zero (`assumed` vs `bench`, `54b36b0`).

## 5. Decision: team mapping is stored, never inferred

The log keys rosters by team-name **string** — which is why `/api/rename` exists as its own
operation (`state.py:392`, and see its docstring: renaming in settings alone orphans every
purchase and blanks the screen). ESPN has stable integer team ids and mutable display
names.

→ Store `espn_team_id → team_name` explicitly. Never match on names: a leaguemate renaming
their team on ESPN must be a no-op here, and matching on names would instead make it look
like a twentieth team appeared and a nineteenth vanished.

Where it lives: a new settings field `espn: {league_id, season, team_map: {...}}`.
Settings' strict unknown-field check means an old `settings.json` without it must still
load — it is a new optional field, so that is free — and `RETIRED_FIELDS` (`d0be548`) is
the precedent for removing it later without bricking the config. Credentials do **not** go
here; `settings.json` is personal state but not secret. `SWID`/`espn_s2` go in `.env`,
already gitignored.

## 6. Decision: review, then apply. Never auto-write.

The log is the single source of truth for every valuation in the system. An unattended bad
parse writing to it is the one failure that produces confident wrong numbers with nothing on
screen to say so — which is the exact failure mode `54b36b0` spent a commit fixing in a
much more visible place.

So the sync is two endpoints. `GET /api/espn/diff` fetches, diffs, and returns a
**proposal**: these edits, these adds, these drops, and these blocking problems. Nothing is
written. `POST /api/espn/apply` takes a proposal and commits it as ordinary log events.

A blocking problem (unresolved name, unmapped team, a trade that would make a roster
illegal) makes the whole proposal unappliable rather than partially applying it. Partial
application of a multi-leg trade is a corrupt league state with no single event to undo.

---

## Phases

### Phase 0 — measure the real league, write nothing ✅ (see Build notes)

Before any design is committed to code, a throwaway script in the scratchpad answers what
the league actually returns.

- [ ] Cookies into `.env`; confirm `SWID`/`espn_s2` authenticate a private-league read
- [ ] Confirm the host/path and season number for 2026-27. Expected
      `lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/2027/segments/0/leagues/{id}`
      with `?view=mRoster&view=mTeam` — **ESPN's NBA season number is the ending year, so
      2026-27 is `2027`. Verify rather than assume; a wrong season returns a valid-looking
      empty league.**
- [ ] Dump all 20 rosters. Count how many of the 140 ESPN `playerId`s resolve to a pool
      `person_id` by normalised name, and **list every one that does not.** This number
      decides whether Phase 2 is an afternoon or a week.
- [ ] Record how ESPN represents an IR slot (`lineupSlotId`) and confirm it is distinguishable
      from an active slot in `mRoster`
- [ ] Check one known past trade against `recent_activity()` to see whether the feed is worth
      anything later

**Output: a findings section appended to this document.** No code in `backend/`.

*Do not skip the listing step.* "Most of them matched" is not an answer — §4.1 is about the
ones that do not, and the count of unmatched names is the single biggest unknown in this
plan.

### Phase 1 — the read-only client ✅

- [ ] `backend/fbb/espn/client.py` — league id, season and team map from settings;
      credentials from `.env`; two GETs; returns `{espn_team_id: [ (espn_player_id, name,
      on_ir) ]}`. Read-only by construction: no POST, no write path to ESPN, ever.
- [ ] **Hand-rolled, not `espn-api`.** We need one view of one endpoint. The package pulls
      `requests` and carries football/hockey/baseball to give us a roster list we can get in
      ~40 lines. Its `basketball/league.py` is worth reading as the reference for the
      `x-fantasy-filter` header shape; that is what it is for. requirements.txt documents
      why each dependency exists and this one would not earn an entry.
- [ ] A cached fixture of one real response in `backend/tests/fixtures/`, scrubbed of team
      names and ids, so **every test below is offline.** Same contract as the game-log cache.
- [ ] Cookie expiry is an ordinary, named error: "ESPN rejected the cookie — refresh
      `espn_s2` from a logged-in browser." Not a 500.

### Phase 2 — identity and the diff ✅

- [ ] `espn/identity.py` — `espn_player_id → person_id`, persisted. Matches against pool ids
      only. **Never calls `IdentityResolver.resolve`** (§4.1), and there is a test that
      asserts no synthetic id can enter the map.
- [ ] `espn/diff.py` — ESPN rosters against `DraftState`, producing a typed proposal:
      `team_moves` (trade legs), `swaps` (paired add/drop), `adds`, `drops`, `ir_changes`,
      and `problems`.
- [ ] **Pairing is a heuristic and must be labelled one.** A team that both lost and gained
      exactly one player is a swap; anything else is separate adds and drops. A swap is
      strictly better when right (one event, `spent` preserved) and harmless when wrong
      (a delete plus a $0 add). The UI says which reading it chose.
- [ ] Tests: a trade both ways; a swap; an unpaired add into an IR-opened slot; an unpaired
      drop; an IR toggle; an unknown name blocking; an off-pool player classified as §4.2;
      a leaguemate renaming their ESPN team producing an **empty** diff; running the same
      diff twice producing an empty second one.

### Phase 3 — the mode switch and apply ✅

Backend changes to existing code, smallest first:

- [x] `validate_purchase` — `draft_locked` becomes the mode rule of §3.2. The existing
      `match="marked concluded"` refusal in `test_waivers.py` must keep passing
      **unchanged**: it records at $1 while locked, which the new rule still refuses.
      *Built ahead of the sync, for the Waivers tab's Sign button.*
- [x] `check_state` — the per-purchase floor accepts 0 unconditionally (§3.2, the trap).
      Pinned by `test_reopening_the_draft_does_not_outlaw_a_pickup_already_made`.
- [x] `_objective_impute_slots` — ceiling is `min_bid` when locked (§3.3). Built as
      `imputation.imputation_budget`, which zeroes the budget every season projection
      imputes against; forced by recorded uneven trades, whose extra body refunds the
      sender exactly as a drop does. Measured: 19 of the live league's free agents are
      priced above $1, so the phantom was real there.
- [ ] `POST /api/espn/apply` — applies a proposal through `Draft.record`/`edit`/`delete`, so
      every league rule is checked by the existing code. Trade legs apply in an order that
      keeps each intermediate state legal, or the whole proposal is refused.
- [ ] **Before the first apply, `GET /api/export`.** The apply path writes to the one file
      everything derives from. An export button already exists; the plan is to use it.

### Phase 4 — the frontend ✅ (money relabel not built)

- [ ] A sixth tab in `App.jsx`'s `TABS`, showing the pending diff with per-line accept and
      one Apply, plus the blocking problems and an alias-accept control
- [ ] Poll `/api/espn/diff` on an interval measured in minutes, not seconds. `/api/snapshot`
      is memoized on draft content (`snapshot.py:48`) so the re-render after an apply is
      already cheap; the ESPN fetch is the expensive half and is the one to rate-limit.
- [ ] **No WebSockets and no realtime layer.** `app.py`'s module docstring and `api.js`'s
      header both state the architecture — submit, re-derive, re-render. A poll is a second
      writer on the same path, not a new one.
- [ ] Season mode relabels money: "auction cost", no max-bid (§3.3)
- [ ] `fold.test.mjs`-style unit tests for the diff rendering

---

## Deliberately not in scope

- **Writing to ESPN.** Proposing a claim or accepting a trade from here. The client has no
  POST path at all, which is a design property rather than an unfinished feature.
- **Box scores, live scoring, matchup results.** The tool models the rest of the season from
  projections; actual weekly results are a different product.
- **FAAB.** This league has none. If it ever does, the bid amount is in the feed (§2) and $0
  in §3.2 becomes the bid.
- **Auto-apply.** §6, and it is the decision most likely to look like unnecessary caution
  until the first time a name resolves wrong.

## Open questions for the operator

1. **Is a paired add/drop really one slot changing hands, or two events?** §3.1 recommends
   one edit, preserving `spent`. The alternative — delete plus a $0 add — makes the roster's
   money drift downward over a season until a seventh-place team reads as having spent $90.
   *Recommendation: one edit.*
2. **Should an unpaired drop leave the money spent or refund it?** §3.3 takes the refund and
   fixes the one place it does harm. The alternative is a third roster state (paid, not
   owned, not contributing), which needs a new field, breaks the `owners` map — a dropped
   player must become buyable — and buys a number nothing enforces. *Recommendation: refund
   it, fix the imputation ceiling, relabel the column.*
3. **Does `draft_locked` get to be a mode switch?** §3.2 gives it a second meaning. It is
   the one change here that alters existing behaviour rather than adding to it.
   *Recommendation: yes — it already means "the auction is over", and "$0 only" is what that
   implies about prices.* **Decided: yes** — built for the Waivers tab's Sign button.

## Verification

The bar the last three commits set, and the one this should meet:

- Offline tests throughout, on a scrubbed fixture. No test touches the network,
  `backend/data/settings.json` or the real draft log (`conftest.py` redirects both).
- **Driven end to end against a COPY of the live 20x7 league**, never `backend/data/`, as
  `d0be548` and `54b36b0` both did.
- The two ways this can lie without looking wrong, each pinned by a test:
  1. An off-pool acquisition must be **reported**, not silently imputed (§4.2).
  2. Running the same diff twice must produce an empty second proposal. A sync that is not
     idempotent double-applies a trade, and a doubled trade leg looks like a plausible
     roster.
- One measured number: the same league's `vs_field` for an unchanged team, before and after
  a no-op sync, equal to 1e-12. A sync that changes nothing must change nothing.

---

## Build notes (2026-10-20)

### Phase 0 findings

Measured against public ESPN league `411647` (2019, 12-team auction), the only real
basketball league reachable without cookies:

- **Endpoint confirmed:** `lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/{year}/
  segments/0/leagues/{id}` with `view=mTeam,mRoster,mSettings,mDraftDetail`, one GET. The
  `leagueHistory` path 404s for this league; the seasons path serves past seasons too.
- **IR is `lineupSlotId == 13`**, bench is 12, and both are distinguishable in `mRoster`.
  Roster shape is `settings.rosterSettings.lineupSlotCounts`. The auction budget is
  `draftSettings.auctionBudget`, and winning bids are `draftDetail.picks[].bidAmount`.
- **Team names arrive padded and double-spaced** (`'Flight  9 '`), so they are
  whitespace-collapsed on parse.
- **`isBenchUnlimited` makes the slot count a floor, not a cap.** One team held 17 non-IR
  players against 16 slots, and the first import was correctly refused as illegal.
  Setting a league up from ESPN now sizes the roster to the largest real roster.
- **The transaction feed is worse than the plan assumed.** espn-api's own code notes that
  `mTransactions2` omits the player lists on other teams' trades. Reconciling rosters
  (section 2) was the right call, by more than section 2 argued.
- **Name matching, 2019 rosters against the 2026-27 projections:** 208 rostered players.
  Surname-collision blocking alone (section 4.1 taken literally) blocked **29**. With the
  NBA-id narrowing below it blocks **4**, all of them 2026 rookies on synthetic ids, which
  is exactly the case that should still ask. The rest split into exact or NBA-id matches
  and 113 off-pool players (retired since 2019). Answering the 4 imported all 12 rosters,
  with draftees at their real bids, and a second sync was a no-op.

**On this league** (a copy of the live 20×7 log, ESPN faked from its own rosters with every
team name changed): the no-op sync was `clean`, **max |Δ vs_field| = 0.0** over all 20
teams, and the log was unchanged. That meets the bar in Verification. A trade plus a waiver
swap then applied, left every team's `spent` unchanged, and the second sync was clean.

### Where the build departs from the plan, and why

1. **Auto-apply, not review-only (section 6).** The operator asked for transactions to
   appear automatically. Section 6's risk was an unattended bad parse writing confident
   wrong numbers. That risk is now handled where it arises rather than by a human gate on
   every sync. Every name that is not an exact or NBA-id match and could be a projected
   player blocks the whole sync until answered; so does an unlinked team, an illegal
   result, or an open draft. Apply is all-or-nothing, through `check_state`. A clean sync
   applies. **apply automatically** can be turned off, which restores review-then-apply
   exactly.
2. **Config in its own file, not a `LeagueSettings` field (section 5).** Every settings
   edit bumps `settings_version`, which keys the static board, the replacement levels
   and the snapshot memo, so recording a sync result would have rebuilt the board.
   `backend/data/espn.json` holds the league, links, decisions and history. Cookies are in
   `espn_credentials.json`, both gitignored.
3. **A real NBA id narrows ambiguity (section 4.1).** If ESPN's spelling resolves through
   nba_api to a real person id that is not in the projections, every same-surname
   projected player who also has a real id is provably someone else. Only namesakes on
   synthetic ids remain a doubt. This took 29 blocks to 4 (above) without letting an
   unresolvable spelling ("Moe Wagner") through.
4. **A `record` can carry `ir`.** An unpaired arrival on IR has no slot to inherit the
   flag from, and without it an injured import landed active and overfilled the roster.
   Records without `ir` replay as active, as before.
5. **Draftees missing from the log come in at their bid**, not $0, when ESPN still has them
   on the team that drafted them (`acquisitionType == "DRAFT"`). This is what makes
   importing a league this tool never drafted keep its money straight.
6. **No undo button for a sync.** While the sync is on, undoing one only lasts until the
   next poll, which re-applies it, because ESPN still says so. The fix for a wrong sync
   is to correct its cause (a player decision, a link), and the next sync heals the
   rosters. The log is append-only and copied aside before the first sync writes.

### First real sync (2026-10-21): accepted trades were reverted

The first sync against the live league (ZBT Fantasy, `641307327`, public, so no cookies)
reverted a trade the operator had already recorded. kim clan ↔ sanjuice was ACCEPTED by
both teams, but ESPN holds an accepted trade for a review window before moving anyone, and
its rosters showed the pre-trade teams. Mirroring "the rosters ESPN shows" was the wrong
target. The right one is the rosters ESPN is about to have.

- **ESPN publishes it.** `view=mPendingTransactions` returns `pendingTransactions[]`,
  and an accepted trade is `type: TRADE_ACCEPT, status: PENDING` with `processDate`,
  `teamActions` and `items[]` (`playerId`, `fromTeamId`, `toTeamId`, `type` TRADE or
  DROP). It is readable without cookies, and it combines with the other four views in
  one request.
- **Unaccepted offers are not in it**, though their players carry `pendingTransactionIds`
  on their roster entries (Miles Bridges had three). So `pendingTransactionIds` cannot be
  used to mean "accepted".
- **`mTransactions2` cannot answer this either:** without cookies, every trade in it has
  its `items` stripped.

Fix: the sync mirrors `EspnLeague.with_pending_trades()`. An accepted trade counts as done,
the panel says so with its due date, and a veto (the league vetoed several this month)
reverses it on the next sync. Repaired on the live log by re-syncing, plus one same-team
slot swap so Queen and Wallace kept their own auction prices.

The second reverted trade (ming ↔ shaurya: Coby White and Yaxel Lendeborg for Naz Reid)
was a different gap. ESPN had PROCESSED it at 12:32 am, minutes after the first sync read
the league, and still the default roster view showed the old teams. **ESPN applies a
processed transaction from the next scoring day.** `scoringPeriodId` was 1 and
`status.transactionScoringPeriod` was 2, and only `?scoringPeriodId=2` showed the trade;
it had also left `pendingTransactions`. So for most of a day it was in neither place the
sync looked. Fix: `fetch_league` reads the status and, when the transaction period is
ahead of today's, fetches the rosters at that period. That view also carries lineup moves
already made for tomorrow; it showed Kon Knueppel to IR.

Left as ESPN has it: before the first sync, ming had Cameron Johnson recorded here, and
he is on no ESPN roster. That is consistent with a pending waiver claim. A pending WAIVER claim is private to its team and invisible
without that team's cookies; if one is recorded here early, the sync will revert it until
ESPN processes it.

### Reversed (2026-10-23): an accepted trade is not done until ESPN processes it

The fix above counted an accepted trade as done. That is what a roster tool wants, but not
what ESPN scores: nobody moves until the 24-hour review ends, and until then a player's
games count for the team he is leaving. With sanjuice ↔ shreyigma mirrored early, the
Matchup sim counted Giannis Antetokounmpo's Friday game for shreyigma, though he plays for
sanjuice until the trade processes on Saturday. The operator asked for players to move
only when the trade goes through.

- **The sync mirrors the rosters ESPN shows** (`with_pending_trades` is gone). A trade
  recorded here early is reverted until it processes, the opposite of the first fix.
- **Each sync rebuilds `EspnConfig.moves`** (`sync.dated_moves`): who switches team or
  IR status, from which day, as before and after sides. Two sources: pending trades, dated
  by `PendingTrade.effective_day`, and the difference between today's rosters and the
  transaction period's, for moves made after today's lock that count from tomorrow.
- **The sim places each move per day** (`simulator.week_lineups`): each remaining day's
  lineups come from the log with every move on its side for that day.
- **When ESPN's day flips is a guess.** `transactionScoringPeriod` was today's period at
  2:25 PM ET on 2026-10-23 and on the morning of 2026-10-22, and tomorrow's at 12:45 AM on
  2026-10-21, after the night's games. So a trade processing before 7 PM ET is predicted
  to count that day, later ones the next (`TRANSACTION_CUTOFF_HOUR`). Once ESPN processes
  it, its own transaction period decides, and the guess no longer matters.

### The Matchup sim on ESPN's schedule (2026-10-21)

- **Pairings:** `view=mMatchupScore&view=mStatus&view=mSettings` (89 KB) carries
  `schedule[]` (`matchupPeriodId`, `home.teamId`, `away.teamId`), `finalScoringPeriod`,
  `latestScoringPeriod`, and `pointsByScoringPeriod`, the days ESPN has credited to each
  matchup. `kona_league_schedule` carries the same pairings at 3.5 MB.
- **Days are exact, matchup ranges are not.** Scoring period k is opening night plus k-1
  days; this was checked against every game date for all 174 scoring periods in `proTeamSchedules_wl`.
  `matchupPeriods` maps each period to a "week" id and nothing more, and no endpoint
  tried (`leaguedefaults`, `kona_game_state`, the season root, `mNav`, `mSchedule`)
  gives the days. `espn/matchups.calendar` infers them and checks the inference against
  `pointsByScoringPeriod`; see its docstring.
- **Finished-day box scores:** `view=mRoster&scoringPeriodId=k` gives each roster entry
  that day's `lineupSlotId` and a `stats[]` split with `statSourceId 0` (actual),
  `statSplitTypeId 5` (one game) and every component stat, FGM/FGA included, so
  percentages combine exactly. The matchup's own `cumulativeScore.scoreByStat` still
  read 0 after opening night, so it is not used.

### Not built

- Money relabelling for season mode (Phase 4, "auction cost, no max-bid"). It is
  cosmetic, independent of the sync, and touches every tab's header.
- Transaction timestamps in the history. History records when *this tool* saw a change,
  not when ESPN processed it.
