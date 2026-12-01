"""The engine of a raw case (``testkit/cases/case.py``): the steps of a hand-built oracle test, in its order.

``run`` asks DeciDB, reads the oracle's rows, fills and solves the recorded model, and last judges DeciDB's rows against
it with ``judge_against_oracle``, lined up with the oracle's rows by ``by_data``. The engine adds no check of its own:
the CLI wrapper's checks apply to its queries as they did to the test's.
"""

from __future__ import annotations

from testkit.cases.case import RawCase
from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle
from testkit.oracle.recorder import RecordingSolver


def run(case: RawCase, cli, conn, oracle: RecordingSolver) -> None:
    """Run ``case`` as the test it restates ran: query, fetch, model, solve, check."""
    rows, cols = cli.execute(case.sql)
    data = conn.execute(case.data_sql).fetchall()
    oracle.create_model(case.label)
    case.model(oracle, data)
    result = oracle.solve()
    judge_against_oracle(rows, cols, result, by_data(data, list(case.decisions)))
