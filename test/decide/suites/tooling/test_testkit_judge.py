"""The suite's named tolerances and their forms (``testkit/oracle/tolerance.py``); a recorded model read at an
answer's values, the copy of it that fixes the answer's variables and the edits that change it in one stated way
(``testkit/oracle/evaluate.py``); and the one judge of an answer (``testkit/judge/answer.py``), its alignments
(``alignment.py``), its references (``reference.py``), the mutants of its references (``mutants.py``) and their
listener (``testkit/plugins/judge_mutants.py``), and the cross-backend invariant (``invariants.py``).

No test reads the suite's oracle cache: each builds a small ``RecordedModel``, a language model or a domain and checks
what a function returns. A completion solves through a fake backend each test installs, but for one test that solves
in gurobipy and skips without it. One test runs the binary on an in-memory database, in a process of its own that
writes no suite-log record, to read the DeciDB setting that ``L0`` mirrors.
"""

from __future__ import annotations

import math
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

import pytest

from testkit.judge.alignment import Alignment, Placed, Placement, by_data, by_template, combine, mapped, unaligned
from testkit.judge.alignment import printed_decisions
from testkit.judge.answer import (
    Answer,
    Cell,
    Check,
    JudgeFailure,
    Judgment,
    Verdict,
    add_judgment_listener,
    assess,
    compare_solutions,
    judge,
    judge_assignment,
    judge_language,
    judge_rows,
    remove_judgment_listener,
)
from testkit.judge.invariants import assert_backends_agree
from testkit.judge import mutants as mutants_module
from testkit.judge.mutants import FACTOR, assess_mutant, mutants
from testkit.plugins import judge_mutants
from testkit.judge.reference import (
    KAPPA,
    Domain,
    assignment,
    completion_backend,
    domain_findings,
    enumerated,
    language,
    model_with_decision,
    prefix_findings,
    read_cells,
    recorded,
    set_completion_backend,
)
from testkit.oracle import tolerance
from testkit.oracle.evaluate import (
    RowCheck,
    audit_fixed_copy,
    evaluate,
    fixed_copy,
    with_bound,
    with_flipped_objective,
    with_flipped_sense,
    without_row,
)
from testkit.oracle.language import AnrModel, Objective
from testkit.oracle.model import (
    Coefficients,
    Constraint,
    IndicatorConstraint,
    LinearConstraint,
    LinearObjective,
    ModelObjective,
    ObjSense,
    QuadraticConstraint,
    QuadraticObjective,
    RecordedModel,
    SolverResult,
    SolverStatus,
    SolveSettings,
    Variable,
    VarType,
)
from testkit.oracle.recorder import RecordingSolver
from testkit.oracle.solvers.gurobi import GurobiBackend
from testkit.oracle.tolerance import QUADRATIC, SOLVER, TWO_GAPS, Abs, Rel, Scaled, holds

#: Every number the module names, at the value its reason gives; a renamed check reads exactly its old literal.
NAMED = {
    "ULP": 1e-12,
    "FLOAT": 1e-9,
    "SOLVER": 1e-6,
    "ORACLE_INTEGRALITY": 1e-5,
    "ORACLE_GAP": 1e-4,
    "QUADRATIC": 1e-3,
    "SQUARE": 5e-2,
    "WHOLE": 0.5,
    "BIG_M": 1.0,
    "L0": 1e-4,
    "N1_BALL": 1e-7,
    "N1_DIRECT_BALL": 1e-14,
    "N1_OBJECTIVE": 5e-6,
    "R4_OBJECTIVE": 5e-6,
    "A2_SUBNORMAL": 1e-215,
    "N1_SOLVER": 2e-3,
}

#: The six senses ``holds`` knows.
SENSES = ("<=", ">=", "=", "<", ">", "<>")

#: A room whose edges are exact in binary, so a difference can sit on one exactly.
EDGE = 0.25
PAST = math.nextafter(EDGE, math.inf)

#: The half-width of a value printed to 4 places.
FOUR_PLACES = 0.5 * 10**-4


def var(name: str, var_type: VarType = VarType.CONTINUOUS, lb: float = 0.0, ub: float | None = None) -> Variable:
    return Variable(name=name, var_type=var_type, lb=lb, ub=ub)


def le(terms: Coefficients, rhs: float, label: str = "") -> LinearConstraint:
    return LinearConstraint(terms=terms, sense="<=", rhs=rhs, label=label)


def model(
    variables: Sequence[Variable], constraints: Sequence[Constraint] = (), objective: ModelObjective | None = None
) -> RecordedModel:
    return RecordedModel(name="m", variables=tuple(variables), constraints=tuple(constraints), objective=objective)


# --------------------------------------------------------------------------- the names


@pytest.mark.parametrize(("name", "value"), list(NAMED.items()), ids=list(NAMED))
def test_each_name_is_the_number_its_reason_gives(name, value):
    named = getattr(tolerance, name)
    assert type(named) is float
    assert named == value


@pytest.mark.parametrize("expected", [0.0, 1.0, 4.0, 5.0, 6.0, -1e7, 9.62e6])
def test_two_gaps_is_the_room_test_keyed_decisions_states(expected):
    # suites/language/declarations/test_keyed_decisions.py writes it by hand: max(1e-3, 2e-4 * |objective|).
    assert TWO_GAPS.room(expected) == max(1e-3, 2e-4 * abs(expected))


