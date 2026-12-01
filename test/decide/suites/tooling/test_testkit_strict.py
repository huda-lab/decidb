"""The strict branch of ``compare_solutions`` inside ``strictly()`` (``testkit/judge/strict.py``), the context every
test runs in (``conftest.py``), and the solves ``observe_solves()`` hears (``testkit/oracle/recorder.py``).

No test runs the binary or Gurobi: each builds an oracle model over a stand-in backend and checks what a function
returns or raises.
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass
from functools import partial

import pytest

from testkit.judge import strict
from testkit.judge.alignment import by_data, unaligned
from testkit.judge.answer import Answer, Check, JudgeFailure, compare_solutions, judge, judge_against_oracle
from testkit.judge.reference import recorded, set_completion_backend
from testkit.oracle.cache import ResultCache
from testkit.oracle.model import ObjSense, RecordedModel, SolverResult, SolverStatus, SolveSettings, VarType
from testkit.oracle.recorder import RecordingSolver, observe_solves
from testkit.oracle.tolerance import Abs


def a_strict_judgment():
    result = SolverResult(SolverStatus.OPTIMAL, 1.0, {})
    judge(
        Answer.of([], []),
        recorded(result),
        unaligned("t", decisions_printed=True),
        origin="strict",
        objective_tolerance=Abs(0.0),
        checks=frozenset(),
    )


# --------------------------------------------------------------------------- the strict branch


@dataclass
class Backend:
    """A stand-in solver: one result for every model, counting its solves."""

    result: SolverResult
    usable: bool = True
    name: str = "stand-in"
    digest: str = "stand-in"
    solved: int = 0

    def available(self) -> bool:
        return self.usable

    def require(self) -> None:
        pass

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult:
        self.solved += 1
        return self.result


def knapsack(cache: ResultCache | None = None) -> tuple[RecordingSolver, SolverResult]:
    """TEST-20's knapsack: x_0 weighs 4 and x_1 weighs 5, each worth 5, under SUM(x * w) <= 4: the optimum is 5, at
    x_0 = 1 alone."""
    oracle = RecordingSolver(Backend(SolverResult(SolverStatus.OPTIMAL, 5.0, {"x_0": 1.0, "x_1": 0.0})), cache=cache)
    oracle.create_model("knapsack")
    oracle.add_variable("x_0", VarType.BINARY)
    oracle.add_variable("x_1", VarType.BINARY)
    oracle.add_constraint({"x_0": 4.0, "x_1": 5.0}, "<=", 4.0, name="weight")
    oracle.set_objective({"x_0": 5.0, "x_1": 5.0}, ObjSense.MAXIMIZE)
    return oracle, oracle.solve()


DATA = [("a", 4, 5), ("b", 5, 5)]


def compared(rows, result):
    return compare_solutions(rows, ["item", "w", "v", "x"], result, DATA, ["x"], coeff_fn=lambda row: {"x": row[2]})


def test_a_weight_over_the_capacity_at_the_optimal_value_fails():
    """The wrong answer reaches the optimum, 5, so only the strict branch's constraint check catches it."""
    wrong = [("a", 4, 5, 0), ("b", 5, 5, 1)]
    with strict.strictly() as state:
        _, result = knapsack()
        with pytest.raises(JudgeFailure, match="^constraint: DeciDB's answer breaks the oracle's 'weight'"):
            compared(wrong, result)
    assert [j.verdict.origin for j in state.judgments] == ["compare_solutions", "strict"]


def test_the_right_answer_passes():
    right = [("a", 4, 5, 1), ("b", 5, 5, 0)]
    with strict.strictly() as state:
        _, result = knapsack()
        assert compared(right, result).status == "identical"
    (judgment,) = [j for j in state.judgments if j.verdict.origin == "strict"]
    assert judgment.verdict.findings == () and judgment.verdict.reached == 5.0


def test_every_test_runs_inside_strictly():
    assert strict.current() is not None


def test_compare_solutions_outside_strictly_raises():
    _, result = knapsack()
    with pytest.raises(RuntimeError, match="runs inside strictly"):
        contextvars.Context().run(compared, [("a", 4, 5, 1), ("b", 5, 5, 0)], result)


def test_a_check_the_judge_cannot_decide_fails():
    """A helper variable the answer does not print needs a completion; with no completion backend the judgment cannot
    decide it, and an undecided judgment fails rather than passes."""
    oracle = RecordingSolver(Backend(SolverResult(SolverStatus.OPTIMAL, 5.0, {"x_0": 1.0, "x_1": 0.0, "h": 0.0})))
    oracle.create_model("knapsack_with_a_helper")
    oracle.add_variable("x_0", VarType.BINARY)
    oracle.add_variable("x_1", VarType.BINARY)
    oracle.add_variable("h", VarType.BINARY)
    oracle.add_constraint({"x_0": 4.0, "x_1": 5.0, "h": 1.0}, "<=", 5.0, name="weight")
    oracle.set_objective({"x_0": 5.0, "x_1": 5.0}, ObjSense.MAXIMIZE)
    result = oracle.solve()
    set_completion_backend(Backend(result, usable=False))
    try:
        with pytest.raises(JudgeFailure, match="^completion: the judge could not decide: completion"):
            compared([("a", 4, 5, 1), ("b", 5, 5, 0)], result)
    finally:
        set_completion_backend(None)


