"""Tests for complex coefficient arithmetic in objectives/constraints.

Covers:
  - q03_complex_coeffs: SUM(x * (price * (1 - discount) * (1 + tax)))
"""

from testkit.oracle.model import VarType, ObjSense
from testkit.judge.answer import compare_solutions
import pytest
from testkit.cases.case import RawCase
from testkit.cases.engine import run


def test_q03_complex_coeffs(decidb_cli, duckdb_conn, oracle_solver):
    """Complex coefficients: discounted price with tax calculation."""
    sql = """
        SELECT l_orderkey, l_extendedprice, l_discount, l_tax, x
        FROM lineitem
        WHERE l_orderkey < 50
        DECIDE x(BOOL)
        SUCH THAT SUM(x * (l_extendedprice * (1 - l_discount) * (1 + l_tax))) <= 50000
        MAXIMIZE SUM(x)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_discount AS DOUBLE),
               CAST(l_tax AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 50
    """
    ).fetchall()

    # Compute the effective coefficient per row:
    # coeff_i = price_i * (1 - discount_i) * (1 + tax_i)
    coefficients = [row[1] * (1.0 - row[2]) * (1.0 + row[3]) for row in data]

    oracle_solver.create_model("q03_complex")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # SUM(x_i * coeff_i) <= 50000
    oracle_solver.add_constraint(
        {vnames[i]: coefficients[i] for i in range(len(data))},
        "<=",
        50000.0,
        name="budget",
    )
    # MAXIMIZE SUM(x)  (just count)
    oracle_solver.set_objective(
        {vnames[i]: 1.0 for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    # Objective is SUM(x), so coefficient per row is 1.0
    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": 1.0},
    )


# ===========================================================================
# Objective constant offset + scalar multiplier: peeled in the normalizer.
# ===========================================================================
# `MAXIMIZE SUM(x) + 3` adds a constant that doesn't affect argmax; the
# normalizer peels it onto LogicalDecide.objective_constant_offset so the
# model the solver sees is just `SUM(x)`. Similarly, `MAXIMIZE 2 * SUM(x)`
# folds the scalar into the SUM body: `SUM(2 * x)`. Both used to fail with
# "DECIDE objective contains a non-aggregate term" before the objective
# normalizer learned to peel/fold.


def test_objective_with_constant_offset(decidb_cli, duckdb_conn, oracle_solver):
    """`MAXIMIZE SUM(x * cost) + 100` — additive constant peeled away."""
    sql = """
        SELECT c_custkey, c_acctbal, x FROM customer
        WHERE c_nationkey = 1
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 5
        MAXIMIZE SUM(x * c_acctbal) + 100
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(c_custkey AS BIGINT), CAST(c_acctbal AS DOUBLE)
        FROM customer WHERE c_nationkey = 1
    """
    ).fetchall()

    oracle_solver.create_model("obj_const_offset")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        5.0,
        name="count_limit",
    )
    # The +100 is ignored by argmax; oracle maximizes just SUM(x * c_acctbal).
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
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("c_acctbal")])},
    )


