"""A raw case: one hand-built oracle test stated as data, which ``testkit/cases/engine.py`` runs.

A raw case holds what a test of the engine's shape holds: DeciDB's query and the query that reads the oracle's rows,
both verbatim; the name of the recorded model and the function that fills it from the rows; the restatement of
DeciDB's objective, either as the coefficients of each row (``coeff``) or as the whole objective (``total``); and the
decisions the check compares. The engine runs the test's steps in the test's order with these, so a case table of a
file states each of its tests once, with one parametrized test (``context/docs/testing/oracle.md`` §3.10).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from testkit.oracle.recorder import RecordingSolver


@dataclass(frozen=True)
class RawCase:
    """One test as data: its id, its two queries, its recorded model and its restatement."""

    id: str  # the test it restates; the pytest id
    sql: str  # DeciDB's query, verbatim
    data_sql: str  # the query that reads the oracle's rows, verbatim
    label: str  # the recorded model's name
    model: Callable[[RecordingSolver, list[tuple]], None]  # fills the model from the rows
    coeff: Callable[[list[str]], Callable[[tuple], dict]] | None = None  # answer columns -> coeff_fn
    total: Callable[[list[tuple], list[str]], float] | None = None  # decidb_objective_fn
    decisions: tuple[str, ...] = ("x",)
