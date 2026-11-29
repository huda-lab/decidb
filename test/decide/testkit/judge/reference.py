"""What an answer is judged against: the model a test recorded, the language oracle's model, or every assignment of
small domains (Strategy). Each says what its variables are, reads the answer's cells against them (steps 2-3),
evaluates its constraints and objective at the answer's values (step 4), and knows its optimum (step 5).

- ``recorded(result, model, settings)``, the model a test built and solved. Every row whose variables the answer
  gives is evaluated directly (``testkit/oracle/evaluate.py``). When a row or the objective reads a helper variable
  the answer does not show (an epigraph, an absolute value, a product's variable), the helpers are completed: the
  fixed copy of the model, with every owned variable fixed or boxed to the answer's value and its rows as recorded, is
  solved through the completion backend (the Gurobi replay, memoized in the process and never in the oracle cache);
  when that copy is infeasible, the copy with each row moved out by its room is solved instead. The rows as recorded
  come first because the completion optimizes the helpers: in a copy whose rows are moved out, an epigraph spends
  their room on the objective, which then passes the optimum. The completion's point is then checked as a
  certificate: whole helpers rounded, every row that reads a helper evaluated at the point with its room plus
  ``KAPPA`` times its scale. A completion that is infeasible is a ``COMPLETION`` finding, unbounded an ``OPTIMUM``
  one, any other status a ``COMPLETION`` one; with no backend the completion is undecided. Without its model the
  reference knows only the optimum, and steps 3-4 are undecided.
- ``language(model, clauses, objective)``, the language oracle's model (``testkit/oracle/language.py``). Its own
  alignment reads the answer row-aligned with the model's rows, in the order and with the texts of the language
  oracle's reading, stopping at the first thing wrong; step 4 holds every generated instance with
  ``AnrModel.holds``.
- ``enumerated(domains, feasible, objective)``, every assignment of small whole-number domains
  (``testkit/oracle/brute_force.py``). Its own alignment names a per-row decision ``x``'s cells ``x0``, ``x1``, ...
  and a query-wide one, named bare, by one value on every row; step 3 checks wholeness exactly, step 4 calls
  ``feasible`` and step 5 compares the objective with the optimum exactly.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Final, Protocol

from testkit.judge.alignment import Alignment, Placed, Placement, printed_decisions
from testkit.judge.answer import Answer, Cell, Check, Finding
from testkit.oracle import brute_force
from testkit.oracle.evaluate import audit_fixed_copy, evaluate, fixed_copy
from testkit.oracle.language import AnrModel, Column, Instance, Objective, Scope
from testkit.oracle.model import (
    LinearObjective,
    ObjSense,
    QuadraticObjective,
    RecordedModel,
    SolverResult,
    SolverStatus,
    SolveSettings,
    VarType,
    content_key,
)
from testkit.oracle.solvers.gurobi import GurobiBackend
from testkit.oracle.tolerance import SOLVER, holds

#: The sense a flipped row takes: ``<=`` and ``>=``, ``<`` and ``>`` trade places.
FLIPPED_SENSE: Final = MappingProxyType({"<=": ">=", ">=": "<=", "<": ">", ">": "<"})
#: Gurobi's default ``FeasibilityTol``, the tolerance a completion is solved at.
COMPLETION_FEASIBILITY: Final = 1e-6
#: The certificate's room on top of a row's own, per unit of the row's scale: ten times the completion's tolerance.
KAPPA: Final = 10 * COMPLETION_FEASIBILITY
#: The settings a recorded reference solves its completions with when the solve's settings are not given.
_DEFAULT_SETTINGS: Final = SolveSettings(time_limit=60.0)
#: The finding a completion that ends without an optimum gives, by its status; any other status is a COMPLETION one.
_STATUS_FINDINGS: Final = MappingProxyType(
    {
        SolverStatus.INFEASIBLE: (
            Check.COMPLETION,
            "no values of the oracle's helper variables complete DeciDB's answer",
        ),
        SolverStatus.UNBOUNDED: (Check.OPTIMUM, "the completion of DeciDB's answer is unbounded"),
        SolverStatus.INF_OR_UNBD: (Check.OPTIMUM, "the completion of DeciDB's answer is unbounded or infeasible"),
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Domain:
    """A variable's type and bounds, and the values of an enumerated domain."""

    var_type: VarType
    lb: float | None
    ub: float | None
    values: Sequence[int] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Evaluation:
    """Step 4: the findings, the objective DeciDB's values reach, and the rooms step 5 adds."""

    findings: tuple[Finding, ...]
    reached: float | None
    objective_room: float = 0.0  # interval room from declared rounding
    certificate_room: float = 0.0  # the certificate's room on the objective, for a restated objective
    undecided: tuple[Check, ...] = ()
    completed: bool = False
    point: Mapping[Hashable, float] = field(default_factory=dict)  # where the rows were evaluated


