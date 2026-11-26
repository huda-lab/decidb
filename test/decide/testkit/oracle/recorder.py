"""The interface tests build oracle models through, ``OracleSolver``; its one implementation, ``RecordingSolver``,
which records each build call and solves the recording; and ``get_solver``, which returns one over Gurobi.

``RecordingSolver`` is a Builder: the build calls record a ``RecordedModel`` (``testkit/oracle/model.py``), and
``solve()`` freezes it, computes its content key and answers from the cache (``testkit/oracle/cache.py``) when the cache
holds the key, or else from its ``Backend``, a replay such as ``testkit/oracle/solvers/gurobi.py``. Each build call
checks its arguments as the oracle's Gurobi wrapper failed on them, in the same order, so a mistake in a test's model
still fails at the call, whether or not the cache holds its result.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Never, Protocol

from testkit.oracle.cache import ResultCache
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
    SolverResult,
    SolveSettings,
    Variable,
    VarRef,
    VarType,
    content_key,
)
from testkit.oracle.solvers.gurobi import GurobiBackend

#: The senses a constraint may have.
_SENSES = frozenset({"<=", ">=", "="})


class OracleSolver(ABC):
    """Abstract interface for ILP oracle solvers.

    ``RecordingSolver`` implements it; the solver it answers with is a ``Backend``.
    """

    @abstractmethod
    def create_model(self, name: str) -> None:
        """Create a new empty model, discarding any previous one."""

    @abstractmethod
    def add_variable(
        self,
        name: str,
        var_type: VarType = VarType.BINARY,
        lb: float = 0.0,
        ub: float | None = None,
    ) -> None:
        """Add a decision variable to the model."""

    @abstractmethod
    def add_constraint(
        self,
        coeffs: dict[str, float],
        sense: str,
        rhs: float,
        name: str = "",
    ) -> None:
        """Add a linear constraint.

        Args:
            coeffs: Mapping of variable name to coefficient.
            sense: One of '<=', '>=', '='.
            rhs: Right-hand side value.
            name: Optional constraint name.
        """

    @abstractmethod
    def set_objective(
        self,
        coeffs: dict[str, float],
        sense: ObjSense,
    ) -> None:
        """Set the linear objective function."""

    @abstractmethod
    def set_quadratic_objective(
        self,
        linear: dict[str, float],
        quadratic: dict[tuple[str, str], float],
        sense: ObjSense,
        constant: float = 0.0,
    ) -> None:
        """Set a quadratic objective.

        Args:
            linear: Linear coefficients {var_name: coeff}.
            quadratic: Q terms {(var_i, var_j): coeff} for coeff * x_i * x_j.
                Diagonal entries (i == j) produce x_i^2; off-diagonal entries
                produce bilinear x_i * x_j. Symmetric entries should not be
                duplicated — (a, b) and (b, a) both refer to the same term
                and the recorder merges them.
            sense: MAXIMIZE or MINIMIZE.
            constant: Objective constant (added to the final value, unaffected
                by optimization).
        """

    @abstractmethod
    def add_quadratic_constraint(
        self,
        linear: dict[str, float],
        quadratic: dict[tuple[str, str], float],
        sense: str,
        rhs: float,
        name: str = "",
    ) -> None:
        """Add a quadratic constraint: linear_expr + sum(Q_ij x_i x_j) [sense] rhs."""

    @abstractmethod
    def add_indicator_constraint(
        self,
        indicator_var: str,
        indicator_val: int,
        coeffs: dict[str, float],
        sense: str,
        rhs: float,
        name: str = "",
    ) -> None:
        """Add a logical implication: if ``indicator_var == indicator_val``
        then ``sum(coeffs) [sense] rhs``.

        ``indicator_var`` must be a binary variable already added via
        ``add_variable``. ``indicator_val`` is 0 or 1. This maps to Gurobi's
        native ``addGenConstrIndicator`` so the encoding is Big-M-free and
        independent of any hand-picked bound."""

    @abstractmethod
    def solve(self, time_limit: float = 60.0) -> SolverResult:
        """Solve the model and return the result."""


class Backend(Protocol):
    """What the recorder needs from a solver: its identity in the key, whether it can run here, and the replay."""

    name: str  # the REPLAY_NAME of its module
    digest: str  # the REPLAY_DIGEST of its module

    def available(self) -> bool:
        """Whether this process can solve a model."""

    def require(self) -> None:
        """Raise ``ImportError`` when this process cannot solve a model."""

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult:
        """Solve ``model`` and return its result."""


class OracleUnavailable(Exception):
    """A model missed the cache, and no backend can solve it in this process."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SolveRecord:
    """One solve, as the recorder's ``on_solve`` hook hears of it.

    ``model_index`` counts the solver's ``create_model`` calls from 1; ``hit`` is whether the cache answered.
    """

    key: str
    model_index: int
    hit: bool
    result: SolverResult


