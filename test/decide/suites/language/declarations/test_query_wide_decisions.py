"""Tests for query-wide (`per ()`) decision variables.

A `per (): x(TYPE)` declaration yields exactly one solver column for the whole
query, independent of input cardinality — the third variable scope alongside
row-scoped (`x(INT)`) and keyed (`per T: x(INT)`). See paper §3.1.

Covers:
  - Scalar as a shared bound, oracle verified (the paper's `max_shortfall` shape)
  - Objective coefficient is applied once, not once per row
  - One column regardless of input cardinality
  - The value is repeated on every output row
  - Reducers over a scalar are rejected (objective and constraint)
  - `scalar` is usable as an ordinary identifier
  - Empty input behaves like any other empty DECIDE query

Cites: guide §1.2, guide §2.2, D51, S11.
"""

import csv
import io

import pytest

from testkit.judge.alignment import by_template
from testkit.judge.answer import compare_solutions, judge_against_oracle
from testkit.oracle.model import VarType, ObjSense
from testkit.oracle.tolerance import ORACLE_GAP, QUADRATIC


# ---------------------------------------------------------------------------
# Test 1: Scalar as a shared upper bound, oracle verified
# ---------------------------------------------------------------------------


def test_scalar_shared_bound(decidb_cli, duckdb_conn, oracle_solver):
    """One query-wide cap constrains every row's ship, and is penalised in the
    objective. This is the paper's §3.1 shape: `demand - sum(ship) <= cap`
    reduced to a per-row bound plus a scalar penalty.

    Because the cap is shared, the optimum trades a single cap value against the
    per-row gain it unlocks — a row-scoped cap would decouple the rows entirely.
    """
    sql = """
        SELECT c.c_custkey, ship, cap
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND c.c_custkey <= 200
        DECIDE ship(INT), per (): cap(INT)
        SUCH THAT ship <= cap AND ship <= 10 AND cap <= 8
        MAXIMIZE SUM(ship) - 20 * cap
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(c.c_custkey AS BIGINT)
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND c.c_custkey <= 200
        ORDER BY c.c_custkey
    """
    ).fetchall()
    num_rows = len(data)
    assert num_rows > 0, "fixture produced no rows"

    oracle_solver.create_model("scalar_shared_bound")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0, ub=8.0)
    ship_names = []
    for i, (custkey,) in enumerate(data):
        name = f"ship_{custkey}"
        ship_names.append(name)
        oracle_solver.add_variable(name, VarType.INTEGER, lb=0.0, ub=10.0)
        # ship_i - cap <= 0
        oracle_solver.add_constraint({name: 1.0, "cap": -1.0}, "<=", 0.0, name=f"ship_le_cap_{i}")

    obj = {name: 1.0 for name in ship_names}
    obj["cap"] = -20.0
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_obj = oracle_result.objective_value

    cap_values = {int(row[2]) for row in decidb_result}
    assert len(cap_values) == 1, f"cap must be one value for the query, got {cap_values}"
    cap_value = cap_values.pop()

    decidb_obj = sum(int(row[1]) for row in decidb_result) - 20.0 * cap_value
    assert abs(decidb_obj - oracle_obj) < ORACLE_GAP, f"Objective mismatch: DeciDB={decidb_obj}, Oracle={oracle_obj}"
    judge_against_oracle(
        decidb_result, decidb_cols, oracle_result, by_template({"ship": "ship_{c_custkey}", "cap": "cap"})
    )


# ---------------------------------------------------------------------------
# Test 2: The scalar's objective coefficient is applied once, not per row
# ---------------------------------------------------------------------------


