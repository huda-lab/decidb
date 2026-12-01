"""Tests for table-qualified data columns inside SUCH THAT / MAXIMIZE.

A `Symbolic` symbol carries only a name, so a qualified column reference used as
a coefficient used to come back out of the symbolic round trip as a bare
`ColumnRefExpression(GetColumnName())` — the qualifier was dropped, and any query
whose FROM had two tables sharing that column name was rejected with a misleading
"Ambiguous reference to column name" error naming the exact syntax the user had
written. `SymbolicTranslationContext::column_map` now keys the symbol by the full
dotted path and restores the original reference by copy.

TPC-H prefixes every column with its table, so the collision is produced here by
self-joining `nation`: `n1` and `n2` both expose `n_nationkey`.

Cites: guide §3, guide §4.
"""

from testkit.oracle.model import VarType, ObjSense, SolverStatus
from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle


# Nations sharing a region with nation 1 (ARGENTINA, AMERICA). `n2` is pinned to
# a single row, so `n2.n_nationkey` is the constant 1 on every join row while
# `n1.n_nationkey` varies — the two columns therefore disagree, and a query that
# silently used the wrong one would produce a different optimum.
_ROWS_SQL = """
    SELECT CAST(n1.n_nationkey AS BIGINT), CAST(n2.n_nationkey AS BIGINT)
    FROM nation n1 JOIN nation n2 ON n1.n_regionkey = n2.n_regionkey
    WHERE n2.n_nationkey = 1
    ORDER BY n1.n_nationkey
"""


def test_qualified_column_distinguishes_self_join_sides(decidb_cli, duckdb_conn, oracle_solver):
    """Qualified coefficients bind, and each clause uses its own side of the join.

    The constraint reads `n2.n_nationkey` (constant 1, so it caps the count at 3)
    and the objective reads `n1.n_nationkey` (varying, so it ranks the rows).
    Using `n1` in the constraint instead would cap by nationkey sum, admitting a
    different row set.
    """
    sql = """
        SELECT n1.n_nationkey, x
        FROM nation n1 JOIN nation n2 ON n1.n_regionkey = n2.n_regionkey
        WHERE n2.n_nationkey = 1
        DECIDE x(BOOL)
        SUCH THAT SUM(x * n2.n_nationkey) <= 3
        MAXIMIZE SUM(x * n1.n_nationkey)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(_ROWS_SQL).fetchall()

    oracle_solver.create_model("qualified_column_self_join")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # SUM(x * n2.n_nationkey) <= 3, with n2.n_nationkey == 1 on every row
    oracle_solver.add_constraint(
        {vnames[i]: float(data[i][1]) for i in range(len(data))},
        "<=",
        3.0,
        name="count_cap",
    )
    # MAXIMIZE SUM(x * n1.n_nationkey)
    oracle_solver.set_objective(
        {vnames[i]: float(data[i][0]) for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    judge_against_oracle(decidb_result, decidb_cols, result, by_data(data, ["x"]))


def test_qualified_column_in_objective_only(decidb_cli, duckdb_conn, oracle_solver):
    """A qualified coefficient in the objective alone still binds.

    Guards qualified-name resolution in the objective independently of the
    constraint path: the objective is the only place the ambiguous name appears.
    """
    sql = """
        SELECT n1.n_nationkey, x
        FROM nation n1 JOIN nation n2 ON n1.n_regionkey = n2.n_regionkey
        WHERE n2.n_nationkey = 1
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 2
        MAXIMIZE SUM(x * n1.n_nationkey)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(_ROWS_SQL).fetchall()
    oracle_solver.create_model("qualified_column_objective_only")
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i in range(len(data))}, "<=", 2.0, name="count_cap")
    # MAXIMIZE SUM(x * n1.n_nationkey)
    oracle_solver.set_objective({f"x_{i}": float(row[0]) for i, row in enumerate(data)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(decidb_result, decidb_cols, result, by_data(data, ["x"]))


def test_qualified_decide_variable_with_qualified_column(decidb_cli, duckdb_conn, oracle_solver):
    """A keyed (`per n1:`) DECIDE variable and a qualified coefficient in one query.

    DECIDE variables are canonicalized to their unqualified name (the form
    `bind_select_node.cpp` always registers) rather than routed through
    `column_map`, so `keep` must stay a single symbol while `n1.n_nationkey`
    keeps its qualifier.
    """
    sql = """
        SELECT n1.n_nationkey, keep
        FROM nation n1 JOIN nation n2 ON n1.n_regionkey = n2.n_regionkey
        WHERE n2.n_nationkey = 1
        DECIDE per n1: keep(BOOL)
        SUCH THAT SUM(keep * n2.n_nationkey) <= 2
        MAXIMIZE SUM(keep * n1.n_nationkey)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    # `n2` is pinned to one row, so each `n1` is one join row and `keep` one decision per row.
    data = duckdb_conn.execute(_ROWS_SQL).fetchall()
    oracle_solver.create_model("qualified_keyed_decision")
    for i in range(len(data)):
        oracle_solver.add_variable(f"keep_{i}", VarType.BINARY)
    # SUM(keep * n2.n_nationkey) <= 2
    oracle_solver.add_constraint({f"keep_{i}": float(row[1]) for i, row in enumerate(data)}, "<=", 2.0, name="cap")
    # MAXIMIZE SUM(keep * n1.n_nationkey)
    oracle_solver.set_objective({f"keep_{i}": float(row[0]) for i, row in enumerate(data)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(decidb_result, decidb_cols, result, by_data(data, ["keep"]))
