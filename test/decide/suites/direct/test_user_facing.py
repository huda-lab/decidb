"""What a SQL user sees of direct solve besides the answer: the default mode, error wording, memory use, and policy.

The answers themselves are checked in `suites/direct/rules/test_s1_uniform_matroid.py` and what every rule owes the user
in the conformance suite, `suites/direct/test_rule_conformance.py`.
"""

import itertools
import json
import re
import re
import math

import pytest

from testkit.harness.config import Mode
from testkit.judge.alignment import by_data, by_template
from testkit.judge.answer import judge_against_oracle
from testkit.judge.errors import INFEASIBLE, UNBOUNDED, assert_error_text
from testkit.harness.output import error_kind
from testkit.oracle.model import ObjSense, SolverStatus, VarType

from suites.direct.oracle_common import json_plan, outcome, path_warnings, without_gurobi
from testkit.harness.output import INTERNAL_NAME_RE
from testkit.oracle.tolerance import FLOAT, N1_OBJECTIVE, ORACLE_GAP, SOLVER

pytestmark = pytest.mark.usefixtures("unforced_solver")


def _source_query(scores, capacity, sense="MAXIMIZE"):
    values = ", ".join(f"({i}, CAST('{score}' AS DOUBLE))" for i, score in enumerate(scores))
    return f"""
        SELECT id, score, x FROM (
            FROM (VALUES {values}) t(id, score)
            DECIDE x(BOOL) SUCH THAT SUM(x) <= {capacity}
            {sense} SUM(score * x)
        ) q ORDER BY id
    """


def _run(cli, sql, mode="require", expect_warnings=()):
    return cli.execute(f"SET decide_direct_solve='{mode}'; {sql}", expect_warnings=expect_warnings)


def _raw(cli, sql, mode="require", expect_number_range=False):
    return cli.execute_raw(f"SET decide_direct_solve='{mode}'; {sql}", expect_number_range=expect_number_range)


class At(str):
    """A NaN or infinite value an error points at: the text of the query the caret stands inside (`assert_error_at`)."""


class TooLarge(At):
    """The clause or the objective a number the plan computes, past a DOUBLE, belongs to: the caret stands inside it."""


def _points_at(cli, sql, at, mode="require"):
    """`sql` fails under `mode` with an Invalid Input Error whose caret stands inside `at`, the value as written. With
    `at` None, a number DeciDB made, which has no place of its own, only the kind is checked."""
    if at is None:
        assert error_kind(_raw(cli, sql, mode=mode).stderr) == "Invalid Input Error"
        return
    word = "computes a number too large for a DOUBLE" if isinstance(at, TooLarge) else None
    cli.assert_error_at(f"SET decide_direct_solve='{mode}'; {sql}", kind="Invalid Input Error", at=str(at), word=word)


_VERDICTS = {"infeasible": INFEASIBLE, "unbounded": UNBOUNDED}


def _expect(cli, sql, expected, mode="require"):
    """The error of `sql` under `mode` is `expected`: a verdict (`infeasible`, `unbounded`), the place a NaN or infinite
    value stands, or DuckDB's own error as `(kind, word)`."""
    if isinstance(expected, At):
        _points_at(cli, sql, expected, mode)
    elif isinstance(expected, tuple):
        kind, word = expected
        cli.assert_error_at(f"SET decide_direct_solve='{mode}'; {sql}", kind=kind, word=word)
    else:
        stderr = _raw(cli, sql, mode=mode).stderr
        assert re.search(_VERDICTS[expected], stderr), stderr


def _has_decide_operator(plan):
    # The operator's box title. A plain substring test would also match the DECIDE: prefix of the error text that
    # a direct plan carries.
    return re.search(r"│\s+DECIDE(_DIAGNOSE)?\s+│", plan) is not None


def test_s1_direct_reads_bounds_exactly_near_an_integer(decidb_cli):
    # Decided 2026-10-05 (S1-09): direct solve reads a bound exactly and does not copy the solver's feasibility
    # tolerance, which differs between backends. This pins that choice so a change is deliberate. The solver would
    # select 2 rows here (it accepts 1.9999999 as 2); direct selects 1.
    sql = """
        SELECT id, x FROM (
            FROM (VALUES (1, 9.0), (2, 5.0), (3, 8.0)) t(id, score)
            DECIDE x(BOOL) SUCH THAT SUM(x) <= 1.9999999 MAXIMIZE SUM(score * x)
        ) q ORDER BY id
    """
    # The best selection whose count the bound holds read exactly, by enumeration.
    scores = (9.0, 5.0, 8.0)
    picks = [pick for k in range(4) for pick in itertools.combinations(range(3), k) if k <= 1.9999999]
    best = max(picks, key=lambda pick: sum(scores[i] for i in pick))
    assert [row[1] for row in _run(decidb_cli, sql)[0]] == [int(i in best) for i in range(3)]


def _top_oracle(oracle_solver, scores, limit):
    """The oracle of `SUM(x) <= limit` over one 0/1 `x_<i>` per score, maximizing the scores."""
    oracle_solver.create_model("direct_user_facing_top")
    for i in range(len(scores)):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i in range(len(scores))}, "<=", float(limit))
    oracle_solver.set_objective({f"x_{i}": float(score) for i, score in enumerate(scores)}, ObjSense.MAXIMIZE)
    oracle = oracle_solver.solve()
    assert oracle.status == SolverStatus.OPTIMAL, oracle.status
    return oracle


def test_direct_solve_is_on_by_default(decidb_cli, oracle_solver):
    # No SET anywhere in this test: it exercises what a user gets out of the box, so it opts out of the
    # suite-wide DECIDB_TEST_DIRECT_SOLVE override.
    decidb_cli = decidb_cli.with_env({"DECIDB_TEST_DIRECT_SOLVE": ""})
    default = decidb_cli.execute_raw("SELECT current_setting('decide_direct_solve')")
    assert "auto" in default.stdout, default.stderr

    s1 = _source_query((2.0, 9.0, -1.0), 1)
    plan = decidb_cli.execute_raw(f"EXPLAIN {s1}").stdout
    assert (
        "Direct solve rule" in plan
        and "S1_UNIFORM_MATROID" in plan
        and "WINDOW" in plan
        and not _has_decide_operator(plan)
    )
    rows, columns = decidb_cli.execute(s1)
    oracle = _top_oracle(oracle_solver, (2.0, 9.0, -1.0), 1)
    judge_against_oracle(rows, columns, oracle, by_data([(0, 2.0), (1, 9.0), (2, -1.0)], ["x"]))

    # A shape no rule applies to keeps the solver plan and prints nothing about direct solve.
    weighted = """
        SELECT id, x FROM (
            FROM (VALUES (1, 2.0, 3), (2, 9.0, 2)) t(id, score, weight)
            DECIDE x(BOOL) SUCH THAT SUM(weight * x) <= 3
            MAXIMIZE SUM(score * x)
        ) q
    """
    plan = decidb_cli.execute_raw(f"EXPLAIN {weighted}").stdout
    assert _has_decide_operator(plan) and "Direct solve" not in plan
    rows, columns = decidb_cli.execute(weighted)
    oracle_solver.create_model("direct_user_facing_weighted")
    for id_ in (1, 2):
        oracle_solver.add_variable(f"x_{id_}", VarType.BINARY)
    oracle_solver.add_constraint({"x_1": 3.0, "x_2": 2.0}, "<=", 3.0)
    oracle_solver.set_objective({"x_1": 2.0, "x_2": 9.0}, ObjSense.MAXIMIZE)
    judge_against_oracle(rows, columns, oracle_solver.solve(), by_template({"x": "x_{id}"}))

    # `off` still reaches the solver for a shape direct solve would take.
    off = _raw(decidb_cli, f"EXPLAIN {s1}", mode="off").stdout
    assert _has_decide_operator(off) and "Direct solve" not in off


@pytest.mark.parametrize("score", ["'NaN'::DOUBLE", "'Infinity'::DOUBLE"])
def test_invalid_score_error_matches_solver_wording(decidb_cli, score):
    # This message is a fixed string, so direct solve keeps the solver's. The solver also reports the row number; the
    # direct plan has no row to report.
    sql = f"""
        SELECT id, x FROM (
            FROM (VALUES (1, 2.0), (2, {score})) t(id, score)
            DECIDE x(BOOL) SUCH THAT SUM(x) <= 1 MAXIMIZE SUM(score * x)
        ) q
    """
    solver = _raw(decidb_cli, sql, mode="off").stderr
    direct = _raw(decidb_cli, sql, mode="require").stderr
    assert_error_text(
        direct, kind="Invalid Input Error", at="score * x", word="'score' is NaN or infinite on some rows"
    )
    assert solver == direct


@pytest.mark.parametrize(
    "name,bounds,objective",
    [
        ("x", "x >= 0 AND x <= 1e17", "MAXIMIZE SUM(x)"),
        ("x", "x >= -1e17 AND x <= 0", "MINIMIZE SUM(x)"),
        ("x", "x >= 0 AND x <= 9007199254740994", "MAXIMIZE SUM(x)"),
        (
            "quantity_ordered",
            "quantity_ordered >= 0 AND quantity_ordered <= 12345678901234567890",
            "MAXIMIZE SUM(quantity_ordered)",
        ),
        ("x", "x >= 0 AND x <= cap", "MAXIMIZE SUM(x)"),
    ],
)
def test_a1_whole_number_range_error_is_the_solvers_error_word_for_word(
    decidb_cli, decidb_cli_highs, name, bounds, objective
):
    # One template in `decide_numeric_policy.hpp` serves both paths: the variable's name, the answer printed as the solver
    # prints it, and the advice. The full text is compared across `require` and `off` on both backends, never against a
    # hand-written string. The last case reads the bound from a column, so the answer is formatted at run time per row.
    sql = f"""
        SELECT id, {name} FROM (
            FROM (VALUES (1, 10.0), (2, 1e17)) t(id, cap)
            DECIDE {name}(INT) SUCH THAT {bounds} {objective}
        ) q
    """
    direct = _raw(decidb_cli, sql, mode="require").stderr
    assert "past 2^53, the largest whole number DECIDE returns exactly" in direct, direct
    assert f"decision '{name}' takes the value " in direct, direct
    # The error points at the decision's declaration.
    _points_at(decidb_cli, sql, f"{name}(INT)")
    # Every bound is 1e6 or more, so the solver warns before it reaches the answer it cannot return; a direct plan
    # builds no model.
    assert _raw(decidb_cli, sql, mode="off", expect_number_range=True).stderr == direct
    assert _raw(decidb_cli_highs, sql, mode="off", expect_number_range=True).stderr == direct


# A plan prints an expression by its alias, so an internal name left on a value a direct plan computes reaches EXPLAIN.
# The cases are the values the pipeline rewrites before a rule reads them: a scalar subquery in a bound, a `when` and
# an objective coefficient, and a data reducer's bound.
_TAGGED_BOUNDS = {
    "s1_scalar_subquery": "x(BOOL) SUCH THAT SUM(x) <= 1 AND x <= (SELECT max(v) FROM range(2) r(v)) MAXIMIZE SUM(s * x)",
    "a1_scalar_subquery": "x(REAL) SUCH THAT x <= (SELECT max(v) FROM range(2) r(v)) MAXIMIZE SUM(s * x)",
    "a1_data_reducer": "x(REAL) SUCH THAT x <= SUM(c) / 4 MAXIMIZE SUM(s * x)",
    "a1_subquery_in_a_when": (
        "x(REAL) SUCH THAT x <= 5 AND when c > (SELECT max(v) FROM range(2) r(v)): x <= 1 MAXIMIZE SUM(s * x)"
    ),
    "a1_subquery_coefficient": "x(REAL) SUCH THAT x <= 1 MAXIMIZE SUM((SELECT max(v) FROM range(2) r(v)) * s * x)",
}


@pytest.mark.parametrize("shape", sorted(_TAGGED_BOUNDS))
def test_explain_of_a_direct_plan_shows_no_pipeline_tag(decidb_cli, shape):
    sql = "SELECT id, x FROM (VALUES (1, 2.0, 1.0), (2, 3.0, 2.0)) t(id, c, s) " f"DECIDE {_TAGGED_BOUNDS[shape]}"
    plan = _raw(decidb_cli, f"EXPLAIN {sql}").stdout
    assert "Direct solve" in plan, plan
    leaked = INTERNAL_NAME_RE.search(plan)
    assert leaked is None, (leaked.group(0), plan)


