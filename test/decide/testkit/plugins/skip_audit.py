"""The skip audit: every skip must be declared up front, and a run that shows any other fails. It lists each xfail
beside the skips, with its reason: an open bug a strict xfail reproduces stays in view in every run's tally.

A skip that nobody declared makes the suite tally useless as a before/after signal, which is what every structural
refactor verifies against: a run that reports one fewer pass and one more skip looks the same at a glance as a run that
lost a test. Each pattern in ``DECLARED_SKIPS`` is a skip we accept, with the reason it is allowed to vary between runs.
Anything else fails the run.

Note what is *not* here: a skip taken because DeciDB refused a query. That is a property of the run, not of the host,
and it hides expressivity regressions — see suites/language/objectives/test_two_level_form.py, which pins its backend
instead.

``pytest.ini`` loads this plugin with ``-p``. Its ``pytest_sessionfinish`` runs first among the implementations of that
hook (``tryfirst``), so a later one reads the audit's verdict in ``session.exitstatus``.
"""

from __future__ import annotations

import re
from typing import Final

import pytest

from testkit.plugins.workers import worker_id

#: Each skip a run may show: a pattern searched for in the skip's reason, and why the skip may vary between runs.
DECLARED_SKIPS: Final[tuple[tuple[str, str], ...]] = (
    (r"Gurobi not available", "host has no usable Gurobi/gurobipy"),
    (r"decidb\.db not found", "TPC-H database not built"),
    (r"decidb executable not found", "binary not built"),
    (r"No ILP solver available and no oracle cache", "host has no solver and no cached oracle"),
)


def skip_reason(report: pytest.TestReport | pytest.CollectReport) -> str:
    """The reason text of a skipped report, without pytest's own prefix."""
    longrepr = getattr(report, "longrepr", None)
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        text = str(longrepr[2])
    else:
        text = str(longrepr)
    return text[len("Skipped: ") :] if text.startswith("Skipped: ") else text


def audit(session: pytest.Session) -> bool:
    """Print the skip audit; return False if any skip was undeclared.

    Runs controller-side, so xdist workers' reports are already merged in.
    """
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return True

    passed = len(reporter.stats.get("passed", []))
    skipped = reporter.stats.get("skipped", [])
    xfailed = reporter.stats.get("xfailed", [])
    declared, undeclared = [], []
    for report in skipped:
        reason = skip_reason(report)
        why = next((w for pattern, w in DECLARED_SKIPS if re.search(pattern, reason)), None)
        (declared if why else undeclared).append((getattr(report, "nodeid", "?"), reason, why))

    total = passed + len(skipped) + len(xfailed)
    print(
        f"\n  DECIDE skip audit: {passed} passed + {len(skipped)} skipped + {len(xfailed)} xfailed "
        f"= {total} outcomes "
        f"(compare this total across runs, not the pass count)"
    )
    for nodeid, _reason, why in declared:
        print(f"    declared skip: {nodeid} — {why}")
    for report in xfailed:
        print(f"    xfail: {getattr(report, 'nodeid', '?')} — {getattr(report, 'wasxfail', '')}")
    for nodeid, reason, _why in undeclared:
        print(f"    UNDECLARED SKIP: {nodeid} — {reason}")
    if undeclared:
        print(
            "  A skip nobody declared makes the tally unusable as a refactor\n"
            "  signal. Either fix what caused it, or add it to DECLARED_SKIPS\n"
            "  in testkit/plugins/skip_audit.py with the reason it may vary between runs.\n"
        )
    return not undeclared


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int | pytest.ExitCode) -> None:
    """Run the audit in the controller, or in a serial run, and fail a passing run that showed an undeclared skip."""
    if worker_id(session.config) is not None:
        return
    if not audit(session) and exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
