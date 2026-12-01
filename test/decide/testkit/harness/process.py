"""Start DeciDB: one-shot runs, the pool of long-lived sessions, and the pty, SIGINT and rusage runs.

Every query any of them runs comes through ``check``, which tells the query listeners about it (the strict-test check
is one, ``testkit/judge/strict.py``) and then holds its output to the leak guard. ``close_sessions`` runs at exit.
"""

from __future__ import annotations

import atexit
import os
import re
import resource
import selectors
import signal
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from testkit.harness.config import PER_TEST_ENV, REUSE_ENV, scaled
from testkit.harness.output import ERROR_HEADER, assert_no_internal_leak

#: SQL that changes or reads the connection's state, so a later query in the same process
#: could see it: a setting, a variable, a catalog object, a transaction, the last query's
#: diagnosis. Such a query gets a process of its own. A false match only costs a process.
_SESSION_STATE = re.compile(
    r"\b(SET|RESET|PRAGMA|CREATE|ATTACH|DETACH|USE|LOAD|INSTALL|BEGIN|COMMIT|ROLLBACK|ABORT|CALL|EXPORT|IMPORT|COPY|"
    r"DROP|INSERT|UPDATE|DELETE|ALTER|CHECKPOINT|VACUUM|PREPARE|EXECUTE|DEALLOCATE|setvariable|decide_diagnostics)\b",
    re.IGNORECASE,
)

#: A leading ``SET decide_direct_solve='mode';``, how the direct-solve suites pick a path. It is the
#: one setting a session admits: every query of that session sets the same mode (the mode is in the
#: session's key), so none sees another's.
_DIRECT_MODE_PREFIX = re.compile(r"\A\s*SET\s+decide_direct_solve\s*=\s*'(\w+)'\s*;", re.IGNORECASE)

#: What DuckDB's shell prints for every statement after a fatal error (an INTERNAL error among them), from
#: ``ErrorManager``'s ``INVALIDATED_DATABASE`` text in ``src/main/error_manager.cpp``. The statement that follows the
#: query, which would end stderr with the marker, prints this instead, so the marker never comes.
_INVALIDATED_DATABASE = b"database has been invalidated because of a previous fatal error"


class QueryListener(Protocol):
    """Hears of every finished query: its result, its SQL and the environment it ran with."""

    def __call__(self, result: subprocess.CompletedProcess[str], sql: str, env: Mapping[str, str] | None) -> None: ...


#: The listeners ``check`` tells of each query, in the order they were added.
_LISTENERS: list[QueryListener] = []


def add_query_listener(listener: QueryListener) -> None:
    """Tell ``listener`` of every query this process runs from now on."""
    _LISTENERS.append(listener)


def remove_query_listener(listener: QueryListener) -> None:
    """Stop telling ``listener`` of the queries this process runs."""
    _LISTENERS.remove(listener)


def check(
    result: subprocess.CompletedProcess[str], sql: str, env: Mapping[str, str] | None
) -> subprocess.CompletedProcess[str]:
    """Fail the calling test if the query showed the user an internal error or an internal
    tag: no query, accepted or refused, may do either. Every query this module runs
    comes through here, so this is where the listeners hear of it, before a failure can end the test."""
    for listener in _LISTENERS:
        listener(result, sql, env)
    assert_no_internal_leak(result, f"the query {sql[:300]!r}", sql)
    return result


