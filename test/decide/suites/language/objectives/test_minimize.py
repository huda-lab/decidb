"""Tests for MINIMIZE objective.

Covers:
  - q09_minimize_cost: minimize supplier acctbal selection
  - min_cost_supplier: minimize supply cost to meet demand
"""

from testkit.oracle.model import VarType, ObjSense
from testkit.judge.answer import compare_solutions
import pytest
from testkit.cases.case import RawCase
from testkit.cases.engine import run


def test_q09_minimize_cost(decidb_cli, duckdb_conn, oracle_solver):
    """Minimize cost: select >= 10 suppliers, minimize total acctbal."""
    # Uses nationkey <= 5 to ensure enough suppliers (20) for the >= 10 constraint.
    # The original query used nationkey = 5, but that only has 3 suppliers at SF-0.01.
    sql = """
        SELECT s_suppkey, s_acctbal, x
        FROM supplier
        WHERE s_nationkey <= 5
        DECIDE x(BOOL)
        SUCH THAT SUM(x) >= 10
        MINIMIZE SUM(x * s_acctbal)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(s_suppkey AS BIGINT),
               CAST(s_acctbal AS DOUBLE)
        FROM supplier WHERE s_nationkey <= 5
    """
    ).fetchall()

    oracle_solver.create_model("q09_minimize")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # SUM(x) >= 10
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        ">=",
        10.0,
        name="min_count",
    )
    # MINIMIZE SUM(x * s_acctbal)
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(len(data))},
        ObjSense.MINIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("s_acctbal")])},
    )


def test_min_cost_supplier(decidb_cli, duckdb_conn, oracle_solver):
    """Minimize supply cost: need >= 1000 total availqty."""
    sql = """
        SELECT x, ps_partkey, ps_suppkey, ps_supplycost, ps_availqty
        FROM partsupp
        WHERE ps_partkey <= 50
        DECIDE x(BOOL)
        SUCH THAT SUM(x * ps_availqty) >= 1000
        MINIMIZE SUM(x * ps_supplycost)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(ps_partkey AS BIGINT),
               CAST(ps_suppkey AS BIGINT),
               CAST(ps_supplycost AS DOUBLE),
               CAST(ps_availqty AS DOUBLE)
        FROM partsupp WHERE ps_partkey <= 50
    """
    ).fetchall()

    oracle_solver.create_model("min_cost_supplier")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # SUM(x * availqty) >= 1000
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        ">=",
        1000.0,
        name="demand",
    )
    # MINIMIZE SUM(x * supplycost)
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
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("ps_supplycost")])},
    )


def test_minimize_count(decidb_cli, duckdb_conn, oracle_solver):
    """MINIMIZE SUM(x) — select fewest items meeting a threshold."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_extendedprice) >= 50000
        MINIMIZE SUM(x)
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

    oracle_solver.create_model("minimize_count")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ">=",
        50000.0,
        name="min_value",
    )
    oracle_solver.set_objective(
        {vnames[i]: 1.0 for i in range(len(data))},
        ObjSense.MINIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": 1.0},
    )


def _model_q09_minimize_cost(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # SUM(x) >= 10
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        ">=",
        10.0,
        name="min_count",
    )
    # MINIMIZE SUM(x * s_acctbal)
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(len(data))},
        ObjSense.MINIMIZE,
    )


def _model_min_cost_supplier(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # SUM(x * availqty) >= 1000
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        ">=",
        1000.0,
        name="demand",
    )
    # MINIMIZE SUM(x * supplycost)
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MINIMIZE,
    )


def _model_minimize_count(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ">=",
        50000.0,
        name="min_value",
    )
    oracle_solver.set_objective(
        {vnames[i]: 1.0 for i in range(len(data))},
        ObjSense.MINIMIZE,
    )


CASES = [
    # Minimize cost: select >= 10 suppliers, minimize total acctbal.
    # Uses nationkey <= 5 to ensure enough suppliers (20) for the >= 10 constraint.
    # The original query used nationkey = 5, but that only has 3 suppliers at SF-0.01.
    RawCase(
        "test_q09_minimize_cost",
        sql="""
        SELECT s_suppkey, s_acctbal, x
        FROM supplier
        WHERE s_nationkey <= 5
        DECIDE x(BOOL)
        SUCH THAT SUM(x) >= 10
        MINIMIZE SUM(x * s_acctbal)
    """,
        data_sql="""
        SELECT CAST(s_suppkey AS BIGINT),
               CAST(s_acctbal AS DOUBLE)
        FROM supplier WHERE s_nationkey <= 5
    """,
        label="q09_minimize",
        model=_model_q09_minimize_cost,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("s_acctbal")])},
    ),
    # Minimize supply cost: need >= 1000 total availqty.
    RawCase(
        "test_min_cost_supplier",
        sql="""
        SELECT x, ps_partkey, ps_suppkey, ps_supplycost, ps_availqty
        FROM partsupp
        WHERE ps_partkey <= 50
        DECIDE x(BOOL)
        SUCH THAT SUM(x * ps_availqty) >= 1000
        MINIMIZE SUM(x * ps_supplycost)
    """,
        data_sql="""
        SELECT CAST(ps_partkey AS BIGINT),
               CAST(ps_suppkey AS BIGINT),
               CAST(ps_supplycost AS DOUBLE),
               CAST(ps_availqty AS DOUBLE)
        FROM partsupp WHERE ps_partkey <= 50
    """,
        label="min_cost_supplier",
        model=_model_min_cost_supplier,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("ps_supplycost")])},
    ),
    # MINIMIZE SUM(x) — select fewest items meeting a threshold.
    RawCase(
        "test_minimize_count",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_extendedprice) >= 50000
        MINIMIZE SUM(x)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="minimize_count",
        model=_model_minimize_count,
        coeff=lambda decidb_cols: lambda row: {"x": 1.0},
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
