"""Tests for quadratic constraints (POWER(expr, 2) in SUCH THAT).

Covers QCQP: quadratic constraints with linear or quadratic objectives.
Each correctness test formulates the same QCQP in gurobipy using the
``set_quadratic_objective`` / ``add_quadratic_constraint`` oracle API and
judges DeciDB's rows against the whole oracle model (``_assert_oracle_obj``).

Expansion rules used throughout:
  POWER(x - t, 2)             = x^2 - 2·t·x + t^2
  POWER(w·x - t, 2)           = w^2·x^2 - 2·w·t·x + t^2
  SUM(POWER(x_i - t_i, 2)) ≤ K  ⇔  Q = diag(1), linear = {-2·t_i}, rhs = K - Σ t_i^2

Tests that produce quadratic constraints are wrapped with ``@_expect_gurobi``
since HiGHS rejects Q-constraints; when that happens, the oracle check is
skipped and we verify the rejection message instead.

Cites: guide §3, guide §3.1.
"""

import functools
from dataclasses import dataclass

import pytest

from testkit.harness.output import ERROR_HEADER, DeciDBCliError
from testkit.judge.alignment import Alignment, by_data, by_template, unaligned
from testkit.judge.answer import JudgeFailure, judge_against_oracle
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import QUADRATIC, SQUARE
from testkit.judge.errors import INFEASIBLE, assert_installation_gap


@dataclass(frozen=True, eq=False)
class _Answer:
    """DeciDB's rows and columns, and whether the solver proved them optimal."""

    rows: list[tuple]
    cols: list[str]
    proven: bool


#: The SUBOPTIMAL answers the running test has not judged yet: ``_expect_gurobi`` fails a test that leaves one.
_UNJUDGED: list[_Answer] = []


def _run(cli, sql) -> _Answer:
    """``sql``'s answer. Gurobi may end a non-convex QCQP SUBOPTIMAL: a feasible incumbent it could not prove optimal,
    which DeciDB returns with a caveat on stderr. That answer is judged as any other, its optimality aside
    (``_assert_oracle_obj``), and its caveat must be printed: stderr holds a line besides the ``DECIDB_STATUS:``
    marker, and no error. The marker, not the caveat's wording, says the answer is SUBOPTIMAL."""
    try:
        rows, cols = cli.execute(sql)
        return _Answer(rows, cols, proven=True)
    except DeciDBCliError as error:
        if error.status != "SUBOPTIMAL":
            raise
        assert error.message.strip() and not ERROR_HEADER.search(error.message), error.message
        answer = _Answer(error.rows, error.columns, proven=False)
        _UNJUDGED.append(answer)
        return answer


