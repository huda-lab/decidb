"""The scope suites' statements as constructors over the language oracle (``testkit/oracle/scoped.py``) and the
model that solves and judges them (``testkit/cases/scoped.py``).

Each constructor is checked by the instances, or the objective, the language oracle generates from its statement on
four rows: two in group ``a``, one in ``b`` and one whose group is NULL, which puts it in no class of a key on ``g``.
No test solves in Gurobi or reads the suite's oracle cache: a solve goes to a stand-in backend that returns one result.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from testkit.cases.scoped import ScopedModel, ScopeModel
from testkit.oracle.language import CONSTANT, GLOBAL, AnrModel, Column, Const, Decision, ScopeError
from testkit.oracle.model import ObjSense, RecordedModel, SolverResult, SolverStatus, SolveSettings
from testkit.oracle.recorder import RecordingSolver
from testkit.oracle.scoped import Nested, Objective, Reduce, RowClause, Scoped, ScopedObjective, SumClause, side

ROWS = [
    {"id": 1, "g": "a", "v": 2},
    {"id": 2, "g": "a", "v": 3},
    {"id": 3, "g": "b", "v": 4},
    {"id": 4, "g": None, "v": 5},
]
#: ``x`` per row, ``y`` per group (none on the NULL group's row), ``z`` one for the query.
DECISIONS = [Decision("x"), Decision("y", ("g",)), Decision("z", GLOBAL)]


def instances(clause) -> list[tuple[dict, str]]:
    """The instances the language oracle generates from ``clause``'s statement: (column or "" -> coefficient, sense),
    zero coefficients left out."""
    model = AnrModel(ROWS, DECISIONS)
    return [(_named(instance.form), instance.sense) for instance in model.instances(clause.statement())]


def objective_of(objective) -> dict:
    """The objective's one value, as ``instances`` names its columns."""
    return _named(AnrModel(ROWS, DECISIONS).objective_form(objective.statement()))


def _named(form: dict) -> dict:
    return {
        ((atom.name, atom.instance) if isinstance(atom, Column) else atom): coefficient
        for atom, coefficient in form.items()
        if coefficient != 0.0
    }


# ---------------------------------------------------------------------------
# The constructors
# ---------------------------------------------------------------------------


def test_a_reduce_reads_its_by_group_after_its_own_when_and_scales_by_its_factor():
    """``per g: 2 * sum(when id != 2: v * x) by (g) <= 10``: group a reads row 1 alone, group b row 3; the NULL
    group's row is in no class."""
    reduce = Reduce("sum", lambda r: {"x": r["v"]}, when=lambda r: r["id"] != 2, by=("g",), factor=lambda r: 2.0)
    clause = Scoped((reduce,), "<=", (lambda r: {CONSTANT: 10},), per=("g",))
    assert instances(clause) == [({("x", 0): 4.0, CONSTANT: -10.0}, "<="), ({("x", 2): 8.0, CONSTANT: -10.0}, "<=")]


def test_a_reduce_takes_one_value_per_class_of_its_own_per():
    """``per (): sum(per g: y) <= 1``: one ``y`` per group, where ``per row`` would count group a twice."""
    clause = Scoped((Reduce("sum", lambda r: {"y": 1}, per=("g",)),), "<=", (lambda r: {CONSTANT: 1},), per=GLOBAL)
    assert instances(clause) == [({("y", 0): 1.0, ("y", 1): 1.0, CONSTANT: -1.0}, "<=")]


def test_a_scoped_clause_keeps_the_rows_its_when_keeps_and_compares_with_0_without_a_right_side():
    clause = Scoped((lambda r: {"x": 1},), ">=", when=lambda r: r["v"] > 2)
    assert instances(clause) == [({("x", 1): 1.0}, ">="), ({("x", 2): 1.0}, ">="), ({("x", 3): 1.0}, ">=")]


def test_an_empty_side_is_the_constant_0():
    assert isinstance(side(()), Const) and side(()).value == 0.0
    assert isinstance(Scoped((lambda r: {"x": 1},), "<=").statement().body.rhs, Const)


