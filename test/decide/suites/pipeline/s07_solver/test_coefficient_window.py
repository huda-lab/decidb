"""A coefficient's magnitude is the solver's problem, not the user's.

HiGHS enforces a magnitude window on every constraint-matrix entry inside
``passModel``, at both ends and with different consequences. An entry at or below
``small_matrix_value`` (1e-9) is deleted from the matrix and ``passModel`` returns
``kWarning``; an entry at or above ``large_matrix_value`` (1e15) makes it return
``kError``. Gurobi has no such window. The loader treated every non-``kOk`` status as
fatal, so both edges surfaced as ``INTERNAL Error: Failed to pass model to HiGHS``
with a stack trace, and an ordinary query worked or crashed depending on which solver
happened to be installed.

Neither edge is a malformed query. A per-unit rate of 1e-9 is data — a rate, a cost in
the wrong unit. The heavy end is reached by coefficients DeciDB generates itself: the
Big-M closing ``<>`` / ``MIN`` / ``MAX`` is the decision's own span, so ``x <= 4e15``
puts a 4e15 entry in the matrix while every number the user typed is in range. The
infeasible engine reaches the low end the same way — its tier-1 weights are
``ref / rms(Aᵢ)``, so a row with 1e9-scale coefficients earns a 1e-9 weight, and that
weight becomes a matrix entry in the stage-2 budget row.

Each out-of-window row is now multiplied through by its own power of two, bounds
included, before the matrix is packed. Scaling a row by a positive constant leaves the
constraint's meaning exactly intact, so it cannot change an answer; rounding a
sub-tolerance entry to zero — which is what HiGHS itself does — can, and
``test_a_tiny_coefficient_on_a_floor_is_not_rounded_away`` is the case that proves it.

Covers:
  - test_a_tiny_coefficient_is_not_dropped: the original crash, now a result
  - test_a_tiny_coefficient_on_a_floor_is_not_rounded_away: rounding would say infeasible
  - test_a_large_data_coefficient_loads: the heavy edge, from ordinary data
  - test_a_generated_big_m_above_the_ceiling_loads: the heavy edge, from our own Big-M
  - test_the_backends_agree_across_the_window: no answer depends on the host's solver
  - test_a_heavy_row_diagnosis_names_a_repair: the stage-2 budget row loads
  - test_a_bound_past_the_solvers_infinity_is_answered: a limit HiGHS cannot hold
  - test_a_bound_past_infinity_on_the_open_side_still_solves: and still constrains
  - test_a_bound_no_scaling_can_reach_is_refused: 1e40 is not the 1e30 sentinel
  - test_a_row_spanning_the_window_is_refused_in_sql_terms: scaling has a limit
  - test_a_bound_too_large_to_scale_is_refused_in_sql_terms: so does the bound it carries
  - test_a_column_or_objective_outside_the_window_is_solved: a column bound or objective no row scaling reaches
  - test_a_scaled_columns_open_side_stays_open: the column's "no bound" side is not scaled into a bound
  - test_an_objective_spanning_the_window_is_refused_in_sql_terms: the objective's scaling has a limit too
  - test_a_repair_model_outside_the_window_names_the_repair: and under DIAGNOSE, the repair model loads
  - test_a_repair_model_highs_refuses_is_reported_as_such: one it refuses is no answer about the repair
  - test_a_refusal_a_decision_limit_causes_says_so: a set that fits as written fails only for a scaled limit
  - test_a_refusal_the_written_numbers_cause_quotes_them: one that does not fit as written quotes its own numbers
"""

import re

import pytest

from testkit.judge.alignment import by_data
from suites.language.scope_cases import scope_solver  # noqa: F401 -- fixture
from testkit.judge.answer import judge_against_oracle, judge_language
from testkit.oracle.language import AnrModel, Decision, Objective, Var, clause, ge, le, reduce
from testkit.oracle.model import VarType, ObjSense, SolverStatus
from testkit.harness.config import DirectSolve, Mode
from testkit.oracle.tolerance import FLOAT, SOLVER
from testkit.judge.errors import INFEASIBLE, UNBOUNDED


