"""A NULL data value is skipped where DECIDE reads it (B1, deck pp. 50 and 56).

A reducer skips a row whose summand is NULL, as SQL's aggregates do, and AVG divides by the rows it kept. A NULL that
reaches a constraint unreduced (a bound, a coefficient outside a reducer, a factor on an aggregate) skips that
instance, and a NULL factor on an objective term drops the term. Each test reaches one place the solver path reads a
value: a coefficient on an aggregate, a product of two decisions, a square, a factor on a squared sum, a factor on a
term of the objective (linear and bilinear), AVG, and a factor on a composed MIN/MAX. The rule-specific readings are in
the direct-solve rule files; the scope readings in `testkit/oracle/language.py`.

Every test builds the model the rule defines in Python, solves it with the oracle, and checks DeciDB's answer is
feasible for it and reaches its optimum.

Cites: guide §3, guide §7.2, D67.
"""

import os
import subprocess

import pytest

from testkit.harness.config import Mode
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle
from testkit.oracle.model import ObjSense, VarType
from testkit.oracle.tolerance import ORACLE_INTEGRALITY, SOLVER

# id, c (NULL on row 2), p
ROWS = ((1, 2.0, 5.0), (2, None, 4.0), (3, 1.0, 3.0))
SOURCE = "FROM (VALUES (1, 2.0, 5.0), (2, NULL::DOUBLE, 4.0), (3, 1.0, 3.0)) t(id, c, p)"
KEPT = [(i, c, p) for i, c, p in ROWS if c is not None]
TOLERANCE = SOLVER


def _answer(cli, select, decide, warnings=()):
    """Each row's decisions by id, and the printed rows and columns the judge reads."""
    rows, columns = cli.execute(f"SELECT id, {select} FROM ({SOURCE} {decide}) q ORDER BY id", expect_warnings=warnings)
    assert [row[0] for row in rows] == [row[0] for row in ROWS]
    return {row[0]: dict(zip(columns[1:], row[1:])) for row in rows}, (rows, columns)


def _optimum(oracle_solver, name, variables, build):
    """The oracle's result for the model ``build`` writes over ``variables``."""
    oracle_solver.create_model(name)
    for var, kind, lower, upper in variables:
        oracle_solver.add_variable(var, kind, lower, upper)
    build(oracle_solver)
    return oracle_solver.solve()


def _by_id(*decisions):
    """Each decision ``d`` of the row with id ``i`` is the oracle's ``d_i``."""
    return by_template({d: f"{d}_{{id}}" for d in decisions})


def test_a_null_factor_on_an_aggregate_skips_that_rows_instance(decidb_cli, oracle_solver):
    """`c * SUM(x) <= 4` is one constraint per row; row 2's is NULL and skipped."""
    answer, printed = _answer(decidb_cli, "x", "DECIDE x(INT) SUCH THAT x <= 3 AND c * SUM(x) <= 4 MAXIMIZE SUM(p*x)")
    xs = {i: f"x_{i}" for i, _, _ in ROWS}

    def build(oracle):
        for _, c, _ in KEPT:
            oracle.add_constraint({x: c for x in xs.values()}, "<=", 4.0)
        oracle.set_objective({xs[i]: p for i, _, p in ROWS}, ObjSense.MAXIMIZE)

    result = _optimum(
        oracle_solver, "null_factor_on_aggregate", [(x, VarType.INTEGER, 0, 3) for x in xs.values()], build
    )
    total = sum(answer[i]["x"] for i in xs)
    assert all(c * total <= 4.0 + TOLERANCE for _, c, _ in KEPT)
    assert sum(p * answer[i]["x"] for i, _, p in ROWS) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x"))


def test_a_null_coefficient_of_a_product_of_decisions_skips_its_instance(decidb_cli, oracle_solver):
    """`c * x * y <= 0.5` on row 2 is NULL and skipped, so row 2 takes both."""
    answer, printed = _answer(
        decidb_cli, "x, y", "DECIDE x(BOOL), y(BOOL) SUCH THAT c * x * y <= 0.5 MAXIMIZE SUM(p*x + p*y)"
    )
    variables = [(f"{d}_{i}", VarType.BINARY, 0, 1) for i, _, _ in ROWS for d in "xy"]

    def build(oracle):
        for i, c, _ in KEPT:
            oracle.add_quadratic_constraint({}, {(f"x_{i}", f"y_{i}"): c}, "<=", 0.5)
        oracle.set_objective({f"{d}_{i}": p for i, _, p in ROWS for d in "xy"}, ObjSense.MAXIMIZE)

    result = _optimum(oracle_solver, "null_bilinear_coefficient", variables, build)
    assert all(c * answer[i]["x"] * answer[i]["y"] <= 0.5 for i, c, _ in KEPT)
    assert sum(p * (answer[i]["x"] + answer[i]["y"]) for i, _, p in ROWS) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x", "y"))


