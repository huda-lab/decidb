"""The one judge of an answer: ``judge`` runs five steps against a reference (``testkit/judge/reference.py``) through an
alignment (``testkit/judge/alignment.py``) and raises the findings whose check its caller names; ``assess`` is the
steps alone.

``judge_against_oracle`` judges DeciDB's rows, lined up by the test's alignment, against the whole model the test's
oracle solved, every check enforced. ``judge_rows``, ``judge_assignment`` and ``judge_language`` are adapters: each
judges with ``checks=frozenset()``, so nothing is raised by the judge, then raises what it raised before the one judge,
decided by the same comparison on the same numbers, in the same order and words.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Callable, Final, Hashable, TypeAlias

from testkit.oracle.model import SolverResult
from testkit.oracle.tolerance import FLOAT, ORACLE_GAP, Abs, Scaled, Tolerance


# ---------------------------------------------------------------------------
# The one judge: an answer against a reference, in five steps
# ---------------------------------------------------------------------------

#: A value as the harness parsed it.
Cell: TypeAlias = object


class Check(StrEnum):
    """What a finding is about, by the step that finds it."""

    ALIGN = "align"  # step 1: a cell on no variable, a NULL on one, an owned variable no cell gives
    ONE_VALUE = "one value"  # step 2: the cells on one variable differ
    WHOLE = "whole"  # step 3: an INTEGER that is not whole, a BINARY that is not 0 or 1
    BOUND = "bound"  # step 3: a value beyond a recorded lb or ub
    MEMBER = "member"  # step 3: a value outside an enumerated domain
    CONSTRAINT = "constraint"  # step 4: a row, a generated instance, or the enumeration's feasible()
    COMPLETION = "completion"  # step 4: no helper values complete the answer, or the completion is undecided
    OPTIMUM = "optimum"  # step 5: the objective the answer reaches against the optimum
    RESTATED = "restated"  # step 5: the test's restated objective against the optimum
    RESTATEMENT = "restatement"  # step 5: the restated objective against the one reached

    @property
    def step(self) -> int:
        """The step that finds it, 1-5."""
        return _STEPS[self]

    @property
    def blocking(self) -> bool:
        """Whether a finding of it leaves the later steps without the values they read: a misplaced cell, two values
        for one variable, a whole variable off its grid. A value outside its bounds or domain is still a value."""
        return self in _BLOCKING


_STEPS: Final = MappingProxyType(
    {
        Check.ALIGN: 1,
        Check.ONE_VALUE: 2,
        Check.WHOLE: 3,
        Check.BOUND: 3,
        Check.MEMBER: 3,
        Check.CONSTRAINT: 4,
        Check.COMPLETION: 4,
        Check.OPTIMUM: 5,
        Check.RESTATED: 5,
        Check.RESTATEMENT: 5,
    }
)
_BLOCKING: Final = frozenset({Check.ALIGN, Check.ONE_VALUE, Check.WHOLE})

#: Every check: what ``judge`` raises when its caller names none.
EVERY_CHECK: Final = frozenset(Check)


class _Absent:
    """A key a row of ``Answer.of_dicts`` does not have: reading it raises ``KeyError``, as the dict did."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<absent>"


_ABSENT: Final = _Absent()


