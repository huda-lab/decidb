"""The mutants of a judgment's reference: each differs from the true reference in one stated way, so a judge that
passes DeciDB's answer against one proves nothing about the step the change reaches (mutation analysis; each mutant is
a Decorator of the reference it changes).

=========  ==============================================================  ==========  =============
Operator   Change                                                          Must fail   Solves again
=========  ==============================================================  ==========  =============
M1         one row's ``<=`` and ``>=`` traded: a row over the answer's     step 4      no
           variables that holds with slack beyond 10 times its room
           (path ``direct``), or a helper row that holds that way at the
           true verdict's point, checked there (path ``completion``); a
           generated instance of the language model; ``feasible`` negated
M2         a row binding at the answer's values dropped, the model         step 5      yes
           solved again, when its optimum is better beyond the room
M3         the optimum moved by 10 times the step-5 room                   step 5      no
M4         the bound of a variable the answer gives moved past its value   step 3      no
           by 10 times the step-3 room; an enumerated domain without it
M5         the objective's sense flipped, the model solved again, when     step 5      yes
           its optimum differs beyond the room
M6         the answer's decision cells moved one row on, when two rows     reported    no
           differ
=========  ==============================================================  ==========  =============

``mutants(judgment)`` gives every mutant that applies to a judgment, at most one per operator and path; ``full=True``
adds M2 and M5, which solve through the completion backend (``testkit/judge/reference.py``). ``assess_mutant`` judges
the judgment's answer against one, with the judgment's own alignment, tolerance and restated objective.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace

from testkit.judge.alignment import Alignment
from testkit.judge.answer import Answer, Judgment, Verdict, assess
from testkit.judge.reference import (
    FLIPPED_SENSE,
    KAPPA,
    EnumeratedReference,
    LanguageReference,
    RecordedReference,
    Reference,
    complete,
    model_with_decision,
)
from testkit.oracle.evaluate import (
    RowCheck,
    evaluate,
    with_bound,
    with_flipped_objective,
    with_flipped_sense,
    without_row,
)
from testkit.oracle.model import ObjSense, RecordedModel, SolverResult, SolverStatus
from testkit.oracle.tolerance import SOLVER

#: How far beyond its room a mutant moves what it changes.
FACTOR = 10.0


@dataclass(frozen=True, slots=True, kw_only=True)
class Mutant:
    """One mutant: its operator, the path it reaches, its reference, the answer it is judged on, and the alignment
    when it is not the judgment's (the language reference's, which reads the bounds a mutant changes)."""

    operator: str
    path: str  # "direct" or "completion"
    reference: Reference
    answer: Answer
    align: Alignment | None = None


def assess_mutant(judgment: Judgment, mutant: Mutant) -> Verdict:
    """The judgment's answer, or the mutant's, against the mutant's reference, with the judgment's other inputs."""
    return assess(
        mutant.answer,
        mutant.reference,
        mutant.align or judgment.align,
        origin=judgment.verdict.origin,
        objective_tolerance=judgment.objective_tolerance,
        restated_objective=judgment.restated_objective,
        objective=judgment.objective,
    )


def mutants(judgment: Judgment, *, full: bool = False) -> list[Mutant]:
    """Every mutant of the judgment's reference that applies to its verdict (M2 and M5 only when ``full``)."""
    reference, verdict = judgment.reference, judgment.verdict
    path = "completion" if verdict.completed else "direct"
    if isinstance(reference, RecordedReference) and verdict.completed:
        reference = replace(reference, at=dict(verdict.point))  # no mutant solves the completion again
        judgment = replace(judgment, reference=reference)
    found = _with(judgment, path, _common(judgment)) + _of_reference(judgment, path, full)
    shifted = _shifted(judgment.answer, judgment.align)
    if shifted is not None:
        known = reference if verdict.optimum is None else _with_optimum(reference, verdict.optimum)
        found.append(Mutant(operator="M6", path=path, reference=known, answer=shifted))
    return found


def _of_reference(judgment: Judgment, path: str, full: bool) -> list[Mutant]:
    """M1 and M4 (M2 and M5 with ``full``) of the reference's own kind."""
    reference = judgment.reference
    match reference:
        case RecordedReference(model=model) if model is not None:
            return _recorded(judgment, reference, path, full)
        case LanguageReference():
            return _language(judgment, reference, path)
        case EnumeratedReference():
            return _with(judgment, path, _enumerated(reference, judgment.verdict))
    return []


def _with(judgment: Judgment, path: str, changes: Iterator[tuple[str, Reference]]) -> list[Mutant]:
    return [Mutant(operator=op, path=path, reference=ref, answer=judgment.answer) for op, ref in changes]


def _common(judgment: Judgment) -> Iterator[tuple[str, Reference]]:
    """M3: the optimum moved by 10 times the step-5 room, away from what the answer reaches."""
    reference, verdict = judgment.reference, judgment.verdict
    optimum = verdict.optimum
    if optimum is None or not math.isfinite(optimum):
        return
    room = judgment.objective_tolerance.room(optimum) + verdict.objective_room
    shift = FACTOR * max(room, SOLVER * max(1.0, abs(optimum)))
    moved = optimum + shift if reference.sense is not ObjSense.MINIMIZE else optimum - shift
    yield "M3", _with_optimum(reference, moved)