def test_a_nested_objective_reduces_each_class_of_its_key_then_the_classes():
    """``sum(per g: max(v * x) by (g))`` at x = 1: max(2, 3) for group a, 4 for b; the NULL group is in no class."""
    objective = ScopedObjective(ObjSense.MAXIMIZE, (Nested("sum", ("g",), "max", lambda r: {"x": r["v"]}),))
    model = AnrModel(ROWS, DECISIONS)
    form = model.objective_form(objective.statement())
    assert model.evaluate(form, {column: 1.0 for column in model.columns()}) == 7.0


def test_a_scoped_objective_keeps_its_sense_and_the_rows_its_when_keeps():
    objective = ScopedObjective(ObjSense.MINIMIZE, (Reduce("sum", lambda r: {"x": 1}),), when=lambda r: r["g"] == "a")
    assert objective.statement().sense is ObjSense.MINIMIZE
    assert objective_of(objective) == {("x", 0): 1.0, ("x", 1): 1.0}


def test_a_row_clause_is_one_instance_per_row_and_none_where_a_decision_it_reads_has_no_value():
    clause = RowClause(lambda r: {"y": 1, "x": -1}, "<=", lambda r: r["v"])
    assert instances(clause) == [
        ({("y", 0): 1.0, ("x", 0): -1.0, CONSTANT: -2.0}, "<="),
        ({("y", 0): 1.0, ("x", 1): -1.0, CONSTANT: -3.0}, "<="),
        ({("y", 1): 1.0, ("x", 2): -1.0, CONSTANT: -4.0}, "<="),
    ]


def test_a_sum_clause_is_one_instance_over_every_row():
    clause = SumClause(lambda r: {"x": r["v"]}, ">=", 7)
    assert instances(clause) == [({("x", 0): 2.0, ("x", 1): 3.0, ("x", 2): 4.0, ("x", 3): 5.0, CONSTANT: -7.0}, ">=")]


def test_an_objective_sums_its_rows_and_counts_its_once_terms_once():
    assert objective_of(Objective(ObjSense.MAXIMIZE, lambda r: {"x": 1}, {"z": 3.0})) == {
        ("x", 0): 1.0,
        ("x", 1): 1.0,
        ("x", 2): 1.0,
        ("x", 3): 1.0,
        ("z", 0): 3.0,
    }
    assert objective_of(Objective(ObjSense.MAXIMIZE, once={"z": 2.0})) == {("z", 0): 2.0}


def test_statements_built_alike_are_equal_with_their_defaults():
    """The defaults are shared, as the scope oracle's are, so two statements built with them compare and hash
    equal."""
    body = lambda r: {"x": 1}  # noqa: E731
    assert Reduce("sum", body) == Reduce("sum", body) and hash(Reduce("sum", body)) == hash(Reduce("sum", body))
    assert Objective(ObjSense.MAXIMIZE) == Objective(ObjSense.MAXIMIZE)


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------


@dataclass
class Backend:
    """A stand-in solver: one result for every model, keeping the models it was given."""

    result: SolverResult
    name: str = "stand-in"
    digest: str = "stand-in"
    models: list = field(default_factory=list)

    def available(self) -> bool:
        return True

    def require(self) -> None:
        pass

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult:
        self.models.append(model)
        return self.result


def solver(status: SolverStatus = SolverStatus.OPTIMAL, objective: float | None = 5.0) -> RecordingSolver:
    values = {f"{name}#{i}": 0.0 for name, count in (("x", 4), ("y", 2), ("z", 1)) for i in range(count)}
    return RecordingSolver(Backend(SolverResult(status, objective, values)))


SUM_X_AT_MOST_2 = SumClause(lambda r: {"x": 1}, "<=", 2)
MAXIMIZE_X = Objective(ObjSense.MAXIMIZE, lambda r: {"x": 1})


