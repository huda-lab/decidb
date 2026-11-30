"""A recorded model (``testkit/oracle/model.py``) read at the values of its variables, the copy of it that fixes the
variables an answer gives, and the edits that change it in one stated way.

``evaluate`` reads each row and the objective at the values. A row whose variables all have a value gets a
``RowCheck``; a row that reads a variable without one (a helper the answer does not show) is pending. An indicator row
binds only when its indicator variable is at the row's indicator value, within ``SOLVER``; a row that does not bind is
in neither list. A row's room is ``SOLVER`` times its scale, ``max(1, |rhs|, Σ|term|)``, with ``QUADRATIC`` in place
of ``SOLVER`` on a row with a quadratic term, plus the room rounding brings. A value printed to ``k`` places stands for
the interval of half-width ``h = 0.5·10^-k`` around it (interval arithmetic), which moves a linear term ``c·v`` by up
to ``|c|·h`` and a quadratic term ``q·vᵢ·vⱼ`` by up to ``|q|·(|vⱼ|hᵢ + |vᵢ|hⱼ + hᵢhⱼ)``; the objective's room is the
same sum over its terms.

``fixed_copy`` is the model a completion solves to find values for the helpers. It fixes every owned variable, an
INTEGER or BINARY one to ``round(v)``, a continuous one to ``v``, or, when its value is printed rounded, boxes it to
``[v - h, v + h] ∩ [lb, ub]``. Helpers keep their types and bounds, and the objective stays. Every row but those left
out is kept as recorded with ``moved_out=False``; otherwise its right-hand side moves out by ``SOLVER`` (``QUADRATIC``
on a quadratic row) times ``max(1, |rhs|, Σ|term|)`` over the terms whose variables are all owned, an equality becoming
the range around its right-hand side. ``audit_fixed_copy`` checks a copy: each owned variable fixed to its value or
boxed within its rounding, each helper with its recorded bounds; anything else is a ``RuntimeError``, since a copy that
leaves an owned variable free lets the solver repair the answer.

``with_flipped_sense``, ``without_row``, ``with_bound`` and ``with_flipped_objective`` each change a model in one
stated way, making a mutant of it (mutation testing).

A value is given by variable name and read as the replay reports it: where two variables share a name, the name stands
for the newer one, and the older has no value.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Final, TypeAlias, TypeVar

from testkit.oracle.model import (
    Coefficients,
    Constraint,
    IndicatorConstraint,
    LinearConstraint,
    LinearObjective,
    ModelObjective,
    ObjSense,
    QuadraticCoefficients,
    QuadraticConstraint,
    QuadraticObjective,
    RecordedModel,
    Variable,
    VarRef,
    VarType,
)
from testkit.oracle.tolerance import QUADRATIC, SOLVER, holds

#: Each variable's value by position, None where it has none.
_Point: TypeAlias = Sequence[float | None]

_Value = TypeVar("_Value")

#: How the fixed copy moves a row out by its room: the rows each sense becomes, as (sense, side of the right-hand side).
_RELAXED: Final = MappingProxyType({"<=": (("<=", 1.0),), ">=": ((">=", -1.0),), "=": ((">=", -1.0), ("<=", 1.0))})
#: The sense a row takes when it is flipped. An equality has none.
_FLIPPED_ROW: Final = MappingProxyType({"<=": ">=", ">=": "<="})
#: The sense an objective takes when it is flipped.
_FLIPPED_OBJECTIVE: Final = MappingProxyType(
    {ObjSense.MAXIMIZE: ObjSense.MINIMIZE, ObjSense.MINIMIZE: ObjSense.MAXIMIZE}
)


@dataclass(frozen=True, slots=True, kw_only=True)
class RowCheck:
    """One row at the values: its two sides, its sense, its scale and its room."""

    index: int  # position in RecordedModel.constraints
    label: str  # the row's recorded name, else "row <index>"
    lhs: float
    sense: str
    rhs: float
    scale: float  # max(1, |rhs|, Σ|term|): the magnitude the row's room scales with
    room: float  # the row's tolerance times its scale, plus the room rounding brings

    def holds(self) -> bool:
        """Whether the row holds within its room."""
        return holds(self.lhs - self.rhs, self.sense, self.room)


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelEvaluation:
    """A model at the values: the rows that bind there, the rows still pending, and the objective."""

    rows: tuple[RowCheck, ...]  # every row whose variables all have a value, but an indicator row that does not bind
    pending: tuple[int, ...]  # the rows that read a variable without a value (a helper), by position
    objective: float | None  # None while the objective reads a variable without a value
    objective_room: float  # the room rounding brings to the objective; 0 while the objective has no value


@dataclass(frozen=True, slots=True, kw_only=True)
class _Terms:
    """The terms whose variables have a value: their sum, the sum of their magnitudes, and the room rounding brings."""

    value: float
    magnitude: float
    room: float


def evaluate(model: RecordedModel, values: Mapping[str, float], half_widths: Mapping[str, float]) -> ModelEvaluation:
    """Each row and the objective of ``model`` at ``values``; ``half_widths`` gives a rounded value's half-width."""
    point = _by_position(model, values, None)
    widths = _by_position(model, half_widths, 0.0)
    rows, pending = [], []
    for index, constraint in enumerate(model.constraints):
        if any(point[ref] is None for ref in _reads(constraint)):
            pending.append(index)
        elif _binds(constraint, point):
            rows.append(_row_check(index, constraint, point, widths))
    linear, quadratic, constant = _objective_parts(model.objective)
    if any(point[ref] is None for ref in _positions(linear, quadratic)):
        return ModelEvaluation(rows=tuple(rows), pending=tuple(pending), objective=None, objective_room=0.0)
    terms = _terms(linear, quadratic, point, widths)
    return ModelEvaluation(
        rows=tuple(rows), pending=tuple(pending), objective=constant + terms.value, objective_room=terms.room
    )


