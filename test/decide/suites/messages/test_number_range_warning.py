"""One warning when the model handed to a solver holds a number out of range.

A coefficient of 1e6 or more (1 / the integrality tolerance DeciDB sets on the solver: an integer slip times the coefficient
reaches 1), or a right-hand side or bound of about 4.5e9 or more (the feasibility tolerance / the machine epsilon: the
rounding of the number in a double reaches the tolerance), can lose precision in the solver's arithmetic. Coefficients are
constraint, quadratic, indicator and objective coefficients, including the constants DeciDB derives, such as a Big-M.
DeciDB says so once on stderr, solves the model as it is, and returns the answer the solver gives:

    DECIDE: a very large or very small number may make this answer inaccurate.

The check reads the finished solver-neutral model, the one DECIDB_DUMP_MODEL dumps, so it knows nothing of where a
number came from. A nonzero objective coefficient of 1e-6 or less warns too (the optimality tolerance: moving its
decision by 1 improves the objective by no more than that, so the solver may stop and report optimal). A query answered
by a direct-solve rule builds no model, so these thresholds do not apply to it; N1 warns where its own arithmetic loses
precision (`suites/direct/rules/test_n1_euclidean_ball.py`). An open bound (DECIDE_SOLVER_INFINITY, the default of a
variable with no written bound) is not a number.

`DeciDBCli.execute(..., expect_number_range=...)` is how a test declares the warning: an undeclared line fails the
test, and so does a declared one that is not printed exactly once per query run. Every case below runs on both
backends through the forced-backend fixtures, which also keep a query on the solver path.

Covers (one test per branch of the check):
  - test_a_number_in_a_linear_position_warns_from_its_threshold: a constraint and an objective coefficient (999999,
    1000000); a right-hand side (both signs), lower bound and upper bound (4503599627, 4503599627.370496)
  - test_a_small_objective_coefficient_warns_from_its_threshold: 1e-6 of either sign warns; just over it and 0 do not
  - test_a_small_quadratic_objective_coefficient_warns: the Q matrix of the objective
  - test_a_small_constraint_coefficient_is_silent: the scan for a small number reads the objective only
  - test_a_large_quadratic_objective_coefficient_warns: the Q matrix of the objective
  - test_a_large_quadratic_constraint_number_warns: a quadratic row's Q, linear part and right-hand side (Gurobi)
  - test_a_large_indicator_number_warns: a native `<>` row's coefficients and right-hand side (Gurobi)
  - test_a_big_m_derived_over_the_threshold_warns_where_it_exists: HiGHS lowers `<>` with a Big-M, Gurobi does not
  - test_a_number_just_under_each_threshold_is_silent: 999999 and 4503599627, everywhere a number sits
  - test_open_bounds_are_silent: the default bounds, and written bounds at the solver's infinity
  - test_many_large_numbers_print_one_line: one line per query, however many numbers qualify
  - test_two_decide_nodes_that_both_warn_print_one_line: a direct plan and a solver model of one query share the line
  - test_diagnose_prints_once_when_the_solved_model_is_large: the repair model's re-solve does not repeat it
  - test_diagnose_prints_once_for_a_number_only_the_repair_model_holds: the repair model is checked too
  - test_a_direct_solved_query_prints_nothing: no model is built; the same query on the solver path warns
  - test_the_direct_key_declares_a_query_that_warns_only_on_a_solver: the harness key for such a query
  - test_a_row_is_satisfied_within_the_feasibility_tolerance, test_an_integer_column_is_integral_within_the_integrality_
    tolerance: the tolerances the thresholds derive from are the ones the backends run with
"""

import itertools

import pytest

from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle
from testkit.oracle.model import ObjSense, SolverStatus, VarType

from testkit.oracle.number_range import LARGE_COEFFICIENT, LARGE_TOTAL
from testkit.oracle.encodings import add_ne_indicator
from testkit.oracle.tolerance import FLOAT, ORACLE_GAP, ORACLE_INTEGRALITY, SOLVER, WHOLE
from testkit.judge.errors import INFEASIBLE

pytestmark = pytest.mark.usefixtures("unforced_solver")