def _raise_unavailable(message: str) -> Never:
    """The recorder's default answer to a miss that nothing can solve here."""
    raise OracleUnavailable(message)


@dataclass(slots=True, kw_only=True)
class _Builder:
    """The model one ``create_model`` started: what the build calls said so far."""

    name: str
    variables: list[Variable] = field(default_factory=list)
    positions: dict[str, VarRef] = field(default_factory=dict)  # each name's newest variable
    constraints: list[Constraint] = field(default_factory=list)
    objective: ModelObjective | None = None
    solved: bool = False

    def refs(self, names: Iterable[str]) -> list[VarRef]:
        """The position of each name's newest variable; ``KeyError(name)`` at the first name with none."""
        return [self.positions[name] for name in names]

    def freeze(self) -> RecordedModel:
        """The recording as a value."""
        return RecordedModel(
            name=self.name,
            variables=tuple(self.variables),
            constraints=tuple(self.constraints),
            objective=self.objective,
        )


class RecordingSolver(OracleSolver):
    """Builds a RecordedModel from the build calls; solve() freezes it and answers from the cache or the backend."""

    def __init__(
        self,
        backend: Backend,
        *,
        cache: ResultCache | None = None,
        on_solve: Callable[[SolveRecord], None] | None = None,
        unavailable: Callable[[str], Never] = _raise_unavailable,
    ) -> None:
        self._backend = backend
        self._cache = cache
        self._on_solve = on_solve
        self._unavailable = unavailable
        self._model_index = 0
        self._builder: _Builder | None = None

    def create_model(self, name: str) -> None:
        self._model_index += 1
        self._builder = _Builder(name=name)

    def add_variable(
        self,
        name: str,
        var_type: VarType = VarType.BINARY,
        lb: float = 0.0,
        ub: float | None = None,
    ) -> None:
        builder = self._open()
        if not isinstance(var_type, VarType):
            raise KeyError(var_type)
        variable = Variable(name=name, var_type=var_type, lb=_number(lb), ub=None if ub is None else _number(ub))
        builder.positions[name] = len(builder.variables)
        builder.variables.append(variable)

    def add_constraint(
        self,
        coeffs: dict[str, float],
        sense: str,
        rhs: float,
        name: str = "",
    ) -> None:
        builder = self._open()
        refs = builder.refs(coeffs)
        _check_sense(sense)
        terms = _terms(refs, coeffs.values())
        builder.constraints.append(LinearConstraint(terms=terms, sense=sense, rhs=_number(rhs), label=name))

    def set_objective(
        self,
        coeffs: dict[str, float],
        sense: ObjSense,
    ) -> None:
        builder = self._open_for_objective()
        refs = builder.refs(coeffs)
        builder.objective = LinearObjective(terms=_terms(refs, coeffs.values()), sense=_objective_sense(sense))

    def set_quadratic_objective(
        self,
        linear: dict[str, float],
        quadratic: dict[tuple[str, str], float],
        sense: ObjSense,
        constant: float = 0.0,
    ) -> None:
        builder = self._open_for_objective()
        linear_refs = builder.refs(linear)
        merged = _merge_symmetric_quadratic(quadratic)
        pair_refs = [tuple(builder.refs(pair)) for pair in merged]
        builder.objective = QuadraticObjective(
            linear=_terms(linear_refs, linear.values()),
            quadratic=_quadratic_terms(pair_refs, merged.values()),
            sense=_objective_sense(sense),
            constant=_number(constant),
        )

    def add_quadratic_constraint(
        self,
        linear: dict[str, float],
        quadratic: dict[tuple[str, str], float],
        sense: str,
        rhs: float,
        name: str = "",
    ) -> None:
        builder = self._open()
        linear_refs = builder.refs(linear)
        merged = _merge_symmetric_quadratic(quadratic)
        pair_refs = [tuple(builder.refs(pair)) for pair in merged]
        _check_sense(sense)
        constraint = QuadraticConstraint(
            linear=_terms(linear_refs, linear.values()),
            quadratic=_quadratic_terms(pair_refs, merged.values()),
            sense=sense,
            rhs=_number(rhs),
            label=name,
        )
        builder.constraints.append(constraint)

    def add_indicator_constraint(
        self,
        indicator_var: str,
        indicator_val: int,
        coeffs: dict[str, float],
        sense: str,
        rhs: float,
        name: str = "",
    ) -> None:
        builder = self._open()
        refs = builder.refs(coeffs)
        _check_sense(sense)
        indicator = builder.positions[indicator_var]
        constraint = IndicatorConstraint(
            indicator=indicator,
            value=bool(indicator_val),
            terms=_terms(refs, coeffs.values()),
            sense=sense,
            rhs=_number(rhs),
            label=name,
        )
        builder.constraints.append(constraint)

    def solve(self, time_limit: float = 60.0) -> SolverResult:
        """Freeze the recording, and answer from the cache when it holds the model's key, else from the backend.

        A miss that the backend cannot solve here calls ``unavailable`` with the reason; a solved result goes into the
        cache, which keeps only a definitive one. Solving again without a new ``create_model`` solves the same model.
        """
        builder = self._started()
        builder.solved = True
        model = builder.freeze()
        settings = SolveSettings(time_limit=float(time_limit))
        key = content_key(model, settings, backend=self._backend.name, digest=self._backend.digest)
        result = self._cache.get(key) if self._cache is not None else None
        hit = result is not None
        if result is None:
            result = self._solve_miss(model, settings, key)
        if self._on_solve is not None:
            self._on_solve(SolveRecord(key=key, model_index=self._model_index, hit=hit, result=result))
        return result

    def _solve_miss(self, model: RecordedModel, settings: SolveSettings, key: str) -> SolverResult:
        """Solve a model the cache does not hold with the backend, and store the result."""
        if not self._backend.available():
            message = f"No ILP solver available and no oracle cache entry for model {model.name!r} ({key[:16]})"
            self._unavailable(message)
        result = self._backend.solve(model, settings)
        if self._cache is not None:
            self._cache.put(key, result)
        return result

    def _started(self) -> _Builder:
        """The model the last ``create_model`` started; ``RuntimeError`` before the first."""
        if self._builder is None:
            raise RuntimeError("call create_model() first")
        return self._builder

    def _open(self) -> _Builder:
        """The model a build call adds to; ``RuntimeError`` before ``create_model()`` or once it was solved."""
        builder = self._started()
        if builder.solved:
            raise RuntimeError("the model was solved; call create_model() to build another")
        return builder

    def _open_for_objective(self) -> _Builder:
        """The model an objective call sets the objective of; ``RuntimeError`` when it has one already."""
        builder = self._open()
        if builder.objective is not None:
            raise RuntimeError("the model has an objective; call create_model() to build another")
        return builder


