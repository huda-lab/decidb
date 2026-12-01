"""Aggregate/per-row homogeneity at the canonicalization boundary.

A reducer anywhere in a comparison makes the comparison aggregate-shaped.  A
bare decision term beside it is legal only when that decision is one value for
the whole query.  Row- and entity-scoped decisions must occur inside a reducer;
otherwise no single solver value exists to compare with the reduced number.

These tests also pin error ownership.  Unsupported mixtures are binder/planning
errors with SQL-level guidance, never late physical-extractor errors.

Cites: guide §6.4, D30.
"""

import pytest

from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle, judge_rows
from suites.language.scope_cases import answer, scope_solver  # noqa: F401 -- scope_solver is a fixture
from testkit.oracle.language import CONSTANT, GLOBAL, Decision
from testkit.oracle.scoped import Reduce, Scoped, ScopedObjective
from testkit.cases.scoped import ScopedModel
from testkit.oracle.model import ObjSense, VarType
from testkit.oracle.tolerance import ORACLE_GAP


_S = lambda r: {"s": 1}  # noqa: E731
_S_CAP = Scoped((_S,), "<=", (lambda r: {CONSTANT: 10},))
_MAXIMIZE_S = ScopedObjective(ObjSense.MAXIMIZE, (_S,))


def test_query_wide_decision_beside_data_reducer(decidb_cli, scope_solver):
    """A scalar decision is row-invariant and may sit beside a data reducer."""
    rows = [{"id": 1, "p": 1}, {"id": 2, "p": 2}, {"id": 3, "p": 3}]
    model = ScopedModel(rows, [Decision("s", GLOBAL)])
    clauses = [
        Scoped((Reduce("sum", lambda r: {CONSTANT: r["p"]}), _S), "<=", (lambda r: {CONSTANT: 10},)),
        _S_CAP,
    ]
    result = answer(
        decidb_cli,
        """
        SELECT id, p, s
        FROM (VALUES (1, 1), (2, 2), (3, 3)) t(id, p)
        DECIDE per (): s(INT)
        SUCH THAT SUM(p) + s <= 10 AND s <= 10
        MAXIMIZE s
        ORDER BY id
    """,
    )
    assert model.judge(result, clauses, _MAXIMIZE_S) == pytest.approx(
        model.solve(scope_solver, clauses, _MAXIMIZE_S), abs=ORACLE_GAP
    )


def test_query_wide_decision_beside_per_data_reducer(decidb_cli, scope_solver):
    """The same query-wide decision participates in every per class's reduced bound."""
    rows = [{"id": 1, "grp": "a", "p": 1}, {"id": 2, "grp": "a", "p": 2}, {"id": 3, "grp": "b", "p": 3}]
    model = ScopedModel(rows, [Decision("s", GLOBAL)])
    clauses = [
        Scoped(
            (Reduce("sum", lambda r: {CONSTANT: r["p"]}, by=("grp",)), _S),
            "<=",
            (lambda r: {CONSTANT: 10},),
            per=("grp",),
        ),
        _S_CAP,
    ]
    result = answer(
        decidb_cli,
        """
        SELECT id, grp, p, s
        FROM (VALUES (1, 'a', 1), (2, 'a', 2), (3, 'b', 3)) t(id, grp, p)
        DECIDE per (): s(INT)
        SUCH THAT per grp: sum(p) by (grp) + s <= 10 AND s <= 10
        MAXIMIZE s
        ORDER BY id
    """,
    )
    assert model.judge(result, clauses, _MAXIMIZE_S) == pytest.approx(
        model.solve(scope_solver, clauses, _MAXIMIZE_S), abs=ORACLE_GAP
    )


def test_row_scoped_decision_inside_reducer_remains_legal(decidb_cli, duckdb_conn, oracle_solver):
    """Row scope is legal when the reducer owns the row-to-one collapse."""
    rows, cols = decidb_cli.execute(
        """
        SELECT id, p, x
        FROM (VALUES (1, 1), (2, 2), (3, 3)) t(id, p)
        DECIDE x(INT)
        SUCH THAT SUM(p * x) <= 6 AND x <= 3
        MAXIMIZE SUM(x)
    """
    )
    data = duckdb_conn.execute("SELECT id, p FROM (VALUES (1, 1), (2, 2), (3, 3)) t(id, p)").fetchall()
    oracle_solver.create_model("row_scoped_inside_reducer")
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=3.0)
    oracle_solver.add_constraint({f"x_{i}": float(data[i][1]) for i in range(len(data))}, "<=", 6.0, name="sum_px")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(data))}, ObjSense.MAXIMIZE)
    judge_against_oracle(rows, cols, oracle_solver.solve(), by_data(data, ["x"]))