def run(
    argv: list[str],
    sql: str,
    *,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    input: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the CLI on ``sql`` in a process of its own (see ``check``). Its return code follows the session's rule
    (``ERROR_HEADER``): the shell exits 0 after an error under ``-c`` unless ``-bail`` is given. ``timeout`` is
    scaled (``scaled``) when it is given."""
    if timeout is not None:
        timeout = scaled(timeout)
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env, input=input)
    if ERROR_HEADER.search(proc.stderr):
        proc = subprocess.CompletedProcess(proc.args, proc.returncode or 1, proc.stdout, proc.stderr)
    return check(proc, sql, env)


class _Session:
    """One long-lived CLI process that runs queries one after another (a connection pool of size one).

    Starting the CLI costs ~20 ms, more than most queries in this suite; a test runs two or three
    queries, so starting one process per query was most of the suite's time. Each query is written
    to a file and run with ``.read``, which ends at the file's end, so an unterminated quote in a
    parser-error test cannot swallow what follows. After it, ``.print`` ends stdout and a query
    that raises ends stderr; the wrapper reads both pipes until it sees both markers.
    """

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        self.proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
        )
        fd, self.query_file = tempfile.mkstemp(suffix=".sql", prefix="decidb_session_")
        os.close(fd)
        self.count = 0

    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        if self.alive():
            self.proc.kill()
            self.proc.wait()
        Path(self.query_file).unlink(missing_ok=True)

    def run(self, sql: str, *, mode: str, timeout: float) -> subprocess.CompletedProcess:
        self.count += 1
        marker = f"__DECIDB_SESSION_END_{self.count}__"
        Path(self.query_file).write_text(sql)
        commands = f".mode {mode}\n.read {self.query_file}\n.print {marker}\nSELECT error('{marker}');\n"
        out, err = bytearray(), bytearray()
        end_out, end_err = marker.encode() + b"\n", f"Invalid Input Error: {marker}\n".encode()
        deadline = time.monotonic() + timeout
        try:
            self.proc.stdin.write(commands.encode())
            self.proc.stdin.flush()
            with selectors.DefaultSelector() as pipes:
                pipes.register(self.proc.stdout, selectors.EVENT_READ, out)
                pipes.register(self.proc.stderr, selectors.EVENT_READ, err)
                while not (out.endswith(end_out) and err.endswith(end_err)) and pipes.get_map():
                    left = deadline - time.monotonic()
                    if left <= 0:
                        self.close()
                        raise subprocess.TimeoutExpired(self.proc.args, timeout)
                    for ready, _ in pipes.select(left):
                        chunk = os.read(ready.fd, 1 << 16)
                        if not chunk:
                            pipes.unregister(ready.fileobj)  # the process died: report what it wrote
                        ready.data.extend(chunk)
                    if _INVALIDATED_DATABASE in err:
                        self.close()
                        raise RuntimeError(
                            f"the CLI invalidated its database; stderr:\n{bytes(err).decode(errors='replace')}"
                        )
        except BrokenPipeError:
            pass
        stdout = bytes(out).decode(errors="replace")
        stderr = bytes(err).decode(errors="replace")
        if self.alive():
            stdout, stderr = stdout[: -len(end_out)], stderr[: -len(end_err)]
            returncode = 1 if ERROR_HEADER.search(stderr) else 0
        else:
            returncode = self.proc.returncode
        return subprocess.CompletedProcess(self.proc.args, returncode, stdout, stderr)


#: This process's sessions (one per pytest-xdist worker), keyed by the CLI arguments and the
#: environment they start with, since DeciDB reads its environment variables when it starts.
#: Least recently used first; past ``_MAX_SESSIONS`` the oldest is closed.
_SESSIONS: dict[tuple, _Session] = {}
_MAX_SESSIONS = 6


def close_sessions() -> None:
    """Close every session of this process."""
    for session in _SESSIONS.values():
        session.close()
    _SESSIONS.clear()


atexit.register(close_sessions)


def run_in_session(
    argv: list[str],
    sql: str,
    env: dict[str, str] | None,
    *,
    mode: str,
    timeout: float,
) -> subprocess.CompletedProcess | None:
    """Run ``sql`` in this worker's long-lived process for ``argv`` and ``env``, or return None
    when it must run in a process of its own: it touches session state other than a leading
    direct-solve mode, it is a dot command, or reuse is switched off."""
    prefix = _DIRECT_MODE_PREFIX.match(sql)
    rest = sql[prefix.end() :] if prefix else sql
    if os.environ.get(REUSE_ENV) == "0" or _SESSION_STATE.search(rest) or rest.lstrip().startswith("."):
        return None
    env = {name: value for name, value in (env if env is not None else os.environ).items() if name not in PER_TEST_ENV}
    key = (tuple(argv), frozenset(env.items()), prefix and prefix.group(1).lower())
    session = _SESSIONS.pop(key, None)
    if session is None or not session.alive():
        if session is not None:
            session.close()
        session = _Session(argv, env)
    _SESSIONS[key] = session
    while len(_SESSIONS) > _MAX_SESSIONS:
        _SESSIONS.pop(next(iter(_SESSIONS))).close()
    result = session.run(sql, mode=mode, timeout=scaled(timeout))
    if not session.alive():
        session.close()
        del _SESSIONS[key]
    return check(result, sql, env)


def run_interactive(
    argv: list[str], sql: str, responses: str, env: dict[str, str] | None, *, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run ``argv`` on ``sql`` (``-c``) with a pseudo-terminal as stdin, write ``responses`` to it, and return the
    result (see ``check``).

    The child comes up for 0.2 s before the responses are queued. Input is line-buffered by the terminal, so each
    ``getline`` of the child reads one line as it reaches each prompt, independent of its timing.
    """
    import pty

    master_fd, slave_fd = pty.openpty()
    try:
        proc = subprocess.Popen(
            argv + ["-c", sql],
            stdin=slave_fd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        os.close(slave_fd)  # parent keeps only the master end
        slave_fd = -1
        time.sleep(0.2)  # let the child come up before queueing the answers
        os.write(master_fd, responses.encode())
        stdout, stderr = proc.communicate(timeout=scaled(timeout))
    finally:
        os.close(master_fd)
        if slave_fd >= 0:
            os.close(slave_fd)
    return check(subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr), sql, env)


def run_interrupted(
    argv: list[str], sql: str, env: dict[str, str] | None, *, after: float, timeout: float
) -> tuple[subprocess.CompletedProcess[str], float]:
    """Run ``argv`` on ``sql`` (``-c``), send SIGINT ``after`` seconds, and return ``(result, latency)``, where
    latency is the wall time from the signal to the process exit."""
    proc = subprocess.Popen(
        argv + ["-c", sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    time.sleep(after)
    signalled = time.time()
    proc.send_signal(signal.SIGINT)
    try:
        stdout, stderr = proc.communicate(timeout=scaled(timeout))
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
    latency = time.time() - signalled
    return check(subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr), sql, env), latency


def run_counting_cpu(
    argv: list[str], sql: str, env: dict[str, str] | None, *, timeout: float
) -> tuple[subprocess.CompletedProcess[str], float]:
    """Run ``argv`` on ``sql`` (``-c``) in a process of its own and return ``(result, cpu)``, where cpu is the CPU
    seconds the process spent on all its threads, user and system, read from this process's children's usage before
    and after it."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    proc = subprocess.Popen(
        argv + ["-c", sql],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        stdout, stderr = proc.communicate(timeout=scaled(timeout))
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    return check(subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr), sql, env), cpu
