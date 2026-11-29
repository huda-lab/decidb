"""The tier marks a rule gives each test at collection: ``workloads`` and ``ci``. A list of ids would go stale; the rule
reads what a test is made of: its fixtures, its parameters, its folder and the names its code holds.

- ``workloads``: the test reads the generated TPC-H copy (``_oracle_db_path``, which vanilla DuckDB builds with
  ``CALL dbgen`` on first use) or lives under ``suites/workloads/``.
- ``ci``: the test runs as the CI workflow runs it, with DeciDB on HiGHS, gurobipy's own size-limited licence, no
  network and no real clock. Every test that is not a workload is in ``ci`` unless one of these holds:

  - it carries ``timing``: it waits on a real clock, which a shared runner does not keep;
  - it carries ``large_scale``: its oracle model, built from thousands of rows and solved live, is past the limits of
    gurobipy's size-limited licence;
  - it pins Gurobi: it takes ``decidb_cli_gurobi`` as a fixture, a parameter of it names Gurobi (``gurobi`` or that
    fixture's name, alone or inside a list or tuple), or its code names that fixture, as a test that fetches it by name
    does;
  - it takes ``unforced_solver``, which unsets the forced backend, so DeciDB picks its own, Gurobi wherever it is
    licensed;
  - its code names ``DECIDB_FORCE_SOLVER``: it sets or unsets DeciDB's backend itself, so the run's mode does not choose
    it.

A test's code is that of its function with every ``functools.wraps`` wrapper taken off (``inspect.unwrap``), so a
wrapped test is read as the test it wraps. The names are the strings among the code's constants, those inside a tuple
constant (where Python keeps a call's keyword names, and a dict's keys) and those of every function nested in it.

``pytest.ini`` loads this plugin with ``-p``. Its ``pytest_collection_modifyitems`` runs first among the implementations
of that hook (``tryfirst``), so ``-m`` and ``-k`` select by the marks it adds. It adds marks only: no test is left out
of a run that does not ask for a tier.
"""

from __future__ import annotations

import inspect
import types
from typing import Any, Final, Iterator

import pytest

from testkit.harness import config

#: The fixture that forces DeciDB onto Gurobi (``test/decide/conftest.py``), and the names a parameter pins Gurobi by.
GUROBI_CLI: Final = "decidb_cli_gurobi"
GUROBI_NAMES: Final = frozenset({GUROBI_CLI, "gurobi"})

#: The fixture that unsets the forced backend for a test (``test/decide/conftest.py``).
UNFORCED: Final = "unforced_solver"

#: The variable that forces DeciDB's backend; a test whose code names it chooses its backend itself.
FORCE_VAR: Final = config.FORCE_SOLVER_ENV

#: The marks a test carries that keep it out of ci: a real clock, and a live oracle model past the size-limited licence.
OUT_OF_CI_MARKS: Final = ("timing", "large_scale")

#: The fixture that builds the TPC-H copy the oracle reads, and the folder of the workloads.
TPCH_COPY: Final = "_oracle_db_path"
WORKLOADS_DIR: Final = "suites/workloads/"


def _strings(value: Any) -> Iterator[str]:
    """``value`` when it is a string, the strings inside it when it is a list or a tuple, and nothing otherwise: a dict
    parameter is data keyed by backend."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for element in value:
            yield from _strings(element)


def _names(code: types.CodeType | None, name: str) -> bool:
    """Whether ``code``, or a function nested in it, holds ``name`` among its constants; False without code."""
    if code is None:
        return False
    return any(name in _strings(constant) for constant in code.co_consts) or any(
        _names(constant, name) for constant in code.co_consts if isinstance(constant, types.CodeType)
    )


def _code(item: Any) -> types.CodeType | None:
    """The code of the test's function, its wrappers taken off; None for an item with no function."""
    function = getattr(item, "function", None)
    return None if function is None else inspect.unwrap(function).__code__


def pins_gurobi(item: Any) -> bool:
    """Whether the test runs DeciDB on Gurobi whatever the run's mode: by its fixtures, its parameters or its code."""
    if GUROBI_CLI in item.fixturenames:
        return True
    callspec = getattr(item, "callspec", None)
    parameters = () if callspec is None else callspec.params.values()
    if any(value in GUROBI_NAMES for parameter in parameters for value in _strings(parameter)):
        return True
    return _names(_code(item), GUROBI_CLI)


def is_workload(item: Any) -> bool:
    """Whether the test reads the generated TPC-H copy or lives under ``suites/workloads/``."""
    return TPCH_COPY in item.fixturenames or item.nodeid.startswith(WORKLOADS_DIR)


def tier_marks(item: Any) -> tuple[str, ...]:
    """The tier marks the rule gives the test: ``workloads``, ``ci`` or none."""
    if is_workload(item):
        return ("workloads",)
    if any(item.get_closest_marker(mark) is not None for mark in OUT_OF_CI_MARKS):
        return ()
    if pins_gurobi(item) or UNFORCED in item.fixturenames:
        return ()
    if _names(_code(item), FORCE_VAR):
        return ()
    return ("ci",)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark each test with its tiers, before ``-m`` and ``-k`` select."""
    for item in items:
        for mark in tier_marks(item):
            item.add_marker(mark)