class Backend(Protocol):
    """What a completion needs from a solver: the recorder's ``Backend``."""

    name: str
    digest: str

    def available(self) -> bool: ...

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult: ...


class Reference(Protocol):
    """What the judge asks of an oracle."""

    sense: ObjSense | None
    undecided: tuple[Check, ...]  # the checks it cannot decide

    @property
    def optimum(self) -> float | None: ...

    def variables(self) -> Mapping[Hashable, Domain]: ...

    def namespace(self, answer: Answer, align: Alignment) -> tuple[Finding, ...]: ...

    def read(self, answer: Answer, placed: Sequence[Placed]) -> tuple[dict[Hashable, Cell], tuple[Finding, ...]]: ...

    def evaluate(self, values: Mapping[Hashable, Cell], half_widths: Mapping[Hashable, float]) -> Evaluation: ...

    def default_alignment(self) -> Alignment | None: ...


_BACKEND: list[Backend | None] = [None]
_COMPLETIONS: dict[str, SolverResult] = {}


def set_completion_backend(backend: Backend | None) -> None:
    """The backend completions solve with from now on; None: the Gurobi replay."""
    _BACKEND[0] = backend


def completion_backend() -> Backend:
    """The backend completions solve with."""
    return _BACKEND[0] or GurobiBackend()


def complete(model: RecordedModel, settings: SolveSettings) -> SolverResult | None:
    """``model`` solved by the completion backend, memoized in the process by its content key; None when the backend
    cannot solve here."""
    backend = completion_backend()
    key = content_key(model, settings, backend=backend.name, digest=backend.digest)
    if key not in _COMPLETIONS:
        if not backend.available():
            return None
        _COMPLETIONS[key] = backend.solve(model, settings)
    return _COMPLETIONS[key]


def recorded(
    result: SolverResult, model: RecordedModel | None = None, settings: SolveSettings | None = None
) -> Reference:
    """The model a test solved, with the solve's result: ``ValueError`` unless the result is OPTIMAL."""
    if result.status != SolverStatus.OPTIMAL:
        raise ValueError(f"the oracle did not find an optimum: {result.status}")
    return RecordedReference(result=result, model=model, settings=settings or _DEFAULT_SETTINGS)


def language(
    model: AnrModel, clauses: Sequence[Scope], objective: Objective | None, *, optimum: float | None = None
) -> Reference:
    """The language oracle's model of ``clauses`` and ``objective`` over ``model``'s rows; ``optimum`` for step 5."""
    return LanguageReference(model=model, clauses=tuple(clauses), objective=objective, known=optimum)


def enumerated(
    domains: Mapping[str, Sequence[int] | None],
    feasible: Callable[[Mapping[str, int]], bool],
    objective: Callable[[Mapping[str, int]], float],
    *,
    maximize: bool = True,
) -> Reference:
    """Every assignment of ``domains``: ``feasible`` says which hold, ``objective`` what each reaches."""
    return EnumeratedReference(domains=dict(domains), feasible=feasible, objective=objective, maximize=maximize)


