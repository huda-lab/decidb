"""Tests for WHEN clause on objectives.

Covers:
  - MAXIMIZE with WHEN filter
  - MINIMIZE with WHEN filter
  - Boundary: all rows match (equivalent to no WHEN)
  - Same WHEN condition on both constraint and objective
  - Different WHEN conditions on constraint vs objective
  - Unconditional constraint + WHEN objective
"""

from testkit.oracle.model import VarType, ObjSense
from testkit.judge.answer import compare_solutions
import pytest
from testkit.cases.case import RawCase
from testkit.cases.engine import run


def test_when_objective_maximize(decidb_cli, duckdb_conn, oracle_solver):
    """Only returned items contribute to profit: MAXIMIZE when flag='R': sum(x*price)."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_quantity) <= 100
        MAXIMIZE when l_returnflag = 'R': sum(x * l_extendedprice)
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

    oracle_solver.create_model("when_obj_max")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Constraint applies to ALL rows (no WHEN)
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        100.0,
        name="capacity",
    )
    # Objective: only 'R' rows contribute
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][4] == 'R'},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    price_idx = decidb_cols.index("l_extendedprice")
    flag_idx = decidb_cols.index("l_returnflag")
    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {
            "x": float(row[price_idx]) if row[flag_idx] == 'R' else 0.0,
        },
    )


def test_when_objective_minimize(decidb_cli, duckdb_conn, oracle_solver):
    """Minimize accepted-item quantity: MINIMIZE when flag='A': sum(x*qty)."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x) >= 50
        MINIMIZE when l_returnflag = 'A': sum(x * l_quantity)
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

    oracle_solver.create_model("when_obj_min")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Must select at least 50 items
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        ">=",
        50.0,
        name="min_count",
    )
    # Objective: minimize quantity contribution from 'A' rows only
    oracle_solver.set_objective(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'A'},
        ObjSense.MINIMIZE,
    )
    result = oracle_solver.solve()

    qty_idx = decidb_cols.index("l_quantity")
    flag_idx = decidb_cols.index("l_returnflag")
    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {
            "x": float(row[qty_idx]) if row[flag_idx] == 'A' else 0.0,
        },
    )


def test_when_objective_all_match(decidb_cli, duckdb_conn, oracle_solver):
    """WHEN matches all rows on objective — equivalent to no WHEN."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_quantity) <= 100
        MAXIMIZE when l_quantity > 0: sum(x * l_extendedprice)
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

    oracle_solver.create_model("when_obj_all_match")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        100.0,
        name="capacity",
    )
    # All l_quantity > 0 → all rows contribute to objective
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][3] > 0},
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


def test_when_constraint_and_objective_same_condition(
    decidb_cli,
    duckdb_conn,
    oracle_solver,
):
    """Same WHEN on both constraint and objective — non-R rows are invisible."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 50
        MAXIMIZE when l_returnflag = 'R': sum(x * l_extendedprice)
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

    oracle_solver.create_model("when_same_cond")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Both constraint and objective filter on 'R'
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'},
        "<=",
        50.0,
        name="capacity_R",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][4] == 'R'},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    price_idx = decidb_cols.index("l_extendedprice")
    flag_idx = decidb_cols.index("l_returnflag")
    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {
            "x": float(row[price_idx]) if row[flag_idx] == 'R' else 0.0,
        },
    )


def test_when_constraint_and_objective_different_conditions(
    decidb_cli,
    duckdb_conn,
    oracle_solver,
):
    """Constraint filters 'A' rows, objective rewards 'R' rows — disjoint filters."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'A': sum(x * l_quantity) <= 100
        MAXIMIZE when l_returnflag = 'R': sum(x * l_extendedprice)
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

    oracle_solver.create_model("when_diff_cond")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Constraint on 'A' rows only
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'A'},
        "<=",
        100.0,
        name="capacity_A",
    )
    # Objective on 'R' rows only
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][4] == 'R'},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    price_idx = decidb_cols.index("l_extendedprice")
    flag_idx = decidb_cols.index("l_returnflag")
    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {
            "x": float(row[price_idx]) if row[flag_idx] == 'R' else 0.0,
        },
    )


def test_when_objective_with_unconditional_constraint(
    decidb_cli,
    duckdb_conn,
    oracle_solver,
):
    """Unconditional constraints + WHEN on objective only."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_quantity) <= 100
            AND x <= 1
        MAXIMIZE when l_returnflag = 'R': sum(x * l_extendedprice)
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

    oracle_solver.create_model("when_obj_uncon")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        # x <= 1 is inherent for BINARY, but models the per-row constraint
        oracle_solver.add_variable(vn, VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        100.0,
        name="capacity",
    )
    # Objective: only 'R' rows
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][4] == 'R'},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    price_idx = decidb_cols.index("l_extendedprice")
    flag_idx = decidb_cols.index("l_returnflag")
    compare_solutions(
        decidb_result,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {
            "x": float(row[price_idx]) if row[flag_idx] == 'R' else 0.0,
        },
    )


def _model_when_objective_maximize(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Constraint applies to ALL rows (no WHEN)
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        100.0,
        name="capacity",
    )
    # Objective: only 'R' rows contribute
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][4] == 'R'},
        ObjSense.MAXIMIZE,
    )