def _expect_gurobi(func):
    """Decorator: run the test, and accept a HiGHS quadratic rejection as passing. Every SUBOPTIMAL answer the test
    reads must be judged (``_run``)."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        _UNJUDGED.clear()
        try:
            func(*args, **kwargs)
        except DeciDBCliError as e:
            assert_installation_gap(kwargs["decidb_cli"].backend(), str(e))
            return
        assert not _UNJUDGED, f"a SUBOPTIMAL answer the test never judged: {_UNJUDGED}"

    return wrapper


def _assert_oracle_obj(oracle_solver, answer: _Answer, align: Alignment, decidb_obj, tol=SQUARE) -> bool:
    """Solve the oracle and judge ``answer``'s rows, lined up by ``align``, against its whole model: bounds, whole
    values, every constraint and, for an answer the solver proved optimal, ``decidb_obj`` against the optimum. Return
    whether the answer is proven optimal, so a test checks a property of the optimum only then.

    The tolerance is looser than the linear suite's 1e-4 because QCQP
    constraints of the form ``POWER(expr, 2) <= 0`` are only satisfied to
    Gurobi's feasibility tolerance (~1e-6). A small residual in the
    quadratic constraint translates into a proportional drift in the
    variable values and thus the objective. 5e-2 comfortably rejects real
    encoding bugs (which would differ by orders of magnitude) while
    accommodating legitimate solver noise.
    """
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL, f"Oracle failed to solve: status={result.status}"
    assert answer.proven or align.reason is None, "a SUBOPTIMAL answer that prints no decision cannot be judged"
    restated = decidb_obj if answer.proven else None
    judge_against_oracle(
        answer.rows, answer.cols, result, align, restated_objective=restated, tolerance=tol, objective=answer.proven
    )
    if answer in _UNJUDGED:
        _UNJUDGED.remove(answer)
    return answer.proven


def _aggregate_sq_dev(data, target_idx, rhs, weight_idx=None):
    """Build ``linear``, ``quadratic``, and adjusted ``rhs`` for
    ``SUM(POWER(w_i·x_i - t_i, 2)) [sense] rhs`` across rows. Returns a tuple
    ``(linear, quadratic, adjusted_rhs)`` suitable for ``add_quadratic_constraint``.
    """
    linear, quadratic = {}, {}
    constant = 0.0
    for i, row in enumerate(data):
        t = float(row[target_idx])
        w = 1.0 if weight_idx is None else float(row[weight_idx])
        xn = f"x_{i}"
        linear[xn] = -2.0 * w * t
        quadratic[(xn, xn)] = w * w
        constant += t * t
    return linear, quadratic, rhs - constant


@_expect_gurobi
def test_aggregate_quadratic_constraint_data_only_offset(decidb_cli, oracle_solver):
    """Quadratic aggregate constraints subtract fixed LHS offsets from RHS."""
    answer = _run(
        decidb_cli,
        """
        SELECT id, ROUND(x, 4) AS x, target, cost
        FROM (
            VALUES (1, 1.0, 1.0), (2, 2.0, 2.0)
        ) t(id, target, cost)
        DECIDE x(REAL)
        SUCH THAT x >= 0 AND x <= 10
            AND SUM(POWER(x - target, 2) + cost) <= 3
        MAXIMIZE SUM(x)
    """,
    )
    data = [(1, 1.0, 1.0), (2, 2.0, 2.0)]
    oracle_solver.create_model("qcp_data_only_offset")
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=10.0)
    # Σ((x_i - t_i)^2 + cost_i) <= 3: the costs move to the right-hand side.
    linear, quadratic, adj_rhs = _aggregate_sq_dev(data, 1, 3.0 - sum(cost for _, _, cost in data))
    oracle_solver.add_quadratic_constraint(linear=linear, quadratic=quadratic, sense="<=", rhs=adj_rhs, name="budget")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(data))}, ObjSense.MAXIMIZE)
    x_col = answer.cols.index("x")
    _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), sum(float(r[x_col]) for r in answer.rows))


# ===================================================================
# Category 1: Core Correctness
# ===================================================================


class TestQuadraticConstraintCorrectness:
    """Core correctness — each QCQP is independently formulated in gurobipy."""

    @_expect_gurobi
    def test_zero_budget_forces_exact_match(self, decidb_cli, duckdb_conn, oracle_solver):
        """``POWER(x - target, 2) <= 0`` per-row forces ``x = target`` exactly."""
        data_sql = """
            SELECT 1 AS id, 10.0 AS target UNION ALL
            SELECT 2, 25.0 UNION ALL
            SELECT 3, 40.0
        """
        sql = f"""
            WITH data AS ({data_sql})
            SELECT id, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND POWER(x - target, 2) <= 0
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = duckdb_conn.execute(f"SELECT CAST(id AS BIGINT), CAST(target AS DOUBLE) FROM ({data_sql})").fetchall()

        oracle_solver.create_model("qcp_zero_budget")
        n = len(data)
        for i in range(n):
            oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=100.0)
            # Per-row POWER(x_i - t_i, 2) <= 0 ⇔ (x_i - t_i)^2 ≤ 0 ⇔ x_i = t_i
            t = float(data[i][1])
            oracle_solver.add_quadratic_constraint(
                linear={f"x_{i}": -2.0 * t},
                quadratic={(f"x_{i}", f"x_{i}"): 1.0},
                sense="<=",
                rhs=-t * t,
                name=f"tight_{i}",
            )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)

    @_expect_gurobi
    def test_aggregate_budget_with_linear_objective(self, decidb_cli, duckdb_conn, oracle_solver):
        """MAXIMIZE SUM(x) SUBJECT TO SUM(POWER(x - t, 2)) <= budget.

        Compares two budgets (tight + loose) and oracle-verifies both.
        """
        data_sql = """
            SELECT 1 AS id, 10.0 AS target UNION ALL
            SELECT 2, 20.0 UNION ALL
            SELECT 3, 30.0
        """
        base_sql = f"""
            WITH data AS ({data_sql})
            SELECT id, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(POWER(x - target, 2)) <= {{budget}}
            MAXIMIZE SUM(x)
        """
        data = duckdb_conn.execute(f"SELECT CAST(id AS BIGINT), CAST(target AS DOUBLE) FROM ({data_sql})").fetchall()
        n = len(data)

        for budget in (3.0, 75.0):
            answer = _run(decidb_cli, base_sql.format(budget=budget))
            rows, cols = answer.rows, answer.cols

            oracle_solver.create_model(f"qcp_agg_budget_{int(budget)}")
            for i in range(n):
                oracle_solver.add_variable(
                    f"x_{i}",
                    VarType.CONTINUOUS,
                    lb=0.0,
                    ub=100.0,
                )
            linear, quadratic, adj_rhs = _aggregate_sq_dev(data, 1, budget)
            oracle_solver.add_quadratic_constraint(
                linear=linear,
                quadratic=quadratic,
                sense="<=",
                rhs=adj_rhs,
                name="agg_budget",
            )
            oracle_solver.set_objective(
                {f"x_{i}": 1.0 for i in range(n)},
                ObjSense.MAXIMIZE,
            )

            x_col = cols.index("x")
            decidb_obj = sum(float(r[x_col]) for r in rows)
            _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)

    @_expect_gurobi
    def test_multi_variable_inner_expression(self, decidb_cli, duckdb_conn, oracle_solver):
        """POWER(2·x + y - c, 2) ≤ 0 forces ``2x + y = c`` exactly (off-diagonal Q).

        Expansion: (2x + y - c)^2 = 4x^2 + 4xy + y^2 - 4cx - 2cy + c^2.
        """
        sql = """
            WITH data AS (SELECT 1 AS id, 5.0 AS c)
            SELECT id, ROUND(x, 4) AS x, ROUND(y, 4) AS y
            FROM data
            DECIDE x(REAL), y(REAL)
            SUCH THAT x >= 0 AND x <= 10
                AND y >= 0 AND y <= 10
                AND POWER(2*x + y - c, 2) <= 0
            MAXIMIZE SUM(x + y)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols

        oracle_solver.create_model("qcp_cross_terms")
        oracle_solver.add_variable("x", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        oracle_solver.add_variable("y", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        c = 5.0
        oracle_solver.add_quadratic_constraint(
            linear={"x": -4.0 * c, "y": -2.0 * c},
            quadratic={("x", "x"): 4.0, ("x", "y"): 4.0, ("y", "y"): 1.0},
            sense="<=",
            rhs=-c * c,
            name="hyperplane",
        )
        oracle_solver.set_objective({"x": 1.0, "y": 1.0}, ObjSense.MAXIMIZE)

        xv = float(rows[0][cols.index("x")])
        yv = float(rows[0][cols.index("y")])
        decidb_obj = xv + yv
        _assert_oracle_obj(oracle_solver, answer, by_template({"x": "x", "y": "y"}), decidb_obj)

    @_expect_gurobi
    def test_negated_power(self, decidb_cli, duckdb_conn, oracle_solver):
        """SUM(-POWER(x - t, 2)) >= -50 ⇔ SUM(POWER(x - t, 2)) <= 50.

        Oracle checks objective for the (equivalent) negated form directly.
        """
        sql = """
            WITH data AS (
                SELECT 1 AS id, 10.0 AS target UNION ALL
                SELECT 2, 20.0 UNION ALL
                SELECT 3, 30.0
            )
            SELECT id, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(-POWER(x - target, 2)) >= -50
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = [(1, 10.0), (2, 20.0), (3, 30.0)]
        n = len(data)

        oracle_solver.create_model("qcp_negated")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        # -(x_i - t_i)^2 >= -K  ⇔  (x_i - t_i)^2 <= K across all rows.
        linear, quadratic, adj_rhs = _aggregate_sq_dev(data, 1, 50.0)
        oracle_solver.add_quadratic_constraint(
            linear=linear,
            quadratic=quadratic,
            sense="<=",
            rhs=adj_rhs,
            name="neg_power",
        )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)

    @_expect_gurobi
    def test_scaled_power(self, decidb_cli, duckdb_conn, oracle_solver):
        """SUM(2·POWER(x - t, 2)) <= 100  ⇔  SUM(POWER(x - t, 2)) <= 50."""
        sql = """
            WITH data AS (
                SELECT 1 AS id, 10.0 AS target UNION ALL
                SELECT 2, 20.0 UNION ALL
                SELECT 3, 30.0
            )
            SELECT id, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(2 * POWER(x - target, 2)) <= 100
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = [(1, 10.0), (2, 20.0), (3, 30.0)]
        n = len(data)

        oracle_solver.create_model("qcp_scaled")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        # 2·(x-t)^2 ≤ 100 scales both linear and quadratic parts by 2.
        base_lin, base_quad, base_rhs = _aggregate_sq_dev(data, 1, 50.0)
        linear = {k: 2.0 * v for k, v in base_lin.items()}
        quadratic = {k: 2.0 * v for k, v in base_quad.items()}
        # The constant Σ t^2 gets scaled too: rhs_adj = 100 - 2·Σt^2 = 2·(50 - Σt^2).
        oracle_solver.add_quadratic_constraint(
            linear=linear,
            quadratic=quadratic,
            sense="<=",
            rhs=2.0 * base_rhs,
            name="scaled",
        )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)

    @_expect_gurobi
    def test_query_wide_subquery_scales_squared_reducer(self, decidb_cli, oracle_solver):
        """A flattened scalar subquery factor is evaluated once before Q construction.

        The factor is deliberately outside SUM, which is the canonical scaled-reducer
        shape: ``3 * SUM(POWER(x, 2)) <= 75``.
        """
        sql = """
            SELECT id, ROUND(x, 4) AS x
            FROM (VALUES (1), (2)) data(id)
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND (SELECT max(s) FROM (VALUES (3.0)) scale(s))
                    * SUM(POWER(x, 2)) <= 75
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols

        oracle_solver.create_model("qcp_query_wide_scale")
        for i in range(2):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        oracle_solver.add_quadratic_constraint(
            linear={},
            quadratic={(f"x_{i}", f"x_{i}"): 3.0 for i in range(2)},
            sense="<=",
            rhs=75.0,
            name="query_wide_scale",
        )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(2)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        _assert_oracle_obj(oracle_solver, answer, by_data([(1,), (2,)], ["x"]), sum(float(r[x_col]) for r in rows))

    @_expect_gurobi
    def test_data_dependent_coefficients(self, decidb_cli, duckdb_conn, oracle_solver):
        """POWER(w·x - t, 2) ≤ 0 forces ``x = t/w`` per row."""
        sql = """
            WITH data AS (
                SELECT 1 AS id, 2.0 AS weight, 10.0 AS target UNION ALL
                SELECT 2, 1.0, 5.0 UNION ALL
                SELECT 3, 3.0, 15.0
            )
            SELECT id, ROUND(x, 4) AS x, weight, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(POWER(weight * x - target, 2)) <= 0
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = duckdb_conn.execute(
            """
            SELECT CAST(id AS BIGINT), CAST(weight AS DOUBLE), CAST(target AS DOUBLE) FROM (
                SELECT 1 AS id, 2.0 AS weight, 10.0 AS target UNION ALL
                SELECT 2, 1.0, 5.0 UNION ALL
                SELECT 3, 3.0, 15.0
            )
        """
        ).fetchall()
        n = len(data)

        oracle_solver.create_model("qcp_data_dep_coef")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        linear, quadratic, adj_rhs = _aggregate_sq_dev(
            data,
            target_idx=2,
            rhs=0.0,
            weight_idx=1,
        )
        oracle_solver.add_quadratic_constraint(
            linear=linear,
            quadratic=quadratic,
            sense="<=",
            rhs=adj_rhs,
            name="weighted",
        )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)


# ===================================================================
# Category 2: Syntax Variants
# ===================================================================

_SYNTAX_DATA_SQL = """
    SELECT 1 AS id, 10.0 AS target UNION ALL
    SELECT 2, 20.0 UNION ALL
    SELECT 3, 30.0
