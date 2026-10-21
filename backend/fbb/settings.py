"""Runtime-mutable league configuration.

THE RULE, and it is architectural rather than stylistic: settings are read at CALL
time, never captured at import time. A module that does `TEAMS = get_settings().teams`
at import bakes in whatever the config happened to be when Python first imported it,
and then silently ignores every later edit from the League Settings tab. That bug
surfaces mid-draft, which is the worst possible moment, and it is invisible until then.

Consumers therefore call `get_settings()` inside the function that needs a value.
`tests/test_settings.py` asserts that a live edit propagates without a restart.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def settings_path() -> Path:
    """Where settings persist. Resolved at CALL time, like everything else here.

    `FBB_SETTINGS_PATH` redirects it, which is what keeps the test suite from writing
    to the real league config. That is not hypothetical tidiness: an earlier run of
    these tests left `roster_spots: 13` in the live file, and nothing said so -- the
    in-memory reset restored defaults while the file on disk kept the test's value.

    Without the override it is the ACTIVE APP's store -- `backend/data/draft/` or
    `backend/data/season/` -- see `workspace.py`.
    """
    from . import workspace
    return workspace.path("settings.json", "FBB_SETTINGS_PATH")

MAIN_POSITIONS: tuple[str, ...] = ("PG", "SG", "SF", "PF", "C")

#: Every counting category this model CAN score. Not the same thing as the set the
#: league currently scores -- that is `LeagueSettings.categories`, and it is a setting.
#:
#: `pf` and `fgmi` are SUPPORTED BUT NOT CURRENTLY SCORED. The league added them on
#: 2026-09-18 and reverted to the original nine on 2026-09-22, and the machinery behind
#: both is deliberately kept rather than deleted: the PF rate table is a fitted, committed
#: artifact, `DISPERSION` carries a fitted phi for each, and a league that changed its
#: category set twice in five days is not one to hard-code nine into. Re-activating them
#: is a Settings-tab edit and nothing else -- `tests/test_settings.py` pins that.
#:
#: `fgmi` (field goals missed) is DERIVED, not sourced: it is `fga - fgm`, and
#: `PlayerProjection` exposes it as a property so the two can never disagree. No
#: projection source publishes it and none needs to.
#:
#: `pf` is sourced from neither -- no public projection system forecasts fouls (Hashtag,
#: ESPN and DARKO were all checked). It is modelled in `projections/pf.py` from a
#: shrunk per-minute rate times projected minutes, which measured at r = 0.859 against
#: next-season PF/game.
COUNTING_CATEGORIES: tuple[str, ...] = (
    "fg3m", "pts", "reb", "ast", "stl", "blk", "tov", "pf", "fgmi",
)

#: Categories whose team total is a RATIO, sum(makes)/sum(attempts). A player's effect
#: depends on attempt VOLUME, not their raw rate -- a 90% FT shooter at 2 FTA/game is
#: roughly neutral; the same shooter at 9 FTA/game is category-defining. The projection
#: schema deliberately stores no percentage field for exactly this reason.
PERCENTAGE_CATEGORIES: tuple[str, ...] = ("fg_pct", "ft_pct")

#: Makes/attempts backing each percentage category.
PERCENTAGE_COMPONENTS: Mapping[str, tuple[str, str]] = {
    "fg_pct": ("fgm", "fga"),
    "ft_pct": ("ftm", "fta"),
}

#: Categories where LOWER is better. Sign is flipped everywhere a difference is taken.
NEGATED_CATEGORIES: frozenset[str] = frozenset({"tov", "pf", "fgmi"})

#: Everything the model can score. The VALIDATION universe, never the default.
ALL_CATEGORIES: tuple[str, ...] = PERCENTAGE_CATEGORIES + COUNTING_CATEGORIES

#: What the league actually scores, and the default for a fresh config.
#:
#: NINE, as the league has scored since before this project existed. It ran eleven for
#: four days (2026-09-18 to 2026-09-22, PF and FGMI added as negatives) and reverted.
#:
#: That interval is worth keeping in mind rather than forgetting, because the two sets do
#: not merely differ in size -- they rank players differently. On the same pool, the
#: rank correlation across the top 60 between the nine- and eleven-category boards is
#: 0.205, and 94 of 163 rosterable players move more than twenty places. FGMI is ~99% a
#: re-weighting of PTS and FG% (phase 10, Finding 1), so adding it taxed high-usage
#: scorers and subsidised efficient low-volume bigs; removing it hands the board back to
#: the stars. Any number in docs/PLAN.md carries the category count it was measured at
#: for exactly this reason.
DEFAULT_CATEGORIES: tuple[str, ...] = (
    "fg_pct", "ft_pct", "fg3m", "pts", "reb", "ast", "stl", "blk", "tov",
)

#: Human labels for the UI, keyed by internal category name.
CATEGORY_LABELS: Mapping[str, str] = {
    "fg_pct": "FG%", "ft_pct": "FT%", "fg3m": "3PM", "pts": "PTS",
    "reb": "REB", "ast": "AST", "stl": "STL", "blk": "BLK", "tov": "TO",
    "pf": "PF", "fgmi": "FGMI",
}


#: Settings fields that USED to exist and must not brick a config file still carrying
#: them. `from_dict` drops these instead of raising, and `to_dict` never writes them back,
#: so the next save cleans the file up on its own.
#:
#: This is a deliberate hole in the "reject unknown fields" rule and it earns its keep
#: exactly once per retirement: `position_maximums` sat in the live
#: `backend/data/settings.json` when it was removed, and without this the loader would
#: have rejected the whole file, printed one WARNING, and silently booted a 16-team
#: default league over a real 20-team one. The strict check is there to catch TYPOS; a
#: field this codebase itself wrote is not a typo.
RETIRED_FIELDS: frozenset[str] = frozenset({"position_maximums"})


def _default_team_names(n: int) -> tuple[str, ...]:
    return ("Me",) + tuple(f"Team {i}" for i in range(2, n + 1))


@dataclass(frozen=True)
class LeagueSettings:
    """One immutable snapshot of league configuration.

    Frozen so that a caller who grabs a snapshot cannot mutate shared state by
    accident; edits go through `update_settings`, which swaps in a new instance.
    """

    teams: int = 16
    budget: int = 200
    min_bid: int = 1

    #: ACTIVE roster spots per team. The league runs SEVEN, all of them active every day,
    #: with no bench and no reserves. IR slots sit OUTSIDE this count -- see `ir_slots`.
    roster_spots: int = 7

    #: Injured-reserve slots per team, outside `roster_spots`. The league gives each team
    #: TWO, and a body parked in one is owned, paid for, and contributes nothing.
    #:
    #: OUTSIDE the active count is the whole point, and it is what makes IR a roster move
    #: rather than a bookkeeping flag: a team holding seven players with one on IR has six
    #: active bodies and ONE OPEN ACTIVE SLOT, which the season model fills from the
    #: undrafted pool exactly as it fills any other vacancy. That is what actually happens
    #: -- you IR someone and stream a replacement -- and it is why the league board's
    #: real/imputed split per row matters again after the draft: post-draft it reads
    #: all-real until somebody gets hurt.
    ir_slots: int = 2

    #: Players that actually contribute to a weekly total.
    #:
    #: EVERY ROSTERED PLAYER DOES, and under the current rules that is exact rather than
    #: measured. There is no bench: seven slots open daily and seven players fill them, so
    #: there is no lineup decision to make and nothing is ever sat. A player contributes
    #: on every day their real team plays, which is what the games-per-week model in
    #: section 3 already says.
    #:
    #: THE HISTORY MATTERS BECAUSE IT NEARLY WENT THE OTHER WAY. Under the previous rules
    #: -- nine rostered against seven daily slots -- an early build read the cap as "the
    #: bottom two sit all week" and discarded 4.49% of roster VOR. Measured against the
    #: real 2026-27 NBA slate over 4,000 random rosters (`check_lineup.py`, phase 12 S3),
    #: the true cost was 0.92% of player-games and 0.20% of roster VOR, about 22x less,
    #: because you sit your weakest AVAILABLE player and never an average one. So
    #: `contributors = roster_spots` was already right at nine, and at seven-against-seven
    #: the daily cap it was approximating no longer exists at all.
    #:
    #: It stays CONFIGURABLE for the same reason as before: a league with more roster
    #: spots than daily slots would genuinely lose something to the cap. Re-run
    #: check_lineup.py rather than guessing a number.
    contributors: int = 7

    categories: tuple[str, ...] = DEFAULT_CATEGORIES

    #: Minimum rostered players eligible at each main position. This is a MINIMUM, not
    #: real demand -- reading it as demand puts replacement level wildly off, which is
    #: why pricing calibrates the replacement rank by search instead of assuming it.
    position_minimums: Mapping[str, int] = field(
        default_factory=lambda: {"PG": 1, "SG": 1, "SF": 1, "PF": 1, "C": 1}
    )

    team_names: tuple[str, ...] = field(default_factory=lambda: _default_team_names(16))

    #: Which team in `team_names` is the operator's own seat.
    my_team: str = "Me"

    #: The auction is over. A LATCH THE OPERATOR SETS, never something inferred.
    #:
    #: `DraftState.is_complete` looks like it should answer this and must not be used
    #: for it: it means "no open active slots", which goes FALSE again the moment anyone
    #: is put on IR. A draft does not un-conclude because somebody got hurt. It is also
    #: true mid-draft for a league whose last pick happens to have landed, and false for
    #: a real draft that ended with a team a man short.
    #:
    #: What it changes is small and deliberate: `validate_purchase` refuses new
    #: purchases, so the entry bar cannot record a phantom pick while you are doing
    #: season bookkeeping. It is a toggle rather than a one-way door because the reason
    #: to unlock it -- a lot recorded against the wrong team, a price misheard -- is
    #: exactly the reason the Rosters tab exists.
    draft_locked: bool = False

    # -- derived -----------------------------------------------------------------

    @property
    def total_roster_spots(self) -> int:
        """Players rostered league-wide. Sets where replacement level must land."""
        return self.teams * self.roster_spots

    @property
    def total_budget(self) -> int:
        return self.teams * self.budget

    @property
    def kappa(self) -> float:
        """Finite-team correction 2N/(2N-1), N = contributing players per team.

        Accounts for the player currently being valued contributing their own
        week-to-week variance. Rosenof notes this sits near 1.04 for typical leagues
        and "can be held constant or removed entirely"; it is a second-order term.
        """
        n = self.contributors
        return (2 * n) / (2 * n - 1) if n > 0 else 1.0

    @property
    def categories_to_win(self) -> int:
        """Categories needed to take a Head-to-Head Most Categories matchup.

        A MAJORITY of the active categories: `n // 2 + 1`. 5 of 9, 6 of 11.

        Derived rather than configured, because "most categories" is the league rule and
        a separately-stored threshold can silently disagree with the category set -- which
        is what a hardcoded 5 did the moment the league went to 11 categories. Reading it
        from the live settings also means a Settings-tab edit to `categories` cannot leave
        a stale threshold behind.

        THIS IS THE PIECE THAT VINDICATED ITSELF. The league went 9 -> 11 -> 9 inside five
        days. Both moves were a one-line settings edit and the threshold followed both
        times; the hardcoded 5 would have been silently right, then silently wrong, then
        silently right again, with nothing in between to say so.

        Note both 9 and 11 are ODD, so a drawn matchup is impossible and the
        complementarity invariant `P(A beats B) + P(B beats A) == 1` holds exactly. An
        EVEN category count would make ties real and this property would then be
        understating the problem rather than solving it -- `validate` rejects that case.
        """
        return len(self.categories) // 2 + 1

    def validate(self) -> None:
        if self.teams < 2:
            raise ValueError(f"teams must be >= 2, got {self.teams}")
        if self.roster_spots < 1:
            raise ValueError(f"roster_spots must be >= 1, got {self.roster_spots}")
        if self.ir_slots < 0:
            raise ValueError(f"ir_slots must be >= 0, got {self.ir_slots}")
        if self.contributors < 1:
            raise ValueError(f"contributors must be >= 1, got {self.contributors}")
        if self.contributors > self.roster_spots:
            raise ValueError(
                f"contributors ({self.contributors}) cannot exceed roster_spots "
                f"({self.roster_spots}) -- a player who is not rostered cannot contribute"
            )
        if self.budget < self.roster_spots * self.min_bid:
            raise ValueError(
                f"budget ${self.budget} cannot fill {self.roster_spots} spots at the "
                f"${self.min_bid} minimum bid"
            )
        if len(self.team_names) != self.teams:
            raise ValueError(
                f"{len(self.team_names)} team names for {self.teams} teams"
            )
        if len(set(self.team_names)) != len(self.team_names):
            raise ValueError("team names must be unique")
        if self.my_team not in self.team_names:
            raise ValueError(f"my_team {self.my_team!r} is not in team_names")
        unknown = set(self.categories) - set(ALL_CATEGORIES)
        if unknown:
            raise ValueError(f"unknown categories: {sorted(unknown)}")
        if not self.categories:
            raise ValueError("at least one category must be active")
        if len(self.categories) % 2 == 0:
            # An even count makes a drawn matchup genuinely possible, which every
            # complementarity invariant in this codebase assumes away -- the league board
            # asserts all 240 pairs sum to 1.0 to 1e-12. Refusing the configuration is
            # honest; silently reporting halves of a tie as wins is not.
            raise ValueError(
                f"{len(self.categories)} categories is an even count, which makes a "
                f"drawn matchup possible; this model assumes an odd category set"
            )
        for pos in self.position_minimums:
            if pos not in MAIN_POSITIONS:
                raise ValueError(f"unknown position {pos!r}; expected {MAIN_POSITIONS}")
        if sum(self.position_minimums.values()) > self.roster_spots:
            raise ValueError(
                f"position minimums sum to {sum(self.position_minimums.values())}, "
                f"more than the {self.roster_spots} roster spots available"
            )

    def to_dict(self) -> dict:
        return {
            "teams": self.teams,
            "budget": self.budget,
            "min_bid": self.min_bid,
            "roster_spots": self.roster_spots,
            "ir_slots": self.ir_slots,
            "contributors": self.contributors,
            "categories": list(self.categories),
            "position_minimums": dict(self.position_minimums),
            "team_names": list(self.team_names),
            "my_team": self.my_team,
            "draft_locked": self.draft_locked,
        }

    @classmethod
    def from_dict(cls, raw: Mapping) -> "LeagueSettings":
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(raw) - known - set(RETIRED_FIELDS)
        if unknown:
            # A typo that silently does nothing is the worst failure mode on draft day.
            raise ValueError(f"unknown settings field(s): {sorted(unknown)}")
        kwargs = {k: v for k, v in raw.items() if k not in RETIRED_FIELDS}
        for key in ("categories", "team_names"):
            if key in kwargs:
                kwargs[key] = tuple(kwargs[key])
        return cls(**kwargs)


# -- the store ------------------------------------------------------------------
# Deliberately a module-level singleton rather than dependency injection. This is a
# single-user local tool with exactly one league; threading a settings object through
# every call signature would add ceremony without buying isolation anyone needs.

_lock = threading.RLock()
_current: LeagueSettings | None = None
_version: int = 0


def get_settings() -> LeagueSettings:
    """Return the live settings. Call this INSIDE functions, never at import time."""
    global _current
    with _lock:
        if _current is None:
            _current = _load_from_disk()
        return _current


def settings_version() -> int:
    """Bumped on every mutation. Cache keys include it so a settings edit invalidates
    every derived artifact -- replacement levels, VOR, prices -- without manual busting."""
    with _lock:
        return _version


def _load_from_disk() -> LeagueSettings:
    path = settings_path()
    if path.exists():
        try:
            loaded = LeagueSettings.from_dict(json.loads(path.read_text()))
            loaded.validate()
            return loaded
        except (ValueError, json.JSONDecodeError) as exc:
            # Fall back to defaults rather than refusing to boot, but say so loudly --
            # silently drafting against the wrong league shape would be far worse.
            print(f"WARNING: ignoring invalid {path}: {exc}")
    return LeagueSettings()


def _persist(settings: LeagueSettings) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings.to_dict(), indent=2))


def update_settings(**changes) -> LeagueSettings:
    """Apply a partial edit, validate, persist, and bump the version.

    Rejects unknown field names rather than ignoring them: a silent no-op on a typo'd
    setting is exactly the class of bug that only reveals itself under draft pressure.
    """
    global _current, _version
    with _lock:
        current = get_settings()
        unknown = set(changes) - set(LeagueSettings.__dataclass_fields__)
        if unknown:
            raise ValueError(
                f"unknown settings field(s): {sorted(unknown)}; "
                f"valid: {sorted(LeagueSettings.__dataclass_fields__)}"
            )
        for key in ("categories", "team_names"):
            if key in changes and changes[key] is not None:
                changes[key] = tuple(changes[key])

        # Resizing the league must keep team_names consistent, or validate() fails on a
        # change the user would reasonably expect to just work.
        if "teams" in changes and "team_names" not in changes:
            n = changes["teams"]
            old = current.team_names
            changes["team_names"] = (
                old[:n] if n <= len(old)
                else old + tuple(f"Team {i}" for i in range(len(old) + 1, n + 1))
            )

        # Shrinking the roster must pull `contributors` down with it, for the same
        # reason and by the same rule as team_names above. Since S3 measured the daily
        # cap at 0.2% of roster VOR and set contributors = roster_spots, a bare
        # `roster_spots=7` would otherwise leave 9 contributors against 7 spots and be
        # rejected -- a mid-draft league resize failing on a setting the user never
        # touched. Only ever shrinks: growing the roster leaves an explicit lower
        # contributor count alone, because that one was somebody's decision.
        if "roster_spots" in changes and "contributors" not in changes:
            changes["contributors"] = min(current.contributors, changes["roster_spots"])

        candidate = replace(current, **changes)
        candidate.validate()
        _current = candidate
        _version += 1
        _persist(candidate)
        return candidate


def reset_settings(settings: LeagueSettings | None = None) -> LeagueSettings:
    """Replace settings wholesale. Used by tests and by a 'restore defaults' button.

    Persists, so the file on disk and the value in memory can never disagree. An
    in-memory-only reset is what let a test's value survive in the real config file.
    """
    global _current, _version
    with _lock:
        candidate = settings or LeagueSettings()
        candidate.validate()
        _current = candidate
        _version += 1
        _persist(candidate)
        return candidate
