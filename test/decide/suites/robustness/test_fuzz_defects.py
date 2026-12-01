"""The fuzzers' defects once listed in fuzz/known.py, each fixed at its cause, its answer judged by the language
oracle."""

import pytest

from suites.language.scope_cases import aligned, answer, scope_solver  # noqa: F401 -- fixture
from testkit.harness.config import Mode, Solver
from testkit.judge.answer import judge_language
from testkit.judge.errors import INFEASIBLE
from testkit.oracle.language import (
    LAST,
    Abs,
    AnrModel,
    At,
    Col,
    Decision,
    Objective,
    Over,
    Var,
    clause,
    eq,
    ge,
    le,
    reduce,
)
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import SOLVER

SETUP = "SET decide_direct_solve = 'off';\n"
X = Var("x")
MAXIMIZE, MINIMIZE = ObjSense.MAXIMIZE, ObjSense.MINIMIZE


def _judged(cli, solver, sql, columns, data, decisions, clauses, objective):
    """DeciDB's answer to ``sql``, ordered by ``id``, judged by the language oracle over ``data``: every generated
    instance holds and the objective reaches the oracle's optimum."""
    model = AnrModel([dict(zip(columns, row)) for row in data], decisions)
    rows = answer(cli, sql, model.warnings(clauses, objective))
    expected = model.solve(solver, clauses, objective)
    assert expected.status == SolverStatus.OPTIMAL
    reached = judge_language(model, aligned(rows, model, "id"), clauses, objective)
    assert reached == pytest.approx(expected.objective, abs=SOLVER)