def test_l0_mirrors_the_default_of_decide_l0_tolerance(decidb_exe_path):
    # A process of its own, on an in-memory database: no suite-log record.
    done = subprocess.run(
        [decidb_exe_path, ":memory:", "-noheader", "-list", "-c", "SELECT current_setting('decide_l0_tolerance')"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert float(done.stdout) == tolerance.L0


# --------------------------------------------------------------------------- the forms


@pytest.mark.parametrize("expected", [0.0, -5.0, 1e9])
def test_abs_has_one_room_whatever_the_expected_value(expected):
    assert Abs(1e-4).room(expected) == 1e-4


@pytest.mark.parametrize(("expected", "room"), [(0.5, 1e-6), (-3.0, 1e-6 * 3.0)], ids=["below-1", "beyond-1"])
def test_scaled_is_absolute_below_1_and_relative_beyond(expected, room):
    assert Scaled(1e-6).room(expected) == room


@pytest.mark.parametrize(
    ("form", "expected", "room"),
    [(Rel(1e-6, 1e-12), 0.0, 1e-12), (Rel(1e-6, 1e-12), -2.0, 1e-6 * 2.0), (Rel(1e-3), 0.0, 0.0)],
    ids=["floor", "relative", "no-floor"],
)
def test_rel_is_relative_with_its_floor_below(form, expected, room):
    assert form.room(expected) == room


@pytest.mark.parametrize(
    ("form", "expected", "actual"),
    [
        (Abs(EDGE), 1.0, 1.0 + EDGE),
        (Scaled(EDGE), 0.5, 0.5 + EDGE),
        (Scaled(2**-10), 4.0, 4.0 + 2**-8),
        (Rel(2**-10, EDGE), 0.0, -EDGE),
        (Rel(2**-10, EDGE), 1024.0, 1025.0),
    ],
    ids=["abs", "scaled-below-1", "scaled-beyond-1", "rel-floor", "rel-relative"],
)
def test_a_form_holds_on_its_room_and_not_one_float_beyond(form, expected, actual):
    assert form.holds(actual, expected)
    beyond = math.nextafter(actual, math.copysign(math.inf, actual - expected))
    assert not form.holds(beyond, expected)


def grid(expected: float, room: float) -> list[float]:
    """Values around ``expected``: on it, inside its room, on each edge, one float past each edge, and beyond."""
    edges = [expected - room, expected + room]
    past = [math.nextafter(edges[0], -math.inf), math.nextafter(edges[1], math.inf)]
    return [expected, expected + room / 2, *edges, *past, expected - 2 * room, expected + 2 * room]


@pytest.mark.parametrize("expected", [0.0, 0.75, -3.0, 9.62e6])
@pytest.mark.parametrize("value", [EDGE, 1e-6, 1e-4])
def test_abs_and_scaled_are_the_checks_the_suite_writes_by_hand(expected, value):
    for actual in grid(expected, value * max(1.0, abs(expected))):
        assert Abs(value).holds(actual, expected) == (abs(actual - expected) <= value)
        assert Scaled(value).holds(actual, expected) == (abs(actual - expected) <= value * max(1.0, abs(expected)))


@pytest.mark.parametrize("expected", [0.0, 0.75, -3.0, 9.62e6])
@pytest.mark.parametrize(("rel", "floor"), [(1e-6, 1e-12), (2**-10, EDGE), (1e-4, 0.0)])
def test_rel_is_pytest_approx_with_rel_and_abs(expected, rel, floor):
    for actual in grid(expected, max(rel * abs(expected), floor)):
        assert Rel(rel, floor).holds(actual, expected) == (actual == pytest.approx(expected, rel=rel, abs=floor))


# --------------------------------------------------------------------------- holds


@pytest.mark.parametrize(
    ("sense", "difference", "held"),
    [
        ("<=", EDGE, True),
        ("<=", PAST, False),
        (">=", -EDGE, True),
        (">=", -PAST, False),
        ("=", EDGE, True),
        ("=", -EDGE, True),
        ("=", PAST, False),
        ("=", -PAST, False),
        ("<", -PAST, True),
        ("<", -EDGE, False),
        (">", PAST, True),
        (">", EDGE, False),
        ("<>", PAST, True),
        ("<>", -PAST, True),
        ("<>", EDGE, False),
        ("<>", -EDGE, False),
    ],
)
def test_holds_allows_the_room_and_a_strict_sense_must_clear_it(sense, difference, held):
    assert holds(difference, sense, EDGE) is held


def test_holds_refuses_a_sense_it_does_not_know():
    with pytest.raises(ValueError, match=r"^unknown sense: '=='$"):
        holds(0.0, "==", EDGE)


@pytest.mark.parametrize("sense", SENSES)
def test_holds_at_solver_is_the_language_oracles_rule(sense):
    differences = grid(0.0, SOLVER) + [-1.0, 1.0, math.nextafter(0.0, 1.0)]
    for difference in differences:
        assert holds(difference, sense, SOLVER) == AnrModel.holds(difference, sense), difference


# --------------------------------------------------------------------------- evaluate: rows


def test_a_linear_row_has_its_two_sides_and_a_room_of_solver_times_its_scale():
    found = evaluate(model([var("x"), var("y")], [le(((0, 1.0), (1, 2.0)), 10.0, "cap")]), {"x": 2.0, "y": 3.0}, {})
    assert found.rows == (RowCheck(index=0, label="cap", lhs=8.0, sense="<=", rhs=10.0, scale=10.0, room=SOLVER * 10),)
    assert found.pending == ()
    assert found.rows[0].holds()


def test_a_row_without_a_label_is_named_by_its_position():
    found = evaluate(model([var("x")], [le(((0, 1.0),), 5.0, "first"), le(((0, 1.0),), 5.0)]), {"x": 1.0}, {})
    assert [row.label for row in found.rows] == ["first", "row 1"]


@pytest.mark.parametrize(
    ("terms", "rhs", "scale"),
    [(((0, 0.25),), 0.5, 1.0), (((0, 1.0),), -40.0, 40.0), (((0, 100.0), (1, -100.0)), 0.0, 700.0)],
    ids=["one", "right-hand-side", "terms"],
)
def test_a_rows_scale_is_the_largest_of_1_its_right_hand_side_and_its_terms(terms, rhs, scale):
    found = evaluate(model([var("x"), var("y")], [le(terms, rhs)]), {"x": 3.0, "y": 4.0}, {})
    assert found.rows[0].scale == scale
    assert found.rows[0].room == SOLVER * scale


@pytest.mark.parametrize(("value", "held"), [(1.0 + 5e-7, True), (1.0 + 2e-6, False)], ids=["inside", "beyond"])
def test_a_row_holds_within_its_room(value, held):
    assert evaluate(model([var("x")], [le(((0, 1.0),), 1.0)]), {"x": value}, {}).rows[0].holds() is held


@pytest.mark.parametrize(
    ("quadratic", "lhs", "room"),
    [(((0, 1, 2.0),), 5.0, QUADRATIC * 10), ((), 1.0, SOLVER * 10)],
    ids=["quadratic-term", "no-quadratic-term"],
)
def test_a_row_with_a_quadratic_term_scales_its_room_by_quadratic(quadratic, lhs, room):
    row = QuadraticConstraint(linear=((0, 1.0),), quadratic=quadratic, sense="<=", rhs=10.0)
    found = evaluate(model([var("x"), var("y")], [row]), {"x": 1.0, "y": 2.0}, {})
    assert (found.rows[0].lhs, found.rows[0].room) == (lhs, room)


def test_a_row_that_reads_a_variable_without_a_value_is_pending():
    found = evaluate(
        model([var("x"), var("helper")], [le(((0, 1.0),), 5.0), le(((0, 1.0), (1, 1.0)), 5.0)]), {"x": 1}, {}
    )
    assert [row.index for row in found.rows] == [0]
    assert found.pending == (1,)


def test_a_name_two_variables_share_gives_its_value_to_the_newer():
    variables = [var("x"), var("x"), var("y")]
    rows = [le(((0, 1.0),), 5.0), le(((1, 1.0), (2, 1.0)), 5.0)]
    found = evaluate(model(variables, rows), {"x": 2.0, "y": 1.0}, {})
    assert found.pending == (0,)
    assert [(row.index, row.lhs) for row in found.rows] == [(1, 3.0)]


# --------------------------------------------------------------------------- evaluate: indicator rows


def indicator_model(value: bool) -> RecordedModel:
    """z BINARY, x and a helper; row 0: z = value ⇒ x <= 3; row 1: z = value ⇒ x + helper <= 3."""
    rows = [
        IndicatorConstraint(indicator=0, value=value, terms=((1, 1.0),), sense="<=", rhs=3.0),
        IndicatorConstraint(indicator=0, value=value, terms=((1, 1.0), (2, 1.0)), sense="<=", rhs=3.0),
    ]
    return model([var("z", VarType.BINARY), var("x"), var("helper")], rows)


@pytest.mark.parametrize(
    ("value", "z", "bound"),
    [(True, 1.0 - 5e-7, True), (True, 0.0, False), (False, SOLVER, True), (False, math.nextafter(SOLVER, 1.0), False)],
    ids=["on-within-solver", "off", "on-at-solver", "off-past-solver"],
)
def test_an_indicator_row_binds_when_its_indicator_is_at_its_value(value, z, bound):
    found = evaluate(indicator_model(value), {"z": z, "x": 5.0}, {})
    assert [row.index for row in found.rows] == ([0] if bound else [])
    assert found.pending == (1,)
    assert all(not row.holds() for row in found.rows)


def test_an_indicator_row_whose_indicator_has_no_value_is_pending():
    found = evaluate(indicator_model(True), {"x": 5.0, "helper": 0.0}, {})
    assert (found.rows, found.pending) == ((), (0, 1))


# --------------------------------------------------------------------------- evaluate: the objective


@pytest.mark.parametrize(
    ("objective", "value"),
    [
        (LinearObjective(terms=((0, 2.0), (1, -1.0)), sense=ObjSense.MAXIMIZE), 2.0),
        (QuadraticObjective(linear=((0, 1.0),), quadratic=((0, 1, 0.5),), sense=ObjSense.MINIMIZE, constant=7.0), 11.0),
        (None, 0.0),
    ],
    ids=["linear", "quadratic-with-constant", "none"],
)
def test_the_objective_at_the_values(objective, value):
    found = evaluate(model([var("x"), var("y")], objective=objective), {"x": 2.0, "y": 2.0}, {})
    assert (found.objective, found.objective_room) == (value, 0.0)


def test_an_objective_that_reads_a_variable_without_a_value_has_none():
    objective = LinearObjective(terms=((0, 1.0), (1, 1.0)), sense=ObjSense.MINIMIZE)
    found = evaluate(model([var("x"), var("helper")], objective=objective), {"x": 2.0}, {"x": 0.5})
    assert (found.objective, found.objective_room) == (None, 0.0)


# --------------------------------------------------------------------------- evaluate: rounded values


def test_a_rounded_value_widens_a_linear_term_by_its_coefficient_times_its_half_width():
    row = le(((0, 2.0), (1, -3.0)), 10.0)
    objective = LinearObjective(terms=((0, 2.0), (1, -3.0)), sense=ObjSense.MAXIMIZE)
    found = evaluate(model([var("x"), var("y")], [row], objective), {"x": 1.0, "y": 1.0}, {"x": 2**-5, "y": 2**-3})
    assert found.rows[0].room == SOLVER * 10 + (2 * 2**-5 + 3 * 2**-3)
    assert found.objective_room == 2 * 2**-5 + 3 * 2**-3


@pytest.mark.parametrize(
    ("quadratic", "widened"),
    [(((0, 1, 4.0),), 4 * (3 * 2**-4 + 2 * 2**-2 + 2**-4 * 2**-2)), (((0, 0, -4.0),), 4 * (2 * 2 * 2**-4 + 2**-8))],
    ids=["product", "square"],
)
def test_a_rounded_value_widens_a_quadratic_term_by_interval_arithmetic(quadratic, widened):
    row = QuadraticConstraint(linear=(), quadratic=quadratic, sense="<=", rhs=1.0)
    objective = QuadraticObjective(linear=(), quadratic=quadratic, sense=ObjSense.MINIMIZE, constant=0.0)
    widths = {"x": 2**-4, "y": 2**-2}
    found = evaluate(model([var("x", lb=-10), var("y", lb=-10)], [row], objective), {"x": 2.0, "y": -3.0}, widths)
    assert found.rows[0].room == QUADRATIC * found.rows[0].scale + widened
    assert found.objective_room == widened


@pytest.mark.parametrize(
    ("printed", "half_width", "held"),
    [(0.1235, FOUR_PLACES, True), (0.1236, FOUR_PLACES, False), (0.1235, 0.0, False)],
    ids=["on-the-grid", "one-unit-off", "not-declared"],
)
def test_a_bound_off_the_printed_grid_holds_within_the_rounding_and_not_one_unit_off(printed, half_width, held):
    # x <= 0.123456, its value printed as ROUND(x, 4).
    found = evaluate(model([var("x")], [le(((0, 1.0),), 0.123456)]), {"x": printed}, {"x": half_width})
    assert found.rows[0].holds() is held


# --------------------------------------------------------------------------- the fixed copy


def owned_model() -> RecordedModel:
    """One variable of each kind the fixed copy treats apart, and a helper."""
    variables = [
        var("n", VarType.INTEGER, 0.0, 10.0),
        var("n_rounded", VarType.INTEGER, 0.0, 10.0),
        var("b", VarType.BINARY),
        var("c", ub=100.0),
        var("c_beyond_ub", ub=100.0),
        var("boxed", ub=1.0),
        var("box_at_ub", ub=1.0),
        var("box_at_lb", lb=0.0),
        var("box_no_ub"),
        var("box_empty", ub=1.0),
        var("helper", lb=-5.0, ub=5.0),
    ]
    helper = len(variables) - 1
    return model(variables, objective=LinearObjective(terms=((helper, 1.0),), sense=ObjSense.MINIMIZE))


#: A value for each owned variable of ``owned_model``, and a half-width for the rounded ones.
OWNED_VALUES = {
    "n": 2.9999996,
    "n_rounded": 4.0000004,
    "b": 1e-7,
    "c": 12.5,
    "c_beyond_ub": 150.0,
    "boxed": 0.75,
    "box_at_ub": 0.9375,
    "box_at_lb": 0.0625,
    "box_no_ub": 5.0,
    "box_empty": 1.25,
}
OWNED_WIDTHS = {
    "n_rounded": 0.005,
    "boxed": 2**-3,
    "box_at_ub": 2**-3,
    "box_at_lb": 2**-3,
    "box_no_ub": 2**-3,
    "box_empty": 2**-3,
}
OWNED = frozenset(OWNED_VALUES)


def test_the_fixed_copy_fixes_or_boxes_each_owned_variable_and_keeps_each_helper():
    original = owned_model()
    copy = fixed_copy(original, OWNED_VALUES, OWNED_WIDTHS, owned=OWNED, leave_out=frozenset())
    assert {variable.name: (variable.lb, variable.ub) for variable in copy.variables} == {
        "n": (3.0, 3.0),
        "n_rounded": (4.0, 4.0),
        "b": (0.0, 0.0),
        "c": (12.5, 12.5),
        "c_beyond_ub": (150.0, 150.0),  # fixed at its value, not boxed by its bounds: no half-width
        "boxed": (0.625, 0.875),
        "box_at_ub": (0.8125, 1.0),
        "box_at_lb": (0.0, 0.1875),
        "box_no_ub": (4.875, 5.125),
        "box_empty": (1.125, 1.0),
        "helper": (-5.0, 5.0),
    }
    assert [(variable.name, variable.var_type) for variable in copy.variables] == [
        (variable.name, variable.var_type) for variable in original.variables
    ]
    assert (copy.name, copy.objective) == (original.name, original.objective)


def test_an_owned_name_the_model_does_not_record_fixes_nothing():
    original = model([var("x"), var("helper")])
    copy = fixed_copy(original, {"x": 1.0, "ghost": 2.0}, {}, owned=frozenset({"x", "ghost"}), leave_out=frozenset())
    assert copy.variables == (var("x", lb=1.0, ub=1.0), var("helper"))


@pytest.mark.parametrize("half_width", [0.0, 2**-3], ids=["fixed", "boxed"])
def test_the_fixed_copy_writes_an_owned_value_as_a_float_as_the_recorder_writes_every_number(half_width):
    copy = fixed_copy(model([var("x")]), {"x": 2}, {"x": half_width}, owned=frozenset({"x"}), leave_out=frozenset())
    assert [type(bound) for bound in (copy.variables[0].lb, copy.variables[0].ub)] == [float, float]


@pytest.mark.parametrize(
    ("sense", "rows"),
    [
        ("<=", [("<=", 12.0 + SOLVER * 12)]),
        (">=", [(">=", 12.0 - SOLVER * 12)]),
        ("=", [(">=", 12.0 - SOLVER * 12), ("<=", 12.0 + SOLVER * 12)]),
    ],
    ids=["at-most", "at-least", "equal"],
)
def test_the_fixed_copy_moves_each_row_out_by_its_room(sense, rows):
    row = LinearConstraint(terms=((0, 3.0), (1, 1.0)), sense=sense, rhs=12.0, label="cap")
    copy = fixed_copy(
        model([var("x"), var("helper")], [row]), {"x": 2.0}, {}, owned=frozenset({"x"}), leave_out=frozenset()
    )
    assert [(kept.sense, kept.rhs) for kept in copy.constraints] == rows
    assert all((kept.terms, kept.label) == (row.terms, row.label) for kept in copy.constraints)


def test_the_fixed_copy_scales_a_rows_room_by_the_terms_of_owned_variables():
    # The helper's terms would dominate the scale, even at a value the caller passes; the copy reads only x's:
    # |1000 · 1.5| = 1500.
    linear = LinearConstraint(terms=((0, 1000.0), (1, 1e6)), sense="<=", rhs=1.0)
    quadratic = QuadraticConstraint(linear=((0, 1000.0),), quadratic=((0, 1, 1e6), (1, 0, 1e6)), sense="<=", rhs=1.0)
    original = model([var("x"), var("helper")], [linear, quadratic])
    copy = fixed_copy(original, {"x": 1.5, "helper": 1e3}, {}, owned=frozenset({"x"}), leave_out=frozenset())
    assert [kept.rhs for kept in copy.constraints] == [1.0 + SOLVER * 1500, 1.0 + QUADRATIC * 1500]
    assert copy.variables[1] == original.variables[1]


def test_the_fixed_copy_keeps_an_indicator_row_an_indicator_row():
    row = IndicatorConstraint(indicator=0, value=True, terms=((1, 1.0),), sense="<=", rhs=3.0)
    copy = fixed_copy(
        model([var("z", VarType.BINARY), var("helper")], [row]),
        {"z": 1.0},
        {},
        owned=frozenset({"z"}),
        leave_out=frozenset(),
    )
    assert copy.constraints == (
        IndicatorConstraint(indicator=0, value=True, terms=((1, 1.0),), sense="<=", rhs=3.0 + SOLVER * 3),
    )


def test_the_fixed_copy_leaves_out_the_rows_it_is_told_to():
    rows = [le(((0, 1.0),), 1.0, "a"), le(((0, 1.0),), 2.0, "b"), le(((0, 1.0),), 3.0, "c")]
    copy = fixed_copy(model([var("x")], rows), {"x": 0.0}, {}, owned=frozenset({"x"}), leave_out=frozenset({0, 2}))
    assert [kept.label for kept in copy.constraints] == ["b"]


def test_the_fixed_copy_keeps_each_row_as_recorded_when_its_rows_are_not_moved_out():
    rows = [le(((0, 3.0), (1, 1.0)), 12.0, "a"), LinearConstraint(terms=((0, 1.0),), sense="=", rhs=2.0, label="b")]
    rows.append(le(((1, 1.0),), 5.0, "c"))
    original = model([var("x"), var("helper")], rows)
    copy = fixed_copy(original, {"x": 2.0}, {}, owned=frozenset({"x"}), leave_out=frozenset({2}), moved_out=False)
    assert copy.constraints == tuple(rows[:2]) and copy.variables[0].lb == copy.variables[0].ub == 2.0


def test_a_large_row_over_owned_variables_keeps_its_relative_room_in_the_fixed_copy():
    # 1e9·x <= 1e9 at x = 1 + 5e-10 misses by 0.5: inside SOLVER relative, far outside an absolute 1e-9.
    original = model([var("x"), var("helper")], [le(((0, 1e9),), 1e9), le(((1, 1.0),), 1.0)])
    values = {"x": 1 + 5e-10}
    assert evaluate(original, values, {}).rows[0].holds()
    copy = fixed_copy(original, values, {}, owned=frozenset({"x"}), leave_out=frozenset())
    assert evaluate(copy, values, {}).rows[0].lhs <= copy.constraints[0].rhs


# --------------------------------------------------------------------------- the ownership audit


def test_the_audit_passes_the_fixed_copy():
    original = owned_model()
    copy = fixed_copy(original, OWNED_VALUES, OWNED_WIDTHS, owned=OWNED, leave_out=frozenset())
    audit_fixed_copy(copy, original, OWNED_VALUES, OWNED_WIDTHS, owned=OWNED)


def test_the_audit_refuses_a_copy_that_leaves_an_owned_variable_free():
    original = model([var("x", ub=10.0), var("helper")])
    with pytest.raises(RuntimeError, match=r"^the fixed copy leaves the owned variable 'x' free"):
        audit_fixed_copy(original, original, {"x": 2.0}, {}, owned=frozenset({"x"}))


@pytest.mark.parametrize(
    ("kept", "value", "half_width"),
    [
        (var("x", lb=1.75, ub=2.25), 2.0, 2**-3),
        (var("x", lb=1.0, ub=2.0), 2.0, 0.0),
        (var("x", lb=2.0, ub=3.0), 2.0, 0.0),
        (var("x", lb=2.0), 2.0, 0.0),
        (var("x", VarType.INTEGER, lb=2.9999996, ub=2.9999996), 2.9999996, 0.0),
        (var("x", VarType.INTEGER, lb=2.875, ub=3.125), 3.0, 2**-3),
    ],
    ids=[
        "box-too-wide",
        "lower-bound-beyond",
        "upper-bound-beyond",
        "no-upper-bound",
        "integer-not-rounded",
        "integer-boxed",
    ],
)
def test_the_audit_refuses_an_owned_variable_held_beyond_its_rounding(kept, value, half_width):
    original = model([var("x", kept.var_type, lb=-10.0)])
    copy = model([kept])
    with pytest.raises(RuntimeError, match=r"^the fixed copy leaves the owned variable 'x' free"):
        audit_fixed_copy(copy, original, {"x": value}, {"x": half_width}, owned=frozenset({"x"}))


def test_the_audit_passes_an_owned_binary_its_recorded_bounds_already_hold_at_its_value():
    original = model([var("b", VarType.BINARY, lb=1.0)])
    audit_fixed_copy(original, original, {"b": 1.0}, {}, owned=frozenset({"b"}))


def test_the_audit_refuses_a_copy_that_changes_a_helpers_bounds():
    original = model([var("x"), var("helper", ub=5.0)])
    copy = model([var("x", lb=2.0, ub=2.0), var("helper", ub=4.0)])
    with pytest.raises(RuntimeError, match=r"^the fixed copy changes the bounds of the helper 'helper'$"):
        audit_fixed_copy(copy, original, {"x": 2.0}, {}, owned=frozenset({"x"}))


@pytest.mark.parametrize(
    "variables",
    [
        [var("x", lb=2.0, ub=2.0)],
        [var("helper"), var("x", lb=2.0, ub=2.0)],
        [var("x", lb=2.0, ub=2.0), var("helper", VarType.INTEGER)],
    ],
    ids=["one-left-out", "reordered", "type-changed"],
)
def test_the_audit_refuses_a_copy_that_does_not_keep_the_models_variables(variables):
    original = model([var("x"), var("helper")])
    with pytest.raises(RuntimeError, match=r"^the fixed copy of 'm' does not keep the model's variables$"):
        audit_fixed_copy(model(variables), original, {"x": 2.0}, {}, owned=frozenset({"x"}))


# --------------------------------------------------------------------------- the edits of the mutants


def edit_model() -> RecordedModel:
    """Three rows of three kinds, the last an equality, and a maximized objective."""
    rows = [
        le(((0, 1.0),), 4.0, "linear"),
        QuadraticConstraint(linear=(), quadratic=((0, 1, 1.0),), sense=">=", rhs=1.0, label="quadratic"),
        IndicatorConstraint(indicator=1, value=True, terms=((0, 1.0),), sense="=", rhs=2.0, label="indicator"),
    ]
    objective = LinearObjective(terms=((0, 1.0),), sense=ObjSense.MAXIMIZE)
    return model([var("x"), var("y", VarType.BINARY), var("x", ub=7.0)], rows, objective)


def unchanged_but(changed: RecordedModel, original: RecordedModel, *, row: int | None = None) -> None:
    """``changed`` is ``original`` but at row ``row``: the same name, variables, objective and other rows."""
    assert (changed.name, changed.variables, changed.objective) == (
        original.name,
        original.variables,
        original.objective,
    )
    others = [index for index in range(len(original.constraints)) if index != row]
    assert [changed.constraints[index] for index in others] == [original.constraints[index] for index in others]


@pytest.mark.parametrize(("row", "flipped"), [(0, ">="), (1, "<=")], ids=["at-most", "at-least"])
def test_with_flipped_sense_flips_one_row(row, flipped):
    original = edit_model()
    changed = with_flipped_sense(original, row)
    assert changed.constraints[row] == replace(original.constraints[row], sense=flipped)
    assert changed.constraints[row].label == original.constraints[row].label
    unchanged_but(changed, original, row=row)


def test_with_flipped_sense_has_no_flip_for_an_equality():
    with pytest.raises(KeyError, match="="):
        with_flipped_sense(edit_model(), 2)


def test_without_row_drops_one_row():
    original = edit_model()
    changed = without_row(original, 1)
    assert changed.constraints == (original.constraints[0], original.constraints[2])
    assert (changed.variables, changed.objective) == (original.variables, original.objective)
    with pytest.raises(IndexError):
        without_row(original, 3)


@pytest.mark.parametrize(
    ("lb", "ub", "bounds"),
    [(None, 3, (0.0, 3.0)), (1.5, None, (1.5, 7.0)), (1, 2, (1.0, 2.0))],
    ids=["upper", "lower", "both"],
)
def test_with_bound_sets_the_bounds_it_is_given_as_floats_on_the_newer_variable_of_a_name(lb, ub, bounds):
    original = edit_model()
    changed = with_bound(original, "x", lb=lb, ub=ub)
    assert (changed.variables[2].lb, changed.variables[2].ub) == bounds
    assert [type(bound) for bound in (changed.variables[2].lb, changed.variables[2].ub)] == [float, float]
    assert changed.variables[:2] == original.variables[:2]
    assert (changed.constraints, changed.objective) == (original.constraints, original.objective)


def test_with_bound_refuses_a_name_the_model_does_not_record():
    with pytest.raises(KeyError, match="ghost"):
        with_bound(edit_model(), "ghost", lb=None, ub=1.0)


@pytest.mark.parametrize(
    ("objective", "flipped"),
    [
        (LinearObjective(terms=((0, 1.0),), sense=ObjSense.MAXIMIZE), ObjSense.MINIMIZE),
        (
            QuadraticObjective(linear=(), quadratic=((0, 0, 1.0),), sense=ObjSense.MINIMIZE, constant=3.0),
            ObjSense.MAXIMIZE,
        ),
    ],
    ids=["maximize", "minimize"],
)
def test_with_flipped_objective_flips_the_objectives_sense(objective, flipped):
    original = model([var("x")], [le(((0, 1.0),), 4.0)], objective)
    changed = with_flipped_objective(original)
    assert changed.objective == replace(objective, sense=flipped)
    unchanged_but(replace(changed, objective=objective), original)


def test_with_flipped_objective_returns_a_model_without_an_objective_as_it_is():
    original = model([var("x")], [le(((0, 1.0),), 4.0)])
    assert with_flipped_objective(original) is original


# --------------------------------------------------------------------------- the judge: answers, findings, verdicts

#: A tolerance with no room: the enumeration's exact comparison.
EXACT = Abs(0.0)


def integer(name: str, lb: float = 0.0, ub: float | None = 3.0) -> Variable:
    return var(name, VarType.INTEGER, lb, ub)


def two_rows() -> RecordedModel:
    """Two whole decisions x_0 and x_1 with x_0 + x_1 <= 4, maximizing 2 x_0 + x_1: the optimum is 7 at (3, 1)."""
    objective = LinearObjective(terms=((0, 2.0), (1, 1.0)), sense=ObjSense.MAXIMIZE)
    return model([integer("x_0"), integer("x_1")], [le(((0, 1.0), (1, 1.0)), 4.0, "cap")], objective)


def two_rows_result(objective: float = 7.0) -> SolverResult:
    return SolverResult(SolverStatus.OPTIMAL, objective, {"x_0": 3.0, "x_1": 1.0})


def answer_of(*xs: Cell, rounded: dict[str, int] | None = None) -> Answer:
    """An answer with a key column k (10, 20, ...) and the decision x."""
    return Answer.of([(10 * (i + 1), x) for i, x in enumerate(xs)], ["k", "x"], rounded=rounded)


def two_rows_verdict(*xs: Cell, align: Alignment | None = None, **keywords) -> Verdict:
    keywords.setdefault("objective_tolerance", Scaled(tolerance.ORACLE_GAP))
    reference = recorded(two_rows_result(), two_rows())
    return assess(answer_of(*xs), reference, align or by_template({"x": "x_{row}"}), origin="test", **keywords)


def checks_of(verdict: Verdict) -> list[Check]:
    return [finding.check for finding in verdict.findings]


@pytest.mark.parametrize(
    ("check", "step", "blocking"),
    [
        (Check.ALIGN, 1, True),
        (Check.ONE_VALUE, 2, True),
        (Check.WHOLE, 3, True),
        (Check.BOUND, 3, False),
        (Check.MEMBER, 3, False),
        (Check.CONSTRAINT, 4, False),
        (Check.COMPLETION, 4, False),
        (Check.OPTIMUM, 5, False),
        (Check.RESTATED, 5, False),
        (Check.RESTATEMENT, 5, False),
    ],
)
def test_each_check_has_its_step_and_only_a_misread_value_blocks_the_later_steps(check, step, blocking):
    assert (check.step, check.blocking) == (step, blocking)


def test_an_answer_of_dicts_has_every_key_and_a_missing_one_raises_key_error_as_the_dict_did():
    answer = Answer.of_dicts([{"a": 1, "b": None}, {"b": 2, "c": 3}])
    assert answer.columns == ("a", "b", "c")
    assert (answer.cell(0, "b"), answer.cell(1, "c")) == (None, 3)
    assert answer.as_dicts() == [{"a": 1, "b": None}, {"b": 2, "c": 3}]
    for row, column in [(1, "a"), (0, "z")]:
        with pytest.raises(KeyError) as raised:
            answer.cell(row, column)
        assert str(raised.value) == repr(column)


@pytest.mark.parametrize(("rounded", "width"), [({}, 0.0), ({"x": 4}, 0.5e-4), ({"x": 0}, 0.5)], ids=str)
def test_a_cell_of_a_rounded_column_has_half_a_unit_of_its_last_place(rounded, width):
    assert answer_of(1.0, rounded=rounded).half_width("x") == pytest.approx(width, rel=1e-12)


def test_a_verdict_says_which_checks_failed_and_a_judge_failure_names_each_enforced_finding():
    verdict = two_rows_verdict(3, 2)
    assert verdict.failed(Check.CONSTRAINT) and not verdict.failed(Check.OPTIMUM)
    failure = JudgeFailure(verdict, verdict.findings * 2)
    assert str(failure).splitlines() == [f"constraint: {verdict.findings[0].message}"] * 2
    assert failure.verdict is verdict and isinstance(failure, AssertionError)


def test_a_right_answer_has_no_finding_and_reaches_the_optimum():
    verdict = two_rows_verdict(3, 1)
    assert verdict.findings == () and (verdict.reached, verdict.optimum) == (7.0, 7.0)
    assert verdict.values == {"x_0": 3.0, "x_1": 1.0} and not verdict.completed


def test_step_1_ends_the_judgment_at_a_misplaced_cell():
    verdict = two_rows_verdict(3, 1, 0)
    assert checks_of(verdict) == [Check.ALIGN] and verdict.values == {}


def test_the_namespace_check_ends_the_judgment_at_an_answer_column_the_alignment_leaves_out():
    reference = recorded(
        SolverResult(SolverStatus.OPTIMAL, 3.0, {"x_0": 3.0, "k": 1.0}), model([integer("x_0"), integer("k")])
    )
    verdict = assess(answer_of(3), reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=EXACT)
    assert checks_of(verdict) == [Check.ALIGN] and "variable k" in verdict.findings[0].message


@pytest.mark.parametrize(("x1", "checks"), [(1.5, [Check.WHOLE]), (4, [Check.BOUND, Check.CONSTRAINT])], ids=str)
def test_a_value_off_its_grid_ends_the_judgment_and_one_beyond_its_bound_lets_step_4_run(x1, checks):
    assert checks_of(two_rows_verdict(1, x1)) == checks


def test_step_4_ends_the_judgment_before_the_objective():
    assert checks_of(two_rows_verdict(3, 2)) == [Check.CONSTRAINT]


def test_without_the_objective_step_5_does_not_run():
    verdict = two_rows_verdict(1, 1, objective=False)
    assert verdict.findings == () and verdict.optimum is None and verdict.reached == 3.0


def test_an_unaligned_answer_is_judged_on_its_restated_objective_only():
    reference = recorded(two_rows_result(), two_rows())
    align = unaligned("prints only the objective", decisions_printed=True)
    keywords = dict(origin="t", objective_tolerance=Abs(0.5))
    assert assess(answer_of(0), reference, align, **keywords).findings == ()
    verdict = assess(answer_of(0), reference, align, restated_objective=6.0, **keywords)
    assert checks_of(verdict) == [Check.RESTATED] and verdict.unaligned == "prints only the objective"


@pytest.mark.parametrize(
    ("restated", "room", "checks"),
    [
        (7.0, Abs(0.0), []),
        (7.5, Abs(0.5), [Check.RESTATEMENT]),
        (7.5, Abs(0.25), [Check.RESTATED, Check.RESTATEMENT]),
        (7.0 + 5e-9, Abs(1.0), []),
        (7.0 + 1e-8, Abs(1.0), [Check.RESTATEMENT]),
    ],
    ids=["same", "within-its-room", "beyond", "within-float", "beyond-float"],
)
def test_a_restated_objective_meets_the_optimum_at_the_calls_room_and_the_reached_one_at_float(restated, room, checks):
    verdict = two_rows_verdict(3, 1, restated_objective=restated, objective_tolerance=room)
    assert checks_of(verdict) == checks


def test_the_restated_check_is_the_absolute_difference_against_the_room_and_one_float_beyond_fails():
    edge = 7.0 + EDGE
    assert (
        two_rows_verdict(3, 1, restated_objective=edge, objective_tolerance=Abs(EDGE)).failed(Check.RESTATED) is False
    )
    past = two_rows_verdict(3, 1, restated_objective=edge, objective_tolerance=Abs(math.nextafter(EDGE, 0)))
    assert past.failed(Check.RESTATED)


@pytest.mark.parametrize(("x0", "failed"), [(3, False), (2, True)], ids=["optimal", "worse"])
def test_step_5_holds_the_objective_reached_against_the_optimum(x0, failed):
    assert two_rows_verdict(x0, 1).failed(Check.OPTIMUM) is failed


def test_with_no_optimum_step_5_judges_nothing():
    verdict = language_verdict(rows_of(4, 4, 1), optimum=None, objective=True)
    assert verdict.findings == () and verdict.optimum is None and verdict.reached == 17.0


@pytest.mark.parametrize(("printed", "failed"), [(2.0004, False), (1.9994, True)], ids=["within", "beyond"])
def test_a_rounded_answer_reaches_the_optimum_within_its_rounding(printed, failed):
    """x printed to three places stands for the interval of 5e-4 around it, which the objective reaches through."""
    objective = LinearObjective(terms=((0, 1.0),), sense=ObjSense.MAXIMIZE)
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 2.0, {"x_0": 2.0}), model([var("x_0")], [], objective))
    answer = Answer.of([(printed,)], ["x"], rounded={"x": 3})
    verdict = assess(answer, reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=EXACT)
    assert checks_of(verdict) == ([Check.OPTIMUM] if failed else [])