def fixed_copy(
    model: RecordedModel,
    values: Mapping[str, float],
    half_widths: Mapping[str, float],
    *,
    owned: frozenset[str],
    leave_out: frozenset[int],
    moved_out: bool = True,
) -> RecordedModel:
    """``model`` with each recorded name of ``owned`` fixed to its value in ``values``, or boxed within its half-width,
    and its rows but ``leave_out`` moved out by their room, or kept as recorded when not ``moved_out`` (the module's
    docstring has the rule)."""
    owned_at = _owned_positions(model, owned)
    point = [values[variable.name] if ref in owned_at else None for ref, variable in enumerate(model.variables)]
    no_widths = (0.0,) * len(model.variables)
    variables = tuple(
        _fixed(variable, values[variable.name], half_widths.get(variable.name, 0.0)) if ref in owned_at else variable
        for ref, variable in enumerate(model.variables)
    )
    constraints = tuple(
        relaxed
        for index, constraint in enumerate(model.constraints)
        if index not in leave_out
        for relaxed in (_relaxed(constraint, point, no_widths) if moved_out else (constraint,))
    )
    return replace(model, variables=variables, constraints=constraints)


def audit_fixed_copy(
    copy: RecordedModel,
    model: RecordedModel,
    values: Mapping[str, float],
    half_widths: Mapping[str, float],
    *,
    owned: frozenset[str],
) -> None:
    """Raise ``RuntimeError`` unless ``copy`` keeps the variables of ``model`` in order, holds each owned one within its
    rounding of its value (``round(v)`` exactly for an INTEGER or BINARY one), and keeps each other one as recorded."""
    if _kinds(copy) != _kinds(model):
        raise RuntimeError(f"the fixed copy of {model.name!r} does not keep the model's variables")
    owned_at = _owned_positions(model, owned)
    for ref, (kept, recorded) in enumerate(zip(copy.variables, model.variables)):
        if ref in owned_at:
            _audit_owned(kept, values[recorded.name], half_widths.get(recorded.name, 0.0))
        elif kept != recorded:
            raise RuntimeError(f"the fixed copy changes the bounds of the helper {recorded.name!r}")