@dataclass(frozen=True, slots=True, kw_only=True)
class Answer:
    """DeciDB's answer: its columns, its rows, and the columns a query prints rounded, with their places."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Cell, ...], ...]
    rounded: Mapping[str, int] = field(default_factory=dict)

    @classmethod
    def of(cls, rows: Iterable[Sequence[Cell]], columns: Sequence[str], *, rounded: Mapping[str, int] | None = None):
        """An answer from rows of cells in the order of ``columns``."""
        return cls(columns=tuple(columns), rows=tuple(tuple(row) for row in rows), rounded=dict(rounded or {}))

    @classmethod
    def of_dicts(cls, rows: Sequence[Mapping[str, Cell]], *, rounded: Mapping[str, int] | None = None):
        """An answer from one mapping per row; its columns are every key, in the order the rows first give them."""
        columns = list(dict.fromkeys(key for row in rows for key in row))
        cells = (tuple(row.get(column, _ABSENT) for column in columns) for row in rows)
        return cls(columns=tuple(columns), rows=tuple(cells), rounded=dict(rounded or {}))

    def cell(self, row: int, column: str) -> Cell:
        """The cell of ``column`` on row ``row``; ``KeyError(column)`` where the row has none."""
        if column not in self.columns:
            raise KeyError(column)
        value = self.rows[row][self.columns.index(column)]
        if value is _ABSENT:
            raise KeyError(column)
        return value

    def as_dicts(self) -> list[dict[str, Cell]]:
        """One dict per row, as ``of_dicts`` read them."""
        return [{c: v for c, v in zip(self.columns, row) if v is not _ABSENT} for row in self.rows]

    def half_width(self, column: str) -> float:
        """How far the true value of a cell lies from the printed one: ``0.5·10^-k`` for a column printed rounded to
        ``k`` places, 0 for any other."""
        places = self.rounded.get(column)
        return 0.0 if places is None else 0.5 * 10.0**-places


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    """One thing wrong with an answer: its check, what it is about, and one plain statement with the numbers."""

    check: Check
    label: str
    message: str
    data: Mapping[str, float | str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    """What the judge found, with the numbers it found it at."""

    origin: str  # the caller: "strict", "judge_rows", "judge_language", ...
    findings: tuple[Finding, ...]
    reached: float | None  # the objective DeciDB's values reach on the reference
    optimum: float | None
    values: Mapping[Hashable, Cell]  # each variable's value in DeciDB's answer, after steps 1-2
    undecided: tuple[Check, ...] = ()  # checks the reference could not decide: an enforced one fails (judge)
    completed: bool = False  # steps 4-5 went through a completion of the helper variables
    unaligned: str | None = None  # the reason, when the alignment lines nothing up
    point: Mapping[Hashable, float] = field(default_factory=dict)  # where step 4 evaluated the rows
    objective_room: float = 0.0  # the room rounding brings to the objective reached

    def failed(self, check: Check) -> bool:
        """Whether a finding of ``check`` is among the findings."""
        return any(finding.check is check for finding in self.findings)


class JudgeFailure(AssertionError):
    """The findings a caller asked the judge to raise; ``str()`` is one line per finding."""

    def __init__(self, verdict: Verdict, enforced: tuple[Finding, ...]) -> None:
        super().__init__("\n".join(f"{finding.check}: {finding.message}" for finding in enforced))
        self.verdict = verdict
        self.enforced = enforced


def assess(
    answer: Answer,
    reference: Reference,  # noqa: F821
    align: Alignment,  # noqa: F821
    *,
    origin: str,
    objective_tolerance: Tolerance,
    restated_objective: float | None = None,
    objective: bool = True,
) -> Verdict:
    """Steps 1-5 of ``answer`` against ``reference`` (1-4 with ``objective=False``). It raises only what the reference or the answer's cells raise (a missing column is a ``KeyError``, as reading it was).

    Each step runs when the steps before it found nothing, so the first finding is the first thing wrong, and no
    step reads values an earlier one found broken; a step-3 finding that is not ``blocking`` lets steps 4-5 run. An
    alignment with a reason (``unaligned``) lines nothing up: after the reference's namespace check, only step 5's
    restated objective is judged.
    """
    verdict = _Draft(origin=origin, undecided=tuple(reference.undecided), unaligned=align.reason)
    placed = _read(verdict, answer, reference, align)
    if placed is None:
        return verdict.done()
    if align.reason is not None:
        return _objective(verdict, reference, None, objective_tolerance, restated_objective).done()
    evaluation = reference.evaluate(verdict.values, {cell.variable: answer.half_width(cell.column) for cell in placed})
    verdict.reached, verdict.point, verdict.completed = evaluation.reached, evaluation.point, evaluation.completed
    verdict.objective_room = evaluation.objective_room
    verdict.undecided += tuple(check for check in evaluation.undecided if check not in verdict.undecided)
    if verdict.add(evaluation.findings) or not objective:
        return verdict.done()
    return _objective(verdict, reference, evaluation, objective_tolerance, restated_objective).done()


def _read(
    verdict: _Draft, answer: Answer, reference: Reference, align: Alignment  # noqa: F821
) -> tuple[Placed, ...] | None:  # noqa: F821
    """Steps 1-3 into ``verdict``: the placed cells, or None when a finding ends the judgment."""
    placement = align.place(answer, reference.variables())
    if verdict.add(placement.findings) or verdict.add(reference.namespace(answer, align)):
        return None
    verdict.values, findings = reference.read(answer, placement.placed)
    if verdict.add(findings) and any(finding.check.blocking for finding in findings):
        return None
    return placement.placed


def judge(
    answer: Answer,
    reference: Reference,  # noqa: F821
    align: Alignment | None = None,  # noqa: F821
    *,
    origin: str,
    objective_tolerance: Tolerance,
    restated_objective: float | None = None,
    objective: bool = True,
    checks: frozenset[Check] = EVERY_CHECK,
) -> Verdict:
    """``assess``, then raise ``JudgeFailure`` with the findings whose check is in ``checks``, or, with none, with a
    check of ``checks`` the judgment could not decide: an enforced check that cannot be decided fails, never passes.
    With no ``align``, the reference's own alignment is used."""
    if align is None:
        align = reference.default_alignment()
        if align is None:
            raise ValueError("the reference has no alignment of its own: pass one")
    verdict = assess(
        answer,
        reference,
        align,
        origin=origin,
        objective_tolerance=objective_tolerance,
        restated_objective=restated_objective,
        objective=objective,
    )
    enforced = tuple(finding for finding in verdict.findings if finding.check in checks)
    if enforced:
        raise JudgeFailure(verdict, enforced)
    undecided = [check for check in verdict.undecided if check in checks]
    if undecided:
        text = "the judge could not decide: " + ", ".join(str(check) for check in undecided)
        raise JudgeFailure(verdict, (Finding(check=undecided[0], label="undecided", message=text),))
    return verdict