def test_an_infinite_objective_reached_at_an_infinite_optimum_is_reached():
    reference = enumerated({"x0": range(2)}, lambda a: True, lambda a: math.inf)
    verdict = assess(
        Answer.of_dicts([{"x": 1}]), reference, reference.default_alignment(), origin="t", objective_tolerance=EXACT
    )
    assert verdict.findings == () and verdict.reached == math.inf


def test_the_judge_tells_each_listener_and_raises_only_the_checks_its_caller_names():
    heard = []
    add_judgment_listener(heard.append)
    try:
        reference = recorded(two_rows_result(), two_rows())
        keywords = dict(origin="caller", objective_tolerance=Scaled(tolerance.ORACLE_GAP))
        verdict = judge(answer_of(3, 2), reference, by_template({"x": "x_{row}"}), checks=frozenset(), **keywords)
        assert verdict.failed(Check.CONSTRAINT)
        with pytest.raises(JudgeFailure) as raised:
            judge(answer_of(3, 2), reference, by_template({"x": "x_{row}"}), **keywords)
        assert raised.value.enforced == verdict.findings
        judge(answer_of(3, 2), reference, by_template({"x": "x_{row}"}), checks=frozenset({Check.OPTIMUM}), **keywords)
    finally:
        remove_judgment_listener(heard.append)
    judge(answer_of(3, 1), reference, by_template({"x": "x_{row}"}), **keywords)
    assert [judgment.verdict.origin for judgment in heard] == ["caller"] * 3
    assert heard[0].answer == answer_of(3, 2) and heard[0].reference is reference