def get_solver() -> OracleSolver:
    """Return an oracle over Gurobi that caches nothing: each solve replays its model in gurobipy.

    Raises ImportError if gurobipy is not installed: every DECIDE oracle test depends on Gurobi.
    """
    backend = GurobiBackend()
    backend.require()
    return RecordingSolver(backend)


def _number(value: object) -> float:
    """``value`` as a float, when its type converts to one (``__float__`` or ``__index__``); ``TypeError`` otherwise.

    It takes an int, a bool, a float, a ``Fraction`` and the ``Decimal`` DuckDB returns for a DECIMAL. It refuses None
    and a string, even one ``float()`` reads, which the gurobipy wrapper took as a coefficient.
    """
    kind = type(value)
    if not (hasattr(kind, "__float__") or hasattr(kind, "__index__")):
        raise TypeError(f"not a number: {value!r}")
    return float(value)


def _check_sense(sense: str) -> None:
    """``ValueError`` for a constraint sense other than "<=", ">=" and "="."""
    if sense not in _SENSES:
        raise ValueError(f"unsupported sense: {sense!r}")


def _objective_sense(sense: ObjSense) -> ObjSense:
    """MAXIMIZE for MAXIMIZE, MINIMIZE for anything else, as the wrapper read it."""
    return ObjSense.MAXIMIZE if sense == ObjSense.MAXIMIZE else ObjSense.MINIMIZE


def _terms(refs: list[VarRef], coefficients: Iterable[object]) -> Coefficients:
    """Linear terms: each position with its coefficient as a float."""
    return tuple((ref, _number(coefficient)) for ref, coefficient in zip(refs, coefficients))


def _quadratic_terms(pairs: list[tuple[VarRef, ...]], coefficients: Iterable[object]) -> QuadraticCoefficients:
    """Quadratic terms: each pair of positions with its coefficient as a float."""
    return tuple((a, b, _number(coefficient)) for (a, b), coefficient in zip(pairs, coefficients))


def _merge_symmetric_quadratic(
    quadratic: dict[tuple[str, str], float],
) -> dict[tuple[str, str], float]:
    """Combine (a, b) and (b, a) entries into one canonical key.

    Off-diagonal terms in a Q matrix are symmetric: the coefficient of x·y is
    the sum of (x, y) and (y, x). Callers may pass either or both; this
    normalizes to a single entry with the combined coefficient.
    """
    merged: dict[tuple[str, str], float] = {}
    for (a, b), coeff in quadratic.items():
        key = (a, b) if a <= b else (b, a)
        merged[key] = merged.get(key, 0.0) + coeff
    return merged
