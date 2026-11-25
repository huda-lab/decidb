"""Remove the 37 feature-label markers from the DECIDE Python tests.

At 42d142acb4, test/decide/pytest.ini registered 38 markers, feature labels such as ``var_boolean``,
``cons_aggregate`` and ``correctness``. Phase 1 of the test-suite redesign drops all of them but ``large_scale``,
which ``-m large_scale`` uses to select the two scale tests. ``DROP`` holds the 37 labels as a constant rather than
reading them from pytest.ini, so a re-run still finds them once the new pytest.ini is in place, on this tree or on a
newer master.

pytest's ``-k`` matches marker names as well as the names of tests, classes, modules and parameters, so dropping the
labels shrinks what a ``-k`` word selects. On 42d142acb4, ``-k quadratic`` selects 340 tests before the run and 147
after it, ``-k error`` 1,277 and 564, ``-k correctness`` 6,330 and 7; ``-m large_scale`` selects the same two tests.

In each Python file under ROOT (hidden folders such as ``.venv``, ``__pycache__`` and this script's own folder
skipped), the script removes:

- decorator lines ``@pytest.mark.<label>`` and ``@pytest.mark.<label>(...)``;
- entries of a module- or class-level ``pytestmark = ...``, and the assignment when no entry is left;
- entries of ``pytest.param(..., marks=...)``, and the ``marks`` argument when no entry is left;
- a module-level import of pytest, or of a name from it, once every use of the name is among the removals (an
  import the file already left unused stays: removing it is not this script's change).

A tuple of marks that keeps a single entry keeps a comma after it, so it stays a tuple. ``pytest``, ``pytest.mark``
and ``pytest.param`` are recognised under any name the file's imports give them (``import pytest as pt``, ``from
pytest import mark``); ``from pytest import *`` stops the run. The run also stops at any other use of a dropped
label, such as ``SLOW = pytest.mark.correctness``, and at any ``pytest.mark.<name>`` that stays although
ROOT/pytest.ini does not register it and pytest does not provide it (``PYTEST_MARKERS``), since ``--strict-markers``
rejects such a marker. Labels named inside strings (marker API calls, ``-m`` expressions in scripts and docs) are
not syntax the script can see; search for those separately.

Each edit deletes the source bytes of the nodes it drops, so a line the plan does not touch stays byte for byte. A
changed file that was Black-clean before is then formatted with Black, with the repository's options; one that was
not is left as edited and listed. Every changed file is checked before anything is written: its new AST must equal
its old AST minus the planned removals, Black may change only blank lines and the logical lines the edits touched,
and planning it again must find nothing to remove. Files are handled in sorted order. A dry run prints the unified
diff of every change.

Usage, with the test environment's Python (it provides Black and iniconfig, pytest's own ini parser)::

    test/decide/.venv/bin/python3 -B strip_markers.py ROOT            # dry run: print the diffs and the plan
    test/decide/.venv/bin/python3 -B strip_markers.py ROOT --write    # apply it
    test/decide/.venv/bin/python3 -B strip_markers.py --self-test     # run the probes in probes/strip_markers/

ROOT is the folder that holds pytest.ini (test/decide). ``--write`` runs only when git reports no unstaged change
and no untracked file under ROOT outside this script's own folder, so that ``git diff`` shows exactly this run's
edits; staged changes, such as an earlier step's, may be present. Exit status: 0 nothing to drop, or every change
written; 1 a dry run with changes pending; 2 a use left for a person, a marker pytest.ini does not register, no
pytest.ini, a file that does not parse or fails its self-check, or an unstaged change for ``--write``; nothing is
written then. ``--self-test [DIR]`` runs every probe folder in DIR (input files ``*.before``, expected results
``*.after`` and ``expect.json``), a check of the self-check's message, a check of a file with carriage returns
(built in code, since such a probe file would fail ``git diff --check``) and three checks in throwaway git
repositories; it exits 0 when all pass, else 1.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import difflib
import enum
import functools
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import tokenize
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import black
import iniconfig

DROP = frozenset(
    {
        "avg_rewrite",
        "bilinear",
        "cons_aggregate",
        "cons_between",
        "cons_comparison",
        "cons_in",
        "cons_mixed",
        "cons_multi",
        "cons_perrow",
        "cons_subquery",
        "correctness",
        "diagnose",
        "edge_case",
        "error",
        "error_binder",
        "error_infeasible",
        "error_parser",
        "explain",
        "min_max",
        "obj_complex",
        "obj_maximize",
        "obj_minimize",
        "per_clause",
        "performance",
        "quadratic",
        "query_diagnostics",
        "sql_joins",
        "sql_subquery",
        "var_boolean",
        "var_integer",
        "var_multi",
        "var_real",
        "when",
        "when_compound",
        "when_constraint",
        "when_objective",
        "when_row",
    }
)
"""The labels to remove: the markers test/decide/pytest.ini registered at 42d142acb4, minus ``large_scale``."""

PYTEST_MARKERS = frozenset(
    {"filterwarnings", "parametrize", "skip", "skipif", "tryfirst", "trylast", "usefixtures", "xdist_group", "xfail"}
)
"""The markers that pytest and pytest-xdist (test/decide/requirements.txt) register themselves, as ``pytest
--markers`` lists them with an empty pytest.ini; ``--strict-markers`` accepts them without a pytest.ini entry."""

OWN_FOLDER = Path(__file__).resolve().parent
BLACK_MODE = black.Mode(line_length=120, string_normalization=False)
INDENT = re.compile(rb"[ \t]*")
DECORATOR_HEAD = re.compile(rb"[ \t]*@[ \t]*")
LINE_TAIL = re.compile(rb"[ \t]*(?:#.*)?")
ITEM_TAIL = re.compile(rb"[ \t]*,?[ \t]*(?:#.*)?")
COMMA_AFTER = re.compile(rb"[ \t\r\n]*,")
SKIPPED_TOKENS = frozenset({tokenize.COMMENT, tokenize.DEDENT, tokenize.ENDMARKER, tokenize.INDENT, tokenize.NL})

Span = tuple[int, int]
"""A half-open byte range [start, end) of a file."""

Edit = tuple[int, int, bytes]
"""The bytes that replace a half-open byte range [start, end) of a file: empty for a deletion, an empty range for an
insertion."""


class Kind(enum.Enum):
    """What one removal takes out, in the order the summaries list them."""

    DECORATOR = "decorator lines"
    PYTESTMARK = "pytestmark assignments"
    PYTESTMARK_ENTRY = "pytestmark entries"
    MARKS = "marks= arguments"
    MARKS_ENTRY = "marks= entries"
    IMPORT = "unused imports"


class CodemodError(Exception):
    """A file the script cannot edit safely; the run fails and writes nothing."""


@dataclass(frozen=True, eq=False)
class Removal:
    """One AST node to drop: ``node``, written ``text`` at ``line``, leaves the list ``owner`` of its parent, taking
    the marker ``labels`` with it (none for an import)."""

    kind: Kind
    labels: tuple[str, ...]
    line: int
    text: str
    node: ast.AST
    owner: list[Any]


@dataclass
class FilePlan:
    """What one file loses: the nodes (``removals``) and the edits that take them out (``edits``), plus the uses
    left for a person (``unhandled``) and the markers pytest.ini does not register (``unregistered``), each as line
    and source text."""

    name: str
    data: bytes
    tree: ast.Module
    removals: list[Removal]
    edits: list[Edit]
    unhandled: list[tuple[int, str]]
    unregistered: list[tuple[int, str]]


@dataclass(frozen=True)
class Change:
    """A changed file: its plan, its old and new bytes, and whether Black formatted it."""

    plan: FilePlan
    old: bytes
    new: bytes
    formatted: bool


class Source:
    """A file's bytes, addressed as the AST addresses them: 1-based lines and UTF-8 byte columns."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.lines = data.splitlines(keepends=True)
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line))

    def start(self, node: Any) -> int:
        """The offset of the node's first byte."""
        return self.starts[node.lineno - 1] + node.col_offset

    def end(self, node: Any) -> int:
        """The offset just past the node's last byte."""
        return self.starts[node.end_lineno - 1] + node.end_col_offset

    def text(self, node: Any) -> str:
        """The node's source text."""
        return self.data[self.start(node) : self.end(node)].decode()

    def head(self, node: Any) -> bytes:
        """What precedes the node on its first line."""
        return self.data[self.starts[node.lineno - 1] : self.start(node)]

    def tail(self, node: Any) -> bytes:
        """What follows the node on its last line, without the line break."""
        return self.data[self.end(node) : self.starts[node.end_lineno]].rstrip(b"\r\n")

    def is_blank(self, line: int) -> bool:
        """Whether ``line`` exists and holds only whitespace."""
        return 1 <= line <= len(self.lines) and not self.lines[line - 1].strip()

    def line_span(self, first: int, last: int) -> Span:
        """Lines ``first`` to ``last`` with their line breaks. Lines with a blank line on each side take the one
        above with them, so the gap between their neighbours does not grow."""
        if self.is_blank(first - 1) and self.is_blank(last + 1):
            first -= 1
        return self.starts[first - 1], self.starts[last]

    def whole_lines(self, node: Any, head: re.Pattern[bytes]) -> Span:
        """The lines ``node`` fills alone, after ``head`` (indentation, and the ``@`` of a decorator) and before an
        optional comment."""
        if not (head.fullmatch(self.head(node)) and LINE_TAIL.fullmatch(self.tail(node))):
            raise CodemodError(f"line {node.lineno}: shares its line with other code")
        return self.line_span(node.lineno, node.end_lineno)

    def on_own_lines(self, item: Any) -> bool:
        """Whether a sequence item has its lines to itself: indentation before it, a comma and a comment after."""
        return INDENT.fullmatch(self.head(item)) is not None and ITEM_TAIL.fullmatch(self.tail(item)) is not None

    def sequence_edits(self, items: Sequence[Any], dropped: set[int], keeps_tuple: bool = False) -> list[Edit]:
        """The edits that take the items whose ids are in ``dropped`` out of the comma-separated ``items``.

        An item with its own lines leaves with them. Otherwise each run of dropped items leaves with the commas
        after it, up to the next kept item; a run that ends the sequence leaves with the comma before it. When
        ``keeps_tuple`` and a single item is left, a comma follows it, so that the tuple stays a tuple.
        """
        spans = self.sequence_spans(items, dropped)
        edits: list[Edit] = [(start, end, b"") for start, end in spans]
        kept = [item for item in items if id(item) not in dropped]
        if keeps_tuple and len(kept) == 1 and not self.comma_survives(kept[0], spans):
            edits.append((self.end(kept[0]), self.end(kept[0]), b","))
        return edits

    def sequence_spans(self, items: Sequence[Any], dropped: set[int]) -> list[Span]:
        """The byte ranges that ``sequence_edits`` deletes."""
        spans: list[Span] = []
        first = 0
        while first < len(items):
            if id(items[first]) not in dropped:
                first += 1
                continue
            last = first
            while last + 1 < len(items) and id(items[last + 1]) in dropped:
                last += 1
            spans.extend(self.run_spans(items, first, last))
            first = last + 1
        return spans

    def run_spans(self, items: Sequence[Any], first: int, last: int) -> list[Span]:
        """The byte ranges that take the run ``items[first:last + 1]`` out of the sequence."""
        run = items[first : last + 1]
        if all(self.on_own_lines(item) for item in run):
            return [self.line_span(item.lineno, item.end_lineno) for item in run]
        if last + 1 < len(items):
            return [(self.start(run[0]), self.start(items[last + 1]))]
        if first > 0:
            return [(self.end(items[first - 1]), self.end(run[-1]))]
        return [(self.start(run[0]), self.end(run[-1]))]

    def comma_survives(self, item: Any, spans: list[Span]) -> bool:
        """Whether a comma follows ``item`` (blanks aside) that no span deletes."""
        found = COMMA_AFTER.match(self.data, self.end(item))
        return found is not None and not any(start <= found.end() - 1 < end for start, end in spans)