_BACKENDS = ["decidb_cli_highs", "decidb_cli_gurobi"]

_TWO_ROWS = "(VALUES (1), (2)) t(id)"


def _answer(cli, sql, expect_number_range, expect_warnings=()):
    """DeciDB's rows and columns, after declaring whether the query warns."""
    return cli.execute(sql, expect_number_range=expect_number_range, expect_warnings=expect_warnings)


def _xs(rows, columns):
    """The decision `x` per row, in row order."""
    ordered = sorted(rows, key=lambda row: row[columns.index("id")])
    return [row[columns.index("x")] for row in ordered]


def _values(cli, sql, expect_number_range, expect_warnings=()):
    """The decision `x` per row, in row order, after declaring whether the query warns."""
    return _xs(*_answer(cli, sql, expect_number_range, expect_warnings))


def _judge(rows, columns, result, tolerance):
    """DeciDB's whole answer over `_TWO_ROWS` against the oracle's model, whose `x_i` is the row with id i + 1."""
    judge_against_oracle(rows, columns, result, by_data([(1,), (2,)], ["x"]), tolerance=tolerance)


def _linear_oracle(oracle_solver, name, *, lower, upper, rows, objective, sense):
    """The same model as the SQL says, built independently: two REAL variables, linear rows and objective."""
    oracle_solver.create_model(name)
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=lower, ub=upper)
    for coefficient, comparison, rhs in rows:
        oracle_solver.add_constraint({f"x_{i}": coefficient for i in range(2)}, comparison, rhs)
    oracle_solver.set_objective({f"x_{i}": objective for i in range(2)}, sense)
    return oracle_solver.solve()


# position -> (SQL after the source with the number `{n}` in the position, the oracle's arguments for `n`). Each case holds
# `n` in the one position it names; every other number in it is far under both thresholds.
_COEFFICIENT_POSITIONS = {
    "constraint-coefficient": (
        "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 10 AND SUM({n} * x) <= 500000 MAXIMIZE SUM(x)",
        lambda n: dict(lower=0.0, upper=10.0, rows=[(n, "<=", 5e5)], objective=1.0, sense=ObjSense.MAXIMIZE),
    ),
    "objective-coefficient": (
        "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 1 AND SUM(x) <= 1.5 MAXIMIZE SUM({n} * x)",
        lambda n: dict(lower=0.0, upper=1.0, rows=[(1.0, "<=", 1.5)], objective=n, sense=ObjSense.MAXIMIZE),
    ),
}
_TOTAL_POSITIONS = {
    "right-hand-side": (
        "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 3000000000 AND SUM(x) <= {n} MAXIMIZE SUM(x)",
        lambda n: dict(lower=0.0, upper=3e9, rows=[(1.0, "<=", n)], objective=1.0, sense=ObjSense.MAXIMIZE),
    ),
    "negative-right-hand-side": (
        "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 5 AND SUM(x) >= -{n} MAXIMIZE SUM(x)",
        lambda n: dict(lower=0.0, upper=5.0, rows=[(1.0, ">=", -n)], objective=1.0, sense=ObjSense.MAXIMIZE),
    ),
    "lower-bound": (
        "DECIDE x(REAL) SUCH THAT x >= -{n} AND x <= 5 AND SUM(x) <= 100 MINIMIZE SUM(x)",
        lambda n: dict(lower=-n, upper=5.0, rows=[(1.0, "<=", 100.0)], objective=1.0, sense=ObjSense.MINIMIZE),
    ),
    "upper-bound": (
        "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= {n} AND SUM(x) >= 100 MINIMIZE SUM(x)",
        lambda n: dict(lower=0.0, upper=n, rows=[(1.0, ">=", 100.0)], objective=1.0, sense=ObjSense.MINIMIZE),
    ),
}