def test_the_judge_takes_the_references_own_alignment_and_refuses_a_reference_with_none():
    reference = enumerated({"x0": range(4), "x1": range(4)}, lambda a: True, lambda a: a["x0"] + a["x1"])
    assert judge(Answer.of_dicts([{"x": 3}, {"x": 3}]), reference, origin="t", objective_tolerance=EXACT).reached == 6
    with pytest.raises(ValueError, match="no alignment of its own"):
        judge(answer_of(3, 1), recorded(two_rows_result(), two_rows()), origin="t", objective_tolerance=EXACT)


# --------------------------------------------------------------------------- the judge: alignments


VARIABLES = {"x_0": None, "x_1": None, "y": None}


def placed_names(placement: Placement) -> list[tuple[object, object]]:
    return [(cell.variable, cell.value) for cell in placement.placed]


def test_a_template_names_each_cells_variable_by_its_row_and_its_columns():
    align = by_template({"x": "x_{row}", "s": "y"})
    answer = Answer.of([(10, 3, 5), (20, 1, 5)], ["k", "x", "s"])
    placement = align.place(answer, VARIABLES)
    assert placed_names(placement) == [("x_0", 3), ("y", 5), ("x_1", 1), ("y", 5)] and placement.findings == ()
    keyed = by_template({"x": "x_{k}"}).place(answer, {"x_10": None, "x_20": None})
    assert [cell.variable for cell in keyed.placed] == ["x_10", "x_20"]


def test_a_template_reads_a_null_key_as_empty_and_owns_the_names_its_placeholders_match():
    align = by_template({"x": "x_{k}"})
    assert [cell.variable for cell in align.place(Answer.of([(None, 1)], ["k", "x"]), {}).placed] == ["x_"]
    assert [align.owns(name) for name in ("x_3", "x_a", "x_", "x_3_4", "y_3", 3)] == [True] * 2 + [False] * 4
    assert by_template({"s": "s"}).owns("s") and not by_template({"s": "s"}).owns("s_1")


@pytest.mark.parametrize(
    ("cells", "variables", "finding"),
    [
        ([(10, 1)], {"x_0": None}, None),
        ([(10, 1)], {}, "x on row 0 shows 1, and the oracle has no variable for it"),
        ([(10, None)], {}, None),
        ([(10, None)], {"x_0": None}, "x on row 0 is NULL, and the oracle has the variable x_0"),
        ([(10, 1)], {"x_0": None, "x_1": None}, "the oracle has a variable x_1 that no row of the answer gives"),
        ([(10, 1)], {"x_0": None, "z_1": None}, None),
    ],
    ids=["placed", "no-variable", "null-on-none", "null-on-one", "owned-not-given", "helper"],
)
def test_step_1_places_each_value_on_a_variable_each_null_on_none_and_gives_each_owned_name(cells, variables, finding):
    placement = by_template({"x": "x_{row}"}).place(Answer.of(cells, ["k", "x"]), variables)
    assert [f.message for f in placement.findings] == ([] if finding is None else [finding])
    assert all(f.check is Check.ALIGN for f in placement.findings)


def test_an_owned_name_no_cell_gives_takes_the_alignments_missing_value():
    placement = by_template({"x": "x_{row}"}, missing=0.0).place(answer_of(3), {"x_0": None, "x_1": None})
    assert placement.findings == () and placed_names(placement) == [("x_0", 3), ("x_1", 0.0)]


def test_by_data_pairs_rows_by_rank_and_owns_a_name_per_data_row():
    align = by_data([(20,), (10,)], ["x"])
    placement = align.place(answer_of(3, 1), {"x_0": None, "x_1": None})
    assert placed_names(placement) == [("x_1", 3), ("x_0", 1)] and placement.findings == ()
    assert [align.owns(n) for n in ("x_0", "x_1", "x_2", "y_0")] == [True, True, False, False]
    assert align.missing("x_0") is None and align.decisions == {"x"}


def test_by_data_counts_the_rows():
    placement = by_data([(10,)], ["x"]).place(answer_of(3, 1), {"x_0": None})
    assert [f.message for f in placement.findings][:1] == ["the answer has 2 rows, and the oracle's data 1"]


@pytest.mark.parametrize(
    ("data", "finding"),
    [
        ([(10.0 + 5e-9,), (20,)], None),
        ([(10.0 + 2e-8,), (20,)], "row 0 of the answer shows k = 10, and its partner in the data 10.00000002"),
        ([(math.nan,), (20,)], "row 0 of the answer shows k = 10, and its partner in the data nan"),
    ],
    ids=["within-float", "beyond-float", "nan"],
)
def test_by_data_checks_each_pair_field_by_field(data, finding):
    placement = by_data(data, ["x"]).place(answer_of(3, 1), {"x_0": None, "x_1": None})
    assert [f.message for f in placement.findings] == ([] if finding is None else [finding])


def test_by_data_takes_nan_for_nan_and_compares_text_exactly():
    answer = Answer.of([("a", math.nan, 1)], ["t", "u", "x"])
    assert by_data([("a", math.nan)], ["x"]).place(answer, {"x_0": None}).findings == ()
    found = by_data([("b", math.nan)], ["x"]).place(answer, {"x_0": None}).findings
    assert [f.message for f in found] == ["row 0 of the answer shows t = a, and its partner in the data b"]


def test_by_data_checks_the_printed_columns_and_leaves_the_models_further_fields():
    # Branches: a data row wider than the printed columns pairs over its first fields; a narrower one is a finding.
    wider = by_data([(10, "extra"), (20, "extra")], ["x"]).place(answer_of(3, 1), {"x_0": None, "x_1": None})
    assert placed_names(wider) == [("x_0", 3), ("x_1", 1)] and wider.findings == ()
    swapped = by_data([(20, "extra"), (30, "extra")], ["x"]).place(answer_of(3, 1), {"x_0": None, "x_1": None})
    assert [f.message for f in swapped.findings][:1] == [
        "row 0 of the answer shows k = 10, and its partner in the data 20"
    ]
    narrower = by_data([(), ()], ["x"]).place(answer_of(3, 1), {"x_0": None, "x_1": None})
    assert [f.message for f in narrower.findings] == [
        "the answer shows 1 columns beside its decisions, and the oracle's data rows 0"
    ]


def test_by_data_shows_a_tie_paired_against_the_data():
    answer = Answer.of([(10, "b", 1), (10, "a", 2)], ["k", "t", "x"])
    placement = by_data([(10, "a"), (10, "b")], ["x"]).place(answer, {"x_0": None, "x_1": None})
    assert placed_names(placement) == [("x_0", 2), ("x_1", 1)] and placement.findings == ()


def test_an_unaligned_answer_places_nothing_and_says_whether_it_prints_decisions():
    for printed in (False, True):
        align = unaligned("why", decisions_printed=printed)
        assert align.place(answer_of(3), VARIABLES) == Placement(placed=()) and align.reason == "why"
        assert printed_decisions(align) is printed and not align.owns("x_0") and align.missing("x_0") is None
    assert not printed_decisions(by_template({"x": "x_{row}"}))


def test_combined_alignments_place_their_own_decisions_and_answer_for_the_names_they_own():
    align = combine(by_template({"s": "y"}), by_template({"x": "x_{row}"}, missing=0.0))
    answer = Answer.of([(10, 3, 5)], ["k", "x", "s"])
    placement = align.place(answer, {"x_0": None, "x_1": None, "y": None, "w": None})
    assert placed_names(placement) == [("y", 5), ("x_0", 3), ("x_1", 0.0)] and placement.findings == ()
    assert align.decisions == {"s", "x"} and align.owns("y") and align.owns("x_7") and not align.owns("w")
    assert (align.missing("x_7"), align.missing("w")) == (0.0, None)
    narrower = combine(by_data([(10,)], ["x"]), by_template({"s": "y"})).place(answer, {"x_0": None, "y": None})
    assert checks_of(narrower) == [Check.ALIGN]
    failing = combine(by_template({"x": "x_{row}"})).place(answer, {})
    assert checks_of(failing) == [Check.ALIGN]


def test_a_mapped_alignment_places_what_its_function_names():
    def place(answer: Answer):
        return [Placed(variable=f"v{cell}", value=cell, row=0, column="x") for cell in (3,)]

    align = mapped(place, lambda name: name.startswith("v"), decisions=["x"], missing=1.0)
    placement = align.place(answer_of(3), {"v3": None, "v4": None})
    assert placed_names(placement) == [("v3", 3), ("v4", 1.0)] and align.decisions == {"x"}
    assert align.missing("v9") == 1.0 and align.reason is None


# --------------------------------------------------------------------------- the judge: references


@dataclass(slots=True)
class FakeBackend:
    """A completion backend that answers every model with one result, counting its solves."""

    result: SolverResult
    usable: bool = True
    name: str = "fake"
    digest: str = field(default_factory=lambda: uuid.uuid4().hex)
    solved: list[RecordedModel] = field(default_factory=list)

    def available(self) -> bool:
        return self.usable

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult:
        self.solved.append(model)
        return self.result


@pytest.fixture
def backend():
    """Install a fake completion backend for the test, and the default one after it."""
    installed: list[FakeBackend] = []

    def install(result: SolverResult, *, usable: bool = True) -> FakeBackend:
        fake = FakeBackend(result, usable)
        set_completion_backend(fake)
        installed.append(fake)
        return fake

    yield install
    set_completion_backend(None)


def abs_model() -> RecordedModel:
    """x_0 a whole decision in [-3, 3], z a helper with z >= x_0 and z >= -x_0, maximizing 3 - z (|x| reached as 3 -
    z): the optimum is 3 at x_0 = 0."""
    rows = [
        LinearConstraint(terms=((1, 1.0), (0, -1.0)), sense=">=", rhs=0.0, label="above"),
        LinearConstraint(terms=((1, 1.0), (0, 1.0)), sense=">=", rhs=0.0, label="below"),
    ]
    objective = QuadraticObjective(linear=((1, -1.0),), quadratic=(), sense=ObjSense.MAXIMIZE, constant=3.0)
    return model([integer("x_0", -3.0, 3.0), var("z", lb=-math.inf)], rows, objective)


def abs_verdict(x: float, objective_tolerance=Scaled(tolerance.ORACLE_GAP), **keywords) -> Verdict:
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 3.0, {"x_0": 0.0, "z": 0.0}), abs_model(), **keywords)
    return assess(
        answer_of(x), reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=objective_tolerance
    )


def test_a_recorded_reference_needs_an_optimum():
    with pytest.raises(ValueError, match="did not find an optimum: SolverStatus.INFEASIBLE"):
        recorded(SolverResult(SolverStatus.INFEASIBLE), two_rows())


@pytest.mark.parametrize(
    ("recorded_model", "sense"),
    [(None, None), (model([var("x")]), None), (two_rows(), ObjSense.MAXIMIZE)],
    ids=["no-model", "no-objective", "objective"],
)
def test_a_recorded_reference_has_its_objectives_sense(recorded_model, sense):
    assert recorded(two_rows_result(), recorded_model).sense is sense