def _wide_decide(shape, width):
    columns = [f"c{i}" for i in range(width)]
    # DOUBLE throughout: a sum of DECIMAL literals can overflow, which direct solve does not take.
    row = ", ".join(["1.0::DOUBLE"] * (width + 1))
    source = f"FROM (VALUES (1, {row}), (2, {row})) t(id, score, {', '.join(columns)})"
    total = " + ".join(columns)
    if shape == "s1":
        return f"{source} DECIDE x(BOOL) SUCH THAT SUM(x) <= 1 MAXIMIZE SUM(({total}) * x)"
    return f"{source} DECIDE x(REAL) SUCH THAT x <= {total} MAXIMIZE SUM(score * x)"


@pytest.mark.parametrize("shape", ["s1", "a1"])
def test_wide_value_is_proved_by_direct_solve_and_answers_like_the_solver(decidb_cli, shape):
    decide = _wide_decide(shape, 8)
    sql = f"SELECT id, x FROM ({decide}) q ORDER BY id"
    plan = _raw(decidb_cli, f"EXPLAIN {sql}", mode="require").stdout
    assert "Direct solve rule" in plan and not _has_decide_operator(plan), plan
    direct, _ = _run(decidb_cli, sql, mode="require")
    solver, _ = _run(decidb_cli, sql, mode="off")
    assert direct == solver


@pytest.mark.parametrize("bad", ["'NaN'::DOUBLE", "'Infinity'::DOUBLE"])
def test_a1_invalid_coefficient_names_the_value_the_user_wrote(decidb_cli, bad):
    # A bad number is pointed at where the user wrote it, in both modes.
    def query(constraint_expression, objective_expression):
        return f"""
            SELECT id, x FROM (
                FROM (VALUES (1, 1.0, 1.0), (2, 2.0, {bad}), (3, 3.0, 1.0)) t(id, s, w)
                DECIDE x(REAL) SUCH THAT {constraint_expression} <= 5 MAXIMIZE SUM({objective_expression})
            ) q
        """

    for mode in ("require", "off"):
        _points_at(decidb_cli, query("w * x", "s * x"), "w * x", mode)
        _points_at(decidb_cli, query("x", "w * x"), "w * x", mode)
        # The value is named as the solver reads it once the sum's constant factor is applied.
        _points_at(decidb_cli, query("x", "2 * w * x"), "2 * w", mode)


def _a1_plan_text(cli, objective):
    # The plan with the box drawing and line breaks removed, so a message wrapped across lines reads as one string.
    sql = f"""
        EXPLAIN SELECT id, s FROM (VALUES (1, 1.0::DOUBLE, 2.0::DOUBLE), (2, NULL, 3.0), (3, 4.0, 5.0)) t(id, p, q)
        DECIDE s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM({objective})
    """
    plan = _raw(cli, sql).stdout
    assert "A1_SEPARABLE_BOX" in plan, plan
    return "".join(plan.replace("│", "").split())


def test_a1_a_number_made_of_finite_literals_has_no_invalid_value_check(decidb_cli):
    # A literal is finite on every row (a row the data skips reads 0), so the plan checks only the numbers a column
    # makes: `p / 100` and not the `1` that multiplies `s` (BUG-41, which named it as a value NaN on some rows).
    plan = _a1_plan_text(decidb_cli, "POWER(s - p / 100, 2)")
    assert "__internal_decide_invalid_value(0,'p/100'" in plan
    assert "__internal_decide_invalid_value(0,'1'" not in plan


@pytest.mark.parametrize(
    "objective,messages",
    [
        # A message left in the plan belongs to a number it computes (the sums and the answers), never to a literal. Each
        # query reaches one site that checks a number: the bound's coefficient, a square's linear and constant parts,
        # a constant term, and a decision's linear sum. A number made of literals is a constant once the plan is
        # canonicalized, which no check can fail, so these plans hold none.
        ("POWER(s - 3, 2) + 2", 0),
        ("3 * s", 0),
        # A column among the literals is still checked: the same query over `p` keeps the checks of its numbers.
        ("POWER(s - p, 2) + 2", 3),
    ],
)
def test_a1_a_finite_literal_adds_no_too_large_check(decidb_cli, objective, messages):
    # The JSON plan, where no renderer cuts an expression across the lines of a box.
    sql = f"""
        EXPLAIN (FORMAT JSON) SELECT id, s FROM (VALUES (1, 1.0::DOUBLE, 2.0::DOUBLE), (2, NULL, 3.0), (3, 4.0, 5.0))
        t(id, p, q) DECIDE s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM({objective})
    """
    out = _raw(decidb_cli, sql).stdout
    plan = json.dumps(json.loads(out[out.index("[") :]))
    assert "A1_SEPARABLE_BOX" in plan, plan
    assert _checked_numbers(plan) == messages, plan


def test_a1_a_plan_over_not_null_columns_has_no_check_the_statistics_prove_false(decidb_cli):
    # `x IS NULL` over a NOT NULL column is false by the table's statistics, which statistics propagation folds into
    # the CASE that holds it (propagate_case.cpp); before that fold the plan evaluated `CASE WHEN false ...` per row.
    sql = """
        CREATE OR REPLACE TEMP TABLE stock(id INTEGER NOT NULL, q DOUBLE NOT NULL);
        INSERT INTO stock VALUES (1, 2.0), (2, 3.0);
        EXPLAIN SELECT id, s FROM stock DECIDE s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM(POWER(s - 3, 2))
    """
    plan = _raw(decidb_cli, sql).stdout
    assert "A1_SEPARABLE_BOX" in plan, plan
    assert "WHEN(false)" not in "".join(plan.replace("│", "").split()), plan


@pytest.mark.parametrize(
    "bounds,kept,left_out",
    [
        # DirectRowBox clamps a row to the decision's static box only where an end is finite. The default floor of 0 and
        # no upper end: the floor clamps, the open upper end does not.
        ("s >= 0 AND s <= q", "greatest(0.0,#", ("least(1e1000,",)),
        # A finite static upper end keeps its clamp.
        ("s >= 0 AND s <= 7 AND s <= q", "least(7.0,#", ("least(1e1000,",)),
        # A written lower end of -1e30 is infinite: the default floor is gone and nothing clamps from below.
        ("s >= -1e30 AND s <= q", None, ("greatest(0.0,", "greatest(-1e1000,")),
        # No end at all (no clause, and an infinite static box): the box is open on both sides.
        ("s >= -1e30", None, ("greatest(0.0,", "greatest(-1e1000,", "least(1e1000,")),
    ],
)
def test_a1_a_box_clamps_only_to_a_finite_static_end(decidb_cli, bounds, kept, left_out):
    # The plan the rule builds is read before statistics propagation, which folds `greatest(0.0, -1e1000)` of a
    # clause that bounds nothing to the floor 0.0.
    sql = f"""
        SET disabled_optimizers='statistics_propagation';
        CREATE OR REPLACE TEMP TABLE stock(id INTEGER NOT NULL, q DOUBLE NOT NULL);
        INSERT INTO stock VALUES (1, 2.0), (2, 3.0);
        EXPLAIN SELECT id, s FROM stock DECIDE s(REAL) SUCH THAT {bounds} MINIMIZE SUM(POWER(s - 3, 2))
    """
    plan = _raw(decidb_cli, sql).stdout
    assert "A1_SEPARABLE_BOX" in plan, plan
    plan = "".join(plan.replace("│", "").split())
    # A flat objective takes the clamp of 0 into the box (DirectMinimizeOnInterval), which is not a clamp of the box.
    plan = plan.replace("least(greatest(0.0,", "")
    assert not any(text in plan for text in left_out), plan
    if kept:
        assert kept in plan, plan


def test_a1_a_nan_upper_end_raises_though_no_static_end_clamps_it(decidb_cli):
    # A NaN bound raises in the plan's checks before the box is read, so the open static upper end can drop out of the
    # box's LEAST: the text is the solver path's, and the message names the column.
    sql = """
        SELECT id, s FROM (VALUES (1, 2.0, 5.0), (2, 3.0, 'NaN'::DOUBLE)) v(id, t, cap)
        DECIDE s(REAL) SUCH THAT s >= 0 AND s <= cap MINIMIZE SUM(POWER(s - t, 2))
    """
    messages = []
    for mode in ("off", "require"):
        with pytest.raises(Exception) as error:
            _run(decidb_cli, sql, mode)
        messages.append(str(error.value))
    _points_at(decidb_cli, sql, "<= cap")
    assert messages[0] == messages[1]


def _checked_numbers(plan):
    """How many numbers a plan checks: each raises the error of a coefficient or constant that is not finite, or of a
    sum past a DOUBLE (roles 0, 3 and 2 of the invalid-value error)."""
    text = "".join(plan.replace("│", "").split())
    return len(re.findall(r"__internal_decide_invalid_value\((?:0|2|3),", text))


def _r1_too_large_checks(cli, decisions, constraint, objective):
    sql = f"""
        SELECT id FROM (VALUES (1, 1.0::DOUBLE, 2.0::DOUBLE), (2, NULL, 3.0), (3, 4.0, 5.0)) t(id, p, q)
        DECIDE {decisions} SUCH THAT {constraint} MAXIMIZE SUM({objective})
    """
    plan = json_plan(cli, sql)
    assert "R1_CONTINUOUS_KNAPSACK" in plan, plan
    return _checked_numbers(plan)


@pytest.mark.parametrize(
    "literal,column",
    [
        # Each pair differs at one number the plan checks: the clause's coefficient, the budget's weight, an objective
        # value, and an objective value under the guard that `p` puts on its sum (the `2`, on a row where p is NULL).
        (("x(REAL)", "x <= q AND SUM(x) <= 4", "q * x"), ("x(REAL)", "p * x <= q AND SUM(x) <= 4", "q * x")),
        (("x(REAL)", "x <= q AND SUM(x) <= 4", "q * x"), ("x(REAL)", "x <= q AND SUM(p * x) <= 4", "q * x")),
        (("x(REAL)", "x <= q AND SUM(x) <= 4", "2 * x"), ("x(REAL)", "x <= q AND SUM(x) <= 4", "q * x")),
        (
            ("x(REAL), y(REAL)", "x <= q AND y <= q AND SUM(x + y) <= 4", "2 * x + p * y"),
            ("x(REAL), y(REAL)", "x <= q AND y <= q AND SUM(x + y) <= 4", "q * x + p * y"),
        ),
    ],
)
def test_r1_a_finite_literal_adds_no_too_large_check(decidb_cli, literal, column):
    assert _r1_too_large_checks(decidb_cli, *literal) < _r1_too_large_checks(decidb_cli, *column)


def test_s1_a_finite_literal_score_adds_no_too_large_check(decidb_cli):
    # A reducer whose score is a literal (`2 * x`) cannot fail, so the plan has no message for it; `q * x` has one.
    def checks(objective):
        sql = f"""
            EXPLAIN SELECT id FROM (VALUES (1, 1.0::DOUBLE, 2.0::DOUBLE), (2, NULL, 3.0), (3, 4.0, 5.0)) t(id, p, q)
            DECIDE x(BOOL) SUCH THAT SUM(x) <= 1 MAXIMIZE SUM({objective})
        """
        plan = _raw(decidb_cli, sql).stdout
        assert "S1_UNIFORM_MATROID" in plan, plan
        return _checked_numbers(plan)

    assert checks("2 * x") < checks("q * x")


