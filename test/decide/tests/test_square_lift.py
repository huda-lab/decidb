"""The square lift: on HiGHS, a least-squares fit over decisions shared by rows answers.

A square of a form over two or more decisions puts a rank-one block in Q, which HiGHS answers
wrong, so the model-class gate refuses it there. Where every decision of the form is shared by
rows (query-wide or keyed), stage 05 reads the square through a helper decision defined by the
form (``LiftSharedSquares``, ``src/optimizer/decide/decide_rewrite_square.cpp``), and Q is
diagonal. A square that reads a row decision keeps the refusal.

Every fit runs on HiGHS whatever the host links, and is compared with an independent Gurobi
model of the same least-squares objective. The data are a handful of rows: HiGHS is slow on
these models.
"""

import re

import pytest

from solver.types import ObjSense, SolverStatus, VarType

pytestmark = [pytest.mark.quadratic, pytest.mark.var_real]

_BOX = 100.0
_SHARED = "per (): a(REAL), per (): b(REAL)"
_KEYED = "per g: a(REAL), per g: b(REAL)"
_FIT = "sum(power(y - a - b * c, 2))"
_REFUSED = "squaring an expression of more than one decision is not supported on this installation"


def _values(rows):
    """``rows`` of ``(id, g, y, c)`` as a VALUES table ``t``; a ``c`` of None is SQL's NULL, a NaN its NaN."""

    def c_sql(c):
        if c is None:
            return "NULL"
        if c != c:
            return "'NaN'::DOUBLE"
        return repr(float(c))

    body = ", ".join(f"({i}, '{g}', {y}, {c_sql(c)})" for i, g, y, c in rows)
    return f"(VALUES {body}) t(id, g, y, c)"


def _fit_sql(rows, declare, objective):
    return f"""
        SELECT id, g, y, c, a, b FROM {_values(rows)}
        DECIDE {declare}
        SUCH THAT a >= -{_BOX} AND a <= {_BOX} AND b >= -{_BOX} AND b <= {_BOX}
        MINIMIZE {objective}
    """


def _oracle_fit(oracle_solver, name, rows, keyed, scale=1.0):
    """The optimum of ``scale * sum((y - a - b*c)^2)`` over ``rows``, one ``a``, ``b`` per group when ``keyed``."""
    oracle_solver.create_model(name)
    linear, quadratic, constant = {}, {}, 0.0
    declared = set()
    for _, g, y, c in rows:
        a, b = (f"a_{g}", f"b_{g}") if keyed else ("a", "b")
        for v in (a, b):
            if v not in declared:
                oracle_solver.add_variable(v, VarType.CONTINUOUS, lb=-_BOX, ub=_BOX)
                declared.add(v)
        # (y - a - b c)^2 = y^2 + a^2 + c^2 b^2 + 2c ab - 2y a - 2yc b
        for key, value in (((a, a), 1.0), ((b, b), c * c), ((a, b), 2.0 * c)):
            quadratic[key] = quadratic.get(key, 0.0) + scale * value
        linear[a] = linear.get(a, 0.0) - scale * 2.0 * y
        linear[b] = linear.get(b, 0.0) - scale * 2.0 * y * c
        constant += scale * y * y
    oracle_solver.set_quadratic_objective(linear, quadratic, ObjSense.MINIMIZE, constant)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL, f"Oracle failed to solve: status={result.status}"
    return result.objective_value


def _decidb_fit(cli, sql, kept, scale=1.0):
    """DeciDB's objective: ``scale * sum((y - a - b*c)^2)`` over the answer rows ``kept`` keeps."""
    rows, cols = cli.execute(sql)
    at = {name: cols.index(name) for name in ("id", "y", "c", "a", "b")}
    total = 0.0
    for row in rows:
        if kept(row[at["id"]]):
            y, c, a, b = (float(row[at[name]]) for name in ("y", "c", "a", "b"))
            total += scale * (y - a - b * c) ** 2
    return total


def _assert_same_objective(decidb, oracle):
    assert abs(decidb - oracle) <= 1e-5 * max(1.0, abs(oracle)), f"DeciDB={decidb:.9f}, Oracle={oracle:.9f}"


def _explain(cli, sql):
    """The plan's text with the box drawing and whitespace removed."""
    return re.sub(r"[│┌┐└┘├┤┬┴┼─\s]", "", cli.execute_raw("EXPLAIN " + sql).stdout)


_ACCOUNT = "becomesahelperdecisionperrow,equaltoitsvalue"

_QUERY_WIDE_ROWS = ((1, "A", 10, 2.0), (2, "A", 12, 3.0), (3, "A", 15, 5.0), (4, "A", 9, 1.5), (5, "A", 20, 7.0))
_KEYED_ROWS = (
    (1, "A", 10, 2.0),
    (2, "A", 12, 3.0),
    (3, "A", 15, 5.0),
    (4, "B", 9, 1.5),
    (5, "B", 20, 7.0),
    (6, "B", 14, 4.0),
)


@pytest.mark.correctness
def test_query_wide_fit_answers_on_highs(decidb_cli_highs, oracle_solver):
    """One line through the rows, `a` and `b` query-wide: lifted, solved, the oracle's optimum."""
    decidb = _decidb_fit(decidb_cli_highs, _fit_sql(_QUERY_WIDE_ROWS, _SHARED, _FIT), lambda _: True)
    _assert_same_objective(decidb, _oracle_fit(oracle_solver, "square_lift_query_wide", _QUERY_WIDE_ROWS, False))


