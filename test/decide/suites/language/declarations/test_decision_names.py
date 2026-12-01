"""A decision's name must not resolve to a column of the input.

Cites: guide §2, stage 02."""

import pytest

from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle
from testkit.oracle.model import ObjSense, SolverStatus, VarType

DATA = "(VALUES (1, 10), (2, 20)) t(a, v)"


def test_decision_named_like_a_using_column(decidb_cli):
    decidb_cli.assert_error_at(
        """SELECT * FROM (VALUES (1, 10), (2, 20)) A(k, v) JOIN (VALUES (1, 5), (2, 6)) B(k, w) USING (k)
        DECIDE k(INT) SUCH THAT k <= 3 MAXIMIZE SUM(k)""",
        kind="Binder Error",
        at="k(INT)",
    )


@pytest.mark.parametrize(
    "decisions, where, at",
    [
        # The caret is at the decision in the WHERE clause, which a quoted `'x'` in the message would not show.
        ("x(INT)", "x > 1", "x > 1"),
        ("x(INT), y(INT)", "y > 1", "y > 1"),
        # A decision read by a subquery of the WHERE clause is a correlated column, which holds the location it was
        # written at.
        ("x(INT)", "(SELECT x) > 1", "x"),
    ],
    ids=["decision", "second-decision", "decision-in-correlated-subquery"],
)
def test_decision_in_where(decidb_cli, decisions, where, at):
    decidb_cli.assert_error_at(
        f"""SELECT * FROM {DATA} WHERE {where}
        DECIDE {decisions} SUCH THAT x <= 3 MAXIMIZE SUM(x)""",
        kind="Binder Error",
        at=at,
    )


def test_data_column_in_where_still_filters(decidb_cli, oracle_solver):
    rows, cols = decidb_cli.execute(
        f"""SELECT a, x FROM {DATA} WHERE v > 10
        DECIDE x(INT) SUCH THAT x <= 3 MAXIMIZE SUM(x)"""
    )
    # Only the row with v = 20 passes the WHERE.
    oracle_solver.create_model("data_column_in_where")
    oracle_solver.add_variable("x_0", VarType.INTEGER, lb=0.0, ub=3.0)
    oracle_solver.set_objective({"x_0": 1.0}, ObjSense.MAXIMIZE)
    judge_against_oracle(rows, cols, oracle_solver.solve(), by_data([(2,)], ["x"]))


def _helper_named_query(decision, coefficient, key):
    """A query whose ABS, reducer body and `per` key each give the optimizer a helper to name."""
    return (
        f'SELECT id, "{decision}" FROM (VALUES (1, 5.0, 1), (2, -3.0, 1), (3, 4.0, 2)) t(id, "{coefficient}", "{key}") '
        f'DECIDE "{decision}"(INT) SUCH THAT "{decision}" <= 3 AND "{decision}" >= -3 '
        f'AND per "{key}": SUM(ABS("{decision}")) <= 4 MAXIMIZE SUM("{decision}" * "{coefficient}")'
    )


