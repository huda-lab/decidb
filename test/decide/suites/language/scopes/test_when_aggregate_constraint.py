"""Tests for WHEN clause on aggregate constraints.

Covers:
  - String equality filter on aggregate constraint
  - Multiple WHEN constraints with different categories
  - Boundary: all rows match (equivalent to no WHEN)
  - Mixed conditional + unconditional constraints
  - Constant coefficient in SUM with WHEN
"""

import pytest

from testkit.oracle.model import VarType, ObjSense
from testkit.judge.answer import compare_solutions
from testkit.oracle.tolerance import SOLVER
from testkit.cases.case import RawCase
from testkit.cases.engine import run


def test_when_aggregate_string_equality(decidb_cli, duckdb_conn, oracle_solver):
    """Capacity limit on returned items only: when returnflag='R': sum(x*qty) <= 100."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 100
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

    oracle_solver.create_model("when_agg_str_eq")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # WHEN filter: only 'R' rows contribute to the capacity constraint
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'},
        "<=",
        100.0,
        name="capacity_R",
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


def test_when_multiple_categories(decidb_cli, duckdb_conn, oracle_solver):
    """Different capacity limits per category using multiple WHEN constraints."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 50
            AND when l_returnflag = 'A': sum(x * l_quantity) <= 80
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

    oracle_solver.create_model("when_multi_cat")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Two separate WHEN-filtered constraints
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'},
        "<=",
        50.0,
        name="capacity_R",
    )
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'A'},
        "<=",
        80.0,
        name="capacity_A",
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


def test_when_all_rows_match(decidb_cli, duckdb_conn, oracle_solver):
    """WHEN condition matches all rows — equivalent to no WHEN."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_quantity > 0: sum(x * l_quantity) <= 100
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

    oracle_solver.create_model("when_all_match")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # All l_quantity > 0 in TPC-H, so this includes all rows
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][3] > 0},
        "<=",
        100.0,
        name="capacity_all",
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


def test_when_mixed_conditional_and_unconditional(decidb_cli, duckdb_conn, oracle_solver):
    """One WHEN-filtered constraint + one unconditional constraint."""
    sql = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 50
            AND SUM(x) <= 20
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

    oracle_solver.create_model("when_mixed")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Conditional: capacity on R rows only
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'},
        "<=",
        50.0,
        name="capacity_R",
    )
    # Unconditional: at most 20 items total
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        20.0,
        name="count_limit",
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


def test_when_aggregate_constant_coeff(decidb_cli, duckdb_conn, oracle_solver):
    """Constant coefficient in SUM with when: when mktsegment='AUTOMOBILE': sum(x*10) <= 200."""
    sql = """
        SELECT c_custkey, c_acctbal, c_mktsegment, x
        FROM customer
        WHERE c_nationkey = 1
        DECIDE x(BOOL)
        SUCH THAT when c_mktsegment = 'AUTOMOBILE': sum(x * 10) <= 200
        MAXIMIZE SUM(x * c_acctbal)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(c_custkey AS BIGINT),
               CAST(c_acctbal AS DOUBLE),
               c_mktsegment
        FROM customer WHERE c_nationkey = 1
    """
    ).fetchall()

    oracle_solver.create_model("when_const_coeff")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Constant coeff=10 only for AUTOMOBILE customers
    oracle_solver.add_constraint(
        {vnames[i]: 10.0 for i in range(len(data)) if data[i][2] == 'AUTOMOBILE'},
        "<=",
        200.0,
        name="budget_auto",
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
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("c_acctbal")])},
    )


def test_when_constraint_ordering_invariance(decidb_cli):
    """WHEN must apply only to its constraint regardless of AND ordering.

    Regression test: a scope covers exactly one constraint, so "A AND when C: B"
    is "A AND (when C: B)" and constraint ordering cannot change semantics.
    """
    # Order 1: unconditional BEFORE WHEN
    sql_before = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 20
            AND when l_returnflag = 'R': sum(x * l_quantity) <= 50
        MAXIMIZE SUM(x * l_extendedprice)
    """
    # Order 2: unconditional AFTER WHEN
    sql_after = """
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 50
            AND SUM(x) <= 20
        MAXIMIZE SUM(x * l_extendedprice)
    """
    result_before, cols_before = decidb_cli.execute(sql_before)
    result_after, cols_after = decidb_cli.execute(sql_after)

    assert cols_before == cols_after, "Column names should match"
    assert len(result_before) == len(result_after), "Row counts should match"

    # Sort by non-decision columns for deterministic comparison
    key_indices = [i for i, c in enumerate(cols_before) if c != "x"]
    sort_key = lambda row: tuple(row[i] for i in key_indices)

    sorted_before = sorted(result_before, key=sort_key)
    sorted_after = sorted(result_after, key=sort_key)

    for rb, ra in zip(sorted_before, sorted_after):
        for i in range(len(rb)):
            try:
                assert abs(float(rb[i]) - float(ra[i])) < SOLVER, f"Ordering changed results: before={rb} vs after={ra}"
            except (ValueError, TypeError):
                assert rb[i] == ra[i], f"Ordering changed results: before={rb} vs after={ra}"