@pytest.mark.parametrize(
    "rule,decide",
    [
        # DirectFoldQuadratic adds the parts of a decision's `a` and `b` up from the first term, so a sum of columns has no
        # 0.0 to start from: a part with a square only, with a linear term only, with both, and a part that names another
        # decision (and adds nothing to this one).
        ("A1_SEPARABLE_BOX", "s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM(POWER(s - p, 2))"),
        ("A1_SEPARABLE_BOX", "s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM(p * s)"),
        ("A1_SEPARABLE_BOX", "s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM(POWER(s - p, 2) + p * s)"),
        (
            "A1_SEPARABLE_BOX",
            "s(REAL), t(REAL) SUCH THAT s BETWEEN 0 AND q AND t BETWEEN 0 AND q MINIMIZE SUM(POWER(s - p, 2)) + SUM(q * t)",
        ),
        ("N1_EUCLIDEAN_BALL", "s(REAL) SUCH THAT SUM(POWER(s, 2)) <= 4 MAXIMIZE SUM(p * s)"),
        ("N1_EUCLIDEAN_BALL", "s(REAL) SUCH THAT SUM(POWER(SQRT(q) * s, 2)) <= 4 MAXIMIZE SUM(p * s)"),
        ("A2_SINGLE_FACILITY_LOCATION", "per (): s(REAL) SUCH THAT s BETWEEN 0 AND 9 MINIMIZE SUM(POWER(s - p, 2))"),
    ],
)
def test_a_quadratic_sum_of_columns_has_no_zero_seed(decidb_cli, rule, decide):
    sql = f"""
        EXPLAIN SELECT id FROM (VALUES (1, 1.0::DOUBLE, 2.0::DOUBLE), (2, NULL, 3.0), (3, 4.0, 5.0)) t(id, p, q)
        DECIDE {decide}
    """
    plan = "".join(_raw(decidb_cli, sql).stdout.replace("│", "").split())
    assert rule in plan, plan
    assert '"+"(0.0,' not in plan, plan


@pytest.mark.parametrize(
    "column_type,objective,message",
    [
        # S1's score is the sum of its parts' terms. Values of exact types, whose bounds (with the parts' factors) sum
        # below the range of a DOUBLE, cannot fail, so the score projection holds no check of the score.
        ("INTEGER", "SUM(p * x)", False),
        ("INTEGER", "SUM(p * x) + SUM(q * x)", False),
        ("INTEGER", "SUM(p * x) / 2", False),
        # A factor that takes a term past the range brings the message back: of the first part, or of a later one.
        ("INTEGER", "1e300 * SUM(p * x)", True),
        ("INTEGER", "SUM(p * x) + 1e300 * SUM(q * x)", True),
        ("INTEGER", "1e300 * SUM(p * x) + SUM(q * x)", True),
        ("INTEGER", "SUM(p * x) / 1e-300", True),
        # FLOAT and DOUBLE hold infinities.
        ("DOUBLE", "SUM(p * x)", True),
        ("INTEGER", "SUM(p / 3 * x)", True),
    ],
)
def test_s1_a_score_that_cannot_fail_has_no_message_to_take_the_minimum_of(decidb_cli, column_type, objective, message):
    sql = f"""
        EXPLAIN SELECT id FROM (
            SELECT id, p::{column_type} AS p, q::{column_type} AS q
            FROM (VALUES (1, 1.0, 2.0), (2, NULL, 3.0), (3, 4.0, 5.0)) v(id, p, q)
        ) t DECIDE x(BOOL) SUCH THAT SUM(x) <= 1 MAXIMIZE {objective}
    """
    plan = "".join(_raw(decidb_cli, sql).stdout.replace("│", "").split())
    assert "S1_UNIFORM_MATROID" in plan, plan
    # The score's check is a number check (DirectCheckNumber), the one `isfinite` of these plans.
    assert ("isfinite(" in plan) == message, plan


@pytest.mark.parametrize(
    "column_type,checked",
    [
        # A per-row bound of an exact type is never NaN, so the plan does not look for it; FLOAT and DOUBLE can be.
        ("INTEGER", False),
        ("DECIMAL(15,2)", False),
        ("DOUBLE", True),
        ("FLOAT", True),
    ],
)
def test_a1_a_bound_of_an_exact_type_is_not_checked_for_nan(decidb_cli, column_type, checked):
    sql = f"""
        EXPLAIN SELECT id FROM (
            SELECT id, q::{column_type} AS q FROM (VALUES (1, 2.0), (2, 3.0), (3, 5.0)) v(id, q)
        ) t DECIDE s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM(POWER(s - 3, 2))
    """
    plan = "".join(_raw(decidb_cli, sql).stdout.replace("│", "").split())
    assert "A1_SEPARABLE_BOX" in plan, plan
    assert ("__internal_decide_invalid_value(1," in plan) == checked, plan


def _invalid_value_checks(cli, column_type, decide):
    # The number of invalid-value checks (a column NaN or infinite) in the plan of `decide` over a column `p` of the
    # given type, a column `q` bounding the rows and an `id`; the plan is the rule's, or the query fails.
    sql = f"""
        EXPLAIN SELECT id FROM (
            SELECT id, p::{column_type} AS p, q FROM (VALUES (1, 1.0, 2.0::DOUBLE), (2, NULL, 3.0), (3, 4.0, 5.0)) v(id, p, q)
        ) t {decide}
    """
    plan = _raw(cli, sql).stdout
    assert re.search(r"Direct solve rule:\s+\w+", plan.replace("│", "")), plan
    plan = "".join(plan.replace("│", "").split())
    # A coefficient (role 0) or a constant (role 3) that is not finite; a bound that is NaN (role 1) is another check.
    return plan.count("__internal_decide_invalid_value(0,") + plan.count("__internal_decide_invalid_value(3,")


@pytest.mark.parametrize(
    "column_type,value,checked",
    [
        # DirectMagnitudeBound: an exact type bounds the value by its largest magnitude, through the cast to DOUBLE the
        # binder puts on every coefficient, so no row can fail the check.
        ("INTEGER", "p", False),
        ("DECIMAL(15,2)", "p", False),
        ("HUGEINT", "p", False),
        ("DECIMAL(38,0)", "p", False),
        # FLOAT and DOUBLE hold infinities, and so does a cast of a non-number or the quotient of two numbers.
        ("DOUBLE", "p", True),
        ("FLOAT", "p", True),
        ("INTEGER", "p / 3", True),
        ("VARCHAR", "p::DOUBLE", True),
        # A cast to FLOAT keeps the bound while FLOAT holds it; the largest UHUGEINT rounds to an infinity there.
        ("INTEGER", "p::FLOAT", False),
        ("UHUGEINT", "p::FLOAT", True),
    ],
)
def test_a1_a_value_of_an_exact_type_has_no_invalid_value_check(decidb_cli, column_type, value, checked):
    decide = f"DECIDE s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM(POWER(s - {value}, 2))"
    assert (_invalid_value_checks(decidb_cli, column_type, decide) > 0) == checked


@pytest.mark.parametrize(
    "objective,checked",
    [
        # A per-row constant is read through the part's factor (DirectIsFiniteWhereKept): a factor that carries the
        # largest integer past a DOUBLE brings the check back, whether it multiplies or divides.
        ("2 * SUM(POWER(s, 2) + p)", False),
        ("SUM(POWER(s, 2) + p) / 2", False),
        ("1e300 * SUM(POWER(s, 2) + p)", True),
        ("SUM(POWER(s, 2) + p) / 1e-300", True),
    ],
)
def test_a1_a_part_factor_that_overflows_an_exact_value_keeps_the_check(decidb_cli, objective, checked):
    decide = f"DECIDE s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE {objective}"
    assert (_invalid_value_checks(decidb_cli, "HUGEINT", decide) > 0) == checked


@pytest.mark.parametrize(
    "name,decide",
    [
        ("r1_weight", "DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND q AND SUM(p * x) <= 4 MAXIMIZE SUM(q * x)"),
        ("r1_objective", "DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND q AND SUM(x) <= 4 MAXIMIZE SUM(p * x)"),
        ("s1_score", "DECIDE x(BOOL) SUCH THAT SUM(x) <= 1 MAXIMIZE SUM(p * x)"),
        # DirectRowBoundCheck: the coefficient of a row that fixes x.
        ("s1_fixing_coefficient", "DECIDE x(BOOL) SUCH THAT SUM(x) <= 1 AND p * x = q MAXIMIZE SUM(q * x)"),
    ],
)
def test_r1_and_s1_a_value_of_an_exact_type_has_fewer_invalid_value_checks_than_a_double(decidb_cli, name, decide):
    assert _invalid_value_checks(decidb_cli, "INTEGER", decide) < _invalid_value_checks(decidb_cli, "DOUBLE", decide)


@pytest.mark.parametrize("budget", [False, True])
def test_r1_a_non_finite_literal_under_a_guard_raises_what_the_solver_raises(decidb_cli, budget):
    # `'NaN'::DOUBLE` beside a column the data may leave NULL is a literal: it is named as a constant, not as a column's
    # value on some rows.
    body = "'NaN'::DOUBLE * x + p * y"
    sql = f"""
        SELECT id FROM (VALUES (1, 1.0::DOUBLE, 2.0::DOUBLE), (2, NULL, 3.0), (3, 4.0, 5.0)) t(id, p, q)
        DECIDE x(REAL), y(REAL) SUCH THAT x <= q AND y <= q AND SUM({body if budget else 'x + y'}) <= 4
        MAXIMIZE SUM({'x + y' if budget else body})
    """
    direct = _raw(decidb_cli, sql, mode="require").stderr
    _points_at(decidb_cli, sql, "'NaN'::DOUBLE")
    assert "on some rows" not in direct, direct
    assert direct == _raw(decidb_cli, sql, mode="off").stderr


@pytest.mark.parametrize(
    "coefficient,literal,direct_at",
    [
        ("s * 'NaN'::DOUBLE - p", "'NaN'::DOUBLE", "'NaN'::DOUBLE"),
        # The solver path reads each constant of a square's form on its own and names the literal; the direct plan reads
        # the form's constants as one number, which DeciDB made: it names the objective they were split from.
        ("s - p + 'NaN'::DOUBLE", "'NaN'::DOUBLE", "SUM(POWER(s - p + 'NaN'::DOUBLE, 2))"),
        # Both paths fold the factors into one constant DeciDB made. Past a DOUBLE, the direct plan names the objective
        # as too large; the solver path names the objective it was split from.
        ("s * 1e308 * 10 - p", "SUM(POWER(s * 1e308 * 10 - p, 2))", TooLarge("SUM(POWER(s * 1e308 * 10 - p, 2))")),
    ],
)
def test_a1_a_non_finite_literal_raises_what_the_solver_raises(decidb_cli, coefficient, literal, direct_at):
    # A literal that is not finite keeps its check, which names it as a constant as the solver path does.
    sql = f"""
        SELECT id, s FROM (VALUES (1, 1.0::DOUBLE, 2.0::DOUBLE), (2, NULL, 3.0), (3, 4.0, 5.0)) t(id, p, q)
        DECIDE s(REAL) SUCH THAT s BETWEEN 0 AND q MINIMIZE SUM(POWER({coefficient}, 2))
    """
    direct = _raw(decidb_cli, sql, mode="require").stderr
    _points_at(decidb_cli, sql, direct_at)
    _points_at(decidb_cli, sql, literal, mode="off")
    # Both paths name the one literal: they raise one message.
    if not isinstance(direct_at, TooLarge) and direct_at == literal:
        assert "on some rows" not in direct, direct
        assert direct == _raw(decidb_cli, sql, mode="off").stderr


@pytest.mark.parametrize("bad", ["'NaN'::DOUBLE", "'Infinity'::DOUBLE"])
def test_r1_invalid_number_names_the_value_the_user_wrote(decidb_cli, bad):
    # The weight of the budget and the value in the objective are named as written, on both paths, and the two messages
    # are the same.
    def query(weight, value):
        return f"""
            SELECT id, x FROM (
                FROM (VALUES (1, 1.0, 1.0), (2, 2.0, {bad}), (3, 3.0, 1.0)) t(id, a, b)
                DECIDE x(REAL) SUCH THAT x <= 5 AND SUM({weight} * x) <= 9 MAXIMIZE SUM({value} * x)
            ) q
        """

    for mode in ("require", "off"):
        _points_at(decidb_cli, query("b", "a"), "b * x", mode)
        _points_at(decidb_cli, query("a", "b"), "b * x", mode)
    direct = _raw(decidb_cli, query("b", "a"), mode="require").stderr
    assert _raw(decidb_cli, query("b", "a"), mode="off").stderr == direct


def test_r1_objective_factor_that_overflows_names_the_objective_like_the_solvers(decidb_cli):
    # Every value is finite: the factor DeciDB applies leaves the DOUBLE range. Both paths raise an Invalid Input Error;
    # the plan names the objective.
    sql = """
        SELECT id, x FROM (
            FROM (VALUES (1, 4.0, 2.0, 10.0), (2, 3.0, 3.0, 9.0)) t(id, cap, w, v)
            DECIDE x(REAL) SUCH THAT x <= cap AND SUM(w * x) <= 9 MAXIMIZE 1e308 * SUM(v * x)
        ) q
    """
    direct = _raw(decidb_cli, sql, mode="require").stderr
    solver = _raw(decidb_cli, sql, mode="off").stderr
    _points_at(decidb_cli, sql, "1e308 * SUM(v * x)")
    assert error_kind(solver) == error_kind(direct)