# `SUM(w * x)` over two rows, as both DeciDB SQL and an oracle model. The weight and the
# bound are what each test varies; everything else is held still so the only thing under
# test is where the coefficient lands relative to HiGHS's window.
def _weighted_sum_sql(weight, box, sense, rhs, obj):
    return f"""
        SELECT id, x FROM (VALUES (1,{weight}),(2,{weight})) t(id,w)
        DECIDE x(REAL)
        SUCH THAT x >= 0 AND x <= {box} AND SUM(w * x) {sense} {rhs}
        {obj} SUM(x)
    """


#: The rows of both queries' `t`, by id: x_i is row i's.
_TWO_ROWS = [(1,), (2,)]


def _judge_relative(rows, cols, result, rel):
    """DeciDB's whole answer against the oracle's model, with its optimum within ``rel`` of the oracle's scale."""
    tolerance = rel * max(1.0, abs(result.objective_value))
    judge_against_oracle(rows, cols, result, by_data(_TWO_ROWS, cols[1:]), tolerance=tolerance)


def _weighted_sum_oracle(oracle, name, weight, box, sense, rhs, obj):
    oracle.create_model(name)
    for i in range(2):
        oracle.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=box)
    oracle.add_constraint({f"x_{i}": weight for i in range(2)}, sense, rhs, name="row")
    oracle.set_objective({f"x_{i}": 1.0 for i in range(2)}, obj)
    return oracle.solve()


def test_a_tiny_coefficient_is_not_dropped(decidb_cli_highs, oracle_solver):
    """`SUM(w * x) <= 1` with `w = 1e-9` is an ordinary query with an ordinary answer.

    This is the query the bug was reported on. It crashed because HiGHS deleted both
    matrix entries and said so with a `kWarning` the loader read as fatal.
    """
    rows, cols = decidb_cli_highs.execute(_weighted_sum_sql("0.000000001", 5, "<=", 1, "MAXIMIZE"))
    result = _weighted_sum_oracle(oracle_solver, "tiny_cap", 1e-9, 5.0, "<=", 1.0, ObjSense.MAXIMIZE)

    assert result.status == SolverStatus.OPTIMAL
    _judge_relative(rows, cols, result, FLOAT)


def test_a_tiny_coefficient_on_a_floor_is_not_rounded_away(decidb_cli_highs, oracle_solver):
    """The case that rules out rounding a sub-tolerance entry to zero.

    `1e-9·x₁ + 1e-9·x₂ >= 1` is satisfiable — `x` reaches 1e10, so the row needs a
    total of 1e9. Round both coefficients to zero and the row becomes `0 >= 1`, and a
    query with a perfectly good answer is reported infeasible. Scaling the row up
    instead keeps the answer, which is why the fix scales rather than rounds.

    The split between the two variables is degenerate — either can carry the whole
    total — so the objective is what the oracle pins, not the individual values.
    """
    rows, cols = decidb_cli_highs.execute(
        _weighted_sum_sql("1e-9", "1e10", ">=", 1, "MINIMIZE"), expect_number_range=True
    )
    result = _weighted_sum_oracle(oracle_solver, "tiny_floor", 1e-9, 1e10, ">=", 1.0, ObjSense.MINIMIZE)

    assert result.status == SolverStatus.OPTIMAL
    _judge_relative(rows, cols, result, SOLVER)


def test_a_large_data_coefficient_loads(decidb_cli_highs, oracle_solver):
    """`w = 1e16` is above HiGHS's ceiling, and is still just a number in a column."""
    rows, cols = decidb_cli_highs.execute(
        _weighted_sum_sql("1e16", 5, "<=", "1e20", "MAXIMIZE"), expect_number_range=True
    )
    result = _weighted_sum_oracle(oracle_solver, "large_cap", 1e16, 5.0, "<=", 1e20, ObjSense.MAXIMIZE)

    assert result.status == SolverStatus.OPTIMAL
    _judge_relative(rows, cols, result, FLOAT)


# `MAX(x) >= 3` closes over a Big-M taken from `x`'s own span, so the bound below puts a
# 4e15 entry in the matrix while nothing in the query is written above 4e15. The language
# oracle states the MAX natively, with no Big-M.
_BIG_M_SQL = """
    SELECT id, x FROM (VALUES (1),(2)) t(id)
    DECIDE x(REAL)
    SUCH THAT x >= 0 AND x <= {box} AND MAX(x) >= 3
    MAXIMIZE SUM(x)
"""


