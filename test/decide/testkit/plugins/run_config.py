"""Check the run's switches at configure time, and write the suite log when ``DECIDB_SUITE_LOG`` names a directory.

``pytest.ini`` loads this plugin with ``-p``, in the controller and in every xdist worker. Its ``pytest_configure`` runs
first among the implementations of that hook (``tryfirst``): a misspelled switch (``RunConfig``) stops the run there,
before any test, with one line and exit status 4. The suite log's listener is registered there too, with the run's mode
label, computed once per process, and removed at ``pytest_unconfigure``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from testkit.harness.config import SUITE_LOG_ENV, RunConfig, RunConfigError
from testkit.harness.process import add_query_listener, remove_query_listener
from testkit.harness.suite_log import SuiteLog
from testkit.plugins.workers import worker_id

#: Where ``pytest_configure`` keeps the listener it registered, for ``pytest_unconfigure`` to remove.
_SUITE_LOG_KEY = pytest.StashKey[SuiteLog]()


def _current_test() -> str:
    """The test that is running, as pytest names it in ``PYTEST_CURRENT_TEST``; empty outside a test."""
    return os.environ.get("PYTEST_CURRENT_TEST", "")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Check the switches, then, when ``DECIDB_SUITE_LOG`` names a directory, write the suite log there."""
    try:
        run = RunConfig.from_env(os.environ)
    except RunConfigError as error:
        raise pytest.UsageError(str(error)) from None
    directory = os.environ.get(SUITE_LOG_ENV)
    if directory:
        log = SuiteLog(
            Path(directory), mode=run.mode_label(), test_id=_current_test, worker=worker_id(config) or "main"
        )
        add_query_listener(log)
        config.stash[_SUITE_LOG_KEY] = log


def pytest_unconfigure(config: pytest.Config) -> None:
    """Remove the suite log's listener, if ``pytest_configure`` registered one."""
    log = config.stash.get(_SUITE_LOG_KEY, None)
    if log is not None:
        remove_query_listener(log)