def pytest_aliases(node: ast.AST) -> list[ast.alias]:
    """The names an import binds to pytest (``import pytest as pt``) or to a name from it (``from pytest import
    mark``); none for any other node."""
    if isinstance(node, ast.Import):
        return [alias for alias in node.names if alias.name == "pytest"]
    if isinstance(node, ast.ImportFrom) and node.module == "pytest" and node.level == 0:
        return node.names
    return []


class PytestNames:
    """The names a file's imports give to pytest and to the names it exports."""

    def __init__(self, tree: ast.Module) -> None:
        self.modules: set[str] = set()
        self.attributes: dict[str, str] = {}
        for node in ast.walk(tree):
            for alias in pytest_aliases(node):
                if alias.name == "*":
                    raise CodemodError(f"line {alias.lineno}: `from pytest import *` hides which names are pytest's")
                if isinstance(node, ast.Import):
                    self.modules.add(alias.asname or alias.name)
                else:
                    self.attributes[alias.asname or alias.name] = alias.name

    def spells(self, node: ast.AST, attribute: str) -> bool:
        """Whether ``node`` is ``pytest.<attribute>`` under one of the file's names."""
        if isinstance(node, ast.Name):
            return self.attributes.get(node.id) == attribute
        return (
            isinstance(node, ast.Attribute)
            and node.attr == attribute
            and isinstance(node.value, ast.Name)
            and node.value.id in self.modules
        )


