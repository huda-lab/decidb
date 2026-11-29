"""The judge's mutants on the suite's own answers (Level 2 of the broken-on-purpose gate): loaded only with
``-p testkit.plugins.judge_mutants``, never by ``pytest.ini``.

It counts the judgments of the suite's tests, not those of the kit's own tests under ``suites/tooling/``: theirs are
stand-ins built to test the judge, often over a fake backend that a mutant's solve would reach.

In every process it registers a judgment listener (``testkit/judge/answer.py``). For each judgment whose verdict has
no finding, it judges the same answer again against each mutant of the judgment's reference
(``testkit/judge/mutants.py``) and counts, per (origin, operator, path), the mutants applied, killed (the verdict has a
finding, or judging it raised) and survived; ``raised`` counts the kills by an exception. ``--judge-mutants-full``
adds M2 and M5, which solve again through the completion backend. At the end of its session each process writes its
counts to ``judge_mutants.json`` (``judge_mutants_<worker>.json`` in an xdist worker), as a list of records, in the
suite log's directory when ``DECIDB_SUITE_LOG`` names one, else in ``results/``.
"""

from __future__ import annotations

import collections
import json
import os
from pathlib import Path

import pytest

from testkit.harness.config import SUITE_LOG_ENV
from testkit.judge.answer import Judgment, add_judgment_listener, remove_judgment_listener
from testkit.judge.mutants import assess_mutant, mutants
from testkit.plugins.workers import worker_id

#: The counts of one key.
_FIELDS = ("applied", "killed", "survived", "raised")

#: Where the kit's own tests live: their judgments are not DeciDB's answers.
KIT_TESTS = "suites/tooling/"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("decidb-judge-mutants", "the judge's mutants")
    group.addoption("--judge-mutants-full", action="store_true", default=False, help="add M2 and M5, which solve again")


def pytest_configure(config: pytest.Config) -> None:
    counter = MutantCounter(full=config.getoption("judge_mutants_full"))
    config.pluginmanager.register(counter, "decidb-judge-mutants")
    add_judgment_listener(counter)


class MutantCounter:
    """The listener: each mutant of each passing judgment, judged and counted."""

    def __init__(self, *, full: bool = False) -> None:
        self.full = full
        self.current: str | None = None  # the node id of the test running, when pytest runs one
        self.counts: dict[tuple[str, str, str], collections.Counter] = collections.defaultdict(collections.Counter)

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: pytest.Item | None) -> None:
        self.current = item.nodeid

    def __call__(self, judgment: Judgment) -> None:
        if judgment.verdict.findings or (self.current or "").startswith(KIT_TESTS):
            return
        for mutant in mutants(judgment, full=self.full):
            counts = self.counts[(judgment.verdict.origin, mutant.operator, mutant.path)]
            counts["applied"] += 1
            try:
                killed = bool(assess_mutant(judgment, mutant).findings)
            except Exception:  # noqa: BLE001 - a mutant the judge refuses by raising is not passed
                counts["raised"] += 1
                killed = True
            counts["killed" if killed else "survived"] += 1

    def records(self) -> list[dict[str, object]]:
        """The counts as records, one per key, in key order."""
        return [
            {"origin": origin, "operator": operator, "path": path, **{name: counts[name] for name in _FIELDS}}
            for (origin, operator, path), counts in sorted(self.counts.items())
        ]

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        remove_judgment_listener(self)
        worker = worker_id(session.config)
        name = "judge_mutants.json" if worker is None else f"judge_mutants_{worker}.json"
        folder = os.environ.get(SUITE_LOG_ENV)
        root = Path(folder) if folder else session.config.rootpath / "results"
        root.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(json.dumps(self.records(), indent=1) + "\n", encoding="utf-8")