# The numbers written into a position: just under the threshold and at it. A coefficient warns from
# DECIDE_LARGE_COEFFICIENT (1 / the integrality tolerance); a right-hand side or a bound from DECIDE_LARGE_TOTAL (the
# feasibility tolerance / the machine epsilon, 4503599627.370496). The numbers here are written out, not read from the
# C++ constants, so a change to either constant fails a test. A number over the threshold would reach the same line as
# the one at it (`fabs(value) >= threshold`, IsLargeCoefficient and IsLargeTotal in ilp_solver.cpp). Each position is
# a different place the check reads: a constraint coefficient, an objective coefficient, a right-hand side of either
# sign, a lower bound and an upper bound.
_COEFFICIENTS = ["999999", "1000000"]
_TOTALS = ["4503599627", "4503599627.370496"]
_CASES = [
    (position, n, float(n) >= LARGE_COEFFICIENT) for position in _COEFFICIENT_POSITIONS for n in _COEFFICIENTS
] + [(position, n, float(n) >= LARGE_TOTAL) for position in _TOTAL_POSITIONS for n in _TOTALS]
_POSITIONS = {**_COEFFICIENT_POSITIONS, **_TOTAL_POSITIONS}


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
@pytest.mark.parametrize("position,n,warns", _CASES, ids=[f"{position}-{n}" for position, n, _ in _CASES])
def test_a_number_in_a_linear_position_warns_from_its_threshold(oracle_solver, position, n, warns, mode_cli):
    decide, oracle_arguments = _POSITIONS[position]
    sql = f"SELECT id, x FROM {_TWO_ROWS} {decide.format(n=n)}"
    rows, cols = _answer(mode_cli, sql, expect_number_range=warns)
    arguments = oracle_arguments(float(n))
    result = _linear_oracle(oracle_solver, f"number_{position}_{n}", **arguments)

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, SOLVER * max(1.0, abs(result.objective_value)))


# IsSmallObjectiveCoefficient: the threshold itself (`<=`) of either sign, the first number over it, and the zero it
# excludes.
_SMALL_OBJECTIVE_CASES = [("0.000001", True), ("-0.000001", True), ("0.0000011", False), ("0", False)]


# A small number is checked on the built model before a backend reads it (ModelHoldsNumberOutOfRange), so one backend
# checks it. A forced backend keeps direct solve off, so the model is built.
@pytest.mark.parametrize("n,warns", _SMALL_OBJECTIVE_CASES, ids=[n for n, _ in _SMALL_OBJECTIVE_CASES])
def test_a_small_objective_coefficient_warns_from_its_threshold(decidb_cli_gurobi, n, warns):
    sql = f"SELECT id, x FROM {_TWO_ROWS} DECIDE x(REAL) SUCH THAT x <= 1 MAXIMIZE SUM({n} * x)"
    # A zero factor leaves an objective that is 0 whatever the decisions, which DeciDB warns of.
    zero = ["the objective is 0 whatever the decisions"] if float(n) == 0 else ()
    _values(decidb_cli_gurobi, sql, expect_number_range=warns, expect_warnings=zero)


def test_a_small_quadratic_objective_coefficient_warns(decidb_cli_gurobi):
    sql = f"SELECT id, x FROM {_TWO_ROWS} DECIDE x(REAL) SUCH THAT x >= 1 MINIMIZE SUM(0.0000001 * POWER(x, 2))"
    _values(decidb_cli_gurobi, sql, expect_number_range=True)


def test_a_small_constraint_coefficient_is_silent(decidb_cli_gurobi, oracle_solver):
    sql = f"SELECT id, x FROM {_TWO_ROWS} DECIDE x(REAL) SUCH THAT x <= 100 AND SUM(0.0000001 * x) <= 1 MAXIMIZE SUM(x)"
    rows, cols = _answer(decidb_cli_gurobi, sql, expect_number_range=False)
    result = _linear_oracle(
        oracle_solver,
        "small_constraint_coefficient",
        lower=0.0,
        upper=100.0,
        rows=[(1e-7, "<=", 1.0)],
        objective=1.0,
        sense=ObjSense.MAXIMIZE,
    )

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, SOLVER)


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_a_large_quadratic_objective_coefficient_warns(oracle_solver, mode_cli):
    """Only the Q matrix of the objective is large: 2000000 on x^2, with a linear part of 999999."""
    sql = f"""
        SELECT id, x FROM {_TWO_ROWS}
        DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 1
        MINIMIZE SUM(2000000 * POWER(x, 2) - 999999 * x)
    """
    rows, cols = _answer(mode_cli, sql, expect_number_range=True)

    oracle_solver.create_model("large_quadratic_objective")
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=1.0)
    oracle_solver.set_quadratic_objective(
        {f"x_{i}": -999999.0 for i in range(2)}, {(f"x_{i}", f"x_{i}"): 2e6 for i in range(2)}, ObjSense.MINIMIZE
    )
    result = oracle_solver.solve()

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, ORACLE_INTEGRALITY * max(1.0, abs(result.objective_value)))


