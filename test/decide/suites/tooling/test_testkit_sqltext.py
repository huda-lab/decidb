"""The one value-to-SQL renderer (``testkit/cases/sqltext.py``): the text of each kind of value it knows, without a type
and with one, and the error for a value of any other type.

No test starts DeciDB: each one compares the text a function returns.
"""

from __future__ import annotations

import math
import re
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from testkit.cases.sqltext import literal, typed_literal


class Count(int):
    """An ``int`` whose ``repr``, and so its ``str``, is ``Count(3)``, not its number."""

    def __repr__(self) -> str:
        return f"Count({int(self)})"


class Weight(float):
    """A ``float`` whose ``repr``, and so its ``str``, is ``Weight(2.5)``, not its number."""

    def __repr__(self) -> str:
        return f"Weight({float(self)})"


#: Each kind of value: the value, its ``literal``, an SQL type, and its ``typed_literal`` as that type. No row's type is
#: ``DOUBLE``, the type ``literal`` gives a non-finite float, so each row tells the type it was given from that one. A
#: subclass of ``int`` or ``float`` is written as its built-in type's ``repr`` writes it, not as its own ``repr``.
ROWS = {
    "none": (None, "NULL", "INTEGER", "CAST(NULL AS INTEGER)"),
    "true": (True, "TRUE", "BOOLEAN", "TRUE"),
    "false": (False, "FALSE", "BOOLEAN", "FALSE"),
    "int": (5, "5", "INTEGER", "CAST(5 AS INTEGER)"),
    "negative-int": (-3, "-3", "BIGINT", "CAST(-3 AS BIGINT)"),
    "int-subclass": (Count(3), "3", "INTEGER", "CAST(3 AS INTEGER)"),
    "float": (2.5, "2.5", "REAL", "CAST(2.5 AS REAL)"),
    "small-float": (1e-07, "1e-07", "REAL", "CAST(1e-07 AS REAL)"),
    "negative-zero": (-0.0, "-0.0", "REAL", "CAST(-0.0 AS REAL)"),
    "large-float": (1e100, "1e+100", "REAL", "CAST(1e+100 AS REAL)"),
    "float-subclass": (Weight(2.5), "2.5", "REAL", "CAST(2.5 AS REAL)"),
    "infinity": (math.inf, "CAST('Infinity' AS DOUBLE)", "REAL", "CAST('Infinity' AS REAL)"),
    "negative-infinity": (-math.inf, "CAST('-Infinity' AS DOUBLE)", "REAL", "CAST('-Infinity' AS REAL)"),
    "nan": (math.nan, "CAST('NaN' AS DOUBLE)", "REAL", "CAST('NaN' AS REAL)"),
    "string": ("ab", "'ab'", "VARCHAR", "CAST('ab' AS VARCHAR)"),
    "quote": ("it's", "'it''s'", "VARCHAR", "CAST('it''s' AS VARCHAR)"),
    "backslash": ("a\\b", "'a\\b'", "VARCHAR", "CAST('a\\b' AS VARCHAR)"),
    "non-printable": ("\x07", "'\x07'", "VARCHAR", "CAST('\x07' AS VARCHAR)"),
}

#: Values of no kind the renderer knows, with their ``repr``: the renderers it replaced wrote ``str`` or ``repr`` text.
OTHERS = {
    "decimal": (Decimal("1.5"), "Decimal('1.5')"),
    "fraction": (Fraction(3, 2), "Fraction(3, 2)"),
    "date": (date(2026, 11, 26), "datetime.date(2026, 11, 26)"),
}


@pytest.mark.parametrize(("value", "text"), [(row[0], row[1]) for row in ROWS.values()], ids=list(ROWS))
def test_literal_writes_a_value_with_no_cast_but_a_non_finite_float(value, text):
    assert literal(value) == text


@pytest.mark.parametrize(
    ("value", "sql_type", "text"), [(row[0], row[2], row[3]) for row in ROWS.values()], ids=list(ROWS)
)
def test_typed_literal_casts_every_value_but_a_boolean_to_its_type(value, sql_type, text):
    assert typed_literal(value, sql_type) == text


@pytest.mark.parametrize("typed", [False, True], ids=["literal", "typed-literal"])
@pytest.mark.parametrize(("value", "shown"), list(OTHERS.values()), ids=list(OTHERS))
def test_a_value_of_another_type_raises_a_type_error_that_names_it(value, shown, typed):
    message = f"no SQL literal for {type(value).__name__}: {shown}"
    with pytest.raises(TypeError, match=f"^{re.escape(message)}$"):
        typed_literal(value, "DECIMAL(4, 1)") if typed else literal(value)