@pytest.mark.parametrize(
    "name,rows,decide",
    [
        ("infeasible_budget", "(1, 4.0, 2.0, 10.0), (2, 3.0, 3.0, 9.0)", "x >= 1 AND x <= cap AND SUM(w * x) <= 3"),
        ("infeasible_empty_box", "(1, 4.0, 2.0, 10.0), (2, 3.0, 3.0, 9.0)", "x >= 2 AND x <= 1 AND SUM(w * x) <= 30"),
        ("unbounded_negative_weight", "(1, 4.0, -2.0, 10.0), (2, 3.0, 3.0, 9.0)", "x >= 0 AND SUM(w * x) <= 30"),
        ("unbounded_zero_weight", "(1, 4.0, 0.0, 10.0), (2, 3.0, 3.0, 9.0)", "x >= 0 AND SUM(w * x) <= 30"),
    ],
)
def test_r1_infeasible_and_unbounded_errors_are_the_solvers_error_word_for_word(decidb_cli, name, rows, decide):
    # The two errors have no row position: one function builds each text for both paths. A budget that cannot be met
    # and a box that is empty are both infeasible; a row that gains without end is unbounded.
    sql = (
        f"SELECT id, x FROM (FROM (VALUES {rows}) t(id, cap, w, v) "
        f"DECIDE x(REAL) SUCH THAT {decide} MAXIMIZE SUM(v * x)) q"
    )
    direct = _raw(decidb_cli, sql, mode="require").stderr
    solver = _raw(decidb_cli, sql, mode="off").stderr
    assert bool(re.search(INFEASIBLE, direct)) == name.startswith("infeasible"), direct
    assert bool(re.search(UNBOUNDED, direct)) == name.startswith("unbounded"), direct
    assert direct == solver


def test_o1_monge_infeasible_error_is_the_solvers_error_word_for_word(decidb_cli):
    # Three left classes against two right classes: no assignment gives each class a pair. The error has no row
    # position, so one function builds its text for both paths.
    # The rule reads positions declared NOT NULL on a table, which a VALUES list does not declare.
    sql = """
        CREATE OR REPLACE TEMP TABLE o1_left(lid INTEGER, lpos DOUBLE NOT NULL);
        CREATE OR REPLACE TEMP TABLE o1_right(rid INTEGER, rpos DOUBLE NOT NULL);
        INSERT INTO o1_left VALUES (1, 1.0), (2, 4.0), (3, 10.0);
        INSERT INTO o1_right VALUES (7, 2.0), (8, 6.0);
        SELECT lid, rid, x FROM (
            FROM o1_left l CROSS JOIN o1_right r
            DECIDE x(BOOL) SUCH THAT per l: SUM(x) by (l) = 1 AND per r: SUM(x) by (r) = 1
            MINIMIZE SUM(POWER(l.lpos - r.rpos, 2) * x)
        ) q
    """
    direct = _raw(decidb_cli, sql, mode="require").stderr
    assert re.search(INFEASIBLE, direct), direct
    assert direct == _raw(decidb_cli, sql, mode="off").stderr


_O2_SQL = """
    CREATE OR REPLACE TEMP TABLE s(sid INTEGER, spos DOUBLE NOT NULL, supply DOUBLE NOT NULL);
    CREATE OR REPLACE TEMP TABLE d(did INTEGER, dpos DOUBLE NOT NULL, demand DOUBLE NOT NULL);
    INSERT INTO s VALUES (1, 1.0, {supply}), (2, 5.0, 2.0);
    INSERT INTO d VALUES (1, 2.0, 1.0), (2, 4.0, 4.0);
    SELECT sid, did, flow FROM (
        FROM s CROSS JOIN d
        DECIDE flow(REAL) SUCH THAT per s: SUM(flow) by (s) = s.supply AND per d: SUM(flow) by (d) = d.demand
        MINIMIZE SUM(ABS(s.spos - d.dpos) * flow)
    ) q
"""


@pytest.mark.parametrize(
    "supply, expected",
    [
        pytest.param("4.0", "infeasible", id="4.0-infeasible"),
        pytest.param("'NaN'::DOUBLE", At("s.supply"), id="'NaN'::DOUBLE-NaN"),
    ],
)
def test_o2_monge_errors_are_the_solvers_error_word_for_word(decidb_cli, supply, expected):
    # Totals of 6 against 5 are infeasible, with no row position, so one function builds the text for both paths. A NaN
    # supply raises the bound-side rewrite's own check, made on the pairs, with its caret under the bound.
    sql = _O2_SQL.format(supply=supply)
    direct = _raw(decidb_cli, sql, mode="require").stderr
    _expect(decidb_cli, sql, expected)
    assert direct == _raw(decidb_cli, sql, mode="off").stderr


def test_s3_infeasible_error_is_the_solvers_error_word_for_word(decidb_cli):
    # No prefix of the weights meets the budget, the empty one included. The error has no row position, so one function
    # builds its text for both paths.
    sql = """
        SELECT id, x FROM (
            FROM (VALUES (1, 2.0::DOUBLE), (2, 3.0::DOUBLE), (3, 4.0::DOUBLE)) t(id, w)
            DECIDE x(BOOL) SUCH THAT SUM(w * x) <= -1 MAXIMIZE SUM(x)
        ) q
    """
    direct = _raw(decidb_cli, sql, mode="require").stderr
    assert re.search(INFEASIBLE, direct) and "decide_direct_solve is 'require'" not in direct, direct
    assert direct == _raw(decidb_cli, sql, mode="off").stderr


_N1_ROWS = "(1, 3.0::DOUBLE, 1.0::DOUBLE, 9.0::DOUBLE, 'a'), (2, {s}::DOUBLE, {y}::DOUBLE, {l}::DOUBLE, {k})"
_N1_MAX = "SUM(POWER(x, 2)) <= l MAXIMIZE SUM(s * x)"


@pytest.mark.parametrize(
    "s,y,l,k,decide,message",
    [
        ("4.0", "2.0", "-1.0", "'a'", _N1_MAX, "infeasible"),
        ("4.0", "2.0", "9.0", "'a'", "SUM(POWER(x, 2)) <= -1", "infeasible"),
        ("4.0", "2.0", "9.0", "NULL", "SUM(POWER(x, 2)) by (k) <= l MAXIMIZE SUM(s * x)", "unbounded"),
        ("'NaN'", "2.0", "9.0", "'a'", _N1_MAX, At("s * x")),
        ("'Infinity'", "2.0", "9.0", "'a'", _N1_MAX, At("s * x")),
        ("4.0", "'NaN'", "9.0", "'a'", "SUM(POWER(x, 2)) <= 25 MINIMIZE SUM(POWER(x - y, 2))", At("- y")),
        ("4.0", "'NaN'", "9.0", "'a'", "SUM(POWER(x, 2)) <= 25 MAXIMIZE SUM(s * x + y)", At("+ y")),
        ("4.0", "2.0", "'NaN'", "'a'", _N1_MAX, At("<= l")),
        ("4.0", "2.0", "'NaN'", "'a'", "SUM(POWER(x, 2)) by (k) <= l MAXIMIZE SUM(s * x)", At("<= l")),
    ],
)
def test_n1_errors_are_the_solvers_word_for_word(decidb_cli, s, y, l, k, decide, message):
    rows = _N1_ROWS.format(s=s, y=y, l=l, k=k)
    sql = f"SELECT id, x FROM (FROM (VALUES {rows}) t(id, s, y, l, k) DECIDE x(REAL) SUCH THAT {decide}) q"
    _expect(decidb_cli, sql, message)
    assert _raw(decidb_cli, sql, mode="require").stderr == _raw(decidb_cli, sql, mode="off").stderr


_N1_WEIGHT_ROWS = "(1, 3.0::DOUBLE, 1.0::DOUBLE), (2, 4.0::DOUBLE, {w}::DOUBLE)"


@pytest.mark.parametrize(
    "w,limit,message",
    [
        # A weight inside the square is read on every row the clause keeps. A negative one under SQRT is DuckDB's own error,
        # a NaN or infinite one names the slope as written, and one whose square is past a DOUBLE names the clause.
        (
            "-4.0",
            "SUM(POWER(SQRT(w) * x, 2)) <= 25",
            ("Out of Range Error", "cannot take square root of a negative number"),
        ),
        ("'NaN'", "SUM(POWER(SQRT(w) * x, 2)) <= 25", At("SQRT(w)")),
        ("'Infinity'", "SUM(POWER(w * x, 2)) <= 25", At("w * x")),
        (
            "1e200",
            "SUM(POWER(w * x, 2)) <= 25",
            TooLarge("SUM(POWER(w * x, 2)) <= 25"),
        ),
        # A row of weight 0 or a NULL weight improves without end.
        ("0.0", "SUM(POWER(SQRT(w) * x, 2)) <= 25", "unbounded"),
        ("NULL", "SUM(POWER(w * x, 2)) <= 25", "unbounded"),
    ],
)
def test_n1_a_weight_errors_are_the_solvers_word_for_word(decidb_cli, w, limit, message):
    rows = _N1_WEIGHT_ROWS.format(w=w)
    sql = f"SELECT id, x FROM (FROM (VALUES {rows}) t(id, s, w) DECIDE x(REAL) SUCH THAT {limit} MAXIMIZE SUM(s * x)) q"
    _expect(decidb_cli, sql, message)
    assert _raw(decidb_cli, sql, mode="require").stderr == _raw(decidb_cli, sql, mode="off").stderr


@pytest.mark.parametrize(
    "v,decide,message",
    [
        (
            "'NaN'",
            "MINIMIZE SUM(POWER(c - v, 2))",
            At("- v"),
        ),
        (
            "'Infinity'",
            "MINIMIZE SUM(POWER(v - c, 2))",
            At("v -"),
        ),
        (
            "'NaN'",
            "MINIMIZE SUM(POWER(c - 2 * v, 2))",
            At("2 * v"),
        ),
        (
            "1e308",
            "MINIMIZE SUM(POWER(c - v, 2))",
            TooLarge("SUM(POWER(c - v, 2))"),
        ),
        (
            "0.0",
            "MINIMIZE 1e308 * SUM(POWER(c - v, 2))",
            TooLarge("1e308 * SUM(POWER(c - v, 2))"),
        ),
    ],
)
def test_a2_errors_are_the_solvers_word_for_word(decidb_cli, v, decide, message):
    # The full text is compared across `require` and `off`, never against a hand-written string alone: the value is
    # pointed at where the user wrote it, and a number computed past a DOUBLE names the objective as written. The
    # solver adds no row number to these.
    sql = (
        f"SELECT id, c FROM (FROM (VALUES (1, 2.0), (2, {v}::DOUBLE), (3, {v}::DOUBLE)) t(id, v) "
        f"DECIDE per (): c(REAL) SUCH THAT c BETWEEN 0 AND 10 {decide}) q"
    )
    _expect(decidb_cli, sql, message)
    assert _raw(decidb_cli, sql, mode="require").stderr == _raw(decidb_cli, sql, mode="off").stderr


@pytest.mark.parametrize(
    "rows,message",
    [
        # A NaN on a row with a class raises the query-wide form's text.
        (
            "(1, 'a', 2.0), (2, 'a', 'NaN'::DOUBLE), (3, 'b', 3.0)",
            At("- v"),
        ),
        # A row with a NULL key has no decision, so its value is not read: no error on either path.
        (
            "(1, 'a', 2.0), (2, NULL, 'NaN'::DOUBLE), (3, 'b', 3.0), (4, NULL, 1e308), (5, NULL, 'Infinity'::DOUBLE)",
            None,
        ),
    ],
)
def test_a2_keyed_errors_are_the_solvers_word_for_word(decidb_cli, rows, message):
    sql = (
        f"SELECT id, c FROM (FROM (VALUES {rows}) t(id, k, v) "
        "DECIDE per k: c(REAL) SUCH THAT c BETWEEN 0 AND 10 MINIMIZE SUM(POWER(c - v, 2))) q ORDER BY id"
    )
    direct = _raw(decidb_cli, sql, mode="require")
    solver = _raw(decidb_cli, sql, mode="off")
    if message is None:
        assert direct.returncode == 0 and solver.returncode == 0, (direct.stderr, solver.stderr)
        assert direct.stdout == solver.stdout
    else:
        _expect(decidb_cli, sql, message)
        assert direct.stderr == solver.stderr


