"""Tests for the omitted-type DECIDE declaration.

A DECIDE declaration must carry its type in parentheses — ``x(INT)``. The bare
``DECIDE x`` form, which used to default to INTEGER, is rejected.

Covers:
  - simple_test: a declaration with no type is a parser error naming the fix

Positive ``x(INT)`` coverage lives in the constraint/objective suites
(``suites/language/constraints/test_comparison_operators.py``, ``suites/language/constraints/test_in_domain.py``,
``suites/pipeline/s06_formulation/test_implied_bounds.py``, and others), so it is not duplicated here.

Cites: guide §2, D50.
"""


def test_simple_test(decidb_cli):
    """Omitted type: ``DECIDE x`` is rejected, at the name.

    This replaces the former default-integer oracle test. A bare ``DECIDE x``
    used to default to an integer variable; now the type is mandatory, so the
    behaviour worth pinning is the rejection and where it points.
    """
    decidb_cli.assert_error_at(
        """
            SELECT x, l_orderkey FROM LINEITEM
            WHERE l_orderkey <= 5
            DECIDE x
            SUCH THAT SUM(x * l_extendedprice) <= 10000
            MAXIMIZE SUM(x * l_extendedprice)
        """,
        kind="Parser Error",
        at="x",
    )