# name -> (the clause that holds the number out of range, the oracle's linear part, Q coefficient and right-hand side).
_QUADRATIC_ROWS = {
    "q-coefficient": ("SUM(2000000 * POWER(x, 2)) <= 500000", 0.0, 2e6, 5e5),
    "linear-coefficient": ("SUM(POWER(x, 2) + 2000000 * x) <= 500000", 2e6, 1.0, 5e5),
    "right-hand-side": ("SUM(POWER(x, 2)) <= 5000000000", 0.0, 1.0, 5e9),
}


@pytest.mark.parametrize("row", sorted(_QUADRATIC_ROWS))
def test_a_large_quadratic_constraint_number_warns(decidb_cli_gurobi, oracle_solver, row):
    # The oracle result is cached under this function's source, not under the table: edit the source when the table changes.
    clause, linear, quadratic, rhs = _QUADRATIC_ROWS[row]
    sql = f"""
        SELECT id, x FROM {_TWO_ROWS}
        DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 10 AND {clause}
        MAXIMIZE SUM(x)
    """
    rows, cols = _answer(decidb_cli_gurobi, sql, expect_number_range=True)

    oracle_solver.create_model(f"large_quadratic_row_{row}")
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=10.0)
    oracle_solver.add_quadratic_constraint(
        {f"x_{i}": linear for i in range(2)}, {(f"x_{i}", f"x_{i}"): quadratic for i in range(2)}, "<=", rhs
    )
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(2)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, ORACLE_GAP * max(1.0, abs(result.objective_value)))


# name -> (the clause, the coefficient of each x in the oracle's row, the value the sum must differ from, the sense).
_INDICATOR_ROWS = {
    "coefficient": ("SUM(2000000 * x) <> 0", 2e6, 0.0, "MINIMIZE", ObjSense.MINIMIZE),
    "right-hand-side": ("SUM(x) <> 5000000000", 1.0, 5e9, "MAXIMIZE", ObjSense.MAXIMIZE),
}


@pytest.mark.parametrize("row", sorted(_INDICATOR_ROWS))
def test_a_large_indicator_number_warns(decidb_cli_gurobi, oracle_solver, row):
    """Gurobi states `<>` as indicator rows, so the number is in a row that carries its own coefficients."""
    # The oracle result is cached under this function's source, not under the table: edit the source when the table changes.
    clause, coefficient, differs_from, sense, oracle_sense = _INDICATOR_ROWS[row]
    sql = f"""
        SELECT id, x FROM {_TWO_ROWS}
        DECIDE x(INT) SUCH THAT x >= 0 AND x <= 900000 AND {clause}
        {sense} SUM(x)
    """
    rows, cols = _answer(decidb_cli_gurobi, sql, expect_number_range=True)

    oracle_solver.create_model(f"large_indicator_{row}")
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=900000.0)
    add_ne_indicator(oracle_solver, {f"x_{i}": coefficient for i in range(2)}, differs_from, name="ne")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(2)}, oracle_sense)
    result = oracle_solver.solve()

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, WHOLE)


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_a_big_m_derived_over_the_threshold_warns_where_it_exists(oracle_solver, mode_cli):
    """Every number the user wrote is under its threshold. HiGHS lowers `<>` with a Big-M of the sum's span (1.8e6), a number
    DeciDB derived. Gurobi states `<>` natively, so its model holds only the user's numbers."""
    sql = f"""
        SELECT id, x FROM {_TWO_ROWS}
        DECIDE x(INT) SUCH THAT x >= 0 AND x <= 900000 AND SUM(x) <> 7
        MAXIMIZE SUM(x)
    """
    rows, cols = _answer(mode_cli, sql, expect_number_range={"gurobi": False, "highs": True})

    oracle_solver.create_model("derived_big_m")
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=900000.0)
    add_ne_indicator(oracle_solver, {f"x_{i}": 1.0 for i in range(2)}, 7.0, name="ne")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(2)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, WHOLE)


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_a_number_just_under_each_threshold_is_silent(oracle_solver, mode_cli):
    """A coefficient of 999999 in the rows and the objective; a bound of 4503599627 on each side, and a right-hand side of
    4503599627. The thresholds are 1000000 and 4503599627.370496."""
    sql = f"""
        SELECT id, x FROM {_TWO_ROWS}
        DECIDE x(REAL) SUCH THAT x >= -4503599627 AND x <= 4503599627 AND SUM(999999 * x) <= 4503599627
        MAXIMIZE SUM(999999 * x)
    """
    rows, cols = _answer(mode_cli, sql, expect_number_range=False)
    result = _linear_oracle(
        oracle_solver,
        "just_under_the_thresholds",
        lower=-4503599627.0,
        upper=4503599627.0,
        rows=[(999999.0, "<=", 4503599627.0)],
        objective=999999.0,
        sense=ObjSense.MAXIMIZE,
    )

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, SOLVER * max(1.0, abs(result.objective_value)))


