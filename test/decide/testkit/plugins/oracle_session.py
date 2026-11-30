"""The oracle cache's session: one cache per process, the ``oracle_solver`` fixture, and, at the end of the run, the
merge of every process's report into the cache file, which prunes it only when the run asks with ``--oracle-prune``.

``pytest.ini`` loads this plugin with ``-p``, in the controller and in every xdist worker. ``pytest_configure`` builds
the process's ``_OracleSession`` from the options and keeps it in ``config.stash``. The session is registered as a
plugin too, since two of the hooks it needs, ``pytest_deselected`` and ``pytest_runtest_logreport``, carry no config.

- Each process that runs tests loads the cache file at its first ``oracle_solver`` and never writes it.
- A worker hands back what it did with the cache in ``workeroutput`` at the end of its session, with the number of
  tests it deselected. The controller keeps each report as its worker goes down; a worker that crashed sends none.
- At the end of the run the controller, or a serial run, merges the reports into the file (``merge_reports``), prunes
  the entries no process used when ``prune_refusal`` finds no reason not to, and prints one line of counts.

Its ``pytest_sessionfinish`` runs last among the implementations of that hook (``trylast``), so it reads the exit status
after the skip audit set it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

import pytest

from testkit.oracle.cache import CACHE_PATH, CacheReport, MergeOutcome, ResultCache, encode_entry, merge_reports
from testkit.oracle.recorder import RecordingSolver, SolveRecord
from testkit.oracle.solvers.gurobi import GurobiBackend
from testkit.plugins.workers import is_distributed, worker_id

#: Where ``pytest_configure`` keeps the process's session.
_ORACLE_KEY = pytest.StashKey["_OracleSession"]()

#: The name of a worker's entry in ``workeroutput``.
_PAYLOAD = "decidb_oracle"

#: How many conflicting keys the conflicts line names.
_SHOWN_CONFLICTS = 5


def pytest_addoption(parser: pytest.Parser) -> None:
    """The cache file, the provenance directory, and the request to prune."""
    group = parser.getgroup("decidb-oracle", "DECIDE oracle cache")
    group.addoption(
        "--oracle-cache", metavar="PATH", default=None, help="the cache file (default: results/oracle_cache.v2.json)"
    )
    group.addoption(
        "--oracle-provenance",
        metavar="DIR",
        default=None,
        help="append a line per solve to DIR/<worker>.jsonl, and a line per conflict to DIR/conflicts.jsonl",
    )
    group.addoption(
        "--oracle-prune",
        action="store_true",
        default=False,
        help="drop the entries no test of the run used, when the run is the whole suite and exits 0",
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
    return RecordingSolver(
        GurobiBackend(),
        cache=session.cache(),
        on_solve=session.observer(request.node.nodeid),
        unavailable=pytest.skip,
    )


def prune_refusal(
    *,
    requested: bool,
    exitstatus: int,
    complete: bool,
    args: Sequence[str],
    invocation_dir: Path,
    rootpath: Path,
    ignored: Sequence[str],
    last_failed: bool,
    deselected: int,
    teardowns: int,
    collected: int,
) -> str | None:
    """The first reason not to prune the cache at the end of a run, or None when it may.

    A run prunes only when asked, and then only with the whole picture of the entries the suite uses: it exited 0, after
    the skip audit; every worker reported; it ran ``suites/`` whole (``args``, each resolved against ``invocation_dir``,
    is exactly ``rootpath / "suites"``, and nothing is ignored); and no test was left out, by ``--lf``, by a deselection
    (``-k``, ``-m``, ``--deselect``, stepwise) or by a stop before the end.
    """
    if not requested:
        return "not requested"
    if exitstatus != 0:
        return f"exit status {exitstatus}"
    if not complete:
        return "a worker sent no report"
    if [(invocation_dir / arg).resolve() for arg in args] != [(rootpath / "suites").resolve()] or ignored:
        return "not the whole suite"
    if last_failed:
        return "--lf given"
    if deselected:
        return f"{deselected} tests deselected"
    if teardowns != collected:
        return "not every test ran"
    return None


def summary_lines(
    outcome: MergeOutcome, reports: Iterable[CacheReport], *, shown: str, refusal: str | None
) -> list[str]:
    """The counters line, and the conflicts line when the merge found a conflict."""
    reports = list(reports)
    hits = sum(report.hits for report in reports)
    misses = sum(report.misses for report in reports)
    where = shown if outcome.empty_because is None else f"{shown}, started empty: {outcome.empty_because}"
    pruning = "pruning done" if refusal is None else f"pruning off: {refusal}"
    lines = [
        f"DECIDE oracle cache: {hits + misses} lookups, {hits} hits, {misses} misses, {outcome.stored} stored, "
        f"{outcome.pruned} pruned, {len(outcome.conflicts)} conflicts ({where}); {pruning}"
    ]
    if outcome.conflicts:
        keys = ", ".join(conflict.key[:16] for conflict in outcome.conflicts[:_SHOWN_CONFLICTS])
        lines.append(f"DECIDE oracle cache conflicts: {keys}")
    return lines


class _OracleSession:
    """One process's oracle state: its cache, and what the hooks of the run tell the controller."""

    def __init__(self, config: pytest.Config) -> None:
        here = config.invocation_params.dir
        cache, provenance = config.getoption("oracle_cache"), config.getoption("oracle_provenance")
        self.config = config
        self.path: Path = here / cache if cache else CACHE_PATH
        self.provenance: Path | None = here / provenance if provenance else None
        self.process = worker_id(config) or "main"
        self.snapshot: frozenset[str] = frozenset()
        self.deselected = 0
        self.teardowns = 0
        self.nodes = 0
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

    def observer(self, test: str) -> Callable[[SolveRecord], None] | None:
        """None without ``--oracle-provenance``; otherwise a hook that appends each solve of ``test`` to the log."""
        if self.provenance is None:
            return None
        log = self.provenance / f"{self.process}.jsonl"

        def record(solve: SolveRecord) -> None:
            line = {"test": test, "model": solve.model_index, "key": solve.key, "hit": solve.hit}
            _append(log, {**line, "result": encode_entry(solve.result)})

        return record

    def report(self) -> CacheReport:
        """What this process did with the cache: nothing when no test used it."""
        return (ResultCache() if self._cache is None else self._cache).report()

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        """In the controller, or a serial run: the keys of the file, the only ones this run may prune."""
        if worker_id(session.config) is None:
            self.snapshot = ResultCache.load(self.path).keys()

    def pytest_deselected(self, items: Sequence[pytest.Item]) -> None:
        """Count the tests an option left out, wherever collection runs."""
        self.deselected += len(items)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """Count the tests that ran to their end, by their teardown reports."""
        if report.when == "teardown":
            self.teardowns += 1

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodeready(self, node) -> None:
        """Count a worker that started, a replacement included."""
        self.nodes += 1

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node, error: object | None) -> None:
        """Keep a worker's report; a worker that went down with an error or without one leaves the run incomplete."""
        payload = getattr(node, "workeroutput", {}).get(_PAYLOAD)
        if error is not None or payload is None:
            self.incomplete = True
            return
        self.reports[node.workerinput["workerid"]] = CacheReport.from_wire(payload["cache"])
        # Every worker collects the whole run and deselects the same tests, so each reports the run's number.
        self.deselected = max(self.deselected, payload["deselected"])

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        """A worker hands back its report; the controller, or a serial run, merges the reports into the file."""
        config = session.config
        if worker_id(config) is not None:
            config.workeroutput[_PAYLOAD] = {"cache": self.report().to_wire(), "deselected": self.deselected}
            return
        if not is_distributed(config):
            self.reports = {"main": self.report()}
        self.refusal = self._refusal(session)
        self.outcome = merge_reports(self.path, self.reports, snapshot=self.snapshot, prune=self.refusal is None)
        if self.provenance is not None:
            for conflict in self.outcome.conflicts:
                line = {"key": conflict.key, "kept": conflict.kept, "other": conflict.other, "worker": conflict.worker}
                _append(self.provenance / "conflicts.jsonl", line)

    def pytest_terminal_summary(self, terminalreporter) -> None:
        """The counts of the merge, and the keys of its conflicts, in the controller or a serial run."""
        if self.outcome is None:
            return
        root = self.config.rootpath
        shown = self.path.relative_to(root) if self.path.is_relative_to(root) else self.path
        for line in summary_lines(self.outcome, self.reports.values(), shown=str(shown), refusal=self.refusal):
            terminalreporter.write_line(line)

    def _refusal(self, session: pytest.Session) -> str | None:
        """``prune_refusal`` over what this run's options and hooks said."""
        config = session.config
        return prune_refusal(
            requested=config.getoption("oracle_prune"),
            exitstatus=int(session.exitstatus),
            complete=not self.incomplete and len(self.reports) >= self.nodes,  # a serial run counts no worker
            args=config.args,
            invocation_dir=config.invocation_params.dir,
            rootpath=config.rootpath,
            ignored=[*(config.getoption("ignore") or ()), *(config.getoption("ignore_glob") or ())],
            last_failed=bool(config.getoption("lf", False)),  # no such option when cacheprovider is blocked
            deselected=self.deselected,
            teardowns=self.teardowns,
            collected=session.testscollected,
        )


def _append(path: Path, line: dict[str, object]) -> None:
    """Append one JSON line to the file at ``path``, creating its directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(line) + "\n")
