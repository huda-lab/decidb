"""A scope test's model: the rows and decisions of one query, solved and judged through the language oracle.

``ScopeModel`` and ``ScopedModel`` take the statements of ``testkit/oracle/scoped.py`` and hand each one's language
oracle statement to one ``AnrModel`` (``testkit/oracle/language.py``): ``solve`` returns the optimum of the model the
language defines, through the solver the test passes in, and ``judge`` checks DeciDB's answer with
``judge_language`` (``testkit/judge/answer.py``) and returns the objective it reaches. ``ScopeModel`` states keyed
declarations with row and sum clauses (``RowClause``, ``SumClause``, ``Objective``); ``ScopedModel`` adds the clause
scopes (``Scoped``, ``ScopedObjective``) under the names ``solve_scoped`` and ``judge_scoped``, and ``check``, which
raises the language's run-time error (``ScopeError``) for the data, if any.
"""

from __future__ import annotations

from typing import Mapping, Sequence

from testkit.judge.answer import judge_language
from testkit.oracle.language import AnrModel, Decision
from testkit.oracle.model import SolverStatus
from testkit.oracle.recorder import RecordingSolver
from testkit.oracle.scoped import Objective, RowClause, Scoped, ScopedObjective, SumClause

Row = Mapping[str, object]


class ScopeModel:
    """The rows and decisions of one query, with each decision's classes."""

    def __init__(self, rows: Sequence[Row], decisions: Sequence[Decision]):
        self._model = AnrModel(rows, decisions)
        self.rows = self._model.rows
        self.decisions = self._model.decisions
        self.classes = self._model.classes

    def class_count(self, name: str) -> int:
        """How many decisions ``name`` stands for: one per class among the rows."""
        return len(set(self.classes[name]) - {None})

    def column_count(self) -> int:
        return sum(self.class_count(name) for name in self.decisions)

    def solve(
        self,
        solver: RecordingSolver,
        clauses: Sequence[RowClause | SumClause | Scoped],
        objective: Objective | ScopedObjective,
    ) -> float:
        """The optimum of the model the language defines."""
        solution = self._model.solve(solver, [clause.statement() for clause in clauses], objective.statement())
        assert solution.status == SolverStatus.OPTIMAL, f"oracle model is not optimal: {solution.status}"
        return solution.objective

    def judge(
        self,
        answer: Sequence[Row],
        clauses: Sequence[RowClause | SumClause | Scoped],
        objective: Objective | ScopedObjective,
    ) -> float:
        """Check DeciDB's answer -- its result rows, aligned with ``self.rows`` -- and return the objective it
        reaches. Every row of a class must show one value, whole for a whole-numbered decision and within its
        bounds, and every generated clause must hold."""
        return judge_language(self._model, answer, [clause.statement() for clause in clauses], objective.statement())


class ScopedModel(ScopeModel):
    """``ScopeModel`` with the clause scopes: ``when``, ``per`` and ``by``, a scope inside a reducer, the
    objective's ``when`` and its two-level form."""

    solve_scoped = ScopeModel.solve
    judge_scoped = ScopeModel.judge

    def check(self, clauses: Sequence[Scoped], objective: ScopedObjective | None = None) -> None:
        """Raise the ``ScopeError`` the language defines for this data, if any."""
        self._model.generate([clause.statement() for clause in clauses])
        if objective is not None:
            self._model.objective_form(objective.statement())