@pytest.mark.correctness
def test_keyed_fit_answers_on_highs(decidb_cli_highs, oracle_solver):
    """One line per group, `a` and `b` keyed by `g`: each group's residuals read its own pair."""
    decidb = _decidb_fit(decidb_cli_highs, _fit_sql(_KEYED_ROWS, _KEYED, _FIT), lambda _: True)
    _assert_same_objective(decidb, _oracle_fit(oracle_solver, "square_lift_keyed", _KEYED_ROWS, True))


@pytest.mark.correctness
def test_fit_the_data_do_not_fix_answers_on_highs(decidb_cli_highs, oracle_solver):
    """Every cost equal: only `a + 3b` is fixed, so the optimum is a line of (a, b). Any point of it is the
    oracle's objective."""
    rows = ((1, "A", 10, 3.0), (2, "A", 12, 3.0), (3, "A", 15, 3.0), (4, "A", 9, 3.0))
    decidb = _decidb_fit(decidb_cli_highs, _fit_sql(rows, _SHARED, _FIT), lambda _: True)
    _assert_same_objective(decidb, _oracle_fit(oracle_solver, "square_lift_flat", rows, False))


@pytest.mark.correctness
def test_scaled_fit_answers_on_highs(decidb_cli_highs, oracle_solver):
    """`0.5 * sum(...)`: the reducer is a factor of a product, not a square, and the square inside it is lifted."""
    decidb = _decidb_fit(
        decidb_cli_highs, _fit_sql(_QUERY_WIDE_ROWS, _SHARED, f"0.5 * {_FIT}"), lambda _: True, scale=0.5
    )
    _assert_same_objective(decidb, _oracle_fit(oracle_solver, "square_lift_scaled", _QUERY_WIDE_ROWS, False, scale=0.5))


@pytest.mark.correctness
@pytest.mark.when
def test_fit_under_a_when_reads_only_the_rows_it_keeps(decidb_cli_highs, oracle_solver):
    """A NaN cost on a row the reducer's `when` drops: the helper is defined on the kept rows only, so the NaN is
    never read, as it is not without the lift."""
    rows = _QUERY_WIDE_ROWS[:4] + ((5, "A", 20, float("nan")),)
    sql = _fit_sql(rows, _SHARED, "sum(when id <= 4: power(y - a - b * c, 2))")
    decidb = _decidb_fit(decidb_cli_highs, sql, lambda i: i <= 4)
    _assert_same_objective(decidb, _oracle_fit(oracle_solver, "square_lift_when", rows[:4], False))


@pytest.mark.error
def test_square_of_row_decisions_keeps_the_refusal(decidb_cli_highs):
    """Its residual row would keep each row's flat valley, which HiGHS fails on: still refused."""
    sql = f"""
        SELECT id, x, w FROM {_values(_QUERY_WIDE_ROWS)}
        DECIDE x(REAL), w(REAL)
        SUCH THAT x <= {_BOX} AND w <= {_BOX}
        MINIMIZE sum(power(2 * x + w - y, 2))
    """
    decidb_cli_highs.assert_error_at(
        sql, kind="Not implemented Error", at="sum(power(2 * x + w - y, 2))", word=_REFUSED
    )


@pytest.mark.error
def test_square_of_a_shared_and_a_row_decision_keeps_the_refusal(decidb_cli_highs):
    """One row decision in the form is enough to keep the refusal."""
    sql = f"""
        SELECT id, a, x FROM {_values(_QUERY_WIDE_ROWS)}
        DECIDE per (): a(REAL), x(REAL)
        SUCH THAT a <= {_BOX} AND x <= {_BOX}
        MINIMIZE sum(power(y - a - x * c, 2))
    """
    decidb_cli_highs.assert_error_at(
        sql, kind="Not implemented Error", at="sum(power(y - a - x * c, 2))", word=_REFUSED
    )


def test_square_of_one_decision_is_left_alone(decidb_cli_highs):
    """`a` read twice is one decision: the square is diagonal already and keeps no helper."""
    sql = f"""
        SELECT id, a FROM {_values(_QUERY_WIDE_ROWS)}
        DECIDE per (): a(REAL)
        SUCH THAT a <= {_BOX}
        MINIMIZE sum(power(y - a - a * c, 2))
    """
    plan = _explain(decidb_cli_highs, sql)
    assert "MINIMIZE" in plan, plan
    assert _ACCOUNT not in plan, plan


def test_only_a_backend_without_singular_squares_lifts(decidb_cli_highs, decidb_cli_gurobi):
    """HiGHS's plan says how the form is held; Gurobi takes the square as written, with no helper."""
    sql = _fit_sql(_QUERY_WIDE_ROWS, _SHARED, _FIT)
    assert "↳y-a-c*b" + _ACCOUNT in _explain(decidb_cli_highs, sql)
    gurobi_plan = _explain(decidb_cli_gurobi, sql)
    assert "MINIMIZE" in gurobi_plan, gurobi_plan
    assert _ACCOUNT not in gurobi_plan, gurobi_plan


def test_feasibility_query_has_no_square_to_lift(decidb_cli_highs):
    """With no objective there is nothing to read: the lift leaves the query to the solver."""
    sql = f"""
        SELECT id, a, b FROM {_values(_QUERY_WIDE_ROWS)}
        DECIDE {_SHARED}
        SUCH THAT a >= 1 AND a <= 1 AND b >= 2 AND b <= 2
    """
    rows, cols = decidb_cli_highs.execute(sql)
    assert {(row[cols.index("a")], row[cols.index("b")]) for row in rows} == {(1.0, 2.0)}
