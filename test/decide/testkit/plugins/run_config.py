"""Check the run's switches at configure time.

``pytest.ini`` loads this plugin with ``-p``, in the controller and in every xdist worker. Its ``pytest_configure`` runs
first among the implementations of that hook (``tryfirst``): a misspelled switch (``RunConfig``) stops the run there,
before any test, with one line and exit status 4.
"""

from __future__ import annotations

import os

import pytest

from testkit.harness.config import RunConfig, RunConfigError


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Check the switches."""
    try:
        RunConfig.from_env(os.environ)
    except RunConfigError as error:
        raise pytest.UsageError(str(error)) from None