class Planner(ast.NodeVisitor):
    """Walks one file and plans the removal of every handled use of a dropped label."""

    def __init__(self, source: Source, names: PytestNames) -> None:
        self.source = source
        self.names = names
        self.removals: list[Removal] = []
        self.edits: list[Edit] = []

    def is_mark(self, node: ast.AST) -> bool:
        """Whether ``node`` is ``pytest.mark.<name>`` under one of the file's names."""
        return isinstance(node, ast.Attribute) and self.names.spells(node.value, "mark")

    def is_dropped_mark(self, node: ast.AST) -> bool:
        """Whether ``node`` is ``pytest.mark.<label>`` with a dropped label."""
        return isinstance(node, ast.Attribute) and node.attr in DROP and self.is_mark(node)

    def dropped_entries(self, entries: list[ast.expr]) -> list[tuple[ast.expr, str]]:
        """The entries that apply a dropped label, ``pytest.mark.<label>`` or ``pytest.mark.<label>(...)``, with
        it."""
        found = []
        for entry in entries:
            mark = entry.func if isinstance(entry, ast.Call) else entry
            if isinstance(mark, ast.Attribute) and self.is_dropped_mark(mark):
                found.append((entry, mark.attr))
        return found

    @staticmethod
    def entries(value: ast.expr) -> list[ast.expr]:
        """The marks a ``pytestmark`` or ``marks=`` value holds: a list's or tuple's elements, or the value
        itself."""
        return value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]

    def visit_Module(self, node: ast.Module) -> None:
        """Plan the module's ``pytestmark``, then the rest of the file."""
        self.plan_pytestmark(node.body)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Plan the class's decorators and its ``pytestmark``, then its body."""
        self.plan_decorators(node)
        self.plan_pytestmark(node.body)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        """Plan the function's decorators, then its body."""
        self.plan_decorators(node)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        """Plan the ``marks=`` of a ``pytest.param(...)``, then the call's arguments."""
        if self.names.spells(node.func, "param"):
            self.plan_param_marks(node)
        self.generic_visit(node)

    def plan_decorators(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        """Each decorator that applies a dropped label goes with its line."""
        for decorator, label in self.dropped_entries(node.decorator_list):
            span = self.source.whole_lines(decorator, DECORATOR_HEAD)
            self.remove(Kind.DECORATOR, decorator, node.decorator_list, (label,), [(*span, b"")])

    def plan_pytestmark(self, body: list[ast.stmt]) -> None:
        """A body's ``pytestmark = ...`` loses its dropped entries, or goes with its lines when no entry is
        left."""
        for statement in body:
            if not (
                isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and statement.targets[0].id == "pytestmark"
            ):
                continue
            entries = self.entries(statement.value)
            dropped = self.dropped_entries(entries)
            if dropped and len(dropped) == len(entries):
                span = self.source.whole_lines(statement, INDENT)
                self.remove(Kind.PYTESTMARK, statement, body, tuple(label for _, label in dropped), [(*span, b"")])
            else:
                is_tuple = isinstance(statement.value, ast.Tuple)
                self.remove_entries(Kind.PYTESTMARK_ENTRY, entries, dropped, is_tuple)

    def plan_param_marks(self, call: ast.Call) -> None:
        """A ``pytest.param(..., marks=...)`` loses its dropped entries, or the argument when no entry is left."""
        for keyword in call.keywords:
            if keyword.arg != "marks":
                continue
            entries = self.entries(keyword.value)
            dropped = self.dropped_entries(entries)
            if dropped and len(dropped) == len(entries):
                arguments: list[ast.expr | ast.keyword] = [*call.args, *call.keywords]
                arguments.sort(key=lambda item: (item.lineno, item.col_offset))
                edits = self.source.sequence_edits(arguments, {id(keyword)})
                self.remove(Kind.MARKS, keyword, call.keywords, tuple(label for _, label in dropped), edits)
            else:
                self.remove_entries(Kind.MARKS_ENTRY, entries, dropped, isinstance(keyword.value, ast.Tuple))

    def remove_entries(
        self, kind: Kind, entries: list[ast.expr], dropped: list[tuple[ast.expr, str]], is_tuple: bool
    ) -> None:
        """Each dropped entry leaves ``entries``, the elements of a list or tuple that keeps at least one of
        them."""
        if dropped:
            self.edits.extend(self.source.sequence_edits(entries, {id(entry) for entry, _ in dropped}, is_tuple))
        for entry, label in dropped:
            self.remove(kind, entry, entries, (label,), [])

    def plan_orphaned_imports(self, tree: ast.Module) -> None:
        """A module-level import of pytest, or of names from it, loses each name whose every use is among the
        planned removals; it goes with its lines when no name is left. A name the file never used is not
        touched."""
        removed = self.covered()
        uses: dict[str, list[ast.Name]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                uses.setdefault(node.id, []).append(node)
        for statement in tree.body:
            orphans = [
                alias
                for alias in pytest_aliases(statement)
                if (found := uses.get(alias.asname or alias.name)) and all(id(use) in removed for use in found)
            ]
            if not isinstance(statement, (ast.Import, ast.ImportFrom)) or not orphans:
                continue
            if len(orphans) == len(statement.names):
                span = self.source.whole_lines(statement, INDENT)
                self.remove(Kind.IMPORT, statement, tree.body, (), [(*span, b"")])
                continue
            self.edits.extend(self.source.sequence_edits(statement.names, {id(alias) for alias in orphans}))
            for alias in orphans:
                self.remove(Kind.IMPORT, alias, statement.names, (), [])

    def remove(self, kind: Kind, node: Any, owner: list[Any], labels: tuple[str, ...], edits: list[Edit]) -> None:
        """Record one node removal and the edits that take it out."""
        self.removals.append(Removal(kind, labels, node.lineno, self.source.text(node), node, owner))
        self.edits.extend(edits)

    def covered(self) -> set[int]:
        """The ids of every node inside a planned removal."""
        return {id(node) for removal in self.removals for node in ast.walk(removal.node)}

    def unhandled(self, tree: ast.Module) -> list[tuple[int, str]]:
        """Every dropped ``pytest.mark.<label>`` that no planned removal takes out, as line and source text."""
        covered = self.covered()
        return [
            (node.lineno, self.source.text(node))
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and self.is_dropped_mark(node) and id(node) not in covered
        ]

    def unregistered(self, tree: ast.Module, registered: frozenset[str]) -> list[tuple[int, str]]:
        """Every kept ``pytest.mark.<name>`` that pytest.ini does not register and pytest does not provide."""
        return [
            (node.lineno, self.source.text(node))
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and self.is_mark(node)
            and node.attr not in DROP | registered | PYTEST_MARKERS
        ]


def registered_markers(ini: Path) -> frozenset[str]:
    """The marker names ``ini`` registers, read as pytest reads them: iniconfig, then one name per non-empty line,
    cut at the first ``:`` and ``(`` (as _pytest/mark/structures.py, MarkGenerator.__getattr__, does)."""
    value = iniconfig.IniConfig(str(ini)).sections.get("pytest", {}).get("markers", "")
    lines = (line.strip() for line in value.split("\n"))
    return frozenset(line.split(":")[0].split("(")[0].strip() for line in lines if line)


def own_folder_under(root: Path) -> Path | None:
    """This script's folder when it lies strictly under ``root``, as it does once installed in tools/migrate."""
    return OWN_FOLDER if OWN_FOLDER != root and OWN_FOLDER.is_relative_to(root) else None


def python_files(root: Path) -> list[Path]:
    """The Python files under ``root`` in sorted order, hidden folders, ``__pycache__`` and this script's own
    folder skipped."""
    own = own_folder_under(root)
    found: list[Path] = []
    for folder, subfolders, files in os.walk(root):
        subfolders[:] = [
            name
            for name in subfolders
            if not name.startswith(".") and name != "__pycache__" and Path(folder, name).resolve() != own
        ]
        found.extend(Path(folder, name) for name in files if name.endswith(".py"))
    return sorted(found)


def plan_file(name: str, data: bytes, registered: frozenset[str]) -> FilePlan:
    """Plan the removals of one file's source ``data``."""
    tree = ast.parse(data, filename=name)
    source = Source(data)
    planner = Planner(source, PytestNames(tree))
    planner.visit(tree)
    planner.plan_orphaned_imports(tree)
    unhandled, unregistered = planner.unhandled(tree), planner.unregistered(tree, registered)
    return FilePlan(name, data, tree, planner.removals, planner.edits, unhandled, unregistered)


# ---------------------------------------------------------------------------------------------------------------
# Applying a plan, and its self-check
# ---------------------------------------------------------------------------------------------------------------


def applied(data: bytes, edits: list[Edit]) -> bytes:
    """``data`` with the ``edits`` applied, which must not overlap."""
    pieces = []
    cursor = 0
    for start, end, replacement in sorted(edits, key=lambda edit: (edit[0], edit[1])):
        if start < cursor or end < start:
            raise CodemodError(f"two planned edits overlap at byte {start}")
        pieces += [data[cursor:start], replacement]
        cursor = end
    pieces.append(data[cursor:])
    return b"".join(pieces)


def without_nodes(plan: FilePlan) -> ast.Module:
    """The plan's tree with every planned node taken out of its owner list. It edits ``plan.tree`` in place."""
    for removal in plan.removals:
        removal.owner[:] = [node for node in removal.owner if node is not removal.node]
    return plan.tree


def first_difference(expected: Any, actual: Any, line: int) -> int | None:
    """The line, in the old file, of the first node where two trees differ, or None when they are equal."""
    if not isinstance(expected, ast.AST) or not isinstance(actual, ast.AST):
        return None if expected == actual else line
    line = getattr(expected, "lineno", line)
    if type(expected) is not type(actual):
        return line
    for name, value in ast.iter_fields(expected):
        other = getattr(actual, name, None)
        if not isinstance(value, list) or not isinstance(other, list):
            found = first_difference(value, other, line)
        else:
            pairs = itertools.zip_longest(value, other)
            found = next((hit for a, b in pairs if (hit := first_difference(a, b, line)) is not None), None)
        if found is not None:
            return found
    return None


def checked(plan: FilePlan, data: bytes, expected: str, registered: frozenset[str]) -> None:
    """The self-check of one candidate text: it parses to the expected tree, and a second plan of it removes
    nothing."""
    try:
        actual = ast.parse(data, filename=plan.name)
    except SyntaxError as error:
        raise CodemodError(f"self-check: the edited file does not parse (line {error.lineno}: {error.msg})") from None
    if ast.dump(actual) != expected:
        line = first_difference(without_nodes(plan), actual, 1)
        raise CodemodError(f"self-check: line {line}: the edited file's AST is not the old AST minus the removals")
    if plan_file(plan.name, data, registered).removals:
        raise CodemodError("self-check: planning the edited file again still finds something to remove")


def finished(plan: FilePlan, registered: frozenset[str]) -> Change:
    """The file with the plan applied and, when it was Black-clean before, formatted; checked before and after
    Black. It consumes ``plan.tree``."""
    if b"\r" in plan.data:
        raise CodemodError("has carriage returns, which this script does not keep byte for byte through Black")
    edited = applied(plan.data, plan.edits)
    expected = ast.dump(without_nodes(plan))
    checked(plan, edited, expected, registered)
    old_text, edited_text = plan.data.decode(), edited.decode()
    if not is_black_clean(old_text):
        return Change(plan, plan.data, edited, formatted=False)
    formatted = black.format_str(edited_text, mode=BLACK_MODE)
    check_black_confined(old_text, edited_text, formatted)
    checked(plan, formatted.encode(), expected, registered)
    return Change(plan, plan.data, formatted.encode(), formatted=True)


def is_black_clean(text: str) -> bool:
    """Whether Black, with the repository's options, leaves ``text`` as it is; fail when Black cannot parse it."""
    try:
        return black.format_str(text, mode=BLACK_MODE) == text
    except black.InvalidInput as error:
        raise CodemodError(f"Black cannot parse this file: {error}") from None


def split_lines(text: str) -> list[str]:
    """Split ``text`` at '\\n' only, as the tokenizer counts lines, keeping the line ends."""
    return io.StringIO(text, newline="\n").readlines()


def logical_lines(text: str) -> list[range]:
    """The 0-based line ranges of the logical lines of ``text`` (a bracketed statement head counts as one)."""
    spans: list[range] = []
    first = None
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in SKIPPED_TOKENS:
            continue
        first = token.start[0] if first is None else first
        if token.type == tokenize.NEWLINE:
            spans.append(range(first - 1, token.start[0]))
            first = None
    return spans


def edited_lines(original: str, edited: str) -> set[int]:
    """The 0-based lines of ``edited`` inside the logical lines that the edits touched (an edit that removed lines
    touches the lines on both sides of the gap)."""
    touched: set[int] = set()
    matcher = difflib.SequenceMatcher(None, split_lines(original), split_lines(edited), autojunk=False)
    for tag, _, _, first, last in matcher.get_opcodes():
        if tag != "equal":
            touched.update(range(first, last) if last > first else (first - 1, first))
    return {line for span in logical_lines(edited) if touched.intersection(span) for line in span}


def check_black_confined(original: str, edited: str, formatted: str) -> None:
    """Fail unless Black changed only blank lines and the logical lines the edits touched (as strip_perf.py
    checks its own output)."""
    middle, after = split_lines(edited), split_lines(formatted)
    allowed = edited_lines(original, edited)
    matcher = difflib.SequenceMatcher(None, middle, after, autojunk=False)
    for tag, first, last, new_first, new_last in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            stray = any(line.strip() for line in after[new_first:new_last]) and not {first - 1, first} & allowed
        else:
            stray = any(middle[line].strip() and line not in allowed for line in range(first, last))
        if stray:
            raise CodemodError(f"self-check: line {first + 1}: Black reformatted code the edits did not touch")


# ---------------------------------------------------------------------------------------------------------------
# A run over ROOT
# ---------------------------------------------------------------------------------------------------------------


def diff(change: Change) -> Iterator[str]:
    """The unified diff of a change, with three lines of context. difflib's junk heuristic is off: it misaligns the
    many identical blank and bracket lines of a long file."""
    old, new = split_lines(change.old.decode()), split_lines(change.new.decode())
    name = change.plan.name
    yield f"--- a/{name}\n+++ b/{name}\n"
    for group in difflib.SequenceMatcher(None, old, new, autojunk=False).get_grouped_opcodes(3):
        (_, first, _, new_first, _), (_, _, last, _, new_last) = group[0], group[-1]
        yield f"@@ -{hunk_range(first, last)} +{hunk_range(new_first, new_last)} @@\n"
        for tag, start, stop, new_start, new_stop in group:
            if tag == "equal":
                yield from (f" {line}" for line in old[start:stop])
            else:
                yield from (f"-{line}" for line in old[start:stop])
                yield from (f"+{line}" for line in new[new_start:new_stop])


def hunk_range(start: int, stop: int) -> str:
    """A unified-diff range of the 0-based lines ``[start, stop)``: 1-based start and length, where an empty range
    names the line before it."""
    length = stop - start
    return f"{start + 1 if length else start},{length}"


def describe(plan: FilePlan) -> list[str]:
    """One summary line for the file, then one line per removal that is not a decorator line, showing its text."""
    counts = Counter(removal.kind for removal in plan.removals)
    summary = ", ".join(f"{kind.value} {counts[kind]}" for kind in Kind if counts[kind])
    details = [
        f"  line {removal.line} ({removal.kind.value}): {' '.join(removal.text.split())}"
        for removal in plan.removals
        if removal.kind is not Kind.DECORATOR
    ]
    return [f"{plan.name}: {summary}", *details]


def totals(changes: list[Change], file_count: int) -> list[str]:
    """The removals counted by label and by kind over every file, and the changed files Black did not format."""
    removals = [removal for change in changes for removal in change.plan.removals]
    labels = Counter(label for removal in removals for label in removal.labels)
    kinds = Counter(removal.kind for removal in removals)
    by_label = ", ".join(f"{label}:{count}" for label, count in sorted(labels.items(), key=lambda kv: (-kv[1], kv[0])))
    unformatted = [change.plan.name for change in changes if not change.formatted]
    return [
        *textwrap.wrap(f"By label: {by_label or '(none)'}", width=120, subsequent_indent="  "),
        f"Total, in {len(changes)} of {file_count} files:",
        *(f"  {kind.value}: {kinds[kind]}" for kind in Kind),
        f"Changed files left as edited (not Black-clean before): {len(unformatted)}",
        *(f"  {name}" for name in unformatted),
    ]


def file_problems(plan: FilePlan) -> list[str]:
    """The uses of one file that stop the run: dropped labels left for a person, and unregistered markers."""
    return [
        *(
            f"{plan.name}:{line}: {text} is not a decorator, a pytestmark entry or a marks= entry; edit it by hand"
            for line, text in plan.unhandled
        ),
        *(
            f"{plan.name}:{line}: {text} is not registered in pytest.ini and is not one of pytest's own markers, so "
            "--strict-markers rejects it"
            for line, text in plan.unregistered
        ),
    ]


def plan_all(root: Path, files: list[Path], registered: frozenset[str]) -> tuple[list[Change], list[str]]:
    """Plan and check every file; return the changes and the problems that stop the run."""
    changes: list[Change] = []
    problems: list[str] = []
    for path in files:
        name = path.relative_to(root).as_posix()
        try:
            plan = plan_file(name, path.read_bytes(), registered)
            problems.extend(file_problems(plan))
            if plan.removals:
                changes.append(finished(plan, registered))
        except (SyntaxError, UnicodeDecodeError, CodemodError) as error:
            problems.append(f"{name}: {error}")
    return changes, problems


def run(root: Path, write: bool) -> int:
    """Plan every file under ``root``, check every edit, print the diffs (dry run) and the plan, and write it when
    asked and when nothing failed. Return the exit status."""
    ini = root / "pytest.ini"
    if not ini.is_file():
        print(f"strip_markers: {ini} not found; ROOT must be the folder that holds pytest.ini", file=sys.stderr)
        return 2
    files = python_files(root)
    changes, problems = plan_all(root, files, registered_markers(ini))
    if not write:
        for change in changes:
            sys.stdout.writelines(diff(change))
    print(textwrap.fill(f"DROP ({len(DROP)}): {', '.join(sorted(DROP))}", width=120, subsequent_indent="  "))
    print("\n".join([line for change in changes for line in describe(change.plan)] + totals(changes, len(files))))
    sys.stdout.flush()
    if problems:
        print("\n".join(["strip_markers: FAILED, nothing written:", *problems]), file=sys.stderr)
        return 2
    if not changes:
        print("Nothing to drop.")
        return 0
    if not write:
        print(f"Dry run: {len(changes)} files would change. Run again with --write to apply.")
        return 1
    for change in changes:
        (root / change.plan.name).write_bytes(change.new)
    print(f"Wrote {len(changes)} files.")
    return 0


def dirty_tree(root: Path) -> str | None:
    """Why ``--write`` must not run on ``root``, or None. git must report no unstaged change and no untracked file
    under ``root`` outside this script's own folder, so that ``git diff`` shows exactly this run's edits; staged
    changes are fine."""
    pathspec = ["."]
    own = own_folder_under(root)
    if own is not None:
        pathspec.append(f":(exclude){own.relative_to(root).as_posix()}")
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", *pathspec],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )
    if status.returncode != 0:
        return f"--write needs ROOT inside a git work tree: {status.stderr.strip()}"
    unstaged = [line for line in status.stdout.splitlines() if line[1] != " "]
    if unstaged:
        return "--write needs every change under ROOT staged or committed; git status shows:\n" + "\n".join(unstaged)
    return None


# ---------------------------------------------------------------------------------------------------------------
# Self-test
# ---------------------------------------------------------------------------------------------------------------

GIT_PROBE = "import pytest\n\n\n@pytest.mark.correctness\ndef test_g():\n    assert True\n"
GIT_PROBE_AFTER = "def test_g():\n    assert True\n"
GIT_PROBE_INI = "[pytest]\nmarkers =\n    large_scale: the scale tests\n"


def captured(function: Callable[..., int], *arguments: object) -> tuple[int, str, str]:
    """Call ``function`` with its output captured; return its exit status, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = function(*arguments)
    return status, out.getvalue(), err.getvalue()


def materialize(case: Path, root: Path) -> dict[str, bytes]:
    """Copy a probe's input files into ``root``, ``X.before`` as ``X``; return each file's bytes by name."""
    files = {}
    for path in sorted(case.iterdir()):
        if path.name == "expect.json" or path.suffix == ".after":
            continue
        name = path.name.removesuffix(".before")
        files[name] = path.read_bytes()
        (root / name).write_bytes(files[name])
    return files


def missing_text(output: str, expected: Sequence[str], stream: str) -> str | None:
    """The first expected text that ``output`` lacks, as a problem, or None."""
    absent = next((text for text in expected if text not in output), None)
    return None if absent is None else f"{stream} lacks {absent!r}; it was:\n{output}"


def probe_problem(case: Path) -> str | None:
    """Run one probe folder and compare with its expectation; return what went wrong, or None."""
    expect = json.loads((case / "expect.json").read_text())
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        files = materialize(case, root)
        status, out, err = captured(run, root, False)
        if status != expect["exit"]:
            return f"dry run exited {status}, expected {expect['exit']}:\n{err or out}"
        problem = missing_text(out, expect.get("stdout", []), "stdout") or missing_text(
            err, expect.get("stderr", []), "stderr"
        )
        if problem:
            return problem
        if status == 1:
            problem = written_problem(case, root, files)
        unchanged = {name for name in files if not (case / f"{name}.after").exists()}
        changed = sorted(name for name in unchanged if (root / name).read_bytes() != files[name])
        return problem or (f"files changed that should not: {', '.join(changed)}" if changed else None)


def written_problem(case: Path, root: Path, files: dict[str, bytes]) -> str | None:
    """After a dry run with changes: --write must give every ``X.after``, and a second run nothing to do."""
    status, out, err = captured(run, root, True)
    if status != 0:
        return f"--write exited {status}:\n{err or out}"
    for name in files:
        after = case / f"{name}.after"
        if after.exists() and (root / name).read_bytes() != after.read_bytes():
            return f"{name} differs from {after.name}:\n{(root / name).read_text()}"
    status, out, err = captured(run, root, False)
    return None if status == 0 else f"a second run exited {status}:\n{err or out}"


def git(root: Path, *arguments: str) -> None:
    """Run git in ``root`` with no user or system configuration, failing loudly."""
    configuration = ["-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *configuration, *arguments], cwd=root, check=True, capture_output=True, env=git_env())


def git_env() -> dict[str, str]:
    """The environment of the self-test's git commands: no user or system configuration."""
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def committed_repository(folder: Path, root: Path) -> None:
    """Make ``folder`` a git repository whose one commit holds ``root`` with ``GIT_PROBE`` and a pytest.ini."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "test_g.py").write_text(GIT_PROBE)
    (root / "pytest.ini").write_text(GIT_PROBE_INI)
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "probe")


def first_difference_problem() -> str | None:
    """The self-check's message must name the first line where the edited tree differs from the planned one."""
    planned, edited = ast.parse("a = 1\nb = 2\nc = 3\n"), ast.parse("a = 1\nb = 2\nc = 4\n")
    found = first_difference(planned, edited, 1), first_difference(planned, planned, 1)
    return None if found == (3, None) else f"expected lines (3, None), got {found}"


def carriage_return_problem() -> str | None:
    """A file with carriage returns that the plan would change must stop the run."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        (root / "test_g.py").write_bytes(GIT_PROBE.replace("\n", "\r\n").encode())
        (root / "pytest.ini").write_text(GIT_PROBE_INI)
        status, out, err = captured(run, root, False)
        if status == 2 and "test_g.py: has carriage returns" in err:
            return None
        return f"expected exit 2 for carriage returns, got {status}:\n{err or out}"


def dirty_tree_problem() -> str | None:
    """--write must refuse a tree with an untracked file and write nothing."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        committed_repository(root, root)
        (root / "notes.txt").write_text("untracked\n")
        status, out, err = captured(main, [str(root), "--write"])
        if status != 2 or "staged or committed" not in err:
            return f"expected exit 2 for an untracked file, got {status}:\n{err or out}"
        return None if (root / "test_g.py").read_text() == GIT_PROBE else "a dirty tree was written"


def staged_tree_problem() -> str | None:
    """--write must accept a tree whose only change is staged, as an earlier step leaves it, and rewrite it."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        committed_repository(root, root)
        (root / "notes.txt").write_text("staged\n")
        git(root, "add", "notes.txt")
        status, out, err = captured(main, [str(root), "--write"])
        if status != 0:
            return f"expected exit 0 with a staged change, got {status}:\n{err or out}"
        return None if (root / "test_g.py").read_text() == GIT_PROBE_AFTER else "test_g.py was not rewritten"


def installed_problem() -> str | None:
    """Run from ROOT/tools/migrate as an untracked file, the script must skip its own folder, in the scan and in
    the clean-tree check, and rewrite the rest."""
    with tempfile.TemporaryDirectory() as temporary:
        repository = Path(temporary).resolve()
        root = repository / "test" / "decide"
        committed_repository(repository, root)
        installed = root / "tools" / "migrate" / Path(__file__).name
        installed.parent.mkdir(parents=True)
        shutil.copyfile(__file__, installed)
        (installed.parent / "test_mark_in_own_folder.py").write_text(GIT_PROBE)
        command = [sys.executable, "-B", str(installed), str(root), "--write"]
        completed = subprocess.run(command, capture_output=True, text=True, check=False, env=git_env())
        if completed.returncode != 0:
            return f"the installed copy exited {completed.returncode}:\n{completed.stderr or completed.stdout}"
        if (root / "test_g.py").read_text() != GIT_PROBE_AFTER:
            return f"test_g.py was not rewritten as expected:\n{(root / 'test_g.py').read_text()}"
        return None if "in 1 of 1 files" in completed.stdout else f"unexpected scan:\n{completed.stdout}"


def self_test(folder: Path) -> int:
    """Run every probe in ``folder``, the check of the self-check's message, the carriage-return check and the
    three git checks; print one line each; return 0 when all pass."""
    if not folder.is_dir():
        print(f"strip_markers: the probe folder {folder} does not exist", file=sys.stderr)
        return 1
    checks: list[tuple[str, Callable[[], str | None]]] = [
        (case.name, functools.partial(probe_problem, case)) for case in sorted(folder.iterdir()) if case.is_dir()
    ]
    checks += [("self-check: names the first line that differs", first_difference_problem)]
    checks += [("carriage returns stop the run", carriage_return_problem)]
    checks += [("git: --write refuses an untracked file", dirty_tree_problem)]
    checks += [("git: --write accepts a staged change", staged_tree_problem)]
    checks += [("git: run from ROOT/tools/migrate", installed_problem)]
    failed = 0
    for name, check in checks:
        problem = check()
        failed += problem is not None
        print(f"ok    {name}" if problem is None else f"FAIL  {name}: {problem}")
    print(f"strip_markers self-test: {len(checks) - failed} of {len(checks)} passed")
    return 1 if failed else 0


# ---------------------------------------------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------------------------------------------


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """The command line: ROOT and --write, or --self-test."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", metavar="ROOT", type=Path, nargs="?", help="the folder that holds pytest.ini")
    parser.add_argument("--write", action="store_true", help="edit the files (default: print the diffs and the plan)")
    parser.add_argument(
        "--self-test",
        type=Path,
        nargs="?",
        const=OWN_FOLDER / "probes" / "strip_markers",
        metavar="DIR",
        help="run the probes in DIR (default: probes/strip_markers beside this file)",
    )
    args = parser.parse_args(argv)
    if args.self_test is not None and (args.root is not None or args.write):
        parser.error("--self-test takes no ROOT and no --write")
    if args.self_test is None and args.root is None:
        parser.error("ROOT is required")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Run the script or its self-test; return the exit status."""
    args = parse_args(argv)
    if args.self_test is not None:
        return self_test(args.self_test.resolve())
    root = args.root.resolve()
    problem = dirty_tree(root) if args.write else None
    if problem is not None:
        print(f"strip_markers: {problem}\nstrip_markers: nothing was written", file=sys.stderr)
        return 2
    return run(root, args.write)


if __name__ == "__main__":
    sys.exit(main())