def test_a_null_coefficient_in_a_square_skips_its_instance(decidb_cli_gurobi, oracle_solver):
    """`POWER(c*x, 2) <= 4` on row 2 is NULL and skipped, so row 2 takes its cap. A quadratic row needs Gurobi."""
    answer, printed = _answer(
        decidb_cli_gurobi, "x", "DECIDE x(REAL) SUCH THAT x <= 5 AND POWER(c*x, 2) <= 4 MAXIMIZE SUM(p*x)"
    )

    def build(oracle):
        for i, c, _ in KEPT:
            oracle.add_quadratic_constraint({}, {(f"x_{i}", f"x_{i}"): c * c}, "<=", 4.0)
        oracle.set_objective({f"x_{i}": p for i, _, p in ROWS}, ObjSense.MAXIMIZE)

    result = _optimum(
        oracle_solver, "null_square_coefficient", [(f"x_{i}", VarType.CONTINUOUS, 0, 5) for i, _, _ in ROWS], build
    )
    assert all((c * answer[i]["x"]) ** 2 <= 4.0 + TOLERANCE for i, c, _ in KEPT)
    assert sum(p * answer[i]["x"] for i, _, p in ROWS) == pytest.approx(result.objective_value, rel=ORACLE_INTEGRALITY)
    judge_against_oracle(*printed, result, _by_id("x"))


def test_a_null_factor_on_a_squared_sum_skips_the_clause(decidb_cli_gurobi, oracle_solver):
    """The clause's one instance is NULL, so only the boxes hold, and the clause constrains
    nothing, which stderr says. A quadratic row needs Gurobi."""
    answer, printed = _answer(
        decidb_cli_gurobi,
        "x",
        "DECIDE x(REAL) SUCH THAT x <= 5 AND (SELECT NULL::DOUBLE) * SUM(POWER(x, 2)) <= 4 MAXIMIZE SUM(p*x)",
        ["'(SELECT NULL::DOUBLE) * SUM(POWER(x, 2)) <= 4' constrains nothing"],
    )

    def build(oracle):
        oracle.set_objective({f"x_{i}": p for i, _, p in ROWS}, ObjSense.MAXIMIZE)

    result = _optimum(
        oracle_solver, "null_squared_sum_factor", [(f"x_{i}", VarType.CONTINUOUS, 0, 5) for i, _, _ in ROWS], build
    )
    assert sum(p * answer[i]["x"] for i, _, p in ROWS) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x"))


@pytest.mark.smoke
def test_avg_divides_by_the_rows_it_keeps(decidb_cli, oracle_solver):
    """Row 2's `c*x` is NULL, so AVG reads rows 1 and 3 and divides by 2."""
    answer, printed = _answer(decidb_cli, "x", "DECIDE x(REAL) SUCH THAT x <= 5 AND AVG(c*x) <= 1.5 MAXIMIZE SUM(p*x)")

    def build(oracle):
        oracle.add_constraint({f"x_{i}": c / len(KEPT) for i, c, _ in KEPT}, "<=", 1.5)
        oracle.set_objective({f"x_{i}": p for i, _, p in ROWS}, ObjSense.MAXIMIZE)

    result = _optimum(
        oracle_solver, "null_avg_denominator", [(f"x_{i}", VarType.CONTINUOUS, 0, 5) for i, _, _ in ROWS], build
    )
    assert sum(c * answer[i]["x"] for i, c, _ in KEPT) / len(KEPT) <= 1.5 + TOLERANCE
    assert sum(p * answer[i]["x"] for i, _, p in ROWS) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x"))