@dataclass(slots=True, kw_only=True)
class _Draft:
    """A verdict while the steps run (Builder)."""

    origin: str
    undecided: tuple[Check, ...]
    unaligned: str | None
    findings: list[Finding] = field(default_factory=list)
    reached: float | None = None
    optimum: float | None = None
    values: Mapping[Hashable, Cell] = field(default_factory=dict)
    completed: bool = False
    point: Mapping[Hashable, float] = field(default_factory=dict)
    objective_room: float = 0.0

    def add(self, findings: Iterable[Finding]) -> bool:
        """Add ``findings``; whether there were any."""
        before = len(self.findings)
        self.findings.extend(findings)
        return len(self.findings) > before

    def done(self) -> Verdict:
        return Verdict(
            origin=self.origin,
            findings=tuple(self.findings),
            reached=self.reached,
            optimum=self.optimum,
            values=self.values,
            undecided=self.undecided,
            completed=self.completed,
            unaligned=self.unaligned,
            point=self.point,
            objective_room=self.objective_room,
        )


def _objective(
    verdict: _Draft,
    reference: Reference,  # noqa: F821
    evaluation: Evaluation | None,  # noqa: F821
    tolerance: Tolerance,
    restated: float | None,
) -> _Draft:
    """Step 5: the objective reached against the optimum, and a restated objective against both."""
    optimum = reference.optimum
    verdict.optimum = optimum
    if optimum is None:
        return verdict
    reached = None if evaluation is None else evaluation.reached
    if reached is not None:
        room = tolerance.room(optimum) + evaluation.objective_room
        if not (reached == optimum or abs(reached - optimum) <= room):
            message = f"DeciDB's answer reaches {reached}, and the optimum is {optimum} (room {room:g})"
            verdict.add([Finding(check=Check.OPTIMUM, label="objective", message=message)])
    if restated is not None:
        _restated(verdict, evaluation, tolerance, restated, optimum)
    return verdict


def _restated(
    verdict: _Draft, evaluation: Evaluation | None, tolerance: Tolerance, restated: float, optimum: float  # noqa: F821
) -> None:
    """The test's restated objective against the optimum at the call's tolerance, then against the objective reached:
    within ``Scaled(FLOAT)`` of it, or the certificate's room after a completion."""
    if not tolerance.holds(restated, optimum):
        message = f"the test's objective {restated} is not the optimum {optimum} (room {tolerance.room(optimum):g})"
        verdict.add([Finding(check=Check.RESTATED, label="objective", message=message)])
    reached = None if evaluation is None else evaluation.reached
    if reached is not None:
        room = evaluation.certificate_room if evaluation.completed else Scaled(FLOAT).room(reached)
        if not abs(restated - reached) <= room:
            message = f"the test's objective {restated} is not the {reached} DeciDB's answer reaches (room {room:g})"
            verdict.add([Finding(check=Check.RESTATEMENT, label="objective", message=message)])


# ---------------------------------------------------------------------------
# The adapters: each asks the one judge, then raises what it always raised
# ---------------------------------------------------------------------------