def test_a_generated_big_m_above_the_ceiling_loads(decidb_cli_highs, scope_solver):
    """A Big-M over the ceiling is DeciDB's number, not the user's, and must load.

    A bound of 9e14 always worked and 1e15 did not, which is HiGHS's
    `large_matrix_value` showing through as a cliff in DECIDE's own syntax.
    """
    x = Var("x")
    model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x", var_type=VarType.CONTINUOUS)])
    maximize = Objective(ObjSense.MAXIMIZE, reduce("sum", x))
    for box in (9e14, 4e15):
        clauses = [clause(le(x, box)), clause(ge(reduce("max", x), 3))]
        expected = model.solve(scope_solver, clauses, maximize)
        assert expected.status == SolverStatus.OPTIMAL
        rows, cols = decidb_cli_highs.execute(_BIG_M_SQL.format(box=f"{box:.0f}"), expect_number_range=True)
        reached = judge_language(model, [dict(zip(cols, row)) for row in rows], clauses, maximize)
        assert reached == pytest.approx(expected.objective, rel=FLOAT)


# The three weighted-sum queries (tiny cap, tiny floor, large cap) are the SQL of the three tests above, which hold
# HiGHS to the Gurobi oracle on them; row scaling is in the HiGHS loader alone.
@pytest.mark.parametrize("box", [pytest.param(4e15, id="big-m")])
def test_the_backends_agree_across_the_window(decidb_cli_highs, decidb_cli_gurobi, scope_solver, box):
    """Which solver is installed must not decide whether a query has an answer.

    Row scaling multiplies by a power of two, which is exact in binary floating point,
    so the two backends solve bit-identical constraints, and each reaches the language
    oracle's optimum to the solvers' own tolerances.
    """
    x = Var("x")
    model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x", var_type=VarType.CONTINUOUS)])
    clauses = [clause(le(x, box)), clause(ge(reduce("max", x), 3))]
    maximize = Objective(ObjSense.MAXIMIZE, reduce("sum", x))
    expected = model.solve(scope_solver, clauses, maximize)
    assert expected.status == SolverStatus.OPTIMAL
    for cli in (decidb_cli_highs, decidb_cli_gurobi):
        rows, cols = cli.execute(_BIG_M_SQL.format(box=f"{box:.0f}"), expect_number_range=True)
        reached = judge_language(model, [dict(zip(cols, row)) for row in rows], clauses, maximize)
        assert reached == pytest.approx(expected.objective, rel=SOLVER)


def test_a_heavy_row_diagnosis_names_a_repair(decidb_cli_highs):
    """A 1e9-scale row makes the engine weight a repair knob at 1e-9.

    That weight is a matrix entry in the stage-2 budget row, so this query used to end
    at "the solver could not analyse the repair model" on HiGHS while Gurobi named the
    edit — a diagnosis that declined for a reason having nothing to do with the query.
    """
    rows, cols = decidb_cli_highs.execute(
        """
        DIAGNOSE SELECT id, x AS contrib
        FROM (VALUES (1,1e9),(2,1e9),(3,1e9)) t(id,w)
        DECIDE x(REAL)
        SUCH THAT x >= 0 AND x <= 5000 AND SUM(w * x) <= 1e15 AND SUM(x) >= 30000
        MAXIMIZE SUM(x)
    """,
        expect_number_range=True,
    )

    clause = cols.index("clause")
    change = cols.index("suggested_change")
    assert not any("could not analyse" in str(r[change]) for r in rows)
    assert any(r[clause] == "x <= 5000" and r[change] == "x <= 10000" for r in rows), rows


# A row bound has a window of its own: HiGHS reads |bound| >= `infinite_bound` (1e20) as
# ±infinity, which on one side of a row is an error and on the other silently drops the
# constraint. A row carrying such a limit is therefore scaled DOWN even though its
# coefficients were never out of range, and the scaling is capped so that a bound which
# was representable stays representable — a rescue that deletes a row would be the same
# silent model change the dropped-coefficient case was.
_BOUND_SQL = """
    SELECT id, x FROM (VALUES (1),(2)) t(id)
    DECIDE x(REAL)
    SUCH THAT x >= 0 AND x <= 5 AND {clause}
    MAXIMIZE SUM(x)
"""