def test_a_result_no_observed_solve_returned_has_no_recorded_model():
    with strict.strictly():
        knapsack()
        stand_in = SolverResult(SolverStatus.OPTIMAL, 5.0, {"x_0": 1.0, "x_1": 0.0})
        with pytest.raises(JudgeFailure, match="no recorded model") as failure:
            compared([("a", 4, 5, 1), ("b", 5, 5, 0)], stand_in)
    assert failure.value.verdict.failed(Check.ALIGN)


@pytest.mark.parametrize(
    ("x", "objective", "check"),
    [
        ((0, 0), False, None),
        ((1, 1), False, Check.CONSTRAINT),
        ((0, 0), True, Check.OPTIMUM),
    ],
    ids=["not-proven-feasible", "not-proven-over-the-capacity", "proven-short-of-the-optimum"],
)
def test_judge_against_oracle_judges_an_answer_not_proven_optimal_on_every_constraint_alone(x, objective, check):
    """A SUBOPTIMAL answer is judged with ``objective=False``: x = (0, 0) reaches 0, short of the optimum 5, and
    passes there, where an answer proven optimal fails; x = (1, 1) weighs 9 over the capacity 4 and fails."""
    rows = [(item, w, v, value) for (item, w, v), value in zip(DATA, x)]
    with strict.strictly():
        _, result = knapsack()
        judging = partial(judge_against_oracle, rows, ["item", "w", "v", "x"], result, by_data(DATA, ["x"]))
        if check is None:
            assert judging(objective=objective).reached == 0.0
        else:
            with pytest.raises(JudgeFailure, match=f"^{check}: ") as failure:
                judging(objective=objective, restated_objective=0.0 if objective else None)
            assert failure.value.enforced[0].check is check


@pytest.mark.parametrize(
    ("sql", "rounded"),
    [
        ("SELECT ROUND(x, 2) AS x FROM t DECIDE x IS BOOLEAN", {"x": 2}),
        ("SELECT round(x,3) shown FROM t DECIDE x", {"shown": 3}),
        ("SELECT ROUND(x, 1) FROM t DECIDE x", {"x": 1}),
        ("SELECT ROUND(x, 2) AS x FROM t", {}),
    ],
    ids=["as", "without-as", "no-alias", "not-decide"],
)
def test_rounding_is_read_from_the_decide_sql(sql, rounded):
    assert strict.rounded_columns([sql]) == rounded


@pytest.mark.parametrize(
    ("printed", "checks"),
    [(True, []), (False, [Check.WHOLE, Check.WHOLE, Check.BOUND])],
    ids=["rounded", "not-rounded"],
)
def test_strictly_hears_each_query_and_judges_a_rounded_column_by_its_interval(printed, checks):
    """x printed to 0 places as 1.4 and -0.4 stands for [0.9, 1.9] and [-0.9, 0.1]: each holds its binary's value."""
    from testkit.harness import process

    sql = "SELECT item, w, v, ROUND(x, 0) AS x FROM t DECIDE x IS BOOLEAN"
    rows = [("a", 4, 5, 1.4), ("b", 5, 5, -0.4)]
    with strict.strictly() as state:
        assert state.query in process._LISTENERS
        if printed:
            state.query(None, sql, None)
        _, result = knapsack()
        if checks:
            with pytest.raises(JudgeFailure, match="^whole: "):
                compared(rows, result)
        else:
            assert compared(rows, result).status == "optimal"
    assert state.query not in process._LISTENERS
    a_strict_judgment()
    (judgment,) = [j for j in state.judgments if j.verdict.origin == "strict"]
    assert (
        judgment.answer.rounded == ({"x": 0} if printed else {})
        and [f.check for f in judgment.verdict.findings] == checks
    )


# --------------------------------------------------------------------------- observing solves


def test_observe_solves_hears_a_miss_and_a_hit_and_changes_neither_key_nor_entry():
    outside = ResultCache()
    knapsack(outside)
    inside = ResultCache()
    with observe_solves() as observed:
        oracle, first = knapsack(inside)
        second = oracle.solve()
    assert [solve.result for solve in observed] == [first, second]
    assert observed[0].result is first and observed[1].result is second
    assert observed[0].model.name == "knapsack" and observed[1].settings == SolveSettings(time_limit=60.0)
    assert inside.keys() == outside.keys() and inside._entries == outside._entries
    oracle.solve()
    assert len(observed) == 2
    with observe_solves() as again:
        pass
    assert again == []