def read_cells(
    answer: Answer, placed: Sequence[Placed], variables: Mapping[Hashable, Domain], room: float = SOLVER
) -> tuple[dict[Hashable, float], tuple[Finding, ...]]:
    """Steps 2-3 over placed cells: one value per variable within ``room``, each whole as its type says and within
    its bounds and domain. A cell of a rounded column stands for the interval of its half-width around it."""
    values: dict[Hashable, float] = {}
    findings: list[Finding] = []
    for cell in placed:
        if cell.variable is None or cell.value is None or cell.variable not in variables:
            continue
        value = float(cell.value)
        first = values.setdefault(cell.variable, value)
        if not abs(first - value) <= room:
            message = f"{cell.variable} shows {first} and {value} on two rows (row {cell.row})"
            findings.append(Finding(check=Check.ONE_VALUE, label=str(cell.variable), message=message))
        width = answer.half_width(cell.column) if cell.column else 0.0
        findings.extend(domain_findings(cell.variable, value, variables[cell.variable], width, room))
    return values, tuple(findings)


def domain_findings(variable: Hashable, value: float, domain: Domain, width: float, room: float) -> list[Finding]:
    """Step 3 for one value: whole, within the bounds, in the domain; the value stands for ``[v - width, v + width]``."""
    low, high = value - width - room, value + width + room
    found = []
    if domain.var_type is not VarType.CONTINUOUS and not _holds_whole(low, high, domain.var_type):
        kind = "0 or 1" if domain.var_type is VarType.BINARY else "whole"
        found.append(Finding(check=Check.WHOLE, label=str(variable), message=f"{variable} = {value} is not {kind}"))
    if domain.lb is not None and not high >= domain.lb:
        message = f"{variable} = {value} is below its bound {domain.lb}"
        found.append(Finding(check=Check.BOUND, label=str(variable), message=message))
    if domain.ub is not None and not low <= domain.ub:
        message = f"{variable} = {value} is above its bound {domain.ub}"
        found.append(Finding(check=Check.BOUND, label=str(variable), message=message))
    if domain.values is not None and value not in domain.values:
        message = f"{variable} = {value} is outside its domain"
        found.append(Finding(check=Check.MEMBER, label=str(variable), message=message))
    return found


def _holds_whole(low: float, high: float, var_type: VarType) -> bool:
    """Whether ``[low, high]`` holds a whole number, 0 or 1 for a BINARY."""
    if var_type is VarType.BINARY:
        return low <= 0.0 <= high or low <= 1.0 <= high
    return math.isfinite(low) and math.isfinite(high) and math.ceil(low) <= high


def prefix_findings(names: Sequence[str], answer: Answer, align: Alignment) -> tuple[Finding, ...]:
    """The prefix guard: a recorded name the alignment does not own but that a decision or an answer column ``c``
    names (``c``, ``c_...`` or ``c`` and digits) is an answer's variable no row gives, not a helper."""
    if printed_decisions(align):
        return ()
    stems = sorted(align.decisions | set(answer.columns))
    found = []
    for name in names:
        if align.owns(name) or not any(_in_namespace(name, stem) for stem in stems):
            continue
        message = f"the oracle has a variable {name} that no row of the answer gives"
        found.append(Finding(check=Check.ALIGN, label=name, message=message))
    return tuple(found)


def _in_namespace(name: str, stem: str) -> bool:
    rest = name[len(stem) :] if name.startswith(stem) else None
    return rest is not None and (rest == "" or rest.startswith("_") or rest.isdigit())


