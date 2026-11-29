"""Tests for WHEN clause on per-row constraints.

Covers:
  - Force zero: when condition: x <= 0 (block selection of matching rows)
  - Force select: when condition: x = 1 (require matching rows)
  - Boundary: all rows match (equivalent to unconditional per-row)
  - test_when_row_real: REAL variable (no implicit [0,1] cap) + WHEN
    per-row — continuous skip-constraint path
"""

from testkit.oracle.model import VarType, ObjSense
from testkit.judge.answer import compare_solutions
import pytest
from testkit.cases.case import RawCase
from testkit.cases.engine import run


def test_when_row_force_zero(decidb_cli, duckdb_conn, oracle_solver):
    """Block non-returned items: when returnflag='N': x <= 0, plus capacity."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'N': x <= 0
            AND SUM(x * l_quantity) <= 100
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
        FROM lineitem WHERE l_orderkey < 100
    """
    ).fetchall()

    oracle_solver.create_model("when_perrow_zero")
    vnames = [f"x_{i}" for i in range(len(data))]
    for i, row in enumerate(data):
        if row[4] == 'N':
            # WHEN matches: x <= 0 → fix at 0
            oracle_solver.add_variable(vnames[i], VarType.BINARY, lb=0.0, ub=0.0)
        else:
            oracle_solver.add_variable(vnames[i], VarType.BINARY)

    # Aggregate constraint applies to all rows
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        100.0,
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


def test_when_row_force_select(decidb_cli, duckdb_conn, oracle_solver):
    """Force selection of high-discount items: when discount >= 0.09: x = 1."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_discount, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_discount >= 0.09: x = 1
            AND SUM(x * l_quantity) <= 5000
        MAXIMIZE SUM(x * l_extendedprice)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               CAST(l_discount AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 100
    """
    ).fetchall()

    oracle_solver.create_model("when_perrow_select")
    vnames = [f"x_{i}" for i in range(len(data))]
    for i, row in enumerate(data):
        if row[4] >= 0.09:
            # WHEN matches: x = 1 → fix at 1
            oracle_solver.add_variable(vnames[i], VarType.BINARY, lb=1.0, ub=1.0)
        else:
            oracle_solver.add_variable(vnames[i], VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        5000.0,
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


def test_when_row_all_match(decidb_cli, duckdb_conn, oracle_solver):
    """WHEN matches all rows — equivalent to unconditional per-row bound."""
    sql = """
        SELECT ps_partkey, ps_availqty, x
        FROM partsupp
        WHERE ps_partkey < 20
        DECIDE x(INT)
        SUCH THAT when ps_availqty > 0: x <= 3
            AND SUM(x) <= 50
        MAXIMIZE SUM(x * ps_availqty)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(ps_partkey AS BIGINT),
               CAST(ps_availqty AS DOUBLE)
        FROM partsupp WHERE ps_partkey < 20
    """
    ).fetchall()

    oracle_solver.create_model("when_perrow_all")
    vnames = [f"x_{i}" for i in range(len(data))]
    for i, row in enumerate(data):
        # All ps_availqty > 0 in TPC-H → all match → x <= 3 for every row
        if row[1] > 0:
            oracle_solver.add_variable(vnames[i], VarType.INTEGER, lb=0.0, ub=3.0)
        else:
            oracle_solver.add_variable(vnames[i], VarType.INTEGER)

    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        50.0,
        name="total_limit",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("ps_availqty")])},
    )


def test_when_row_real(decidb_cli, duckdb_conn, oracle_solver):
    """Per-row WHEN bound with(REAL) — continuous skip-constraint path.

    All existing per-row WHEN tests use BOOLEAN or INTEGER variables, both
    of which have implicit or defaulted upper bounds. REAL variables have
    no implicit cap, so the code path that decides "WHEN false → skip the
    per-row constraint" for continuous variables is untested. If the
    skip-path left a stale or default bound in place on non-matching rows,
    the aggregate cap could no longer pick a high-priced uncapped row to
    concentrate mass on.

    The test caps 'N' rows at x <= 10 via WHEN while leaving non-'N' rows
    uncapped per-row. The aggregate ``SUM(x) <= 30`` is the only cap on
    non-'N' rows, so the optimum loads 30 units onto the highest-priced
    non-'N' row.
    """
    sql = """
        SELECT l_orderkey, l_linenumber, l_returnflag, l_extendedprice,
               ROUND(x, 6) AS x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT when l_returnflag = 'N': x <= 10
            AND SUM(x) <= 30
        MAXIMIZE SUM(x * l_extendedprice)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               l_returnflag,
               CAST(l_extendedprice AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """
    ).fetchall()

    oracle_solver.create_model("when_perrow_real")
    vnames = [f"x_{i}" for i in range(len(data))]
    for i, row in enumerate(data):
        if row[2] == 'N':
            oracle_solver.add_variable(vnames[i], VarType.CONTINUOUS, lb=0.0, ub=10.0)
        else:
            # Non-matching rows inherit only the aggregate cap — no per-row ub.
            oracle_solver.add_variable(vnames[i], VarType.CONTINUOUS, lb=0.0)

    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        30.0,
        name="aggregate_cap",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][3] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    price_idx = decidb_cols.index("l_extendedprice")
    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[price_idx])},
    )


