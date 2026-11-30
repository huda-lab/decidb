"""The one reader of a Markdown table of the docs (``testkit/cases/doc_tables.py``): where a section ends, where a table
ends, how a line splits into cells, and the backticked spans of a cell.

No test starts DeciDB: each one reads a small text. Each test names the branch it reaches.
"""

from __future__ import annotations

import pytest

from testkit.cases.doc_tables import Row, Table, spans, tables


def _text(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _cells(found: tuple[Table, ...]) -> list[dict[str, str]]:
    """Every row of every table, as a plain dict, in order."""
    return [dict(row.cells) for table in found for row in table.rows]


def _one_row_table(value: str) -> tuple[str, ...]:
    return ("| k |", "|---|", f"| {value} |")


def test_the_next_heading_of_the_same_level_ends_the_section():
    # Branch: a heading of the section's level ends it (`<=` read as `<` would read on into section B).
    text = _text("## A", "", *_one_row_table("a"), "", "## B", "", *_one_row_table("b"))
    assert _cells(tables(text, "## A")) == [{"k": "a"}]


def test_a_higher_heading_ends_the_section():
    # Branch: a heading of a higher level, fewer `#`, ends it too (`<=` read as `==` would read on into B).
    text = _text("## A", "", *_one_row_table("a"), "", "# B", "", *_one_row_table("b"))
    assert _cells(tables(text, "## A")) == [{"k": "a"}]


def test_a_deeper_heading_stays_inside_the_section():
    # Branch: a heading of a deeper level does not end the section; its tables are the section's.
    text = _text("## A", *_one_row_table("a"), "### A.1", *_one_row_table("b"), "## B", *_one_row_table("c"))
    assert _cells(tables(text, "## A")) == [{"k": "a"}, {"k": "b"}]


def test_a_heading_the_text_lacks_is_an_error():
    # Branch: no line is the heading. A heading line differs from one with the same words at another level.
    with pytest.raises(KeyError, match="## A"):
        tables(_text("### A", *_one_row_table("a")), "## A")


def test_the_separator_row_is_no_row():
    # Branch: the line under the header is the separator, which is no row; a row knows its line, from 1.
    text = _text("## A", "| k | v |", "|---|---|", "| a | 1 |")
    assert tables(text, "## A") == (Table(("k", "v"), (Row(4, {"k": "a", "v": "1"}),)),)


def test_a_line_without_a_bar_ends_the_table():
    # Branch: a line that does not start with `|` ends a table, and the next `|` line starts another, whose first line
    # is its header. Read as one table, the second header would be a row of another width.
    text = _text("## A", *_one_row_table("a"), "Prose.", "| m | n |", "|---|---|", "| b | c |")
    found = tables(text, "## A")
    assert [table.header for table in found] == [("k",), ("m", "n")]
    assert _cells(found) == [{"k": "a"}, {"m": "b", "n": "c"}]


def test_an_escaped_bar_stays_in_its_cell():
    # Branch: a line splits only at a `|` no backslash escapes, and the escaped one reads as `|`, as Markdown shows it.
    text = _text("## A", "| k | v |", "|---|---|", "| `a \\| b` | c |")
    assert _cells(tables(text, "## A")) == [{"k": "`a | b`", "v": "c"}]


def test_a_row_of_another_width_is_an_error():
    # Branch: a row with fewer cells than its header; zipped, it would lose the cell it lacks.
    text = _text("## A", "| k | v |", "|---|---|", "| a |")
    with pytest.raises(ValueError, match="line 4 has 1 cells under a header of 2"):
        tables(text, "## A")


def test_spans_are_read_in_order():
    # Not a branch: the spans keep the cell's order, and a cell without one has none.
    assert spans("`b` then `a`, and `c`") == ("b", "a", "c")
    assert spans("no span") == ()