@pytest.mark.parametrize("clause", ["SUM(x) >= 1e25", "SUM(x) <= -1e25", "SUM(x) = 1e25"])
def test_a_bound_past_the_solvers_infinity_is_answered(decidb_cli_highs, decidb_cli_gurobi, clause):
    """A finite limit no assignment can reach is an infeasible query, not a load failure.

    `SUM(x) >= 1e25` is unsatisfiable against `x <= 5`, and Gurobi has always said so.
    HiGHS cannot hold the bound as a number, so the row used to die at `passModel` with
    an internal error instead. Scaling the row down brings the bound back under
    `infinite_bound` and HiGHS answers the question it was asked.
    """
    sql = _BOUND_SQL.format(clause=clause)
    decidb_cli_highs.assert_error(sql, verdict=INFEASIBLE, expect_number_range=True)
    decidb_cli_gurobi.assert_error(sql, verdict=INFEASIBLE, expect_number_range=True)


@pytest.mark.parametrize("clause", ["SUM(x) <= 1e25", "SUM(x) >= -1e25"])
def test_a_bound_past_infinity_on_the_open_side_still_solves(
    decidb_cli_highs, decidb_cli_gurobi, oracle_solver, clause
):
    """The same magnitude pointing the other way is satisfiable, and still solves.

    These two never crashed — HiGHS reads the bound as ±infinity and drops the row rather
    than erroring — so they pin the other half of the rule: the fix must not turn a query
    that answered into one that refuses, whichever direction the oversized limit points.
    """
    sql = _BOUND_SQL.format(clause=clause)
    sense, rhs = clause.split()[1], float(clause.split()[2])
    result = _weighted_sum_oracle(oracle_solver, "open_side_bound", 1.0, 5.0, sense, rhs, ObjSense.MAXIMIZE)
    assert result.status == SolverStatus.OPTIMAL
    for cli in (decidb_cli_highs, decidb_cli_gurobi):
        rows, cols = cli.execute(sql, expect_number_range=True)
        _judge_relative(rows, cols, result, FLOAT)


@pytest.mark.parametrize("clause", ["SUM(x) >= 1e40", "SUM(x) <= -1e40", "SUM(x) >= 1e30"])
def test_a_bound_no_scaling_can_reach_is_refused(decidb_cli_highs, clause):
    """A limit so far out that scaling it back drags the coefficients under the floor.

    These are the bounds that pin how the limit is READ. HiGHS spells "no bound on this
    side" as ±1e30, so a row's open side always carries that value — and a user limit of
    1e40, or of 1e30 exactly, is indistinguishable from the sentinel by magnitude alone.
    Guessing from the packed range row let a real limit be mistaken for "no bound" and
    passed straight through to the internal error it was supposed to prevent. The limit
    is read from the clause instead, and the sense says which side it lands on.
    """
    decidb_cli_highs.assert_error_at(
        f"""
        SELECT id, x FROM (VALUES (1),(2)) t(id)
        DECIDE x(REAL)
        SUCH THAT x >= 0 AND x <= 5 AND {clause}
        MAXIMIZE SUM(x)
    """,
        kind="Not implemented Error",
        at=clause,
        word="the constraint holds numbers too far apart in size",
        expect_number_range=True,
    )


def test_a_row_spanning_the_window_is_refused_in_sql_terms(decidb_cli_highs):
    """No single factor holds both ends of a row spanning more than the window.

    Scaling is all the loader is allowed to do — it may move a row, never reshape it —
    so this one is refused, pointing at the clause rather than reporting a solver-internal status.
    """
    decidb_cli_highs.assert_error_at(
        """
        SELECT id, x, y FROM (VALUES (1,1e-12,1e16)) t(id,a,b)
        DECIDE x(REAL), y(REAL)
        SUCH THAT x >= 0 AND x <= 5 AND y >= 0 AND y <= 5 AND SUM(a*x + b*y) <= 1e18
        MAXIMIZE SUM(x + y)
    """,
        kind="Not implemented Error",
        at="SUM(a*x + b*y) <= 1e18",
        word="the constraint holds numbers too far apart in size",
        expect_number_range=True,
    )


def test_a_bound_too_large_to_scale_is_refused_in_sql_terms(decidb_cli_highs):
    """The bound rides along with the row, and has a ceiling of its own.

    Scaling `1e-12` up into the window multiplies a limit of `1e19` past HiGHS's
    `infinite_bound`, at which point it stops being a limit at all. Refused, as a spread of the row's own numbers is.
    """
    decidb_cli_highs.assert_error_at(
        """
        SELECT id, x FROM (VALUES (1,1e-12)) t(id,w)
        DECIDE x(REAL)
        SUCH THAT x >= 0 AND x <= 5 AND SUM(w*x) <= 1e19
        MAXIMIZE SUM(x)
    """,
        kind="Not implemented Error",
        at="SUM(w*x) <= 1e19",
        word="the constraint holds numbers too far apart in size",
        expect_number_range=True,
    )