# ---------------------------------------------------------------------------
# A recorded model
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedReference:
    """A recorded model and its solve. With ``at``, a completion is not solved: the certificate is checked at that
    point (a mutant's rows at the true verdict's point)."""

    result: SolverResult
    model: RecordedModel | None
    settings: SolveSettings
    at: Mapping[str, float] | None = None

    @property
    def sense(self) -> ObjSense | None:
        return None if self.model is None or self.model.objective is None else self.model.objective.sense

    @property
    def undecided(self) -> tuple[Check, ...]:
        if self.model is None:
            return (Check.WHOLE, Check.BOUND, Check.CONSTRAINT, Check.COMPLETION, Check.OPTIMUM)
        return ()

    @property
    def optimum(self) -> float | None:
        return self.result.objective_value

    def variables(self) -> Mapping[Hashable, Domain]:
        if self.model is None:
            unknown = Domain(var_type=VarType.CONTINUOUS, lb=None, ub=None)
            return {name: unknown for name in self.result.variable_values}
        return {v.name: Domain(var_type=v.var_type, lb=v.lb, ub=v.ub) for v in self.model.variables}

    def namespace(self, answer: Answer, align: Alignment) -> tuple[Finding, ...]:
        return prefix_findings(list(self.variables()), answer, align)

    def read(self, answer: Answer, placed: Sequence[Placed]) -> tuple[dict[Hashable, Cell], tuple[Finding, ...]]:
        return read_cells(answer, placed, self.variables())

    def evaluate(self, values: Mapping[Hashable, Cell], half_widths: Mapping[Hashable, float]) -> Evaluation:
        if self.model is None:
            return Evaluation(findings=(), reached=None, point=dict(values))
        model = self.model
        direct = evaluate(model, values, half_widths)
        broken = [row for row in direct.rows if not row.holds()]
        findings = tuple(_row_finding(row) for row in broken)
        if not direct.pending and direct.objective is not None:
            return Evaluation(
                findings=findings, reached=direct.objective, objective_room=direct.objective_room, point=dict(values)
            )
        result = self._completion(values, half_widths, frozenset(row.index for row in broken))
        if result is None:
            return Evaluation(findings=findings, reached=None, undecided=(Check.COMPLETION, Check.OPTIMUM))
        if result.status != SolverStatus.OPTIMAL:
            check, message = _STATUS_FINDINGS.get(
                result.status, (Check.COMPLETION, f"the completion of DeciDB's answer ends {result.status.name}")
            )
            ended = (Finding(check=check, label="completion", message=message),)
            return Evaluation(findings=findings + ended, reached=None, completed=True)
        return self._certificate(result, half_widths, direct.pending, findings)

    def _completion(
        self, values: Mapping[Hashable, Cell], half_widths: Mapping[Hashable, float], broken: frozenset[int]
    ) -> SolverResult | None:
        """The fixed copy with its rows as recorded, audited and solved by the completion backend, then, when it is
        infeasible, the fixed copy with its rows moved out by their room; at ``at`` when it is given, with no solve."""
        owned = frozenset(values)
        result = None
        for moved_out in (False, True):
            copy_ = fixed_copy(self.model, values, half_widths, owned=owned, leave_out=broken, moved_out=moved_out)
            audit_fixed_copy(copy_, self.model, values, half_widths, owned=owned)
            if self.at is not None:
                return SolverResult(SolverStatus.OPTIMAL, None, dict(self.at))
            result = complete(copy_, self.settings)
            if result is None or result.status is not SolverStatus.INFEASIBLE:
                return result
        return result

    def _certificate(
        self,
        result: SolverResult,
        half_widths: Mapping[Hashable, float],
        pending: Sequence[int],
        findings: tuple[Finding, ...],
    ) -> Evaluation:
        """The completion's point checked as a certificate: whole helpers rounded, each row that reads a helper held
        with its room plus ``KAPPA`` times its scale."""
        point = dict(result.variable_values)
        for variable in self.model.variables:
            if variable.var_type is not VarType.CONTINUOUS:
                point[variable.name] = float(round(point[variable.name]))
        at = evaluate(self.model, point, half_widths)
        waiting = set(pending)
        for row in at.rows:
            if row.index in waiting and not holds(row.lhs - row.rhs, row.sense, row.room + KAPPA * row.scale):
                findings += (_row_finding(row, completed=True),)
        return Evaluation(
            findings=findings,
            reached=at.objective,
            objective_room=at.objective_room,
            certificate_room=KAPPA * _objective_weight(self.model),
            completed=True,
            point=point,
        )

    def default_alignment(self) -> Alignment | None:
        return None