def _model_when_row_force_zero(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for i, row in enumerate(data):
        if row[4] == 'N':
            # WHEN matches: x <= 0 → fix at 0
            oracle_solver.add_variable(vnames[i], VarType.BINARY, lb=0.0, ub=0.0)
        else:
            oracle_solver.add_variable(vnames[i], VarType.BINARY)

    # Aggregate constraint applies to all rows
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        100.0,
        name="capacity",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_when_row_force_select(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for i, row in enumerate(data):
        if row[4] >= 0.09:
            # WHEN matches: x = 1 → fix at 1
            oracle_solver.add_variable(vnames[i], VarType.BINARY, lb=1.0, ub=1.0)
        else:
            oracle_solver.add_variable(vnames[i], VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        5000.0,
        name="capacity",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_when_row_all_match(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for i, row in enumerate(data):
        # All ps_availqty > 0 in TPC-H → all match → x <= 3 for every row
        if row[1] > 0:
            oracle_solver.add_variable(vnames[i], VarType.INTEGER, lb=0.0, ub=3.0)
        else:
            oracle_solver.add_variable(vnames[i], VarType.INTEGER)

    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        50.0,
        name="total_limit",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_when_row_real(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for i, row in enumerate(data):
        if row[2] == 'N':
            oracle_solver.add_variable(vnames[i], VarType.CONTINUOUS, lb=0.0, ub=10.0)
        else:
            # Non-matching rows inherit only the aggregate cap — no per-row ub.
            oracle_solver.add_variable(vnames[i], VarType.CONTINUOUS, lb=0.0)

    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        30.0,
        name="aggregate_cap",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][3] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _coeff_when_row_real(decidb_cols):
    price_idx = decidb_cols.index("l_extendedprice")
    return lambda row: {"x": float(row[price_idx])}


CASES = [
    # Block non-returned items: when returnflag='N': x <= 0, plus capacity.
    RawCase(
        "test_when_row_force_zero",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'N': x <= 0
            AND SUM(x * l_quantity) <= 100
        MAXIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               l_returnflag
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_perrow_zero",
        model=_model_when_row_force_zero,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # Force selection of high-discount items: when discount >= 0.09: x = 1.
    RawCase(
        "test_when_row_force_select",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_discount, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_discount >= 0.09: x = 1
            AND SUM(x * l_quantity) <= 5000
        MAXIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               CAST(l_discount AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_perrow_select",
        model=_model_when_row_force_select,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # WHEN matches all rows — equivalent to unconditional per-row bound.
    RawCase(
        "test_when_row_all_match",
        sql="""
        SELECT ps_partkey, ps_availqty, x
        FROM partsupp
        WHERE ps_partkey < 20
        DECIDE x(INT)
        SUCH THAT when ps_availqty > 0: x <= 3
            AND SUM(x) <= 50
        MAXIMIZE SUM(x * ps_availqty)
    """,
        data_sql="""
        SELECT CAST(ps_partkey AS BIGINT),
               CAST(ps_availqty AS DOUBLE)
        FROM partsupp WHERE ps_partkey < 20
    """,
        label="when_perrow_all",
        model=_model_when_row_all_match,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("ps_availqty")])},
    ),
    # Per-row WHEN bound with(REAL) — continuous skip-constraint path.
    #
    # All existing per-row WHEN tests use BOOLEAN or INTEGER variables, both
    # of which have implicit or defaulted upper bounds. REAL variables have
    # no implicit cap, so the code path that decides "WHEN false → skip the
    # per-row constraint" for continuous variables is untested. If the
    # skip-path left a stale or default bound in place on non-matching rows,
    # the aggregate cap could no longer pick a high-priced uncapped row to
    # concentrate mass on.
    #
    # The test caps 'N' rows at x <= 10 via WHEN while leaving non-'N' rows
    # uncapped per-row. The aggregate ``SUM(x) <= 30`` is the only cap on
    # non-'N' rows, so the optimum loads 30 units onto the highest-priced
    # non-'N' row.
    RawCase(
        "test_when_row_real",
        sql="""
        SELECT l_orderkey, l_linenumber, l_returnflag, l_extendedprice,
               ROUND(x, 6) AS x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(REAL)
        SUCH THAT when l_returnflag = 'N': x <= 10
            AND SUM(x) <= 30
        MAXIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               l_returnflag,
               CAST(l_extendedprice AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """,
        label="when_perrow_real",
        model=_model_when_row_real,
        coeff=_coeff_when_row_real,
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