def test_objective_with_scalar_multiplier(decidb_cli, duckdb_conn, oracle_solver):
    """`MAXIMIZE 2 * SUM(x * cost)` — constant multiplier folded into the
    SUM body. Doesn't change argmax (2 > 0) but must not throw."""
    sql = """
        SELECT c_custkey, c_acctbal, x FROM customer
        WHERE c_nationkey = 1
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 5
        MAXIMIZE 2 * SUM(x * c_acctbal)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(c_custkey AS BIGINT), CAST(c_acctbal AS DOUBLE)
        FROM customer WHERE c_nationkey = 1
    """
    ).fetchall()

    oracle_solver.create_model("obj_scalar_mult")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        5.0,
        name="count_limit",
    )
    # Fold turns `2 * SUM(x * c_acctbal)` into `SUM(2 * x * c_acctbal)`.
    oracle_solver.set_objective(
        {vnames[i]: 2.0 * data[i][1] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()
    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": 2.0 * float(row[decidb_cols.index("c_acctbal")])},
    )


def _model_q03_complex_coeffs(oracle_solver, data):
    # Compute the effective coefficient per row:
    # coeff_i = price_i * (1 - discount_i) * (1 + tax_i)
    coefficients = [row[1] * (1.0 - row[2]) * (1.0 + row[3]) for row in data]

    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # SUM(x_i * coeff_i) <= 50000
    oracle_solver.add_constraint(
        {vnames[i]: coefficients[i] for i in range(len(data))},
        "<=",
        50000.0,
        name="budget",
    )
    # MAXIMIZE SUM(x)  (just count)
    oracle_solver.set_objective(
        {vnames[i]: 1.0 for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_objective_with_constant_offset(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        5.0,
        name="count_limit",
    )
    # The +100 is ignored by argmax; oracle maximizes just SUM(x * c_acctbal).
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_objective_with_scalar_multiplier(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        5.0,
        name="count_limit",
    )
    # Fold turns `2 * SUM(x * c_acctbal)` into `SUM(2 * x * c_acctbal)`.
    oracle_solver.set_objective(
        {vnames[i]: 2.0 * data[i][1] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


CASES = [
    # Complex coefficients: discounted price with tax calculation.
    # Objective is SUM(x), so coefficient per row is 1.0
    RawCase(
        "test_q03_complex_coeffs",
        sql="""
        SELECT l_orderkey, l_extendedprice, l_discount, l_tax, x
        FROM lineitem
        WHERE l_orderkey < 50
        DECIDE x(BOOL)
        SUCH THAT SUM(x * (l_extendedprice * (1 - l_discount) * (1 + l_tax))) <= 50000
        MAXIMIZE SUM(x)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_discount AS DOUBLE),
               CAST(l_tax AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 50
    """,
        label="q03_complex",
        model=_model_q03_complex_coeffs,
        coeff=lambda decidb_cols: lambda row: {"x": 1.0},
    ),
    # ===========================================================================
    # Objective constant offset + scalar multiplier: peeled in the normalizer.
    # ===========================================================================
    # `MAXIMIZE SUM(x) + 3` adds a constant that doesn't affect argmax; the
    # normalizer peels it onto LogicalDecide.objective_constant_offset so the
    # model the solver sees is just `SUM(x)`. Similarly, `MAXIMIZE 2 * SUM(x)`
    # folds the scalar into the SUM body: `SUM(2 * x)`. Both used to fail with
    # "DECIDE objective contains a non-aggregate term" before the objective
    # normalizer learned to peel/fold.
    # `MAXIMIZE SUM(x * cost) + 100` — additive constant peeled away.
    RawCase(
        "test_objective_with_constant_offset",
        sql="""
        SELECT c_custkey, c_acctbal, x FROM customer
        WHERE c_nationkey = 1
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 5
        MAXIMIZE SUM(x * c_acctbal) + 100
    """,
        data_sql="""
        SELECT CAST(c_custkey AS BIGINT), CAST(c_acctbal AS DOUBLE)
        FROM customer WHERE c_nationkey = 1
    """,
        label="obj_const_offset",
        model=_model_objective_with_constant_offset,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("c_acctbal")])},
    ),
    # `MAXIMIZE 2 * SUM(x * cost)` — constant multiplier folded into the
    # SUM body. Doesn't change argmax (2 > 0) but must not throw.
    RawCase(
        "test_objective_with_scalar_multiplier",
        sql="""
        SELECT c_custkey, c_acctbal, x FROM customer
        WHERE c_nationkey = 1
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 5
        MAXIMIZE 2 * SUM(x * c_acctbal)
    """,
        data_sql="""
        SELECT CAST(c_custkey AS BIGINT), CAST(c_acctbal AS DOUBLE)
        FROM customer WHERE c_nationkey = 1
    """,
        label="obj_scalar_mult",
        model=_model_objective_with_scalar_multiplier,
        coeff=lambda decidb_cols: lambda row: {"x": 2.0 * float(row[decidb_cols.index("c_acctbal")])},
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