# The two shapes of objective term a NULL factor can sit on: linear and bilinear.
@pytest.mark.parametrize(
    "term",
    [
        pytest.param("(SELECT NULL::DOUBLE) * SUM(p*x)", id="linear"),
        pytest.param("(SELECT NULL::DOUBLE) * SUM(p*x*y)", id="bilinear"),
    ],
)
def test_a_null_factor_on_an_objective_term_drops_the_term(decidb_cli, oracle_solver, term):
    """The NULL term is dropped, and the other term is what the query maximizes."""
    answer, printed = _answer(
        decidb_cli,
        "x, y",
        f"DECIDE x(BOOL), y(BOOL) SUCH THAT SUM(x) <= 1 AND SUM(y) <= 1 MAXIMIZE {term} + SUM(p*x)",
    )
    variables = [(f"{d}_{i}", VarType.BINARY, 0, 1) for i, _, _ in ROWS for d in "xy"]

    def build(oracle):
        for d in "xy":
            oracle.add_constraint({f"{d}_{i}": 1.0 for i, _, _ in ROWS}, "<=", 1.0)
        oracle.set_objective({f"x_{i}": p for i, _, p in ROWS}, ObjSense.MAXIMIZE)

    result = _optimum(oracle_solver, f"null_objective_factor", variables, build)
    assert sum(answer[i]["x"] for i, _, _ in ROWS) <= 1 and sum(answer[i]["y"] for i, _, _ in ROWS) <= 1
    assert sum(p * answer[i]["x"] for i, _, p in ROWS) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x", "y"))


def test_a_null_factor_on_a_composed_extremum_skips_the_clause(decidb_cli, oracle_solver):
    """`NULL * MAX(x) + MIN(x) <= 3` is NULL, so only the boxes hold, and the clause constrains
    nothing, which stderr says."""
    answer, printed = _answer(
        decidb_cli,
        "x",
        "DECIDE x(INT) SUCH THAT x <= 5 AND (SELECT NULL::DOUBLE) * MAX(x) + MIN(x) <= 3 MAXIMIZE SUM(p*x)",
        ["'(SELECT NULL::DOUBLE) * MAX(x) + MIN(x) <= 3' constrains nothing"],
    )

    def build(oracle):
        oracle.set_objective({f"x_{i}": p for i, _, p in ROWS}, ObjSense.MAXIMIZE)

    result = _optimum(
        oracle_solver, "null_composed_factor", [(f"x_{i}", VarType.INTEGER, 0, 5) for i, _, _ in ROWS], build
    )
    assert sum(p * answer[i]["x"] for i, _, p in ROWS) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x"))


def test_a_null_factor_on_a_composed_objective_term_drops_the_term(decidb_cli, oracle_solver):
    """`MINIMIZE NULL * MAX(x) - SUM(x)` minimizes `-SUM(x)` alone."""
    answer, printed = _answer(
        decidb_cli, "x", "DECIDE x(INT) SUCH THAT x <= 5 MINIMIZE (SELECT NULL::DOUBLE) * MAX(x) - SUM(x)"
    )

    def build(oracle):
        oracle.set_objective({f"x_{i}": -1.0 for i, _, _ in ROWS}, ObjSense.MINIMIZE)

    result = _optimum(
        oracle_solver, "null_composed_objective", [(f"x_{i}", VarType.INTEGER, 0, 5) for i, _, _ in ROWS], build
    )
    assert -sum(answer[i]["x"] for i, _, _ in ROWS) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x"))


def test_a_null_factor_on_an_unreduced_objective_term_drops_only_that_term(decidb_cli, oracle_solver):
    """`NULL*u + 2*u` keeps `2*u`: the NULL term is dropped before like terms merge."""
    rows, cols = decidb_cli.execute(
        f"SELECT id, u FROM ({SOURCE} DECIDE per (): u(INT) SUCH THAT u <= 3 "
        "MAXIMIZE (SELECT NULL::DOUBLE)*u + 2*u) q ORDER BY id"
    )

    def build(oracle):
        oracle.set_objective({"u": 2.0}, ObjSense.MAXIMIZE)

    result = _optimum(oracle_solver, "null_unreduced_objective", [("u", VarType.INTEGER, 0, 3)], build)
    assert len({row[1] for row in rows}) == 1
    assert 2.0 * rows[0][1] == pytest.approx(result.objective_value)
    judge_against_oracle(rows, cols, result, by_template({"u": "u"}))


