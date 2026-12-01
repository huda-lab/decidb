"""Regression: per-row constraint with a constant/data-led LHS and a decision
variable on the RHS must be enforced.

Previously the LHS constant/data part was silently dropped in the multi-variable
per-row path, so `(10 - x) <= y` (meaning `x + y >= 10`) was treated as
`x + y >= 0`.

Cites: guide §3.
"""

import pytest
from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle
from testkit.oracle.model import ObjSense, VarType
from testkit.oracle.tolerance import SOLVER


def _xy_sums(rows, cols):
    xi, yi = cols.index("x"), cols.index("y")
    return [float(r[xi]) + float(r[yi]) for r in rows]


def _judged(rows, cols, duckdb_conn, oracle_solver, name, with_quantity):
    """DeciDB's `rows` against the oracle's model of `_Q`'s rows: REAL `x_i`, `y_i` of at least 0, `x_i + y_i` at least
    10 (or the row's `l_quantity`), and the least sum of every `x + y`."""
    columns = "l_orderkey, l_linenumber" + (", CAST(l_quantity AS DOUBLE)" if with_quantity else "")
    data = duckdb_conn.execute(
        f"SELECT {columns} FROM lineitem WHERE l_orderkey <= 2 ORDER BY l_orderkey, l_linenumber"
    ).fetchall()
    oracle_solver.create_model(name)
    for i, row in enumerate(data):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0)
        oracle_solver.add_variable(f"y_{i}", VarType.CONTINUOUS, lb=0.0)
        oracle_solver.add_constraint(
            {f"x_{i}": 1.0, f"y_{i}": 1.0}, ">=", row[2] if with_quantity else 10.0, name=f"r{i}"
        )
    oracle_solver.set_objective({f"{v}_{i}": 1.0 for i in range(len(data)) for v in "xy"}, ObjSense.MINIMIZE)
    judge_against_oracle(rows, cols, oracle_solver.solve(), by_data(data, ["x", "y"]))


_Q = """
    SELECT l_orderkey, l_linenumber, x, y
    FROM lineitem WHERE l_orderkey <= 2
    DECIDE x(REAL), y(REAL)
    SUCH THAT {cons}
    MINIMIZE SUM(x + y)
"""


def test_const_led_lhs_with_rhs_var_enforced(decidb_cli, duckdb_conn, oracle_solver):
    """(10 - x) <= y  ⇒  x + y >= 10 on every row (constant not dropped)."""
    rows, cols = decidb_cli.execute(_Q.format(cons="(10 - x) <= y"))
    assert all(s >= 10 - SOLVER for s in _xy_sums(rows, cols))
    _judged(rows, cols, duckdb_conn, oracle_solver, "const_led_lhs", with_quantity=False)


def test_const_led_matches_decide_led_form(decidb_cli, duckdb_conn, oracle_solver):
    """The data-led form matches its algebraic equivalent `x + y >= 10`."""
    a, ca = decidb_cli.execute(_Q.format(cons="(10 - x) <= y"))
    b, cb = decidb_cli.execute(_Q.format(cons="x + y >= 10"))
    # DeciDB against DeciDB: no oracle side, so not ORACLE_GAP
    assert sum(_xy_sums(a, ca)) == pytest.approx(sum(_xy_sums(b, cb)), abs=1e-4)
    for rows, cols in ((a, ca), (b, cb)):
        _judged(rows, cols, duckdb_conn, oracle_solver, "const_led_lhs", with_quantity=False)


def test_data_column_led_lhs_with_rhs_var_enforced(decidb_cli, duckdb_conn, oracle_solver):
    """LHS leads with a DATA column: (l_quantity - x) <= y ⇒ x + y >= l_quantity."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_quantity, x, y
        FROM lineitem WHERE l_orderkey <= 2
        DECIDE x(REAL), y(REAL)
        SUCH THAT (l_quantity - x) <= y
        MINIMIZE SUM(x + y)
    """
    rows, cols = decidb_cli.execute(sql)
    qi, xi, yi = cols.index("l_quantity"), cols.index("x"), cols.index("y")
    for r in rows:
        assert float(r[xi]) + float(r[yi]) >= float(r[qi]) - SOLVER
    _judged(rows, cols, duckdb_conn, oracle_solver, "data_column_led_lhs", with_quantity=True)
