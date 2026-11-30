"""An expression of a generated case, written twice: as its query's SQL and as the language oracle's node.

``Text`` holds both halves, and its ``+``, ``-`` and ``*`` build both at once, so a query and its reading cannot drift
apart. ``number`` and ``column`` are its leaves: a constant, and a column of the source ``t``. The fuzzers in
``test/decide/fuzz`` build their queries from them; ``sqltext.py`` writes their rows.
"""

from __future__ import annotations

from dataclasses import dataclass

from testkit.oracle.language import Col, Const


@dataclass(frozen=True)
class Text:
    """An expression twice: as the query writes it and as the oracle reads it."""

    sql: str
    node: object

    def __add__(self, other: "Text") -> "Text":
        return Text(f"({self.sql} + {other.sql})", self.node + other.node)

    def __sub__(self, other: "Text") -> "Text":
        return Text(f"({self.sql} - {other.sql})", self.node - other.node)

    def __mul__(self, other: "Text") -> "Text":
        return Text(f"{self.sql} * {other.sql}", self.node * other.node)


def number(value) -> Text:
    return Text(str(value), Const(float(value)))


def column(name: str) -> Text:
    return Text(f"t.{name}", Col(name))