def test_when_null_condition_column(decidb_cli, duckdb_conn, oracle_solver):
    """WHEN condition on column with NULL values — NULLs treated as false.

    Rows where the WHEN condition evaluates to NULL should be excluded from
    the constraint (same as non-matching rows).
    """
    sql = """
        WITH data AS (
            SELECT 1 AS id, 10.0 AS val, 'R' AS flag UNION ALL
            SELECT 2, 5.0, NULL UNION ALL
            SELECT 3, 8.0, 'N' UNION ALL
            SELECT 4, 15.0, 'R' UNION ALL
            SELECT 5, 20.0, NULL
        )
        SELECT id, val, flag, x
        FROM data
        DECIDE x(BOOL)
        SUCH THAT when flag = 'R': sum(x * val) <= 20
        MAXIMIZE SUM(x * val)
    """
    result, cols = decidb_cli.execute(sql)
    assert len(result) > 0

    id_idx = cols.index("id")
    val_idx = cols.index("val")
    flag_idx = cols.index("flag")
    x_idx = cols.index("x")

    # Verify WHEN constraint: only flag='R' rows contribute
    when_sum = 0.0
    for row in result:
        flag = row[flag_idx]
        if flag == 'R':
            when_sum += int(row[x_idx]) * float(row[val_idx])

    # a slack on DeciDB's rows: no oracle side, so not ORACLE_GAP
    assert when_sum <= 20 + 1e-4, f"when constraint violated: when flag='R': sum(x*val) = {when_sum} > 20"

    # Verify NULL rows still appear in result (not dropped entirely)
    null_rows = [row for row in result if row[flag_idx] is None]
    assert len(null_rows) == 2, f"Expected 2 NULL-flag rows in result, got {len(null_rows)}"


@pytest.mark.smoke
def test_when_is_not_null_predicate(decidb_cli, oracle_solver):
    """when (col IS NOT NULL): — explicit IS NOT NULL predicate in a `when`.

    Companion to ``test_when_null_condition_column`` (which exercises NULL
    *values* in an equality predicate). Here the `when` condition itself is
    the IS NOT NULL predicate. A scope in front ends at its colon, so the
    parentheses around the predicate are optional.
    """
    sql = """
        SELECT id, val, note, x FROM (
            VALUES (1, 10.0, 'a'), (2, 5.0, NULL),
                   (3, 8.0, 'c'), (4, 15.0, NULL)
        ) t(id, val, note)
        DECIDE x(BOOL)
        SUCH THAT when (note IS NOT NULL): sum(x * val) <= 15
            AND SUM(x) <= 3
        MAXIMIZE SUM(x * val)
    """
    decidb_rows, decidb_cols = decidb_cli.execute(sql)

    data = [
        (1, 10.0, 'a'),
        (2, 5.0, None),
        (3, 8.0, 'c'),
        (4, 15.0, None),
    ]
    n = len(data)

    oracle_solver.create_model("when_is_not_null")
    vnames = [f"x_{i}" for i in range(n)]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # when note IS NOT NULL: rows 1, 3 contribute to the aggregate.
    not_null_coeffs = {vnames[i]: data[i][1] for i in range(n) if data[i][2] is not None}
    oracle_solver.add_constraint(
        not_null_coeffs,
        "<=",
        15.0,
        name="when_not_null_budget",
    )
    # Unconditional cap on total selections.
    oracle_solver.add_constraint(
        {vn: 1.0 for vn in vnames},
        "<=",
        3.0,
        name="sum_x_cap",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(n)},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    from testkit.oracle.model import SolverStatus

    assert result.status == SolverStatus.OPTIMAL

    val_idx = decidb_cols.index("val")
    x_idx = decidb_cols.index("x")
    decidb_obj = sum(int(r[x_idx]) * float(r[val_idx]) for r in decidb_rows)
    assert (
        abs(decidb_obj - result.objective_value) <= SOLVER
    ), f"Objective mismatch: DeciDB={decidb_obj}, Oracle={result.objective_value}"