@pytest.mark.parametrize("decision", ["__abs_aux_0__", "__null_guard__", "x__value_0__"])
def test_decision_name_like_a_helper_solves(decidb_cli, oracle_solver, decision):
    """A helper is found by its index, never by its name: a decision and the columns a clause reads may carry a
    helper's name, and the query solves as it does under any other names."""
    data = [(1, 5.0, 1), (2, -3.0, 1), (3, 4.0, 2)]  # (id, coefficient, key)
    oracle_solver.create_model("helper_named_decision")
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=-3.0, ub=3.0)
        oracle_solver.add_variable(f"a_{i}", VarType.INTEGER, lb=0.0, ub=3.0)  # a_i = |x_i|
        oracle_solver.add_constraint({f"a_{i}": 1.0, f"x_{i}": -1.0}, ">=", 0.0, name=f"abs_pos_{i}")
        oracle_solver.add_constraint({f"a_{i}": 1.0, f"x_{i}": 1.0}, ">=", 0.0, name=f"abs_neg_{i}")
    # `per key:` with no `by` makes one instance per key class, each reading every row: one sum over all three.
    oracle_solver.add_constraint({f"a_{i}": 1.0 for i in range(len(data))}, "<=", 4.0, name="abs_sum")
    oracle_solver.set_objective({f"x_{i}": row[1] for i, row in enumerate(data)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    for name, query in (
        ("x", _helper_named_query("x", "c", "k")),
        (decision, _helper_named_query(decision, "__body_0__", "__value_0__")),
    ):
        rows, cols = decidb_cli.execute(query)
        judge_against_oracle(rows, cols, result, by_data([(row[0],) for row in data], [name], template="x_{i}"))


_NOT_FOUND = 'Referenced table "decide_variables" not found'


@pytest.mark.parametrize(
    "sql, at, word",
    [
        (
            f"SELECT a, x FROM {DATA} DECIDE x(INT) SUCH THAT x <= 2 AND decide_variables.x <= 3 MAXIMIZE SUM(x)",
            "decide_variables.x <= 3",
            _NOT_FOUND,
        ),
        (
            f"SELECT a, x FROM {DATA} DECIDE x(INT) SUCH THAT x <= 2 AND decide_variables.w <= 3 MAXIMIZE SUM(x)",
            "decide_variables.w <= 3",
            _NOT_FOUND,
        ),
        (
            f"SELECT a, x FROM {DATA} DECIDE x(INT) SUCH THAT x <= 2 MAXIMIZE SUM(decide_variables.x)",
            "decide_variables.x",
            _NOT_FOUND,
        ),
        (
            f"SELECT a, x FROM {DATA} DECIDE x(INT) SUCH THAT x <= 2 MAXIMIZE SUM(x) ORDER BY decide_variables.x",
            "decide_variables.x",
            _NOT_FOUND,
        ),
        (
            f"SELECT decide_variables.* FROM {DATA} DECIDE x(INT) SUCH THAT x <= 2 MAXIMIZE SUM(x)",
            "decide_variables",
            _NOT_FOUND,
        ),
        (
            f"SELECT * EXCLUDE (decide_variables.x) FROM {DATA} DECIDE x(INT) SUCH THAT x <= 2 MAXIMIZE SUM(x)",
            "decide_variables.x",
            'Column "decide_variables.x" in EXCLUDE list not found',
        ),
        # The query's own relation named decide_variables has no column x.
        (
            "SELECT a, x FROM (VALUES (1), (2)) decide_variables(a) DECIDE x(INT) "
            "SUCH THAT x <= 2 AND decide_variables.x <= 3 MAXIMIZE SUM(x)",
            "decide_variables.x <= 3",
            'Values list "decide_variables" does not have a column named "x"',
        ),
    ],
    ids=["clause-decision", "clause-unknown-column", "objective", "order-by", "star", "exclude", "own-relation"],
)
def test_decide_variables_is_no_table_of_the_query(decidb_cli, sql, at, word):
    """Only a decision's bare name references it: `decide_variables.<column>` names a relation the query must have, in
    any clause, and the query's own relation of that name has only its own columns."""
    decidb_cli.assert_error_at(sql, kind="Binder Error", at=at, word=word)


def test_a_relation_named_decide_variables_answers(decidb_cli, oracle_solver):
    """A relation the query names `decide_variables` is the query's own: its columns are read through that name."""
    data = [(1, 1), (2, 2)]
    rows, cols = decidb_cli.execute(
        "SELECT decide_variables.a, x FROM (VALUES (1), (2)) decide_variables(a) DECIDE x(INT) "
        "SUCH THAT x >= 0 AND x <= decide_variables.a MAXIMIZE SUM(x)"
    )
    oracle_solver.create_model("relation_named_decide_variables")
    for i, (_, a) in enumerate(data):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=float(a))
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(data))}, ObjSense.MAXIMIZE)
    judge_against_oracle(rows, cols, oracle_solver.solve(), by_data(data, ["x"]))