def with_flipped_sense(model: RecordedModel, row: int) -> RecordedModel:
    """``model`` with row ``row``'s ``<=`` made ``>=``, or its ``>=`` made ``<=``; an equality raises ``KeyError``."""
    constraints = list(model.constraints)
    constraints[row] = replace(constraints[row], sense=_FLIPPED_ROW[constraints[row].sense])
    return replace(model, constraints=tuple(constraints))


def without_row(model: RecordedModel, row: int) -> RecordedModel:
    """``model`` without row ``row``."""
    constraints = list(model.constraints)
    del constraints[row]
    return replace(model, constraints=tuple(constraints))


def with_bound(model: RecordedModel, name: str, *, lb: float | None, ub: float | None) -> RecordedModel:
    """``model`` with the variable ``name`` given the bound ``lb``, ``ub`` or both; None keeps the recorded one."""
    ref = _newest(model)[name]
    variables = list(model.variables)
    recorded = variables[ref]
    lb = recorded.lb if lb is None else float(lb)
    variables[ref] = replace(recorded, lb=lb, ub=recorded.ub if ub is None else float(ub))
    return replace(model, variables=tuple(variables))


def with_flipped_objective(model: RecordedModel) -> RecordedModel:
    """``model`` maximizing what it minimized, or the reverse. A model with no objective minimizes 0, which maximizing
    leaves at 0: it is returned as it is."""
    if model.objective is None:
        return model
    return replace(model, objective=replace(model.objective, sense=_FLIPPED_OBJECTIVE[model.objective.sense]))


def _newest(model: RecordedModel) -> dict[str, VarRef]:
    """Each name's position: a name two variables share is the newer one's, as the replay reports values."""
    return {variable.name: ref for ref, variable in enumerate(model.variables)}


def _by_position(model: RecordedModel, by_name: Mapping[str, _Value], default: _Value) -> list[_Value]:
    """A value given by name, at its variable's position; ``default`` where the name gives none."""
    found = [default] * len(model.variables)
    for name, ref in _newest(model).items():
        found[ref] = by_name.get(name, default)
    return found


def _kinds(model: RecordedModel) -> list[tuple[str, VarType]]:
    """Each variable's name and type, in order."""
    return [(variable.name, variable.var_type) for variable in model.variables]


def _owned_positions(model: RecordedModel, owned: frozenset[str]) -> frozenset[VarRef]:
    """The positions of the recorded names ``owned`` holds."""
    return frozenset(ref for name, ref in _newest(model).items() if name in owned)


def _row_parts(constraint: Constraint) -> tuple[Coefficients, QuadraticCoefficients]:
    """A row's linear and quadratic terms."""
    match constraint:
        case QuadraticConstraint(linear=linear, quadratic=quadratic):
            return linear, quadratic
        case LinearConstraint(terms=terms) | IndicatorConstraint(terms=terms):
            return terms, ()


def _objective_parts(objective: ModelObjective | None) -> tuple[Coefficients, QuadraticCoefficients, float]:
    """An objective's linear terms, quadratic terms and constant; no objective is the constant 0."""
    match objective:
        case LinearObjective(terms=terms):
            return terms, (), 0.0
        case QuadraticObjective(linear=linear, quadratic=quadratic, constant=constant):
            return linear, quadratic, constant
    return (), (), 0.0


def _positions(linear: Coefficients, quadratic: QuadraticCoefficients) -> Iterator[VarRef]:
    """The position of each variable the terms read."""
    yield from (ref for ref, _ in linear)
    yield from (ref for first, second, _ in quadratic for ref in (first, second))


def _reads(constraint: Constraint) -> Iterator[VarRef]:
    """The position of each variable a row reads: its terms', and an indicator row's indicator."""
    yield from _positions(*_row_parts(constraint))
    if isinstance(constraint, IndicatorConstraint):
        yield constraint.indicator


def _binds(constraint: Constraint, point: _Point) -> bool:
    """Whether a row binds at ``point``: an indicator row when its indicator variable is at the row's indicator value,
    within ``SOLVER``; every other row always."""
    if not isinstance(constraint, IndicatorConstraint):
        return True
    return abs(point[constraint.indicator] - constraint.value) <= SOLVER