def test_without_its_model_a_recorded_reference_knows_only_the_optimum():
    reference = recorded(two_rows_result())
    assert reference.undecided == (Check.WHOLE, Check.BOUND, Check.CONSTRAINT, Check.COMPLETION, Check.OPTIMUM)
    assert reference.optimum == 7.0 and set(reference.variables()) == {"x_0", "x_1"}
    verdict = assess(answer_of(3, 2), reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=EXACT)
    assert verdict.findings == () and verdict.reached is None and verdict.values == {"x_0": 3.0, "x_1": 2.0}
    restated = assess(
        answer_of(3, 2),
        reference,
        by_template({"x": "x_{row}"}),
        origin="t",
        objective_tolerance=EXACT,
        restated_objective=8.0,
    )
    assert checks_of(restated) == [Check.RESTATED]
    assert recorded(two_rows_result(), two_rows()).undecided == ()


def test_a_completion_finds_the_helpers_and_its_point_is_checked_as_a_certificate(backend):
    fake = backend(SolverResult(SolverStatus.OPTIMAL, 1.0, {"x_0": 2.0, "z": 2.0}))
    verdict = abs_verdict(2)
    assert verdict.completed and verdict.reached == 1.0 and checks_of(verdict) == [Check.OPTIMUM]
    assert verdict.point == {"x_0": 2.0, "z": 2.0}
    copy_ = fake.solved[0]
    assert (copy_.variables[0].lb, copy_.variables[0].ub) == (2.0, 2.0) and copy_.variables[1] == abs_model().variables[
        1
    ]


def test_a_completion_is_memoized_in_the_process(backend):
    fake = backend(SolverResult(SolverStatus.OPTIMAL, 1.0, {"x_0": 2.0, "z": 2.0}))
    abs_verdict(2)
    abs_verdict(2)
    abs_verdict(1)
    assert len(fake.solved) == 2


def test_a_completion_solves_the_fixed_copy_with_its_rows_as_recorded(backend):
    """The rows' room stays out of the copy the completion optimizes: the helpers cannot spend it on the objective."""
    fake = backend(SolverResult(SolverStatus.OPTIMAL, 1.0, {"x_0": 2.0, "z": 2.0}))
    abs_verdict(2)
    assert [row.rhs for model_ in fake.solved for row in model_.constraints] == [0.0, 0.0]


@pytest.mark.parametrize(
    ("status", "solves"),
    [(SolverStatus.INFEASIBLE, 2), (SolverStatus.UNBOUNDED, 1), (SolverStatus.TIME_LIMIT, 1)],
    ids=["infeasible", "unbounded", "another"],
)
def test_only_an_infeasible_completion_is_solved_again_with_its_rows_moved_out_by_their_room(backend, status, solves):
    fake = backend(SolverResult(status))
    abs_verdict(1)
    assert [[row.rhs for row in model_.constraints] for model_ in fake.solved] == [[0.0, 0.0], [-SOLVER, -SOLVER]][
        :solves
    ]


@pytest.mark.parametrize(
    ("status", "check", "message"),
    [
        (SolverStatus.INFEASIBLE, Check.COMPLETION, "no values of the oracle's helper variables complete"),
        (SolverStatus.UNBOUNDED, Check.OPTIMUM, "the completion of DeciDB's answer is unbounded"),
        (SolverStatus.INF_OR_UNBD, Check.OPTIMUM, "is unbounded or infeasible"),
        (SolverStatus.TIME_LIMIT, Check.COMPLETION, "the completion of DeciDB's answer ends TIME_LIMIT"),
    ],
    ids=["infeasible", "unbounded", "inf-or-unbd", "another"],
)
def test_a_completion_without_an_optimum_is_a_finding_by_its_status(backend, status, check, message):
    backend(SolverResult(status))
    verdict = abs_verdict(1)
    assert checks_of(verdict) == [check] and message in verdict.findings[0].message and verdict.completed


def test_with_no_backend_the_completion_is_undecided_and_nothing_is_skipped(backend):
    backend(SolverResult(SolverStatus.OPTIMAL, 2.0, {}), usable=False)
    verdict = abs_verdict(1)
    assert verdict.findings == () and verdict.undecided == (Check.COMPLETION, Check.OPTIMUM)
    assert verdict.reached is None and not verdict.completed


def trickle_model() -> RecordedModel:
    """x_0 a continuous decision in [0, 10] through a big-M of 1e5 on a helper binary y, maximizing x_0 - 1000 y: the
    optimum is 0, and x_0 = 1 needs y = 1e-5, an integer only within the oracle's integrality tolerance."""
    objective = LinearObjective(terms=((0, 1.0), (1, -1000.0)), sense=ObjSense.MAXIMIZE)
    return model([var("x_0", ub=10.0), var("y", VarType.BINARY)], [le(((0, 1.0), (1, -1e5)), 0.0, "flow")], objective)


def test_the_certificate_rounds_a_whole_helper_so_trickle_flow_through_a_big_m_breaks_its_row(backend):
    backend(SolverResult(SolverStatus.OPTIMAL, 0.99, {"x_0": 1.0, "y": 1e-5}))
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 0.0, {"x_0": 0.0, "y": 0.0}), trickle_model())
    verdict = assess(answer_of(1.0), reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=EXACT)
    assert checks_of(verdict) == [Check.CONSTRAINT] and verdict.point["y"] == 0.0
    assert "'flow'" in verdict.findings[0].message and "came from the completion" in verdict.findings[0].message


@pytest.mark.parametrize(("slack", "held"), [(0.9, True), (1.1, False)], ids=["within-kappa", "beyond-kappa"])
def test_the_certificate_holds_a_helper_row_with_its_room_and_kappa(backend, slack, held):
    """The completion leaves the row ``z >= x_0`` short by ``slack`` times ``SOLVER + KAPPA`` at its scale, about 4."""
    short = slack * (tolerance.SOLVER + KAPPA) * 4.0
    backend(SolverResult(SolverStatus.OPTIMAL, 1.0, {"x_0": 2.0, "z": 2.0 - short}))
    verdict = abs_verdict(2, objective_tolerance=Abs(10.0))
    assert verdict.failed(Check.CONSTRAINT) is not held


def test_a_restated_objective_after_a_completion_meets_the_reached_one_within_the_certificates_room(backend):
    backend(SolverResult(SolverStatus.OPTIMAL, 1.0, {"x_0": 0.0, "z": 0.0}))
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 3.0, {"x_0": 0.0, "z": 0.0}), abs_model())
    room = KAPPA * 1.0
    for restated, failed in [(3.0 + 0.9 * room, False), (3.0 + 1.1 * room, True)]:
        verdict = assess(
            answer_of(0),
            reference,
            by_template({"x": "x_{row}"}),
            origin="t",
            objective_tolerance=Abs(1.0),
            restated_objective=restated,
        )
        assert verdict.completed and verdict.failed(Check.RESTATEMENT) is failed


def test_a_broken_direct_row_is_left_out_of_the_fixed_copy(backend):
    fake = backend(SolverResult(SolverStatus.OPTIMAL, 1.0, {"x_0": 1.0, "x_1": 3.0, "z": 0.0}))
    rows = [le(((0, 1.0), (1, 1.0)), 2.0, "cap"), le(((2, 1.0),), 5.0, "helper")]
    objective = LinearObjective(terms=((2, 1.0),), sense=ObjSense.MAXIMIZE)
    reference = recorded(two_rows_result(5.0), model([integer("x_0"), integer("x_1"), var("z")], rows, objective))
    verdict = assess(answer_of(1, 3), reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=EXACT)
    assert checks_of(verdict) == [Check.CONSTRAINT] and verdict.completed
    assert [row.label for row in fake.solved[0].constraints] == ["helper"]


@pytest.mark.parametrize(
    ("objective", "weight"),
    [
        (None, 0.0),
        (LinearObjective(terms=((0, -2.0), (1, 1.0)), sense=ObjSense.MAXIMIZE), 3.0),
        (QuadraticObjective(linear=((0, 1.0),), quadratic=((0, 1, -4.0),), sense=ObjSense.MINIMIZE, constant=1), 5.0),
    ],
    ids=["none", "linear", "quadratic"],
)
def test_the_certificates_room_on_the_objective_is_kappa_times_its_weights(backend, objective, weight):
    """A row on the helper z makes the reference complete the answer; the restated objective then meets the reached
    one within ``KAPPA`` times the objective's weights, and not beyond them."""
    backend(SolverResult(SolverStatus.OPTIMAL, 0.0, {"x_0": 1.0, "z": 1.0}))
    rows = [le(((1, 1.0),), 5.0, "helper")]
    reference = recorded(
        SolverResult(SolverStatus.OPTIMAL, 0.0, {}), model([integer("x_0"), var("z")], rows, objective)
    )

    def restatement_fails(offset: float) -> bool:
        verdict = assess(
            answer_of(1),
            reference,
            by_template({"x": "x_{row}"}),
            origin="t",
            objective_tolerance=Abs(9.0),
            restated_objective=reached + offset,
        )
        assert verdict.completed
        return verdict.failed(Check.RESTATEMENT)

    reached = assess(
        answer_of(1), reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=Abs(9.0)
    ).reached
    assert not restatement_fails(0.5 * KAPPA * weight)
    assert restatement_fails(1.5 * KAPPA * weight + 1e-12)


def test_a_whole_helper_is_rounded_and_an_owned_variable_or_a_continuous_helper_is_not(backend):
    backend(SolverResult(SolverStatus.OPTIMAL, 0.0, {"x_0": 1.0, "w": 0.4, "z": 0.4}))
    objective = LinearObjective(terms=((1, 1.0), (2, 1.0)), sense=ObjSense.MAXIMIZE)
    variables = [var("x_0", ub=3.0), integer("w"), var("z")]
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 0.4, {}), model(variables, [], objective))
    verdict = assess(answer_of(1.0), reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=Abs(1))
    assert verdict.point == {"x_0": 1.0, "w": 0.0, "z": 0.4}


def test_the_completion_backend_is_the_gurobi_replay_unless_one_is_set(backend):
    assert isinstance(completion_backend(), GurobiBackend)
    fake = backend(SolverResult(SolverStatus.OPTIMAL))
    assert completion_backend() is fake


def test_a_real_completion_of_an_absolute_value_reaches_the_optimum():
    if not GurobiBackend().available():
        pytest.skip("Gurobi not available — a completion solves with gurobipy")
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 3.0, {"x_0": 0.0, "z": 0.0}), abs_model())
    for x, reached in [(0, 3.0), (2, 1.0)]:
        verdict = assess(
            answer_of(x),
            reference,
            by_template({"x": "x_{row}"}),
            origin="t",
            objective_tolerance=Scaled(tolerance.ORACLE_GAP),
        )
        assert verdict.completed and verdict.reached == pytest.approx(reached, abs=1e-5)


def test_a_real_completion_of_an_epigraph_reaches_the_optimum_and_not_the_room_of_its_rows():
    """Maximize w under w <= 1000 x_0 + 500 x_1 at x = (1, 1): moved out by its room, the row would let w reach
    1500.0015, beyond an objective tolerance of 1e-4."""
    if not GurobiBackend().available():
        pytest.skip("Gurobi not available — a completion solves with gurobipy")
    row = LinearConstraint(terms=((2, 1.0), (0, -1000.0), (1, -500.0)), sense="<=", rhs=0.0, label="w_le")
    objective = LinearObjective(terms=((2, 1.0),), sense=ObjSense.MAXIMIZE)
    variables = [var("x_0", VarType.BINARY, ub=1.0), var("x_1", VarType.BINARY, ub=1.0), var("w", ub=2000.0)]
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 1500.0, {}), model(variables, [row], objective))
    verdict = assess(
        answer_of(1, 1),
        reference,
        by_template({"x": "x_{row}"}),
        origin="t",
        objective_tolerance=Abs(1e-4),
        restated_objective=1500.0,
    )
    assert verdict.completed and verdict.findings == () and verdict.reached == pytest.approx(1500.0, abs=1e-5)


@pytest.mark.parametrize(("printed", "failed"), [(0.7501, False), (0.7502, True)], ids=["on-the-grid", "one-unit-off"])
def test_a_rounded_column_next_to_a_bound_off_its_printed_grid_holds_and_one_unit_further_fails(printed, failed):
    """``x_0 <= 0.75005``, printed to four places: 0.7501 stands for [0.75005, 0.75015], which meets the bound."""
    reference = recorded(
        SolverResult(SolverStatus.OPTIMAL, 0.75005, {"x_0": 0.75005}),
        model(
            [var("x_0")], [le(((0, 1.0),), 0.75005, "cap")], LinearObjective(terms=((0, 1.0),), sense=ObjSense.MAXIMIZE)
        ),
    )
    answer = Answer.of([(printed,)], ["x"], rounded={"x": 4})
    verdict = assess(answer, reference, by_template({"x": "x_{row}"}), origin="t", objective_tolerance=Abs(0.0))
    assert verdict.failed(Check.CONSTRAINT) is failed