# name -> (the bounds written, the oracle's lower bound). Nothing else in a case is large, and the row is a floor so that
# it leaves the upper bound open.
_OPEN_BOUNDS = {
    "default": ("x >= 0", 0.0),
    "written-at-the-solvers-infinity": ("x >= -1e30 AND x <= 1e30", float("-inf")),
}


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
@pytest.mark.parametrize("name", sorted(_OPEN_BOUNDS))
def test_open_bounds_are_silent(oracle_solver, name, mode_cli):
    """A variable with no written upper bound has the solver's infinity above it, and a lower bound written at
    -1e30 or an upper at 1e30 is the same infinity. Infinity is no number."""
    bounds, lower = _OPEN_BOUNDS[name]
    sql = f"SELECT id, x FROM {_TWO_ROWS} DECIDE x(REAL) SUCH THAT {bounds} AND SUM(x) >= 1 MINIMIZE SUM(x)"
    rows, cols = _answer(mode_cli, sql, expect_number_range=False)
    result = _linear_oracle(
        oracle_solver,
        f"open_bounds_{name}",
        lower=lower,
        upper=None,
        rows=[(1.0, ">=", 1.0)],
        objective=1.0,
        sense=ObjSense.MINIMIZE,
    )

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, SOLVER * max(1.0, abs(result.objective_value)))


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_many_large_numbers_print_one_line(mode_cli):
    """A large coefficient, right-hand side, bound and objective coefficient in one model: still one line."""
    sql = f"""
        SELECT id, x FROM {_TWO_ROWS}
        DECIDE x(REAL) SUCH THAT x >= -5000000000 AND x <= 6000000000 AND SUM(2000000 * x) <= 7000000000
        MAXIMIZE SUM(4000000 * x)
    """
    _values(mode_cli, sql, expect_number_range=True)


