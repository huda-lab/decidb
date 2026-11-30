"""The one renderer of a Python value as SQL text, for a case that writes its rows into a query.

``literal`` writes a value as it is: ``NULL``, ``TRUE``, ``5``, ``2.5`` or a quoted string. ``typed_literal`` writes it
as a constant of a given SQL type: every value but a Boolean is cast, so a column's type does not depend on which row
comes first. Both write the infinities and NaN as cast strings, which ``repr`` cannot write.

The values are a closed set, ``SqlValue``. Any other type raises ``TypeError``: the renderers this one replaced
disagreed on it (``str`` against ``repr``), so no one text is right. A Boolean keeps the two spellings they gave it,
``TRUE`` without a type and ``true`` with one: the suite log pairs queries by their exact text, so one spelling would
change queries.

``stored`` and ``inline`` write rows, each a mapping from column name to value, with ``literal``: as a ``CREATE TABLE``
and an ``INSERT`` statement, or as a ``VALUES`` source whose every value is cast to its column's type. ``columns`` gives
each column's name and SQL type, in the order the text writes them.
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence, TypeAlias

#: The kinds of value a case writes into its SQL.
SqlValue: TypeAlias = None | bool | int | float | str


def literal(value: SqlValue) -> str:
    """A Python value as SQL text with no cast, but a non-finite float, which is a ``DOUBLE`` constant."""
    match value:
        case float() if not math.isfinite(value):
            return typed_literal(value, "DOUBLE")
        case _:
            return _value_text(value)


def typed_literal(value: SqlValue, sql_type: str) -> str:
    """A Python value as a ``sql_type`` constant: every value but a Boolean is cast, so a column's type does not depend
    on which row comes first."""
    match value:
        case bool():
            return "true" if value else "false"
        case float() if math.isinf(value):
            return f"CAST('{'' if value > 0 else '-'}Infinity' AS {sql_type})"
        case float() if math.isnan(value):
            return f"CAST('NaN' AS {sql_type})"
        case _:
            return f"CAST({_value_text(value)} AS {sql_type})"


def _value_text(value: SqlValue) -> str:
    """A value's own text: a number as its built-in type's ``repr`` writes it, a string quoted with its quotes
    doubled. A value of any other type raises ``TypeError``."""
    match value:
        case None:
            return "NULL"
        case bool():
            return "TRUE" if value else "FALSE"
        case int():
            return int.__repr__(value)
        case float():
            return float.__repr__(value)
        case str():
            return "'" + value.replace("'", "''") + "'"
        case _:
            raise TypeError(f"no SQL literal for {type(value).__name__}: {value!r}")


def stored(name: str, columns: Sequence[tuple[str, str]], rows: Sequence[Mapping]) -> str:
    """``CREATE TABLE`` and ``INSERT`` for ``rows``; ``columns`` are (name, type) pairs."""
    names = ", ".join(f"{column} {kind}" for column, kind in columns)
    values = ", ".join("(" + ", ".join(literal(row[column]) for column, _ in columns) + ")" for row in rows)
    return f"CREATE TABLE {name}({names});\nINSERT INTO {name} VALUES {values};\n"


def inline(alias: str, columns: Sequence[tuple[str, str]], rows: Sequence[Mapping]) -> str:
    """``rows`` as a VALUES source; every value is cast, so a column of NULLs keeps its type."""
    values = ", ".join(
        "(" + ", ".join(f"CAST({literal(row[column])} AS {kind})" for column, kind in columns) + ")" for row in rows
    )
    return f"(VALUES {values}) {alias}({', '.join(column for column, _ in columns)})"