@pytest.mark.parametrize(
    "declaration,rows",
    [
        ("per ()", "(1, 'a', 2.0, 5.0), (2, 'a', 3.0, 'NaN'::DOUBLE)"),
        ("per k", "(1, 'a', 2.0, 5.0), (2, 'b', 3.0, 'NaN'::DOUBLE)"),
        # The bound of a row with no class is still read: a NaN there raises.
        ("per k", "(1, 'a', 2.0, 5.0), (2, NULL, 3.0, 'NaN'::DOUBLE)"),
    ],
)
def test_a2_a_nan_data_bound_is_the_solvers_word_for_word(decidb_cli, declaration, rows):
    sql = (
        f"SELECT id, c FROM (FROM (VALUES {rows}) t(id, k, v, cap) "
        f"DECIDE {declaration}: c(REAL) SUCH THAT c <= cap MINIMIZE SUM(POWER(c - v, 2))) q"
    )
    direct = _raw(decidb_cli, sql, mode="require").stderr
    _points_at(decidb_cli, sql, "<= cap")
    # The row in no class has no instance, which the direct path says before it reads the bounds; the solver path refuses
    # the bound first.
    direct = decidb_cli.settle_warnings(direct, path_warnings("require", missing=int("NULL" in rows)))
    assert direct == _raw(decidb_cli, sql, mode="off").stderr


@pytest.mark.parametrize(
    "declaration,objective,rows,message",
    [
        # A NaN or infinite weight names the weight as the user wrote it, query-wide and keyed.
        (
            "per ()",
            "SUM(w * POWER(c - v, 2))",
            "(1, 'a', 2.0, 1.0), (2, 'a', 3.0, 'NaN'::DOUBLE)",
            At("w * POWER"),
        ),
        (
            "per k",
            "SUM(w * POWER(c - v, 2))",
            "(1, 'a', 2.0, 1.0), (2, 'b', 3.0, 'Infinity'::DOUBLE)",
            At("w * POWER"),
        ),
        (
            "per ()",
            "SUM((w + 1) * POWER(c - v, 2))",
            "(1, 'a', 2.0, 1.0), (2, 'a', 3.0, 'NaN'::DOUBLE)",
            At("w + 1"),
        ),
        # A row with no class is never read: no error on either path.
        ("per k", "SUM(w * POWER(c - v, 2))", "(1, 'a', 2.0, 1.0), (2, NULL, 3.0, 'NaN'::DOUBLE)", None),
        # A concave total whose best end is infinite improves without limit.
        (
            "per ()",
            "SUM(w * POWER(c - v, 2))",
            "(1, 'a', 2.0, -1.0), (2, 'a', 3.0, -2.0)",
            "unbounded",
        ),
    ],
)
def test_a2_a_data_weight_is_the_solvers_word_for_word(decidb_cli, declaration, objective, rows, message):
    sql = (
        f"SELECT id, c FROM (FROM (VALUES {rows}) t(id, k, v, w) "
        f"DECIDE {declaration}: c(REAL) SUCH THAT c >= 0 MINIMIZE {objective}) q ORDER BY id"
    )
    if message is None:
        sql = sql.replace("c >= 0", "c BETWEEN 0 AND 10")
    direct = _raw(decidb_cli, sql, mode="require")
    solver = _raw(decidb_cli, sql, mode="off")
    if message is None:
        assert direct.returncode == 0 and solver.returncode == 0, (direct.stderr, solver.stderr)
        assert direct.stdout == solver.stdout
    else:
        _expect(decidb_cli, sql, message)
        assert direct.stderr == solver.stderr


@pytest.mark.parametrize(
    "w,cap,t,objective,message",
    [
        # A NaN weight of a product, an infinite constant in one of its factors and a NaN end name the value as the
        # user wrote it; an end below the box empties it.
        ("'NaN'", "1.0", "0.0", "MAXIMIZE SUM(w*x*y - x)", At("w*x*y")),
        ("2.0", "1.0", "'Infinity'", "MINIMIZE SUM((x - t)*y)", At("t)*y")),
        ("2.0", "'NaN'", "0.0", "MAXIMIZE SUM(w*x*y - x)", At("<= cap")),
        ("2.0", "-1.0", "0.0", "MAXIMIZE SUM(w*x*y - x)", "infeasible"),
    ],
)
def test_a3_errors_are_the_solvers_word_for_word(decidb_cli, w, cap, t, objective, message):
    sql = (
        f"SELECT id, x, y FROM (FROM (VALUES (1, 1.0, 1.0, 0.0), (2, {w}::DOUBLE, {cap}::DOUBLE, {t}::DOUBLE)) "
        "v(id, w, cap, t) DECIDE x(REAL), y(REAL) SUCH THAT x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 2 AND x <= cap "
        f"{objective}) q"
    )
    _expect(decidb_cli, sql, message)
    assert _raw(decidb_cli, sql, mode="require").stderr == _raw(decidb_cli, sql, mode="off").stderr


def test_n1_a_number_past_a_double_names_the_objective_as_the_other_rules_do(decidb_cli):
    # The solver has no such number: it computes no sum of squares. The text is the one every rule raises for a number
    # computed past a DOUBLE, pointing at the objective.
    sql = """
        SELECT id, x FROM (FROM (VALUES (1, 3e200::DOUBLE), (2, 4e200::DOUBLE)) t(id, s)
        DECIDE x(REAL) SUCH THAT SUM(POWER(x, 2)) <= 25 MAXIMIZE SUM(s * x)) q
    """
    _points_at(decidb_cli, sql, TooLarge("SUM(s * x)"))


def test_s1_a_score_past_a_double_from_parts_that_each_fit_names_the_objective(decidb_cli):
    # Each reducer's score is a literal inside the range of a DOUBLE, so no part has a message of its own; the three
    # together pass the range, and the plan names the objective.
    objective = "SUM(6e307 * x) + SUM(6.1e307 * x) + SUM(6.2e307 * x)"
    sql = f"SELECT id, x FROM (VALUES (1), (2), (3)) t(id) DECIDE x(BOOL) SUCH THAT SUM(x) <= 1 MAXIMIZE {objective}"
    direct = _raw(decidb_cli, sql, mode="require").stderr
    _points_at(decidb_cli, sql, TooLarge(objective))
    assert error_kind(direct) == error_kind(_raw(decidb_cli, sql, mode="off").stderr)


def _s1_source_bound_error(decidb_cli, cap_type, cap):
    sql = f"""
        SELECT x FROM (
            FROM (VALUES (1,{cap}::{cap_type},9.0)) t(id,cap,score)
            DECIDE x(BOOL) SUCH THAT SUM(x)<=cap MAXIMIZE SUM(score*x)
        ) q
    """
    _points_at(decidb_cli, sql, "<=cap")
    return _raw(decidb_cli, sql, mode="require").stderr, _raw(decidb_cli, sql, mode="off").stderr


def test_s1_source_bound_error_for_a_column_is_the_solvers(decidb_cli):
    """A bound that is one column raises the solver's NaN error."""
    direct, solver = _s1_source_bound_error(decidb_cli, "DOUBLE", "'NaN'")
    assert solver == direct


@pytest.mark.parametrize("cap_type", ["INTEGER", "DOUBLE"])
def test_s1_null_source_bound_is_no_bound_on_both_paths(decidb_cli, cap_type):
    """A NULL bound skips its instance (B1), which both paths say: S1 applies and answers like
    the solver, which alone warns that the clause constrains nothing."""
    sql = f"""
        SELECT x FROM (
            FROM (VALUES (1,NULL::{cap_type},9.0)) t(id,cap,score)
            DECIDE x(BOOL) SUCH THAT SUM(x)<=cap MAXIMIZE SUM(score*x)
        ) q
    """
    nothing = ["'SUM(x)<=cap' constrains nothing"]
    solver, direct = (_run(decidb_cli, sql, mode, path_warnings(mode, nothing, 1)) for mode in ("off", "require"))
    assert direct == solver


@pytest.mark.parametrize("bound", ["TRY_CAST(c AS INTEGER)", "b"], ids=["computed", "column"])
def test_s1_null_per_row_bound_is_no_bound_on_both_paths(decidb_cli, bound):
    """A per-row bound that is NULL skips its instance (B1), which both paths say: S1 applies
    and answers like the solver, which alone warns that the clause constrains nothing."""
    sql = f"""
        SELECT id, x FROM (
            FROM (VALUES (0, 'bad', NULL::BOOLEAN, 5.0)) t(id, c, b, p)
            DECIDE x(BOOL) SUCH THAT x <= {bound} AND SUM(x) <= 1 MAXIMIZE SUM(p*x)
        ) q
    """
    nothing = [f"'x <= {bound}' constrains nothing"]
    solver, direct = (_run(decidb_cli, sql, mode, path_warnings(mode, nothing, 1)) for mode in ("off", "require"))
    assert direct == solver


def test_r1_budget_limit_error_is_the_solvers(decidb_cli):
    """A budget limit raises the solver's NaN error. A NULL one skips its instance (the R1 data-budget cases)."""

    def error(lim_type, lim):
        sql = f"""
            SELECT x FROM (
                FROM (VALUES (1,2.0,9.0,{lim}::{lim_type}),(2,3.0,5.0,{lim}::{lim_type})) t(id,w,score,lim)
                DECIDE x(REAL) SUCH THAT x<=5 AND SUM(w*x)<=lim MAXIMIZE SUM(score*x)
            ) q
        """
        _points_at(decidb_cli, sql, "<=lim")
        return _raw(decidb_cli, sql, mode="require").stderr, _raw(decidb_cli, sql, mode="off").stderr

    for lim_type in ("FLOAT", "DOUBLE"):
        direct, solver = error(lim_type, "'NaN'")
        assert solver == direct


def test_unused_wide_output_is_pruned_without_losing_rank_or_bindings(decidb_cli, oracle_solver):
    setup = """
        CREATE TEMP TABLE pruning_source AS
        SELECT i, (i % 101)::DOUBLE AS score, repeat('p', 200) AS payload
        FROM range(5000) t(i);
    """
    decide = """
        FROM pruning_source DECIDE x(BOOL)
        SUCH THAT SUM(x)<=500 MAXIMIZE SUM(score*x)
    """
    aggregate = f"SELECT COUNT(*), SUM(x), SUM(score*x) FROM ({decide}) q"
    plan = _raw(decidb_cli, setup + f"EXPLAIN {aggregate}").stdout
    scan = plan.rsplit("SEQ_SCAN", 1)[-1]
    assert "Direct solve rule" in plan and "WINDOW" in plan
    assert "score" in scan and "payload" not in scan

    aliased = """
        SELECT COUNT(*), SUM(x) FROM (
            FROM (SELECT i, score AS profit, payload FROM pruning_source WHERE i>=0) s
            DECIDE x(BOOL) SUCH THAT SUM(x)<=500 MAXIMIZE SUM(profit*x)
        ) q
    """
    alias_plan = _raw(decidb_cli, setup + f"EXPLAIN {aliased}").stdout
    assert "payload" not in alias_plan.rsplit("SEQ_SCAN", 1)[-1]

    rows, _ = _run(decidb_cli.under(Mode(serializer=True)), setup + aggregate)
    oracle = _top_oracle(oracle_solver, [i % 101 for i in range(5000)], 500)
    selected = round(sum(oracle.variable_values.values()))
    assert rows[0][:2] == (5000, selected)
    assert math.isclose(rows[0][2], oracle.objective_value, rel_tol=0, abs_tol=SOLVER), (rows, oracle.objective_value)

    full, _ = _run(decidb_cli, setup + f"SELECT i, score, payload, x FROM ({decide}) q WHERE i=0")
    assert full == [(0, 0.0, "p" * 200, round(oracle.variable_values["x_0"]))]

    invalid = setup.replace("(i % 101)::DOUBLE AS score", "CASE WHEN i=4999 THEN 'NaN'::DOUBLE ELSE 1.0 END AS score")
    count_only = f"SELECT COUNT(*) FROM ({decide.replace('<=500', '<=0')}) q"
    _points_at(decidb_cli, invalid + count_only, "score*x")

    throwing_source = """
        SELECT i, i::DOUBLE AS score,
               CASE WHEN i=4999 THEN error('payload boom') ELSE 'ok' END AS payload
        FROM range(5000) t(i)
    """
    throwing = f"""
        SELECT COUNT(*) FROM (
            FROM ({throwing_source}) s DECIDE x(BOOL)
            SUCH THAT SUM(x)<=1 MAXIMIZE SUM(score*x)
        ) q
    """
    for mode in ("require", "off"):
        assert_error_text(_raw(decidb_cli, throwing, mode=mode).stderr, kind="Invalid Input Error", word="payload boom")