def _coeff_when_objective_maximize(decidb_cols):
    price_idx = decidb_cols.index("l_extendedprice")
    flag_idx = decidb_cols.index("l_returnflag")
    return lambda row: {
        "x": float(row[price_idx]) if row[flag_idx] == 'R' else 0.0,
    }


def _model_when_objective_minimize(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Must select at least 50 items
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        ">=",
        50.0,
        name="min_count",
    )
    # Objective: minimize quantity contribution from 'A' rows only
    oracle_solver.set_objective(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'A'},
        ObjSense.MINIMIZE,
    )


def _coeff_when_objective_minimize(decidb_cols):
    qty_idx = decidb_cols.index("l_quantity")
    flag_idx = decidb_cols.index("l_returnflag")
    return lambda row: {
        "x": float(row[qty_idx]) if row[flag_idx] == 'A' else 0.0,
    }


def _model_when_objective_all_match(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        100.0,
        name="capacity",
    )
    # All l_quantity > 0 → all rows contribute to objective
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][3] > 0},
        ObjSense.MAXIMIZE,
    )


def _model_when_constraint_and_objective_same_condition(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Both constraint and objective filter on 'R'
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'},
        "<=",
        50.0,
        name="capacity_R",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][4] == 'R'},
        ObjSense.MAXIMIZE,
    )


def _coeff_when_constraint_and_objective_same_condition(decidb_cols):
    price_idx = decidb_cols.index("l_extendedprice")
    flag_idx = decidb_cols.index("l_returnflag")
    return lambda row: {
        "x": float(row[price_idx]) if row[flag_idx] == 'R' else 0.0,
    }


def _model_when_constraint_and_objective_different_conditions(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Constraint on 'A' rows only
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'A'},
        "<=",
        100.0,
        name="capacity_A",
    )
    # Objective on 'R' rows only
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][4] == 'R'},
        ObjSense.MAXIMIZE,
    )


def _coeff_when_constraint_and_objective_different_conditions(decidb_cols):
    price_idx = decidb_cols.index("l_extendedprice")
    flag_idx = decidb_cols.index("l_returnflag")
    return lambda row: {
        "x": float(row[price_idx]) if row[flag_idx] == 'R' else 0.0,
    }


def _model_when_objective_with_unconditional_constraint(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        # x <= 1 is inherent for BINARY, but models the per-row constraint
        oracle_solver.add_variable(vn, VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data))},
        "<=",
        100.0,
        name="capacity",
    )
    # Objective: only 'R' rows
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data)) if data[i][4] == 'R'},
        ObjSense.MAXIMIZE,
    )


def _coeff_when_objective_with_unconditional_constraint(decidb_cols):
    price_idx = decidb_cols.index("l_extendedprice")
    flag_idx = decidb_cols.index("l_returnflag")
    return lambda row: {
        "x": float(row[price_idx]) if row[flag_idx] == 'R' else 0.0,
    }


CASES = [
    # Only returned items contribute to profit: MAXIMIZE when flag='R': sum(x*price).
    RawCase(
        "test_when_objective_maximize",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_quantity) <= 100
        MAXIMIZE when l_returnflag = 'R': sum(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               l_returnflag
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_obj_max",
        model=_model_when_objective_maximize,
        coeff=_coeff_when_objective_maximize,
    ),
    # Minimize accepted-item quantity: MINIMIZE when flag='A': sum(x*qty).
    RawCase(
        "test_when_objective_minimize",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x) >= 50
        MINIMIZE when l_returnflag = 'A': sum(x * l_quantity)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               l_returnflag
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_obj_min",
        model=_model_when_objective_minimize,
        coeff=_coeff_when_objective_minimize,
    ),
    # WHEN matches all rows on objective — equivalent to no WHEN.
    RawCase(
        "test_when_objective_all_match",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_quantity) <= 100
        MAXIMIZE when l_quantity > 0: sum(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_obj_all_match",
        model=_model_when_objective_all_match,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # Same WHEN on both constraint and objective — non-R rows are invisible.
    RawCase(
        "test_when_constraint_and_objective_same_condition",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 50
        MAXIMIZE when l_returnflag = 'R': sum(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               l_returnflag
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_same_cond",
        model=_model_when_constraint_and_objective_same_condition,
        coeff=_coeff_when_constraint_and_objective_same_condition,
    ),
    # Constraint filters 'A' rows, objective rewards 'R' rows — disjoint filters.
    RawCase(
        "test_when_constraint_and_objective_different_conditions",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'A': sum(x * l_quantity) <= 100
        MAXIMIZE when l_returnflag = 'R': sum(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               l_returnflag
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_diff_cond",
        model=_model_when_constraint_and_objective_different_conditions,
        coeff=_coeff_when_constraint_and_objective_different_conditions,
    ),
    # Unconditional constraints + WHEN on objective only.
    RawCase(
        "test_when_objective_with_unconditional_constraint",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_quantity) <= 100
            AND x <= 1
        MAXIMIZE when l_returnflag = 'R': sum(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE),
               l_returnflag
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_obj_uncon",
        model=_model_when_objective_with_unconditional_constraint,
        coeff=_coeff_when_objective_with_unconditional_constraint,
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
