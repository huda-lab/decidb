"""Infeasibility and unboundedness error tests — now cross-verified by gurobipy.

For each problem that DeciDB must reject as infeasible / unbounded, the
oracle builds the same model in gurobipy and asserts the corresponding
``SolverStatus``. This guards against DeciDB falsely reporting infeasibility
on a feasible problem (or vice versa).
"""

import pytest

from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle, judge_rows
from testkit.judge.errors import INFEASIBLE, UNBOUNDED


class TestInfeasibleModels:
    """DeciDB should raise InvalidInputException for infeasible problems,
    and the oracle should independently report INFEASIBLE."""

    def test_contradictory_per_row_bounds(self, decidb_cli, duckdb_conn, oracle_solver):
        """Per-row bounds ``x >= 10 AND x <= 5`` contradict each other."""
        decidb_cli.assert_error(
            """
            SELECT l_quantity, x FROM lineitem WHERE l_orderkey < 10
            DECIDE x(INT)
            SUCH THAT x >= 10 AND x <= 5
            MAXIMIZE SUM(x * l_quantity)
        """,
            verdict=INFEASIBLE,
        )

        data = duckdb_conn.execute("SELECT CAST(l_quantity AS DOUBLE) FROM lineitem WHERE l_orderkey < 10").fetchall()
        oracle_solver.create_model("infeas_contradictory_bounds")
        for i in range(len(data)):
            # lb=10 conflicts with ub=5 — Gurobi flags this immediately.
            oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=10.0, ub=5.0)
        oracle_solver.set_objective(
            {f"x_{i}": data[i][0] for i in range(len(data))},
            ObjSense.MAXIMIZE,
        )
        assert oracle_solver.solve().status == SolverStatus.INFEASIBLE

    def test_impossible_sum_constraint(self, decidb_cli, duckdb_conn, oracle_solver):
        """``SUM(x) >= 999999`` with BOOLEAN x caps at ``N <= 999999`` rows."""
        decidb_cli.assert_error(
            """
            SELECT l_quantity, x FROM lineitem WHERE l_orderkey = 1
            DECIDE x(BOOL)
            SUCH THAT SUM(x) >= 999999
            MAXIMIZE SUM(x * l_quantity)
        """,
            verdict=INFEASIBLE,
        )

        data = duckdb_conn.execute("SELECT CAST(l_quantity AS DOUBLE) FROM lineitem WHERE l_orderkey = 1").fetchall()
        oracle_solver.create_model("infeas_impossible_sum")
        vnames = [f"x_{i}" for i in range(len(data))]
        for v in vnames:
            oracle_solver.add_variable(v, VarType.BINARY)
        oracle_solver.add_constraint(
            {v: 1.0 for v in vnames},
            ">=",
            999999.0,
            name="impossible_lb",
        )
        oracle_solver.set_objective(
            {vnames[i]: data[i][0] for i in range(len(data))},
            ObjSense.MAXIMIZE,
        )
        assert oracle_solver.solve().status == SolverStatus.INFEASIBLE

    def test_negative_sum_upper_bound(self, decidb_cli, duckdb_conn, oracle_solver):
        """Non-negative ``x`` cannot have a negative weighted SUM."""
        decidb_cli.assert_error(
            """
            SELECT l_quantity, x FROM lineitem WHERE l_orderkey < 5
            DECIDE x(BOOL)
            SUCH THAT SUM(x) >= 1 AND SUM(x * l_quantity) <= -1
            MAXIMIZE SUM(x)
        """,
            verdict=INFEASIBLE,
        )

        data = duckdb_conn.execute("SELECT CAST(l_quantity AS DOUBLE) FROM lineitem WHERE l_orderkey < 5").fetchall()
        oracle_solver.create_model("infeas_negative_ub")
        vnames = [f"x_{i}" for i in range(len(data))]
        for v in vnames:
            oracle_solver.add_variable(v, VarType.BINARY)
        oracle_solver.add_constraint(
            {v: 1.0 for v in vnames},
            ">=",
            1.0,
            name="sum_ge_1",
        )
        oracle_solver.add_constraint(
            {vnames[i]: data[i][0] for i in range(len(data))},
            "<=",
            -1.0,
            name="sum_qty_le_neg1",
        )
        oracle_solver.set_objective(
            {v: 1.0 for v in vnames},
            ObjSense.MAXIMIZE,
        )
        assert oracle_solver.solve().status == SolverStatus.INFEASIBLE

    def test_infeasible_when_forces_all_zero(self, decidb_cli, duckdb_conn, oracle_solver):
        """WHEN forces ``x=0`` for every qualifying row; aggregate still demands SUM(x)>=1."""
        decidb_cli.assert_error(
            """
            SELECT l_orderkey, l_quantity, l_returnflag, x
            FROM lineitem WHERE l_orderkey < 10
            DECIDE x(BOOL)
            SUCH THAT when l_quantity > 0: x <= 0
                AND SUM(x) >= 1
            MAXIMIZE SUM(x * l_quantity)
        """,
            verdict=INFEASIBLE,
        )

        data = duckdb_conn.execute(
            """
            SELECT CAST(l_quantity AS DOUBLE)
            FROM lineitem WHERE l_orderkey < 10
        """
        ).fetchall()
        oracle_solver.create_model("infeas_when_forces_zero")
        vnames = [f"x_{i}" for i in range(len(data))]
        for i, v in enumerate(vnames):
            # WHEN l_quantity > 0 pins x to 0 via ub=0.0; unqualified rows
            # remain {0, 1}. In TPC-H lineitem qty is always positive so all
            # rows end up pinned, making SUM(x) >= 1 infeasible.
            ub = 0.0 if data[i][0] > 0 else 1.0
            oracle_solver.add_variable(v, VarType.BINARY, lb=0.0, ub=ub)
        oracle_solver.add_constraint(
            {v: 1.0 for v in vnames},
            ">=",
            1.0,
            name="sum_ge_1",
        )
        oracle_solver.set_objective(
            {vnames[i]: data[i][0] for i in range(len(data))},
            ObjSense.MAXIMIZE,
        )
        assert oracle_solver.solve().status == SolverStatus.INFEASIBLE

    def test_real_upper_below_nonnegativity_is_rejected(self, decidb_cli, oracle_solver):
        """Bug 1 / Part C: a user upper bound below the non-negative REAL floor
        (`x <= -1`, default lower 0) is a type-domain conflict — loosening can never
        help, only the type can. It is rejected with a precise static error pointing at the
        bound, BEFORE the elastic engine, rather than reaching diagnosis."""
        decidb_cli.assert_error_at(
            "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(REAL) SUCH THAT x <= -1 MAXIMIZE SUM(x)",
            kind="Invalid Input Error",
            at="x <= -1",
            word="'x' is never negative",
        )
        oracle_solver.create_model("infeas_real_upper_below_zero")
        oracle_solver.add_variable("x", VarType.CONTINUOUS, lb=0.0, ub=-1.0)
        oracle_solver.set_objective({"x": 1.0}, ObjSense.MAXIMIZE)
        assert oracle_solver.solve().status == SolverStatus.INFEASIBLE

    def test_boolean_lower_above_domain_is_rejected(self, decidb_cli, oracle_solver):
        """A user lower bound above the BOOLEAN 0/1 ceiling (`x >= 2`) is Boolean
        arithmetic that cannot hold, so the query is infeasible, and the error names the
        bound before any model is built. The 0/1 box is intrinsic and never loosened."""
        decidb_cli.assert_error_at(
            "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(BOOL) SUCH THAT x >= 2 MAXIMIZE SUM(x)",
            kind="Invalid Input Error",
            at="x >= 2",
            word="the constraint cannot hold: 'x' is a BOOL decision",
        )
        oracle_solver.create_model("infeas_boolean_lower_above_one")
        oracle_solver.add_variable("x", VarType.BINARY, lb=0.0, ub=1.0)
        oracle_solver.add_constraint({"x": 1.0}, ">=", 2.0, name="x_ge_2")
        oracle_solver.set_objective({"x": 1.0}, ObjSense.MAXIMIZE)
        assert oracle_solver.solve().status == SolverStatus.INFEASIBLE

    def test_strict_bound_is_quoted_as_typed_in_domain_rejection(self, decidb_cli):
        """The pre-solve rejection of a bound against the type domain points at the clause as the
        user wrote it. A strict `x < 0` is normalized to `x <= -1` inside the solver, but the
        caret stands on `x < 0`. A strict BOOLEAN bound outside 0 and 1 (`x > 1`, `x > 1.5`) is pointed at
        the same way."""
        decidb_cli.assert_error_at(
            "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(INT) SUCH THAT x < 0 MAXIMIZE SUM(x)",
            kind="Invalid Input Error",
            at="x < 0",
            word="'x' is never negative",
        )
        decidb_cli.assert_error_at(
            "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(BOOL) SUCH THAT x > 1 MAXIMIZE SUM(x)",
            kind="Invalid Input Error",
            at="x > 1",
            word="'x' is a BOOL decision",
        )
        decidb_cli.assert_error_at(
            "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(BOOL) SUCH THAT x > 1.5 MAXIMIZE SUM(x)",
            kind="Invalid Input Error",
            at="x > 1.5",
            word="'x' is a BOOL decision",
        )

    def test_strict_fraction_inside_domain_is_not_rejected(self, decidb_cli):
        """A strict bound against a fraction rounds to the first whole value inside it, so
        `BOOL x > 0.5` is the pin x = 1 and `INT x < 0.5` is x <= 0; neither is a domain
        conflict. Each answer is judged against every value of its domain (INT's up to 2: any
        value past 0.5 breaks the bound)."""
        rows, cols = decidb_cli.execute(
            "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(BOOL) SUCH THAT x > 0.5 MINIMIZE SUM(x)"
        )
        judge_rows(
            [dict(zip(cols, r)) for r in rows], {"x0": range(2)}, lambda a: a["x0"] > 0.5, lambda a: a["x0"], False
        )
        rows, cols = decidb_cli.execute(
            "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(INT) SUCH THAT x < 0.5 MAXIMIZE SUM(x)"
        )
        judge_rows([dict(zip(cols, r)) for r in rows], {"x0": range(3)}, lambda a: a["x0"] < 0.5, lambda a: a["x0"])

    def test_equal_bound_varying_per_group_is_infeasible(self, decidb_cli):
        """C2: a reduced `=` constraint whose bound varies within a group contradicts
        itself — ``SUM(x) = 500`` and ``SUM(x) = 350`` cannot both hold for the same
        group sum. The message says so directly (no ``<=``/``>=`` suggestion, which
        would mean a different constraint), unlike `<>` (C3), which keeps every
        excluded value instead of contradicting.
        """
        decidb_cli.assert_error_at(
            """
            SELECT id, grp, x FROM (
                VALUES (1, 'a', 500), (2, 'a', 350)
            ) t(id, grp, cap)
            DECIDE x(INT)
            SUCH THAT sum(x) by (grp) = cap
            MAXIMIZE SUM(x)
        """,
            kind="Invalid Input Error",
            at="cap",
        )

    def test_equal_bound_varying_within_a_per_class_cannot_hold(self, decidb_cli):
        """The `per grp:` spelling of the clause above is one instance per variant of the class
        (D70): the class's total equals 500 and 350 at once, the same contradiction."""
        decidb_cli.assert_error_at(
            """
            SELECT id, grp, x FROM (
                VALUES (1, 'a', 500), (2, 'a', 350)
            ) t(id, grp, cap)
            DECIDE x(INT)
            SUCH THAT per grp: sum(x) by (grp) = cap
            MAXIMIZE SUM(x)
        """,
            kind="Invalid Input Error",
            at="cap",
        )

    def test_user_overridden_negative_lower_is_feasible(self, decidb_cli, oracle_solver):
        """Part C guard: `x <= -1 AND x >= -5` explicitly lowers the floor below 0, so
        the box [-5, -1] is feasible and must NOT trip the non-negativity rejection."""
        rows, cols = decidb_cli.execute(
            "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(REAL) SUCH THAT x <= -1 AND x >= -5 MAXIMIZE SUM(x)"
        )
        oracle_solver.create_model("negative_box")
        oracle_solver.add_variable("x_0", VarType.CONTINUOUS, lb=-5.0, ub=-1.0)
        oracle_solver.set_objective({"x_0": 1.0}, ObjSense.MAXIMIZE)
        result = oracle_solver.solve()
        assert result.status == SolverStatus.OPTIMAL
        judge_against_oracle(rows, cols, result, by_template({"x": "x_{row}"}))


