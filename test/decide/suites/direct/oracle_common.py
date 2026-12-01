"""The scaffold every direct-solve oracle suite shares (`suites/direct/rules/test_s1_uniform_matroid.py`,
`suites/direct/rules/test_a1_separable_box.py`).

A rule's suite supplies its own case table, its own function that builds the oracle model, and its own check of one
DeciDB assignment, and keeps a forced backend out of the way by declaring the fixture `unforced_solver`
(test/decide/conftest.py). This module supplies the rest: running a query under a `decide_direct_solve` mode, running
one in a process with no Gurobi licence (`without_gurobi`), the outcome of a query as a value to compare, the `VALUES`
list for a table of records, `sql_literal` (the one spelling of a constant), the check that both paths raise the same
error (`same_error_on_both_paths`), and the "oracle, `off`, `require`" comparison itself.

The oracle cache keys each result by the model the test builds (`testkit/oracle/cache.py`), so moving or renaming a test
keeps its entries, and a change to its model solves it again.
"""

import contextlib
import os
import re
import subprocess

import pytest

from testkit.harness.output import DeciDBCliError
from testkit.oracle.model import SolverStatus
from testkit.cases.sqltext import typed_literal as sql_literal  # noqa: F401 -- the direct suites import it from here
from testkit.judge.errors import INFEASIBLE, UNBOUNDED, assert_error_text

from suites.direct.differential import error_class


def run(cli, sql, mode, expect_number_range=False, expect_warnings=()):
    """Runs `sql` with `decide_direct_solve` set to `mode`; returns `(rows, columns)`.

    `expect_number_range` declares the number-range warning, and `expect_warnings` the DECIDE warnings, as
    `DeciDBCli.execute` takes them. Only a query the solver answers builds a model, so `off` warns when the model holds
    a number out of range, and `auto` does when the rule declines the query. `require` warns of a number only where a
    rule's own arithmetic loses precision, and never prints a DECIDE warning, which only the solver path prints.
    """
    return cli.execute(
        f"SET decide_direct_solve='{mode}'; {sql}",
        expect_number_range=expect_number_range,
        expect_warnings=expect_warnings,
    )


def outcome(cli, sql, mode, expect_number_range=False, expect_warnings=()):
    """`("ok", rows)` or `("error", error class)`, so two paths can be compared as values."""
    try:
        return "ok", run(cli, sql, mode, expect_number_range, expect_warnings)[0]
    except DeciDBCliError as error:
        return "error", error_class(str(error))


def same_error_on_both_paths(cli, sql, expected, word=None, number_range=False, warnings=()):
    """Checks that `sql` raises `expected` under `off` and under `require` (`language/errors.md` rules 5 and 7).

    `expected` is a verdict, `INFEASIBLE` or `UNBOUNDED`, whose whole line each path prints, or a `(kind, at)` pair: an
    error of that class that points at `at` (`assert_error_text`), with `word` in it when one place has two errors of
    one kind. `number_range` and `warnings` are what the solver path (`off`) prints first, as `agree_with_oracle`
    takes them.
    """
    for mode in ("off", "require"):
        with pytest.raises(DeciDBCliError) as raised:
            run(cli, sql, mode, number_range and mode == "off", warnings if mode == "off" else ())
        message = raised.value.message
        try:
            if expected in (INFEASIBLE, UNBOUNDED):
                assert re.search(expected, message), message
            else:
                kind, at = expected
                assert_error_text(message, kind=kind, at=at, word=word)
        except AssertionError as error:
            raise AssertionError(f"[{mode}] {error}") from None


def without_gurobi(exe_path, tmp_path, extra_env=None):
    """Returns `run(sql)`, which runs a statement in a process that cannot reach a Gurobi licence. `extra_env` is set
    after the `DECIDB_FORCE*` variables are stripped, as in `{"DECIDB_FORCE_SOLVER": "highs"}`."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("GRB", "GUROBI", "DECIDB_FORCE"))}
    env.update(GRB_LICENSE_FILE=str(tmp_path / "missing.lic"), HOME=str(tmp_path), **(extra_env or {}))

    def run_sql(sql):
        return subprocess.run([exe_path, "-noheader", "-list", "-c", sql], env=env, capture_output=True, text=True)

    return run_sql


def values_clause(records, names, types, literal):
    """The body of a `VALUES` list: one tuple per record, `names` in order, each value through `literal(value, type)`."""
    return ", ".join("(" + ", ".join(literal(record[n], types[n]) for n in names) + ")" for record in records)


def agree_with_oracle(cli, sql, oracle, check_assignment, modes=("off", "require"), number_range=False, warnings=()):
    """Checks that DeciDB, on each of `modes`, gives the answer the oracle's result says it should.

    `oracle` is the solved oracle model. When it is infeasible or unbounded, every mode must raise that error. Otherwise
    every mode must return an assignment for which `check_assignment(rows, columns, mode)` raises no AssertionError; the
    callback owns what a valid assignment is for the rule (row layout, boxes, constraints, objective value).
    `number_range` says the query's model holds a number of 1e6
    or more: the solver path (`off`) warns, and the direct path (`require`) builds no model and prints nothing.
    `warnings` are the DECIDE warnings the solver path prints (a clause that constrains nothing, an objective that is
    0), before its answer or its error; the direct path prints none.
    """
    if oracle.status in (SolverStatus.INFEASIBLE, SolverStatus.UNBOUNDED):
        pattern = INFEASIBLE if oracle.status == SolverStatus.INFEASIBLE else UNBOUNDED
        for mode in modes:
            with pytest.raises(DeciDBCliError, match=pattern):
                run(cli, sql, mode, number_range and mode == "off", warnings if mode == "off" else ())
        return
    assert oracle.status == SolverStatus.OPTIMAL, oracle.status
    for mode in modes:
        rows, columns = run(cli, sql, mode, number_range and mode == "off", warnings if mode == "off" else ())
        try:
            check_assignment(rows, columns, mode)
        except AssertionError as error:
            raise AssertionError(f"[{mode}] {error}") from None