"""

_SYNTAX_TARGETS = [(1, 10.0), (2, 20.0), (3, 30.0)]


def _run_syntax_variant(
    decidb_cli,
    oracle_solver,
    *,
    test_id,
    constraint_expr,
):
    """Build the same budgeted SUM-of-squared-deviation QCP with different
    constraint syntax and oracle-verify the objective."""
    sql = f"""
        WITH data AS ({_SYNTAX_DATA_SQL})
        SELECT id, ROUND(x, 4) AS x FROM data
        DECIDE x(REAL)
        SUCH THAT x >= 0 AND x <= 100
            AND SUM({constraint_expr}) <= 50
        MAXIMIZE SUM(x)
    """
    answer = _run(decidb_cli, sql)
    rows, cols = answer.rows, answer.cols

    oracle_solver.create_model(test_id)
    n = len(_SYNTAX_TARGETS)
    for i in range(n):
        oracle_solver.add_variable(
            f"x_{i}",
            VarType.CONTINUOUS,
            lb=0.0,
            ub=100.0,
        )
    linear, quadratic, adj_rhs = _aggregate_sq_dev(_SYNTAX_TARGETS, 1, 50.0)
    oracle_solver.add_quadratic_constraint(
        linear=linear,
        quadratic=quadratic,
        sense="<=",
        rhs=adj_rhs,
        name="budget",
    )
    oracle_solver.set_objective(
        {f"x_{i}": 1.0 for i in range(n)},
        ObjSense.MAXIMIZE,
    )

    x_col = cols.index("x")
    decidb_obj = sum(float(r[x_col]) for r in rows)
    _assert_oracle_obj(oracle_solver, answer, by_data(_SYNTAX_TARGETS, ["x"]), decidb_obj)


class TestQuadraticConstraintSyntax:
    """The POWER spelling of a square in a limit. The other spellings (`**`, a product of equal factors) are read to the
    same product by ProductReader before the clause is, and are tested in
    `suites/language/functions/test_quadratic_objectives.py` and
    `suites/pipeline/s04_canonicalizer/test_product_normal_form.py`."""

    @pytest.mark.smoke
    @_expect_gurobi
    def test_power_form(self, decidb_cli, oracle_solver):
        _run_syntax_variant(
            decidb_cli,
            oracle_solver,
            test_id="qcp_syntax_power",
            constraint_expr="POWER(x - target, 2)",
        )

    @_expect_gurobi
    def test_bare_self_product(self, decidb_cli, duckdb_conn, oracle_solver):
        """SUM(x * x) <= 75 — 3 rows, maximize SUM(x)."""
        sql = """
            WITH data AS (
                SELECT 1 AS id UNION ALL SELECT 2 UNION ALL SELECT 3
            )
            SELECT id, ROUND(x, 4) AS x FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(x * x) <= 75
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols

        oracle_solver.create_model("qcp_bare_self_product")
        for i in range(3):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        oracle_solver.add_quadratic_constraint(
            linear={},
            quadratic={(f"x_{i}", f"x_{i}"): 1.0 for i in range(3)},
            sense="<=",
            rhs=75.0,
            name="sum_sq",
        )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(3)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data([(1,), (2,), (3,)], ["x"]), decidb_obj)

    @_expect_gurobi
    def test_mixed_self_product_and_bilinear(self, decidb_cli, duckdb_conn, oracle_solver):
        """SUM(x·x + x·y + y·y) <= 12 — self-products + bilinear term."""
        sql = """
            WITH data AS (SELECT 1 AS id)
            SELECT id, ROUND(x, 4) AS x, ROUND(y, 4) AS y FROM data
            DECIDE x(REAL), y(REAL)
            SUCH THAT x >= 0 AND x <= 10
                AND y >= 0 AND y <= 10
                AND SUM(x * x + x * y + y * y) <= 12
            MAXIMIZE SUM(x + y)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols

        oracle_solver.create_model("qcp_mixed_self_bilinear")
        oracle_solver.add_variable("x", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        oracle_solver.add_variable("y", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        oracle_solver.add_quadratic_constraint(
            linear={},
            quadratic={("x", "x"): 1.0, ("x", "y"): 1.0, ("y", "y"): 1.0},
            sense="<=",
            rhs=12.0,
            name="quad_form",
        )
        oracle_solver.set_objective({"x": 1.0, "y": 1.0}, ObjSense.MAXIMIZE)

        xv = float(rows[0][cols.index("x")])
        yv = float(rows[0][cols.index("y")])
        _assert_oracle_obj(oracle_solver, answer, by_template({"x": "x", "y": "y"}), xv + yv)

    @_expect_gurobi
    def test_constant_scaled_power(self, decidb_cli, duckdb_conn, oracle_solver):
        """SUM(3 · POWER(x, 2)) <= 75 — constant-scaled self-product."""
        sql = """
            WITH data AS (
                SELECT 1 AS id UNION ALL SELECT 2
            )
            SELECT id, ROUND(x, 4) AS x FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(3 * POWER(x, 2)) <= 75
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols

        oracle_solver.create_model("qcp_const_scaled")
        for i in range(2):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        oracle_solver.add_quadratic_constraint(
            linear={},
            quadratic={(f"x_{i}", f"x_{i}"): 3.0 for i in range(2)},
            sense="<=",
            rhs=75.0,
            name="scaled_sum_sq",
        )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(2)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data([(1,), (2,)], ["x"]), decidb_obj)


