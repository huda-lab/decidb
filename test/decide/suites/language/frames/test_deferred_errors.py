"""Failures in computed frame values belong to the anchors that actually read them.

A frame is computed before its clause's instances are settled. A NULL ``per`` key can leave an anchor without an
instance, so its payload, fallback or range error must travel with the value until a surviving consumer reads it.

Cites: guide §5.6, guide §6.2, D5.
"""

import math

import pytest

from testkit.harness.output import assert_no_internal_leak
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
    le,
    next_,
    previous,
    reduce,
)
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.answer import judge_language
from testkit.oracle.tolerance import SOLVER
from suites.language.scope_cases import answer, scope_solver, table_rows  # noqa: F401 -- fixture

#: `sqrt(t.c)` as the oracle reads it: a negative value is a NaN, which raises wherever an instance reads it.
SQRT_C = Col(lambda row: math.sqrt(row["c"]) if row["c"] >= 0 else math.nan)
X = Var("x")


FRAME_ERRORS = [
    pytest.param(
        "at(previous: sqrt(t.c))",
        (-4.0, 9.0, 7.0),
        2,
        At(previous(), SQRT_C, Over("p")),
        "square root",
        id="point-payload",
    ),
    pytest.param(
        "at(next else sqrt(t.c): 4)",
        (4.0, 9.0, -1.0),
        3,
        At(next_(), Const(4), Over("p"), fallback=SQRT_C),
        "square root",
        id="point-fallback",
    ),
    pytest.param(
        "sum(from previous to previous: sqrt(t.c))",
        (-4.0, 9.0, 7.0),
        2,
        Range("sum", previous(), previous(), SQRT_C, Over("p")),
        "square root",
        id="range-payload",
    ),
    pytest.param(
        "sum(from next to next else sqrt(t.c): 4)",
        (4.0, 9.0, -1.0),
        3,
        Range("sum", next_(), next_(), Const(4), Over("p"), fallback=SQRT_C),
        "square root",
        id="range-fallback",
    ),
    pytest.param(
        "min(from previous to previous: t.c)",
        ("NaN", 9.0, 7.0),
        2,
        Range("min", previous(), previous(), Col("c"), Over("p")),
        "is NaN on some rows",
        id="range-fold",
    ),
]


def _query(frame, cells, failed_anchor, consumed):
    rows = ", ".join(
        f"({i}, 'a', {'1' if consumed or i != failed_anchor else 'NULL'}, {i}, '{value}'::DOUBLE)"
        for i, value in enumerate(cells, 1)
    )
    return f"""SET decide_direct_solve = 'off';
        SELECT id, x FROM (VALUES {rows}) t(id, g, k, p, c) DECIDE x(REAL)
        SUCH THAT x <= 100 AND per t.k: sum(x) by (t.g) <= {frame} over (t.p)
        MAXIMIZE sum(x) ORDER BY id"""


@pytest.mark.parametrize("frame,cells,failed_anchor,oracle_frame,error", FRAME_ERRORS)
def test_a_frame_failure_without_a_consuming_instance_is_deferred(
    decidb_cli, scope_solver, frame, cells, failed_anchor, oracle_frame, error
):
    """Only a NULL-key anchor reads the bad value; the remaining instance still enforces its good bound."""
    rows = table_rows(
        ("id", "g", "k", "p", "c"),
        [(i, "a", None if i == failed_anchor else 1, i, float(value)) for i, value in enumerate(cells, 1)],
    )
    clauses = [clause(le(X, 100)), clause(le(reduce("sum", X, by=("g",)), oracle_frame), per=("k",))]
    objective = Objective(ObjSense.MAXIMIZE, reduce("sum", X))
    model = AnrModel(rows, [Decision("x", var_type=VarType.CONTINUOUS)])
    expected = model.solve(scope_solver, clauses, objective)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    reached = judge_language(
        model, answer(decidb_cli, _query(frame, cells, failed_anchor, consumed=False)), clauses, objective
    )
    assert reached == pytest.approx(expected.objective, abs=SOLVER)


@pytest.mark.parametrize("frame,cells,failed_anchor,oracle_frame,error", FRAME_ERRORS)
def test_a_frame_failure_is_raised_when_an_instance_consumes_it(
    decidb_cli, frame, cells, failed_anchor, oracle_frame, error
):
    """The same anchor now has a class: deferral must preserve and report its original failure."""
    result = decidb_cli.execute_raw(_query(frame, cells, failed_anchor, consumed=True))
    assert error in result.stderr, result.stderr
    assert_no_internal_leak(result, "a consumed frame failure")