def _scale(rhs: float, terms: _Terms) -> float:
    """The magnitude a row's room scales with: ``max(1, |rhs|, Σ|term|)``."""
    return max(1.0, abs(rhs), terms.magnitude)


def _tolerance(quadratic: QuadraticCoefficients) -> float:
    """The tolerance a row's room scales: ``QUADRATIC`` on a row with a quadratic term, ``SOLVER`` on any other."""
    return QUADRATIC if quadratic else SOLVER


def _terms(linear: Coefficients, quadratic: QuadraticCoefficients, point: _Point, widths: Sequence[float]) -> _Terms:
    """The terms whose variables have a value at ``point``, summed; the others are left out."""
    value = magnitude = room = 0.0
    for ref, coefficient in linear:
        if point[ref] is not None:
            value += coefficient * point[ref]
            magnitude += abs(coefficient * point[ref])
            room += abs(coefficient) * widths[ref]
    for first, second, coefficient in quadratic:
        if point[first] is not None and point[second] is not None:
            term = coefficient * point[first] * point[second]
            value += term
            magnitude += abs(term)
            room += abs(coefficient) * _product_room(point[first], widths[first], point[second], widths[second])
    return _Terms(value=value, magnitude=magnitude, room=room)


def _product_room(first: float, first_width: float, second: float, second_width: float) -> float:
    """How far ``first · second`` moves when each moves within its half-width: ``|b|·hₐ + |a|·h_b + hₐ·h_b``."""
    return abs(second) * first_width + abs(first) * second_width + first_width * second_width


def _row_check(index: int, constraint: Constraint, point: _Point, widths: Sequence[float]) -> RowCheck:
    """A row whose variables all have a value, at ``point``."""
    linear, quadratic = _row_parts(constraint)
    terms = _terms(linear, quadratic, point, widths)
    scale = _scale(constraint.rhs, terms)
    return RowCheck(
        index=index,
        label=constraint.label or f"row {index}",
        lhs=terms.value,
        sense=constraint.sense,
        rhs=constraint.rhs,
        scale=scale,
        room=_tolerance(quadratic) * scale + terms.room,
    )


def _relaxed(constraint: Constraint, point: _Point, widths: Sequence[float]) -> tuple[Constraint, ...]:
    """A row of the fixed copy, its right-hand side moved out by the row's room over the terms of owned variables; an
    equality becomes the two rows of its range."""
    linear, quadratic = _row_parts(constraint)
    room = _tolerance(quadratic) * _scale(constraint.rhs, _terms(linear, quadratic, point, widths))
    return tuple(
        replace(constraint, sense=sense, rhs=constraint.rhs + side * room) for sense, side in _RELAXED[constraint.sense]
    )


def _upper(variable: Variable) -> float:
    """A variable's upper bound, the replay's default where it records none: 1 for a BINARY, infinity otherwise."""
    if variable.ub is not None:
        return variable.ub
    return 1.0 if variable.var_type is VarType.BINARY else math.inf


def _fixed(variable: Variable, value: float, half_width: float) -> Variable:
    """An owned variable in the fixed copy: an INTEGER or BINARY one at ``round(value)``, a continuous one at ``value``,
    or within ``half_width`` of it and inside its bounds."""
    if variable.var_type is not VarType.CONTINUOUS:
        whole = float(round(value))
        return replace(variable, lb=whole, ub=whole)
    value = float(value)
    if not half_width:
        return replace(variable, lb=value, ub=value)
    return replace(variable, lb=max(value - half_width, variable.lb), ub=min(value + half_width, _upper(variable)))


def _audit_owned(kept: Variable, value: float, half_width: float) -> None:
    """Raise ``RuntimeError`` when an owned variable's bounds in a copy reach beyond its rounding of ``value``."""
    whole = kept.var_type is not VarType.CONTINUOUS
    center, room = (float(round(value)), 0.0) if whole else (value, half_width)
    if kept.lb < center - room or _upper(kept) > center + room:
        raise RuntimeError(
            f"the fixed copy leaves the owned variable {kept.name!r} free: its bounds [{kept.lb}, {_upper(kept)}] "
            f"reach beyond {center} ± {room}"
        )