@pytest.mark.smoke
def test_two_decide_nodes_that_both_warn_print_one_line(decidb_cli, oracle_solver):
    """The inner DECIDE is an N1 problem whose scores make h leave the normal range, so a direct plan warns from its own
    arithmetic (the solver path warns on the same query too, with DECIDB_TEST_DIRECT_SOLVE=off or a forced backend). The
    outer holds the coefficient 2000000, so its solver model warns. Both go through one per-query state: one line.
    The inner's value is 7 on a direct plan and 0 on Gurobi (it answers 0 for scores this small), so the outer bound is
    `100 + (inner)`: at least 100 whatever the inner returns, never binding on the outer's optimum (3), and the oracle
    solves the outer with an upper bound of 100."""
    inner = (
        "SELECT SUM(y) FROM (VALUES (1, 3e-155::DOUBLE), (2, 4e-155::DOUBLE)) u(id, s) "
        "DECIDE y(REAL) SUCH THAT SUM(POWER(y, 2)) <= 25 MAXIMIZE SUM(s * y)"
    )
    sql = f"""
        SELECT id, x FROM {_TWO_ROWS}
        DECIDE x(INT) SUCH THAT x >= 0 AND x <= 100 + ({inner}) AND SUM(2000000 * x) <= 7000000
        MAXIMIZE SUM(x)
    """
    rows, cols = _answer(decidb_cli, sql, expect_number_range=True)

    oracle_solver.create_model("two_decide_nodes")
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=100.0)
    oracle_solver.add_constraint({f"x_{i}": 2000000.0 for i in range(2)}, "<=", 7000000.0, name="cap")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(2)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()

    assert result.status == SolverStatus.OPTIMAL
    _judge(rows, cols, result, WHOLE)


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_diagnose_prints_once_when_the_solved_model_is_large(mode_cli):
    """The solved model and the repair model both hold 6000000000; the line is printed for the first."""
    cli = mode_cli
    rows, columns = cli.execute(
        f"""
        DIAGNOSE SELECT id, x FROM {_TWO_ROWS}
        DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 5 AND SUM(x) >= 6000000000
        MAXIMIZE SUM(x)
        """,
        expect_number_range=True,
    )

    assert {row[columns.index("state")] for row in rows} == {"infeasible"}


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_diagnose_prints_once_for_a_number_only_the_repair_model_holds(mode_cli):
    """`10000000 * x <= 50000000` is a bound on one decision, so the solved model holds `x <= 5` and no number out of
    range; the repair model keeps the row, and its coefficient is the number out of range."""
    cli = mode_cli
    sql = f"""
        SELECT id, x FROM (VALUES (1, 5)) t(id, lo)
        DECIDE x(INT) SUCH THAT x <> 5 AND x >= lo AND 10000000 * x <= 50000000
        MINIMIZE SUM(x)
    """
    cli.assert_error(sql, verdict=INFEASIBLE, expect_number_range=False)
    rows, columns = cli.execute("DIAGNOSE " + sql, expect_number_range=True)

    assert {row[columns.index("state")] for row in rows} == {"infeasible"}


def test_a_row_demand_past_the_double_range_does_not_open_the_repair_box(decidb_cli_gurobi):
    """`SUM(0.00000001 * x) >= 1e308` asks of each x what no double holds (|rhs| / coefficient is 1e316), so the repair
    box is opened by its floor, ten times the column's own magnitude, and not without bound: the cap on x is repaired
    to 55, not to the solver's infinity. (HiGHS refuses the range, so only Gurobi runs it.)"""
    cli = decidb_cli_gurobi
    sql = """
        DIAGNOSE SELECT id, x FROM (VALUES (1), (2)) t(id)
        DECIDE x(REAL) SUCH THAT x <= 5 AND SUM(0.00000001 * x) >= 1e308
        MAXIMIZE SUM(x)"""
    rows, columns = cli.execute(sql, expect_number_range=True)
    changes = {row[columns.index("clause")]: row[columns.index("suggested_change")] for row in rows}
    assert changes["x <= 5"] == "x <= 55", rows


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_a_direct_solved_query_prints_nothing(decidb_cli, oracle_solver, mode_cli):
    """The A1 rule answers `x <= 5000000000` with no solver and no model, so no solver tolerance applies. The same
    query on the solver path (`off`, which a forced backend takes anyway) holds the bound and warns."""
    sql = f"SELECT id, x FROM {_TWO_ROWS} DECIDE x(INT) SUCH THAT x >= 0 AND x <= 5000000000 MAXIMIZE SUM(x)"
    direct, cols = decidb_cli.execute(f"SET decide_direct_solve='require'; {sql}", expect_number_range=False)
    solver, solver_cols = _answer(mode_cli, sql, expect_number_range=True)
    oracle_solver.create_model("capped_at_five_billion")
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=5e9)
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(2)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL

    _judge(direct, cols, result, WHOLE)
    _judge(solver, solver_cols, result, WHOLE)