def test_a1_unused_wide_columns_stay_out_of_the_barrier_and_computed_errors_stay_in(decidb_cli, oracle_solver):
    setup = """
        CREATE TEMP TABLE a1_pruning_source AS
        SELECT i, (i % 11)::DOUBLE AS score, 20.0 AS cap, repeat('p', 200) AS payload
        FROM range(5000) t(i);
    """
    decide = """
        FROM a1_pruning_source DECIDE x(REAL)
        SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - score, 2))
    """
    aggregate = f"SELECT COUNT(*), SUM(x), SUM(POWER(x - score, 2)) FROM ({decide}) q"
    plan = _raw(decidb_cli, setup + f"EXPLAIN {aggregate}").stdout
    scan = plan.rsplit("SEQ_SCAN", 1)[-1]
    # Nothing holds a row, so no column is held: the verdict gates a read that streams.
    assert "A1_SEPARABLE_BOX" in plan and "direct_verdict" in plan and "WINDOW" not in plan
    assert "score" in scan and "payload" not in scan

    # The oracle's objective carries the constant sum of score^2, so its optimum is the total the query prints.
    scores = [float(i % 11) for i in range(5000)]
    oracle_solver.create_model("direct_user_facing_a1_pruning")
    for i in range(len(scores)):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, 0.0, 20.0)
    oracle_solver.set_quadratic_objective(
        {f"x_{i}": -2.0 * score for i, score in enumerate(scores)},
        {(f"x_{i}", f"x_{i}"): 1.0 for i in range(len(scores))},
        ObjSense.MINIMIZE,
        constant=sum(score * score for score in scores),
    )
    oracle = oracle_solver.solve()
    assert oracle.status == SolverStatus.OPTIMAL, oracle.status

    def close(value, expected):
        return math.isclose(value, expected, rel_tol=0, abs_tol=ORACLE_GAP * max(1.0, abs(expected)))

    rows, _ = _run(decidb_cli.under(Mode(serializer=True)), setup + aggregate)
    assert len(rows) == 1 and rows[0][0] == 5000, rows
    assert close(rows[0][1], sum(oracle.variable_values.values())), rows
    assert close(rows[0][2], oracle.objective_value), rows

    full, _ = _run(decidb_cli, setup + f"SELECT i, payload, x FROM ({decide}) q WHERE i=3")
    assert [row[:2] for row in full] == [(3, "p" * 200)], full
    assert close(full[0][2], oracle.variable_values["x_3"]), full

    # A computed column that can raise is not pruned: the solver evaluates it on every row.
    throwing_source = """
        SELECT i, i::DOUBLE AS score, 20.0 AS cap,
               CASE WHEN i=4999 THEN error('payload boom') ELSE 'ok' END AS payload
        FROM range(5000) t(i)
    """
    throwing = f"""
        SELECT COUNT(*) FROM (
            FROM ({throwing_source}) s DECIDE x(REAL)
            SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - score, 2))
        ) q
    """
    for mode in ("require", "off"):
        assert_error_text(_raw(decidb_cli, throwing, mode=mode).stderr, kind="Invalid Input Error", word="payload boom")


def test_inner_join_passthrough_prunes_stored_payload_but_keeps_computed_errors(decidb_cli, oracle_solver):
    setup = """
        CREATE TEMP TABLE join_source AS
        SELECT i, (i % 101)::DOUBLE AS score, repeat('p', 200) AS payload
        FROM range(5000) t(i);
        CREATE TEMP TABLE join_weights AS
        SELECT k, 1.0 + (k % 3)::DOUBLE / 10.0 AS weight FROM range(7) t(k);
    """
    relation = """
        (SELECT s.i, s.score * w.weight AS score, s.payload
         FROM join_source s JOIN join_weights w ON s.i % 7 = w.k) j
    """
    decide = f"""
        FROM {relation} DECIDE x(BOOL)
        SUCH THAT SUM(x)<=500 MAXIMIZE SUM(score*x)
    """
    aggregate = f"SELECT COUNT(*), SUM(x), SUM(score*x) FROM ({decide}) q"
    plan = _raw(decidb_cli, setup + f"EXPLAIN {aggregate}").stdout
    assert "Direct solve rule" in plan and "HASH_JOIN" in plan and "WINDOW" in plan
    assert "payload" not in plan

    rows, _ = _run(decidb_cli.under(Mode(serializer=True)), setup + aggregate)
    oracle = _top_oracle(oracle_solver, [(i % 101) * (1.0 + (i % 7 % 3) / 10.0) for i in range(5000)], 500)
    assert rows[0][:2] == (5000, round(sum(oracle.variable_values.values())))
    assert math.isclose(rows[0][2], oracle.objective_value, rel_tol=0, abs_tol=1e-7), (rows, oracle.objective_value)

    full, _ = _run(decidb_cli, setup + f"SELECT i, score, payload, x FROM ({decide}) q WHERE i=0")
    assert full == [(0, 0.0, "p" * 200, round(oracle.variable_values["x_0"]))]

    throwing_relation = relation.replace(
        "s.payload", "CASE WHEN s.i=4999 THEN error('joined payload boom') " "ELSE s.payload END AS payload"
    )
    throwing = f"""
        SELECT COUNT(*) FROM (
            FROM {throwing_relation} DECIDE x(BOOL)
            SUCH THAT SUM(x)<=1 MAXIMIZE SUM(score*x)
        ) q
    """
    for mode in ("require", "off"):
        assert_error_text(
            _raw(decidb_cli, setup + throwing, mode=mode).stderr, kind="Invalid Input Error", word="joined payload boom"
        )


def test_left_join_source_keeps_the_payload_in_the_plan_and_answers_like_the_solver(decidb_cli):
    # Only an inner join passes a column through untouched, so the payload of a left join is read even when no parent
    # does, while the inner join of the test above drops it.
    setup = """
        CREATE TEMP TABLE left_join_source AS
        SELECT i, (i % 101)::DOUBLE AS score, repeat('p', 200) AS payload
        FROM range(5000) t(i);
        CREATE TEMP TABLE left_join_weights AS
        SELECT k, 1.0 + (k % 3)::DOUBLE / 10.0 AS weight FROM range(7) t(k);
    """

    def aggregate(join):
        return f"""
            SELECT COUNT(*), SUM(x), SUM(score*x) FROM (
                FROM (SELECT s.i, s.score * w.weight AS score, s.payload
                      FROM left_join_source s {join} JOIN left_join_weights w ON s.i % 7 = w.k) j
                DECIDE x(BOOL) SUCH THAT SUM(x)<=500 MAXIMIZE SUM(score*x)
            ) q
        """

    left_plan = _raw(decidb_cli, setup + f"EXPLAIN {aggregate('LEFT')}").stdout
    assert "Direct solve rule" in left_plan and "HASH_JOIN" in left_plan and "payload" in left_plan
    inner_plan = _raw(decidb_cli, setup + f"EXPLAIN {aggregate('INNER')}").stdout
    assert "Direct solve rule" in inner_plan and "payload" not in inner_plan

    direct, _ = _run(decidb_cli, setup + aggregate("LEFT"))
    solver, _ = _run(decidb_cli, setup + aggregate("LEFT"), mode="off")
    assert direct[0][:2] == solver[0][:2] == (5000, 500)
    assert math.isclose(direct[0][2], solver[0][2], rel_tol=0, abs_tol=1e-7)


def test_a_filter_over_a_computed_column_keeps_the_computed_error(decidb_cli):
    # A filter passes its child's columns through, so whether a column may be dropped is the child's answer: a
    # computed column that can raise is read on every row, as the solver reads it.
    throwing = """
        SELECT COUNT(*) FROM (
            FROM (SELECT i, i::DOUBLE AS score,
                         CASE WHEN i=4999 THEN error('filtered payload boom') ELSE 'ok' END AS payload
                  FROM range(5000) t(i)) s
            WHERE i >= 0
            DECIDE x(BOOL) SUCH THAT SUM(x)<=1 MAXIMIZE SUM(score*x)
        ) q
    """
    for mode in ("require", "off"):
        assert_error_text(
            _raw(decidb_cli, throwing, mode=mode).stderr, kind="Invalid Input Error", word="filtered payload boom"
        )


def test_invalid_forced_solver_and_disabled_optimizer_policy(decidb_cli):
    # DIAGNOSE and a valid forced backend are checked for every rule in the conformance suite
    # (suites/direct/test_rule_conformance.py).
    sql = _source_query((2.0, 9.0), 1)
    invalid = decidb_cli.with_env({"DECIDB_FORCE_SOLVER": "unknown_backend"})
    invalid.assert_error_at(
        f"SET decide_direct_solve='auto'; {sql}",
        kind="Invalid Input Error",
        at="unknown_backend",
        word="DECIDB_FORCE_SOLVER names no solver: 'unknown_backend'",
    )

    # A plan the DECIDE optimizer never saw is refused on every path, whichever way the optimizer was switched off.
    refusal = "DECIDE needs the optimizer 'decide_optimizer', which is disabled"
    for mode in ("require", "off"):
        decidb_cli.assert_error_at(
            f"SET decide_direct_solve='{mode}'; SET disabled_optimizers='decide_optimizer'; {sql}",
            kind="Invalid Input Error",
            at="decide_optimizer",
            word=refusal,
        )
    decidb_cli.assert_error_at(
        f"SET decide_direct_solve='off'; PRAGMA disable_optimizer; {sql}",
        kind="Invalid Input Error",
        at="decide_optimizer",
        word=refusal,
    )


def test_a_forced_solver_the_installation_lacks_is_refused(decidb_exe_path, tmp_path):
    # Gurobi is a solver DeciDB knows; with no licence this installation does not have it, which is not the unknown
    # name above.
    sql = _source_query((2.0, 9.0), 1)
    forced = without_gurobi(decidb_exe_path, tmp_path, {"DECIDB_FORCE_SOLVER": "gurobi"})
    assert_error_text(
        forced(f"SET decide_direct_solve='off'; {sql}").stderr,
        kind="Invalid Input Error",
        at="gurobi",
        word="DECIDB_FORCE_SOLVER names a solver this installation does not have: 'gurobi'",
    )


@pytest.mark.smoke
def test_an_unknown_direct_solve_mode_is_rejected(decidb_cli):
    result = decidb_cli.execute_raw("SET decide_direct_solve='sometimes'")
    assert_error_text(
        result.stderr, kind="Invalid Input Error", word="decide_direct_solve must be off, auto, or require"
    )


def test_an_empty_forced_solver_name_forces_nothing(decidb_cli):
    # DECIDB_FORCE_SOLVER set to the empty string is no forced backend: direct solve applies under `require`.
    sql = _source_query((2.0, 9.0, -1.0), 1)
    unforced = decidb_cli.with_env({"DECIDB_FORCE_SOLVER": ""})
    assert "S1_UNIFORM_MATROID" in _raw(unforced, f"EXPLAIN {sql}").stdout
    assert _run(unforced, sql)[0] == _run(decidb_cli, sql, mode="off")[0]


def test_an_empty_forced_solver_name_is_no_solver_override_on_the_solver_path_too(decidb_cli):
    # One reader of DECIDB_FORCE_SOLVER (ForcedSolverName): the solver path picks its backend as it does without the
    # variable, where it once refused the empty name as "not a solver DeciDB knows".
    sql = _source_query((2.0, 9.0, -1.0), 1)
    unforced = decidb_cli.with_env({"DECIDB_FORCE_SOLVER": ""})
    result = _raw(unforced, sql, mode="off")
    assert "names no solver" not in result.stderr, result.stderr
    assert _run(unforced, sql, mode="off")[0] == _run(decidb_cli, sql, mode="off")[0]


