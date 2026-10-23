"""Which ESPN league to mirror, how its teams and players map onto ours, and what the
last few syncs did.

ITS OWN FILE, NOT A FIELD IN `settings.json`. docs/espn-integration.md section 5 put it in
`LeagueSettings`, and that would have been a quiet performance bug: every settings edit
bumps `settings_version`, which is a key of the static board, the replacement levels and
the snapshot memo -- so linking a team or recording a sync would rebuild the whole board.
None of this is a league rule. It is bookkeeping about where the rosters come from.

NOTHING HERE IS LEAGUE-SPECIFIC IN CODE. The league id, the season and both maps are data,
so pointing the tool at next year's league, or at a different league entirely, is an edit
on the Rosters tab rather than a change to this module.

CREDENTIALS LIVE IN A SECOND FILE. `espn.json` is personal state but not secret -- it is
fine to read in a diff. `espn_credentials.json` holds the `espn_s2` and `SWID` cookies and
is gitignored like `.env`. `ESPN_S2` / `ESPN_SWID` in the environment win over the file,
for anyone who would rather keep cookies out of the repo directory altogether.

Both paths are resolved at CALL time and redirected by `FBB_ESPN_PATH` /
`FBB_ESPN_CREDENTIALS_PATH`, for the reason `settings_path` gives: a test that writes to
the real file corrupts real state and nothing says so.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Mapping

from .. import workspace


#: Sync results kept for the Rosters tab's "recent syncs" list. Only the ones that
#: changed something are kept, so this is a couple of weeks of transactions, not minutes.
HISTORY_LIMIT = 25


def config_path() -> Path:
    # The season helper's store (`workspace.py`); the draft helper never links ESPN.
    return workspace.path("espn.json", "FBB_ESPN_PATH")


def credentials_path() -> Path:
    return workspace.path("espn_credentials.json", "FBB_ESPN_CREDENTIALS_PATH")


def default_season(today: date | None = None) -> int:
    """ESPN numbers an NBA season by the year it ENDS: 2026-27 is `2027`.

    ESPN's basketball game rolls over to the next season over the summer, so from July on
    the default is next year. A wrong season does not fail loudly -- it can return a real
    league with last year's rosters -- which is why the season is shown beside the league
    name on screen rather than left implicit.
    """
    today = today or date.today()
    return today.year + 1 if today.month >= 7 else today.year


@dataclass(frozen=True)
class EspnConfig:
    league_id: int | None = None

    #: None means "the current season", from `default_season`. Stored explicitly only
    #: when the operator sets it, so a config written in one season does not silently pin
    #: the next one to stale rosters.
    season: int | None = None

    #: ESPN team id -> our team name. STORED, NEVER INFERRED (section 5): ESPN team ids are
    #: stable and display names are not, so a leaguemate renaming their team on ESPN must
    #: change nothing here.
    team_map: Mapping[int, str] = field(default_factory=dict)

    #: ESPN player id -> our person id, for the names a human had to decide. `None` is a
    #: real value: "this is nobody in the projections", which stops the same question from
    #: being asked on every sync. Automatic matches are NOT stored -- recomputing them is
    #: what lets a projections refresh heal an off-pool player on its own.
    player_map: Mapping[int, int | None] = field(default_factory=dict)

    #: Names for roster entries that have no projection, so the Rosters tab can say who
    #: they are instead of `unknown (12345)`. Refreshed on every applied sync.
    offpool_names: Mapping[int, str] = field(default_factory=dict)

    #: Apply a clean sync without asking. A sync with any blocking problem never applies,
    #: whatever this says.
    auto_apply: bool = True

    #: Roster moves that take effect on a known day, in our terms, for the Matchup sim:
    #: accepted trades ESPN is still holding, and moves made today that count from
    #: tomorrow. Each is {person_id, name, kind, effective (ISO day), process_date,
    #: before: {team, ir}, after: {team, ir}}, a team of None meaning "on no roster".
    #: Rebuilt from ESPN on every sync that reaches it (`sync.dated_moves`).
    moves: tuple[Mapping, ...] = ()

    #: The most recent sync result, whatever it did, and the last few that changed things.
    last: Mapping | None = None
    history: tuple[Mapping, ...] = ()

    @property
    def configured(self) -> bool:
        return self.league_id is not None

    @property
    def effective_season(self) -> int:
        return self.season if self.season is not None else default_season()

    def to_dict(self) -> dict:
        return {
            "league_id": self.league_id,
            "season": self.season,
            # JSON keys are strings; ids go back to ints in `from_dict`.
            "team_map": {str(k): v for k, v in self.team_map.items()},
            "player_map": {str(k): v for k, v in self.player_map.items()},
            "offpool_names": {str(k): v for k, v in self.offpool_names.items()},
            "auto_apply": self.auto_apply,
            "moves": list(self.moves),
            "last": self.last,
            "history": list(self.history),
        }

    @classmethod
    def from_dict(cls, raw: Mapping) -> "EspnConfig":
        known = set(cls.__dataclass_fields__)
        unknown = set(raw) - known
        if unknown:
            raise ValueError(f"unknown field(s) in espn config: {sorted(unknown)}")
        return cls(
            league_id=raw.get("league_id"),
            season=raw.get("season"),
            team_map={int(k): v for k, v in (raw.get("team_map") or {}).items()},
            player_map={
                int(k): (None if v is None else int(v))
                for k, v in (raw.get("player_map") or {}).items()
            },
            offpool_names={
                int(k): v for k, v in (raw.get("offpool_names") or {}).items()
            },
            auto_apply=bool(raw.get("auto_apply", True)),
            moves=tuple(raw.get("moves") or ()),
            last=raw.get("last"),
            history=tuple(raw.get("history") or ()),
        )


_lock = threading.RLock()


def get_config() -> EspnConfig:
    """Read from disk every time. The file is tiny and this is not on any hot path, and a
    cache would be one more thing a test could leave stale between cases."""
    path = config_path()
    with _lock:
        if not path.exists():
            return EspnConfig()
        try:
            return EspnConfig.from_dict(json.loads(path.read_text()))
        except (ValueError, json.JSONDecodeError) as exc:
            # Same stance as settings: boot without the sync rather than refuse to boot,
            # and say so. The sync is an accelerator; the rest of the tool must not care.
            print(f"WARNING: ignoring invalid {path}: {exc}")
            return EspnConfig()


def save_config(config: EspnConfig) -> EspnConfig:
    path = config_path()
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config.to_dict(), indent=2))
        return config


def update_config(**changes) -> EspnConfig:
    with _lock:
        unknown = set(changes) - set(EspnConfig.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown espn config field(s): {sorted(unknown)}")
        return save_config(replace(get_config(), **changes))


def record_result(result: Mapping) -> EspnConfig:
    """Keep `result` as the latest sync, and in the history if it changed anything."""
    with _lock:
        config = get_config()
        history = config.history
        if result.get("status") == "applied":
            history = ((dict(result),) + tuple(history))[:HISTORY_LIMIT]
        return save_config(replace(config, last=dict(result), history=history))


def rename_team(old: str, new: str) -> None:
    """Follow a local rename, or the link silently points at a team that no longer exists.

    Called by the rename endpoint after `Draft.rename_team` succeeds. The log keys rosters
    by name, and so does `team_map`, so both have to move together.
    """
    with _lock:
        config = get_config()
        if old not in config.team_map.values():
            return
        save_config(replace(config, team_map={
            k: (new if v == old else v) for k, v in config.team_map.items()
        }))


# -- credentials -----------------------------------------------------------------

def get_credentials() -> dict[str, str]:
    """`{"espn_s2": ..., "SWID": ...}`, or {} for a public league. Environment first."""
    creds: dict[str, str] = {}
    path = credentials_path()
    if path.exists():
        try:
            raw = json.loads(path.read_text())
            creds = {k: str(v) for k, v in raw.items() if k in ("espn_s2", "SWID") and v}
        except (ValueError, json.JSONDecodeError):
            print(f"WARNING: ignoring invalid {path}")
    if os.environ.get("ESPN_S2"):
        creds["espn_s2"] = os.environ["ESPN_S2"]
    if os.environ.get("ESPN_SWID"):
        creds["SWID"] = os.environ["ESPN_SWID"]
    return creds


def save_credentials(espn_s2: str | None, swid: str | None) -> None:
    """Store both cookies, or remove the file when both are empty."""
    path = credentials_path()
    espn_s2 = (espn_s2 or "").strip()
    swid = (swid or "").strip()
    with _lock:
        if not espn_s2 and not swid:
            if path.exists():
                path.unlink()
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"espn_s2": espn_s2, "SWID": swid}, indent=2))
        try:
            path.chmod(0o600)
        except OSError:
            pass