# A column bound and the objective have windows of their own, and row scaling reaches neither. `passModel` refuses a
# column floor at or above `infinite_bound` and reads a linear objective coefficient there as an infinite cost;
# `passHessian` refuses a Hessian entry at or above `large_matrix_value` and drops one at or below `small_matrix_value`,
# so the objective HiGHS minimised was not the one written. A column is placed by LP column scaling (x = 2^e·x', its
# bounds divided and its entries multiplied), the objective by one factor over all its coefficients, each a power of
# two, and the answer is scaled back. Direct solve is off, or A1 would answer the quadratic objectives without HiGHS.
def _row_pair_oracle(oracle, lb, ub, linear, quadratic):
    """Two independent rows of `x`, each minimising `quadratic·x² + linear·x`."""
    oracle.create_model("row_pair")
    names = [f"x_{i}" for i in range(2)]
    for v in names:
        oracle.add_variable(v, VarType.CONTINUOUS, lb=lb, ub=ub)
    if quadratic:
        oracle.set_quadratic_objective(
            {v: linear for v in names}, {(v, v): quadratic for v in names}, ObjSense.MINIMIZE
        )
    else:
        oracle.set_objective({v: linear for v in names}, ObjSense.MINIMIZE)
    return oracle.solve(), [names]


def _cost_pair_oracle(oracle):
    """Two rows of `x + y >= 5` over `[0, 10]` boxes, `x` costing 1e25 and `y` 2e25."""
    oracle.create_model("cost_pair")
    for i in range(2):
        oracle.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        oracle.add_variable(f"y_{i}", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        oracle.add_constraint({f"x_{i}": 1.0, f"y_{i}": 1.0}, ">=", 5.0, name=f"row_{i}")
    oracle.set_objective(
        {**{f"x_{i}": 1e25 for i in range(2)}, **{f"y_{i}": 2e25 for i in range(2)}}, ObjSense.MINIMIZE
    )
    return oracle.solve(), [[f"x_{i}" for i in range(2)], [f"y_{i}" for i in range(2)]]


@pytest.mark.parametrize(
    "decide, build, large",
    [
        pytest.param(
            "x(REAL) SUCH THAT x >= 1e25 MINIMIZE SUM(x)",
            lambda o: _row_pair_oracle(o, 1e25, None, 1.0, 0.0),
            True,
            id="column-bound",
        ),
        pytest.param(
            "x(REAL) SUCH THAT x BETWEEN 0 AND 10 MINIMIZE SUM(1e16 * POWER(x - 1, 2))",
            lambda o: _row_pair_oracle(o, 0.0, 10.0, -2e16, 1e16),
            True,
            id="large-objective",
        ),
        pytest.param(
            "x(REAL) SUCH THAT x BETWEEN 0 AND 10 MINIMIZE SUM(1e-12 * POWER(x - 1, 2))",
            lambda o: _row_pair_oracle(o, 0.0, 10.0, -2e-12, 1e-12),
            True,
            id="small-objective",
        ),
        pytest.param(
            "x(REAL), y(REAL) SUCH THAT x BETWEEN 0 AND 10 AND y BETWEEN 0 AND 10 AND x + y >= 5 "
            "MINIMIZE SUM(1e25 * x + 2e25 * y)",
            _cost_pair_oracle,
            True,
            id="large-cost",
        ),
    ],
)
def test_a_column_or_objective_outside_the_window_is_solved(decidb_cli_highs, oracle_solver, decide, build, large):
    """HiGHS answers what the oracle answers once each is scaled into its window.

    - column-bound: the column scale. `x >= 1e25` is a floor `passModel` refused.
    - large-objective: the objective scaled down. A 2e16 Hessian entry was a `passHessian` refusal.
    - small-objective: the objective scaled up. A 2e-12 Hessian entry was dropped, and HiGHS answered x = 0.
    - large-cost: the linear coefficients cap the objective's scale. Costs read as infinite failed the solve.
    """
    cli = decidb_cli_highs.under(Mode(direct=DirectSolve.OFF))
    rows, cols = cli.execute(f"SELECT * FROM (VALUES (1),(2)) t(id) DECIDE {decide}", expect_number_range=large)
    result, columns = build(oracle_solver)

    assert result.status == SolverStatus.OPTIMAL
    for c, names in enumerate(columns):
        expected = [result.variable_values[v] for v in names]
        assert [r[1 + c] for r in rows] == pytest.approx(expected, rel=SOLVER, abs=SOLVER), rows
    _judge_relative(rows, cols, result, SOLVER)


@pytest.mark.parametrize(
    "clauses, lb, ub, sense",
    [
        pytest.param("x >= 9e29", 9e29, None, ("MAXIMIZE", ObjSense.MAXIMIZE), id="open-above"),
        pytest.param("x <= -9e29 AND x >= -1e30", -1e30, -9e29, ("MINIMIZE", ObjSense.MINIMIZE), id="open-below"),
    ],
)
def test_a_scaled_columns_open_side_stays_open(decidb_cli_highs, oracle_solver, clauses, lb, ub, sense):
    """A column scaled for one bound keeps "no bound" on its other side.

    The floor of 9e29 needs a scale of 2^34, which would bring the 1e30 "no bound" sentinel on the other side down to
    5.8e19, inside the window, as a real ceiling: HiGHS would answer x = 1e30 where the oracle finds no optimum.
    """
    oracle_solver.create_model("open_side")
    oracle_solver.add_variable("x", VarType.CONTINUOUS, lb=lb, ub=ub)
    oracle_solver.set_objective({"x": 1.0}, sense[1])
    assert oracle_solver.solve().status == SolverStatus.UNBOUNDED

    decidb_cli_highs.assert_error(
        f"SELECT id, x FROM (VALUES (1),(2)) t(id) DECIDE x(REAL) SUCH THAT {clauses} {sense[0]} SUM(x)",
        verdict=UNBOUNDED,
        expect_number_range=True,
    )


def test_an_objective_spanning_the_window_is_refused_in_sql_terms(decidb_cli_highs):
    """No single factor holds an objective whose own coefficients span more than the window.

    The objective is moved, never reshaped, as a row is: `POWER(w*x - 1, 2)` with `w` at 1e-6 and 1e7 puts Hessian
    entries 1e-12 and 1e14 side by side, and the query is refused at the objective rather than solved with the small
    entry dropped.
    """
    cli = decidb_cli_highs.under(Mode(direct=DirectSolve.OFF))
    cli.assert_error_at(
        """
        SELECT id, x FROM (VALUES (1,1e-6),(2,1e7)) t(id,w)
        DECIDE x(REAL)
        SUCH THAT x BETWEEN 0 AND 10
        MINIMIZE SUM(POWER(w * x - 1, 2))
    """,
        kind="Not implemented Error",
        at="SUM(POWER(w * x - 1, 2))",
        word="the objective holds numbers too far apart in size",
        expect_number_range=True,
    )


def test_a_repair_model_outside_the_window_names_the_repair(decidb_cli_highs):
    """A repair model whose objective is outside HiGHS's window is scaled into it as the query's own is.

    `x BETWEEN 0 AND 5 AND x >= 8` is infeasible on its bounds alone, so the query's own model never reaches HiGHS; the
    repair model carries the objective, whose 2e16 Hessian entry HiGHS refused, and the diagnosis then said "the solver
    could not analyse the repair model". `x >= 5` is the repair.
    """
    rows, cols = decidb_cli_highs.execute(
        """
        DIAGNOSE SELECT id, x FROM (VALUES (1),(2)) t(id)
        DECIDE x(REAL)
        SUCH THAT x BETWEEN 0 AND 5 AND x >= 8
        MINIMIZE SUM(1e16 * POWER(x - 1, 2))
    """,
        expect_number_range=True,
    )
    clause = cols.index("clause")
    change = cols.index("suggested_change")
    assert any(r[clause] == "x >= 8" and r[change] == "x >= 5" for r in rows), rows


def test_a_repair_model_highs_refuses_is_reported_as_such(decidb_cli_highs):
    """A repair model HiGHS refuses is no answer about the repair: the diagnosis says the solver could not analyse it.

    The repair is found with the objective cleared; the objective spanning the window is refused only when the repair
    model is solved again with it, and a candidate without its objective cannot be compared with another. Read as an
    answer, that refusal would report "no loosening of the clauses you wrote restores feasibility", which `x >= 5`
    refutes.
    """
    cli = decidb_cli_highs.under(Mode(direct=DirectSolve.OFF))
    rows, cols = cli.execute(
        """
        DIAGNOSE SELECT id, x FROM (VALUES (1,1e-6),(2,1e7)) t(id,w)
        DECIDE x(REAL)
        SUCH THAT x BETWEEN 0 AND 5 AND x >= 8
        MINIMIZE SUM(POWER(w * x - 1, 2))
    """,
        expect_number_range=True,
    )
    change = cols.index("suggested_change")
    assert any("could not analyse the repair model" in str(r[change]) for r in rows), rows
    assert not any("no loosening" in str(r[change]) for r in rows), rows


# A column scaled for a limit past `infinite_bound` multiplies its entries, so a row or objective that fits the window
# as written can fail once scaled. The message is one whatever the cause (a decision's limit, or the row's own numbers),
# and it points at the row's clause or the objective.
@pytest.mark.parametrize(
    "sql, at, word",
    [
        pytest.param(
            """
            SELECT id, x, y FROM (VALUES (1,1e-16),(2,1e-16)) t(id,w)
            DECIDE x(REAL), y(REAL)
            SUCH THAT x >= 1e29 AND y BETWEEN 0 AND 5 AND SUM(x + w*y) >= 0
            MINIMIZE SUM(x)
            """,
            "SUM(x + w*y) >= 0",
            "the constraint holds numbers too far apart in size",
            id="row",
        ),
        pytest.param(
            """
            SELECT id, x FROM (VALUES (1,1e29,1.0),(2,0.0,0.0001)) t(id,lb,w)
            DECIDE x(REAL)
            SUCH THAT x >= lb
            MINIMIZE SUM(POWER(w * x - 1, 2))
            """,
            "SUM(POWER(w * x - 1, 2))",
            "the objective holds numbers too far apart in size",
            id="objective",
        ),
    ],
)
def test_a_refusal_a_decision_limit_causes_says_so(decidb_cli_highs, sql, at, word):
    """As written, each fits the window; a scaled `x` puts a 1.07374e+09 entry beside 1e-16, or a 2.3e+18 Hessian
    entry beside 2e-8. The refusal points at the row or the objective, and the scaled numbers appear nowhere."""
    cli = decidb_cli_highs.under(Mode(direct=DirectSolve.OFF))
    cli.assert_error_at(sql, kind="Not implemented Error", at=at, word=word, expect_number_range=True)
    stderr = cli.execute_raw(sql, expect_number_range=True).stderr
    assert "1.07374" not in stderr and "2.30584" not in stderr, stderr


@pytest.mark.parametrize(
    "clauses, at, scaled",
    [
        pytest.param("SUM(1e-45 * x) <= 1e19", "SUM(1e-45 * x) <= 1e19", "1.07374e-36", id="bound-too-large"),
        pytest.param(
            "y BETWEEN 0 AND 5 AND SUM(1e10 * x + 1e-16 * y) >= 0",
            "SUM(1e10 * x + 1e-16 * y) >= 0",
            "1.07374e+19",
            id="spread",
        ),
    ],
)
def test_a_refusal_the_written_numbers_cause_quotes_them(decidb_cli_highs, clauses, at, scaled):
    """A row that cannot be placed as written is refused as itself, though it holds a scaled `x`, and its message
    holds none of the scaled numbers.

    - bound-too-large: 1e-45 cannot be scaled up past a limit of 1e19; scaled, it read 1.07374e-36.
    - spread: 1e-16 and 1e10 span more than the window; scaled, 1e10 read 1.07374e+19.
    """
    cli = decidb_cli_highs.under(Mode(direct=DirectSolve.OFF))
    sql = f"""
        SELECT id, x FROM (VALUES (1),(2)) t(id)
        DECIDE x(REAL), y(REAL)
        SUCH THAT x >= 1e29 AND {clauses}
        MINIMIZE SUM(x)
    """
    cli.assert_error_at(
        sql,
        kind="Not implemented Error",
        at=at,
        word="the constraint holds numbers too far apart in size",
        expect_number_range=True,
    )
    stderr = cli.execute_raw(sql, expect_number_range=True).stderr
    assert scaled not in stderr and "decision limit" not in stderr, stderr
