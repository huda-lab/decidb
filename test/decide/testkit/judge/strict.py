"""``strictly()``: the context every test runs in (``conftest.py``), where ``judge_against_oracle`` judges DeciDB's
rows against the whole model the oracle solved.

Inside it, ``judge_against_oracle`` (``testkit/judge/answer.py``) judges the answer with every check enforced
(``origin="strict"``), its rows lined up by the test's alignment; ``compare_solutions``, after its own checks, calls it
with ``by_data``, which pairs DeciDB's rows with the oracle's data by rank. The reference is
``recorded`` with the model of the observed solve whose result is the call's ``oracle_result`` (none: a
``JudgeFailure`` that says the result has no recorded model), the optimum is held at the call's ``Abs(tolerance)``, and
``compare_solutions`` restates the objective it computed. A column the test's DECIDE SQL prints as ``ROUND(<column>, n)``, with or without ``AS``
before its alias, stands for the interval of half a unit of its ``n``-th place (``Answer.rounded``).

The context holds what the judgment reads: the solves ``observe_solves()`` hears (``testkit/oracle/recorder.py``),
the SQL of every query the test runs (a query listener, ``testkit/harness/process.py``), and every judgment made in
it (a judgment listener).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from testkit.harness.process import add_query_listener, remove_query_listener
from testkit.judge.answer import Judgment, add_judgment_listener, remove_judgment_listener
from testkit.oracle.recorder import ObservedSolve, observe_solves

#: ``ROUND(<column>, n)``, then an alias with or without ``AS``.
_ROUND = re.compile(
    r"\bROUND\s*\(\s*(?P<column>\w+)\s*,\s*(?P<places>\d+)\s*\)(?:\s+(?:AS\s+)?(?P<alias>(?!FROM\b|AS\b)\w+))?",
    re.IGNORECASE,
)


@dataclass(slots=True)
class Strict:
    """What a ``strictly()`` context has heard so far."""

    solves: list[ObservedSolve]
    sql: list[str] = field(default_factory=list)
    judgments: list[Judgment] = field(default_factory=list)

    def query(self, result: object, sql: str, env: Mapping[str, str] | None) -> None:
        self.sql.append(sql)


#: The innermost ``strictly()`` context; None outside one.
_STRICT: ContextVar[Strict | None] = ContextVar("strictly", default=None)


def current() -> Strict | None:
    """The ``strictly()`` context the caller runs in, or None."""
    return _STRICT.get()


@contextmanager
def strictly() -> Iterator[Strict]:
    """A context in which ``compare_solutions`` also judges strictly, holding the solves, SQL and judgments it hears."""
    with ExitStack() as stack:
        state = Strict(solves=stack.enter_context(observe_solves()))
        add_query_listener(state.query)
        stack.callback(remove_query_listener, state.query)
        add_judgment_listener(state.judgments.append)
        stack.callback(remove_judgment_listener, state.judgments.append)
        token = _STRICT.set(state)
        stack.callback(_STRICT.reset, token)
        yield state


def rounded_columns(sql_texts: list[str]) -> dict[str, int]:
    """The columns the DECIDE queries of ``sql_texts`` print through ``ROUND(<column>, n)``, by the name they print:
    the alias, else the column."""
    found: dict[str, int] = {}
    for sql in sql_texts:
        if re.search(r"\bDECIDE\b", sql, re.IGNORECASE):
            for match in _ROUND.finditer(sql):
                found[match["alias"] or match["column"]] = int(match["places"])
    return found


def observed_model(state: Strict, result: object) -> ObservedSolve | None:
    """The observed solve whose result is ``result`` itself."""
    return next((solve for solve in state.solves if solve.result is result), None)