def test_require_reports_the_conflict_before_it_looks_at_the_forced_backend(decidb_cli):
    # The solver is chosen lazily, after the policy: `require` beside a backend no solver answers to is the conflict,
    # not the unknown name, and a query a rule answers never asks for a backend.
    sql = _source_query((2.0, 9.0), 1)
    invalid = decidb_cli.with_env({"DECIDB_FORCE_SOLVER": "unknown_backend"})
    error = _raw(invalid, sql, mode="require").stderr
    assert_error_text(
        error,
        kind="Invalid Input Error",
        at="require",
        word="decide_direct_solve is 'require' and DECIDB_FORCE_SOLVER is set",
    )
    assert "names no solver" not in error, error


def test_a_query_a_rule_answers_loads_no_solver(decidb_cli):
    # A query a rule answers picks no backend. A pick probes Gurobi (loads its library and starts a licensed
    # environment, a span of its own), which would then cost every query a rule answers.
    sql = _source_query((2.0, 9.0, -1.0), 1)
    profiled = _raw(decidb_cli.with_env({"DECIDB_PROFILE": "1"}), sql)
    assert '"name":"optimizer.direct.analyze"' in profiled.stderr, profiled.stderr
    assert "gurobi.availability_probe" not in profiled.stderr, profiled.stderr


@pytest.mark.parametrize("mode", ["require", "off"])
def test_the_optimizer_timer_covers_the_stage_on_both_paths(decidb_cli, mode):
    # A direct query prints the stage's span as a solver query does (DECIDB_PROFILE).
    timed = decidb_cli.with_env({"DECIDB_PROFILE": "1"})
    stderr = _raw(timed, _source_query((2.0, 9.0), 1), mode=mode).stderr
    ended = [line for line in stderr.splitlines() if '"event":"end"' in line and '"name":"optimizer.decide"' in line]
    # The serializer verifier optimizes the plan again, so a run may end the span more than once.
    assert ended, stderr


def test_extension_registration_preserves_binder_errors(decidb_cli):
    sql = """
        SELECT x FROM (
            FROM (VALUES (1,2),(2,9)) n(id,score)
            DECIDE x(BOOL) SUCH THAT SUM(per m: x)<=1 MAXIMIZE SUM(score*x)
        ) q
    """
    for mode in ("off", "require"):
        decidb_cli.assert_error_at(f"SET decide_direct_solve='{mode}'; {sql}", kind="Binder Error", at="m")


# --- Reading a stored table twice instead of holding wide rows ---------------------------------------------------------
#
# Direct solve checks every input row before it releases one. A plan that holds its rows to do it (S1's rank window)
# reads a stored column the parent reads and the rule never uses from a second scan of the table, joined on the row id,
# so it is not held. A1 holds nothing: a verdict over its own read gates the read that streams.

_LATE_MATERIALIZATION_ROWS = 5000

# (decision clause, score of row i, how a bad last row is spelled). Scores are distinct for S1, so its optimum is unique.
_LATE_MATERIALIZATION_RULES = {
    "s1": (
        "DECIDE x(BOOL) SUCH THAT SUM(x) <= 500 MAXIMIZE SUM(score * x)",
        "((i * 37) % 5000)::DOUBLE",
    ),
    "a1": (
        "DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - score, 2))",
        "(i % 11)::DOUBLE",
    ),
}


def _late_materialization_setup(rule, bad_last=False):
    _, score = _LATE_MATERIALIZATION_RULES[rule]
    if bad_last:
        score = f"CASE WHEN i = {_LATE_MATERIALIZATION_ROWS - 1} THEN 'NaN'::DOUBLE ELSE {score} END"
    return f"""
        CREATE TEMP TABLE rr_src AS
        SELECT i AS id, {score} AS score, (5 + i % 7)::DOUBLE AS cap, 'payload-' || i::VARCHAR AS payload
        FROM range({_LATE_MATERIALIZATION_ROWS}) t(i);
        CREATE TEMP TABLE rr_one AS SELECT 1 AS k;
    """


def _late_materialization_decide(rule, relation="rr_src"):
    return f"FROM {relation} {_LATE_MATERIALIZATION_RULES[rule][0]}"


def _table_scans(plan, table="rr_src"):
    """Scans of `table` in a box or a JSON plan."""
    return len(re.findall(rf'Table: {table}\b|"Table":\s*"{table}"', plan))


def _json_plan(cli, setup, query):
    """The JSON plan of `query`: a wide box plan cuts names across lines."""
    return _raw(cli, setup + f"EXPLAIN (FORMAT JSON) {query}").stdout


def _applied_rule(plan):
    """The direct rule a JSON plan applies."""
    match = re.search(r'"Direct solve rule":\s*"(\w+)"', plan)
    return match.group(1) if match else None


def _same_answers(left, right):
    assert len(left) == len(right)
    for a, b in zip(left, right):
        assert a[:-1] == b[:-1]
        assert math.isclose(a[-1], b[-1], rel_tol=0, abs_tol=1e-7), (a, b)


@pytest.mark.parametrize("rule", ["s1"])
def test_second_read_returns_the_solvers_answers_and_the_plan_reads_the_table_twice(decidb_cli, rule):
    setup = _late_materialization_setup(rule)
    decide = _late_materialization_decide(rule)
    query = f"SELECT id, payload, x FROM ({decide}) q ORDER BY id"

    plan = _raw(decidb_cli, setup + f"EXPLAIN {query}").stdout
    assert "Direct solve rule" in plan
    assert _table_scans(plan) == 2 and "HASH_JOIN" in plan

    # The same plan with the table round-tripped through a plan serializer, the solver, and a source that is held
    # because it sits over a join.
    late_materialization, _ = _run(decidb_cli.under(Mode(serializer=True)), setup + query)
    solver, _ = _run(decidb_cli, setup + query, mode="off")
    joined = _late_materialization_decide(rule, "(SELECT s.* FROM rr_src s JOIN rr_one o ON o.k = 1) s")
    held_query = f"SELECT id, payload, x FROM ({joined}) q ORDER BY id"
    held_plan = _raw(decidb_cli, setup + f"EXPLAIN {held_query}").stdout
    assert "Direct solve rule" in held_plan and _table_scans(held_plan) == 1
    held, _ = _run(decidb_cli, setup + held_query)

    assert len(late_materialization) == _LATE_MATERIALIZATION_ROWS
    assert (
        late_materialization[0][1] == "payload-0"
        and late_materialization[-1][1] == f"payload-{_LATE_MATERIALIZATION_ROWS - 1}"
    )
    _same_answers(late_materialization, solver)
    _same_answers(held, solver)


@pytest.mark.parametrize("rule", ["s1"])
def test_second_read_still_raises_on_a_bad_value_in_the_last_row_under_limit(decidb_cli, rule):
    setup = _late_materialization_setup(rule, bad_last=True)
    decide = _late_materialization_decide(rule)
    query = f"SELECT id, payload, x FROM ({decide}) q LIMIT 1"
    plan = _raw(decidb_cli, setup + f"EXPLAIN {query}").stdout
    assert "Direct solve rule" in plan and _table_scans(plan) == 2

    solver = outcome(decidb_cli.under(Mode(serializer=True)), setup + query, "off")
    direct = outcome(decidb_cli.under(Mode(serializer=True)), setup + query, "require")
    assert solver[0] == "error", solver
    assert direct == solver


@pytest.mark.parametrize("rule", ["s1"])
def test_second_read_only_for_a_stored_table_and_a_column_the_rule_does_not_use(decidb_cli, rule):
    setup = _late_materialization_setup(rule)
    decide = _late_materialization_decide(rule)

    def scans(sql, expected_rule_applies=True):
        plan = _raw(decidb_cli, setup + f"EXPLAIN {sql}").stdout
        assert ("Direct solve rule" in plan) == expected_rule_applies
        return _table_scans(plan)

    # Nothing the rule does not use is read: no second scan.
    assert scans(f"SELECT COUNT(*), SUM(x) FROM ({decide}) q") == 1
    assert scans(f"SELECT score, x FROM ({decide}) q") == 1
    # A stored column nothing in the rule uses is read twice, and the payload alone is enough.
    assert scans(f"SELECT payload FROM ({decide}) q") == 2
    assert scans(f"SELECT SUM(length(payload)), SUM(x) FROM ({decide}) q") == 2

    # A computed column keeps holding, and so does a column of a volatile or aggregated source.
    volatile = _late_materialization_decide(rule, "(SELECT *, random() AS r FROM rr_src) s")
    assert scans(f"SELECT payload, r, x FROM ({volatile}) q") == 1
    grouped = _late_materialization_decide(
        rule, "(SELECT id, MAX(score) AS score, MAX(cap) AS cap, MAX(payload) AS payload FROM rr_src GROUP BY id) s"
    )
    assert scans(f"SELECT payload, x FROM ({grouped}) q") == 1
    computed = _late_materialization_decide(rule, "(SELECT id, score, cap, payload || '!' AS payload FROM rr_src) s")
    assert scans(f"SELECT payload, x FROM ({computed}) q") == 1

    # A source over a join keeps holding.
    joined = _late_materialization_decide(rule, "(SELECT s.* FROM rr_src s JOIN rr_one o ON o.k = 1) s")
    assert scans(f"SELECT payload, x FROM ({joined}) q") == 1

    # A filter on the table is read twice too, and the late materialization returns only the rows the first one kept.
    filtered = _late_materialization_decide(rule, "(SELECT * FROM rr_src WHERE id % 2 = 0) s")
    filtered_query = f"SELECT id, payload, x FROM ({filtered}) q ORDER BY id"
    assert scans(filtered_query) == 2
    kept, _ = _run(decidb_cli, setup + filtered_query)
    solver, _ = _run(decidb_cli, setup + filtered_query, mode="off")
    assert len(kept) == _LATE_MATERIALIZATION_ROWS // 2
    _same_answers(kept, solver)


@pytest.mark.parametrize("rule", ["s1"])
def test_second_read_moves_only_variable_width_columns(decidb_cli, rule):
    setup = _late_materialization_setup(rule)
    decide = _late_materialization_decide(rule)

    def scans(query):
        plan = _raw(decidb_cli, setup + f"EXPLAIN {query}").stdout
        assert "Direct solve rule" in plan
        return _table_scans(plan)

    # A fixed-width stored column the parent reads stays in the single read.
    narrow_query = f"SELECT id, x FROM ({decide}) q ORDER BY id"
    assert scans(narrow_query) == 1
    # A VARCHAR one moves to the late materialization, and so does one next to a fixed-width column that stays.
    wide_query = f"SELECT payload, x FROM ({decide}) q ORDER BY payload"
    assert scans(wide_query) == 2
    mixed_query = f"SELECT id, payload, x FROM ({decide}) q ORDER BY id"
    assert scans(mixed_query) == 2

    for query in (narrow_query, wide_query, mixed_query):
        direct, _ = _run(decidb_cli, setup + query)
        solver, _ = _run(decidb_cli, setup + query, mode="off")
        assert len(direct) == _LATE_MATERIALIZATION_ROWS
        _same_answers(direct, solver)


# The side table of a bound, with the verdict of its NaN check, the copy of a source (R1 reads it four times) and the
# group stage of a ranked prefix are materialized CTEs around the rule's plan. The row id and the payload pass through
# them like any source column, so the payload still comes from a scan of its own whatever the plan holds. The scans:
# the rule's read (or the copy) and the payload.
_LATE_MATERIALIZATION_AROUND_CTES = {
    "side_table": (
        "DECIDE x(BOOL) SUCH THAT SUM(x) <= SUM(cap) by (g) / 100 MAXIMIZE SUM(score * x)",
        "direct_bound",
        2,
    ),
    # A limit of the data can fail in a group, so S1 holds every row in a group stage (`direct_group`) and raises the
    # verdict there. The rule's read is the only scan the stage's definition makes, and the payload's is the other.
    "group_stage": (
        "DECIDE x(BOOL) SUCH THAT SUM(x) by (g) <= SUM(cap) by (g) / 2 MAXIMIZE SUM(score * x)",
        "direct_group",
        2,
    ),
    "copied_source": (
        "DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND 1 AND SUM(cap * x) <= 5000 MAXIMIZE SUM(score * x)",
        "direct_stage",
        2,
    ),
}


