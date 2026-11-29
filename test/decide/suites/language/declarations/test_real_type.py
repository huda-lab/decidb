"""Tests for REAL (continuous) decision variables.

Covers:
  - test_real_basic: simple LP with DECIDE x(REAL)
  - test_real_with_bounds: REAL variable with explicit upper bound
  - test_real_mixed: mixed BOOLEAN + REAL variables
  - test_real_with_when: REAL variable + WHEN conditional
  - test_real_with_per: REAL variable + `per` grouping
  - test_real_minimize: REAL variable with MINIMIZE (coefficient-sign path)
"""

from testkit.oracle.model import VarType, ObjSense, SolverStatus
from testkit.judge.answer import compare_solutions
from testkit.oracle.tolerance import ORACLE_GAP
import pytest
from testkit.cases.case import RawCase
from testkit.cases.engine import run


def test_real_basic(decidb_cli, duckdb_conn, oracle_solver):
    """Continuous variable: maximize weighted sum with aggregate constraint."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(REAL)
        SUCH THAT SUM(x * l_quantity) <= 500
        MAXIMIZE SUM(x * l_extendedprice)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 100
    """
    ).fetchall()

    oracle_solver.create_model("real_basic")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        500.0,
        name="capacity",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    )


def test_real_with_bounds(decidb_cli, duckdb_conn, oracle_solver):
    """REAL variable with explicit upper bound constraint x <= 5."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT x <= 5
            AND SUM(x * l_extendedprice) <= 50000
        MAXIMIZE SUM(x * l_extendedprice)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """
    ).fetchall()

    oracle_solver.create_model("real_with_bounds")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0, ub=5.0)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][2] for i in range(len(data))},
        "<=",
        50000.0,
        name="budget",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    )


def test_real_mixed(decidb_cli, duckdb_conn, oracle_solver):
    """Mixed BOOLEAN + REAL variables in same query."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, s, w
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE s(BOOL), w(REAL)
        SUCH THAT SUM(s * l_quantity) <= 50
            AND w <= 10
        MAXIMIZE SUM(s * l_extendedprice + w * l_quantity)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """
    ).fetchall()

    oracle_solver.create_model("real_mixed")
    snames = [f"s_{i}" for i in range(len(data))]
    wnames = [f"w_{i}" for i in range(len(data))]
    for sn in snames:
        oracle_solver.add_variable(sn, VarType.BINARY)
    for wn in wnames:
        oracle_solver.add_variable(wn, VarType.CONTINUOUS, lb=0.0, ub=10.0)

    oracle_solver.add_constraint(
        {snames[i]: data[i][3] for i in range(len(data))},
        "<=",
        50.0,
        name="capacity",
    )
    obj = {}
    for i in range(len(data)):
        obj[snames[i]] = data[i][2]  # s * extendedprice
        obj[wnames[i]] = data[i][3]  # w * quantity
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["s", "w"],
        coeff_fn=lambda row: {
            "s": float(row[decidb_cols.index("l_extendedprice")]),
            "w": float(row[decidb_cols.index("l_quantity")]),
        },
    )


def test_real_with_when(decidb_cli, duckdb_conn, oracle_solver):
    """REAL variable with WHEN conditional on constraint."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, l_returnflag, x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 100
            AND x <= 10
        MAXIMIZE SUM(x * l_extendedprice)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               l_returnflag
        FROM lineitem WHERE l_orderkey <= 5
    """
    ).fetchall()

    oracle_solver.create_model("real_with_when")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0, ub=10.0)

    # WHEN l_returnflag = 'R': only those rows participate in the constraint
    r_rows = {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'}
    if r_rows:
        oracle_solver.add_constraint(r_rows, "<=", 100.0, name="when_capacity")

    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    )


def test_real_minimize(decidb_cli, duckdb_conn, oracle_solver):
    """REAL variable with MINIMIZE — exercises the coefficient-sign path distinct
    from MAXIMIZE (negation happens at the solver boundary or in the objective
    builder). Constraint SUM(x) >= 10 forces a non-zero optimum; MINIMIZE picks
    the smallest-cost row to carry the load."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, ROUND(x, 4) AS x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT x <= 100 AND SUM(x) >= 10
        MINIMIZE SUM(x * l_extendedprice)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """
    ).fetchall()

    oracle_solver.create_model("real_minimize")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0, ub=100.0)

    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        ">=",
        10.0,
        name="floor",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MINIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    )


