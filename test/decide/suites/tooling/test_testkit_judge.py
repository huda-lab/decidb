"""The suite's named tolerances and their forms (``testkit/oracle/tolerance.py``), and a recorded model read at an
answer's values, the copy of it that fixes the answer's variables and the edits that change it in one stated way
(``testkit/oracle/evaluate.py``).

No test solves a model or reads the suite's oracle cache: each builds a small ``RecordedModel`` and checks what a
function returns. One test runs the binary on an in-memory database, in a process of its own that writes no suite-log
record, to read the DeciDB setting that ``L0`` mirrors.
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Sequence
from dataclasses import replace

import pytest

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
from testkit.oracle.language import AnrModel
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
    Variable,
    VarType,
)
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