def _with_optimum(reference: Reference, optimum: float) -> Reference:
    match reference:
        case RecordedReference(result=result):
            return replace(reference, result=SolverResult(result.status, optimum, result.variable_values))
        case LanguageReference() | EnumeratedReference():
            return replace(reference, known=optimum)
    raise TypeError(f"no optimum to move on {type(reference).__name__}")


def _recorded(judgment: Judgment, reference: RecordedReference, path: str, full: bool) -> list[Mutant]:
    """M1 on a direct row and on a helper row, M4, and with ``full`` M2 and M5. A mutant of a completed verdict keeps
    its point (``at``), so it solves nothing."""
    verdict, answer = judgment.verdict, judgment.answer
    model = reference.model
    width = max((answer.half_width(column) for column in answer.rounded), default=0.0)
    widths = {name: width for name in verdict.values}
    direct = evaluate(model, verdict.values, widths)
    found = []
    row = _slack_row(direct.rows)
    if row is not None:
        changed = replace(reference, model=with_flipped_sense(model, row))
        found.append(Mutant(operator="M1", path="direct", reference=changed, answer=answer))
    if verdict.completed:
        at = evaluate(model, verdict.point, widths).rows
        row = _slack_row([row for row in at if row.index in set(direct.pending)], lambda row: KAPPA * row.scale)
        if row is not None:
            changed = replace(reference, model=with_flipped_sense(model, row))
            found.append(Mutant(operator="M1", path="completion", reference=changed, answer=answer))
    for name, value in verdict.values.items():
        bound = with_bound(model, name, lb=None, ub=float(value) - FACTOR * (SOLVER + width))
        found.append(Mutant(operator="M4", path=path, reference=replace(reference, model=bound), answer=answer))
        break
    if full:
        found += _with(judgment, path, _solved_again(reference, verdict, direct.rows, judgment))
    return found


def _slack_row(rows: Sequence[RowCheck], extra: Callable[[RowCheck], float] = lambda row: 0.0) -> int | None:
    """The first ``<=`` or ``>=`` row that holds with slack beyond ``FACTOR`` times its room (plus ``extra``)."""
    for row in rows:
        slack = {"<=": row.rhs - row.lhs, ">=": row.lhs - row.rhs}.get(row.sense)
        if slack is not None and slack > FACTOR * (row.room + extra(row)):
            return row.index
    return None


def _solved_again(
    reference: RecordedReference, verdict: Verdict, rows: Sequence[RowCheck], judgment: Judgment
) -> Iterator[tuple[str, Reference]]:
    """M2 and M5: a model changed, solved again, kept when its optimum is out of the step-5 room of the true one."""
    optimum = verdict.optimum
    room = judgment.objective_tolerance.room(optimum) + verdict.objective_room
    binding = next((row.index for row in rows if row.sense != "=" and abs(row.lhs - row.rhs) <= row.room), None)
    candidates = [] if binding is None else [("M2", without_row(reference.model, binding))]
    candidates.append(("M5", with_flipped_objective(reference.model)))
    for operator, model in candidates:
        result = complete(model, reference.settings)
        if result is None or result.status != SolverStatus.OPTIMAL or result.objective_value is None:
            continue
        if abs(result.objective_value - optimum) > room:
            yield operator, replace(reference, model=model, result=result)


def _language(judgment: Judgment, reference: LanguageReference, path: str) -> list[Mutant]:
    """M1 on the first generated instance that holds with slack beyond 10 times ``SOLVER``; M4 on the first decision
    the answer gives, its upper bound 10 times ``SOLVER`` below the value, judged through the changed model's own
    alignment."""
    model, values, answer = reference.model, judgment.verdict.values, judgment.answer
    found = []
    for index, instance in enumerate(reference.instances()):
        if instance.sense in FLIPPED_SENSE and abs(model.evaluate(instance.form, values)) > FACTOR * SOLVER:
            found.append(Mutant(operator="M1", path=path, reference=replace(reference, flipped=index), answer=answer))
            break
    for column, value in values.items():
        lb = min(model.decisions[column.name].lb, value)
        changed = reference.with_model(model_with_decision(model, column.name, ub=value - FACTOR * SOLVER, lb=lb))
        found.append(
            Mutant(operator="M4", path=path, reference=changed, answer=answer, align=changed.default_alignment())
        )
        break
    return found


def _enumerated(reference: EnumeratedReference, verdict: Verdict) -> Iterator[tuple[str, Reference]]:
    """M1: ``feasible`` negated; M4: the first domain the answer reaches without the answer's value."""
    feasible = reference.feasible
    yield "M1", replace(reference, feasible=lambda assignment: not feasible(assignment))
    for name, value in verdict.values.items():
        domain = reference.domains.get(name)
        if domain is not None:
            shrunk = {**reference.domains, name: tuple(v for v in domain if v != value)}
            yield "M4", replace(reference, domains=shrunk, known=verdict.optimum)
            break


def _shifted(answer: Answer, align: Alignment) -> Answer | None:
    """M6: each row's decision cells moved to the next row, when two rows' decision cells differ."""
    at = [i for i, column in enumerate(answer.columns) if column in align.decisions]
    cells = [tuple(row[i] for i in at) for row in answer.rows]
    if len(set(map(repr, cells))) < 2:
        return None
    rows = []
    for index, row in enumerate(answer.rows):
        moved = dict(zip(at, cells[(index + 1) % len(cells)]))
        rows.append(tuple(moved.get(i, cell) for i, cell in enumerate(row)))
    return replace(answer, rows=tuple(rows))
