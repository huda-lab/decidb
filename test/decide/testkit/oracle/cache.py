"""The oracle cache: the result of each model a test solved, on disk, keyed by the model's content.

An entry's key is the model's ``content_key`` (``testkit/oracle/model.py``): the sha256 of the recorded model, its
solve settings and the replay that solves it. Two tests that build the same model share an entry, a test that is
renamed or moved keeps its entries, and a change to a model, or to the replay's file, solves it again. Nothing about
the test or the database is in the key. Only a definitive result is stored (``DEFINITIVE``): a time limit depends on the
machine, and an error is no answer, so both are solved again at the next run.

The file, ``results/oracle_cache.v2.json``, holds one entry per line with the keys sorted, so it diffs well. Older
branches keep reading and writing ``results/oracle_cache.json``, which this module never touches. A missing file, a
file that does not parse, and a file of another schema read as an empty cache.

Each process that runs tests loads the file once and keeps what it looked up and what it stored; it never writes the
file. At the end of the session ``testkit/plugins/oracle_session.py`` gathers each process's ``CacheReport`` (from xdist
workers over ``workeroutput``, in plain data, since execnet sends builtin types only) and the controller merges them
into the file with ``merge_reports``: it re-reads the file first, so two sessions that finish one after the other keep
each other's entries, and it writes a temporary file it then renames, so the file is always whole. Pruning, which drops
the entries no process used, runs only when the run asks for it.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Self, TypeAlias

from testkit.oracle.model import SCHEMA_VERSION, SolverResult, SolverStatus

#: The cache file.
CACHE_PATH: Final = Path(__file__).resolve().parents[2] / "results" / "oracle_cache.v2.json"

#: The statuses the cache stores: answers that do not depend on the machine.
DEFINITIVE: Final = frozenset(
    {SolverStatus.OPTIMAL, SolverStatus.INFEASIBLE, SolverStatus.UNBOUNDED, SolverStatus.INF_OR_UNBD}
)

#: One result as the file and the wire hold it: ``{"objective", "status", "values"}``, built of plain data.
Entry: TypeAlias = dict[str, object]


def encode_entry(result: SolverResult) -> Entry:
    """A result as plain data: the status by name, and the values as ``[name, value]`` pairs in definition order."""
    return {
        "objective": result.objective_value,
        "status": result.status.name,
        "values": [[name, value] for name, value in result.variable_values.items()],
    }


def decode_entry(entry: Entry) -> SolverResult:
    """The result an entry holds, built anew: a test that edits its values changes no other test's result."""
    return SolverResult(
        status=SolverStatus[entry["status"]],
        objective_value=entry["objective"],
        variable_values={name: value for name, value in entry["values"]},
    )


def dumps(entries: Mapping[str, Entry]) -> str:
    """The text of a cache file holding ``entries``: one entry per line, the keys sorted."""
    lines = (
        f"{json.dumps(key)}:{json.dumps(entries[key], separators=(',', ':'), sort_keys=True)}"
        for key in sorted(entries)
    )
    return "\n".join(filter(None, (f'{{"schema":{SCHEMA_VERSION},"entries":{{', ",\n".join(lines), "}}"))) + "\n"