def _row_finding(row, *, completed: bool = False) -> Finding:
    """A broken row, with its two sides and its room."""
    source = "; the helper values came from the completion" if completed else ""
    message = (
        f"DeciDB's answer breaks the oracle's {row.label!r}: {row.lhs} {row.sense} {row.rhs} misses "
        f"(room {row.room:g}){source}"
    )
    data = {"lhs": row.lhs, "rhs": row.rhs, "room": row.room}
    return Finding(check=Check.CONSTRAINT, label=row.label, message=message, data=data)


def _objective_weight(model: RecordedModel) -> float:
    """``Σ|c|`` over the objective's terms."""
    match model.objective:
        case LinearObjective(terms=terms):
            return sum(abs(c) for _, c in terms)
        case QuadraticObjective(linear=linear, quadratic=quadratic):
            return sum(abs(c) for _, c in linear) + sum(abs(c) for _, _, c in quadratic)
    return 0.0


# ---------------------------------------------------------------------------
# The language oracle's model
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class _LanguageCells:
    """The language oracle's reading of an answer, row-aligned with its model's rows: for each decision, each row's
    cell is NULL where the decision has no class on the row (D5), one value on each class, whole for a whole-numbered
    decision and within its bounds; the first thing wrong ends the reading."""

    model: AnrModel
    reason: None = None

    @property
    def decisions(self) -> frozenset[str]:
        return frozenset(self.model.decisions)

    def place(self, answer: Answer, variables: Mapping[Hashable, object]) -> Placement:
        model = self.model
        if len(answer.rows) != len(model.rows):
            return _stop([], Check.ALIGN, "rows", f"{len(answer.rows)} result rows, expected {len(model.rows)}")
        values: dict[Column, float] = {}
        placed: list[Placed] = []
        for name, decision in model.decisions.items():
            for i in range(len(answer.rows)):
                if model.classes[name][i] is None:
                    if answer.cell(i, name) is not None:
                        message = f"{name} has no value on row {i} (D5), shows {answer.cell(i, name)}"
                        return _stop(placed, Check.ALIGN, name, message)
                    continue
                value = float(answer.cell(i, name))
                column = Column(name, model.classes[name][i])
                seen = values.setdefault(column, value)
                wrong = _language_cell(name, decision, value, seen, i)
                if wrong is not None:
                    return _stop(placed, *wrong)
                placed.append(Placed(variable=column, value=value, row=i, column=name))
        return Placement(placed=tuple(placed))

    def owns(self, name: Hashable) -> bool:
        return isinstance(name, Column)

    def missing(self, name: Hashable) -> float | None:
        return None


def _language_cell(name: str, decision, value: float, seen: float, i: int) -> tuple[Check, str, str] | None:
    """What is wrong with one cell of a class, in the language oracle's order and words; None when nothing is."""
    if not abs(seen - value) <= SOLVER:
        return Check.ONE_VALUE, name, f"{name} shows {seen} and {value} on one class (row {i})"
    if decision.var_type != VarType.CONTINUOUS and not abs(value - round(value)) <= SOLVER:
        return Check.WHOLE, name, f"{name} = {value} is not whole"
    if not value >= decision.lb - SOLVER:
        return Check.BOUND, name, f"{name} = {value} is below {decision.lb}"
    if not (decision.ub is None or value <= decision.ub + SOLVER):
        return Check.BOUND, name, f"{name} = {value} is above {decision.ub}"
    return None