@pytest.mark.parametrize("shape", sorted(_LATE_MATERIALIZATION_AROUND_CTES))
def test_second_read_reaches_the_row_id_through_the_ctes_around_the_plan(decidb_cli, shape):
    decide, cte, scans = _LATE_MATERIALIZATION_AROUND_CTES[shape]
    setup = """
        CREATE TEMP TABLE rr_src AS
        SELECT i AS id, ((i * 37) % 5000)::DOUBLE AS score, (5 + i % 5)::DOUBLE AS cap, i % 5 AS g,
               'payload-' || i::VARCHAR AS payload
        FROM range(5000) t(i);
    """
    # Every payload comes back on its own row, and the optimum is the solver's.
    query = (
        "SELECT COUNT(*) FILTER (WHERE payload = 'payload-' || id::VARCHAR), SUM(score * x::DOUBLE) "
        f"FROM (FROM rr_src {decide}) q"
    )
    plan = _json_plan(decidb_cli, setup, query)
    assert _applied_rule(plan) and cte in plan and _table_scans(plan) == scans, plan
    direct, _ = _run(decidb_cli.under(Mode(serializer=True)), setup + query)
    solver, _ = _run(decidb_cli, setup + query, mode="off")
    assert direct[0][0] == _LATE_MATERIALIZATION_ROWS
    assert direct[0][0] == solver[0][0] and math.isclose(direct[0][1], solver[0][1], rel_tol=FLOAT)


def test_second_read_leaves_a_column_the_rule_reads_in_the_single_read(decidb_cli):
    # The key is a VARCHAR the rule groups by, so the rule reads it: a parent that reads it too does not get a second
    # scan for it. The payload next to it does.
    setup = """
        CREATE TEMP TABLE rr_src AS
        SELECT i AS id, ((i * 37) % 5000)::DOUBLE AS score, 'k' || (i % 5)::VARCHAR AS grp,
               'payload-' || i::VARCHAR AS payload
        FROM range(5000) t(i);
    """
    decide = "FROM rr_src DECIDE x(BOOL) SUCH THAT SUM(x) by (grp) <= 100 MAXIMIZE SUM(score * x)"
    keyed = f"SELECT id, grp, x FROM ({decide}) q ORDER BY id"
    assert _scans_and_solver_answers(decidb_cli, setup, keyed, 1)
    both = f"SELECT id, grp, payload, x FROM ({decide}) q ORDER BY id"
    assert _scans_and_solver_answers(decidb_cli, setup, both, 2)


def test_a1_verifies_then_streams_without_holding_rows(decidb_cli):
    setup = _late_materialization_setup("a1")
    decide = _late_materialization_decide("a1")
    query = f"SELECT id, payload, x FROM ({decide}) q ORDER BY id"
    plan = _raw(decidb_cli, setup + f"EXPLAIN {query}").stdout
    # One scan for the verdict and one for the rows, whatever the parent reads; no window and no join back by row id.
    assert "A1_SEPARABLE_BOX" in plan and "direct_verdict" in plan, plan
    assert _table_scans(plan) == 2 and "WINDOW" not in plan and "HASH_JOIN" not in plan, plan
    narrow = _raw(decidb_cli, setup + f"EXPLAIN SELECT COUNT(*), SUM(x) FROM ({decide}) q").stdout
    assert _table_scans(narrow) == 2 and "WINDOW" not in narrow, narrow
    rows, _ = _run(decidb_cli, setup + query)
    solver, _ = _run(decidb_cli, setup + query, mode="off")
    _same_answers(rows, solver)


def test_a_scan_below_a_row_check_reads_only_the_columns_the_plan_needs(decidb_cli):
    # The NaN check of the bound's side table (a sum of a DOUBLE by another key) gates every read of the source. A
    # parent that reads no source column still leaves the payload out of the scans.
    setup = """
        CREATE TEMP TABLE gated_src AS
        SELECT i AS id, ((i * 37) % 5000)::DOUBLE AS score, (5 + i % 5)::DOUBLE AS cap, i % 5 AS g,
               repeat('p', 200) AS payload
        FROM range(5000) t(i);
    """
    decide = "FROM gated_src DECIDE x(BOOL) SUCH THAT SUM(x) <= SUM(cap) by (g) / 4 MAXIMIZE SUM(score * x)"
    narrow = f"SELECT COUNT(*), SUM(x) FROM ({decide}) q"
    plan = _json_plan(decidb_cli, setup, narrow)
    assert _applied_rule(plan) == "S1_UNIFORM_MATROID" and "direct_verdict" in plan, plan
    assert "payload" not in plan, plan
    rows, _ = _run(decidb_cli, setup + f"SELECT COUNT(*), SUM(x::INT) FROM ({decide}) q")
    solver, _ = _run(decidb_cli, setup + f"SELECT COUNT(*), SUM(x::INT) FROM ({decide}) q", mode="off")
    assert rows == solver


def test_a_copy_of_a_joined_source_holds_only_the_columns_the_plan_reads(decidb_cli):
    # A join cannot be re-scanned, so the source is materialized once and every read scans the copy. The copy is a
    # materialized CTE: it keeps the columns its reads use, and the payload only when the parent reads it.
    setup = """
        CREATE TEMP TABLE joined_src AS
        SELECT i AS id, ((i * 37) % 5000)::DOUBLE AS score, (5 + i % 5)::DOUBLE AS cap, i % 5 AS g,
               repeat('p', 200) AS payload
        FROM range(5000) t(i);
        CREATE TEMP TABLE joined_one AS SELECT i AS k FROM range(5) t(i);
    """
    decide = (
        "FROM (SELECT s.* FROM joined_src s JOIN joined_one o ON o.k = s.g) s "
        "DECIDE x(BOOL) SUCH THAT SUM(x) <= SUM(cap) by (g) / 4 MAXIMIZE SUM(score * x)"
    )
    narrow = f"SELECT COUNT(*), SUM(x) FROM ({decide}) q"
    plan = _json_plan(decidb_cli, setup, narrow)
    assert _applied_rule(plan) == "S1_UNIFORM_MATROID" and "direct_source" in plan, plan
    assert "payload" not in plan, plan
    wide = _raw(decidb_cli, setup + f"EXPLAIN SELECT SUM(length(payload)), SUM(x) FROM ({decide}) q").stdout
    assert "direct_source" in wide and "payload" in wide, wide
    for query in (f"SELECT COUNT(*), SUM(x::INT) FROM ({decide}) q", f"SELECT SUM(length(payload)) FROM ({decide}) q"):
        rows, _ = _run(decidb_cli, setup + query)
        solver, _ = _run(decidb_cli, setup + query, mode="off")
        assert rows == solver


def test_a1_pipelined_plan_does_not_read_twice(decidb_cli):
    setup = _late_materialization_setup("a1")
    # Every row sees the same bounds and coefficients, so the plan holds nothing and a late materialization would only add a join.
    decide = "FROM rr_src DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND 10 MAXIMIZE SUM(2 * x)"
    query = f"SELECT id, payload, x FROM ({decide}) q ORDER BY id"
    plan = _raw(decidb_cli, setup + f"EXPLAIN {query}").stdout
    assert "A1_SEPARABLE_BOX" in plan and _table_scans(plan) == 1
    rows, _ = _run(decidb_cli, setup + query)
    solver, _ = _run(decidb_cli, setup + query, mode="off")
    _same_answers(rows, solver)


def test_n1_pipelined_plan_reads_the_table_twice_whatever_the_parent_reads(decidb_cli, decidb_cli_gurobi):
    # N1 reads the table once for the sum of squares of each ball and once for the rows, and holds no row (the rows are
    # probed against the sums), so a payload column the parent reads travels with the second read: a late
    # materialization would only add a third scan and a join. This is the `pipelined` branch of N1's substitute.
    setup = _late_materialization_setup("a1")
    decide = "FROM rr_src DECIDE x(REAL) SUCH THAT SUM(POWER(x, 2)) <= 1000 MAXIMIZE SUM(score * x)"
    query = f"SELECT COUNT(*) FILTER (WHERE payload = 'payload-' || id::VARCHAR), SUM(score * x) FROM ({decide}) q"
    plan = _raw(decidb_cli, setup + f"EXPLAIN {query}").stdout
    assert "N1_EUCLIDEAN_BALL" in plan and _table_scans(plan) == 2, plan
    direct, _ = _run(decidb_cli, setup + query)
    solver, _ = _run(decidb_cli_gurobi, setup + query, mode="off")
    assert direct[0][0] == solver[0][0] == _LATE_MATERIALIZATION_ROWS
    assert math.isclose(direct[0][1], solver[0][1], rel_tol=N1_OBJECTIVE)


def test_a2_pipelined_plan_reads_the_table_twice_whatever_the_parent_reads(decidb_cli):
    # A2 reads the table once for each class's answer and once for the rows, and holds no row (the rows are probed
    # against the answers), so a payload column the parent reads travels with the second read: a late materialization
    # would only add a third scan and a join. This is the `pipelined` branch of A2's substitute.
    setup = _late_materialization_setup("a1")
    decide = "FROM rr_src DECIDE per (): c(REAL) SUCH THAT c BETWEEN 0 AND 10 MINIMIZE SUM(POWER(c - score, 2))"
    query = f"SELECT COUNT(*) FILTER (WHERE payload = 'payload-' || id::VARCHAR), SUM(c) FROM ({decide}) q"
    plan = _raw(decidb_cli, setup + f"EXPLAIN {query}").stdout
    assert "A2_SINGLE_FACILITY_LOCATION" in plan and _table_scans(plan) == 2, plan
    direct, _ = _run(decidb_cli, setup + query)
    solver, _ = _run(decidb_cli, setup + query, mode="off")
    assert direct[0][0] == solver[0][0] == _LATE_MATERIALIZATION_ROWS
    assert math.isclose(direct[0][1], solver[0][1], rel_tol=SOLVER)


def _scans_and_solver_answers(cli, setup, query, scans):
    """The direct plan reads the table `scans` times and answers like the solver."""
    plan = _raw(cli, setup + f"EXPLAIN {query}").stdout
    assert "Direct solve rule" in plan and _table_scans(plan) == scans, plan
    direct, _ = _run(cli, setup + query)
    solver, _ = _run(cli, setup + query, mode="off")
    assert len(direct) > 0
    _same_answers(direct, solver)
    return plan


def test_second_read_is_skipped_when_the_source_already_reads_the_row_id(decidb_cli):
    # A source that selects `rowid` has its own use of the row id, so direct solve leaves its scan alone.
    setup = _late_materialization_setup("s1")
    decide = _late_materialization_decide("s1", "(SELECT rowid AS rid, * FROM rr_src) s")
    query = f"SELECT id, payload, rid, x FROM ({decide}) q ORDER BY id"
    _scans_and_solver_answers(decidb_cli, setup, query, 1)


@pytest.mark.parametrize(
    "column",
    [
        pytest.param("payload AS payload_copy", id="read_by_two_outputs"),
        pytest.param("payload || '!' AS payload_copy", id="read_by_a_computed_column"),
    ],
)
def test_second_read_serves_the_outputs_that_forward_a_stored_column_another_column_also_reads(decidb_cli, column):
    # The payload is forwarded by two outputs (an alias of it), or read by an expression of the source as well. Every
    # output that only forwards it comes from the second scan; the source's own expression keeps its read.
    setup = _late_materialization_setup("s1")
    decide = _late_materialization_decide("s1", f"(SELECT *, {column} FROM rr_src) s")
    query = f"SELECT id, payload, payload_copy, x FROM ({decide}) q ORDER BY id"
    _scans_and_solver_answers(decidb_cli, setup, query, 2)


@pytest.mark.parametrize(
    "relation,query_columns",
    [
        # A long IN list in a projection becomes a MARK join under it.
        pytest.param(
            "(SELECT *, id % 100 IN (0, 1, 2, 3, 4, 5, 6, 7) AS flagged FROM rr_src) s",
            "id, payload, flagged, x",
            id="join_under_a_projection",
        ),
        # In a filter it becomes a MARK join under a filter that carries a projection map, which is kept when the
        # parent reads every column.
        pytest.param(
            "(SELECT * FROM rr_src WHERE id % 100 IN (0, 1, 2, 3, 4, 5, 6, 7)) s",
            "*",
            id="join_under_a_filter_with_a_projection_map",
        ),
    ],
)
def test_second_read_follows_the_row_id_through_a_join_a_later_pass_adds_to_the_source(
    decidb_cli, relation, query_columns
):
    setup = _late_materialization_setup("s1")
    decide = _late_materialization_decide("s1", relation)
    query = f"SELECT {query_columns} FROM ({decide}) q ORDER BY id"
    plan = _scans_and_solver_answers(decidb_cli, setup, query, 2)
    assert "Join Type: MARK" in plan