def _read_entries(path: Path) -> tuple[dict[str, Entry], str | None]:
    """The entries of the cache file at ``path``, and None; or no entries, and why the file gave none.

    The reason is "no file", "unreadable" (the file does not parse, or its entries are not an object) or "another
    schema".
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, "no file"
    except (OSError, ValueError):
        return {}, "unreadable"
    if not isinstance(document, dict) or document.get("schema") != SCHEMA_VERSION:
        return {}, "another schema"
    entries = document.get("entries", {})
    if not isinstance(entries, dict):
        return {}, "unreadable"
    return entries, None


@dataclass(frozen=True, slots=True, kw_only=True)
class CacheReport:
    """What one process did with the cache: the entries it stored, the keys it looked up, its hits and its misses."""

    stored: Mapping[str, Entry]
    accessed: frozenset[str]
    hits: int
    misses: int

    def to_wire(self) -> dict[str, object]:
        """The report as builtin types only, which execnet can send."""
        return {
            "stored": dict(self.stored),
            "accessed": sorted(self.accessed),
            "hits": self.hits,
            "misses": self.misses,
        }

    @classmethod
    def from_wire(cls, wire: Mapping[str, object]) -> Self:
        """The report ``to_wire`` gave."""
        return cls(
            stored=dict(wire["stored"]),
            accessed=frozenset(wire["accessed"]),
            hits=wire["hits"],
            misses=wire["misses"],
        )


class ResultCache:
    """One process's view of the cache file: the entries it loaded and stored, and the keys it looked up."""

    def __init__(self, entries: Mapping[str, Entry] | None = None) -> None:
        self._entries: dict[str, Entry] = dict(entries or {})
        self._stored: dict[str, Entry] = {}
        self._accessed: set[str] = set()
        self._hits = 0
        self._misses = 0

    @classmethod
    def load(cls, path: Path) -> Self:
        """The cache the file at ``path`` holds, read once; empty when the file gives no entries."""
        entries, _reason = _read_entries(path)
        return cls(entries)

    def keys(self) -> frozenset[str]:
        """The keys the cache holds."""
        return frozenset(self._entries)

    def get(self, key: str) -> SolverResult | None:
        """The result stored under ``key``, built anew, or None; either way the key counts as looked up."""
        self._accessed.add(key)
        entry = self._entries.get(key)
        if entry is None:
            self._misses += 1
            return None
        self._hits += 1
        return decode_entry(entry)

    def put(self, key: str, result: SolverResult) -> None:
        """Store ``result`` under ``key`` when its status is definitive; drop it otherwise."""
        if result.status not in DEFINITIVE:
            return
        entry = encode_entry(result)
        self._entries[key] = entry
        self._stored[key] = entry

    def report(self) -> CacheReport:
        """What this process did with the cache."""
        return CacheReport(
            stored=dict(self._stored), accessed=frozenset(self._accessed), hits=self._hits, misses=self._misses
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Conflict:
    """Two reports, or a report and the file, that hold different entries for one key: the merge kept ``kept``."""

    key: str
    kept: Entry
    other: Entry
    worker: str  # the process whose report held ``other``


@dataclass(frozen=True, slots=True, kw_only=True)
class MergeOutcome:
    """What a merge did: how many entries it added and pruned, its conflicts, and why the file gave no entries."""

    stored: int
    pruned: int
    conflicts: tuple[Conflict, ...]
    empty_because: str | None  # _read_entries' reason; None when the file held a cache


def merge_reports(
    path: Path, reports: Mapping[str, CacheReport], *, snapshot: frozenset[str], prune: bool
) -> MergeOutcome:
    """Merge the reports into the cache file at ``path``, and prune it when ``prune``, writing only what changed.

    The file is read again first. Reports merge in the order of their process ids; for a key that already has an entry,
    from the file or an earlier report, that entry stays, and a different one is a conflict. Pruning drops the keys of
    ``snapshot``, the file's keys when the session started, that no report looked up; a key another session wrote
    meanwhile is not in it and stays.
    """
    entries, empty_because = _read_entries(path)
    stored = 0
    conflicts = []
    for worker in sorted(reports):
        for key, entry in reports[worker].stored.items():
            kept = entries.get(key)
            if kept is None:
                entries[key] = entry
                stored += 1
            elif not _same_entry(kept, entry):
                conflicts.append(Conflict(key=key, kept=kept, other=entry, worker=worker))
    stale = _unused(snapshot, entries, (report.accessed for report in reports.values())) if prune else []
    for key in stale:
        del entries[key]
    _write_if_changed(path, dumps(entries))
    return MergeOutcome(stored=stored, pruned=len(stale), conflicts=tuple(conflicts), empty_because=empty_because)


def _same_entry(a: Entry, b: Entry) -> bool:
    """Whether two entries are one result: the same status, objectives equal or both None, values equal in order."""
    return a["status"] == b["status"] and a["objective"] == b["objective"] and a["values"] == b["values"]


def _unused(snapshot: frozenset[str], entries: Mapping[str, Entry], accessed: Iterable[frozenset[str]]) -> list[str]:
    """The keys of ``snapshot`` still in ``entries`` that no report looked up."""
    used = frozenset().union(*accessed)
    return [key for key in entries if key in snapshot and key not in used]


def _write_if_changed(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` unless the file holds it already: into a temporary file beside it, then renamed.

    The rename gives the cache the temporary file's mode, and ``mkstemp`` makes that file readable by its owner only,
    so the temporary file first takes the mode a write in place would leave (``_mode_for``).
    """
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except (OSError, ValueError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.", suffix=".json")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(temporary, _mode_for(path))
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def _mode_for(path: Path) -> int:
    """The permission bits a write in place would leave on ``path``: the file's own, or for a new file ``open``'s.

    ``open`` gives a new file 0o666 less the umask, which ``os.umask`` reads only by setting it, so it is set back at
    once.
    """
    try:
        return path.stat().st_mode & 0o777
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        return 0o666 & ~umask
