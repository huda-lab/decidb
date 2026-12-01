"""A quadratic-constraint answer, read and judged whether or not the solver proved it optimal.

Gurobi may end a non-convex QCQP SUBOPTIMAL: a feasible incumbent it could not prove optimal, which DeciDB returns with
a caveat on stderr. ``answer_of`` reads such an answer as any other, ``assert_oracle_obj`` judges it against the
oracle's whole model with its optimality aside, and ``expect_gurobi`` fails a test that leaves one unjudged, and
accepts HiGHS's refusal of a quadratic constraint. The suites of quadratic constraints import them from here.
"""

import functools
from dataclasses import dataclass

from testkit.harness.output import ERROR_HEADER, DeciDBCliError
from testkit.judge.alignment import Alignment
from testkit.judge.answer import judge_against_oracle
from testkit.judge.errors import assert_installation_gap
from testkit.oracle.model import SolverStatus
from testkit.oracle.tolerance import SQUARE


@dataclass(frozen=True, eq=False)
class Answer:
    """DeciDB's rows and columns, and whether the solver proved them optimal."""

    rows: list[tuple]
    cols: list[str]
    proven: bool


#: The SUBOPTIMAL answers the running test has not judged yet: ``expect_gurobi`` fails a test that leaves one.
UNJUDGED: list[Answer] = []


def answer_of(cli, sql) -> Answer:
    """``sql``'s answer. A SUBOPTIMAL one is judged as any other, its optimality aside (``assert_oracle_obj``), and its
    caveat must be printed: stderr holds a line besides the ``DECIDB_STATUS:`` marker, and no error. The marker, not
    the caveat's wording, says the answer is SUBOPTIMAL."""
    try:
        rows, cols = cli.execute(sql)
        return Answer(rows, cols, proven=True)
    except DeciDBCliError as error:
        if error.status != "SUBOPTIMAL":
            raise
        assert error.message.strip() and not ERROR_HEADER.search(error.message), error.message
        answer = Answer(error.rows, error.columns, proven=False)
        UNJUDGED.append(answer)
        return answer


def expect_gurobi(func):
    """Decorator: run the test, and accept a HiGHS quadratic rejection as passing. Every SUBOPTIMAL answer the test
    reads must be judged (``answer_of``)."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        UNJUDGED.clear()
        try:
            func(*args, **kwargs)
        except DeciDBCliError as e:
            assert_installation_gap(kwargs["decidb_cli"].backend(), str(e))
            return
        assert not UNJUDGED, f"a SUBOPTIMAL answer the test never judged: {UNJUDGED}"

    return wrapper


def assert_oracle_obj(oracle_solver, answer: Answer, align: Alignment, tol=SQUARE) -> bool:
    """Solve the oracle and judge ``answer``'s rows, lined up by ``align``, against its whole model: bounds, whole
    values, every constraint and, for an answer the solver proved optimal, the objective they reach against the
    optimum. Return whether the answer is proven optimal, so a test checks a property of the optimum only then.

    The tolerance is looser than the linear suite's 1e-4 because QCQP
    constraints of the form ``POWER(expr, 2) <= 0`` are only satisfied to
    Gurobi's feasibility tolerance (~1e-6). A small residual in the
    quadratic constraint translates into a proportional drift in the
    variable values and thus the objective. 5e-2 comfortably rejects real
    encoding bugs (which would differ by orders of magnitude) while
    accommodating legitimate solver noise.
    """
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL, f"Oracle failed to solve: status={result.status}"
    judge_against_oracle(answer.rows, answer.cols, result, align, tolerance=tol, objective=answer.proven)
    if answer in UNJUDGED:
        UNJUDGED.remove(answer)
    return answer.proven