def test_a_null_bound_in_a_later_window_skips_only_its_own_row(decidb_cli, oracle_solver):
    """Row 2,500's NULL bound is read in the second window of 2,048 entries, which marks the entry at its place in the
    node, not in the window: row 2,500 has no bound of its own and takes 9, and row 452 (2,500 less 2,048) keeps its 5.
    The weights `id + 1` tell the two rows apart, which a swapped mark would leave at the same sum."""
    rows = 3000
    printed = decidb_cli.execute(
        f"""SET decide_direct_solve='off';
        SELECT id, x FROM (SELECT i AS id, CASE WHEN i = 2500 THEN NULL ELSE 5.0 END AS c FROM range({rows}) r(i)) t
        DECIDE x(INT) SUCH THAT x <= 9 AND x <= t.c MAXIMIZE SUM((t.id + 1) * x)"""
    )
    answer = {row[0]: row[1] for row in printed[0]}
    assert len(answer) == rows

    def build(oracle):
        for i in range(rows):
            if i != 2500:
                oracle.add_constraint({f"x_{i}": 1.0}, "<=", 5.0)
        oracle.set_objective({f"x_{i}": i + 1 for i in range(rows)}, ObjSense.MAXIMIZE)

    variables = [(f"x_{i}", VarType.INTEGER, 0, 9) for i in range(rows)]
    result = _optimum(oracle_solver, "null_bound_in_a_later_window", variables, build)
    assert all(answer[i] <= 5 for i in range(rows) if i != 2500)
    assert sum((i + 1) * answer[i] for i in range(rows)) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x"))


# The two sides of one decision: statistics prove `c` never NULL (the test is not read), or a NULL is there (it is).
@pytest.mark.parametrize("c_on_row_2, reads_the_test", [(4.0, False), (None, True)], ids=["never_null", "null"])
def test_a_null_test_the_statistics_decide_is_not_read(decidb_cli, oracle_solver, c_on_row_2, reads_the_test):
    """`SUM(c * x)` skips a row whose `c` is NULL. On a table whose statistics prove `c` never NULL, the test is decided
    before the query runs, and the term has no member test, so none is compiled or read; with a NULL on
    row 2 the member test reads `c IS NOT NULL` and skips that row. Either way the answer reaches the oracle's
    optimum."""
    rows = [(i, c_on_row_2 if i == 2 else c, p) for i, c, p in ROWS]
    values = ", ".join(f"({i}, {'NULL' if c is None else c}::DOUBLE, {p})" for i, c, p in rows)
    sql = f"""SET decide_direct_solve='off';
        CREATE TEMP TABLE w AS FROM (VALUES {values}) t(id, c, p);
        SELECT id, x FROM (FROM w DECIDE x(INT) SUCH THAT x <= 3 AND SUM(c * x) <= 4 MAXIMIZE SUM(p * x)) q
        ORDER BY id"""
    cli = decidb_cli.under(Mode(serializer=False))
    # In a process of its own: the dump names generated terms, which the wrapper's leak check refuses.
    dumped = subprocess.run(
        [cli.exe, "-c", "SET decide_debug = 'tree,bodies'; " + sql],
        env={**os.environ, **(cli.env or {})},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert dumped.returncode == 0 and "Error" not in dumped.stderr, dumped.stderr
    reads = [line for line in dumped.stderr.splitlines() if " TEST " in line]
    assert bool(reads) == reads_the_test, dumped.stderr
    assert all("written=(c IS NOT NULL)" in line for line in reads), dumped.stderr
    printed = cli.execute(sql)
    answer = {row[0]: row[1] for row in printed[0]}

    def build(oracle):
        oracle.add_constraint({f"x_{i}": c for i, c, _ in rows if c is not None}, "<=", 4.0)
        oracle.set_objective({f"x_{i}": p for i, _, p in rows}, ObjSense.MAXIMIZE)

    variables = [(f"x_{i}", VarType.INTEGER, 0, 3) for i, _, _ in rows]
    result = _optimum(oracle_solver, f"null_test_decided_{reads_the_test}", variables, build)
    assert sum(c * answer[i] for i, c, _ in rows if c is not None) <= 4.0 + TOLERANCE
    assert sum(p * answer[i] for i, _, p in rows) == pytest.approx(result.objective_value)
    judge_against_oracle(*printed, result, _by_id("x"))
