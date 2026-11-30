"""The one reader of a Markdown table of the docs, for a test that checks a list DeciDB keeps against the list a doc
keeps as a table, as ``sqltext.py`` is the one renderer of a value as SQL.

``tables(text, heading)`` reads the tables of one section of a Markdown text: those between the line ``heading`` and the
next heading of its level or higher, so a deeper heading stays inside the section. A table is a run of lines that start
with ``|``: its header, the separator row under it, then one row per line; a line that starts with anything else ends
it. A line splits into cells at each ``|`` no backslash escapes, and an escaped one stands in its cell as ``|``, as
Markdown shows it. ``spans(cell)`` reads a cell's backticked spans.

It knows nothing of pytest, and uses the standard library only.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

#: A heading line; its level is the number of ``#`` before the space.
_HEADING: Final = re.compile(r"^(#+) ")

#: Where a line splits into cells: a ``|`` no backslash escapes.
_BAR: Final = re.compile(r"(?<!\\)\|")

#: A backticked span of a cell, without its backticks.
_SPAN: Final = re.compile(r"`([^`]+)`")


@dataclass(frozen=True, slots=True)
class Row:
    """A row of a table: the number of its line in the text, from 1, and its cells by the header's names."""

    line: int
    cells: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Table:
    """A table of a section: the names of its columns, and its rows in the text's order."""

    header: tuple[str, ...]
    rows: tuple[Row, ...]


def tables(text: str, heading: str) -> tuple[Table, ...]:
    """The tables between the line ``heading`` (``## Status by class``) and the next heading of its level or higher.

    A text without the line raises ``KeyError``; a row with more or fewer cells than its header raises ``ValueError``.
    """
    lines = list(enumerate(text.splitlines(), 1))
    start = next((number for number, line in lines if line == heading), None)
    if start is None:
        raise KeyError(f"the text has no line {heading!r}")
    level = len(heading) - len(heading.lstrip("#"))
    section = itertools.takewhile(lambda numbered: not _ends(numbered[1], level), lines[start:])
    runs = itertools.groupby(section, key=lambda numbered: numbered[1].startswith("|"))
    return tuple(_table(list(run)) for is_table, run in runs if is_table)


def spans(cell: str) -> tuple[str, ...]:
    """The backticked spans of ``cell``, in order, without their backticks."""
    return tuple(_SPAN.findall(cell))


def _ends(line: str, level: int) -> bool:
    """Whether ``line`` is a heading of level ``level`` or higher, one with as many ``#`` or fewer."""
    match = _HEADING.match(line)
    return match is not None and len(match.group(1)) <= level


def _table(run: list[tuple[int, str]]) -> Table:
    """The table a run of ``|`` lines holds: the header, the separator row, which is no row, and the rows."""
    (_, head), _separator, *body = run
    header = _cells(head)
    return Table(header, tuple(_row(number, line, header) for number, line in body))


def _row(number: int, line: str, header: tuple[str, ...]) -> Row:
    """The row on line ``number``, its cells named by ``header``; ``ValueError`` when it has another width."""
    cells = _cells(line)
    if len(cells) != len(header):
        raise ValueError(f"line {number} has {len(cells)} cells under a header of {len(header)}: {line}")
    return Row(number, MappingProxyType(dict(zip(header, cells))))


def _cells(line: str) -> tuple[str, ...]:
    """The cells of a ``|`` line, stripped, an escaped ``|`` standing in its cell as ``|``."""
    return tuple(cell.strip().replace("\\|", "|") for cell in _BAR.split(line.strip())[1:-1])