def _model_when_aggregate_string_equality(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # WHEN filter: only 'R' rows contribute to the capacity constraint
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'},
        "<=",
        100.0,
        name="capacity_R",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_when_multiple_categories(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Two separate WHEN-filtered constraints
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'},
        "<=",
        50.0,
        name="capacity_R",
    )
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'A'},
        "<=",
        80.0,
        name="capacity_A",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_when_all_rows_match(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # All l_quantity > 0 in TPC-H, so this includes all rows
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][3] > 0},
        "<=",
        100.0,
        name="capacity_all",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_when_mixed_conditional_and_unconditional(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Conditional: capacity on R rows only
    oracle_solver.add_constraint(
        {vnames[i]: data[i][3] for i in range(len(data)) if data[i][4] == 'R'},
        "<=",
        50.0,
        name="capacity_R",
    )
    # Unconditional: at most 20 items total
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        20.0,
        name="count_limit",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][2] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


def _model_when_aggregate_constant_coeff(oracle_solver, data):
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    # Constant coeff=10 only for AUTOMOBILE customers
    oracle_solver.add_constraint(
        {vnames[i]: 10.0 for i in range(len(data)) if data[i][2] == 'AUTOMOBILE'},
        "<=",
        200.0,
        name="budget_auto",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )


CASES = [
    # Capacity limit on returned items only: when returnflag='R': sum(x*qty) <= 100.
    RawCase(
        "test_when_aggregate_string_equality",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 100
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
        label="when_agg_str_eq",
        model=_model_when_aggregate_string_equality,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # Different capacity limits per category using multiple WHEN constraints.
    RawCase(
        "test_when_multiple_categories",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 50
            AND when l_returnflag = 'A': sum(x * l_quantity) <= 80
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
        label="when_multi_cat",
        model=_model_when_multiple_categories,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # WHEN condition matches all rows — equivalent to no WHEN.
    RawCase(
        "test_when_all_rows_match",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_quantity > 0: sum(x * l_quantity) <= 100
        MAXIMIZE SUM(x * l_extendedprice)
    """,
        data_sql="""
        SELECT CAST(l_orderkey AS BIGINT),
               CAST(l_linenumber AS BIGINT),
               CAST(l_extendedprice AS DOUBLE),
               CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 100
    """,
        label="when_all_match",
        model=_model_when_all_rows_match,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # One WHEN-filtered constraint + one unconditional constraint.
    RawCase(
        "test_when_mixed_conditional_and_unconditional",
        sql="""
        SELECT l_orderkey, l_linenumber, l_extendedprice, l_quantity,
               l_returnflag, x
        FROM lineitem
        WHERE l_orderkey < 100
        DECIDE x(BOOL)
        SUCH THAT when l_returnflag = 'R': sum(x * l_quantity) <= 50
            AND SUM(x) <= 20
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
        label="when_mixed",
        model=_model_when_mixed_conditional_and_unconditional,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("l_extendedprice")])},
    ),
    # Constant coefficient in SUM with when: when mktsegment='AUTOMOBILE': sum(x*10) <= 200.
    RawCase(
        "test_when_aggregate_constant_coeff",
        sql="""
        SELECT c_custkey, c_acctbal, c_mktsegment, x
        FROM customer
        WHERE c_nationkey = 1
        DECIDE x(BOOL)
        SUCH THAT when c_mktsegment = 'AUTOMOBILE': sum(x * 10) <= 200
        MAXIMIZE SUM(x * c_acctbal)
    """,
        data_sql="""
        SELECT CAST(c_custkey AS BIGINT),
               CAST(c_acctbal AS DOUBLE),
               c_mktsegment
        FROM customer WHERE c_nationkey = 1
    """,
        label="when_const_coeff",
        model=_model_when_aggregate_constant_coeff,
        coeff=lambda decidb_cols: lambda row: {"x": float(row[decidb_cols.index("c_acctbal")])},
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
