"""``COUNT`` over decisions: the number of rows where its argument has a value, whatever the decisions are.

A decision has a value on every row but one with a NULL in a written column of its key, so ``count(pick)`` counts rows,
chosen or not. The count is a value like any data: a bound, a coefficient, or the whole of a clause, which then holds
or not whatever the decisions are. ``test_reducer_grid.py`` holds ``count`` at each place a reducer stands; the cases
here reach what an argument with no value on some rows does. The language oracle judges every answer.

Cites: guide §5, guide §8, D5, D67, D95.
"""

from __future__ import annotations

import pytest

from testkit.judge.answer import judge_language
from testkit.judge.errors import INFEASIBLE
from testkit.oracle.language import (
    AnrModel,
    At,
    Col,
    Const,
    Decision,
    Objective,
    Over,
    Range,
    Var,
    clause,
    eq,
    ge,
    le,
    ne,
    next_,
    previous,
    reduce,
)
from testkit.oracle.model import ObjSense, SolverStatus
from testkit.oracle.tolerance import SOLVER

#: ``g`` and ``cap`` are NULL on some rows, and so is ``name`` in one of the two rows of the relation ``r``.
_T = """FROM (VALUES (1, 1, 2, NULL, true), (2, 1, 3, 4, false), (3, 2, 1, 5, true), (4, NULL, 6, NULL, true))
    t(id, g, v, cap, p) JOIN (VALUES (1, 'a'), (2, NULL)) r(rid, name) ON r.rid = 1 + t.id % 2"""
_ROWS = [
    {"id": i, "g": g, "v": v, "cap": cap, "p": p, "rid": 1 + i % 2}
    for i, g, v, cap, p in ((1, 1, 2, None, True), (2, 1, 3, 4, False), (3, 2, 1, 5, True), (4, None, 6, None, True))
]

X, K, M = Var("x"), Var("k"), Var("m")
_DECISIONS = [Decision("x"), Decision("k", key=("g",)), Decision("m", key=("rid",))]
_CAPS = [clause(le(decision, 9)) for decision in (X, K, M)]
_SUM = reduce("sum", X)
_OBJECTIVE = Objective(ObjSense.MAXIMIZE, _SUM)
_BY_ID = Over("id")


def _count(body, **scope):
    return reduce("count", body, **scope)


def _sql(constraint: str) -> str:
    return f"""SELECT t.id, t.g, r.rid, x, k, m {_T}
        DECIDE x INT, per t.g: k INT, per r: m INT
        SUCH THAT x <= 9 AND k <= 9 AND m <= 9 AND {constraint} MAXIMIZE sum(x) ORDER BY t.id"""