# ===================================================================
# Category 3: Feature Interactions
# ===================================================================


class TestQuadraticConstraintInteractions:
    """Quadratic constraints composed with `when`, `per`, and linear constraints."""

    @_expect_gurobi
    def test_when_filtering(self, decidb_cli, duckdb_conn, oracle_solver):
        """when active=1: sum(power(x - t, 2)) <= 2 — inactive rows free."""
        sql = """
            WITH data AS (
                SELECT 1 AS id, 10.0 AS target, 1 AS active UNION ALL
                SELECT 2, 20.0, 1 UNION ALL
                SELECT 3, 30.0, 0
            )
            SELECT id, ROUND(x, 4) AS x, target, active FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND when active = 1: sum(power(x - target, 2)) <= 2
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = duckdb_conn.execute(
            """
            SELECT CAST(id AS BIGINT), CAST(target AS DOUBLE), CAST(active AS BIGINT) FROM (
                SELECT 1 AS id, 10.0 AS target, 1 AS active UNION ALL
                SELECT 2, 20.0, 1 UNION ALL
                SELECT 3, 30.0, 0
            )
        """
        ).fetchall()
        n = len(data)

        oracle_solver.create_model("qcp_when")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        # Build sum-of-squared-dev over active rows only.
        active_idx = [i for i in range(n) if data[i][2] == 1]
        active_data = [(data[i][0], data[i][1]) for i in active_idx]
        linear, quadratic, adj_rhs = _aggregate_sq_dev(active_data, 1, 2.0)
        # Rename keys to match actual x_i indices
        linear = {f"x_{active_idx[k]}": v for k, (_, v) in enumerate(zip(active_idx, linear.values()))}
        quadratic = {
            (f"x_{active_idx[k]}", f"x_{active_idx[k]}"): list(quadratic.values())[k] for k in range(len(active_idx))
        }
        oracle_solver.add_quadratic_constraint(
            linear=linear,
            quadratic=quadratic,
            sense="<=",
            rhs=adj_rhs,
            name="when_active",
        )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)

    @_expect_gurobi
    def test_per_group_quadratic_constraint(self, decidb_cli, duckdb_conn, oracle_solver):
        """per grp: sum(power(x - t, 2)) by (grp) <= 10 — one quadratic constraint per group."""
        sql = """
            WITH data AS (
                SELECT 1 AS id, 'A' AS grp, 10.0 AS target UNION ALL
                SELECT 2, 'A', 15.0 UNION ALL
                SELECT 3, 'B', 30.0 UNION ALL
                SELECT 4, 'B', 35.0
            )
            SELECT id, grp, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND per grp: sum(power(x - target, 2)) by (grp) <= 10
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = duckdb_conn.execute(
            """
            SELECT CAST(id AS BIGINT), CAST(grp AS VARCHAR), CAST(target AS DOUBLE) FROM (
                SELECT 1 AS id, 'A' AS grp, 10.0 AS target UNION ALL
                SELECT 2, 'A', 15.0 UNION ALL
                SELECT 3, 'B', 30.0 UNION ALL
                SELECT 4, 'B', 35.0
            )
        """
        ).fetchall()
        n = len(data)

        oracle_solver.create_model("qcp_per_group")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        from collections import defaultdict

        groups: dict = defaultdict(list)
        for i, row in enumerate(data):
            groups[row[1]].append(i)
        for grp, idxs in groups.items():
            constant = sum(float(data[i][2]) ** 2 for i in idxs)
            linear = {f"x_{i}": -2.0 * float(data[i][2]) for i in idxs}
            quadratic = {(f"x_{i}", f"x_{i}"): 1.0 for i in idxs}
            oracle_solver.add_quadratic_constraint(
                linear=linear,
                quadratic=quadratic,
                sense="<=",
                rhs=10.0 - constant,
                name=f"per_{grp}",
            )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)

    def test_many_group_limits_on_squares_solve(self, decidb_cli_gurobi, oracle_solver):
        """One limit on squares per group, 100 groups: an ordinary solve on Gurobi.

        Fails if ``NumericFocus=2`` comes back on quadratic constraints: Gurobi then stops with numerical trouble on
        this model. Not ``@_expect_gurobi``, which would accept that error as a pass.
        """
        rows, groups = 2000, 100
        result_rows, result_cols = decidb_cli_gurobi.execute(
            f"""
            SELECT SUM(c * x) FROM (
                SELECT c, x FROM (
                    SELECT ((i * 7919) % 1000) / 10.0 - 20 AS c, i % {groups} AS k FROM range({rows}) t(i))
                DECIDE x(REAL)
                SUCH THAT per k: SUM(POWER(x, 2)) by (k) <= 25
                MAXIMIZE SUM(c * x))
        """
        )
        oracle_solver.create_model("qcp_many_groups")
        for i in range(rows):
            oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0)
        for k in range(groups):
            members = [f"x_{i}" for i in range(k, rows, groups)]
            oracle_solver.add_quadratic_constraint(
                linear={},
                quadratic={(x, x): 1.0 for x in members},
                sense="<=",
                rhs=25.0,
                name=f"per_{k}",
            )
        oracle_solver.set_objective(
            {f"x_{i}": ((i * 7919) % 1000) / 10.0 - 20 for i in range(rows)},
            ObjSense.MAXIMIZE,
        )
        total = _Answer(result_rows, result_cols, proven=True)
        _assert_oracle_obj(oracle_solver, total, unaligned("the query prints a total"), float(result_rows[0][0]))

    @_expect_gurobi
    def test_when_per_quadratic_constraint(self, decidb_cli, duckdb_conn, oracle_solver):
        """when active=1 per grp: sum(power(x - t, 2)) by (grp) <= K.

        `when` filters out inactive rows; `per` then partitions the surviving rows
        into groups and emits one quadratic constraint per group. Inactive
        rows have no constraint, so they go to the upper bound (x = 100). The
        test exercises the `when`-mask-then-`per`-group path for QCQP — the Q
        matrix per group must reference only active rows in that group.
        """
        data_sql = """
            SELECT 1 AS id, 'A' AS grp, 1 AS active, 10.0 AS target UNION ALL
            SELECT 2, 'A', 1, 12.0 UNION ALL
            SELECT 3, 'A', 0, 99.0 UNION ALL
            SELECT 4, 'B', 1, 30.0 UNION ALL
            SELECT 5, 'B', 1, 32.0 UNION ALL
            SELECT 6, 'B', 0, 99.0
        """
        sql = f"""
            WITH data AS ({data_sql})
            SELECT id, grp, active, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND when active = 1 per grp: sum(power(x - target, 2)) by (grp) <= 5
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = duckdb_conn.execute(
            f"""
            SELECT CAST(id AS BIGINT), CAST(grp AS VARCHAR),
                   CAST(active AS BIGINT), CAST(target AS DOUBLE)
            FROM ({data_sql})
        """
        ).fetchall()
        n = len(data)

        oracle_solver.create_model("qcp_when_per")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        # Build one quadratic constraint per group, using only active rows.
        from collections import defaultdict

        active_by_grp: dict = defaultdict(list)
        for i, row in enumerate(data):
            if int(row[2]) == 1:
                active_by_grp[row[1]].append(i)
        for grp, idxs in active_by_grp.items():
            constant = sum(float(data[i][3]) ** 2 for i in idxs)
            linear = {f"x_{i}": -2.0 * float(data[i][3]) for i in idxs}
            quadratic = {(f"x_{i}", f"x_{i}"): 1.0 for i in idxs}
            oracle_solver.add_quadratic_constraint(
                linear=linear,
                quadratic=quadratic,
                sense="<=",
                rhs=5.0 - constant,
                name=f"when_per_{grp}",
            )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        if not _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj):
            return  # a SUBOPTIMAL answer, judged; what follows is a property of the optimum

        # Sanity: inactive rows should hit the upper bound (free of QP cap).
        active_col = cols.index("active")
        for r in rows:
            if int(r[active_col]) == 0:
                assert abs(float(r[x_col]) - 100.0) <= QUADRATIC, (
                    f"Inactive row should be unconstrained at upper bound, "
                    f"got x={r[x_col]} for id={r[cols.index('id')]}"
                )

    @_expect_gurobi
    def test_multiple_quadratic_constraints(self, decidb_cli, duckdb_conn, oracle_solver):
        """Two quadratic constraints simultaneously."""
        sql = """
            WITH data AS (
                SELECT 1 AS id, 10.0 AS t1, 15.0 AS t2 UNION ALL
                SELECT 2, 20.0, 25.0 UNION ALL
                SELECT 3, 30.0, 35.0
            )
            SELECT id, ROUND(x, 4) AS x FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(POWER(x - t1, 2)) <= 50
                AND SUM(POWER(x - t2, 2)) <= 50
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        targets1 = [(1, 10.0), (2, 20.0), (3, 30.0)]
        targets2 = [(1, 15.0), (2, 25.0), (3, 35.0)]
        n = 3

        oracle_solver.create_model("qcp_two_constraints")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        for tag, tgts in (("t1", targets1), ("t2", targets2)):
            linear, quadratic, adj_rhs = _aggregate_sq_dev(tgts, 1, 50.0)
            oracle_solver.add_quadratic_constraint(
                linear=linear,
                quadratic=quadratic,
                sense="<=",
                rhs=adj_rhs,
                name=f"budget_{tag}",
            )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(targets1, ["x"]), decidb_obj)

    @_expect_gurobi
    def test_qcqp_quadratic_objective_and_constraint(self, decidb_cli, duckdb_conn, oracle_solver):
        """Full QCQP: quadratic in both objective and constraint.

        MINIMIZE SUM(POWER(x - preferred, 2))
        SUBJECT TO SUM(POWER(x - required, 2)) <= 50
        """
        sql = """
            WITH data AS (
                SELECT 1 AS id, 10.0 AS preferred, 20.0 AS required UNION ALL
                SELECT 2, 50.0, 30.0 UNION ALL
                SELECT 3, 30.0, 25.0
            )
            SELECT id, ROUND(x, 4) AS x, preferred, required FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(POWER(x - required, 2)) <= 50
            MINIMIZE SUM(POWER(x - preferred, 2))
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = duckdb_conn.execute(
            """
            SELECT CAST(id AS BIGINT), CAST(preferred AS DOUBLE), CAST(required AS DOUBLE) FROM (
                SELECT 1 AS id, 10.0 AS preferred, 20.0 AS required UNION ALL
                SELECT 2, 50.0, 30.0 UNION ALL
                SELECT 3, 30.0, 25.0
            )
        """
        ).fetchall()
        n = len(data)

        oracle_solver.create_model("qcqp")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        req_targets = [(data[i][0], data[i][2]) for i in range(n)]
        linear, quadratic, adj_rhs = _aggregate_sq_dev(req_targets, 1, 50.0)
        oracle_solver.add_quadratic_constraint(
            linear=linear,
            quadratic=quadratic,
            sense="<=",
            rhs=adj_rhs,
            name="required_budget",
        )
        # Objective: minimize SUM(POWER(x_i - preferred_i, 2)), dropping
        # constant Σ preferred_i^2 to match DeciDB's reported objective.
        obj_linear = {f"x_{i}": -2.0 * data[i][1] for i in range(n)}
        obj_quadratic = {(f"x_{i}", f"x_{i}"): 1.0 for i in range(n)}
        oracle_solver.set_quadratic_objective(
            obj_linear,
            obj_quadratic,
            ObjSense.MINIMIZE,
        )

        x_col = cols.index("x")
        pref_col = cols.index("preferred")
        decidb_obj = sum((float(r[x_col]) - float(r[pref_col])) ** 2 - float(r[pref_col]) ** 2 for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)

    @_expect_gurobi
    def test_mixed_linear_and_quadratic_constraints(self, decidb_cli, duckdb_conn, oracle_solver):
        """SUM(x) >= 50 AND SUM(POWER(x - t, 2)) <= 25 — mixed constraint set."""
        sql = """
            WITH data AS (
                SELECT 1 AS id, 10.0 AS target UNION ALL
                SELECT 2, 15.0 UNION ALL
                SELECT 3, 20.0
            )
            SELECT id, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(x) >= 50
                AND SUM(POWER(x - target, 2)) <= 25
            MINIMIZE SUM(POWER(x - target, 2))
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = [(1, 10.0), (2, 15.0), (3, 20.0)]
        n = len(data)

        oracle_solver.create_model("qcp_mixed_lin_quad")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        oracle_solver.add_constraint(
            {f"x_{i}": 1.0 for i in range(n)},
            ">=",
            50.0,
            name="lin",
        )
        linear, quadratic, adj_rhs = _aggregate_sq_dev(data, 1, 25.0)
        oracle_solver.add_quadratic_constraint(
            linear=linear,
            quadratic=quadratic,
            sense="<=",
            rhs=adj_rhs,
            name="quad_budget",
        )
        obj_linear = {f"x_{i}": -2.0 * data[i][1] for i in range(n)}
        obj_quadratic = {(f"x_{i}", f"x_{i}"): 1.0 for i in range(n)}
        oracle_solver.set_quadratic_objective(
            obj_linear,
            obj_quadratic,
            ObjSense.MINIMIZE,
        )

        x_col = cols.index("x")
        target_col = cols.index("target")
        decidb_obj = sum((float(r[x_col]) - float(r[target_col])) ** 2 - float(r[target_col]) ** 2 for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)