class TestDegenerateConstraintRows:
    """A constraint whose left-hand side keeps no decision term at all — every
    coefficient is literally zero, or they cancel — still has to be answered as an
    ordinary infeasibility when its bound rules out 0.

    The row reaches the model builder with an empty coefficient list. It is kept
    (flagging the model build-proven infeasible) rather than thrown away, so the
    model still exists for the infeasible-diagnosis engine to name and relax the
    clause. The vacuously-satisfied counterpart (`SUM(0 * x) <= 1`) is dropped and
    solves normally — covered by `test_per_zero_coefficient_group`.
    """

    # Every spelling that reduces to a coefficient-free row: a literal zero factor
    # inside or outside the reducer, either operand order, and cancellation (which
    # contains no zero literal at all).
    DEGENERATE_CLAUSES = [
        "0 * x <= -1",
        "SUM(0 * x) <= -1",
        "SUM(x * 0) <= -1",
        "0 * SUM(x) <= -1",
        "x - x <= -1",
        "SUM(x) - SUM(x) <= -1",
        "0 * x >= 1",
        "x - x = 1",
    ]

    @pytest.mark.parametrize("clause", DEGENERATE_CLAUSES)
    def test_degenerate_row_reports_infeasible(self, decidb_cli, clause):
        """Each spelling is reported as infeasible and names its own clause."""
        decidb_cli.assert_error(
            "SELECT id, x FROM (VALUES (1), (2)) t(id) " f"DECIDE x(INT) SUCH THAT x <= 5 AND {clause} MAXIMIZE SUM(x)",
            verdict=INFEASIBLE,
        )

    # Every spelling ends as one kept coefficient-free row (`PushNormalizedConstraint`, `TryFoldPerRowBound`), and
    # the first test above runs all of them. The diagnosis the regression crashed in reads that row: one per
    # construction site (per-row bound, reducer) and one per sense `ConstantRowFails` judges (`<=`, `>=`, `=`).
    @pytest.mark.parametrize("clause", ["0 * x <= -1", "SUM(0 * x) <= -1", "0 * x >= 1", "x - x = 1"])
    def test_degenerate_row_leaves_the_connection_usable(self, decidb_cli, clause):
        """The failure must be an ordinary error, not a fatal one.

        Regression: this used to abort inside the diagnosis path with an internal
        assertion, which invalidates the database — every later statement on the
        connection then failed with "database has been invalidated". Both statements
        run on one connection via stdin, so the follow-up SELECT proves the session
        survived.
        """
        result = decidb_cli.execute_script(
            ".mode csv\n"
            "SELECT id, x FROM (VALUES (1), (2)) t(id) "
            f"DECIDE x(INT) SUCH THAT x <= 5 AND {clause} MAXIMIZE SUM(x);\n"
            "SELECT 42 AS survived;\n"
        )
        assert "invalidated" not in result.stderr.lower(), result.stderr
        assert "INTERNAL Error" not in result.stderr, result.stderr
        assert (
            "survived\n42" in result.stdout
        ), f"connection did not survive the failure:\n{result.stdout}\n{result.stderr}"

    def test_oracle_agrees_the_model_is_infeasible(self, oracle_solver):
        """Independent confirmation that `0 * x <= -1` really is infeasible, so the
        rejection above is the correct answer and not a builder artefact."""
        oracle_solver.create_model("infeas_zero_coefficient_row")
        vnames = ["x_0", "x_1"]
        for v in vnames:
            oracle_solver.add_variable(v, VarType.INTEGER, lb=0.0, ub=5.0)
        for i, v in enumerate(vnames):
            oracle_solver.add_constraint({v: 0.0}, "<=", -1.0, name=f"zero_row_{i}")
        oracle_solver.set_objective(
            {v: 1.0 for v in vnames},
            ObjSense.MAXIMIZE,
        )
        assert oracle_solver.solve().status == SolverStatus.INFEASIBLE


