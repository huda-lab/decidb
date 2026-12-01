"""The test kit's harness (``testkit/harness``), its error checks (``testkit/judge/errors.py``), the wrapper the
fixtures return (``testkit/cases/checked_cli.py``) and the plugin that checks the run's switches
(``testkit/plugins/run_config.py``).

No test starts DeciDB or reaches a query listener a run registered. A wrapper is built on a binary that is never run,
and its arguments are read without a process; the tests of ``process.run`` run the Python interpreter. A test that
calls ``process.run`` or ``process.check``, or registers a listener, does so under
``monkeypatch.setattr(process, "_LISTENERS", [])``, so the suite log of a capture never hears of it; a ``SuiteLog`` is
built on ``tmp_path`` and called directly. The switches of the matrix are unset before each test, which sets the ones it
reads with ``monkeypatch``, so every test reads the same in each mode of the matrix.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from testkit.cases.checked_cli import CheckedCli
from testkit.harness import process
from testkit.harness.cli import DeciDBCli
from testkit.harness.config import (
    DECIDE_DEBUG_ENV,
    DIRECT_SOLVE_ENV,
    FORCE_SOLVER_ENV,
    SUITE_LOG_ENV,
    TIME_SCALE_ENV,
    VERIFY_SERIALIZER_ENV,
    DirectSolve,
    RunConfig,
    RunConfigError,
    Solver,
    mode_value,
    scaled,
)
from testkit.harness.ledger import NUMBER_RANGE_WARNING, NumberRangeWarningMismatch, settle_number_range_warning
from testkit.harness.output import DeciDBCliError, read_rows
from testkit.harness.suite_log import SuiteLog
from testkit.judge.errors import assert_error_output
from testkit.plugins import run_config, skip_audit

#: The switches of the matrix and the time scale: unset before every test of this module.
SWITCHES = (FORCE_SOLVER_ENV, DIRECT_SOLVE_ENV, VERIFY_SERIALIZER_ENV, DECIDE_DEBUG_ENV, TIME_SCALE_ENV, SUITE_LOG_ENV)

#: A binary and a database no test runs.
EXE, DB = "/no/such/decidb", "/no/such/decidb.db"

#: What every invocation starts with, and the startup commands of the serializer round trip.
BASE = [EXE, DB, "-readonly"]
SERIALIZER = ["-cmd", ".output /dev/null", "-cmd", "PRAGMA verify_serializer;", "-cmd", ".output stdout"]

#: The number-range warning as a line of stderr.
WARNING = NUMBER_RANGE_WARNING + "\n"


@pytest.fixture(autouse=True)
def no_switches(monkeypatch):
    for name in SWITCHES:
        monkeypatch.delenv(name, raising=False)


def setting(name: str, value: str) -> list[str]:
    """The startup command that applies a setting."""
    return ["-cmd", f"SET {name}='{value}';"]


def completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    """A finished query, as a run returns it."""
    return subprocess.CompletedProcess([EXE], returncode, stdout, stderr)


# ---------------------------------------------------------------------------
# RunConfig and the mode label
# ---------------------------------------------------------------------------

#: Each switch: its field, its variable, each value it accepts with what the field reads, values it rejects, and the
#: message of a rejected value. Unset and empty read as the field's default.
SPELLINGS = [
    pytest.param(
        "forced_solver",
        FORCE_SOLVER_ENV,
        {"gurobi": Solver.GUROBI, "highs": Solver.HIGHS},
        ["HiGHS", "cplex"],
        "DECIDB_FORCE_SOLVER must be gurobi or highs, got {!r}",
        id="forced_solver",
    ),
    pytest.param(
        "direct_solve",
        DIRECT_SOLVE_ENV,
        {"off": DirectSolve.OFF, "auto": DirectSolve.AUTO, "require": DirectSolve.REQUIRE},
        ["OFF", "on"],
        "DECIDB_TEST_DIRECT_SOLVE must be off, auto or require, got {!r}",
        id="direct_solve",
    ),
    pytest.param(
        "verify_serializer",
        VERIFY_SERIALIZER_ENV,
        {"1": True},
        ["0", "true"],
        "DECIDB_VERIFY_SERIALIZER must be 1 or unset, got {!r}",
        id="verify_serializer",
    ),
    pytest.param(
        "time_scale",
        TIME_SCALE_ENV,
        {"8": 8.0, "0.5": 0.5},
        ["x", "0", "-2", "inf", "nan"],
        "DECIDB_TEST_TIME_SCALE must be a positive number, got {!r}",
        id="time_scale",
    ),
]


@pytest.mark.parametrize(("field", "name", "accepted", "rejected", "message"), SPELLINGS)
def test_run_config_reads_each_accepted_value_of_a_switch_and_rejects_any_other(
    field, name, accepted, rejected, message
):
    assert RunConfig.from_env({}) == RunConfig.from_env({name: ""}) == RunConfig()
    assert {raw: RunConfig.from_env({name: raw}) for raw in accepted} == {
        raw: RunConfig(**{field: value}) for raw, value in accepted.items()
    }
    for raw in rejected:
        with pytest.raises(RunConfigError, match=f"^{re.escape(message.format(raw))}$"):
            RunConfig.from_env({name: raw})


def test_the_mode_label_names_the_set_switches_in_one_order():
    # Every combination of the three switches; the debug setting and the time scale are not part of the mode.
    combinations = {
        "none": ({DECIDE_DEBUG_ENV: "chunk=1", TIME_SCALE_ENV: "8"}, "auto"),
        "direct": ({DIRECT_SOLVE_ENV: "off"}, "DECIDB_TEST_DIRECT_SOLVE=off"),
        "serializer": ({VERIFY_SERIALIZER_ENV: "1"}, "DECIDB_VERIFY_SERIALIZER=1"),
        "solver": ({FORCE_SOLVER_ENV: "highs"}, "DECIDB_FORCE_SOLVER=highs"),
        "direct+serializer": (
            {VERIFY_SERIALIZER_ENV: "1", DIRECT_SOLVE_ENV: "require"},
            "DECIDB_TEST_DIRECT_SOLVE=require,DECIDB_VERIFY_SERIALIZER=1",
        ),
        "direct+solver": (
            {FORCE_SOLVER_ENV: "gurobi", DIRECT_SOLVE_ENV: "auto"},
            "DECIDB_TEST_DIRECT_SOLVE=auto,DECIDB_FORCE_SOLVER=gurobi",
        ),
        "serializer+solver": (
            {FORCE_SOLVER_ENV: "highs", VERIFY_SERIALIZER_ENV: "1"},
            "DECIDB_VERIFY_SERIALIZER=1,DECIDB_FORCE_SOLVER=highs",
        ),
        "all": (
            {FORCE_SOLVER_ENV: "highs", VERIFY_SERIALIZER_ENV: "1", DIRECT_SOLVE_ENV: "off"},
            "DECIDB_TEST_DIRECT_SOLVE=off,DECIDB_VERIFY_SERIALIZER=1,DECIDB_FORCE_SOLVER=highs",
        ),
    }
    assert {case: RunConfig.from_env(environ).mode_label() for case, (environ, _) in combinations.items()} == {
        case: label for case, (_, label) in combinations.items()
    }


# ---------------------------------------------------------------------------
# mode_value and scaled
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overlay", "environment", "value"),
    [
        ({DIRECT_SOLVE_ENV: "require"}, "off", "require"),
        ({DIRECT_SOLVE_ENV: ""}, "off", ""),
        (None, "off", "off"),
        ({FORCE_SOLVER_ENV: "highs"}, "off", "off"),
        ({FORCE_SOLVER_ENV: "highs"}, None, ""),
    ],
    ids=["overlay", "overlay-empty", "no-overlay-set", "overlay-without-it-set", "overlay-without-it-unset"],
)
def test_mode_value_is_the_overlays_value_then_the_environments(monkeypatch, overlay, environment, value):
    if environment is not None:
        monkeypatch.setenv(DIRECT_SOLVE_ENV, environment)
    assert mode_value(DIRECT_SOLVE_ENV, overlay) == value


def test_scaled_returns_a_budget_as_written_when_the_scale_is_unset():
    assert type(scaled(4)) is int and scaled(4) == 4


def test_scaled_multiplies_a_budget_by_the_scale_read_at_each_call(monkeypatch):
    monkeypatch.setenv(TIME_SCALE_ENV, "2.5")
    assert scaled(4) == 10.0
    monkeypatch.setenv(TIME_SCALE_ENV, "3")
    assert scaled(4) == 12.0


def test_scaled_rejects_a_scale_that_is_not_a_positive_number_as_it_did(monkeypatch):
    monkeypatch.setenv(TIME_SCALE_ENV, "x")
    with pytest.raises(ValueError, match=r"^DECIDB_TEST_TIME_SCALE must be a positive number, got 'x'$"):
        scaled(4)


# ---------------------------------------------------------------------------
# The wrapper's arguments and mode reads (no process)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("environment", "overlay", "pin", "serializer", "settings"),
    [
        ({}, None, None, False, []),
        ({VERIFY_SERIALIZER_ENV: "1"}, None, None, True, []),
        ({VERIFY_SERIALIZER_ENV: "1"}, None, False, False, []),
        ({DIRECT_SOLVE_ENV: "off"}, None, None, False, setting("decide_direct_solve", "off")),
        (
            {DIRECT_SOLVE_ENV: "off"},
            {DIRECT_SOLVE_ENV: "require"},
            None,
            False,
            setting("decide_direct_solve", "require"),
        ),
        ({DECIDE_DEBUG_ENV: "chunk=1"}, None, None, False, setting("decide_debug", "chunk=1")),
        ({DECIDE_DEBUG_ENV: "chunk=1"}, {DECIDE_DEBUG_ENV: "chunk=2"}, None, False, setting("decide_debug", "chunk=2")),
        (
            {DIRECT_SOLVE_ENV: "off", DECIDE_DEBUG_ENV: "chunk=1"},
            {DIRECT_SOLVE_ENV: "", DECIDE_DEBUG_ENV: ""},
            None,
            False,
            [],
        ),
        (
            {VERIFY_SERIALIZER_ENV: "1", DIRECT_SOLVE_ENV: "auto", DECIDE_DEBUG_ENV: "chunk=1"},
            None,
            None,
            True,
            setting("decide_direct_solve", "auto") + setting("decide_debug", "chunk=1"),
        ),
    ],
    ids=[
        "unset",
        "verify-on",
        "verify-pinned-off",
        "direct-set",
        "direct-overlaid",
        "debug-set",
        "debug-overlaid",
        "overlay-empty",
        "all",
    ],
)
def test_argv_applies_the_switches_the_wrapper_sees(monkeypatch, environment, overlay, pin, serializer, settings):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    cli = DeciDBCli(EXE, DB, env=overlay, verify_serializer=pin)
    assert cli._setting_args() == settings
    assert cli._argv("-c", "SELECT 1") == BASE + (SERIALIZER if serializer else []) + settings + ["-c", "SELECT 1"]


def test_a_switch_set_after_the_wrapper_was_built_reaches_its_next_query(monkeypatch):
    cli = DeciDBCli(EXE, DB)
    monkeypatch.setenv(DIRECT_SOLVE_ENV, "off")
    assert cli._setting_args() == setting("decide_direct_solve", "off")


@pytest.mark.parametrize(
    ("environment", "overlay", "backend", "direct_solve_on"),
    [
        ({}, None, "gurobi", True),
        ({FORCE_SOLVER_ENV: "highs"}, None, "highs", False),
        ({FORCE_SOLVER_ENV: "highs"}, {FORCE_SOLVER_ENV: ""}, "gurobi", True),
        ({DIRECT_SOLVE_ENV: "off"}, None, "gurobi", False),
        ({DIRECT_SOLVE_ENV: "off"}, {DIRECT_SOLVE_ENV: "auto"}, "gurobi", True),
    ],
    ids=["unforced", "forced", "forced-overlay-empty", "direct-off", "direct-off-overlaid"],
)
def test_the_backend_and_direct_solve_follow_the_overlay_then_the_environment(
    monkeypatch, environment, overlay, backend, direct_solve_on
):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    cli = DeciDBCli(EXE, DB, env=overlay)
    assert (cli.backend(), cli.leaves_direct_solve_on()) == (backend, direct_solve_on)


@pytest.mark.parametrize(
    ("forced", "expect", "direct_solve", "expected"),
    [
        ("highs", True, False, True),
        ("highs", {"gurobi": False, "highs": True}, False, True),
        ("highs", {"direct": False, "highs": True}, True, False),
        ("highs", {"direct": False, "highs": True}, False, True),
        (None, {"gurobi": True}, True, True),
        ("highs", {"gurobi": True}, False, False),
        (None, {"direct": True, "gurobi": False}, None, True),
        ("highs", {"direct": True, "highs": False}, None, False),
    ],
    ids=[
        "bool",
        "by-backend",
        "direct-on",
        "direct-off",
        "direct-on-without-the-key",
        "missing-key",
        "default-direct-on",
        "default-forced",
    ],
)
def test_a_number_range_declaration_resolves_for_the_wrapper(monkeypatch, forced, expect, direct_solve, expected):
    if forced is not None:
        monkeypatch.setenv(FORCE_SOLVER_ENV, forced)
    assert DeciDBCli(EXE, DB)._number_range_expected(expect, direct_solve) is expected


@pytest.mark.parametrize(("verify", "runs"), [(False, 1), (True, 2)])
def test_the_wrapper_expects_a_declared_warning_once_per_run_of_the_query(verify, runs):
    cli = DeciDBCli(EXE, DB, verify_serializer=verify)
    assert cli._settle_number_range_warning(WARNING * runs + "rest\n", True) == "rest\n"
    with pytest.raises(NumberRangeWarningMismatch, match=f"expected the number-range warning {runs} time"):
        cli._settle_number_range_warning(WARNING * (3 - runs), True)


def test_a_copy_of_a_checked_wrapper_is_a_checked_wrapper():
    cli = CheckedCli(EXE, DB, env={FORCE_SOLVER_ENV: "highs"}, verify_serializer=False)
    copies = {
        "with_env": cli.with_env({DIRECT_SOLVE_ENV: "off"}),
        "with_verify_serializer": cli.with_verify_serializer(),
        "without_verify_serializer": cli.without_verify_serializer(),
    }
    assert {name: type(copy) for name, copy in copies.items()} == dict.fromkeys(copies, CheckedCli)
    assert copies["with_env"].env == {FORCE_SOLVER_ENV: "highs", DIRECT_SOLVE_ENV: "off"}
    assert [copies[name].verify_serializer for name in copies] == [False, True, False]


# ---------------------------------------------------------------------------
# The ledger and the output
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("runs", "printed"), [(1, 1), (2, 2)])
def test_a_declared_number_range_warning_printed_once_per_run_is_settled_out(runs, printed):
    stderr = WARNING + "Warning: kept\n" + WARNING * (printed - 1)
    assert settle_number_range_warning(stderr, True, runs) == "Warning: kept\n"


@pytest.mark.parametrize(
    ("stderr", "expected", "runs", "message"),
    [
        (WARNING, True, 2, "expected the number-range warning 2 time(s), printed 1\n"),
        (
            WARNING,
            False,
            1,
            "undeclared number-range warning (pass expect_number_range=True if the test expects it):\n",
        ),
    ],
    ids=["declared-too-few", "undeclared"],
)
def test_a_number_range_warning_printed_other_than_once_per_run_is_a_mismatch(stderr, expected, runs, message):
    with pytest.raises(NumberRangeWarningMismatch, match=f"^{re.escape(message)}"):
        settle_number_range_warning(stderr, expected, runs)


@pytest.mark.parametrize(
    ("stdout", "rows", "columns"),
    [
        ("Set parameter LicenseID to value 1\n'a','b'\n1,'x'\n2.5,NULL\n", [(1, "x"), (2.5, None)], ["a", "b"]),
        ("Set parameter LicenseID to value 1\n", [], []),
        ("'a','b','a'\n1,2,3\n", [(3, 2)], ["a", "b"]),
    ],
    ids=["preamble", "no-header", "repeated-column"],
)
def test_read_rows_reads_the_table_after_any_preamble(stdout, rows, columns):
    assert read_rows(stdout) == (rows, columns)


def test_a_suboptimal_answer_raises_with_its_status_and_its_rows(monkeypatch):
    """A SUBOPTIMAL answer prints its rows and its caveat together: the error carries the marker's status and the
    rows, which a test judges."""
    from testkit.harness import cli as cli_module

    stderr = "a caveat\nDECIDB_STATUS: SUBOPTIMAL\n"
    monkeypatch.setattr(cli_module, "run_in_session", lambda *args, **kwargs: completed("'id','x'\n1,2.5\n", stderr))
    with pytest.raises(DeciDBCliError) as raised:
        DeciDBCli(EXE, DB).execute("SELECT 1")
    error = raised.value
    assert (error.message, error.status, error.rows, error.columns) == (
        "a caveat",
        "SUBOPTIMAL",
        [(1, 2.5)],
        ["id", "x"],
    )


# ---------------------------------------------------------------------------
# The skip audit
# ---------------------------------------------------------------------------


def audited_session(**stats):
    """A session whose terminal reporter holds ``stats``, each a list of reports."""
    reporter = SimpleNamespace(stats=stats)
    plugins = SimpleNamespace(get_plugin=lambda name: reporter if name == "terminalreporter" else None)
    return SimpleNamespace(config=SimpleNamespace(pluginmanager=plugins))


def skipped(nodeid: str, reason: str) -> SimpleNamespace:
    return SimpleNamespace(nodeid=nodeid, longrepr=("file.py", 1, f"Skipped: {reason}"))


@pytest.mark.parametrize(
    ("reason", "passes"),
    [("Gurobi not available", True), ("anything else", False)],
    ids=["declared", "undeclared"],
)
def test_skip_audit_lists_each_xfail_beside_the_skips_and_counts_it(capsys, reason, passes):
    """A strict xfail for an open bug is an outcome of the run: counted in the total and listed with its reason, and
    a run with one still fails on an undeclared skip."""
    xfailed = SimpleNamespace(nodeid="suites/t.py::test_bug", wasxfail="BUG-1: the bug")
    session = audited_session(
        passed=[SimpleNamespace()] * 2, skipped=[skipped("suites/t.py::test_skip", reason)], xfailed=[xfailed]
    )
    assert skip_audit.audit(session) is passes
    printed = capsys.readouterr().out
    assert "2 passed + 1 skipped + 1 xfailed = 4 outcomes" in printed
    assert "    xfail: suites/t.py::test_bug — BUG-1: the bug\n" in printed


# ---------------------------------------------------------------------------
# The error check of assert_error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("match", [None, "Binder Error"])
def test_assert_error_output_fails_on_an_empty_stderr(match):
    with pytest.raises(AssertionError, match=r"^Expected error but stderr was empty\.\nstdout: 1 row$"):
        assert_error_output(completed(stdout="1 row", stderr=" \n"), match=match)


@pytest.mark.parametrize("match", [None, r"reads no \w+", r"\(rows\)"], ids=["no-match", "in-stderr", "in-stdout"])
def test_assert_error_output_passes_on_an_error_its_output_matches(match):
    assert_error_output(completed(stdout="(rows)", stderr="Binder Error: 'x' reads no decision\n"), match=match)


def test_assert_error_output_fails_on_an_error_its_output_does_not_match():
    with pytest.raises(AssertionError, match=r"^Error output did not match 'Parser Error'\.\n"):
        assert_error_output(completed(stderr="Binder Error: 'x' reads no decision\n"), match="Parser Error")


# ---------------------------------------------------------------------------
# Query listeners and the suite log
# ---------------------------------------------------------------------------


def test_the_listeners_hear_of_a_query_before_the_leak_guard_fails_it(monkeypatch):
    monkeypatch.setattr(process, "_LISTENERS", [])
    heard = []
    process.add_query_listener(lambda result, sql, env: heard.append((result.stderr, sql, env)))
    with pytest.raises(AssertionError, match="regressed to the internal-error path"):
        process.check(completed(stderr="INTERNAL Error: boom\n"), "SELECT 1", {"A": "b"})
    assert heard == [("INTERNAL Error: boom\n", "SELECT 1", {"A": "b"})]


def test_listeners_hear_in_the_order_added_until_removed(monkeypatch):
    monkeypatch.setattr(process, "_LISTENERS", [])
    heard = []

    def first(result, sql, env):
        heard.append(("first", sql))

    def second(result, sql, env):
        heard.append(("second", sql))

    process.add_query_listener(first)
    process.add_query_listener(second)
    result = completed(stdout="1\n")
    assert process.check(result, "SELECT 1", None) is result
    process.remove_query_listener(first)
    process.check(result, "SELECT 2", None)
    assert heard == [("first", "SELECT 1"), ("second", "SELECT 1"), ("second", "SELECT 2")]


def test_run_scales_the_timeout_it_is_given(monkeypatch):
    monkeypatch.setattr(process, "_LISTENERS", [])
    monkeypatch.setenv(TIME_SCALE_ENV, "0.001")
    with pytest.raises(subprocess.TimeoutExpired) as expired:
        process.run([sys.executable, "-c", "import time; time.sleep(60)"], "SELECT 1", timeout=5)
    assert expired.value.timeout == pytest.approx(0.005)


def test_run_without_a_timeout_waits_for_the_process_whatever_the_scale(monkeypatch):
    monkeypatch.setattr(process, "_LISTENERS", [])
    monkeypatch.setenv(TIME_SCALE_ENV, "2")
    result = process.run([sys.executable, "-c", "print(1)"], "SELECT 1")
    assert (result.returncode, result.stdout) == (0, "1\n")


def test_the_suite_log_writes_a_record_per_query_with_what_the_wrapper_added(monkeypatch, tmp_path):
    # The overlay sets one variable as the run does, one per test, and one of its own: only the last is recorded.
    monkeypatch.setenv("DECIDB_TESTKIT_SAME", "as the run")
    monkeypatch.delenv("DECIDB_TESTKIT_ADDED", raising=False)
    log = SuiteLog(
        tmp_path / "log", mode="DECIDB_FORCE_SOLVER=highs", test_id=lambda: "tests/a.py::t (call)", worker="gw3"
    )
    overlay = {"DECIDB_TESTKIT_SAME": "as the run", "PYTEST_CURRENT_TEST": "tests/b.py::u", "DECIDB_TESTKIT_ADDED": "1"}
    log(completed(stdout="out\n", stderr="Binder Error: x\n", returncode=1), "SELECT 1", overlay)
    log(completed(), "SELECT 2", None)
    lines = (tmp_path / "log" / "gw3.jsonl").read_text().splitlines()
    record = {"mode": "DECIDB_FORCE_SOLVER=highs", "test": "tests/a.py::t (call)"}
    assert [json.loads(line) for line in lines] == [
        {
            **record,
            "env": {"DECIDB_TESTKIT_ADDED": "1"},
            "sql": "SELECT 1",
            "returncode": 1,
            "stdout": "out\n",
            "stderr": "Binder Error: x\n",
        },
        {**record, "env": {}, "sql": "SELECT 2", "returncode": 0, "stdout": "", "stderr": ""},
    ]
    # The keys keep today's order, so a record is written byte for byte as the old writer wrote it.
    assert list(json.loads(lines[0])) == ["mode", "test", "env", "sql", "returncode", "stdout", "stderr"]


# ---------------------------------------------------------------------------
# The plugin that checks the switches
# ---------------------------------------------------------------------------


def test_a_misspelled_switch_stops_the_run_when_pytest_configures(monkeypatch):
    monkeypatch.setenv(FORCE_SOLVER_ENV, "HiGHS")
    with pytest.raises(pytest.UsageError, match=r"^DECIDB_FORCE_SOLVER must be gurobi or highs, got 'HiGHS'$"):
        run_config.pytest_configure(SimpleNamespace(stash=pytest.Stash()))


@pytest.mark.parametrize(("workerinput", "worker"), [({"workerid": "gw5"}, "gw5"), (None, "main")])
def test_the_suite_log_listens_from_configure_to_unconfigure(monkeypatch, tmp_path, workerinput, worker):
    monkeypatch.setattr(process, "_LISTENERS", [])
    monkeypatch.setenv(SUITE_LOG_ENV, str(tmp_path))
    monkeypatch.setenv(FORCE_SOLVER_ENV, "highs")
    config = SimpleNamespace(stash=pytest.Stash(), workerinput=workerinput)
    run_config.pytest_configure(config)
    [log] = process._LISTENERS
    assert (log.directory, log.mode, log.worker) == (Path(tmp_path), "DECIDB_FORCE_SOLVER=highs", worker)
    assert log.test_id() == os.environ["PYTEST_CURRENT_TEST"]
    run_config.pytest_unconfigure(config)
    assert process._LISTENERS == []


@pytest.mark.parametrize("directory", [None, ""], ids=["unset", "empty"])
def test_no_suite_log_listens_when_its_directory_is_unset_or_empty(monkeypatch, directory):
    monkeypatch.setattr(process, "_LISTENERS", [])
    if directory is not None:
        monkeypatch.setenv(SUITE_LOG_ENV, directory)
    config = SimpleNamespace(stash=pytest.Stash())
    run_config.pytest_configure(config)
    assert process._LISTENERS == []
    run_config.pytest_unconfigure(config)
    assert process._LISTENERS == []
