"""Overrides are the operator's final word. A typo that silently does nothing is the
worst failure mode on draft day."""
from __future__ import annotations

import pytest

from backend.fbb.projections.overrides import OverrideError, apply_overrides
from backend.fbb.projections.schema import PlayerProjection


def make_player(pid=1, **kw):
    base = dict(person_id=pid, name="Test Player", positions=("PG",), gp=70,
                fgm=8.0, fga=16.0, ftm=4.0, fta=5.0, fg3m=2.0, pts=20.0,
                reb=5.0, ast=4.0, stl=1.0, blk=0.5, tov=2.0)
    base.update(kw)
    return PlayerProjection(**base)


def test_partial_override_touches_only_named_fields():
    players = [make_player(1, pts=20.0, reb=5.0)]
    out = apply_overrides(players, {1: {"pts": 30.0}})
    assert out[0].pts == 30.0
    assert out[0].reb == 5.0


def test_unknown_field_raises():
    from backend.fbb.projections.overrides import OVERRIDABLE_FIELDS
    assert "points" not in OVERRIDABLE_FIELDS
    with pytest.raises(OverrideError, match="unknown field"):
        import json, tempfile, pathlib
        p = pathlib.Path(tempfile.mkdtemp()) / "o.json"
        p.write_text(json.dumps({"1": {"points": 30.0}}))
        from backend.fbb.projections.overrides import load_overrides
        load_overrides(p)


def test_override_for_unknown_player_raises():
    with pytest.raises(OverrideError, match="not in the pool"):
        apply_overrides([make_player(1)], {999: {"pts": 30.0}})


def test_no_overrides_returns_input_untouched():
    players = [make_player(1)]
    assert apply_overrides(players, {}) is players


def test_percentage_recomputes_from_overridden_components():
    """Overriding makes/attempts must move the derived percentage, since percentages
    are never stored."""
    out = apply_overrides([make_player(1, fgm=8.0, fga=16.0)], {1: {"fgm": 12.0}})
    assert out[0].fg_pct == pytest.approx(12.0 / 16.0)