class TestUnboundedModels:
    """DeciDB should detect unbounded models (as opposed to infeasible ones).
    The oracle cross-verifies by independently returning UNBOUNDED. Gurobi's
    ambiguous INF_OR_UNBD status is disambiguated on both sides (DeciDB by its
    zero-objective probe, the oracle by a DualReductions=0 re-solve), so exact
    statuses are asserted here."""

    def test_unbounded_integer_maximize(self, decidb_cli, duckdb_conn, oracle_solver):
        """Integer x >= 1 with no upper bound — unbounded when maximising SUM(x)."""
        decidb_cli.assert_error(
            """
            SELECT l_orderkey, l_linenumber, x FROM lineitem WHERE l_orderkey <= 5
            DECIDE x(INT)
            SUCH THAT x >= 1
            MAXIMIZE SUM(x)
        """,
            verdict=UNBOUNDED,
        )

        data = duckdb_conn.execute("SELECT 1 FROM lineitem WHERE l_orderkey <= 5").fetchall()
        oracle_solver.create_model("unbounded_int_max")
        n = len(data)
        for i in range(n):
            oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=1.0)
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )
        assert oracle_solver.solve().status == SolverStatus.UNBOUNDED

    def test_unbounded_real_maximize(self, decidb_cli, duckdb_conn, oracle_solver):
        """REAL x >= 0 with no upper bound — unbounded when maximising SUM(x)."""
        decidb_cli.assert_error(
            """
            SELECT l_orderkey, l_linenumber, x FROM lineitem WHERE l_orderkey <= 5
            DECIDE x(REAL)
            SUCH THAT x >= 0
            MAXIMIZE SUM(x)
        """,
            verdict=UNBOUNDED,
        )

        data = duckdb_conn.execute("SELECT 1 FROM lineitem WHERE l_orderkey <= 5").fetchall()
        oracle_solver.create_model("unbounded_real_max")
        n = len(data)
        for i in range(n):
            oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0)
        oracle_solver.set_objective(
            {f"x_{i}": 1.0 for i in range(n)},
            ObjSense.MAXIMIZE,
        )
        assert oracle_solver.solve().status == SolverStatus.UNBOUNDED

    def test_mixed_unbounded_integer_var(self, decidb_cli, oracle_solver):
        """Mixed problem where one variable is unconstrained.

        BOOLEAN ``x`` is bounded by ``SUM(x) <= 5``; INTEGER ``y`` appears
        in the objective but in no constraint. Maximising ``SUM(x*val + y)``
        drives ``y`` to infinity. A bounds-propagation bug that treats the
        model as bounded because *some* variable is constrained would miss
        this — hence the separate test from the lone-integer case.
        """
        decidb_cli.assert_error(
            """
            SELECT id, val, x, y FROM (
                VALUES (1, 10.0), (2, 20.0), (3, 30.0)
            ) t(id, val)
            DECIDE x(BOOL), y(INT)
            SUCH THAT SUM(x) <= 5
            MAXIMIZE SUM(x * val + y)
        """,
            verdict=UNBOUNDED,
        )

        data = [(1, 10.0), (2, 20.0), (3, 30.0)]
        n = len(data)
        oracle_solver.create_model("mixed_unbounded_int")
        for i in range(n):
            oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
            # INTEGER y with no upper bound mirrors DeciDB's default.
            oracle_solver.add_variable(f"y_{i}", VarType.INTEGER, lb=0.0)
        oracle_solver.add_constraint(
            {f"x_{i}": 1.0 for i in range(n)},
            "<=",
            5.0,
            name="sum_x_cap",
        )
        obj: dict = {}
        for i in range(n):
            obj[f"x_{i}"] = data[i][1]
            obj[f"y_{i}"] = 1.0
        oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
        assert oracle_solver.solve().status == SolverStatus.UNBOUNDED

    def test_highs_milp_unbounded_reports_unbounded(self, decidb_cli_highs):
        """HiGHS can report ambiguous kUnboundedOrInfeasible for MILP-unbounded
        models. DeciDB maps that status and runs the zero-objective feasibility
        probe, so this user-facing path still reports an unbounded solve instead
        of leaking the raw backend status.
        """
        decidb_cli_highs.assert_error(
            """
            SELECT l_orderkey, l_linenumber, x FROM lineitem WHERE l_orderkey <= 5
            DECIDE x(INT)
            SUCH THAT x >= 1
            MAXIMIZE SUM(x)
        """,
            verdict=UNBOUNDED,
        )