def judge_against_oracle(
    decidb_rows: Sequence[Sequence[Cell]],
    decidb_cols: Sequence[str],
    oracle_result: SolverResult,
    align: Alignment,  # noqa: F821 (testkit/judge/alignment.py)
    *,
    tolerance: float = ORACLE_GAP,
    restated_objective: float | None = None,
    objective: bool = True,
) -> Verdict:
    """DeciDB's rows, lined up by ``align``, against the whole model whose solve returned ``oracle_result``, every
    check enforced: one value per variable, whole values, bounds, every constraint, and the optimum within
    ``Abs(tolerance)``; ``objective=False`` leaves out the optimum, for an answer the solver did not prove optimal.
    The model comes from the ``strictly()`` context (``testkit/judge/strict.py``) every test runs in (``conftest.py``);
    a column the query prints as ``ROUND(<column>, n)`` stands for its interval."""
    from testkit.judge import strict
    from testkit.judge.reference import recorded

    state = strict.current()
    if state is None:
        raise RuntimeError("judge_against_oracle runs inside strictly(), which records the model its oracle solved")
    solve = strict.observed_model(state, oracle_result)
    if solve is None:
        message = "the oracle's result has no recorded model: no solve of this test returned it"
        finding = Finding(check=Check.ALIGN, label="oracle", message=message)
        verdict = Verdict(origin="strict", findings=(finding,), reached=None, optimum=None, values={})
        raise JudgeFailure(verdict, (finding,))
    return judge(
        Answer.of(decidb_rows, decidb_cols, rounded=strict.rounded_columns(state.sql)),
        recorded(solve.result, solve.model, solve.settings),
        align,
        origin="strict",
        objective_tolerance=Abs(tolerance),
        restated_objective=restated_objective,
        objective=objective,
    )


def _raise_first(verdict: Verdict, *, unless: frozenset[Check] = frozenset()) -> None:
    """The verdict's first finding outside ``unless`` as the ``AssertionError`` an ``assert`` with its text raises."""
    for finding in verdict.findings:
        if finding.check not in unless:
            raise AssertionError(finding.message)


def judge_assignment(
    assignment: Mapping[str, int],
    feasible: Callable[[Mapping[str, int]], bool],
    objective: Callable[[Mapping[str, int]], float],
) -> float:
    """One assignment of solver columns, each whole, against ``feasible``: the objective it reaches. A value that is not
    whole, then a broken constraint, raise ``AssertionError``."""
    from testkit.judge.reference import assignment as one_assignment

    verdict = judge(
        Answer.of_dicts([assignment]),
        one_assignment(list(assignment), feasible, objective),
        origin="judge_assignment",
        objective_tolerance=Abs(0.0),
        objective=False,
        checks=frozenset(),
    )
    _raise_first(verdict)
    return verdict.reached


def judge_rows(
    rows: Sequence[Mapping[str, object]],
    domains: Mapping[str, range],
    feasible: Callable[[Mapping[str, int]], bool],
    objective: Callable[[Mapping[str, int]], float],
    maximize: bool = True,
) -> None:
    """Judge DeciDB's answer, one dict per result row, against every assignment of
    ``domains``: a per-row decision ``x`` fills the solver columns ``x0``, ``x1``, ...; a
    query-wide one, named bare in ``domains``, must show one value on every row."""
    from testkit.judge.reference import enumerated

    verdict = judge(
        Answer.of_dicts(rows),
        enumerated(domains, feasible, objective, maximize=maximize),
        origin="judge_rows",
        objective_tolerance=Abs(0.0),
        checks=frozenset(),
    )
    _raise_first(verdict, unless=frozenset({Check.MEMBER, Check.OPTIMUM}))
    assert verdict.reached == verdict.optimum


def judge_language(
    model: AnrModel, answer: Sequence[Row], clauses: Sequence[Scope], objective: Objective | None
) -> float:  # noqa: F821
    """Check DeciDB's answer, row-aligned with the language model's rows, against every generated instance and return
    the objective it reaches. Every row of a class must show one value, whole for a whole-numbered decision and within
    its bounds."""
    from testkit.judge.reference import language

    verdict = judge(
        Answer.of_dicts(answer),
        language(model, clauses, objective),
        origin="judge_language",
        objective_tolerance=Abs(0.0),
        checks=frozenset(),
    )
    _raise_first(verdict)
    return verdict.reached