def _stop(placed: Sequence[Placed], check: Check, label: str, message: str) -> Placement:
    return Placement(placed=tuple(placed), findings=(Finding(check=check, label=label, message=message),))


@dataclass(frozen=True, slots=True, kw_only=True)
class LanguageReference:
    model: AnrModel
    clauses: tuple[Scope, ...]
    objective: Objective | None
    known: float | None
    undecided: tuple[Check, ...] = ()
    flipped: int | None = None  # the position of a generated instance whose sense is flipped (a mutant's)

    @property
    def sense(self) -> ObjSense | None:
        return None if self.objective is None else self.objective.sense

    @property
    def optimum(self) -> float | None:
        return self.known

    def variables(self) -> Mapping[Hashable, Domain]:
        decisions = self.model.decisions
        return {
            column: Domain(
                var_type=decisions[column.name].var_type, lb=decisions[column.name].lb, ub=decisions[column.name].ub
            )
            for column in self.model.columns()
        }

    def namespace(self, answer: Answer, align: Alignment) -> tuple[Finding, ...]:
        return ()

    def read(self, answer: Answer, placed: Sequence[Placed]) -> tuple[dict[Hashable, Cell], tuple[Finding, ...]]:
        values: dict[Hashable, Cell] = {}
        for cell in placed:
            values.setdefault(cell.variable, cell.value)
        return values, ()

    def instances(self) -> list[Instance]:
        """The generated instances of the clauses, the one at ``flipped`` with its sense flipped."""
        instances = self.model.generate(self.clauses)
        if self.flipped is not None:
            instance = instances[self.flipped]
            instances[self.flipped] = Instance(instance.form, FLIPPED_SENSE[instance.sense], instance.row)
        return instances

    def evaluate(self, values: Mapping[Hashable, Cell], half_widths: Mapping[Hashable, float]) -> Evaluation:
        model = self.model
        for instance in self.instances():
            lhs = model.evaluate(instance.form, values)
            if not model.holds(lhs, instance.sense):
                message = f"a generated clause is violated: {model.render(instance)} (left side - right side = {lhs})"
                finding = Finding(check=Check.CONSTRAINT, label=f"row {instance.row}", message=message)
                return Evaluation(findings=(finding,), reached=None, point=dict(values))
        reached = model.evaluate(model.objective_form(self.objective), values)
        return Evaluation(findings=(), reached=reached, point=dict(values))

    def default_alignment(self) -> Alignment | None:
        return _LanguageCells(model=self.model)

    def with_model(self, model: AnrModel) -> LanguageReference:
        """The same clauses and objective over another model (a mutant's)."""
        return replace(self, model=model)


def model_with_decision(model: AnrModel, name: str, **changes: float | None) -> AnrModel:
    """A shallow copy of ``model`` whose decision ``name`` has the bounds ``changes`` give."""
    changed = copy.copy(model)
    changed.decisions = {**model.decisions, name: replace(model.decisions[name], **changes)}
    return changed


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class _EnumeratedCells:
    """The enumeration's reading of an answer: a decision named bare in the domains is query-wide, one value on every
    row; any other ``x`` is per row, its cells ``x0``, ``x1``, ... With ``names``, the answer is one assignment, each
    name its own column."""

    domains: tuple[str, ...]
    names: tuple[Hashable, ...] | None = None
    reason: None = None

    @property
    def decisions(self) -> frozenset[str]:
        if self.names is not None:
            return frozenset(str(name) for name in self.names)
        return frozenset(name.rstrip("0123456789") for name in self.domains)

    def place(self, answer: Answer, variables: Mapping[Hashable, object]) -> Placement:
        if self.names is not None:
            return Placement(placed=tuple(_cell(answer, 0, name, name) for name in self.names))
        placed: list[Placed] = []
        rows = range(len(answer.rows))
        for name in {n.rstrip("0123456789") for n in self.domains}:
            if name in self.domains:
                if len({answer.cell(i, name) for i in rows}) != 1:
                    message = f"query-wide {name} differs across rows: {answer.as_dicts()}"
                    return _stop(placed, Check.ONE_VALUE, name, message)
                placed.extend(_cell(answer, i, name, name) for i in rows)
            else:
                placed.extend(_cell(answer, i, name, f"{name}{i}") for i in rows)
        return Placement(placed=tuple(placed))

    def owns(self, name: Hashable) -> bool:
        return True

    def missing(self, name: Hashable) -> float | None:
        return None


