"""The oracle cache's session: one cache per process, the ``oracle_solver`` fixture, and, at the end of the run, the
merge of every process's report into the cache file, which prunes it only when the run asks with ``--oracle-prune``.

``pytest.ini`` loads this plugin with ``-p``, in the controller and in every xdist worker. ``pytest_configure`` builds
the process's ``_OracleSession`` from the options and keeps it in ``config.stash``. The session is registered as a
plugin too, since xdist's ``pytest_testnodedown`` carries no config.

- Each process that runs tests loads the cache file at its first ``oracle_solver`` and never writes it.
- A worker hands back what it did with the cache in ``workeroutput`` at the end of its session. The controller keeps
  each report as its worker goes down; a worker that crashed sends none.
- At the end of the run the controller, or a serial run, merges the reports into the file (``merge_reports``), prunes
  the entries no process used when ``prune_refusal`` finds no reason not to, and prints one line of counts.

Its ``pytest_sessionfinish`` runs last among the implementations of that hook (``trylast``), so it reads the exit status
after the skip audit set it.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pytest

from testkit.oracle.cache import CACHE_PATH, CacheReport, MergeOutcome, ResultCache, merge_reports
from testkit.oracle.recorder import RecordingSolver
from testkit.oracle.solvers.gurobi import GurobiBackend
from testkit.plugins.workers import is_distributed, worker_id

#: Where ``pytest_configure`` keeps the process's session.
_ORACLE_KEY = pytest.StashKey["_OracleSession"]()

#: The name of a worker's entry in ``workeroutput``.
_PAYLOAD = "decidb_oracle"


def pytest_addoption(parser: pytest.Parser) -> None:
    """The cache file and the request to prune."""
    group = parser.getgroup("decidb-oracle", "DECIDE oracle cache")
    group.addoption(
        "--oracle-cache", metavar="PATH", default=None, help="the cache file (default: results/oracle_cache.v2.json)"
    )
    group.addoption(
        "--oracle-prune",
        action="store_true",
        default=False,
        help="drop the entries no test of the run used, when the run exits 0 and every worker reported",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Keep this process's oracle session in the stash, and register it for the hooks that carry no config."""
    session = _OracleSession(config)
    config.stash[_ORACLE_KEY] = session
    config.pluginmanager.register(session, "decidb-oracle-session")


@pytest.fixture
def oracle_solver(request: pytest.FixtureRequest) -> RecordingSolver:
    """The cached raw-model oracle: a hit needs neither gurobipy nor a licence."""
    session = request.config.stash[_ORACLE_KEY]
    return RecordingSolver(GurobiBackend(), cache=session.cache(), unavailable=pytest.skip)


def prune_refusal(*, requested: bool, exitstatus: int, complete: bool) -> str | None:
    """The first reason not to prune the cache at the end of a run, or None when it may.

    A run prunes only when asked (``make decide-test`` asks), and then only when no test that uses an entry can have
    been left out: the run exited 0, after the skip audit, so no test failed or was interrupted; and every worker
    reported, since xdist fails no test when a worker crashes with none pending, and the keys it looked up go with it.
    """
    if not requested:
        return "not requested"
    if exitstatus != 0:
        return f"exit status {exitstatus}"
    if not complete:
        return "a worker sent no report"
    return None


def summary_lines(
    outcome: MergeOutcome, reports: Iterable[CacheReport], *, shown: str, refusal: str | None
) -> list[str]:
    """The counters line."""
    reports = list(reports)
    hits = sum(report.hits for report in reports)
    misses = sum(report.misses for report in reports)
    where = shown if outcome.empty_because is None else f"{shown}, started empty: {outcome.empty_because}"
    pruning = "pruning done" if refusal is None else f"pruning off: {refusal}"
    return [
        f"DECIDE oracle cache: {hits + misses} lookups, {hits} hits, {misses} misses, {outcome.stored} stored, "
        f"{outcome.pruned} pruned ({where}); {pruning}"
    ]


class _OracleSession:
    """One process's oracle state: its cache, and what the hooks of the run tell the controller."""

    def __init__(self, config: pytest.Config) -> None:
        cache = config.getoption("oracle_cache")
        self.config = config
        self.path: Path = config.invocation_params.dir / cache if cache else CACHE_PATH
        self.snapshot: frozenset[str] = frozenset()
        self.reports: dict[str, CacheReport] = {}
        self.incomplete = False
        self.outcome: MergeOutcome | None = None
        self.refusal: str | None = None
        self._cache: ResultCache | None = None

    def cache(self) -> ResultCache:
        """This process's cache, loaded from the file at the first call."""
        if self._cache is None:
            self._cache = ResultCache.load(self.path)
        return self._cache

    def report(self) -> CacheReport:
        """What this process did with the cache: nothing when no test used it."""
        return (ResultCache() if self._cache is None else self._cache).report()

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        """In the controller, or a serial run: the keys of the file, the only ones this run may prune."""
        if worker_id(session.config) is None:
            self.snapshot = ResultCache.load(self.path).keys()

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node, error: object | None) -> None:
        """Keep a worker's report; a worker that went down with an error or without one leaves the run incomplete."""
        payload = getattr(node, "workeroutput", {}).get(_PAYLOAD)
        if error is not None or payload is None:
            self.incomplete = True
            return
        self.reports[node.workerinput["workerid"]] = CacheReport.from_wire(payload)

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        """A worker hands back its report; the controller, or a serial run, merges the reports into the file."""
        config = session.config
        if worker_id(config) is not None:
            config.workeroutput[_PAYLOAD] = self.report().to_wire()
            return
        if not is_distributed(config):
            self.reports = {"main": self.report()}
        self.refusal = prune_refusal(
            requested=config.getoption("oracle_prune"), exitstatus=int(session.exitstatus), complete=not self.incomplete
        )
        self.outcome = merge_reports(self.path, self.reports, snapshot=self.snapshot, prune=self.refusal is None)

    def pytest_terminal_summary(self, terminalreporter) -> None:
        """The counts of the merge, in the controller or a serial run."""
        if self.outcome is None:
            return
        root = self.config.rootpath
        shown = self.path.relative_to(root) if self.path.is_relative_to(root) else self.path
        for line in summary_lines(self.outcome, self.reports.values(), shown=str(shown), refusal=self.refusal):
            terminalreporter.write_line(line)