@pytest.mark.parametrize(
    "constraint, scoped",
    [
        pytest.param("sum(x) <= count(x)", clause(le(_SUM, _count(X))), id="row_decision"),
        # DecisionPresence: a keyed decision has no value where its key is NULL (row 4), one keyed by a relation has.
        pytest.param("sum(x) <= count(k)", clause(le(_SUM, _count(K))), id="null_key"),
        pytest.param("sum(x) <= count(m)", clause(le(_SUM, _count(M))), id="relation_key"),
        pytest.param("sum(x) <= count(k + m)", clause(le(_SUM, _count(K + M))), id="two_keys"),
        pytest.param("sum(x) <= count(x + t.cap)", clause(le(_SUM, _count(X + Col("cap")))), id="null_data"),
        pytest.param("x <= count(k) by (t.g)", clause(le(X, _count(K, by=("g",)))), id="by"),
        pytest.param(
            "sum(x) <= count(when t.p per t.g: x)",
            clause(le(_SUM, _count(X, when=lambda row: row["p"], per=("g",)))),
            id="when_and_per",
        ),
        # KeepInstances: a class holds a member per instance of the decision, as for a sum: each row of a per-row one,
        # none where the class or the decision has no value, and each class of a keyed one.
        pytest.param("sum(x) <= count(per t.g: x)", clause(le(_SUM, _count(X, per=("g",)))), id="per_row_decision"),
        pytest.param("sum(x) <= count(per t.p: k)", clause(le(_SUM, _count(K, per=("p",)))), id="per_keyed"),
        pytest.param("sum(x) <= count(per t.g: m)", clause(le(_SUM, _count(M, per=("g",)))), id="per_relation"),
        pytest.param("sum(x) <= count(per t.g: k)", clause(le(_SUM, _count(K, per=("g",)))), id="per_its_key"),
        # A scope on count(*), and one on a COUNT over data.
        pytest.param(
            "sum(x) <= count(when t.p: *)", clause(le(_SUM, _count(Const(1), when=lambda row: row["p"]))), id="star"
        ),
        pytest.param(
            "sum(x) <= count(when t.p: t.cap)",
            clause(le(_SUM, _count(Col("cap"), when=lambda row: row["p"]))),
            id="data",
        ),
        # A reducer inside it: row 4 is in no group, so its inner sum has no value.
        pytest.param(
            "sum(x) <= count(sum(x) by (t.g))", clause(le(_SUM, _count(reduce("sum", X, by=("g",))))), id="nested"
        ),
        pytest.param("count(x) * x <= 12", clause(le(4 * X, 12)), id="coefficient"),
        pytest.param(
            "x <= count(from previous to next: k) over (t.id)",
            clause(le(X, Range("count", previous(), next_(), K, _BY_ID))),
            id="range",
        ),
        # ReadPresence reads the `else` of a frame as it reads its payload: row 1's is k, which has a value there, and
        # rows 3 and 4 read past the end, where row 4's has none.
        pytest.param(
            "sum(x) <= count(at(2 next else k: x) over (t.id))",
            clause(le(_SUM, _count(At(next_(2), X, _BY_ID, fallback=K)))),
            id="else",
        ),
        # The whole clause is the count (CanonicalizeComparison): its 4 rows are above, at or below the bound.
        pytest.param("count(x) <= 3", clause(le(_count(X), 3)), id="alone_infeasible"),
        pytest.param("count(x) <= 4", clause(le(_count(X), 4)), id="alone"),
        pytest.param("4 <= count(x)", clause(ge(_count(X), 4)), id="alone_on_the_right"),
        pytest.param("count(x) - count(k) = 1", clause(eq(_count(X) - _count(K), 1)), id="alone_twice"),
        pytest.param("count(x) <> 4", clause(ne(_count(X), 4)), id="alone_not_equal_infeasible"),
        pytest.param("count(x) <> 3", clause(ne(_count(X), 3)), id="alone_not_equal"),
        pytest.param("count(x) < 5", clause(le(_count(X), 4)), id="alone_strict"),
        pytest.param("count(k) by (t.g) <= 1", clause(le(_count(K, by=("g",)), 1)), id="alone_by_infeasible"),
        pytest.param("when t.id > 2: count(k) <= 1", clause(le(_count(K), 1), when=lambda r: r["id"] > 2), id="when"),
    ],
)
def test_a_count_is_the_rows_with_a_value(decidb_cli, oracle_solver, constraint, scoped):
    model = AnrModel(_ROWS, _DECISIONS)
    clauses = [*_CAPS, scoped]
    optimum = model.solve(oracle_solver, clauses, _OBJECTIVE)
    if optimum.status == SolverStatus.INFEASIBLE:
        decidb_cli.assert_error(_sql(constraint), verdict=INFEASIBLE)
        return
    assert optimum.status == SolverStatus.OPTIMAL, optimum.status
    rows, columns = decidb_cli.execute(_sql(constraint), expect_warnings=model.warnings(clauses, _OBJECTIVE))
    reached = judge_language(model, [dict(zip(columns, row)) for row in rows], clauses, _OBJECTIVE)
    assert reached == pytest.approx(optimum.objective, abs=SOLVER)


@pytest.mark.parametrize(
    "constraint, kind, at, word",
    [
        # CheckCounts: the argument is judged as any body is, though only its NULLs are read.
        ("sum(x) <= count(greatest(x, 1))", "Not implemented Error", "greatest(x, 1)", "'greatest' over a decision"),
        (
            "x <= count(from first to last: x * x) over (t.id)",
            "Binder Error",
            "x * x",
            "squares or multiplies decisions inside a frame",
        ),
        ("sum(x) <= count(x, 1)", "Binder Error", "count(x, 1)", "has 2 arguments"),
        # A COUNT of data alone reads no decision, as any data clause.
        ("count(t.v) <= 9", "Binder Error", "count(t.v) <= 9", "reads no decision"),
    ],
)
def test_a_count_refuses_what_another_reducer_does(decidb_cli, constraint, kind, at, word):
    decidb_cli.assert_error_at(_sql(constraint), kind=kind, at=at, word=word)