@pytest.mark.parametrize(
    ("domain", "value", "width", "checks"),
    [
        (Domain(var_type=VarType.INTEGER, lb=None, ub=None), 2.0, 0.0, []),
        (Domain(var_type=VarType.INTEGER, lb=None, ub=None), 2.5, 0.0, [Check.WHOLE]),
        (Domain(var_type=VarType.INTEGER, lb=None, ub=None), 2.5, 0.5, []),
        (Domain(var_type=VarType.INTEGER, lb=None, ub=None), math.inf, 0.0, [Check.WHOLE]),
        (Domain(var_type=VarType.BINARY, lb=0.0, ub=None), 1.0, 0.0, []),
        (Domain(var_type=VarType.BINARY, lb=0.0, ub=None), 0.0, 0.0, []),
        (Domain(var_type=VarType.BINARY, lb=0.0, ub=None), 2.0, 0.0, [Check.WHOLE]),
        (Domain(var_type=VarType.BINARY, lb=0.0, ub=0.0), 1.0, 0.0, [Check.BOUND]),
        (Domain(var_type=VarType.CONTINUOUS, lb=1.0, ub=None), 1.0 - 2e-6, 0.0, [Check.BOUND]),
        (Domain(var_type=VarType.CONTINUOUS, lb=1.0, ub=None), 1.0 - 5e-7, 0.0, []),
        (Domain(var_type=VarType.CONTINUOUS, lb=None, ub=1.0), 1.0 + 2e-6, 0.0, [Check.BOUND]),
        (Domain(var_type=VarType.CONTINUOUS, lb=0.0, ub=1.0), math.nan, 0.0, [Check.BOUND, Check.BOUND]),
        (Domain(var_type=VarType.INTEGER, lb=0, ub=2, values=range(0, 3, 2)), 1.0, 0.0, [Check.MEMBER]),
        (Domain(var_type=VarType.INTEGER, lb=0, ub=2, values=range(0, 3, 2)), 2.0, 0.0, []),
    ],
    ids=[
        "whole",
        "not-whole",
        "whole-within-rounding",
        "infinite",
        "binary-1",
        "binary-0",
        "binary-2",
        "binary-bound",
        "below",
        "at-lb",
        "above",
        "nan",
        "outside-domain",
        "in-domain",
    ],
)
def test_step_3_checks_a_value_against_its_domain(domain, value, width, checks):
    assert [f.check for f in domain_findings("x_0", value, domain, width, tolerance.SOLVER)] == checks


def test_step_3_names_a_binary_off_0_and_1():
    found = domain_findings("y", 2.0, Domain(var_type=VarType.BINARY, lb=0.0, ub=None), 0.0, 0.0)
    assert found[0].message == "y = 2.0 is not 0 or 1"


def test_step_2_finds_two_values_for_one_variable_and_reads_a_null_or_an_unknown_variable_as_none():
    placed = [
        Placed(variable="y", value=1.0, row=0, column="s"),
        Placed(variable="y", value=1.0 + 5e-7, row=1, column="s"),
        Placed(variable="y", value=1.0 + 2e-6, row=2, column="s"),
        Placed(variable=None, value=None, row=0, column="x"),
        Placed(variable="x_0", value=None, row=0, column="x"),
        Placed(variable="w", value=4.0, row=0, column="w"),
    ]
    domains = {
        "y": Domain(var_type=VarType.CONTINUOUS, lb=None, ub=None),
        "x_0": Domain(var_type=VarType.CONTINUOUS, lb=None, ub=None),
    }
    values, findings = read_cells(Answer.of([(1, 2, 3)], ["s", "x", "w"]), placed, domains)
    assert values == {"y": 1.0} and [f.message for f in findings] == ["y shows 1.0 and 1.000002 on two rows (row 2)"]


def test_step_2_widens_a_rounded_cell_and_a_missing_names_value_is_not_rounded():
    domain = {"x_0": Domain(var_type=VarType.INTEGER, lb=None, ub=None)}
    answer = Answer.of([(2.4,)], ["x"], rounded={"x": 0})
    assert read_cells(answer, [Placed(variable="x_0", value=2.4, row=0, column="x")], domain)[1] == ()
    assert read_cells(answer, [Placed(variable="x_0", value=2.4, row=-1, column="")], domain)[1] != ()


@pytest.mark.parametrize(
    ("name", "guarded"),
    [("x", True), ("x_9", True), ("x9", True), ("k", True), ("k_a", True), ("xy", False), ("x_0", False), ("z", False)],
)
def test_the_prefix_guard_takes_a_name_a_decision_or_an_answer_column_names_for_an_answers_variable(name, guarded):
    align = by_template({"x": "x_{row}"}, missing=0.0)
    align = mapped(lambda answer: [], lambda n: n == "x_0", decisions=["x"])
    found = prefix_findings([name], answer_of(1), align)
    assert bool(found) is guarded
    assert prefix_findings([name], answer_of(1), unaligned("why", decisions_printed=True)) == ()


def test_a_recorded_reference_guards_its_namespace():
    reference = recorded(two_rows_result(), two_rows())
    assert reference.namespace(answer_of(1), unaligned("why")) != ()
    assert reference.default_alignment() is None


# --------------------------------------------------------------------------- the language reference


def language_case():
    """Three rows in two classes of g, x whole in [0, 4] per class: 2 x(a) + x(b) <= 9 (a sum over the rows), maximize
    4 x(a) + x(b)."""
    from testkit.oracle.language import Col, Decision, Var, clause, le as lle, reduce

    rows = [{"g": "a", "w": 2.0}, {"g": "a", "w": 2.0}, {"g": "b", "w": 1.0}]
    anr = AnrModel(rows, [Decision("x", key=("g",), var_type=VarType.INTEGER, lb=0.0, ub=4.0)])
    clauses = [clause(lle(reduce("sum", Var("x")), 9), per=())]
    goal = Objective(ObjSense.MAXIMIZE, reduce("sum", Var("x") * Col("w")))
    return anr, clauses, goal


def language_verdict(cells, *, model_=None, optimum=None, objective=None):
    anr, clauses, goal = language_case()
    reference = language(model_ or anr, clauses, goal, optimum=optimum)
    answer = Answer.of_dicts(cells)
    objective = optimum is not None if objective is None else objective
    return assess(
        answer, reference, reference.default_alignment(), origin="t", objective_tolerance=Abs(1e-6), objective=objective
    )


def rows_of(*xs):
    return [{"g": g, "x": x} for g, x in zip("aab", xs)]


def test_the_language_reference_reads_an_answer_and_reaches_its_objective():
    verdict = language_verdict(rows_of(4, 4, 1), optimum=17.0)
    assert verdict.findings == () and verdict.reached == 17.0 and verdict.optimum == 17.0
    assert {(c.name, c.instance): v for c, v in verdict.values.items()} == {("x", 0): 4.0, ("x", 1): 1.0}


@pytest.mark.parametrize(
    ("cells", "check", "message"),
    [
        (rows_of(4, 4), Check.ALIGN, "2 result rows, expected 3"),
        (rows_of(4, 3, 1), Check.ONE_VALUE, "x shows 4.0 and 3.0 on one class (row 1)"),
        (rows_of(4, 4.5, 1), Check.ONE_VALUE, "x shows 4.0 and 4.5 on one class (row 1)"),
        (rows_of(3.5, 4, 1), Check.WHOLE, "x = 3.5 is not whole"),
        (rows_of(-1, -1, 1), Check.BOUND, "x = -1.0 is below 0.0"),
        (rows_of(5, 5, 0), Check.BOUND, "x = 5.0 is above 4.0"),
        (rows_of(4, 4, 2), Check.CONSTRAINT, "a generated clause is violated: "),
    ],
    ids=["rows", "one-value", "first-row-not-whole-then-one-value", "not-whole", "below", "above", "clause"],
)
def test_the_language_reference_stops_at_the_first_thing_wrong_in_the_oracles_words(cells, check, message):
    verdict = language_verdict(cells)
    assert checks_of(verdict) == [check] and verdict.findings[0].message.startswith(message)


def test_a_clause_text_names_its_instance_and_the_difference_of_its_sides():
    message = language_verdict(rows_of(4, 4, 2)).findings[0].message
    assert message.endswith("(left side - right side = 1.0)")


def test_a_continuous_decision_need_not_be_whole_and_an_unbounded_one_has_no_upper_bound():
    anr, clauses, goal = language_case()
    loose = model_with_decision(anr, "x", var_type=VarType.CONTINUOUS, ub=None)
    assert language_verdict(rows_of(3.5, 3.5, 1.5), model_=loose).findings == ()
    assert language_verdict(rows_of(4, 4, 1), model_=loose).findings == ()
    assert anr.decisions["x"].ub == 4.0


def test_a_row_in_no_class_must_be_null_and_a_missing_column_raises_key_error():
    from testkit.oracle.language import Decision

    anr = AnrModel([{"g": "a"}, {"g": None}], [Decision("x", key=("g",))])
    ref = language(anr, [], None)
    keywords = dict(origin="t", objective_tolerance=EXACT, objective=False)
    assert assess(Answer.of_dicts([{"x": 1}, {"x": None}]), ref, ref.default_alignment(), **keywords).findings == ()
    verdict = assess(Answer.of_dicts([{"x": 1}, {"x": 2}]), ref, ref.default_alignment(), **keywords)
    assert [f.message for f in verdict.findings] == ["x has no value on row 1 (D5), shows 2"]
    with pytest.raises(KeyError, match="'x'"):
        assess(Answer.of_dicts([{"x": 1}, {"y": None}]), ref, ref.default_alignment(), **keywords)


def test_the_language_reference_has_its_variables_its_sense_and_no_namespace():
    anr, clauses, goal = language_case()
    reference = language(anr, clauses, goal)
    assert reference.sense is ObjSense.MAXIMIZE and language(anr, clauses, None).sense is None
    assert list(reference.variables().values()) == [Domain(var_type=VarType.INTEGER, lb=0.0, ub=4.0)] * 2
    assert reference.namespace(answer_of(1), unaligned("why")) == () and reference.optimum is None
    align = reference.default_alignment()
    assert align.decisions == {"x"} and align.owns(next(iter(reference.variables()))) and not align.owns("x_0")
    assert align.missing("x") is None and reference.with_model(anr).model is anr


# --------------------------------------------------------------------------- the enumerated reference


def enumerated_case(**keywords):
    """x0, x1 in 0..2 with x0 + x1 <= 3, maximizing 2 x0 + x1: the optimum is 5 at (2, 1)."""
    return enumerated(
        {"x0": range(3), "x1": range(3)}, lambda a: a["x0"] + a["x1"] <= 3, lambda a: 2 * a["x0"] + a["x1"], **keywords
    )


def enumerated_verdict(rows, reference=None) -> Verdict:
    reference = reference or enumerated_case()
    return assess(
        Answer.of_dicts(rows), reference, reference.default_alignment(), origin="t", objective_tolerance=EXACT
    )


@pytest.mark.parametrize(
    ("rows", "checks", "message"),
    [
        ([{"x": 2}, {"x": 1}], [], None),
        ([{"x": 2}, {"x": 0}], [Check.OPTIMUM], "DeciDB's answer reaches 4, and the optimum is 5 (room 0)"),
        ([{"x": 2.5}, {"x": 0}], [Check.WHOLE], "not whole: {'x0': 2.5, 'x1': 0}"),
        ([{"x": 2}, {"x": 2}], [Check.CONSTRAINT], "DeciDB's answer violates a constraint: {'x0': 2, 'x1': 2}"),
        ([{"x": 3}, {"x": 0}], [Check.MEMBER, Check.OPTIMUM], "x0 = 3 is outside its domain"),
    ],
    ids=["optimal", "worse", "not-whole", "infeasible", "outside"],
)
def test_the_enumerated_reference_judges_each_step_exactly(rows, checks, message):
    verdict = enumerated_verdict(rows)
    assert checks_of(verdict) == checks
    assert message is None or verdict.findings[0].message == message


def test_the_enumerated_reference_reads_a_query_wide_decision_once_and_its_rows_must_agree():
    reference = enumerated({"s": range(3), "x0": range(3)}, lambda a: True, lambda a: a["s"] + a["x0"])
    assert enumerated_verdict([{"s": 2, "x": 2}], reference).values == {"s": 2, "x0": 2}
    verdict = enumerated_verdict([{"s": 2, "x": 2}, {"s": 1, "x": 2}], reference)
    assert checks_of(verdict) == [Check.ONE_VALUE]
    assert verdict.findings[0].message == "query-wide s differs across rows: [{'s': 2, 'x': 2}, {'s': 1, 'x': 2}]"


def test_the_enumerated_reference_minimizes_and_knows_its_domains():
    reference = enumerated_case(maximize=False)
    assert reference.sense is ObjSense.MINIMIZE and reference.optimum == 0 and enumerated_case().optimum == 5
    assert reference.variables()["x0"] == Domain(var_type=VarType.INTEGER, lb=0, ub=2, values=range(3))
    assert enumerated({"x0": range(0)}, bool, len).variables()["x0"].lb is None
    assert reference.namespace(answer_of(1), unaligned("why")) == ()
    align = reference.default_alignment()
    assert align.decisions == {"x"} and align.owns("x0") and align.missing("x0") is None
    query_wide = enumerated({"s": range(2), "x0": range(2)}, bool, len).default_alignment()
    assert query_wide.decisions == {"s", "x"}


def test_an_assignment_is_judged_by_its_names_with_no_domain():
    reference = assignment(["x0", "y"], lambda a: a["x0"] < a["y"], lambda a: a["x0"] + a["y"])
    verdict = assess(
        Answer.of_dicts([{"x0": 1.0, "y": 2}]),
        reference,
        reference.default_alignment(),
        origin="t",
        objective_tolerance=EXACT,
        objective=False,
    )
    assert verdict.findings == () and verdict.reached == 3 and verdict.values == {"x0": 1.0, "y": 2}
    assert reference.default_alignment().decisions == {"x0", "y"}


# --------------------------------------------------------------------------- the cross-backend invariant


def test_two_backends_whose_objectives_lie_ten_solver_rooms_apart_disagree():
    edits = [{"subject": "x <= 4"}]
    far = 7.0 + 10 * Scaled(tolerance.SOLVER).room(7.0)
    near = 7.0 + 0.5 * Scaled(tolerance.SOLVER).room(7.0)
    results = {"gurobi": {"edits": edits, "achievable_objective": "7.0"}, "highs": {"edits": edits}}
    results["highs"]["achievable_objective"] = str(near)
    assert_backends_agree(results, "near")
    results["highs"]["achievable_objective"] = str(far)
    with pytest.raises(AssertionError, match="promise a different payoff"):
        assert_backends_agree(results, "far")


# --------------------------------------------------------------------------- the mutants (Level 1)


