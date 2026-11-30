"""The grid of scope combinations (testing/scope_suite.md): a `when` or not, `per` omitted / `row` /
`()` / a key, a body with a tuple term only / one reducer / a decision beside a reducer /
two reducers with different `by` keys, the reducer's own scope none / `when` / `per` /
both, SUM / AVG / MIN / MAX, over a per-row decision and one keyed by `h` (the only one a
reducer's `per t.h` can count once) -- every cell against `testkit.cases.scoped.ScopedModel`.

Every cell answers the oracle's optimum: a class whose rows read several values is one
instance per variant (D70), a `when` that keeps no row and a reducer with no row for a
group skip their instances (D68). Every cell is handled, so no cell is refused; never a
wrong answer, never an internal error.

Cites: guide §6, guide §7.1, D68, D70.
"""

import pytest

from testkit.harness.output import assert_no_internal_leak
from suites.language.scope_cases import aligned, answer, scope_solver, table, table_rows  # noqa: F401 -- fixture
from testkit.oracle.language import CONSTANT, GLOBAL, PER_ROW, Decision
from testkit.oracle.scoped import Reduce, Scoped, ScopedObjective
from testkit.cases.scoped import ScopedModel
from testkit.oracle.model import ObjSense
from testkit.oracle.tolerance import ORACLE_GAP

#: Two groups of `g`, two of `h` crossing them, a condition that drops row 2, a per-row
#: bound `v` and a per-`g` constant `cap`.
COLUMNS = ("id", "g", "h", "c", "v", "cap")
ROWS = (
    (1, "a", "p", True, 10, 20),
    (2, "a", "q", False, 20, 20),
    (3, "b", "p", True, 30, 25),
    (4, "b", "q", True, 15, 25),
)

X = lambda r: {"x": 1}  # noqa: E731
C = lambda r: r["c"]  # noqa: E731
CAP = lambda r: {CONSTANT: r["cap"]}  # noqa: E731
X_BOUND = Scoped((X,), "<=", (lambda r: {CONSTANT: r["v"]},))
MAXIMIZE_X = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", X),))

# The dimensions, by what each reaches in the clause generator: `declaration` how many instances the decision has
# (one per row, or one per `h`); `front` the clause's own `when`/`per` spelling (bare, `per row`, `per ()`, a key);
# `body` where the reducer stands (none, the bound, beside a decision, two `by` keys); `agg` the function (the AVG
# scaling, the MIN/MAX link) and `inner` the reducer's own `when`/`per`. A cell whose data breaks the determination
# rule is that front, body and inner meeting a key that does not determine them: it refuses and has no answer.
#: The scope in front: SQL prefix -> (when, per).
FRONTS = {
    "": (None, PER_ROW),
    "when t.c: ": (C, PER_ROW),
    "per row: ": (None, PER_ROW),
    "when t.c per row: ": (C, PER_ROW),
    "per (): ": (None, GLOBAL),
    "when t.c per (): ": (C, GLOBAL),
    "per t.g: ": (None, ("g",)),
    "when t.c per t.g: ": (C, ("g",)),
}
#: The reducer's own scope: SQL prefix of its argument -> (when, per).
INNERS = {
    "": (None, PER_ROW),
    "when t.c: ": (C, PER_ROW),
    "per t.h: ": (None, ("h",)),
    "when t.c per t.h: ": (C, ("h",)),
}
AGGS = ("sum", "avg", "min", "max")
#: The decision: declaration -> oracle decision.
DECISIONS = {"x(INT)": Decision("x"), "per t.h: x(INT)": Decision("x", ("h",))}


def _reduce(agg, inner, by):
    when, per = INNERS[inner]
    return Reduce(agg, X, when=when, per=per, by=by)


#: Body name -> (SQL for (agg, inner), oracle parts (lhs, sense, rhs) for (agg, inner)).
BODIES = {
    "tuple": (lambda agg, inner: "x <= t.cap", lambda agg, inner: ((X,), "<=", (CAP,))),
    "one-reducer": (
        lambda agg, inner: f"{agg}({inner}x) by (t.g) <= t.cap",
        lambda agg, inner: ((_reduce(agg, inner, ("g",)),), "<=", (CAP,)),
    ),
    "decision-beside": (
        lambda agg, inner: f"2 * x <= {agg}({inner}x) by (t.g) + t.cap",
        lambda agg, inner: ((lambda r: {"x": 2},), "<=", (_reduce(agg, inner, ("g",)), CAP)),
    ),
    "two-keys": (
        lambda agg, inner: f"{agg}({inner}x) by (t.g) + {agg}({inner}x) by (t.h) <= 2 * t.cap",
        lambda agg, inner: (
            (_reduce(agg, inner, ("g",)), _reduce(agg, inner, ("h",))),
            "<=",
            (lambda r: {CONSTANT: 2 * r["cap"]},),
        ),
    ),
}


def _cells():
    for declaration in DECISIONS:
        for front in FRONTS:
            for body in BODIES:
                variants = [("sum", "")] if body == "tuple" else [(agg, inner) for agg in AGGS for inner in INNERS]
                for agg, inner in variants:
                    label = f"{declaration}|{front}{body}:{agg}:{inner}".replace(" ", "_")
                    yield pytest.param(declaration, front, body, agg, inner, id=label)


@pytest.mark.parametrize("declaration, front, body, agg, inner", list(_cells()))
def test_grid_cell(decidb_cli, scope_solver, declaration, front, body, agg, inner):
    sql_of, parts_of = BODIES[body]
    sql = f"""
        SELECT id, x {table('t', COLUMNS, ROWS)}
        DECIDE {declaration}
        SUCH THAT x <= t.v AND {front}{sql_of(agg, inner)}
        MAXIMIZE SUM(x)
        ORDER BY id"""
    when, per = FRONTS[front]
    lhs, sense, rhs = parts_of(agg, inner)
    clauses = [X_BOUND, Scoped(lhs, sense, rhs, when=when, per=per)]
    model = ScopedModel(table_rows(COLUMNS, ROWS), [DECISIONS[declaration]])

    expected = model.solve_scoped(scope_solver, clauses, MAXIMIZE_X)
    result = decidb_cli.execute_raw(sql)
    assert_no_internal_leak(result, f"grid cell {front}{sql_of(agg, inner)}")
    assert "is not supported" not in result.stderr, f"items 3 to 5 handle every cell; got:\n{result.stderr}"
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    rows = aligned(answer(decidb_cli, sql), model, "id")
    assert model.judge_scoped(rows, clauses, MAXIMIZE_X) == pytest.approx(expected, abs=ORACLE_GAP)
