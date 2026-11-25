"""Write the suite log: what every query of the suite printed, one JSON line per query, in one file per process.

``testkit/plugins/run_config.py`` registers a ``SuiteLog`` as a query listener (``process.add_query_listener``) when
``DECIDB_SUITE_LOG`` names a directory. ``test/decide/suite_log.py`` compares two logs.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

from testkit.harness.config import PER_TEST_ENV


class SuiteLog:
    """Appends what each query printed to ``<directory>/<worker>.jsonl``.

    One JSON line per query, written as the CLI printed it: what may legally vary is settled when two logs are
    compared (``suite_log.py``), so a rule can change without capturing again. Each pytest-xdist worker
    appends to a file of its own, so no two processes share one. ``env`` keeps only what the wrapper set beside the
    run's environment, since the same SQL under another overlay is another query.

    ``mode`` is the run's mode label (``RunConfig.mode_label``) and ``test_id`` names the test that is running when a
    query is written.
    """

    def __init__(self, directory: Path, *, mode: str, test_id: Callable[[], str], worker: str) -> None:
        self.directory = directory
        self.mode = mode
        self.test_id = test_id
        self.worker = worker

    def __call__(self, result: subprocess.CompletedProcess[str], sql: str, env: Mapping[str, str] | None) -> None:
        record = {
            "mode": self.mode,
            "test": self.test_id(),
            "env": {k: v for k, v in (env or {}).items() if os.environ.get(k) != v and k not in PER_TEST_ENV},
            "sql": sql,
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / f"{self.worker}.jsonl").open("a") as log:
            log.write(json.dumps(record) + "\n")