# ===================================================================
# Category 4: Variable Types
# ===================================================================


class TestQuadraticConstraintVarTypes:

    @_expect_gurobi
    def test_integer_variables(self, decidb_cli, duckdb_conn, oracle_solver):
        """MIQP with quadratic constraint."""
        sql = """
            WITH data AS (
                SELECT 1 AS id, 10 AS target UNION ALL
                SELECT 2, 20 UNION ALL
                SELECT 3, 30
            )
            SELECT id, x, target FROM data
            DECIDE x(INT)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(POWER(x - target, 2)) <= 6
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = [(1, 10.0), (2, 20.0), (3, 30.0)]
        n = len(data)

        oracle_solver.create_model("qcp_integer_vars")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.INTEGER,
                lb=0.0,
                ub=100.0,
            )
        linear, quadratic, adj_rhs = _aggregate_sq_dev(data, 1, 6.0)
        oracle_solver.add_quadratic_constraint(
            linear=linear,
            quadratic=quadratic,
            sense="<=",
            rhs=adj_rhs,
            name="budget_int",
        )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)

    @_expect_gurobi
    def test_table_scoped_variables(self, decidb_cli, duckdb_conn, oracle_solver):
        """x declared per items.item with a quadratic constraint.

        Each distinct ``item`` value yields one x variable; all rows of the
        same item share that x. The inner SUM(POWER(x - target, 2)) then
        touches the same x across rows of the same item.
        """
        sql = """
            WITH items AS (
                SELECT 'A' AS item, 10.0 AS target UNION ALL
                SELECT 'A', 12.0 UNION ALL
                SELECT 'B', 20.0 UNION ALL
                SELECT 'B', 22.0
            )
            SELECT item, ROUND(x, 4) AS x, target FROM items
            DECIDE per items.item: x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND SUM(POWER(x - target, 2)) <= 20
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = duckdb_conn.execute(
            """
            SELECT CAST(item AS VARCHAR), CAST(target AS DOUBLE) FROM (
                SELECT 'A' AS item, 10.0 AS target UNION ALL
                SELECT 'A', 12.0 UNION ALL
                SELECT 'B', 20.0 UNION ALL
                SELECT 'B', 22.0
            )
        """
        ).fetchall()

        oracle_solver.create_model("qcp_table_scoped")
        items = sorted({r[0] for r in data})
        for it in items:
            oracle_solver.add_variable(
                f"x_{it}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
        # Inner SUM: for each row, coefficient maps to the per-item variable.
        linear: dict = {}
        quadratic: dict = {}
        constant = 0.0
        for row in data:
            it = row[0]
            t = float(row[1])
            key = f"x_{it}"
            linear[key] = linear.get(key, 0.0) - 2.0 * t
            quadratic[(key, key)] = quadratic.get((key, key), 0.0) + 1.0
            constant += t * t
        oracle_solver.add_quadratic_constraint(
            linear=linear,
            quadratic=quadratic,
            sense="<=",
            rhs=20.0 - constant,
            name="agg_budget",
        )
        # Objective: SUM(x) over rows = (rows per item) * x_item.
        from collections import Counter

        cnt = Counter(r[0] for r in data)
        oracle_solver.set_objective(
            {f"x_{it}": float(cnt[it]) for it in items},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_template({"x": "x_{item}"}), decidb_obj)


# ===================================================================
# Category 5: Edge Cases
# ===================================================================


class TestQuadraticConstraintEdgeCases:

    def test_infeasible_negative_budget(self, decidb_cli_gurobi, duckdb_conn, oracle_solver):
        """POWER(x, 2) <= -1 is unsatisfiable. Oracle should also report INFEASIBLE.

        Gurobi-only: reaching the infeasibility verdict at all needs a backend that can
        load a quadratic constraint. HiGHS declares it cannot, so the plan-time gate
        refuses on host grounds and the query never gets far enough to be infeasible.
        """
        sql = """
            WITH data AS (SELECT 1 AS id)
            SELECT id, x FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 10
                AND POWER(x, 2) <= -1
            MAXIMIZE SUM(x)
        """
        decidb_cli_gurobi.assert_error(sql, match=INFEASIBLE)

        oracle_solver.create_model("qcp_infeasible")
        oracle_solver.add_variable("x", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        oracle_solver.add_quadratic_constraint(
            linear={},
            quadratic={("x", "x"): 1.0},
            sense="<=",
            rhs=-1.0,
            name="infeasible",
        )
        oracle_solver.set_objective({"x": 1.0}, ObjSense.MAXIMIZE)
        assert oracle_solver.solve().status == SolverStatus.INFEASIBLE

    @_expect_gurobi
    def test_single_row(self, decidb_cli, duckdb_conn, oracle_solver):
        """Single-row POWER(x - target, 2) <= 4 degenerates to x ∈ [3, 7]."""
        sql = """
            WITH data AS (SELECT 1 AS id, 5.0 AS target)
            SELECT id, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND POWER(x - target, 2) <= 4
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols

        oracle_solver.create_model("qcp_single_row")
        oracle_solver.add_variable("x", VarType.CONTINUOUS, lb=0.0, ub=100.0)
        oracle_solver.add_quadratic_constraint(
            linear={"x": -10.0},
            quadratic={("x", "x"): 1.0},
            sense="<=",
            rhs=4.0 - 25.0,
            name="bound",
        )
        oracle_solver.set_objective({"x": 1.0}, ObjSense.MAXIMIZE)

        xv = float(rows[0][cols.index("x")])
        _assert_oracle_obj(oracle_solver, answer, by_template({"x": "x"}), xv)

    @_expect_gurobi
    def test_per_row_constraint(self, decidb_cli, duckdb_conn, oracle_solver):
        """POWER(x - target, 2) <= 9 per row — each row independent."""
        sql = """
            WITH data AS (
                SELECT 1 AS id, 10.0 AS target UNION ALL
                SELECT 2, 20.0 UNION ALL
                SELECT 3, 30.0
            )
            SELECT id, ROUND(x, 4) AS x, target FROM data
            DECIDE x(REAL)
            SUCH THAT x >= 0 AND x <= 100
                AND POWER(x - target, 2) <= 9
            MAXIMIZE SUM(x)
        """
        answer = _run(decidb_cli, sql)
        rows, cols = answer.rows, answer.cols
        data = [(1, 10.0), (2, 20.0), (3, 30.0)]
        n = len(data)

        oracle_solver.create_model("qcp_per_row")
        for i in range(n):
            oracle_solver.add_variable(
                f"x_{i}",
                VarType.CONTINUOUS,
                lb=0.0,
                ub=100.0,
            )
            t = float(data[i][1])
            oracle_solver.add_quadratic_constraint(
                linear={f"x_{i}": -2.0 * t},
                quadratic={(f"x_{i}", f"x_{i}"): 1.0},
                sense="<=",
                rhs=9.0 - t * t,
                name=f"row_{i}",
            )
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )

        x_col = cols.index("x")
        decidb_obj = sum(float(r[x_col]) for r in rows)
        _assert_oracle_obj(oracle_solver, answer, by_data(data, ["x"]), decidb_obj)


# ===================================================================
# A reducer inside the factor of a square or product
# ===================================================================

#: (id, g, v): `x <= v` on every row, and `MAXIMIZE sum(x)`.
_REDUCER_FACTOR_ROWS = [(1, 1, 1), (2, 1, 2), (3, 2, 3), (4, 2, 4)]


def _reducer_factor_sql(clause):
    values = ", ".join(f"({i}, {g}, {v})" for i, g, v in _REDUCER_FACTOR_ROWS)
    return f"""
        SELECT id, ROUND(x, 6) AS x
        FROM (VALUES {values}) t(id, g, v)
        DECIDE x(REAL)
        SUCH THAT x <= v AND {clause}
        MAXIMIZE SUM(x)
    """


def _reducer_factor_model(oracle_solver, name):
    """The oracle's rows: `x_i` in [0, v_i], maximized in total."""
    oracle_solver.create_model(name)
    for i, _, v in _REDUCER_FACTOR_ROWS:
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=float(v))
    oracle_solver.set_objective({f"x_{i}": 1.0 for i, _, _ in _REDUCER_FACTOR_ROWS}, ObjSense.MAXIMIZE)


def _group_sums(oracle_solver):
    """`s_g` is the sum of group g's `x`; the groups."""
    groups = sorted({g for _, g, _ in _REDUCER_FACTOR_ROWS})
    for g in groups:
        oracle_solver.add_variable(f"s_{g}", VarType.CONTINUOUS, lb=0.0)
        members = {f"x_{i}": 1.0 for i, gi, _ in _REDUCER_FACTOR_ROWS if gi == g}
        oracle_solver.add_constraint({**members, f"s_{g}": -1.0}, "=", 0.0, name=f"sum_{g}")
    return groups


def _group_maxima(oracle_solver):
    """`m_g` is the largest `x` of group g exactly: above each member, and at one member's value."""
    groups = sorted({g for _, g, _ in _REDUCER_FACTOR_ROWS})
    for g in groups:
        members = [(i, v) for i, gi, v in _REDUCER_FACTOR_ROWS if gi == g]
        big = float(max(v for _, v in members))
        oracle_solver.add_variable(f"m_{g}", VarType.CONTINUOUS, lb=0.0, ub=big)
        for i, _ in members:
            oracle_solver.add_variable(f"z_{i}", VarType.BINARY)
            oracle_solver.add_constraint({f"m_{g}": 1.0, f"x_{i}": -1.0}, ">=", 0.0, name=f"above_{i}")
            oracle_solver.add_constraint({f"m_{g}": 1.0, f"x_{i}": -1.0, f"z_{i}": big}, "<=", big, name=f"at_{i}")
        oracle_solver.add_constraint({f"z_{i}": 1.0 for i, _ in members}, ">=", 1.0, name=f"pick_{g}")
    return groups


class TestReducerInsideAProductFactor:
    """A factor that holds a reducer and more (`sum(x) - 3`, `max(x) + 1`) is the value rewrite's: each reducer is a
    helper decision, and the square or product over the helpers is a quadratic row. Each answer is judged against an
    oracle that states the helpers by hand."""

    @staticmethod
    def _total(rows, cols):
        return sum(float(r[cols.index("x")]) for r in rows)

    def test_square_of_a_sum_minus_a_constant(self, decidb_cli_gurobi, oracle_solver):
        """`power(sum(x) - 3, 2) <= 4`: the total lies in [1, 5], so the answer is 5."""
        rows, cols = decidb_cli_gurobi.execute(_reducer_factor_sql("power(sum(x) - 3, 2) <= 4"))
        answer = _Answer(rows, cols, proven=True)
        _reducer_factor_model(oracle_solver, "square_of_a_sum")
        oracle_solver.add_variable("s", VarType.CONTINUOUS, lb=0.0)
        oracle_solver.add_constraint(
            {**{f"x_{i}": 1.0 for i, _, _ in _REDUCER_FACTOR_ROWS}, "s": -1.0}, "=", 0.0, name="total"
        )
        # (s - 3)^2 <= 4  <=>  s^2 - 6 s <= -5
        oracle_solver.add_quadratic_constraint({"s": -6.0}, {("s", "s"): 1.0}, "<=", -5.0, name="square")
        _assert_oracle_obj(oracle_solver, answer, by_template({"x": "x_{id}"}), self._total(rows, cols), tol=QUADRATIC)

    def test_square_of_a_group_sum_minus_a_constant(self, decidb_cli_gurobi, oracle_solver):
        """`power(sum(x) by (g) - 3, 2) <= 4`: each group's total lies in [1, 5], so the answer is 3 + 5."""
        rows, cols = decidb_cli_gurobi.execute(_reducer_factor_sql("power(sum(x) by (g) - 3, 2) <= 4"))
        answer = _Answer(rows, cols, proven=True)
        _reducer_factor_model(oracle_solver, "square_of_a_group_sum")
        for g in _group_sums(oracle_solver):
            oracle_solver.add_quadratic_constraint({f"s_{g}": -6.0}, {(f"s_{g}", f"s_{g}"): 1.0}, "<=", -5.0)
        _assert_oracle_obj(oracle_solver, answer, by_template({"x": "x_{id}"}), self._total(rows, cols), tol=QUADRATIC)

    def test_sum_of_squares_over_a_group_maximum(self, decidb_cli_gurobi, oracle_solver):
        """`sum(power(max(x) by (g) - 1, 2)) <= 2`: every row of a group reads that group's maximum."""
        rows, cols = decidb_cli_gurobi.execute(_reducer_factor_sql("sum(power(max(x) by (g) - 1, 2)) <= 2"))
        answer = _Answer(rows, cols, proven=True)
        _reducer_factor_model(oracle_solver, "sum_of_squares_over_a_maximum")
        _group_maxima(oracle_solver)
        linear, quadratic, rhs = {}, {}, 2.0
        for _, g, _ in _REDUCER_FACTOR_ROWS:
            # (m - 1)^2 = m^2 - 2 m + 1, once per row
            linear[f"m_{g}"] = linear.get(f"m_{g}", 0.0) - 2.0
            quadratic[(f"m_{g}", f"m_{g}")] = quadratic.get((f"m_{g}", f"m_{g}"), 0.0) + 1.0
            rhs -= 1.0
        oracle_solver.add_quadratic_constraint(linear, quadratic, "<=", rhs, name="squares")
        _assert_oracle_obj(oracle_solver, answer, by_template({"x": "x_{id}"}), self._total(rows, cols), tol=QUADRATIC)

    def test_sum_of_a_group_maximum_plus_one_times_a_decision(self, decidb_cli_gurobi, oracle_solver):
        """`sum((max(x) by (g) + 1) * x) <= 10`: a helper plus a constant, times a decision."""
        rows, cols = decidb_cli_gurobi.execute(_reducer_factor_sql("sum((max(x) by (g) + 1) * x) <= 10"))
        answer = _Answer(rows, cols, proven=True)
        _reducer_factor_model(oracle_solver, "sum_of_a_maximum_times_a_decision")
        _group_maxima(oracle_solver)
        linear = {f"x_{i}": 1.0 for i, _, _ in _REDUCER_FACTOR_ROWS}
        quadratic = {(f"m_{g}", f"x_{i}"): 1.0 for i, g, _ in _REDUCER_FACTOR_ROWS}
        oracle_solver.add_quadratic_constraint(linear, quadratic, "<=", 10.0, name="products")
        _assert_oracle_obj(oracle_solver, answer, by_template({"x": "x_{id}"}), self._total(rows, cols), tol=QUADRATIC)


# ===================================================================
# A SUBOPTIMAL answer
# ===================================================================


@dataclass
class _EndsSuboptimal:
    """A stand-in CLI whose every query ends SUBOPTIMAL: the rows, and ``message`` on stderr beside the marker."""

    rows: list[tuple]
    cols: list[str]
    message: str = "a caveat"

    def execute(self, sql):
        raise DeciDBCliError(self.message, status="SUBOPTIMAL", rows=self.rows, columns=self.cols)

    def backend(self):
        return "gurobi"


def _disk(oracle_solver):
    """``x_0^2 + x_1^2 <= 25`` over [0, 10]², ``x_0 + x_1`` maximized: the optimum is 5·√2."""
    oracle_solver.create_model("qcp_suboptimal_disk")
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=10.0)
    oracle_solver.add_quadratic_constraint({}, {("x_0", "x_0"): 1.0, ("x_1", "x_1"): 1.0}, "<=", 25.0, name="disk")
    oracle_solver.set_objective({"x_0": 1.0, "x_1": 1.0}, ObjSense.MAXIMIZE)


