"""Self-checks of the ANR reference evaluator, ``testkit/oracle/language.py``, which every ANR suite
judges against.

Two independent readings must agree with it:

1. **The deck and the rulings, by hand.** Every ``suites.language.cases.Case`` pins the instances
   the deck or a ruling computes by hand, its optimum, or the error its data raises.
2. **Exhaustive enumeration** over small domains: the solved model (pick and sign
   indicators, strict stepping) and the numeric reading of the same instances find the
   same optimum.
"""

import pytest

from suites.language.cases import (
    CASES,
    F1_MAX,
    F5_OFFSET,
    F5_OFFSET_FIRST_ROW,
    F5_WEEKLY,
    F5_WEEKLY_ROW,
)
from testkit.oracle.language import (
    CONSTANT,
    FIRST,
    LAST,
    PER_ROW,
    AnrModel,
    At,
    Col,
    Column,
    Const,
    Decision,
    Extremum,
    Over,
    Range,
    ScopeError,
    Unsupported,
    Var,
    clause,
    le,
    previous,
    reduce,
)
from suites.language.scope_cases import scope_solver, table_rows  # noqa: F401 -- fixture
from testkit.oracle.model import SolverStatus
from testkit.oracle.tolerance import SOLVER

X = Var("x")


def _named(cases):
    return [pytest.param(case, id=case.name) for case in cases]


# ---------------------------------------------------------------------------
# 1. The deck and the rulings, by hand
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", _named(c for c in CASES if c.instances))
def test_generated_instances(case):
    model = case.model()
    for index, expected in case.instances.items():
        generated = tuple(model.render(instance) for instance in model.instances(case.clauses[index]))
        assert generated == expected, f"clause {index} of {case.name} ({case.source})"


@pytest.mark.parametrize("case", _named(c for c in CASES if c.optimum is not None and not c.error))
def test_optimum(case, scope_solver):
    solution = case.model().solve(scope_solver, case.clauses, case.objective)
    assert solution.status == SolverStatus.OPTIMAL, f"{case.name}: {solution.status}"
    assert solution.objective == pytest.approx(case.optimum, abs=SOLVER)


@pytest.mark.parametrize("case", _named(c for c in CASES if c.status != SolverStatus.OPTIMAL))
def test_status(case, scope_solver):
    assert case.model().solve(scope_solver, case.clauses, case.objective).status == case.status


def _one_per_kind(cases):
    """The first case of each error kind: the oracle raises each kind from one place."""
    first = {}
    for case in cases:
        first.setdefault(case.error, case)
    return list(first.values())


@pytest.mark.parametrize("case", _named(_one_per_kind(c for c in CASES if c.error)))
def test_error(case, scope_solver):
    model = case.model()
    if case.error == "conversion":
        with pytest.raises(ValueError):
            model.solve(scope_solver, case.clauses, case.objective)
        return
    with pytest.raises(ScopeError) as raised:
        model.solve(scope_solver, case.clauses, case.objective)
    assert raised.value.kind == case.error


def test_a_nested_extremum_is_one_helper_shared_by_its_consumers():
    """Deck p. 115: x_{1,2} and x_{5,6} are two columns; the two West instances read the
    same x_{5,6}. Deck p. 112: the singleton group c2 is x3 itself, no helper."""
    model = F1_MAX.model()
    generated = model.instances(F1_MAX.clauses[1])
    extrema = [{atom for atom in instance.form if isinstance(atom, Extremum)} for instance in generated]
    assert len(set().union(*extrema)) == 2
    assert extrema[1] == extrema[2]
    assert Column("ship", 2) in generated[1].form


def test_an_anchor_free_range_collapses_to_one_row():
    model = F5_WEEKLY.model()
    generated = model.instances(F5_WEEKLY.clauses[1])
    assert len(generated) == 28
    assert {model.render(instance) for instance in generated} == {F5_WEEKLY_ROW}
    assert len({instance.frozen() for instance in generated}) == 1


def test_a_relative_range_samples_from_its_anchor():
    """From day 1, ``from 2 next to last every 7`` reads days 3, 10, 17, 24; days 27 and
    28 request nothing (their start lies past the last day) and are skipped."""
    model = F5_OFFSET.model()
    generated = model.instances(F5_OFFSET.clauses[1])
    assert model.render(generated[0]) == F5_OFFSET_FIRST_ROW
    assert len(generated) == 26


def test_offsets_and_strides_are_read_at_the_anchor():
    """D77: 0 is the anchor's own position, a negative offset goes the other way, NULL names no
    position whatever the `else`, and a stride is a positive whole number."""
    rows = [{"t": t, "k": k, "v": 10 * t} for t, k in ((1, 1), (2, 0), (3, -1), (4, None))]
    model = AnrModel(rows, [])
    over = Over("t")
    frame = At(previous(Col("k")), Col("v"), over, fallback=Const(5))
    read = [form for _, form in model._scope_values(frame, None, PER_ROW, range(4))]
    assert read == [{CONSTANT: 5.0}, {CONSTANT: 20.0}, {CONSTANT: 40.0}]
    for bad in (0, -1):
        with pytest.raises(Unsupported, match="positive whole number"):
            model._scope_values(Range("sum", FIRST, LAST, Col("v"), over, every=bad), None, PER_ROW, range(4))


def test_a_reducer_is_evaluated_once_per_group():
    """Every row of a group reads one value (`_reducer`'s memo), so the reads of the data grow with the rows and not
    with their square; a second group and a second reducer have values of their own."""

    def reads_and_forms(n):
        reads = []
        cost = Col(lambda row: reads.append(row["id"]) or float(row["id"]))
        model = AnrModel([{"id": i, "g": i % 2} for i in range(n)], [Decision("x")])
        body = le(X + reduce("sum", cost * X, by=("g",)), reduce("max", Col("id"), by=("g",)))
        return reads, [instance.form for instance in model.instances(clause(body))]

    few, _ = reads_and_forms(4)
    many, forms = reads_and_forms(8)
    assert len(many) == 2 * len(few)
    for i, form in enumerate(forms):
        expected = {Column("x", j): float(j) for j in range(i % 2, 8, 2)}
        expected[Column("x", i)] += 1.0
        assert {a: c for a, c in form.items() if a != CONSTANT and c != 0.0} == {
            a: c for a, c in expected.items() if c != 0.0
        }
        assert form[CONSTANT] == -(6.0 + i % 2)


def test_the_refused_constructs_have_no_answer():
    """D80: a reducer inside a frame payload, a product of decisions."""
    rows = table_rows(("id", "period"), ((1, 1), (2, 2)))
    model = AnrModel(rows, [Decision("x"), Decision("y")])
    over = Over("period")
    refused = (
        le(X, At(previous(), reduce("sum", X), over)),
        le(X * Var("y"), 3),
    )
    for body in refused:
        with pytest.raises(Unsupported):
            model.instances(clause(body))


# ---------------------------------------------------------------------------
# 2. Exhaustive enumeration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", _named(c for c in CASES if c.domains))
def test_enumeration_agrees_with_the_solved_model(case, scope_solver):
    model = case.model()
    solved = model.solve(scope_solver, case.clauses, case.objective)
    exhaustive = model.brute_force(case.clauses, case.objective, case.domains)
    assert exhaustive.status == solved.status
    if solved.status == SolverStatus.OPTIMAL:
        assert exhaustive.objective == pytest.approx(solved.objective, abs=SOLVER)
        assert model.feasible(model.generate(case.clauses), solved.values)
