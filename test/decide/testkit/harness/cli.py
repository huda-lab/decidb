"""The wrapper that runs a test's queries on the DeciDB CLI and reads what it printed.

Instead of using the Python ``decidb`` package (which forces single-threaded execution), the wrapper shells out to the
native ``build/release/decidb`` binary, so that DECIDE queries can leverage all available cores. A query runs in this
process's long-lived session for its arguments and environment, or in a process of its own (``process.py``).

Error detection relies on stderr: the DeciDB CLI writes each error there under a header (``Binder Error:``). The shell
exits 0 after an error under ``-c``, so ``execute``, ``dump_model``, ``execute_raw`` and ``execute_script``, which run
through ``process.run`` or a session, report a nonzero exit code when stderr shows a header. ``execute_interactive``,
``execute_interrupted`` and ``execute_counting_cpu`` return the process's own code. Successful results go to stdout in
the shell's quote mode, possibly preceded by solver-license preamble lines (e.g. Gurobi). A mode variable is read at
the call, through the wrapper's overlay (``config.mode_value``).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Self

from testkit.harness import ledger
from testkit.harness.config import (
    DECIDE_DEBUG_ENV,
    DIRECT_SOLVE_ENV,
    FORCE_SOLVER_ENV,
    VERIFY_SERIALIZER_ENV,
    DirectSolve,
    Mode,
    mode_value,
)
from testkit.harness.output import (
    RESULT_MODE,
    STATUS_MARKER_PREFIX,
    DeciDBCliError,
    extract_status,
    last_complete_model_dump,
    read_rows,
)
from testkit.harness.process import run, run_counting_cpu, run_in_session, run_interactive, run_interrupted

#: CLI arguments that enable ``PRAGMA verify_serializer`` without output.
#:
#: With the pragma on, DuckDB serializes each bound plan, deserializes it, and runs
#: the *copy* — so a plan field that never reaches the wire shows up as a wrong
#: answer in whatever test happens to depend on it. That is the only guard here that
#: does not have to be maintained per field: it costs nothing to keep correct,
#: because the existing suite is the assertion.
#:
#: Delivered as startup commands rather than by prefixing the SQL, so no caller has
#: to cope with an extra result set. A temporary output redirect swallows the pragma's
#: own output, which would otherwise land in front of every ``execute_raw`` /
#: ``execute_script`` result. PTY-driven interactive continuation is the deliberate
#: exception; DuckDB's materializing verifier cannot pause to read terminal input.
_VERIFY_SERIALIZER_ARGS: Final = (
    "-cmd",
    ".output /dev/null",
    "-cmd",
    "PRAGMA verify_serializer;",
    "-cmd",
    ".output stdout",
)


class DeciDBCli:
    """Stateless wrapper around the DeciDB CLI executable.

    Parameters
    ----------
    exe_path : str
        Absolute path to the ``decidb`` binary.
    db_path : str
        Absolute path to the TPC-H database file.
    env : dict[str, str] | None
        Extra environment variables overlaid on ``os.environ`` for every
        subprocess invocation. Used by fixtures (e.g. ``decidb_cli_highs``)
        that pin ``DECIDB_FORCE_SOLVER``. Pass ``None`` to inherit the
        parent environment unchanged.
    """

    def __init__(
        self,
        exe_path: str,
        db_path: str,
        env: dict[str, str] | None = None,
        verify_serializer: bool | None = None,
    ) -> None:
        self.exe = exe_path
        self.db = db_path
        self.env = env
        #: ``None`` means "follow the environment"; a bool pins it for this wrapper.
        self.verify_serializer = (
            mode_value(VERIFY_SERIALIZER_ENV, None) == "1" if verify_serializer is None else verify_serializer
        )

    def with_env(self, extra: dict[str, str]) -> Self:
        """A copy of this wrapper with ``extra`` overlaid on its env.

        Lets a test add a one-off variable (e.g. ``DECIDB_DUMP_MODEL``) to a
        session-scoped fixture without mutating the fixture other tests share.
        """
        return type(self)(
            self.exe, self.db, env={**(self.env or {}), **extra}, verify_serializer=self.verify_serializer
        )

    def under(self, mode: Mode) -> Self:
        """A copy of this wrapper whose queries run under ``mode``: ``with_env(mode.to_env())``, so a variable
        ``mode`` does not name stays as this wrapper has it."""
        return self.with_env(mode.to_env())

    def with_verify_serializer(self) -> Self:
        """A copy of this wrapper that round-trips every bound plan through
        serialization, whatever the environment says.

        Used by tests asserting that a plan field survives the round trip, so they
        hold with the suite-wide switch off.
        """
        return type(self)(self.exe, self.db, env=self.env, verify_serializer=True)

    def without_verify_serializer(self) -> Self:
        """A copy of this wrapper that never round-trips plans, whatever the environment says.

        For a script DuckDB's round trip cannot replay: it re-runs a ``CREATE TEMP MACRO``
        against the read-only database and fails there, with or without DECIDE.
        """
        return type(self)(self.exe, self.db, env=self.env, verify_serializer=False)

    def _runs(self) -> int:
        """How many times a query runs: twice under ``verify_serializer`` (the harness runs it again on the plan's
        deserialized copy), else once. Each run prints its warnings."""
        return 2 if self.verify_serializer else 1

    def _number_range_expected(self, expect: bool | dict[str, bool], direct_solve: bool | None = None) -> bool:
        """Whether the test's declaration ``expect`` expects the number-range warning from this wrapper's queries.

        ``expect`` is a bool, or a dict keyed by backend (``{"gurobi": bool, "highs": bool}``) for a
        model whose out-of-range number exists on one backend only (a Big-M exists only where a construct is lowered). A
        backend the dict does not name expects none.

        The dict may also carry a ``"direct"`` key, for a query a direct-solve rule answers when the run leaves direct
        solve on (``direct_solve``, by default ``leaves_direct_solve_on()``): it builds no model and prints nothing,
        while the same query reaches a solver, and warns, when a backend is forced or ``DECIDB_TEST_DIRECT_SOLVE=off``.
        ``"direct"`` is read only on such a run; every other run, and a dict without the key, reads the backend's key.
        """
        if not isinstance(expect, dict):
            return expect
        if direct_solve is None:
            direct_solve = self.leaves_direct_solve_on()
        key = "direct" if direct_solve and "direct" in expect else self.backend()
        return expect.get(key, False)

    def _settle_number_range_warning(
        self, stderr: str, expect_number_range: bool | dict[str, bool], direct_solve: bool | None = None
    ) -> str:
        """``stderr`` without the number-range warning line, after checking the test declared it
        (``ledger.settle_number_range_warning``)."""
        expected = self._number_range_expected(expect_number_range, direct_solve)
        return ledger.settle_number_range_warning(stderr, expected, self._runs())

    def leaves_direct_solve_on(self) -> bool:
        """Does this wrapper's environment let a direct-solve rule answer a query? Not with a forced backend or with
        ``DECIDB_TEST_DIRECT_SOLVE=off`` (a query that sets the mode itself is for its own test to declare)."""
        return not mode_value(FORCE_SOLVER_ENV, self.env) and mode_value(DIRECT_SOLVE_ENV, self.env) != "off"

    def _settled(self, proc: subprocess.CompletedProcess, expect_number_range) -> subprocess.CompletedProcess:
        """``proc`` with the number-range warning settled out of its stderr (see ``_settle_number_range_warning``)."""
        stderr = self._settle_number_range_warning(proc.stderr, expect_number_range)
        return subprocess.CompletedProcess(proc.args, proc.returncode, proc.stdout, stderr)

    def backend(self) -> str:
        """The backend this wrapper's queries run on: the one ``DECIDB_FORCE_SOLVER`` forces, else Gurobi, which an
        unforced run takes and the suite's installation has."""
        return mode_value(FORCE_SOLVER_ENV, self.env) or "gurobi"

    def _argv(self, *args: str) -> list[str]:
        """The CLI invocation, with the round-trip self-check attached when asked for."""
        argv = [self.exe, self.db, "-readonly"]
        if self.verify_serializer:
            argv += _VERIFY_SERIALIZER_ARGS
        return argv + self._setting_args() + list(args)

    def _setting_args(self) -> list[str]:
        """The startup commands that apply the suite-wide settings: ``decide_direct_solve`` and ``decide_debug``."""
        args = []
        for name, setting in ((DIRECT_SOLVE_ENV, "decide_direct_solve"), (DECIDE_DEBUG_ENV, "decide_debug")):
            value = mode_value(name, self.env)
            if value:
                args += ["-cmd", f"SET {setting}='{value}';"]
        return args

    def _subprocess_env(self, *, status_markers: bool = False) -> dict[str, str] | None:
        # `status_markers` asks DeciDB for machine-readable terminal lines. Only
        # ``execute`` sets it: that method classifies stderr itself and strips the
        # markers first, whereas ``execute_raw`` / ``execute_script`` /
        # ``execute_interactive`` hand raw stderr to callers who do their own
        # classification and would read a marker line as an error.
        overlay = dict(self.env or {})
        if status_markers:
            overlay.setdefault("DECIDB_STATUS_MARKERS", "1")
        if not overlay:
            return None
        return {**os.environ, **overlay}

    def warnings(self, stderr: str) -> tuple[list[str], str]:
        """The DECIDE warnings ``stderr`` holds, each once and without its prefix, and the rest of ``stderr``. Under
        ``verify_serializer`` the harness runs a query twice, and each run prints its warnings."""
        return ledger.split_warnings(stderr, self._runs())

    def settle_warnings(self, stderr: str, expected: Sequence[str] | int = ()) -> str:
        """``stderr`` without its DECIDE warnings, after checking each is one the test declared -- a text it holds --
        and each declared one is printed once; ``expected`` may instead be how many, for a test whose oracle counts
        them. The warning is part of the output, as the number-range one is."""
        return ledger.settle_warnings(stderr, expected, self._runs())

    def execute(
        self,
        sql: str,
        *,
        timeout: float = 120,
        expect_number_range: bool | dict[str, bool] = False,
        expect_warnings: Sequence[str] | int = (),
    ) -> tuple[list[tuple], list[str]]:
        """Run a SQL query and return ``(rows, column_names)``.

        Rows are returned as tuples with native Python types (int, float, str, bool) parsed from the CLI's
        quote-mode output. A NULL is ``None``; a NaN is ``float('nan')``.

        Raises
        ------
        DeciDBCliError
            If the CLI writes anything to stderr (error messages), including the number-range warning
            when the test did not declare it with ``expect_number_range``; a declared one must be printed.
        DecideWarningMismatch
            If a DECIDE warning is printed the test did not declare in ``expect_warnings`` (a text each holds), or a
            declared one is not printed.
        """
        env = self._subprocess_env(status_markers=True)
        proc = run_in_session(self._argv(), sql, env, mode=RESULT_MODE, timeout=timeout) or run(
            self._argv("-cmd", f".mode {RESULT_MODE}", "-c", sql), sql, timeout=timeout, env=env
        )

        stderr = self.settle_warnings(
            self._settle_number_range_warning(proc.stderr, expect_number_range), expect_warnings
        ).strip()
        # Filter known solver warnings (not errors), and lift out any DECIDB_STATUS
        # marker so the terminal is available structurally instead of by grepping the
        # user-facing message.
        if stderr:
            status = extract_status(stderr)
            error_lines = [
                line
                for line in stderr.splitlines()
                if not line.startswith("Warning:") and not line.startswith(STATUS_MARKER_PREFIX)
            ]
            if error_lines:
                rows, columns = read_rows(proc.stdout)
                raise DeciDBCliError("\n".join(error_lines), status=status, rows=rows, columns=columns)

        return read_rows(proc.stdout)

    def dump_model(
        self,
        sql: str,
        path: str | os.PathLike[str],
        *,
        timeout: float = 120,
        expect_number_range: bool | dict[str, bool] = False,
        expect_warnings: Sequence[str] | int = (),
    ) -> str:
        """Run a query with ``DECIDB_DUMP_MODEL`` on and return the dumped model text.

        The solver-neutral dump is the only place where presolve decisions —
        column bounds, row coefficients — are observable from a test. Two queries
        can share an optimum and still build different models, so anything about
        model *shape* has to be asserted here rather than through result rows.
        Only the solver path builds a model, so the dump runs with direct solve off.
        It also runs on one thread: a window over a per-group bound hands its rows on in
        an order that varies with the thread schedule, and the dump follows the order of
        the rows the DECIDE operator reads. Row order means nothing to the model, so one
        thread makes two dumps of the same model compare equal (``golden/capture.sh``
        does the same).
        """
        sql = f"SET threads=1; {sql}"
        cli = self.under(Mode(direct=DirectSolve.OFF))
        env = {**os.environ, **cli.env, "DECIDB_DUMP_MODEL": str(path)}
        proc = run(cli._argv("-c", sql), sql, timeout=timeout, env=env)
        errors = [
            line
            for line in self.settle_warnings(
                self._settle_number_range_warning(proc.stderr, expect_number_range, direct_solve=False),
                expect_warnings,
            ).splitlines()
            if line and not line.startswith("Warning:")
        ]
        if errors:
            raise DeciDBCliError("\n".join(errors))
        if not Path(path).exists():
            raise AssertionError(f"query emitted no model:\n{sql}")
        return last_complete_model_dump(Path(path).read_text())

    def execute_raw(
        self,
        sql: str,
        *,
        timeout: float = 120,
        expect_number_range: bool | dict[str, bool] = False,
    ) -> subprocess.CompletedProcess:
        """Run a SQL query and return the raw ``CompletedProcess``. The number-range warning is
        settled out of ``stderr`` first (see ``execute``), so a caller reads the rest of it as it was printed."""
        env = self._subprocess_env()
        proc = run_in_session(self._argv(), sql, env, mode="duckbox", timeout=timeout) or run(
            self._argv("-c", sql), sql, timeout=timeout, env=env
        )
        return self._settled(proc, expect_number_range)

    def execute_script(
        self, sql: str, *, timeout: float = 120, expect_number_range: bool | dict[str, bool] = False
    ) -> subprocess.CompletedProcess:
        """Run a multi-statement script via stdin on a single connection.

        Unlike ``-c`` (which halts the remaining statements once one errors),
        stdin mode continues after an error. Diagnostics no longer require that
        recovery path — ``DIAGNOSE <query>`` returns its relation in one statement —
        but multi-statement setup, tuning pragmas, and lifecycle tests still need one
        connection.
        """
        proc = run(self._argv(), sql, input=sql, timeout=timeout, env=self._subprocess_env())
        return self._settled(proc, expect_number_range)

    def execute_interactive(self, sql: str, responses: str, *, timeout: float = 60) -> subprocess.CompletedProcess:
        """Run *sql* with a pseudo-terminal as stdin, feeding *responses*.

        Slow-solve continuation only prompts when stdin is a terminal (``isatty``);
        pytest's captured pipe stdin is not one. Driving the
        child through a PTY makes ``isatty`` true so the interactive continuation
        prompt engages. The SQL is delivered via ``-c`` (so the PTY is free to carry
        only the prompt answers), and *responses* — e.g. ``"s\\n"`` (stop), ``"\\n\\ns\\n"``
        (two continues then stop), or ``"\\x04"`` (EOF) — is written to the PTY master.

        Input is line-buffered by the terminal, so responses can be queued up front:
        each ``getline`` in the operator consumes one line as it reaches each prompt,
        independent of solver timing. Returns a ``CompletedProcess`` (stdout, stderr).
        """
        # DuckDB's verification wrapper materializes a query result and is not
        # compatible with a physical operator pausing that execution to read from
        # the controlling terminal. Other non-interactive tests exercise the same
        # plan fields under the suite-wide serializer guard.
        argv = [self.exe, self.db, "-readonly"]
        env = self._subprocess_env()
        return run_interactive(argv, sql, responses, env, timeout=timeout)

    def execute_interrupted(
        self, sql: str, *, after: float, timeout: float = 30
    ) -> tuple[subprocess.CompletedProcess, float]:
        """Run *sql*, send SIGINT *after* seconds, and return ``(result, latency)``, where
        latency is the wall time from the signal to the process exit.

        Like ``execute_interactive``, it skips the serializer self-check: that wrapper
        re-runs the query, so the interrupt would not land on the first solve.
        """
        env = self._subprocess_env()
        return run_interrupted([self.exe, self.db, "-readonly"], sql, env, after=after, timeout=timeout)

    def execute_counting_cpu(self, sql: str, *, timeout: float = 120) -> tuple[subprocess.CompletedProcess, float]:
        """Run *sql* in a process of its own and return ``(result, cpu)``, where cpu is the CPU seconds the process
        spent on all its threads, user and system. Unlike wall time it does not grow when other work shares the
        machine, so a test that bounds how much work a query does reads it.

        Like ``execute_interrupted``, it skips the serializer self-check, which runs the query a second time.
        """
        argv = [self.exe, self.db, "-readonly"]
        argv += self._setting_args()
        env = self._subprocess_env()
        return run_counting_cpu(argv, sql, env, timeout=timeout)