def test_row_scoped_decision_beside_data_reducer_answers(decidb_cli, scope_solver):
    """``SUM(p) + x <= 10`` is generated once per row (D30): each row's x is bounded by
    10 less the total of p."""
    rows = [{"id": 1, "p": 1}, {"id": 2, "p": 2}, {"id": 3, "p": 3}]
    model = ScopedModel(rows, [Decision("x")])
    clauses = [
        Scoped((Reduce("sum", lambda r: {CONSTANT: r["p"]}), lambda r: {"x": 1}), "<=", (lambda r: {CONSTANT: 10},))
    ]
    objective = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", lambda r: {"x": 1}),))
    result = answer(
        decidb_cli,
        """
        SELECT id, p, x
        FROM (VALUES (1, 1), (2, 2), (3, 3)) t(id, p)
        DECIDE x(INT)
        SUCH THAT SUM(p) + x <= 10
        MAXIMIZE SUM(x)
        ORDER BY id
    """,
    )
    assert model.judge(result, clauses, objective) == pytest.approx(
        model.solve(scope_solver, clauses, objective), abs=ORACLE_GAP
    )


def test_keyed_decision_beside_global_reducer_answers(decidb_cli, duckdb_conn, scope_solver):
    """``SUM(c.c_acctbal) + y <= 1e9`` with a decision per nation is generated once per row
    (D30): each row bounds its nation's y."""
    rows = [
        dict(zip(("c_custkey", "n_nationkey", "c_acctbal"), row))
        for row in duckdb_conn.execute(
            """
        SELECT c.c_custkey, n.n_nationkey, c.c_acctbal
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE c.c_custkey <= 20 ORDER BY c.c_custkey"""
        ).fetchall()
    ]
    model = ScopedModel(rows, [Decision("y", ("n_nationkey",))])
    y = lambda r: {"y": 1}  # noqa: E731
    clauses = [
        Scoped(
            (Reduce("sum", lambda r: {CONSTANT: float(r["c_acctbal"])}), y), "<=", (lambda r: {CONSTANT: 1000000000},)
        ),
        Scoped((y,), "<=", (lambda r: {CONSTANT: 10},)),
    ]
    objective = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", y),))
    result = answer(
        decidb_cli,
        """
        SELECT c.c_custkey, n.n_nationkey, y
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE c.c_custkey <= 20
        DECIDE per n: y(INT)
        SUCH THAT SUM(c.c_acctbal) + y <= 1000000000 AND y <= 10
        MAXIMIZE SUM(y)
        ORDER BY c.c_custkey
    """,
    )
    assert model.judge(result, clauses, objective) == pytest.approx(
        model.solve(scope_solver, clauses, objective), abs=ORACLE_GAP
    )


def test_row_varying_coefficient_on_query_wide_decision_beside_reducer_answers(decidb_cli, scope_solver):
    """``SUM(p) + p * s <= 100`` is generated once per row (D30): each row scales the one
    query-wide s by its own p, so the largest p binds."""
    rows = [{"id": 1, "p": 1}, {"id": 2, "p": 2}, {"id": 3, "p": 3}]
    model = ScopedModel(rows, [Decision("s", GLOBAL)])
    clauses = [
        Scoped(
            (Reduce("sum", lambda r: {CONSTANT: r["p"]}), lambda r: {"s": r["p"]}), "<=", (lambda r: {CONSTANT: 100},)
        )
    ]
    objective = ScopedObjective(ObjSense.MAXIMIZE, (lambda r: {"s": 1},))
    result = answer(
        decidb_cli,
        """
        SELECT id, p, s
        FROM (VALUES (1, 1), (2, 2), (3, 3)) t(id, p)
        DECIDE per (): s(INT)
        SUCH THAT SUM(p) + p * s <= 100
        MAXIMIZE s
        ORDER BY id
    """,
    )
    assert model.judge(result, clauses, objective) == pytest.approx(
        model.solve(scope_solver, clauses, objective), abs=ORACLE_GAP
    )


def test_scalar_subquery_beside_a_grouped_reducer_is_one_value(decidb_cli):
    """`per id: SUM(x) by (id) + m * (SELECT 2) <= 7`: the subquery is one value for the whole query, so it does not
    make the clause finer than its `by` key. Each id's class holds its own x plus twice the query-wide m."""
    rows = answer(
        decidb_cli,
        """
        SELECT id, x, m FROM (VALUES (1), (2), (3)) t(id)
        DECIDE x(INT), per (): m(INT)
        SUCH THAT x <= 5 AND m <= 3 AND per id: SUM(x) by (id) + m * (SELECT 2) <= 7
        MAXIMIZE SUM(x) + m
        ORDER BY id
    """,
    )
    judge_rows(
        rows,
        {"x0": range(6), "x1": range(6), "x2": range(6), "m": range(4)},
        lambda a: all(a[f"x{i}"] + 2 * a["m"] <= 7 for i in range(3)),
        lambda a: a["x0"] + a["x1"] + a["x2"] + a["m"],
    )
