"""Structured solver-result regressions for query diagnostics.

The solver boundary returns SolverResult for non-optimal statuses; PhysicalDecide
decides how to surface them. These tests pin the externally visible contract:

  * optimal statuses still return normal DECIDE rows;
  * non-optimal statuses still surface friendly DECIDE errors;
  * HiGHS's ambiguous MILP status 9 is disambiguated to a definitive error.
"""

import re
import pytest
from testkit.harness.ledger import missing_data
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle
from testkit.judge.errors import INFEASIBLE, UNBOUNDED
from testkit.oracle.model import ObjSense, SolverStatus, VarType

_OPTIMAL_SQL = """
    WITH data AS (
        SELECT 1 AS id, 10.0 AS val UNION ALL
        SELECT 2, 20.0 UNION ALL
        SELECT 3, 30.0
    )
    SELECT id, val, x FROM data
    DECIDE x(BOOL)
    SUCH THAT SUM(x) = 1
    MAXIMIZE SUM(x * val)
"""


_INFEASIBLE_SQL = """
    SELECT id, x FROM (VALUES (1), (2)) t(id)
    DECIDE x(BOOL)
    SUCH THAT SUM(x) >= 3
    MAXIMIZE SUM(x)
"""


_UNBOUNDED_LP_SQL = """
    SELECT id, x FROM (VALUES (1), (2)) t(id)
    DECIDE x(REAL)
    SUCH THAT x >= 0
    MAXIMIZE SUM(x)
"""


_UNBOUNDED_MILP_SQL = """
    SELECT id, x FROM (VALUES (1), (2)) t(id)
    DECIDE x(INT)
    SUCH THAT x >= 1
    MAXIMIZE SUM(x)
"""


# Same MILP-unbounded shape but escaping toward -inf via MINIMIZE. The
# zero-objective probe zeros the objective entirely, so disambiguation must be
# sense-agnostic: a MINIMIZE-unbounded MILP has to resolve to the same definitive
# "unbounded" error, not depend on the MAXIMIZE sense.
_UNBOUNDED_MILP_MIN_SQL = """
    SELECT id, x FROM (VALUES (1), (2)) t(id)
    DECIDE x(INT)
    SUCH THAT x >= 1
    MINIMIZE SUM(x * -1)
"""


def _combined_error(cli, sql: str) -> str:
    result = cli.execute_raw(sql)
    combined = result.stderr + result.stdout
    assert result.stderr.strip(), (
        "Expected DECIDE query to fail, but stderr was empty.\n" f"stdout: {result.stdout[:500]}"
    )
    return combined


def _assert_friendly_error(cli, sql: str, required: str) -> None:
    combined = _combined_error(cli, sql)
    lower = combined.lower()
    assert re.search(required, combined), f"Expected the verdict {required!r}, got:\n" f"{combined[:700]}"
    assert "solver status" not in lower, (
        "Structured-result regression: raw backend status leaked through the user-facing " f"error:\n{combined[:700]}"
    )


class TestStructuredSolverResult:
    @pytest.mark.parametrize("mode_cli", ["decidb_cli_highs", "decidb_cli_gurobi"], indirect=["mode_cli"])
    def test_optimal_status_still_returns_solution(self, mode_cli, oracle_solver):
        """Backends still populate SolverResult.solution on OPTIMAL."""
        cli = mode_cli
        rows, cols = cli.execute(_OPTIMAL_SQL)

        values = {1: 10.0, 2: 20.0, 3: 30.0}
        oracle_solver.create_model("optimal_status")
        for i in values:
            oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
        oracle_solver.add_constraint({f"x_{i}": 1.0 for i in values}, "=", 1.0)
        oracle_solver.set_objective({f"x_{i}": value for i, value in values.items()}, ObjSense.MAXIMIZE)
        result = oracle_solver.solve()
        assert result.status == SolverStatus.OPTIMAL
        judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}))

    @pytest.mark.parametrize(
        ("sql", "required"),
        [
            (_INFEASIBLE_SQL, INFEASIBLE),
            (_UNBOUNDED_LP_SQL, UNBOUNDED),
        ],
    )
    def test_highs_non_optimal_statuses_use_friendly_errors(self, decidb_cli_highs, sql, required):
        """HiGHS INFEASIBLE / UNBOUNDED return SolverResult, then operator throws."""
        _assert_friendly_error(decidb_cli_highs, sql, required)

    def test_highs_answers_a_model_with_no_column(self, decidb_cli_highs):
        """Every decision has no instance, so HiGHS is handed no column and stops before it reads a bound: the model
        is solved, not a failed solve, as on Gurobi."""
        sql = """
            SET decide_direct_solve='off';
            SELECT id FROM (VALUES (1, NULL::INT, 1.0), (2, NULL::INT, 2.0)) t(id, k, v)
            DECIDE per t.k: c(REAL)
            SUCH THAT c <= 10
            MINIMIZE sum(c * t.v)
            ORDER BY id
        """
        warnings = ("constrains nothing", missing_data(1), "is 0 whatever")
        rows, _ = decidb_cli_highs.execute(sql, expect_warnings=warnings)
        assert [int(r[0]) for r in rows] == [1, 2]

    @pytest.mark.parametrize("sql", [_UNBOUNDED_MILP_SQL, _UNBOUNDED_MILP_MIN_SQL])
    def test_highs_inf_or_unbd_status_9_is_disambiguated(self, decidb_cli_highs, sql):
        """HiGHS MILP-unbounded can report kUnboundedOrInfeasible (raw 9).

        The backend maps that to INF_OR_UNBD instead of falling through to the
        generic raw-status message. The zero-objective feasibility probe then
        converts this case to a definitive unbounded error. The probe zeros the
        objective, so both MAXIMIZE and MINIMIZE unbounded MILPs must disambiguate
        the same way.
        """
        combined = _combined_error(decidb_cli_highs, sql)
        lower = combined.lower()
        assert re.search(UNBOUNDED, combined), (
            "HiGHS status 9 was not disambiguated to a " f"definitive unbounded error:\n{combined[:700]}"
        )
        assert "infeasible or unbounded" not in lower, (
            "Ambiguous INF_OR_UNBD message leaked through:\n" f"{combined[:700]}"
        )
        assert "solver status" not in lower, (
            "Structured-result regression: raw backend status leaked through the user-facing "
            f"error:\n{combined[:700]}"
        )

    @pytest.mark.parametrize(
        ("sql", "required"),
        [
            (_INFEASIBLE_SQL, INFEASIBLE),
            (_UNBOUNDED_LP_SQL, UNBOUNDED),
        ],
    )
    def test_gurobi_non_optimal_statuses_use_friendly_errors(self, decidb_cli_gurobi, sql, required):
        """Gurobi non-optimal statuses follow the same operator throw path."""
        _assert_friendly_error(decidb_cli_gurobi, sql, required)