#: Each query reaches one fixed branch, named, and the defect's answer breaks the oracle's model or misses its optimum:
#: (sql, columns, data, clauses, objective) over one INT decision `x` per row.
CASES = {
    # Q7-wrong-2. Row 3's g is NULL, so it is in no class of the MIN's own `per`, and no member of it
    # (DecideModelEmitter::Filter): the MIN over classes b and a must reach 0. Read as a member, row 3 reached it.
    "a-row-in-no-class-is-no-member-of-a-per-reducer": (
        """SELECT id, x FROM (VALUES (1, 'b'), (2, 'a'), (3, NULL)) t(id, g) DECIDE x(INT)
        SUCH THAT x <= 2 AND min(per t.g: x) <= 0 MAXIMIZE sum((4 - t.id) * x) ORDER BY id""",
        ("id", "g"),
        ((1, "b"), (2, "a"), (3, None)),
        (clause(le(X, 2)), clause(le(reduce("min", X, per=("g",)), 0))),
        Objective(MAXIMIZE, reduce("sum", (4 - Col("id")) * X)),
    ),
    # Every k is NULL and the clause has no `by` key: its kept rows are one group, in no class, so it holds nothing
    # (GroupRowsByShape, the group of every kept row).
    "a-clause-with-no-class-and-no-key-holds-nothing": (
        """SELECT id, x FROM (VALUES (1, NULL::VARCHAR), (2, NULL)) t(id, k) DECIDE x(INT)
        SUCH THAT x <= 5 AND per t.k: sum(x) <= 1 MAXIMIZE sum(x) ORDER BY id""",
        ("id", "k"),
        ((1, None), (2, None)),
        (clause(le(X, 5)), clause(le(reduce("sum", X), 1), per=("k",))),
        Objective(MAXIMIZE, reduce("sum", X)),
    ),
    # Q7-internal-abs. The nested SUM stays a G node; its ABS operand is an F read, so the outer SUM sees
    # 2 * (|x1| + |x2|) <= 4.
    "an-abs-in-a-nested-reducer": (
        """SELECT id, x FROM (VALUES (1), (2)) t(id) DECIDE x(INT)
        SUCH THAT x <= 3 AND sum(abs(sum(abs(x)))) <= 4 MAXIMIZE sum(t.id * x) ORDER BY id""",
        ("id",),
        ((1,), (2,)),
        (clause(le(X, 3)), clause(le(reduce("sum", Abs(reduce("sum", Abs(X)))), 4))),
        Objective(MAXIMIZE, reduce("sum", Col("id") * X)),
    ),
    # The same body under `>=`: its ABS is pinned exactly (RewriteAbs, from the sides of the helper's value link).
    # Pinned from below alone, the helper's value grew past 2 with x at 0.
    "an-abs-in-a-lifted-reducer-pushed-up": (
        """SELECT id, x FROM (VALUES (1), (2)) t(id) DECIDE x(INT)
        SUCH THAT x <= 3 AND sum(abs(sum(abs(x)))) >= 4 MINIMIZE sum(t.id * x) ORDER BY id""",
        ("id",),
        ((1,), (2,)),
        (clause(le(X, 3)), clause(ge(reduce("sum", Abs(reduce("sum", Abs(X)))), 4))),
        Objective(MINIMIZE, reduce("sum", Col("id") * X)),
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_a_fuzz_defect_answers_as_the_oracle(decidb_cli, scope_solver, case):
    sql, columns, data, clauses, objective = CASES[case]
    _judged(decidb_cli, scope_solver, SETUP + sql, columns, data, (Decision("x"),), clauses, objective)


def test_a_pinned_keyed_decision_bounds_a_max_on_highs(decidb_cli, scope_solver):
    """D5. Row 3's p is NULL, so it has no instance of x and no bound from `x = t.v`; every instance x has is pinned,
    so x is bounded and HiGHS lowers the MAX with a Big-M (DecidePropagateImpliedBounds bounds a decision by the rows
    that read its instances). The row with no instance stopped the bound, and HiGHS refused for want of one."""
    sql = """SELECT id, x FROM (VALUES (1, 'a', 10), (2, 'a', 10), (3, NULL, 4)) t(id, p, v)
        DECIDE per t.p: x(REAL) SUCH THAT x = t.v AND max(x) >= 5 MAXIMIZE sum(x) ORDER BY id"""
    _judged(
        decidb_cli.under(Mode(solver=Solver.HIGHS)),
        scope_solver,
        SETUP + sql,
        ("id", "p", "v"),
        ((1, "a", 10), (2, "a", 10), (3, None, 4)),
        (Decision("x", ("p",), VarType.CONTINUOUS),),
        (clause(eq(X, Col("v"))), clause(ge(reduce("max", X), 5))),
        Objective(MAXIMIZE, reduce("sum", X)),
    )


def test_a_crossed_box_leaves_every_helper_bounded_on_highs(decidb_cli):
    """nests seed 2235: the clauses contradict each other, which crosses a box, and the MIN reads helpers defined from
    one another (`max(... y)`, the sum of its absolute value): the bound passes still box every helper, so HiGHS
    builds the MIN's Big-M and the solver reports the query infeasible, as the oracle says. The passes stopped at the
    first crossed box, and HiGHS refused the MIN for want of a bound on the outer helper."""
    rows = (
        "(VALUES (2, 'a', 'p', 'v', true, false, 1, 1, -1, 6), (3, 'a', 'p', 'v', NULL, true, NULL, 1, -2, 2), "
        "(1, 'b', 'p', 'w', true, false, 1, 2, 1, 11)) t(id, g, h, k, p, q, v, w, c, cap)"
    )
    sql = f"""SELECT t.id, x, y, z FROM {rows} DECIDE x(INT), per t.g: y(INT), per t.k: z(INT)
        SUCH THAT x <= 2 AND y <= 2 AND z <= 2 AND sum(per t.k: z) <= 1
        AND min(sum(when t.q: abs(max(when t.q per t.h: y) by (t.w % 2))) by (t.g, t.h)) by (t.h)
            <= ((t.cap - max(min(per t.k: t.v) by (t.h, t.w + t.v)) by (t.g)) - 5)
        MAXIMIZE sum(t.c * x) + sum(y) + sum(z) + min(when t.p: (y + min(when t.v > 1 per t.h: y) by (t.h, t.w + t.v)))
        ORDER BY t.id"""
    decidb_cli.under(Mode(solver=Solver.HIGHS)).assert_error(SETUP + sql, verdict=INFEASIBLE)


#: Group b's rows fail the reducer's own `when`, so it holds no instance and constrains nothing: its bound, 4 and 5, is
#: not read (owner's ruling on Q7-ruling-equals). No direct rule takes these queries, so they
#: run on the solver path in every `decide_direct_solve` mode.
EQUAL_ROWS = "(VALUES (1, 'a', true, 3), (2, 'b', false, 4), (3, 'b', false, 5)) t(id, g, p, c)"
EQUAL_DATA = ((1, "a", True, 3), (2, "b", False, 4), (3, "b", False, 5))


@pytest.mark.parametrize(
    "bound, oracle_bound",
    [("t.c", Col("c")), ("at(last: t.c) over (t.id within t.g)", At(LAST, Col("c"), Over("id", within=("g",))))],
    ids=["column", "frame"],
)
def test_an_equal_bound_of_a_group_with_no_instance_is_not_read(decidb_cli, scope_solver, bound, oracle_bound):
    sql = f"""SET decide_direct_solve = 'off';
        SELECT id, x FROM {EQUAL_ROWS} DECIDE x(INT)
        SUCH THAT x <= 9 AND sum(when t.p: x) by (t.g) = {bound} MAXIMIZE sum(x) ORDER BY id"""
    clauses = (clause(le(X, 9)), clause(eq(reduce("sum", X, when=lambda r: r["p"], by=("g",)), oracle_bound)))
    objective = Objective(MAXIMIZE, reduce("sum", X))
    _judged(decidb_cli, scope_solver, sql, ("id", "g", "p", "c"), EQUAL_DATA, (Decision("x"),), clauses, objective)


def test_an_equal_bound_of_a_group_with_an_instance_takes_one_value(decidb_cli):
    """Every row of group b passes the `when` now: b holds an instance, whose bound takes 4 and 5."""
    sql = """SET decide_direct_solve = 'off';
        SELECT id, x FROM (VALUES (1, 'a', true, 3), (2, 'b', true, 4), (3, 'b', true, 5)) t(id, g, p, c) DECIDE x(INT)
        SUCH THAT x <= 9 AND sum(when t.p: x) by (t.g) = t.c MAXIMIZE sum(x) ORDER BY id"""
    decidb_cli.assert_error_at(sql, kind="Invalid Input Error", at="t.c", word="(4.0 and 5.0) in the group t.g = 'b'")
