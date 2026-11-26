"""The oracle's value types: the status and result of a solve, the type of a variable and the sense of an objective,
and the recorded model a test builds, with its canonical bytes and its content key.

A ``RecordedModel`` holds what the build calls said, in call order, with each term naming its variable by position
(``VarRef``). ``canonical_bytes`` writes a model and its solve settings as one JSON document, and ``content_key`` is
the sha256 of those bytes: the model's key in the oracle cache (``testkit/oracle/cache.py``). The variables' names are
in the bytes, since a result names its values by them; the labels (the model's name and the constraints' names) are
not, so a label changes no key.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Final, TypeAlias


class SolverStatus(Enum):
    """Status returned by a solver after optimization."""

    OPTIMAL = auto()
    INFEASIBLE = auto()
    UNBOUNDED = auto()
    INF_OR_UNBD = auto()
    TIME_LIMIT = auto()
    ERROR = auto()


class VarType(Enum):
    """Decision variable type."""

    BINARY = auto()
    INTEGER = auto()
    CONTINUOUS = auto()


class ObjSense(Enum):
    """Objective sense."""

    MAXIMIZE = auto()
    MINIMIZE = auto()


@dataclass
class SolverResult:
    """Result from an oracle solver."""

    status: SolverStatus
    objective_value: float | None = None
    variable_values: dict[str, float] = field(default_factory=dict)


#: A variable, by its position in ``RecordedModel.variables``.
VarRef: TypeAlias = int
#: Linear terms, ``(variable, coefficient)``, in the order the call gave them.
Coefficients: TypeAlias = tuple[tuple[VarRef, float], ...]
#: Quadratic terms, ``(variable, variable, coefficient)``, with symmetric pairs merged, in merge order.
QuadraticCoefficients: TypeAlias = tuple[tuple[VarRef, VarRef, float], ...]

#: The version of the encoding ``canonical_bytes`` writes and of the meaning of each field above: bumped by hand.
SCHEMA_VERSION: Final = 2


@dataclass(frozen=True, slots=True, kw_only=True)
class Variable:
    """A variable as ``add_variable`` declared it."""

    name: str
    var_type: VarType
    lb: float
    ub: float | None  # None: the backend's default, 1 for BINARY and infinity otherwise


@dataclass(frozen=True, slots=True, kw_only=True)
class LinearConstraint:
    """``add_constraint``: the terms, ``sense`` ("<=", ">=" or "=") and the right-hand side."""

    terms: Coefficients
    sense: str
    rhs: float
    label: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class QuadraticConstraint:
    """``add_quadratic_constraint``: linear and quadratic terms, ``sense`` and the right-hand side."""

    linear: Coefficients
    quadratic: QuadraticCoefficients
    sense: str
    rhs: float
    label: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class IndicatorConstraint:
    """``add_indicator_constraint``: when the variable ``indicator`` takes ``value``, ``terms sense rhs`` holds."""

    indicator: VarRef
    value: bool
    terms: Coefficients
    sense: str
    rhs: float
    label: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class LinearObjective:
    """``set_objective``."""

    terms: Coefficients
    sense: ObjSense


@dataclass(frozen=True, slots=True, kw_only=True)
class QuadraticObjective:
    """``set_quadratic_objective``."""

    linear: Coefficients
    quadratic: QuadraticCoefficients
    sense: ObjSense
    constant: float


Constraint: TypeAlias = LinearConstraint | QuadraticConstraint | IndicatorConstraint
ModelObjective: TypeAlias = LinearObjective | QuadraticObjective


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedModel:
    """What the build calls between ``create_model`` and ``solve`` said."""

    name: str = field(compare=False)  # a label
    variables: tuple[Variable, ...]
    constraints: tuple[Constraint, ...]  # in call order, all kinds
    objective: ModelObjective | None  # None: no objective call, so the backend's default (minimize 0)


@dataclass(frozen=True, slots=True, kw_only=True)
class SolveSettings:
    """What ``solve`` was given besides the model."""

    time_limit: float


def canonical_bytes(model: RecordedModel, settings: SolveSettings, *, backend: str, digest: str) -> bytes:
    """The model and its settings as one compact JSON document, everything in recording order.

    ``backend`` and ``digest`` name the replay that solves the model, so two replays never share a key. ``json`` writes
    each float with ``float.__repr__``, the shortest text that reads back as the same float: ``-0.0`` stays ``-0.0``,
    and infinity and NaN are written ``Infinity`` and ``NaN``.
    """
    document = [
        "decidb-oracle",
        SCHEMA_VERSION,
        backend,
        digest,
        [[variable.name, variable.var_type.name, variable.lb, variable.ub] for variable in model.variables],
        [_constraint_document(constraint) for constraint in model.constraints],
        _objective_document(model.objective),
        [settings.time_limit],
    ]
    return json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode()


def content_key(model: RecordedModel, settings: SolveSettings, *, backend: str, digest: str) -> str:
    """The sha256, in hex, of ``canonical_bytes``: the model's key in the oracle cache."""
    return hashlib.sha256(canonical_bytes(model, settings, backend=backend, digest=digest)).hexdigest()


def _constraint_document(constraint: Constraint) -> list[object]:
    """A constraint as ``canonical_bytes`` writes it, its kind first; the label is left out."""
    match constraint:
        case LinearConstraint(terms=terms, sense=sense, rhs=rhs):
            return ["L", terms, sense, rhs]
        case QuadraticConstraint(linear=linear, quadratic=quadratic, sense=sense, rhs=rhs):
            return ["Q", linear, quadratic, sense, rhs]
        case IndicatorConstraint(indicator=indicator, value=value, terms=terms, sense=sense, rhs=rhs):
            return ["I", indicator, value, terms, sense, rhs]


def _objective_document(objective: ModelObjective | None) -> list[object] | None:
    """An objective as ``canonical_bytes`` writes it, its kind first; None when the model has none."""
    match objective:
        case LinearObjective(terms=terms, sense=sense):
            return ["L", terms, sense.name]
        case QuadraticObjective(linear=linear, quadratic=quadratic, sense=sense, constant=constant):
            return ["Q", linear, quadratic, sense.name, constant]
        case None:
            return None