def test_real_fractional_readback(decidb_cli, oracle_solver):
    """Force a genuinely non-integer REAL optimum and confirm the readback
    path preserves the fractional value.

    ``SUM(x) = 10.5`` cannot be satisfied by all-integer variables (the sum of
    three nonnegative integers is an integer). At least one row must come
    back with a non-integer value. If the readback path in
    ``physical_decide.cpp`` silently truncated or rounded DOUBLE outputs,
    the sum of returned values would no longer equal 10.5.
    """
    sql = """
        WITH data AS (
            SELECT 1 AS id UNION ALL SELECT 2 UNION ALL SELECT 3
        )
        SELECT id, ROUND(x, 6) AS x FROM data
        DECIDE x(REAL)
        SUCH THAT x <= 5 AND SUM(x) = 10.5
        MAXIMIZE SUM(x)
    """
    decidb_rows, decidb_cols = decidb_cli.execute(sql)
    assert len(decidb_rows) == 3

    n = 3
    oracle_solver.create_model("real_fractional_readback")
    vnames = [f"x_{i}" for i in range(n)]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0, ub=5.0)
    oracle_solver.add_constraint(
        {vn: 1.0 for vn in vnames},
        "=",
        10.5,
        name="sum_fractional",
    )
    oracle_solver.set_objective(
        {vn: 1.0 for vn in vnames},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL

    x_idx = decidb_cols.index("x")
    decidb_sum = sum(float(r[x_idx]) for r in decidb_rows)
    # DeciDB against a literal: no oracle side, so not ORACLE_GAP
    assert abs(decidb_sum - 10.5) <= 1e-4, f"Readback lost fractional precision: SUM(x)={decidb_sum}, expected 10.5"
    assert (
        abs(decidb_sum - result.objective_value) <= ORACLE_GAP
    ), f"Objective mismatch: DeciDB={decidb_sum}, Oracle={result.objective_value}"
    # Structural check: at least one value must be genuinely fractional.
    # a separation margin: no oracle side, so not ORACLE_GAP
    has_fractional = any(abs(float(r[x_idx]) - round(float(r[x_idx]))) > 1e-4 for r in decidb_rows)
    assert has_fractional, f"No fractional value in readback; got x={[r[x_idx] for r in decidb_rows]}"


def test_real_with_per(decidb_cli, duckdb_conn, oracle_solver):
    """REAL variable with `per` grouping constraint."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT per l_orderkey: sum(x * l_quantity) by (l_orderkey) <= 50
        MAXIMIZE SUM(x * l_extendedprice)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """
    ).fetchall()

    # Group by l_orderkey for `per` constraint
    groups = {}
    for i, row in enumerate(data):
        groups.setdefault(row[0], []).append(i)

    oracle_solver.create_model("real_with_per")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0)

    for orderkey, row_indices in groups.items():
        oracle_solver.add_constraint(
            {vnames[i]: data[i][3] for i in row_indices},
            "<=",
            50.0,
            name=f"per_{orderkey}",
        )

    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    )


def _model_real_basic(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        500.0,
        name="capacity",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_real_with_bounds(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0, ub=5.0)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][2] for i in range(len(data))},
        "<=",
        50000.0,
        name="budget",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_real_mixed(oracle_solver, data):
    snames = [f"s_{i}" for i in range(len(data))]
    wnames = [f"w_{i}" for i in range(len(data))]
    for sn in snames:
        oracle_solver.add_variable(sn, VarType.BINARY)
    for wn in wnames:
        oracle_solver.add_variable(wn, VarType.CONTINUOUS, lb=0.0, ub=10.0)

    oracle_solver.add_constraint(
        {snames[i]: data[i][3] for i in range(len(data))},
        "<=",
        50.0,
        name="capacity",
    )
    obj = {}
    for i in range(len(data)):
        obj[snames[i]] = data[i][2]  # s * extendedprice
        obj[wnames[i]] = data[i][3]  # w * quantity
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)


def _model_real_with_when(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0, ub=10.0)

    # WHEN l_returnflag = 'R': only those rows participate in the constraint
    r_rows = {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'}
    if r_rows:
        oracle_solver.add_constraint(r_rows, "<=", 100.0, name="when_capacity")

    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_real_minimize(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0, ub=100.0)

    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        ">=",
        10.0,
        name="floor",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MINIMIZE,
    )


def _model_real_with_per(oracle_solver, data):
    # Group by l_orderkey for `per` constraint
    groups = {}
    for i, row in enumerate(data):
        groups.setdefault(row[0], []).append(i)

    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.CONTINUOUS, lb=0.0)

    for orderkey, row_indices in groups.items():
        oracle_solver.add_constraint(
            {vnames[i]: data[i][3] for i in row_indices},
            "<=",
            50.0,
            name=f"per_{orderkey}",
        )

    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


CASES = [
    # Continuous variable: maximize weighted sum with aggregate constraint.
    RawCase(
        "test_real_basic",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(REAL)
        SUCH THAT SUM(x * l_quantity) <= 500
        MAXIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="real_basic",
        model=_model_real_basic,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # REAL variable with explicit upper bound constraint x <= 5.
    RawCase(
        "test_real_with_bounds",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT x <= 5
            AND SUM(x * l_extendedprice) <= 50000
        MAXIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """,
        label="real_with_bounds",
        model=_model_real_with_bounds,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # Mixed BOOLEAN + REAL variables in same query.
    RawCase(
        "test_real_mixed",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, s, w
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE s(BOOL), w(REAL)
        SUCH THAT SUM(s * l_quantity) <= 50
            AND w <= 10
        MAXIMIZE SUM(s * l_extendedprice + w * l_quantity)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """,
        label="real_mixed",
        model=_model_real_mixed,
        coeff=lambda decidb_cols: lambda row: {
            "s": float(row[decidb_cols.index("l_extendedprice")]),
            "w": float(row[decidb_cols.index("l_quantity")]),
        },
        decisions=("s", "w"),
    ),
    # REAL variable with WHEN conditional on constraint.
    RawCase(
        "test_real_with_when",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, l_returnflag, x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 100
            AND x <= 10
        MAXIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               l_returnflag
        FROM lineitem WHERE l_orderkey <= 5
    """,
        label="real_with_when",
        model=_model_real_with_when,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # REAL variable with MINIMIZE — exercises the coefficient-sign path distinct
    # from MAXIMIZE (negation happens at the solver boundary or in the objective
    # builder). Constraint SUM(x) >= 10 forces a non-zero optimum; MINIMIZE picks
    # the smallest-cost row to carry the load.
    RawCase(
        "test_real_minimize",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, ROUND(x, 4) AS x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT x <= 100 AND SUM(x) >= 10
        MINIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """,
        label="real_minimize",
        model=_model_real_minimize,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # REAL variable with `per` grouping constraint.
    RawCase(
        "test_real_with_per",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT per l_orderkey: sum(x * l_quantity) by (l_orderkey) <= 50
        MAXIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """,
        label="real_with_per",
        model=_model_real_with_per,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
