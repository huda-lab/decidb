"""Shared fixtures for DECIDE tests.

Provides a CLI wrapper for the native decidb executable and a vanilla duckdb
connection for oracle data fetching (via dbgen-generated TPC-H data). The
cached oracle solver, ``oracle_solver``, is a fixture of the plugin
``testkit/plugins/oracle_session.py``, which holds the cache's state.

Architecture
------------
- **DeciDB (DECIDE queries)**: native ``build/release/decidb`` executable
  invoked via subprocess (``DeciDBCli``).  Reads ``decidb.db``.
- **Oracle (data fetching)**: vanilla ``duckdb`` Python package reading a
  separately generated TPC-H database (``_tpch_oracle.duckdb``).  The oracle
  database is created once per session via ``CALL dbgen(sf=0.01)`` and cached
  on disk.  This keeps the oracle completely independent of DeciDB.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import duckdb
import pytest

from testkit.oracle.recorder import get_solver
from testkit.cases.checked_cli import CheckedCli
from testkit.harness.config import FORCE_SOLVER_ENV
from testkit.judge.strict import strictly

_TPCH_SF = 0.01

# ---------------------------------------------------------------------------
# Locate decidb.db and the decidb executable
# ---------------------------------------------------------------------------

_DECIDB_DB_CANDIDATES = [
    Path(__file__).resolve().parent.parent.parent / "decidb.db",
    Path(__file__).resolve().parent.parent.parent / "build" / "decidb.db",
]

_DECIDB_EXE_CANDIDATES = [
    Path(__file__).resolve().parent.parent.parent / "build" / "release" / "decidb",
]

_ORACLE_DB_PATH = Path(__file__).resolve().parent / "_tpch_oracle.duckdb"


def _find_decidb_db() -> Path | None:
    env = os.environ.get("DECIDB_DB_PATH")
    if env:
        p = Path(env)
        return p if p.exists() else None
    for p in _DECIDB_DB_CANDIDATES:
        if p.exists():
            return p
    return None


def _find_decidb_exe() -> Path | None:
    env = os.environ.get("DECIDB_EXE_PATH")
    if env:
        p = Path(env)
        return p if p.exists() else None
    for p in _DECIDB_EXE_CANDIDATES:
        if p.exists():
            return p
    return None


def _ensure_oracle_db() -> Path:
    """Generate the vanilla TPC-H database if it doesn't already exist.

    Every pytest-xdist worker calls this, so the database is built aside and renamed into place: a worker sees no
    file or a finished one, never one another worker still holds open for writing.
    """
    if _ORACLE_DB_PATH.exists():
        return _ORACLE_DB_PATH
    with tempfile.TemporaryDirectory(dir=_ORACLE_DB_PATH.parent, prefix=".tpch_oracle_") as build_dir:
        build_path = Path(build_dir) / _ORACLE_DB_PATH.name
        conn = duckdb.connect(str(build_path))
        try:
            conn.execute("INSTALL tpch; LOAD tpch;")
            conn.execute(f"CALL dbgen(sf={_TPCH_SF})")
        finally:
            conn.close()
        os.replace(build_path, _ORACLE_DB_PATH)
    return _ORACLE_DB_PATH


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def decidb_db_path():
    """Path to the TPC-H database file.  Skips the session if not found."""
    path = _find_decidb_db()
    if path is None:
        pytest.skip("decidb.db not found — set DECIDB_DB_PATH or build first")
    return str(path)


@pytest.fixture(scope="session")
def decidb_exe_path():
    """Path to the native decidb executable."""
    path = _find_decidb_exe()
    if path is None:
        pytest.skip("decidb executable not found — build first or set DECIDB_EXE_PATH")
    return str(path)


@pytest.fixture(scope="session")
def decidb_cli(decidb_exe_path, decidb_db_path):
    """Session-wide CLI wrapper for the native decidb executable.

    Queries are executed via subprocess, allowing multi-core execution.
    """
    return CheckedCli(decidb_exe_path, decidb_db_path)


@pytest.fixture(scope="session")
def decidb_cli_highs(decidb_exe_path, decidb_db_path):
    """CLI wrapper that forces DeciDB to use the HiGHS backend.

    Backed by the ``DECIDB_FORCE_SOLVER=highs`` env var read in
    ``src/decidb/utility/ilp_solver.cpp``. Use in tests that must verify
    HiGHS-specific error paths (e.g. non-convex QP rejection) on hosts
    where Gurobi is also linked.
    """
    return CheckedCli(
        decidb_exe_path,
        decidb_db_path,
        env={"DECIDB_FORCE_SOLVER": "highs"},
    )


@pytest.fixture(scope="session")
def decidb_cli_gurobi(decidb_exe_path, decidb_db_path, _raw_oracle_solver):
    """CLI wrapper that forces DeciDB to use the Gurobi backend.

    Skips the test if Gurobi is not available on this host. Availability
    is probed indirectly via ``_raw_oracle_solver``: the oracle factory
    requires gurobipy, which in turn requires a working Gurobi install,
    the same dependency DeciDB's Gurobi backend has.
    """
    if _raw_oracle_solver is None:
        pytest.skip("Gurobi not available — decidb_cli_gurobi requires it")
    return CheckedCli(
        decidb_exe_path,
        decidb_db_path,
        env={"DECIDB_FORCE_SOLVER": "gurobi"},
    )


@pytest.fixture
def mode_cli(request):
    """The CLI fixture the test's parametrization names, taken indirectly: ``decidb_cli``, ``decidb_cli_highs`` or
    ``decidb_cli_gurobi``, as in ``@pytest.mark.parametrize("mode_cli", ["decidb_cli_highs", "decidb_cli_gurobi"],
    indirect=["mode_cli"])``. The test gets that fixture's wrapper, with its skip, and its id is the fixture's name.
    """
    return request.getfixturevalue(request.param)


@pytest.fixture
def unforced_solver(monkeypatch):
    """Lets DeciDB pick its own backend, whatever the run forces: ``DECIDB_FORCE_SOLVER`` is removed from the
    environment until the test ends. A module whose tests need DeciDB's own choice declares it with
    ``pytestmark = pytest.mark.usefixtures("unforced_solver")``: the direct-solve suites do, since a forced backend
    leaves no direct path, which ``require`` refuses.
    """
    monkeypatch.delenv(FORCE_SOLVER_ENV, raising=False)


@pytest.fixture(autouse=True)
def _judged_strictly():
    """Every test runs inside ``strictly()`` (``testkit/judge/strict.py``), so ``judge_against_oracle`` judges each
    answer against the whole model its oracle solved: bounds, whole values, every constraint and the optimum."""
    with strictly():
        yield


@pytest.fixture(scope="session")
def _oracle_db_path():
    """Generate (once) and return the path to the vanilla TPC-H database."""
    return str(_ensure_oracle_db())


@pytest.fixture(scope="function")
def duckdb_conn(_oracle_db_path):
    """Per-test read-only connection to the vanilla TPC-H database."""
    conn = duckdb.connect(_oracle_db_path, read_only=True)
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def _raw_oracle_solver():
    """Underlying ILP solver, or None if unavailable."""
    try:
        return get_solver()
    except ImportError:
        return None
