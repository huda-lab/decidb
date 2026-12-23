"""The rows of the error tables of context/docs/language/errors.md, each keyed by its message's first backticked span,
with its kind as DeciDB prints it.

A section of errors.md (``## 1. Parse time``) holds tables whose rows are errors: a ``Message`` column, or a ``Cause``
column for the causes of a solver gap, and a ``Kind`` column, but in the causes' table, which has none. ``rows`` reads
them with ``testkit/cases/doc_tables.py``. A row's key is the first backticked span of its message or cause, the
sentence a test names it by, and its kind the ``Kind`` cell through ``KINDS``. A table with neither column, a cell
with no span and a kind ``KINDS`` lacks are errors: each would leave a row no test can name.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from testkit.cases.doc_tables import Table, spans, tables

#: Each ``Kind`` of errors.md, and the class name DeciDB's message opens with (``Exception::ExceptionTypeToString``,
#: ``src/common/exception.cpp``).
KINDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "Parser": "Parser Error",
        "Binder": "Binder Error",
        "NI": "Not implemented Error",
        "Invalid Input": "Invalid Input Error",
        "Interrupt": "INTERRUPT Error",
        "Out of Memory": "Out of Memory Error",
    }
)

#: The columns that hold a row's sentence, in the order a table is searched for one.
_SENTENCE_COLUMNS: Final = ("Message", "Cause")


@dataclass(frozen=True, slots=True)
class ErrorRow:
    """A row of errors.md: its key, its kind as DeciDB prints it (None in a table with no ``Kind`` column), its message
    or cause cell, its ``Caret at`` cell (None in a table without one) and its line."""

    key: str
    kind: str | None
    cell: str
    caret: str | None
    line: int


def rows(text: str, sections: Iterable[str]) -> tuple[ErrorRow, ...]:
    """The rows of the tables of each section of ``text`` named in ``sections`` (``1. Parse time``), in order.

    A table with no ``Message`` or ``Cause`` column, a cell with no backticked span and an unknown kind raise
    ``ValueError``.
    """
    return tuple(row for section in sections for table in tables(text, f"## {section}") for row in _rows(table))


def _rows(table: Table) -> Iterator[ErrorRow]:
    column = next((name for name in _SENTENCE_COLUMNS if name in table.header), None)
    if column is None:
        raise ValueError(f"a table of errors.md has no Message or Cause column: {' | '.join(table.header)}")
    for row in table.rows:
        cell = row.cells[column]
        found = spans(cell)
        if not found:
            raise ValueError(f"line {row.line}: the {column} cell has no backticked span: {cell}")
        yield ErrorRow(found[0], _kind(row.cells.get("Kind"), row.line), cell, row.cells.get("Caret at"), row.line)


def _kind(written: str | None, line: int) -> str | None:
    """The class name of a written kind; None for a row with no ``Kind`` cell."""
    if written is None:
        return None
    if written not in KINDS:
        raise ValueError(f"line {line}: the kind {written!r} is none of {', '.join(KINDS)}")
    return KINDS[written]