def judged(answer: Answer, reference, align: Alignment, **keywords) -> Judgment:
    """The judgment a listener hears of when ``answer`` is judged, raising nothing."""
    heard: list[Judgment] = []
    add_judgment_listener(heard.append)
    try:
        judge(answer, reference, align, origin="t", checks=frozenset(), **keywords)
    finally:
        remove_judgment_listener(heard.append)
    return heard[0]


def first_steps(judgment: Judgment, **keywords) -> dict[tuple[str, str], list[Check]]:
    """Each mutant of ``judgment`` by (operator, path), with the checks its verdict fails."""
    return {
        (mutant.operator, mutant.path): checks_of(assess_mutant(judgment, mutant))
        for mutant in mutants(judgment, **keywords)
    }


def slack_rows() -> RecordedModel:
    """two_rows with a second row, x_0 + x_1 >= 1, that holds at (3, 1) with slack 3."""
    floor = LinearConstraint(terms=((0, 1.0), (1, 1.0)), sense=">=", rhs=1.0, label="floor")
    return replace(two_rows(), constraints=two_rows().constraints + (floor,))


def slack_judgment(**keywords) -> Judgment:
    reference = recorded(two_rows_result(), slack_rows())
    align = by_template({"x": "x_{row}"})
    return judged(answer_of(3, 1), reference, align, objective_tolerance=EXACT, **keywords)


def test_each_mutant_of_a_recorded_model_fails_at_its_step_on_the_direct_path():
    judgment = slack_judgment()
    assert judgment.verdict.findings == ()
    assert first_steps(judgment) == {
        ("M3", "direct"): [Check.OPTIMUM],
        ("M1", "direct"): [Check.CONSTRAINT],
        ("M4", "direct"): [Check.BOUND],
        ("M6", "direct"): [Check.OPTIMUM],
    }


def test_a_binding_row_gives_no_flipped_sense_and_an_equality_row_none_either():
    reference = recorded(two_rows_result(), two_rows())
    judgment = judged(answer_of(3, 1), reference, by_template({"x": "x_{row}"}), objective_tolerance=EXACT)
    assert ("M1", "direct") not in first_steps(judgment)
    equal = LinearConstraint(terms=((0, 1.0),), sense="=", rhs=3.0, label="pin")
    pinned = recorded(two_rows_result(), replace(two_rows(), constraints=(equal,)))
    judgment = judged(answer_of(3, 1), pinned, by_template({"x": "x_{row}"}), objective_tolerance=Abs(10.0))
    assert ("M1", "direct") not in first_steps(judgment)


@pytest.mark.parametrize(("factor", "found"), [(0.99, True), (1.01, False)], ids=["beyond", "within"])
def test_a_flipped_sense_needs_slack_beyond_ten_times_its_room(factor, found):
    """floor holds with slack 3 at (3, 1); its room is SOLVER times its scale 4, plus 2 w for the rounding width w."""
    width = factor * (3.0 / FACTOR - SOLVER * 4.0) / 2.0
    rows = evaluate(slack_rows(), {"x_0": 3.0, "x_1": 1.0}, {"x_0": width, "x_1": width}).rows
    assert (mutants_module._slack_row(rows) is not None) is found


@pytest.mark.parametrize(
    ("objective", "kept"),
    [(100.0, ["M2", "M5"]), (7.0, [])],
    ids=["optimum-moved", "optimum-within-the-room"],
)
def test_full_mode_drops_a_binding_row_and_flips_the_objective_and_keeps_each_that_moves_the_optimum(
    backend, objective, kept
):
    fake = backend(SolverResult(SolverStatus.OPTIMAL, objective, {"x_0": 3.0, "x_1": 3.0}))
    judgment = slack_judgment()
    assert [m.operator for m in mutants(judgment)].count("M2") == 0 and fake.solved == []
    found = {m.operator: m for m in mutants(judgment, full=True) if m.operator in ("M2", "M5")}
    assert sorted(found) == kept
    assert [len(m.constraints) for m in fake.solved] == [1, 2]  # cap dropped, then the objective flipped
    assert [row.label for row in fake.solved[0].constraints] == ["floor"]
    assert fake.solved[1].objective.sense is ObjSense.MINIMIZE
    for mutant in found.values():
        assert checks_of(assess_mutant(judgment, mutant)) == [Check.OPTIMUM]


@pytest.mark.parametrize(
    "result",
    [SolverResult(SolverStatus.INFEASIBLE), SolverResult(SolverStatus.OPTIMAL, None, {})],
    ids=["not-optimal", "no-objective"],
)
def test_a_solve_again_that_finds_no_optimum_gives_no_mutant(backend, result):
    backend(result)
    assert not [m for m in mutants(slack_judgment(), full=True) if m.operator in ("M2", "M5")]


def test_full_mode_drops_the_first_binding_row_that_is_not_an_equality(backend):
    fake = backend(SolverResult(SolverStatus.OPTIMAL, 100.0, {"x_0": 3.0, "x_1": 3.0}))
    pin = LinearConstraint(terms=((0, 1.0),), sense="=", rhs=3.0, label="pin")
    reference = recorded(two_rows_result(), replace(slack_rows(), constraints=(pin,) + slack_rows().constraints))
    judgment = judged(answer_of(3, 1), reference, by_template({"x": "x_{row}"}), objective_tolerance=EXACT)
    assert "M2" in [m.operator for m in mutants(judgment, full=True)]
    assert [row.label for row in fake.solved[0].constraints] == ["pin", "floor"]


def test_full_mode_with_no_binding_row_only_flips_the_objective(backend):
    fake = backend(SolverResult(SolverStatus.OPTIMAL, 100.0, {"x_0": 3.0, "x_1": 3.0}))
    reference = recorded(two_rows_result(), slack_rows())
    judgment = judged(answer_of(2, 1), reference, by_template({"x": "x_{row}"}), objective_tolerance=Abs(10.0))
    assert [m.operator for m in mutants(judgment, full=True) if m.operator in ("M2", "M5")] == ["M5"]
    assert len(fake.solved) == 1


def completion_judgment(backend) -> tuple[Judgment, FakeBackend]:
    """abs_model, after a first row x_0 >= -3, at x_0 = 2, completed to z = 2: the first row holds with slack 5 over
    the answer's variable alone, above binds, below holds with slack 4."""
    fake = backend(SolverResult(SolverStatus.OPTIMAL, 1.0, {"x_0": 2.0, "z": 2.0}))
    first = LinearConstraint(terms=((0, 1.0),), sense=">=", rhs=-3.0, label="first")
    floored = replace(abs_model(), constraints=(first,) + abs_model().constraints)
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 3.0, {"x_0": 0.0, "z": 0.0}), floored)
    judgment = judged(answer_of(2), reference, by_template({"x": "x_{row}"}), objective_tolerance=Abs(10.0))
    return judgment, fake


def test_each_mutant_of_a_completed_judgment_fails_at_its_step_on_the_completion_path_and_solves_nothing(backend):
    judgment, fake = completion_judgment(backend)
    assert judgment.verdict.findings == () and judgment.verdict.completed
    assert first_steps(judgment) == {
        ("M3", "completion"): [Check.OPTIMUM],
        ("M1", "direct"): [Check.CONSTRAINT],
        ("M1", "completion"): [Check.CONSTRAINT],
        ("M4", "completion"): [Check.BOUND],
    }
    assert len(fake.solved) == 1
    flipped = {m.path: m.reference for m in mutants(judgment) if m.operator == "M1"}
    assert [row.sense for row in flipped["direct"].model.constraints] == ["<=", ">=", ">="]
    assert [row.sense for row in flipped["completion"].model.constraints] == [">=", ">=", "<="]
    assert flipped["completion"].at == {"x_0": 2.0, "z": 2.0}


def test_a_judgment_whose_completion_went_undecided_keeps_its_mutants_undecided(backend):
    backend(SolverResult(SolverStatus.OPTIMAL, 1.0, {}), usable=False)
    reference = recorded(SolverResult(SolverStatus.OPTIMAL, 3.0, {"x_0": 0.0, "z": 0.0}), abs_model())
    judgment = judged(answer_of(2), reference, by_template({"x": "x_{row}"}), objective_tolerance=Abs(10.0))
    assert judgment.verdict.findings == () and not judgment.verdict.completed
    moved = next(m for m in mutants(judgment) if m.operator == "M3")
    assert moved.reference.at is None and Check.OPTIMUM in assess_mutant(judgment, moved).undecided


def test_a_rounded_answer_widens_each_mutant_by_the_room_its_rounding_brings():
    """x printed to 0 places stands for x +- 0.5: the objective's room is 1.5, floor's room more than 3 / 10."""
    reference = recorded(two_rows_result(), slack_rows())
    answer = answer_of(3, 1, rounded={"x": 0})
    judgment = judged(answer, reference, by_template({"x": "x_{row}"}), objective_tolerance=EXACT)
    assert judgment.verdict.findings == () and judgment.verdict.objective_room == 1.5
    found = {m.operator: m for m in mutants(judgment)}
    assert sorted(found) == ["M3", "M4", "M6"]
    assert found["M3"].reference.optimum == 7.0 + FACTOR * 1.5
    assert found["M4"].reference.model.variables[0].ub == 3.0 - FACTOR * (SOLVER + 0.5)
    assert checks_of(assess_mutant(judgment, found["M4"])) == [Check.BOUND]


def test_a_helper_row_needs_slack_beyond_ten_times_its_certificate_room(backend):
    """At z = 2 + s, above holds with slack s: kept beside below's 4 - s only when s is beyond 10 times its room."""
    scale = 4.0
    edge = FACTOR * (SOLVER + KAPPA) * scale
    for slack, rows in [(1.01 * edge, 2), (0.99 * edge, 1)]:
        backend(SolverResult(SolverStatus.OPTIMAL, 1.0 - slack, {"x_0": 2.0, "z": 2.0 + slack}))
        reference = recorded(SolverResult(SolverStatus.OPTIMAL, 3.0, {"x_0": 0.0, "z": 0.0}), abs_model())
        judgment = judged(answer_of(2), reference, by_template({"x": "x_{row}"}), objective_tolerance=Abs(10.0))
        assert judgment.verdict.findings == ()
        rows_of_m1 = [m for m in mutants(judgment) if m.operator == "M1"]
        assert len(rows_of_m1) == 1
        assert rows_of_m1[0].reference.model.constraints[0].sense == ("<=" if rows == 2 else ">=")


def test_a_recorded_reference_without_its_model_moves_only_its_optimum():
    reference = recorded(two_rows_result())
    align = unaligned("why", decisions_printed=True)
    judgment = judged(answer_of(3, 1), reference, align, objective_tolerance=EXACT, restated_objective=7.0)
    assert first_steps(judgment) == {("M3", "direct"): [Check.RESTATED]}


def test_a_judgment_with_no_optimum_has_no_moved_optimum_and_identical_rows_no_shift():
    reference = assignment(["a", "b"], lambda v: v["a"] <= v["b"], lambda v: v["a"] + v["b"])
    answer = Answer.of_dicts([{"a": 1, "b": 2}])
    judgment = judged(answer, reference, reference.default_alignment(), objective_tolerance=EXACT, objective=False)
    assert first_steps(judgment) == {("M1", "direct"): [Check.CONSTRAINT]}


def test_the_language_references_mutants_fail_at_their_steps():
    anr, clauses, goal = language_case()
    reference = language(anr, clauses, goal, optimum=13.0)
    judgment = judged(
        Answer.of_dicts(rows_of(3, 3, 1)), reference, reference.default_alignment(), objective_tolerance=Abs(1e-6)
    )
    assert judgment.verdict.findings == ()
    assert first_steps(judgment) == {
        ("M3", "direct"): [Check.OPTIMUM],
        ("M1", "direct"): [Check.CONSTRAINT],
        ("M4", "direct"): [Check.BOUND],
        ("M6", "direct"): [Check.ONE_VALUE],
    }
    bound = next(m for m in mutants(judgment) if m.operator == "M4")
    assert bound.reference.model.decisions["x"].ub == 3.0 - FACTOR * SOLVER and anr.decisions["x"].ub == 4.0


def test_an_instance_with_no_flipped_sense_is_never_flipped():
    from testkit.oracle.language import Var, clause, le as lle, ne, reduce

    anr, _, goal = language_case()
    clauses = [clause(ne(reduce("sum", Var("x")), 0), per=()), clause(lle(reduce("sum", Var("x")), 9), per=())]
    reference = language(anr, clauses, goal)
    answer = Answer.of_dicts(rows_of(3, 3, 1))
    judgment = judged(answer, reference, reference.default_alignment(), objective_tolerance=EXACT, objective=False)
    flipped = next(m for m in mutants(judgment) if m.operator == "M1")
    assert flipped.reference.flipped == 1 and checks_of(assess_mutant(judgment, flipped)) == [Check.CONSTRAINT]


def test_a_binding_instance_gives_no_flipped_sense_and_a_lower_bound_above_the_value_is_lowered():
    anr, clauses, goal = language_case()
    raised = model_with_decision(anr, "x", lb=5.0)
    reference = language(raised, clauses, goal, optimum=17.0)
    answer = Answer.of_dicts(rows_of(4, 4, 1))
    verdict = assess(
        answer, reference, language(anr, clauses, goal).default_alignment(), origin="t", objective_tolerance=Abs(1e-6)
    )
    judgment = Judgment(
        answer=answer,
        reference=reference,
        align=language(anr, clauses, goal).default_alignment(),
        objective_tolerance=Abs(1e-6),
        restated_objective=None,
        objective=True,
        verdict=verdict,
    )
    found = {m.operator: m for m in mutants(judgment)}
    assert "M1" not in found and found["M4"].reference.model.decisions["x"].lb == 4.0


