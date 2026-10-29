"""Parser tests. Every rejection case here corresponds to a wrong page filter that
still produces a superficially valid table -- which is precisely why they need tests."""
from __future__ import annotations

import pytest

from backend.fbb.projections.hashtag import (
    ProjectionSourceError, parse_projections,
)
from backend.tests.conftest import (
    build_table, full_pool_rows, header_row, player_row,
)


def test_parses_a_healthy_table(make_table):
    players = parse_projections(make_table(full_pool_rows(220)))
    assert len(players) == 220
    assert players[0].pts == 20.0
    assert players[0].gp == 70


def test_player_cell_takes_first_anchor_not_flattened_text(make_table):
    """The PLAYER cell holds a full name AND a mobile abbreviation. Flattening the
    cell yields 'Nikola JokicN.Jokic'."""
    players = parse_projections(make_table(full_pool_rows(220)))
    assert players[0].name == "Player 001"
    assert "P.001" not in players[0].name


def test_rejects_truncated_table(make_table):
    """The Show filter defaults to Top 30. A 30-row table parses fine and silently
    destroys every replacement level and therefore every price."""
    with pytest.raises(ProjectionSourceError, match="Show"):
        parse_projections(make_table(full_pool_rows(30)))


def test_rejects_exact_show_dropdown_sizes(make_table):
    """MIN_PLAYERS alone does not catch a 'Top 200' save: 200 is not < 200."""
    with pytest.raises(ProjectionSourceError, match="truncation"):
        parse_projections(make_table(full_pool_rows(200)))


def test_rejects_totals_table(make_table):
    """The Based On selector can emit season totals -- ~70x too large, and otherwise
    structurally identical."""
    rows = full_pool_rows(220, pts=1800.0)
    with pytest.raises(ProjectionSourceError, match="Averages"):
        parse_projections(make_table(rows))


def test_makes_come_from_the_printed_percentage_not_the_rounded_makes(make_table):
    """Volumes are printed to one decimal, so a low-volume shooter's makes/attempts is
    noise: Sam Hauser's real FT cell `0.875 (0.3/0.3)` read as 100%. The percentage is
    printed to three places and is the number to trust."""
    rows = full_pool_rows(219) + [player_row(220, "Sam Hauser", ft="0.875 (0.3/0.3)",
                                             fg="0.489 (0.2/0.5)")]
    hauser = parse_projections(make_table(rows))[-1]
    assert hauser.fta == 0.3 and hauser.fga == 0.5
    assert hauser.ftm / hauser.fta == pytest.approx(0.875)
    assert hauser.fgm / hauser.fga == pytest.approx(0.489)


def test_rejects_percentage_only_column(make_table):
    """A source without makes/attempts is disqualified: the model attempt-weights the
    percentage categories and cannot work from a bare rate."""
    rows = full_pool_rows(220, fg="0.500")
    with pytest.raises(ProjectionSourceError, match="makes/attempts"):
        parse_projections(make_table(rows))


def test_missing_required_column_names_it(make_table):
    """Category checkboxes add and remove columns, so a missing one must be named."""
    rows = full_pool_rows(220)
    html = build_table(rows).replace("<th><b>BLK</b></th>", "")
    path = make_table([])
    path.write_text(html, encoding="utf-8")
    with pytest.raises(ProjectionSourceError, match="BLK"):
        parse_projections(path)


def test_skips_repeated_td_header_rows(make_table):
    """The GridView repeats its header every 12 rows as bold <td>s, not <th>s, so they
    arrive looking exactly like data rows."""
    rows = []
    for i in range(1, 221):
        rows.append(player_row(i, f"Player {i:03d}"))
        if i % 12 == 0:
            rows.append(header_row(as_td=True))
    players = parse_projections(make_table(rows))
    assert len(players) == 220
    assert all(p.name.startswith("Player") for p in players)


def test_accepts_both_position_separators(make_table):
    """ESPN writes 'PG,SG'; the default provider writes 'PF/C'."""
    rows = [player_row(1, "Comma Guy", pos="PG,SG"),
            player_row(2, "Slash Guy", pos="PF/C")]
    rows += [player_row(i, f"Filler {i:03d}") for i in range(3, 223)]
    players = parse_projections(make_table(rows))
    by_name = {p.name: p for p in players}
    assert by_name["Comma Guy"].positions == ("PG", "SG")
    assert by_name["Slash Guy"].positions == ("PF", "C")


def test_percentages_are_derived_not_stored():
    """There is deliberately no FG%/FT% field on the schema."""
    from backend.fbb.projections.schema import PlayerProjection
    assert "fg_pct" not in PlayerProjection.__dataclass_fields__
    assert "ft_pct" not in PlayerProjection.__dataclass_fields__


def test_missing_table_id_is_a_clear_error(tmp_path):
    path = tmp_path / "wrong.html"
    path.write_text(build_table(full_pool_rows(220), table_id="SomethingElse"))
    with pytest.raises(ProjectionSourceError, match="no table with id"):
        parse_projections(path)