def test_the_direct_key_declares_a_query_that_warns_only_on_a_solver(decidb_cli, decidb_cli_highs, oracle_solver):
    """`{"direct": False, "gurobi": True, "highs": True}` holds in every run. The A1 rule answers this query with no
    model when the run leaves direct solve on (silent), and the solver path warns when `DECIDB_TEST_DIRECT_SOLVE=off`
    sends it there (the backend's key) or when a backend is forced (the forced wrapper's key)."""
    sql = f"SELECT id, x FROM {_TWO_ROWS} DECIDE x(INT) SUCH THAT x >= 0 AND x <= 5000000000 MAXIMIZE SUM(x)"
    declared = {"direct": False, "gurobi": True, "highs": True}
    oracle_solver.create_model("capped_at_five_billion")
    for i in range(2):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=5e9)
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(2)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    for cli in (decidb_cli, decidb_cli_highs):
        rows, cols = cli.execute(sql, expect_number_range=declared)
        _judge(rows, cols, result, WHOLE)


# The tolerances DeciDB sets on both backends (DECIDE_FEASIBILITY_TOLERANCE, DECIDE_INTEGRALITY_TOLERANCE, both 1e-6)
# are the ones the warning's thresholds are derived from. The two tests below fail if a backend stops setting them:
# HiGHS' own `primal_feasibility_tolerance` is 1e-7, and Gurobi's `IntFeasTol` is 1e-5.
@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_a_row_is_satisfied_within_the_feasibility_tolerance(mode_cli, oracle_solver):
    """`SUM(x) >= 1.5000005` over three columns capped at 0.5 misses by 5e-7, inside 1e-6, so both backends answer
    (HiGHS at its own 1e-7 says infeasible), and so does the oracle at Gurobi's default feasibility tolerance (1e-6).
    A miss of 1.5e-6 is outside it."""
    cli = mode_cli
    query = "SELECT id, x FROM (VALUES (1), (2), (3)) t(id) DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 0.5 AND SUM(x) >= {n} MINIMIZE SUM(x)"
    rows, cols = _answer(cli, query.format(n="1.5000005"), expect_number_range=False)
    oracle_solver.create_model("within_the_feasibility_tolerance")
    for i in range(3):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=0.5)
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i in range(3)}, ">=", 1.5000005)
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(3)}, ObjSense.MINIMIZE)
    result = oracle_solver.solve()

    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_data([(1,), (2,), (3,)], ["x"]), tolerance=FLOAT)
    cli.assert_error(query.format(n="1.5000015"), verdict=INFEASIBLE, expect_number_range=False)


@pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
def test_an_integer_column_is_integral_within_the_integrality_tolerance(mode_cli):
    """The first row misses the integer point (1, 1, 1) by 4e-6. Gurobi at its own `IntFeasTol` of 1e-5 takes the
    near-integral relaxation vertex for it and answers (1, 1, 1), which breaks the row; at 1e-6 it branches. The best
    whole-number point is found by enumeration, with no solver."""
    rows = [
        ([0.59, 1.105, 0.202], 1.896996),
        ([1.127, 1.649, 1.204], 3.979996),
        ([0.332, 0.299, 0.933], 1.563998),
    ]
    clauses = " AND ".join(
        "SUM(" + " + ".join(f"{a}*v{i}" for i, a in enumerate(coefficients)) + f") <= {limit:.6f}"
        for coefficients, limit in rows
    )
    sql = (
        "SELECT v0, v1, v2 FROM (VALUES (1)) t(id) DECIDE v0(INT), v1(INT), v2(INT) SUCH THAT "
        f"v0 >= 0 AND v0 <= 6 AND v1 >= 0 AND v1 <= 6 AND v2 >= 0 AND v2 <= 6 AND {clauses} "
        "MAXIMIZE SUM(1*v0 + 2*v1 + 2*v2)"
    )
    best = max(
        (
            point
            for point in itertools.product(range(7), repeat=3)
            if all(sum(a * v for a, v in zip(coefficients, point)) <= limit + FLOAT for coefficients, limit in rows)
        ),
        key=lambda point: point[0] + 2 * point[1] + 2 * point[2],
    )
    result, _ = mode_cli.execute(sql, expect_number_range=False)

    assert result == [best]