def test_the_enumerated_references_mutants_fail_at_their_steps():
    reference = enumerated_case()
    judgment = judged(
        Answer.of_dicts([{"x": 2}, {"x": 1}]), reference, reference.default_alignment(), objective_tolerance=EXACT
    )
    assert first_steps(judgment) == {
        ("M3", "direct"): [Check.OPTIMUM],
        ("M1", "direct"): [Check.CONSTRAINT],
        ("M4", "direct"): [Check.MEMBER],
        ("M6", "direct"): [Check.OPTIMUM],
    }
    moved = next(m for m in mutants(judgment) if m.operator == "M3")
    assert moved.reference.optimum == 5.0 + FACTOR * SOLVER * 5.0
    shrunk = next(m for m in mutants(judgment) if m.operator == "M4")
    assert list(shrunk.reference.domains["x0"]) == [0, 1] and shrunk.reference.known == 5.0
    assert next(m for m in mutants(judgment) if m.operator == "M6").reference.known == 5.0


def test_a_minimized_optimum_moves_down_and_by_ten_times_a_room_wider_than_the_solvers():
    reference = enumerated_case(maximize=False)
    judgment = judged(
        Answer.of_dicts([{"x": 0}, {"x": 0}]), reference, reference.default_alignment(), objective_tolerance=Abs(0.5)
    )
    moved = next(m for m in mutants(judgment) if m.operator == "M3")
    assert moved.reference.optimum == -FACTOR * 0.5


def test_an_unbounded_optimum_is_not_moved_and_an_unknown_reference_cannot_be():
    judgment = slack_judgment()
    infinite = replace(judgment, verdict=replace(judgment.verdict, optimum=math.inf))
    assert "M3" not in [m.operator for m in mutants(infinite)]
    with pytest.raises(TypeError, match="no optimum to move on object"):
        mutants_module._with_optimum(object(), 1.0)


def test_a_shift_moves_only_the_decision_cells_and_needs_two_rows_that_differ():
    align = by_template({"x": "x_{row}"})
    assert mutants_module._shifted(answer_of(3, 1, 2), align).rows == ((10, 1), (20, 2), (30, 3))
    assert mutants_module._shifted(answer_of(1, 1), align) is None
    assert mutants_module._shifted(answer_of(3, 1), unaligned("why")) is None


# --------------------------------------------------------------------------- the mutants on the suite (Level 2)


def test_the_level_2_listener_counts_a_kill_a_survivor_and_a_raise(monkeypatch):
    counter = judge_mutants.MutantCounter()
    counter(slack_judgment())
    symmetric = enumerated(
        {"x0": range(3), "x1": range(3)}, lambda a: a["x0"] + a["x1"] <= 3, lambda a: a["x0"] + a["x1"]
    )
    counter(
        judged(
            Answer.of_dicts([{"x": 2}, {"x": 1}]), symmetric, symmetric.default_alignment(), objective_tolerance=EXACT
        )
    )
    counter(two_rows_judgment_failing())
    records = {(r["origin"], r["operator"], r["path"]): r for r in counter.records()}
    assert records[("t", "M1", "direct")] == {
        "origin": "t",
        "operator": "M1",
        "path": "direct",
        "applied": 2,
        "killed": 2,
        "survived": 0,
        "raised": 0,
    }
    assert records[("t", "M6", "direct")]["survived"] == 1 and records[("t", "M6", "direct")]["killed"] == 1

    def refuse(judgment, mutant):
        raise KeyError(mutant.operator)

    monkeypatch.setattr(judge_mutants, "assess_mutant", refuse)
    raising = judge_mutants.MutantCounter()
    raising(slack_judgment())
    assert {r["operator"]: (r["killed"], r["raised"]) for r in raising.records()} == {
        "M1": (1, 1),
        "M3": (1, 1),
        "M4": (1, 1),
        "M6": (1, 1),
    }


def test_the_level_2_listener_leaves_the_kits_own_tests_out():
    from types import SimpleNamespace

    counter = judge_mutants.MutantCounter()
    counter.pytest_runtest_protocol(SimpleNamespace(nodeid=judge_mutants.KIT_TESTS + "test_x.py::test_y"), None)
    counter(slack_judgment())
    assert counter.records() == []
    counter.pytest_runtest_protocol(SimpleNamespace(nodeid="suites/language/test_x.py::test_y"), None)
    counter(slack_judgment())
    assert counter.records() != []


def two_rows_judgment_failing() -> Judgment:
    reference = recorded(two_rows_result(), two_rows())
    return judged(answer_of(3, 2), reference, by_template({"x": "x_{row}"}), objective_tolerance=EXACT)


def test_full_mode_reaches_the_solved_again_mutants(backend):
    backend(SolverResult(SolverStatus.OPTIMAL, 100.0, {"x_0": 3.0, "x_1": 3.0}))
    counter = judge_mutants.MutantCounter(full=True)
    counter(slack_judgment())
    assert {"M2", "M5"} <= {r["operator"] for r in counter.records()}


@pytest.mark.parametrize(
    ("suite_log", "worker", "where"),
    [(True, None, "log/judge_mutants.json"), (False, "gw1", "results/judge_mutants_gw1.json")],
    ids=["controller-beside-the-suite-log", "worker-in-results"],
)
def test_the_level_2_listener_writes_its_records_where_the_run_logs(tmp_path, monkeypatch, suite_log, worker, where):
    import json
    from types import SimpleNamespace

    if suite_log:
        monkeypatch.setenv("DECIDB_SUITE_LOG", str(tmp_path / "log"))
    else:
        monkeypatch.delenv("DECIDB_SUITE_LOG", raising=False)
    config = SimpleNamespace(rootpath=tmp_path)
    if worker:
        config.workerinput = {"workerid": worker}
    registered = []
    config.getoption = {"judge_mutants_full": False}.__getitem__
    config.pluginmanager = SimpleNamespace(register=lambda plugin, name: registered.append((plugin, name)))
    judge_mutants.pytest_configure(config)
    counter, name = registered[0]
    assert name == "decidb-judge-mutants" and not counter.full
    slack_judgment()
    counter.pytest_sessionfinish(SimpleNamespace(config=config))
    slack_judgment()
    records = json.loads((tmp_path / where).read_text(encoding="utf-8"))
    assert {r["operator"] for r in records} == {"M1", "M3", "M4", "M6"} and records[0]["applied"] == 1
    assert counter.records() == records  # the second judgment came after the session, unheard


# --------------------------------------------------------------------------- the adapters


@pytest.fixture
def heard():
    """The judgments a listener hears during the test."""
    judgments: list[Judgment] = []
    add_judgment_listener(judgments.append)
    yield judgments
    remove_judgment_listener(judgments.append)


def compare(rows, *, objective=7.0, status=SolverStatus.OPTIMAL, tolerance=1e-4, **keywords):
    """compare_solutions on rows (k, x) against an oracle whose x_0, x_1 are 3 and 1, maximizing 2 x_0 + x_1 with each x
    in [0, 3]; the stand-in backend answers ``status`` and ``objective``."""
    keywords.setdefault("coeff_fn", lambda row: {"x": 2.0 if row[0] == 10 else 1.0})
    oracle = RecordingSolver(FakeBackend(SolverResult(status, objective, {"x_0": 3.0, "x_1": 1.0})))
    oracle.create_model("compare")
    for name in ("x_0", "x_1"):
        oracle.add_variable(name, VarType.CONTINUOUS, lb=0.0, ub=3.0)
    oracle.set_objective({"x_0": 2.0, "x_1": 1.0}, ObjSense.MAXIMIZE)
    result = oracle.solve()
    return compare_solutions(rows, ["k", "x"], result, [(10,), (20,)], ["x"], tolerance=tolerance, **keywords)


def restated(heard):
    """The judgment compare_solutions makes of its restated objective, apart from its strict one."""
    (judgment,) = [j for j in heard if j.verdict.origin == "compare_solutions"]
    return judgment


@pytest.mark.parametrize(
    ("objective", "raised"), [(7.0 + 1e-4, False), (math.nextafter(7.0 + 1e-4, math.inf), True)], ids=["at", "past"]
)
def test_compare_solutions_raises_its_text_past_its_tolerance_and_publishes_the_restated_objective(
    heard, objective, raised
):
    rows = [(10, 3.0), (20, 1.0)]
    if raised:
        with pytest.raises(AssertionError) as error:
            compare(rows, objective=objective)
        assert type(error.value) is AssertionError
        assert str(error.value) == (
            f"Objective mismatch: DeciDB=7.000000, Oracle={objective:.6f}, diff={abs(7.0 - objective):.6f} "
            "(tolerance=0.0001)"
        )
    else:
        assert compare(rows, objective=objective).status == "identical"
    judgment = restated(heard)
    assert judgment.restated_objective == 7.0
    assert judgment.objective_tolerance == Abs(1e-4) and judgment.verdict.unaligned is not None
    assert checks_of(judgment.verdict) == ([Check.RESTATED] if raised else [])


def test_compare_solutions_keeps_its_status_assert_and_its_value_error(heard):
    with pytest.raises(AssertionError, match="Oracle did not find optimal solution: SolverStatus.INFEASIBLE"):
        compare([(10, 3.0)], status=SolverStatus.INFEASIBLE)
    with pytest.raises(ValueError, match="pass either coeff_fn"):
        compare([(10, 3.0)], coeff_fn=None)
    assert heard == []
    result = compare([(10, 1.0), (20, 3.0)], objective=5.0, decidb_objective_fn=lambda rows, cols: 5.0)
    assert result.status == "optimal" and result.decidb_vector == [1.0, 3.0] and result.oracle_vector == [3.0, 1.0]


def test_judge_assignment_returns_the_objective_and_raises_the_brute_force_judges_texts(heard):
    feasible, objective = (lambda a: a["x0"] <= a["y"]), (lambda a: a["x0"] + a["y"])
    assert judge_assignment({"x0": 1.0, "y": 2}, feasible, objective) == 3
    with pytest.raises(AssertionError) as error:
        judge_assignment({"x0": 1.5, "y": 2}, feasible, objective)
    assert type(error.value) is AssertionError and str(error.value) == "not whole: {'x0': 1.5, 'y': 2}"
    with pytest.raises(AssertionError, match=r"^DeciDB's answer violates a constraint: \{'x0': 3, 'y': 2\}$"):
        judge_assignment({"x0": 3, "y": 2}, feasible, objective)
    assert [j.verdict.origin for j in heard] == ["judge_assignment"] * 3 and heard[0].verdict.optimum is None


def rows_judged(rows, **keywords):
    """x0, x1 in 0..2 with x0 + x1 <= 3, maximizing 2 x0 + x1: the optimum is 5 at (2, 1)."""
    keywords.setdefault("feasible", lambda a: a["x0"] + a["x1"] <= 3)
    keywords.setdefault("objective", lambda a: 2 * a["x0"] + a["x1"])
    return judge_rows(rows, {"x0": range(3), "x1": range(3)}, **keywords)


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([{"x": 2}, {"x": 0.5}], "not whole: {'x0': 2, 'x1': 0.5}"),
        ([{"x": 2}, {"x": 2}], "DeciDB's answer violates a constraint: {'x0': 2, 'x1': 2}"),
        ([{"x": 2}, {"x": 0}], ""),
    ],
    ids=["not-whole", "constraint", "missed-optimum"],
)
def test_judge_rows_raises_the_brute_force_judges_texts(heard, rows, message):
    with pytest.raises(AssertionError) as error:
        rows_judged(rows)
    assert type(error.value) is AssertionError and str(error.value) == message
    assert heard[0].verdict.origin == "judge_rows"


def test_judge_rows_passes_the_optimum_and_a_query_wide_value_must_agree(heard):
    assert rows_judged([{"x": 2}, {"x": 1}]) is None and heard[0].verdict.findings == ()
    domains = {"s": range(2), "x0": range(2)}
    with pytest.raises(AssertionError, match=r"^query-wide s differs across rows: \[\{'s': 0, 'x': 1\}"):
        judge_rows([{"s": 0, "x": 1}, {"s": 1, "x": 1}], domains, bool, len)


def test_judge_rows_minimizes_when_asked():
    assert rows_judged([{"x": 0}, {"x": 0}], maximize=False) is None
    with pytest.raises(AssertionError):
        rows_judged([{"x": 0}, {"x": 0}])


def test_judge_rows_reads_no_domain_membership_as_the_brute_force_judge_did(heard):
    """A value outside its domain, at the optimum's objective, passes: only the objective is compared."""
    assert rows_judged([{"x": 7}, {"x": 1}], feasible=lambda a: True, objective=lambda a: 4) is None
    assert checks_of(heard[0].verdict) == [Check.MEMBER]


def language_judged(cells):
    anr, clauses, goal = language_case()
    return judge_language(anr, cells, clauses, goal)


@pytest.mark.parametrize(
    ("cells", "message"),
    [
        (rows_of(4, 4), "2 result rows, expected 3"),
        (rows_of(3.5, 3.5, 1), "x = 3.5 is not whole"),
        (rows_of(-1, -1, 1), "x = -1.0 is below 0.0"),
        (rows_of(5, 5, 0), "x = 5.0 is above 4.0"),
        (rows_of(4, 4, 2), "a generated clause is violated: "),
    ],
    ids=["rows", "not-whole", "below", "above", "clause"],
)
def test_judge_language_raises_the_language_oracles_texts(heard, cells, message):
    with pytest.raises(AssertionError) as error:
        language_judged(cells)
    assert type(error.value) is AssertionError and str(error.value).startswith(message)
    assert heard[0].verdict.origin == "judge_language"


def test_judge_language_returns_the_objective_reached():
    assert language_judged(rows_of(4, 4, 1)) == 17.0
    assert language_judged(rows_of(3, 3, 1)) == 13.0