class TestASuboptimalAnswer:
    """What ``_run`` and ``_assert_oracle_obj`` do with an answer Gurobi did not prove optimal, on a stand-in CLI: its
    rows are judged on every constraint of the oracle's model, its optimality aside, and its caveat must be printed."""

    ALIGN = by_data([(1,), (2,)], ["x"])

    def test_a_feasible_answer_short_of_the_optimum_passes_unproven(self, oracle_solver):
        answer = _run(_EndsSuboptimal([(1, 1.0), (2, 1.0)], ["id", "x"]), "a query")
        _disk(oracle_solver)
        assert _assert_oracle_obj(oracle_solver, answer, self.ALIGN, 2.0) is False and not _UNJUDGED

    def test_an_answer_that_breaks_a_constraint_fails(self, oracle_solver):
        answer = _run(_EndsSuboptimal([(1, 5.0), (2, 5.0)], ["id", "x"]), "a query")
        _disk(oracle_solver)
        with pytest.raises(JudgeFailure, match="^constraint: "):
            _assert_oracle_obj(oracle_solver, answer, self.ALIGN, 10.0)

    def test_an_answer_the_test_never_judges_fails_it(self):
        @_expect_gurobi
        def body(decidb_cli):
            _run(decidb_cli, "a query")

        with pytest.raises(AssertionError, match="a SUBOPTIMAL answer the test never judged"):
            body(decidb_cli=_EndsSuboptimal([(1, 1.0)], ["id", "x"]))

    def test_an_error_beside_the_marker_fails(self):
        with pytest.raises(AssertionError, match="Invalid Input Error"):
            _run(_EndsSuboptimal([], [], message="Invalid Input Error: it failed"), "a query")

    def test_an_answer_that_prints_no_decision_cannot_be_judged(self, oracle_solver):
        answer = _run(_EndsSuboptimal([(2.0,)], ["total"]), "a query")
        _disk(oracle_solver)
        with pytest.raises(AssertionError, match="prints no decision cannot be judged"):
            _assert_oracle_obj(oracle_solver, answer, unaligned("the query prints a total"), 2.0)

    def test_a_property_of_the_optimum_is_not_asked_of_it(self, duckdb_conn, oracle_solver):
        """``test_when_per_quadratic_constraint`` on an answer that holds every constraint with its inactive rows at 0,
        short of the bound 100 they reach at the optimum."""
        rows = [
            (1, "A", 1, 10.0, 10.0),
            (2, "A", 1, 12.0, 12.0),
            (3, "A", 0, 0.0, 99.0),
            (4, "B", 1, 30.0, 30.0),
            (5, "B", 1, 32.0, 32.0),
            (6, "B", 0, 0.0, 99.0),
        ]
        cli = _EndsSuboptimal(rows, ["id", "grp", "active", "x", "target"])
        TestQuadraticConstraintInteractions.test_when_per_quadratic_constraint.__wrapped__(
            TestQuadraticConstraintInteractions(), decidb_cli=cli, duckdb_conn=duckdb_conn, oracle_solver=oracle_solver
        )