def test_scalar_objective_coefficient_applied_once(decidb_cli, oracle_solver):
    """`MINIMIZE 2*cap - SUM(x)` discriminates the coefficient.

    With the coefficient applied once (correct) the objective is 2*cap - n*cap =
    -(n-2)*cap, minimised by driving cap UP to its bound. If the coefficient were
    fanned out over rows it would be 2n*cap - n*cap = +n*cap, minimised by driving
    cap DOWN to 0. The two answers are opposite ends of cap's domain.
    """
    sql = """
        SELECT c.c_custkey, x, cap
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND c.c_custkey <= 100
        DECIDE x(INT), per (): cap(INT)
        SUCH THAT x <= cap AND x <= 10 AND cap <= 10
        MINIMIZE 2 * cap - SUM(x)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    num_rows = len(decidb_result)
    assert num_rows > 2, "need more than 2 rows for the coefficient to discriminate"

    oracle_solver.create_model("scalar_objective_coefficient")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0, ub=10.0)
    x_names = []
    for i in range(num_rows):
        name = f"x_{i}"
        x_names.append(name)
        oracle_solver.add_variable(name, VarType.INTEGER, lb=0.0, ub=10.0)
        oracle_solver.add_constraint({name: 1.0, "cap": -1.0}, "<=", 0.0, name=f"x_le_cap_{i}")

    obj = {name: -1.0 for name in x_names}
    obj["cap"] = 2.0
    oracle_solver.set_objective(obj, ObjSense.MINIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_obj = oracle_result.objective_value

    cap_value = int(decidb_result[0][2])
    decidb_obj = 2.0 * cap_value - sum(int(row[1]) for row in decidb_result)
    assert abs(decidb_obj - oracle_obj) < ORACLE_GAP, f"Objective mismatch: DeciDB={decidb_obj}, Oracle={oracle_obj}"
    # The rows are alike: the oracle's x_i is DeciDB's row i.
    judge_against_oracle(decidb_result, decidb_cols, oracle_result, by_template({"x": "x_{row}", "cap": "cap"}))


# ---------------------------------------------------------------------------
# Test 3: One column regardless of input cardinality
# ---------------------------------------------------------------------------


def test_scalar_is_one_column_regardless_of_cardinality(decidb_cli, duckdb_conn, oracle_solver):
    """The same scalar problem over two very different row counts must give the
    same answer. A row-scoped variable would decouple per row and let each row
    pick its own minimum, so the shared-maximum answer would not survive."""

    def solve(limit):
        where = f"l_linenumber <= 7 AND l_orderkey <= {limit}"
        sql = f"""
            SELECT cap
            FROM lineitem
            WHERE {where}
            DECIDE per (): cap(INT)
            SUCH THAT cap >= l_linenumber
            MINIMIZE cap
        """
        rows, cols = decidb_cli.execute(sql)
        caps = {int(r[0]) for r in rows}
        assert len(caps) == 1, f"cap must be a single value, got {caps}"

        # One cap for the query, at least every row's line number.
        data = duckdb_conn.execute(f"SELECT CAST(l_linenumber AS BIGINT) FROM lineitem WHERE {where}").fetchall()
        oracle_solver.create_model(f"scalar_one_column_{limit}")
        oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0)
        for i, (linenumber,) in enumerate(data):
            oracle_solver.add_constraint({"cap": 1.0}, ">=", float(linenumber), name=f"cap_ge_line_{i}")
        oracle_solver.set_objective({"cap": 1.0}, ObjSense.MINIMIZE)
        judge_against_oracle(rows, cols, oracle_solver.solve(), by_template({"cap": "cap"}))
        return caps.pop(), len(rows)

    small_cap, small_rows = solve(50)
    large_cap, large_rows = solve(5000)

    assert large_rows > small_rows * 5, f"sizes not distinct enough to be meaningful: {small_rows} vs {large_rows}"
    assert small_cap == large_cap, f"cap changed with cardinality: {small_cap} vs {large_cap}"


# ---------------------------------------------------------------------------
# Test 4: The value is repeated on every output row (paper §3.1)
# ---------------------------------------------------------------------------


@pytest.mark.smoke
def test_scalar_value_repeated_on_every_row(decidb_cli, duckdb_conn, oracle_solver):
    """ "A scalar assignment is repeated on every output row" (paper §3.1)."""
    sql = """
        SELECT l_orderkey, l_linenumber, cap
        FROM lineitem
        WHERE l_orderkey <= 100
        DECIDE per (): cap(INT)
        SUCH THAT cap >= l_linenumber AND cap <= 20
        MINIMIZE cap
    """
    rows, cols = decidb_cli.execute(sql)
    assert len(rows) > 1, "need multiple rows to show repetition"
    values = {int(r[2]) for r in rows}
    assert len(values) == 1, f"scalar must repeat one value on every row, got {values}"

    # The query-wide cap as one copy per row, every copy equal to the first; the objective reads the first.
    data = duckdb_conn.execute(
        "SELECT CAST(l_orderkey AS BIGINT), CAST(l_linenumber AS BIGINT) FROM lineitem WHERE l_orderkey <= 100"
    ).fetchall()
    oracle_solver.create_model("scalar_repeated_on_every_row")
    for i, (_, linenumber) in enumerate(data):
        oracle_solver.add_variable(f"cap_{i}", VarType.INTEGER, lb=0.0, ub=20.0)
        oracle_solver.add_constraint({f"cap_{i}": 1.0}, ">=", float(linenumber), name=f"cap_ge_line_{i}")
        if i:
            oracle_solver.add_constraint({f"cap_{i}": 1.0, "cap_0": -1.0}, "=", 0.0, name=f"one_cap_{i}")
    oracle_solver.set_objective({"cap_0": 1.0}, ObjSense.MINIMIZE)
    compare_solutions(
        rows,
        cols,
        oracle_solver.solve(),
        data,
        ["cap"],
        decidb_objective_fn=lambda answer, columns: float(answer[0][columns.index("cap")]),
    )


# ---------------------------------------------------------------------------
# Test 5: Reducers over a scalar are rejected
# ---------------------------------------------------------------------------


class TestScalarReducerRejected:
    """A query-wide decision has nothing to aggregate over, so a reducer around
    it is rejected rather than silently given a row-count coefficient."""

    def test_sum_over_scalar_in_objective(self, decidb_cli):
        decidb_cli.assert_error_at(
            """
                SELECT cap FROM lineitem
                DECIDE per (): cap(INT)
                SUCH THAT cap >= l_linenumber
                MINIMIZE SUM(cap)
            """,
            kind="Binder Error",
            at="SUM(cap)",
        )

    def test_sum_over_scalar_in_constraint(self, decidb_cli):
        decidb_cli.assert_error_at(
            """
                SELECT cap FROM lineitem
                DECIDE per (): cap(INT)
                SUCH THAT SUM(cap) >= 5
                MINIMIZE cap
            """,
            kind="Binder Error",
            at="SUM(cap)",
        )

    def test_avg_over_scalar_in_objective(self, decidb_cli):
        decidb_cli.assert_error_at(
            """
                SELECT cap FROM lineitem
                DECIDE per (): cap(INT)
                SUCH THAT cap >= l_linenumber
                MINIMIZE AVG(cap)
            """,
            kind="Binder Error",
            at="AVG(cap)",
        )

    def test_sum_over_two_scalars_rejected(self, decidb_cli):
        """A body built from nothing but scalars/constants is still row-invariant,
        whichever combination of them it is (batch D: reducer body is row-invariant,
        not "contains a scalar")."""
        decidb_cli.assert_error_at(
            """
                SELECT cap1, cap2 FROM lineitem
                DECIDE per (): cap1(INT), per (): cap2(INT)
                SUCH THAT cap1 <= 5 AND cap2 <= 5
                MINIMIZE SUM(cap1 + cap2)
            """,
            kind="Binder Error",
            at="SUM(cap1 + cap2)",
        )


# ---------------------------------------------------------------------------
# Test 5b: A scalar multiplied by row-varying data inside a reducer is legal
# (batch D). `SUM(cost * cap)` is not row-invariant -- `cost` varies per row --
# so there is real work for the reducer to do: `(Sum cost)*cap`, a standard
# scalar-times-vector reduction.
# ---------------------------------------------------------------------------


def test_scalar_times_data_inside_reducer_is_weighted_by_row_data(decidb_cli, duckdb_conn, oracle_solver):
    """`SUM(l_linenumber * cap) <= K` must use the coefficient `SUM(l_linenumber)`
    over the counted rows -- not 1 (bare scalar misreading) and not the row count
    (uniform-weight misreading). MAXIMIZE cap makes the constant discriminate the
    chosen value of cap directly."""
    sql = """
        SELECT l_orderkey, l_linenumber, cap
        FROM lineitem
        WHERE l_orderkey <= 200
        DECIDE per (): cap(INT)
        SUCH THAT SUM(l_linenumber * cap) <= 300
        MAXIMIZE cap
    """
    result, columns = decidb_cli.execute(sql)
    cap_values = {int(row[2]) for row in result}
    assert len(cap_values) == 1, f"cap must be one value for the query, got {cap_values}"
    cap_value = cap_values.pop()

    weight_sum, num_rows = duckdb_conn.execute(
        """
        SELECT SUM(l_linenumber), COUNT(*) FROM lineitem WHERE l_orderkey <= 200
    """
    ).fetchone()
    weight_sum = float(weight_sum)
    assert weight_sum != 1.0 and weight_sum != float(
        num_rows
    ), "fixture must separate the correct weight from both wrong readings"

    oracle_solver.create_model("scalar_times_data_in_reducer")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0)
    oracle_solver.add_constraint({"cap": weight_sum}, "<=", 300.0, name="cap_bound")
    oracle_solver.set_objective({"cap": 1.0}, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_cap = oracle_result.objective_value

    assert abs(cap_value - oracle_cap) < ORACLE_GAP, f"cap mismatch: DeciDB={cap_value}, Oracle={oracle_cap}"
    judge_against_oracle(result, columns, oracle_result, by_template({"cap": "cap"}))


def test_scalar_plus_row_scoped_term_inside_reducer_is_legal(decidb_cli, oracle_solver):
    """`SUM(x + cap)` is not row-invariant -- `x` varies per row -- so it means
    `SUM(x) + n*cap`, not a rejection. Discriminates the row-count weighting from
    the `x + cap` misreading of a naive "contains a scalar" test."""
    sql = """
        SELECT l_linenumber, x, cap
        FROM lineitem
        WHERE l_orderkey <= 50
        DECIDE x(INT), per (): cap(INT)
        SUCH THAT SUM(x) <= 10 AND cap <= 5
        MAXIMIZE SUM(x + cap)
    """
    rows, cols = decidb_cli.execute(sql)
    num_rows = len(rows)
    assert num_rows > 1, "need multiple rows for the row-count weighting to matter"

    cap_values = {int(r[2]) for r in rows}
    assert len(cap_values) == 1

    # SUM(x + cap) is SUM(x) + n * cap.
    oracle_solver.create_model("scalar_plus_row_scoped_term")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0, ub=5.0)
    x_names = [f"x_{i}" for i in range(num_rows)]
    for name in x_names:
        oracle_solver.add_variable(name, VarType.INTEGER, lb=0.0)
    oracle_solver.add_constraint({name: 1.0 for name in x_names}, "<=", 10.0, name="sum_x")
    oracle_solver.set_objective({**{name: 1.0 for name in x_names}, "cap": float(num_rows)}, ObjSense.MAXIMIZE)
    # The rows are alike: the oracle's x_i is DeciDB's row i.
    judge_against_oracle(rows, cols, oracle_solver.solve(), by_template({"x": "x_{row}", "cap": "cap"}))


# ---------------------------------------------------------------------------
# Test 7: `scalar` is an ordinary identifier
# ---------------------------------------------------------------------------


def test_scalar_still_usable_as_identifier(decidb_cli):
    """SCALAR is an unreserved keyword, so existing queries that use it as a
    column alias or CTE name keep working."""
    rows, _ = decidb_cli.execute(
        """
        WITH scalar AS (SELECT l_orderkey AS scalar FROM lineitem WHERE l_orderkey <= 3)
        SELECT scalar FROM scalar ORDER BY scalar LIMIT 3
    """
    )
    assert len(rows) > 0, "SCALAR should still lex as an identifier"


@pytest.mark.smoke
def test_query_wide_decision_beside_a_column_named_scalar(decidb_cli):
    """A query-wide decision (`per (): cap(INT)`) beside an output column named
    `scalar`, an ordinary identifier (language/guide.md §1.2)."""
    rows, cols = decidb_cli.execute(
        """
        SELECT l_linenumber AS scalar, cap
        FROM lineitem
        WHERE l_orderkey <= 50
        DECIDE per (): cap(INT)
        SUCH THAT cap >= l_linenumber
        MINIMIZE cap
    """
    )
    assert len(rows) > 0
    caps = {int(r[1]) for r in rows}
    assert len(caps) == 1, f"cap must be a single query-wide value, got {caps}"


# ---------------------------------------------------------------------------
# Test 8: Empty input
# ---------------------------------------------------------------------------


def test_scalar_empty_input(decidb_cli):
    """An empty selection returns an empty relation, exactly as it would for a
    row-scoped decision — the scalar gets no special case."""
    sql = """
        SELECT l_orderkey, cap
        FROM lineitem
        WHERE l_orderkey < 0
        DECIDE per (): cap(INT)
        SUCH THAT cap >= l_linenumber
        MINIMIZE cap
    """
    rows, cols = decidb_cli.execute(sql)
    assert rows == [], f"expected no rows, got {rows}"


# ---------------------------------------------------------------------------
# Test 9: Composition with the rewrite-heavy features
#
# A scalar cannot appear inside a reducer (Test 5), and objectives must be
# aggregates — so ABS / POWER / bilinear reach a scalar only through *per-row
# constraints*. That is the surface tested here. Each case is built so the
# scalar's single column is what the optimum turns on, which is what would
# expose an off-by-one in `VarIndexer`'s four-block
# `[row | entity | scalar | global auxiliary]` layout: the rewrites append
# auxiliary variables to the global block, immediately above the scalar block.
# ---------------------------------------------------------------------------


def test_scalar_with_abs_per_row_constraint(decidb_cli, oracle_solver):
    """`ABS(x - cap) <= 2` couples every row's `x` to the one shared `cap`.

    ABS linearization adds two auxiliary columns per row. The scalar sits
    directly below the global auxiliary block, so a misplaced block boundary
    would either read the scalar as an auxiliary or shift the auxiliaries onto
    the scalar's column.
    """
    sql = """
        SELECT c_custkey, x, cap
        FROM customer
        WHERE c_custkey <= 20
        DECIDE x(INT), per (): cap(INT)
        SUCH THAT ABS(x - cap) <= 2 AND x <= 10 AND cap <= 10 AND cap >= 3
        MAXIMIZE SUM(x) - 5 * cap
    """
    rows, cols = decidb_cli.execute(sql)
    n = len(rows)
    assert n > 1, "fixture produced too few rows"

    oracle_solver.create_model("scalar_abs")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=3.0, ub=10.0)
    obj = {"cap": -5.0}
    for i in range(n):
        xi, di = f"x_{i}", f"d_{i}"
        oracle_solver.add_variable(xi, VarType.INTEGER, lb=0.0, ub=10.0)
        # d = |x - cap|, bounded by 2
        oracle_solver.add_variable(di, VarType.CONTINUOUS, lb=0.0, ub=2.0)
        oracle_solver.add_constraint({xi: 1.0, "cap": -1.0, di: -1.0}, "<=", 0.0, name=f"abs_pos_{i}")
        oracle_solver.add_constraint({xi: -1.0, "cap": 1.0, di: -1.0}, "<=", 0.0, name=f"abs_neg_{i}")
        obj[xi] = 1.0
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_obj = oracle_result.objective_value

    cap_idx, x_idx = cols.index("cap"), cols.index("x")
    caps = {int(r[cap_idx]) for r in rows}
    assert len(caps) == 1, f"cap must be one value, got {caps}"
    cap_value = caps.pop()
    for r in rows:
        assert abs(int(r[x_idx]) - cap_value) <= 2, "ABS constraint violated"

    decidb_obj = sum(int(r[x_idx]) for r in rows) - 5.0 * cap_value
    assert abs(decidb_obj - oracle_obj) < ORACLE_GAP, f"Objective mismatch: DeciDB={decidb_obj}, Oracle={oracle_obj}"
    # The rows are alike: the oracle's x_i is DeciDB's row i.
    judge_against_oracle(rows, cols, oracle_result, by_template({"x": "x_{row}", "cap": "cap"}))


def test_scalar_with_quadratic_constraint(decidb_cli_gurobi, oracle_solver):
    """`POWER(x - cap, 2) <= 4` is the QCQP form of the ABS case above.

    Gurobi only — HiGHS has no quadratic constraints. The two formulations
    describe the same feasible set over integers, so the optimum must match
    `test_scalar_with_abs_per_row_constraint`'s.
    """
    sql = """
        SELECT c_custkey, x, cap
        FROM customer
        WHERE c_custkey <= 20
        DECIDE x(INT), per (): cap(INT)
        SUCH THAT POWER(x - cap, 2) <= 4 AND x <= 10 AND cap <= 10 AND cap >= 3
        MAXIMIZE SUM(x) - 5 * cap
    """
    rows, cols = decidb_cli_gurobi.execute(sql)
    n = len(rows)
    assert n > 1

    oracle_solver.create_model("scalar_qcqp")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=3.0, ub=10.0)
    obj = {"cap": -5.0}
    for i in range(n):
        xi, di = f"x_{i}", f"d_{i}"
        oracle_solver.add_variable(xi, VarType.INTEGER, lb=0.0, ub=10.0)
        oracle_solver.add_variable(di, VarType.CONTINUOUS, lb=0.0, ub=2.0)
        oracle_solver.add_constraint({xi: 1.0, "cap": -1.0, di: -1.0}, "<=", 0.0, name=f"q_pos_{i}")
        oracle_solver.add_constraint({xi: -1.0, "cap": 1.0, di: -1.0}, "<=", 0.0, name=f"q_neg_{i}")
        obj[xi] = 1.0
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_obj = oracle_result.objective_value

    cap_idx, x_idx = cols.index("cap"), cols.index("x")
    cap_value = int(rows[0][cap_idx])
    for r in rows:
        assert (int(r[x_idx]) - cap_value) ** 2 <= 4, "quadratic constraint violated"
    decidb_obj = sum(int(r[x_idx]) for r in rows) - 5.0 * cap_value
    assert abs(decidb_obj - oracle_obj) < ORACLE_GAP, f"Objective mismatch: DeciDB={decidb_obj}, Oracle={oracle_obj}"
    # The rows are alike: the oracle's x_i is DeciDB's row i.
    judge_against_oracle(rows, cols, oracle_result, by_template({"x": "x_{row}", "cap": "cap"}))


def test_scalar_with_bilinear_per_row_constraint(decidb_cli, oracle_solver):
    """`b * cap <= 4` is a Boolean x scalar product, McCormick-linearized.

    The instance is built so the scalar's value trades against how many rows can
    switch on: `cap = 6` blocks every `b`, `cap = 4` admits three. Raising `cap`
    past 4 costs more objective than it gains, so the optimum pins `cap` at 4
    and is not at either end of its domain.
    """
    sql = """
        SELECT c_custkey, b, cap
        FROM customer
        WHERE c_custkey <= 20
        DECIDE b(BOOL), per (): cap(INT)
        SUCH THAT b * cap <= 4 AND cap <= 6 AND SUM(b) <= 3
        MAXIMIZE SUM(b) + cap
    """
    rows, cols = decidb_cli.execute(sql)
    n = len(rows)
    assert n >= 3

    oracle_solver.create_model("scalar_bilinear")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0, ub=6.0)
    obj = {"cap": 1.0}
    budget = {}
    for i in range(n):
        bi, pi = f"b_{i}", f"p_{i}"
        oracle_solver.add_variable(bi, VarType.BINARY)
        # p = b * cap via McCormick with cap in [0, 6]
        oracle_solver.add_variable(pi, VarType.CONTINUOUS, lb=0.0, ub=6.0)
        oracle_solver.add_constraint({pi: 1.0, bi: -6.0}, "<=", 0.0, name=f"mc1_{i}")
        oracle_solver.add_constraint({pi: 1.0, "cap": -1.0}, "<=", 0.0, name=f"mc2_{i}")
        oracle_solver.add_constraint({pi: -1.0, "cap": 1.0, bi: 6.0}, "<=", 6.0, name=f"mc3_{i}")
        oracle_solver.add_constraint({pi: 1.0}, "<=", 4.0, name=f"prod_cap_{i}")
        obj[bi] = 1.0
        budget[bi] = 1.0
    oracle_solver.add_constraint(budget, "<=", 3.0, name="b_budget")
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_obj = oracle_result.objective_value

    cap_idx, b_idx = cols.index("cap"), cols.index("b")
    cap_value = int(rows[0][cap_idx])
    for r in rows:
        assert int(r[b_idx]) * cap_value <= 4, "bilinear constraint violated"
    decidb_obj = sum(int(r[b_idx]) for r in rows) + cap_value
    assert abs(decidb_obj - oracle_obj) < ORACLE_GAP, f"Objective mismatch: DeciDB={decidb_obj}, Oracle={oracle_obj}"
    # The rows are alike: the oracle's b_i is DeciDB's row i.
    judge_against_oracle(rows, cols, oracle_result, by_template({"b": "b_{row}", "cap": "cap"}))


def test_scalar_with_not_equal(decidb_cli, oracle_solver):
    """`cap <> 8` on a query-wide decision goes through the Big-M disjunction,
    which adds a global auxiliary binary — the block immediately above the
    scalar's.

    The objective pushes `cap` to its ceiling, and `<> 8` is the only thing
    stopping it, so the answer is `cap = 7` exactly when the indicator is wired
    to the scalar's column and not to a neighbour's.
    """
    rows, cols = decidb_cli.execute(
        """
        SELECT c_custkey, x, cap
        FROM customer
        WHERE c_custkey <= 20
        DECIDE x(INT), per (): cap(INT)
        SUCH THAT x <= cap AND cap <= 8 AND cap <> 8
        MAXIMIZE SUM(x)
    """
    )
    assert len(rows) > 1
    cap_idx = cols.index("cap")
    caps = {int(r[cap_idx]) for r in rows}
    assert len(caps) == 1, f"cap must be one value, got {caps}"

    # cap <> 8 over the integers: cap <= 7 or cap >= 9, one side chosen by a binary.
    big_m = 20.0
    oracle_solver.create_model("scalar_not_equal")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0, ub=8.0)
    oracle_solver.add_variable("ne_side", VarType.BINARY)
    oracle_solver.add_constraint({"cap": 1.0, "ne_side": -big_m}, "<=", 7.0, name="ne_below")
    oracle_solver.add_constraint({"cap": 1.0, "ne_side": -big_m}, ">=", 9.0 - big_m, name="ne_above")
    x_names = [f"x_{i}" for i in range(len(rows))]
    for i, name in enumerate(x_names):
        oracle_solver.add_variable(name, VarType.INTEGER, lb=0.0)
        oracle_solver.add_constraint({name: 1.0, "cap": -1.0}, "<=", 0.0, name=f"x_le_cap_{i}")
    oracle_solver.set_objective({name: 1.0 for name in x_names}, ObjSense.MAXIMIZE)
    # The rows are alike: the oracle's x_i is DeciDB's row i.
    judge_against_oracle(rows, cols, oracle_solver.solve(), by_template({"x": "x_{row}", "cap": "cap"}))


# ---------------------------------------------------------------------------
# Test 10: A scalar on the RHS of a reduced constraint (the canonicalization refactor)
# ---------------------------------------------------------------------------


def test_scalar_as_aggregate_rhs(decidb_cli, oracle_solver):
    """`SUM(x) <= cap` — the paper's §3.1 shape, with the decision on the *bound*.

    Rejected until the canonicalization refactor, which made the binder's constraint gate
    side-agnostic: it now accepts a comparison when either side bears a decision
    and lets `DecideCanonicalizer` move `cap` onto the model side (K1). Nothing
    new happens downstream — `SUM(x) - cap <= 0` is the shape B.3 already landed,
    where a query-wide decision is a legal row-invariant term of a reduced
    constraint.

    The instance is priced so the optimum is interior rather than all-zero: one
    unit of cap unlocks one unit of SUM(x), worth 3, and costs 2, so cap is pushed
    to its own ceiling of 12 and SUM(x) follows it. That is what makes the test
    discriminate — a formulation that charged for `cap` once per row would pay
    2 * n per unit and collapse the answer to cap = 0.
    """
    rows, cols = decidb_cli.execute(
        """
            SELECT c_custkey, x, cap
            FROM customer WHERE c_custkey <= 20
            DECIDE x(INT), per (): cap(INT)
            SUCH THAT SUM(x) <= cap AND cap <= 12 AND x <= 12
            MAXIMIZE 3 * SUM(x) - 2 * cap
        """
    )
    n = len(rows)
    assert n > 1

    oracle_solver.create_model("scalar_as_aggregate_rhs")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0, ub=12.0)
    obj = {"cap": -2.0}
    reduced = {"cap": -1.0}
    for i in range(n):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=12.0)
        obj[f"x_{i}"] = 3.0
        reduced[f"x_{i}"] = 1.0
    oracle_solver.add_constraint(reduced, "<=", 0.0, name="sum_le_cap")
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_obj = oracle_result.objective_value

    cap_idx, x_idx = cols.index("cap"), cols.index("x")
    cap_value = int(rows[0][cap_idx])
    assert all(int(r[cap_idx]) == cap_value for r in rows), "cap is not query-wide"
    total_x = sum(int(r[x_idx]) for r in rows)
    assert total_x <= cap_value, f"SUM(x)={total_x} exceeds cap={cap_value}"
    decidb_obj = 3.0 * total_x - 2.0 * cap_value
    assert abs(decidb_obj - oracle_obj) < ORACLE_GAP, f"Objective mismatch: DeciDB={decidb_obj}, Oracle={oracle_obj}"
    # The rows are alike: the oracle's x_i is DeciDB's row i.
    judge_against_oracle(rows, cols, oracle_result, by_template({"x": "x_{row}", "cap": "cap"}))


def test_scalar_as_aggregate_rhs_with_per(decidb_cli, duckdb_conn, oracle_solver):
    """The same shape under `per c_nationkey:`, which is exactly the paper's §3.1 constraint.

    `per` is what makes the query-wide reading observable: the single `cap` column
    now appears in *several* rows of the solver matrix, one per nation, so a
    formulation that duplicated it per partition would let each group spend its own
    cap and would report a larger objective.
    """
    rows, cols = decidb_cli.execute(
        """
            SELECT c_custkey, c_nationkey, x, cap
            FROM customer WHERE c_custkey <= 40
            DECIDE x(INT), per (): cap(INT)
            SUCH THAT per c_nationkey: sum(x) by (c_nationkey) <= cap AND cap <= 12 AND x <= 12
            MAXIMIZE 3 * SUM(x) - 2 * cap
        """
    )
    n = len(rows)
    assert n > 1

    customers = duckdb_conn.execute("SELECT c_custkey, c_nationkey FROM customer WHERE c_custkey <= 40").fetchall()
    groups = [nation for _, nation in customers]
    assert len(groups) == n
    assert len(set(groups)) > 1, "PER needs more than one partition to discriminate"

    oracle_solver.create_model("scalar_as_aggregate_rhs_per")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0, ub=12.0)
    obj = {"cap": -2.0}
    per_group = {}
    for custkey, nation in customers:
        oracle_solver.add_variable(f"x_{custkey}", VarType.INTEGER, lb=0.0, ub=12.0)
        obj[f"x_{custkey}"] = 3.0
        per_group.setdefault(nation, {"cap": -1.0})[f"x_{custkey}"] = 1.0
    for g, row in per_group.items():
        oracle_solver.add_constraint(row, "<=", 0.0, name=f"sum_le_cap_{g}")
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_obj = oracle_result.objective_value

    cap_idx, x_idx, nat_idx = cols.index("cap"), cols.index("x"), cols.index("c_nationkey")
    cap_value = int(rows[0][cap_idx])
    assert all(int(r[cap_idx]) == cap_value for r in rows), "cap is not query-wide"
    totals = {}
    for r in rows:
        totals[r[nat_idx]] = totals.get(r[nat_idx], 0) + int(r[x_idx])
    for g, total in totals.items():
        assert total <= cap_value, f"group {g}: SUM(x)={total} exceeds cap={cap_value}"
    decidb_obj = 3.0 * sum(int(r[x_idx]) for r in rows) - 2.0 * cap_value
    assert abs(decidb_obj - oracle_obj) < ORACLE_GAP, f"Objective mismatch: DeciDB={decidb_obj}, Oracle={oracle_obj}"
    judge_against_oracle(rows, cols, oracle_result, by_template({"x": "x_{c_custkey}", "cap": "cap"}))


# ---------------------------------------------------------------------------
# Test 11: A scalar in the diagnostics relation
# ---------------------------------------------------------------------------


@pytest.mark.smoke
def test_unbounded_scalar_reports_a_single_instance(decidb_cli):
    """An unbounded scalar has one instance, so the finding names the decision and its
    direction and stops — no count and no categorical slice, because there is no subset
    of rows to describe.
    """
    script = (
        ".mode csv\n"
        "DIAGNOSE SELECT c_custkey, x, cap FROM customer WHERE c_custkey <= 20\n"
        "DECIDE x(INT), per (): cap(INT)\n"
        "SUCH THAT x <= 5\n"
        "MAXIMIZE SUM(x) + cap;\n"
    )
    result = decidb_cli.execute_script(script)
    rows = list(csv.DictReader(io.StringIO(result.stdout)))

    assert rows and {r["state"] for r in rows} == {"unbounded"}
    assert [r["clause"] for r in rows] == ["cap"]
    assert rows[0]["edit_source"] == "runaway_+inf"
    assert rows[0]["amount"] == "NULL", "a query-wide decision has no row subset to count"
    assert rows[0]["group"] == "NULL", "a query-wide decision has no slice to name"


# ---------------------------------------------------------------------------
# Test 12: The scalar's coefficient through the two reducer desugarings
# ---------------------------------------------------------------------------
#
# `norm(e, 1)` desugars to `SUM(ABS(e))` and a quadratic objective desugars to
# `SUM(POWER(e, 2))`. Both put the scalar inside a reducer body mixed with
# row-varying data, so both have to pick up the same per-row weighting the plain
# `SUM(data * cap)` path was verified to use in
# `test_scalar_times_data_inside_reducer_is_weighted_by_row_data`. The desugaring
# makes that plausible; these two tests make it checked.


def test_scalar_inside_norm_is_weighted_per_row(decidb_cli, duckdb_conn, oracle_solver):
    """`norm(l_linenumber * cap - 3, 1) <= 85` means `SUM_i |d_i*cap - 3| <= 85`.

    The bound is chosen so the three readings of the scalar's coefficient give
    three different answers, which is what makes the test discriminating:

      - per-row, data-weighted (correct)      -> cap = 1
      - one collapsed ABS over the totals     -> cap = 2  (|SUM(d)*cap - 3n|)
      - the data multiplier dropped           -> cap = 6  (n*|cap - 3|)

    The oracle rebuilds the L1 norm row by row from the same input data, with one
    ABS auxiliary per row, so nothing about DeciDB's desugaring is assumed.
    """
    sql = """
        SELECT l_orderkey, l_linenumber, cap
        FROM lineitem
        WHERE l_orderkey <= 20
        DECIDE per (): cap(INT)
        SUCH THAT norm(l_linenumber * cap - 3, 1) <= 85
        MAXIMIZE cap
    """
    rows, cols = decidb_cli.execute(sql)
    cap_values = {int(r[cols.index("cap")]) for r in rows}
    assert len(cap_values) == 1, f"cap must be one value, got {cap_values}"
    cap_value = cap_values.pop()

    data = [
        r[0]
        for r in duckdb_conn.execute(
            """
        SELECT CAST(l_linenumber AS BIGINT) FROM lineitem WHERE l_orderkey <= 20
    """
        ).fetchall()
    ]
    assert len(data) == len(rows), "oracle and DeciDB must see the same rows"

    oracle_solver.create_model("scalar_in_norm_l1")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0, ub=100.0)
    abs_sum = {}
    for i, d in enumerate(data):
        ai = f"a_{i}"
        oracle_solver.add_variable(ai, VarType.CONTINUOUS, lb=0.0)
        # a_i >= +(d*cap - 3) and a_i >= -(d*cap - 3), i.e. a_i >= |d*cap - 3|.
        oracle_solver.add_constraint({"cap": float(d), ai: -1.0}, "<=", 3.0, name=f"abs_pos_{i}")
        oracle_solver.add_constraint({"cap": -float(d), ai: -1.0}, "<=", -3.0, name=f"abs_neg_{i}")
        abs_sum[ai] = 1.0
    oracle_solver.add_constraint(abs_sum, "<=", 85.0, name="l1_norm")
    oracle_solver.set_objective({"cap": 1.0}, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()
    oracle_cap = oracle_result.objective_value

    # The fixture is only meaningful if the wrong readings would show.
    n, total = len(data), sum(data)
    collapsed = max(c for c in range(101) if abs(total * c - 3 * n) <= 85)
    unweighted = max(c for c in range(101) if n * abs(c - 3) <= 85)
    assert (
        oracle_cap != collapsed and oracle_cap != unweighted
    ), "fixture no longer separates the correct weighting from the misreadings"

    assert abs(cap_value - oracle_cap) < ORACLE_GAP, f"cap mismatch: DeciDB={cap_value}, Oracle={oracle_cap}"
    assert sum(abs(d * cap_value - 3) for d in data) <= 85, "L1 norm bound violated"
    judge_against_oracle(rows, cols, oracle_result, by_template({"cap": "cap"}))


def test_scalar_inside_quadratic_objective_is_weighted_per_row(decidb_cli, duckdb_conn, oracle_solver):
    """`MINIMIZE SUM(POWER(l_linenumber * cap - 4, 2))` weights cap^2 by SUM(d^2)
    and cap by SUM(d), not by the row count.

    `cap` is REAL so the optimum is the continuous least-squares point
    `4*SUM(d)/SUM(d^2)`, an interior value no misreading lands on by accident:
    dropping the data multiplier would put the optimum at 4. Declaring it REAL
    also keeps the model a plain QP, so this runs on both backends rather than
    needing Gurobi's MIQP.

    The oracle accumulates the expansion `(d*cap - 4)^2 = d^2*cap^2 - 8d*cap + 16`
    one row at a time from the input data.
    """
    sql = """
        SELECT l_orderkey, l_linenumber, cap
        FROM lineitem
        WHERE l_orderkey <= 20
        DECIDE per (): cap(REAL)
        SUCH THAT cap >= 0 AND cap <= 10
        MINIMIZE SUM(POWER(l_linenumber * cap - 4, 2))
    """
    rows, cols = decidb_cli.execute(sql)
    cap_values = {float(r[cols.index("cap")]) for r in rows}
    assert len(cap_values) == 1, f"cap must be one value, got {cap_values}"
    cap_value = cap_values.pop()

    data = [
        r[0]
        for r in duckdb_conn.execute(
            """
        SELECT CAST(l_linenumber AS BIGINT) FROM lineitem WHERE l_orderkey <= 20
    """
        ).fetchall()
    ]
    assert len(data) == len(rows), "oracle and DeciDB must see the same rows"

    oracle_solver.create_model("scalar_in_quadratic_objective")
    oracle_solver.add_variable("cap", VarType.CONTINUOUS, lb=0.0, ub=10.0)
    quad, linear, constant = {("cap", "cap"): 0.0}, {"cap": 0.0}, 0.0
    for d in data:
        quad[("cap", "cap")] += float(d) * float(d)
        linear["cap"] += -8.0 * float(d)
        constant += 16.0
    oracle_solver.set_quadratic_objective(linear, quad, ObjSense.MINIMIZE, constant=constant)
    oracle_result = oracle_solver.solve()

    # a separation margin: no oracle side, so not WHOLE
    assert abs(cap_value - 4.0) > 0.5, "cap landed on the row-count-weighted optimum; the data weight was lost"

    oracle_cap = oracle_result.variable_values["cap"]
    assert abs(cap_value - oracle_cap) < ORACLE_GAP, f"cap mismatch: DeciDB={cap_value}, Oracle={oracle_cap}"

    decidb_obj = sum((float(d) * cap_value - 4.0) ** 2 for d in data)
    assert (
        abs(decidb_obj - oracle_result.objective_value) < QUADRATIC
    ), f"Objective mismatch: DeciDB={decidb_obj}, Oracle={oracle_result.objective_value}"
    judge_against_oracle(rows, cols, oracle_result, by_template({"cap": "cap"}), tolerance=QUADRATIC)