def _cell(answer: Answer, row: int, column: Hashable, variable: Hashable) -> Placed:
    return Placed(variable=variable, value=answer.cell(row, column), row=row, column=str(column))


@dataclass(frozen=True, slots=True, kw_only=True)
class EnumeratedReference:
    domains: dict[str, Sequence[int] | None]
    feasible: Callable[[Mapping[str, int]], bool]
    objective: Callable[[Mapping[str, int]], float]
    maximize: bool
    undecided: tuple[Check, ...] = ()
    names: tuple[Hashable, ...] | None = None
    known: float | None = None  # the optimum, when it is known without enumerating (a mutant's)

    @property
    def sense(self) -> ObjSense:
        return ObjSense.MAXIMIZE if self.maximize else ObjSense.MINIMIZE

    @property
    def optimum(self) -> float:
        return _optimum(self) if self.known is None else self.known

    def variables(self) -> Mapping[Hashable, Domain]:
        return {name: _enumerated_domain(values) for name, values in self.domains.items()}

    def namespace(self, answer: Answer, align: Alignment) -> tuple[Finding, ...]:
        return ()

    def read(self, answer: Answer, placed: Sequence[Placed]) -> tuple[dict[Hashable, Cell], tuple[Finding, ...]]:
        values: dict[Hashable, Cell] = {}
        for cell in placed:
            values.setdefault(cell.variable, cell.value)
        if not all(float(v).is_integer() for v in values.values()):
            return values, (Finding(check=Check.WHOLE, label="answer", message=f"not whole: {values}"),)
        outside = [
            Finding(check=Check.MEMBER, label=str(name), message=f"{name} = {value} is outside its domain")
            for name, value in values.items()
            if self.domains.get(name) is not None and value not in self.domains[name]
        ]
        return values, tuple(outside)

    def evaluate(self, values: Mapping[Hashable, Cell], half_widths: Mapping[Hashable, float]) -> Evaluation:
        whole = {name: int(value) for name, value in values.items()}
        if not self.feasible(whole):
            message = f"DeciDB's answer violates a constraint: {whole}"
            return Evaluation(
                findings=(Finding(check=Check.CONSTRAINT, label="answer", message=message),), reached=None, point=whole
            )
        return Evaluation(findings=(), reached=self.objective(whole), point=whole)

    def default_alignment(self) -> Alignment | None:
        return _EnumeratedCells(domains=tuple(self.domains), names=self.names)


def _enumerated_domain(values: Sequence[int] | None) -> Domain:
    if not values:
        return Domain(var_type=VarType.INTEGER, lb=None, ub=None, values=values)
    return Domain(var_type=VarType.INTEGER, lb=min(values), ub=max(values), values=values)


def _optimum(reference: EnumeratedReference) -> float:
    """The optimum over every assignment, enumerated when first asked for."""
    return brute_force.optimum(reference.domains, reference.feasible, reference.objective, reference.maximize)


def assignment(
    names: Sequence[Hashable],
    feasible: Callable[[Mapping[str, int]], bool],
    objective: Callable[[Mapping[str, int]], float],
) -> Reference:
    """One given assignment of ``names`` against ``feasible`` and ``objective``, with no domains and no optimum."""
    return EnumeratedReference(
        domains={name: None for name in names},
        feasible=feasible,
        objective=objective,
        maximize=True,
        names=tuple(names),
    )
