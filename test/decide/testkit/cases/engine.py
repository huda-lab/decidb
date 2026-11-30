"""The engine of a raw case (``testkit/cases/case.py``): the steps of a hand-built oracle test, in its order.

``run`` asks DeciDB, reads the oracle's rows, fills and solves the recorded model, builds the coefficients from DeciDB's
columns, and last calls ``compare_solutions`` with the arguments the test passed it. A test names one restatement, so
the other keyword is None, which is that keyword's default. The engine adds no check of its own: the CLI wrapper's
checks apply to its queries as they did to the test's.
"""

from __future__ import annotations

from testkit.cases.case import RawCase
from testkit.judge.answer import compare_solutions
from testkit.oracle.recorder import RecordingSolver


def run(case: RawCase, cli, conn, oracle: RecordingSolver) -> None:
    """Run ``case`` as the test it restates ran: query, fetch, model, solve, coefficients, check."""
    rows, cols = cli.execute(case.sql)
    data = conn.execute(case.data_sql).fetchall()
    oracle.create_model(case.label)
    case.model(oracle, data)
    result = oracle.solve()
    coeff_fn = None if case.coeff is None else case.coeff(cols)
    compare_solutions(rows, cols, result, data, list(case.decisions), coeff_fn=coeff_fn, decidb_objective_fn=case.total)