def answer(xs: list[float]) -> list[dict]:
    """DeciDB's rows with ``x`` as given, ``y`` 0 where the row has one and ``z`` 0."""
    return [dict(row, x=x, y=None if row["g"] is None else 0, z=0) for row, x in zip(ROWS, xs)]


def test_the_model_has_the_language_oracles_rows_and_classes_and_counts_one_column_per_class():
    model = ScopeModel(ROWS, DECISIONS)
    assert model.rows == ROWS and list(model.decisions) == ["x", "y", "z"]
    assert model.classes == {"x": [0, 1, 2, 3], "y": [0, 0, 1, None], "z": [0, 0, 0, 0]}
    assert [model.class_count(name) for name in ("x", "y", "z")] == [4, 2, 1]
    assert model.column_count() == 7


def test_solve_returns_the_optimum_with_the_objectives_constant():
    """The backend's objective is 5; the objective's constant 4 is added, as the language oracle's solve adds it."""
    objective = ScopedObjective(ObjSense.MAXIMIZE, (lambda r: {CONSTANT: 4.0}, Reduce("sum", lambda r: {"x": 1})))
    oracle = solver()
    assert ScopedModel(ROWS, DECISIONS).solve(oracle, [SUM_X_AT_MOST_2], objective) == 9.0
    (model,) = oracle._backend.models
    assert len(model.variables) == 7 and len(model.constraints) == 1


def test_solve_fails_on_a_model_that_is_not_optimal():
    with pytest.raises(AssertionError, match="oracle model is not optimal: .*INFEASIBLE"):
        ScopeModel(ROWS, DECISIONS).solve(solver(SolverStatus.INFEASIBLE, None), [SUM_X_AT_MOST_2], MAXIMIZE_X)


def test_judge_returns_the_objective_an_answer_reaches_and_fails_one_that_breaks_a_clause():
    model = ScopeModel(ROWS, DECISIONS)
    assert model.judge(answer([1, 1, 0, 0]), [SUM_X_AT_MOST_2], MAXIMIZE_X) == 2.0
    with pytest.raises(AssertionError, match="a generated clause is violated"):
        model.judge(answer([1, 1, 1, 0]), [SUM_X_AT_MOST_2], MAXIMIZE_X)


def test_the_scoped_model_solves_and_judges_scoped_clauses():
    clauses = [Scoped((Reduce("sum", lambda r: {"x": 1}),), "<=", (lambda r: {CONSTANT: 2},), per=GLOBAL)]
    objective = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", lambda r: {"x": 1}),))
    model = ScopedModel(ROWS, DECISIONS)
    assert model.solve_scoped(solver(), clauses, objective) == 5.0
    assert model.judge_scoped(answer([0, 1, 0, 1]), clauses, objective) == 2.0
    with pytest.raises(AssertionError, match="a generated clause is violated"):
        model.judge_scoped(answer([1, 1, 1, 0]), clauses, objective)


#: An objective whose tuple term takes one value per row: it would be produced more than once.
VARYING = ScopedObjective(ObjSense.MAXIMIZE, (lambda r: {CONSTANT: r["v"]},))


def test_check_raises_the_languages_error_for_an_objective_produced_more_than_once():
    model = ScopedModel(ROWS, DECISIONS)
    with pytest.raises(ScopeError, match="would be produced more than once") as raised:
        model.check([SUM_X_AT_MOST_2], VARYING)
    assert raised.value.kind == "objective_variants"


def test_check_passes_without_an_objective_and_with_one_produced_once():
    model = ScopedModel(ROWS, DECISIONS)
    assert model.check([SUM_X_AT_MOST_2]) is None
    assert model.check([SUM_X_AT_MOST_2], ScopedObjective(ObjSense.MAXIMIZE, (lambda r: {CONSTANT: 1.0},))) is None


def test_solve_raises_the_languages_error_before_it_solves():
    oracle = solver()
    with pytest.raises(ScopeError) as raised:
        ScopedModel(ROWS, DECISIONS).solve_scoped(oracle, [SUM_X_AT_MOST_2], VARYING)
    assert raised.value.kind == "objective_variants" and oracle._backend.models == []
