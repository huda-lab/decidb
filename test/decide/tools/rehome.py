"""Re-home the DECIDE tests: move every file of test/decide/tests/ into its folder under test/decide/suites/.

Phase 3 of the test-suite redesign (context/docs/testing/redesign.md § Phases; TEST-19 in
context/docs/testing/todo.md). The script reads a map of every file to move or delete, ``rehome_map.json``, and the
reviewed hand edits, ``rehome_edits.patch``, both beside it. It plans the whole change in memory, checks it, prints
it, and writes it only with ``--write``. It keeps no record of having run: it reads the map and the tree on each run,
so on a newer master it plans the move again, and on its own result it finds nothing to do.

Usage, from the repository root, with the test environment's Python (it provides Black)::

    test/decide/.venv/bin/python -B test/decide/tools/rehome.py            # dry run: the report and a unified diff
    test/decide/.venv/bin/python -B test/decide/tools/rehome.py --write    # apply it, then stage the paths it wrote

``--repo DIR``, ``--map FILE`` and ``--patch FILE`` (hidden, for the script's tests) name another repository, map or
patch. Exit status: 0 nothing is left to change, or ``--write`` wrote the changes; 1 a dry run found changes; 2 a
refusal, one plain sentence that names the file and line, and then nothing is written.

The map holds what is specific to the repository: ``format`` (1); ``root``, the suite's folder, and ``old`` and
``new``, the old and the new test folder under it; ``files``, each tracked file of ``old`` and each forwarding module
outside it, keyed by its path from ``root``, to its destination or to null (deleted); ``packages``, the docstring of
each folder from ``new`` down; ``removed_tests``, the node ids the patch deletes; ``new_tests`` and ``same``, which the
gate reads; ``history``, the passages the citation pass leaves as written (``file``, and ``start`` and ``end`` line
prefixes: a passage runs from its start line to the line before its end line); and ``scope``: ``write`` (what the
script may write), ``cite`` (the files it rewrites), ``report_only`` (the files whose citations it lists) and ``never``
(what it never reads). A scope entry without a wildcard names a file or a folder and everything under it; ``*``
matches inside one name, ``**/`` any run of folders and ``**`` anything, as in git's glob pathspecs.

Validation, before any plan (each refusal exits 2):

- V1 map: a format other than 1; a missing section; a path that is not a plain path from ``root``; a destination
  outside ``new`` or not a ``.py`` file.
- V2 coverage: a tracked file of ``old`` that ``files`` leaves out; before the move, a row naming no tracked file.
- V3 destinations: two rows with one destination; before the move, a destination that exists.
- V4 collection: a row that changes whether pytest collects the file (``test_*.py`` or ``*_test.py`` on one side
  only); a destination named ``conftest.py``.
- V5 packages: a folder from ``new`` down to a destination without a ``packages`` entry, or an entry for no such
  folder.
- V6 forwarders: a deleted row that is not an alias forwarder (a docstring, ``from M import X`` and
  ``sys.modules[__name__] = X``, with X a module file under ``root``), nor a name forwarder (it sets
  ``sys.modules[__name__].__class__``, and its module-level ``from M import a [as b]`` give the table of the names it
  offers), nor a package file holding nothing or a docstring alone. A deleted row is read from the index; once the
  move deleted it, from HEAD, or from the commit before the one that deleted it.
- V7 patch: a hunk in a path outside ``write``, or in a ``never`` or ``report_only`` path; a patch that
  ``git apply --cached`` cannot apply to a temporary index read from HEAD, or that creates or deletes a file.
- V8 history: a marker not found, found twice, or an end above its start.
- V9 removals: the patch removing a test that ``removed_tests`` does not name, keeping one it names, or adding one.
- V10 clean: before the move, ``git status`` printing anything under ``write``; after it, an unstaged change or an
  untracked file there (the staged move is what a dry run after ``--write`` checks). Changes outside ``write`` are
  accepted.

States, from the index: before the move ``new`` is absent and every row is pending; after it ``new`` is present and
each row is moved or pending, and the plan has no patch: it moves the pending rows, runs the import and citation
passes over the whole scope and adds the missing package files. Refused: a row with both its files or neither, and
``new`` present while every row is pending.

The plan is made in memory from the index's blobs; the working tree and the index are untouched until ``--write``:

- P2 hand edits: before the move, the patch applied, all or nothing, to a temporary index read from HEAD; the files it
  changes are read from there.
- P3 imports, in every ``.py`` file of ``cite``, at any depth: ``from M import ...`` of a moved module or an alias
  forwarder (absolute, or relative of level 1) gets the new module name, and every other byte stays;
  ``from P import X [as Y]`` of a moved module or forwarder ``P.X`` becomes ``from <parent> import <last> as Y``
  (``as`` left out when Y is the last name); ``from <name forwarder> import ...`` becomes one statement per module
  that holds the names, in order of first appearance, each name keeping the name it binds. Refused: ``import`` of an
  old module; a relative import of level 2 or more of one; a name the forwarder lacks; a module of an old package
  that the map does not name; a statement whose names change that holds a comment or shares its line.
- P4 paths, in a moved file: ``Path(__file__).resolve().parents[N]`` gets N plus the file's change in depth. Refused:
  an N that names a folder below ``root``, and any other use of the file's own ``__file__``.
- P5 citations: in ``.py`` files only comments and docstrings, elsewhere the whole text; never inside a history
  passage or a ``-k`` argument. Forms, none inside a longer name or path: ``root/old/x.py``; ``old/x.py``; ``x.py``,
  the base name of a row of ``old`` (each of the three keeps a ``::node`` after it, and maps a ``:N[-M]`` after it
  through the cited file's line map); a row outside ``old`` by its path (``solver/types.py``, with or without
  ``root/``); a dotted module (``tests._x``, ``solver.types``); ``stem.attr`` and the bare stem of a row of ``old``;
  and the folder ``root/old/``. A deleted alias forwarder's new name is its kit module. Refused: a name forwarder's
  file; a folder the move empties (not followed by a letter, digit or ``_``); a ``.py`` glob over test files, or any
  ``.py`` glob in ``old/``; a file of ``root/old/`` that no row names; a ``-k`` argument that names a renamed file; a
  line citation of a deleted module, or of lines the plan does not keep one to one; a heading the pass rewrites while
  a link targets its anchor. In ``report_only`` files the pass lists what it would rewrite or refuse, and writes
  nothing.
- P6 Black: a changed ``.py`` file must be Black-clean before; it is formatted with line length 120 and no string
  normalization, and Black may change only the logical lines the passes edited.
- P7 packages: each folder of ``packages`` without an ``__init__.py`` gets one holding its docstring: one line when it
  fits in 120 columns, else wrapped with the closing quotes on a line of their own.
- P8 self-checks: S1 each moved or edited ``.py`` file has the syntax tree of its patched text but for imports
  (compared by the names they bind), docstrings and the ``parents[N]`` integers; S2 a plan of the planned tree finds
  no old import and no citation form; S3 it finds nothing else to do; S4 every planned ``.py`` file compiles.
- P9 the report: the counts, a unified diff of every change (dry run), each citation rewrite as
  ``file:line: before → after``, the lines the plan pushes past 120 columns (table rows apart), and what the
  ``report_only`` files cite.

``--write``: W1 ``git mv`` each moved file; W2 write each planned text and W3 each package file; W4 ``git rm`` each
deleted row; W5 delete the ``__pycache__`` folders of the rows' old folders, and those folders once empty; W6
``git add`` exactly the paths written; W7 print the next steps. A failure prints the commands that restore the paths
the script writes, and runs none of them.
"""

from __future__ import annotations

import argparse
import ast
import bisect
import dataclasses
import difflib
import fnmatch
import importlib.util
import io
import itertools
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import tokenize
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import black

HERE = Path(__file__).resolve().parent
BLACK_MODE = black.Mode(line_length=120, string_normalization=False)
WIDTH = 120
SECTIONS = ("format", "root", "old", "new", "files", "packages", "removed_tests")
SECTIONS += ("new_tests", "same", "history", "scope")
SCOPES = ("write", "cite", "report_only", "never")
COLLECTED = ("test_*.py", "*_test.py")
DOCSTRING_OWNERS = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
OWN_PARENTS = ("Path(__file__).resolve().parents", "pathlib.Path(__file__).resolve().parents")
K_ARGUMENT = re.compile(r"-k\s+(\"[^\"]*\"|'[^']*'|[^\s`]+)")
NAME_END = r"(?![\w-]|[./]\w)"
"""Where a cited name ends: before no letter, digit, ``_`` or ``-``, and no ``.`` or ``/`` that one follows (an
extension, an attribute, a deeper path). It is the right edge of the forms' ``(?<![\\w./-])``: a name inside a longer
one never matches, and the period that ends a sentence is not part of the name."""
LINE_SUFFIX = re.compile(r":(\d+)(?:-(\d+))?")
LINK = re.compile(r"\]\(([^)\s#]*)#([^)\s]+)\)")
HEADING = re.compile(r"#{1,6}[ \t]")
PATCHED_FILE = re.compile(r"^diff --git a/(\S+) b/\S+$", re.MULTILINE)
HUNK = re.compile(r"^@@ ", re.MULTILINE)
FILE_FORMS = ("full", "old_file", "outside", "base")
REFUSED_FORMS = {
    "glob": "names test files by the glob {text}, which has no single home after the move",
    "unknown": "cites {text}, a file of the old folder that the map does not name",
    "name_file": "cites {text}, whose names the move spreads over several modules",
    "emptied_folder": "cites the folder {text}, which the move deletes",
}

Edit = tuple[int, int, str]
"""The text that replaces the characters [start, end) of a file."""


class Refused(Exception):
    """The run stops and writes nothing: one plain sentence per refusal, each naming its file and line."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


def check(problems: list[str]) -> None:
    """Stop the run when there are ``problems``."""
    if problems:
        raise Refused(problems)


# ---------------------------------------------------------------------------------------------------------------------
# The map (V1) and its scope
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    """The map, checked by V1. Paths of ``files``, ``same``, ``new_tests`` and ``packages`` are from ``root``."""

    root: str
    old: str
    new: str
    files: dict[str, str | None]
    packages: dict[str, str]
    removed_tests: list[str]
    new_tests: list[str]
    same: list[str]
    history: list[dict[str, str]]
    scope: dict[str, list[str]]

    def full(self, path: str) -> str:
        """A path from ``root`` as a path from the repository root."""
        return f"{self.root}/{path}"

    def key(self, path: str) -> str | None:
        """A path from the repository root as a path from ``root``, or None for a path outside ``root``."""
        return path[len(self.root) + 1 :] if path.startswith(self.root + "/") else None


def is_plain(path: str) -> bool:
    """Whether ``path`` is a relative path in normal form that stays inside its folder."""
    return path == posixpath.normpath(path) and not path.startswith(("/", "..")) and path != "."


def is_destination(path: str, new: str) -> bool:
    """Whether ``path`` may receive a file: a plain path of a ``.py`` file under ``new``."""
    return is_plain(path) and path.startswith(new + "/") and path.endswith(".py")


def map_problems(data: object) -> list[str]:
    """V1: the format, every section, and the shape of every path the map names."""
    found = data.get("format") if isinstance(data, dict) else None
    if found != 1:
        return [f"the map has format {found!r}, and this script reads format 1"]
    missing = [key for key in SECTIONS if key not in data]
    missing += [f"scope.{key}" for key in SCOPES if key not in data.get("scope", {})]
    if missing:
        return [f"the map lacks its section {key}" for key in missing]
    return path_problems(data)


def path_problems(data: dict) -> list[str]:
    """V1 for the paths: each a plain path from ``root``, each destination a ``.py`` file under ``new``."""
    paths = [*data["files"], *data["same"]]
    problems = [f"the map names {path!r}, which is not a plain path from root" for path in paths if not is_plain(path)]
    targets = [target for target in data["files"].values() if target is not None] + data["new_tests"]
    bad = [target for target in targets if not is_destination(target, data["new"])]
    return problems + [f"the map sends a file to {target!r}, not a .py file under {data['new']}/" for target in bad]


def load_map(path: Path) -> Config:
    """The map at ``path``, checked by V1."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise Refused([f"{path}: the map cannot be read: {error}"]) from None
    check(map_problems(data))
    return Config(**{key: data[key] for key in SECTIONS[1:]})


def glob_pattern(pattern: str) -> re.Pattern[str]:
    """A scope entry as git's glob pathspecs read it: ``**/`` any run of folders, ``**`` anything, ``*`` anything
    inside one name; an entry without a wildcard names a file or a folder and everything under it."""
    if "*" not in pattern:
        return re.compile(re.escape(pattern) + "(?:/.*)?")
    wildcards = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    parts = re.split(r"(\*\*/|\*\*|\*)", pattern)
    return re.compile("".join(wildcards.get(part, re.escape(part)) for part in parts))


class Scope:
    """The map's ``scope``: what the script writes, rewrites, lists, and never reads."""

    def __init__(self, scope: dict[str, list[str]]) -> None:
        self.patterns = {key: [glob_pattern(pattern) for pattern in scope[key]] for key in SCOPES}

    def has(self, key: str, path: str) -> bool:
        """Whether ``path``, from the repository root, is in the scope ``key``."""
        return any(pattern.fullmatch(path) for pattern in self.patterns[key])

    def kind(self, path: str) -> str | None:
        """What the passes do with ``path``: ``cite`` (rewrite), ``report_only`` (list), or None (not read)."""
        if self.has("never", path):
            return None
        if self.has("report_only", path):
            return "report_only"
        return "cite" if self.has("cite", path) else None

    def writable(self, path: str) -> bool:
        """Whether the script may write ``path``: in ``write``, and neither ``never`` nor ``report_only``."""
        return self.has("write", path) and not self.has("never", path) and not self.has("report_only", path)


# ---------------------------------------------------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------------------------------------------------


class Git:
    """git in one repository; ``index`` names another index file."""

    def __init__(self, repo: Path, index: Path | None = None) -> None:
        self.repo = repo
        self.env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
        if index is not None:
            self.env["GIT_INDEX_FILE"] = str(index)

    def run(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        """Run git; when ``check``, a failure stops the run."""
        command = ["git", *arguments]
        completed = subprocess.run(command, cwd=self.repo, capture_output=True, text=True, env=self.env, check=False)
        if check and completed.returncode != 0:
            raise Refused([f"git {' '.join(arguments)} failed: {completed.stderr.strip()}"])
        return completed

    def blobs(self) -> dict[str, str]:
        """Each path the index holds, from the repository root, with its blob."""
        records = [record.split("\t", 1) for record in self.run("ls-files", "-s", "-z").stdout.split("\0") if record]
        return {path: head.split()[1] for head, path in records}

    def contents(self, names: Sequence[str]) -> list[bytes | None]:
        """The blobs ``names`` (an id, ``HEAD:<path>``, ...) in order, None for one git does not hold."""
        request = "".join(f"{name}\n" for name in names).encode()
        command = ["git", "cat-file", "--batch"]
        out = subprocess.run(command, cwd=self.repo, input=request, capture_output=True, env=self.env).stdout
        found: list[bytes | None] = []
        cursor = 0
        for _ in names:
            header_end = out.index(b"\n", cursor)
            header = out[cursor:header_end].split()
            size = int(header[2]) if len(header) == 3 else -1
            found.append(out[header_end + 1 : header_end + 1 + size] if size >= 0 else None)
            cursor = header_end + 1 + size + 1
        return found


def decoded(path: str, data: bytes) -> str:
    """A file's bytes as text."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused([f"{path}: not UTF-8 text"]) from None


def read_texts(git: Git, blobs: dict[str, str], paths: Iterable[str]) -> dict[str, str]:
    """The text of each of ``paths`` that ``blobs`` holds."""
    wanted = sorted(path for path in paths if path in blobs)
    found = git.contents([blobs[path] for path in wanted])
    return {path: decoded(path, data) for path, data in zip(wanted, found)}


def former_text(git: Git, path: str) -> str | None:
    """A file the index no longer holds: from HEAD while its deletion is only staged, else from the commit before the
    one that deleted it."""
    commit = git.run("log", "-1", "--format=%H", "--", path).stdout.strip()
    names = [f"HEAD:{path}", f"{commit}^:{path}"]
    found = [data for data in git.contents(names) if data is not None]
    return decoded(path, found[0]) if found else None


def toplevel(folder: Path) -> Path:
    """The repository that holds ``folder``."""
    return Path(Git(folder).run("rev-parse", "--show-toplevel").stdout.strip())


# ---------------------------------------------------------------------------------------------------------------------
# States and rows (V2-V5)
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class Tree:
    """The paths the index holds, from the repository root, and the text of each file a plan reads."""

    tracked: set[str]
    texts: dict[str, str]


def is_started(config: Config, tracked: set[str]) -> bool:
    """Whether the index holds the new folder: the move is made, or begun."""
    prefix = config.full(config.new) + "/"
    return any(path.startswith(prefix) for path in tracked)


def row_states(config: Config, tracked: set[str]) -> list[tuple[str, str, bool, bool]]:
    """Each moved row: its path and its destination, from the repository root, and whether the index holds each."""
    rows = [(config.full(key), config.full(new)) for key, new in sorted(config.files.items()) if new is not None]
    return [(old, new, old in tracked, new in tracked) for old, new in rows]


def state_problems(config: Config, tracked: set[str]) -> list[str]:
    """After the move, the refusals of the state table: a row with both its files or neither, and the new folder
    present while every row is pending."""
    states = row_states(config, tracked)
    problems = [state_problem(old, new, has_old) for old, new, has_old, has_new in states if has_old == has_new]
    pending = [has_old and not has_new for _, _, has_old, has_new in states]
    if pending and all(pending):
        problems.append(f"{config.full(config.new)}/ exists while every file of the map is still to move")
    return problems


def state_problem(old: str, new: str, has_old: bool) -> str:
    """The refusal of a row whose files the index holds both of, or neither of."""
    if has_old:
        return f"{old}: it and its destination {new} both exist"
    return f"{old}: neither it nor its destination {new} exists"


def coverage_problems(config: Config, tracked: set[str], before: bool) -> list[str]:
    """V2: each tracked file of ``old`` has a row; before the move, each row names a tracked file."""
    prefix = config.full(config.old) + "/"
    left_out = [path for path in sorted(tracked) if path.startswith(prefix) and config.key(path) not in config.files]
    problems = [f"{path}: a file of {config.old}/ that the map leaves out" for path in left_out]
    untracked = [config.full(key) for key in sorted(config.files) if before and config.full(key) not in tracked]
    return problems + [f"{path}: the map names it, and git does not track it" for path in untracked]


def destination_problems(config: Config, repo: Path, before: bool) -> list[str]:
    """V3: no two rows share a destination; before the move, no destination exists."""
    seen: dict[str, str] = {}
    problems = []
    for key, new in sorted((key, new) for key, new in config.files.items() if new is not None):
        if new in seen:
            problems.append(f"{config.full(seen[new])} and {config.full(key)} both go to {config.full(new)}")
        seen[new] = key
        if before and (repo / config.full(new)).exists():
            problems.append(f"{config.full(new)}: the destination of {config.full(key)} exists before the move")
    return problems


def collected(path: str) -> bool:
    """Whether pytest collects a file of this name (its default ``python_files``)."""
    return any(fnmatch.fnmatchcase(posixpath.basename(path), pattern) for pattern in COLLECTED)


def collection_problems(config: Config) -> list[str]:
    """V4: no row changes whether pytest collects its file, and no destination is a ``conftest.py``."""
    rows = sorted((key, new) for key, new in config.files.items() if new is not None)
    problems = [
        f"{config.full(key)}: pytest collects it or {config.full(new)}, not both"
        for key, new in rows
        if collected(key) != collected(new)
    ]
    conftests = [(key, new) for key, new in rows if posixpath.basename(new) == "conftest.py"]
    return problems + [
        f"{config.full(key)}: its destination {config.full(new)} is a conftest.py" for key, new in conftests
    ]


def package_problems(config: Config) -> list[str]:
    """V5: every folder from ``new`` down to a destination has a package docstring, and every docstring a folder."""
    parents = [new.split("/")[:-1] for new in config.files.values() if new is not None]
    folders = {"/".join(parts[:depth]) for parts in parents for depth in range(1, len(parts) + 1)}
    bare = [f"{config.full(folder)}/: a folder of destinations with no package docstring" for folder in sorted(folders)]
    bare = [problem for problem, folder in zip(bare, sorted(folders)) if folder not in config.packages]
    extra = sorted(set(config.packages) - folders)
    return bare + [f"{config.full(folder)}/: a package docstring for a folder with no destination" for folder in extra]


def row_problems(config: Config, repo: Path, tracked: set[str], before: bool) -> list[str]:
    """The state table and V2-V5, the first of them that refuses."""
    checks = [
        [] if before else state_problems(config, tracked),
        coverage_problems(config, tracked, before),
        destination_problems(config, repo, before),
        collection_problems(config),
        package_problems(config),
    ]
    return next((problems for problems in checks if problems), [])


# ---------------------------------------------------------------------------------------------------------------------
# Forwarders (V6) and the tables of the passes
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class Tables:
    """What each module of the map became, for the import and citation passes."""

    modules: dict[str, str] = field(default_factory=dict)
    """Old dotted module to new: each moved file, and each alias forwarder to its kit module."""
    files: dict[str, str] = field(default_factory=dict)
    """Old file to new, from ``root``: each moved file, and each alias forwarder to its kit module's file."""
    names: dict[str, dict[str, tuple[str, str]]] = field(default_factory=dict)
    """Each name forwarder's module to the names it offers: bound name to (module, name)."""
    name_files: list[str] = field(default_factory=list)
    """The name forwarders' files, from ``root``."""
    packages: set[str] = field(default_factory=set)
    """The packages the move takes away, dotted: ``old`` and each emptied folder."""
    folders: list[str] = field(default_factory=list)
    """The folders the move empties, other than ``old``, from ``root``."""
    deleted: set[str] = field(default_factory=set)
    """The deleted rows, from ``root``."""

    def is_old(self, module: str) -> bool:
        """Whether an absolute module name names something the move takes away."""
        inside = any(module.startswith(package + ".") for package in self.packages)
        return inside or module in self.packages or module in self.modules or module in self.names


def dotted(path: str) -> str:
    """The module name of a Python file from ``root``; a package's for its ``__init__.py``."""
    stem = path[: -len("/__init__.py")] if path.endswith("/__init__.py") else path[: -len(".py")]
    return stem.replace("/", ".")


def is_docstring(statement: ast.AST) -> bool:
    """Whether a statement is a string alone, as a docstring is."""
    value = statement.value if isinstance(statement, ast.Expr) else None
    return isinstance(value, ast.Constant) and type(value.value) is str


def is_scaffold(statement: ast.stmt) -> bool:
    """A statement every forwarder may hold beside its own two: a docstring, a ``__future__`` import, ``import sys``."""
    text = ast.unparse(statement)
    return is_docstring(statement) or text == "import sys" or text.startswith("from __future__ import ")


def alias_target(body: list[ast.stmt]) -> str | None:
    """The module an alias forwarder's body, scaffold aside, stands for: ``from M import X`` then
    ``sys.modules[__name__] = X``; None for another body."""
    first = body[0] if len(body) == 2 and isinstance(body[0], ast.ImportFrom) else None
    if first is None or first.level or len(first.names) != 1:
        return None
    alias = first.names[0]
    if ast.unparse(body[1]) != f"sys.modules[__name__] = {alias.asname or alias.name}":
        return None
    return f"{first.module}.{alias.name}"


def sets_module_class(tree: ast.Module) -> bool:
    """Whether a module swaps its own class (``sys.modules[__name__].__class__ = ...``), as a name forwarder does."""
    return any(ast.unparse(statement).startswith("sys.modules[__name__].__class__ = ") for statement in tree.body)


def name_table(tree: ast.Module) -> dict[str, tuple[str, str]]:
    """The names a name forwarder offers, bound name to (module, name), from its module-level ``from`` imports."""
    imports = [statement for statement in tree.body if isinstance(statement, ast.ImportFrom)]
    return {alias.asname or alias.name: (s.module, alias.name) for s in imports for alias in s.names}


def add_alias(config: Config, key: str, target: str, tracked: set[str], tables: Tables) -> str | None:
    """Record an alias forwarder; the refusal when its module is no file under ``root``."""
    module_file = target.replace(".", "/") + ".py"
    if config.full(module_file) not in tracked:
        return f"{config.full(key)}: forwards to {target}, which is no module file under {config.root}/"
    tables.modules[dotted(key)] = target
    tables.files[key] = module_file
    return None


def classify(config: Config, key: str, text: str | None, tracked: set[str], tables: Tables) -> str | None:
    """V6 for one deleted row: record what it is in ``tables``, or return the refusal."""
    where = config.full(key)
    if text is None:
        return f"{where}: the map deletes it, and neither the index nor git history holds it"
    try:
        tree = ast.parse(text, filename=where)
    except SyntaxError as error:
        return f"{where}:{error.lineno}: the map deletes it, and it does not parse"
    if posixpath.basename(key) == "__init__.py" and len(tree.body) < 2 and all(map(is_docstring, tree.body)):
        return None
    target = alias_target([statement for statement in tree.body if not is_scaffold(statement)])
    if target is not None:
        return add_alias(config, key, target, tracked, tables)
    if not sets_module_class(tree):
        return f"{where}: the map deletes it, and it is no forwarder and no package file holding a docstring alone"
    tables.names[dotted(key)] = name_table(tree)
    tables.name_files.append(key)
    return None


def emptied_folders(config: Config, tracked: set[str]) -> list[str]:
    """The folders under ``root``, ``old`` aside, whose every tracked file the map deletes."""
    deleted = {key for key, new in config.files.items() if new is None}
    folders = sorted({posixpath.dirname(key) for key in deleted} - {"", config.old})
    keys = [config.key(path) or "" for path in tracked]
    return [folder for folder in folders if all(key in deleted for key in keys if key.startswith(folder + "/"))]


def build_tables(config: Config, sources: dict[str, str | None], tracked: set[str]) -> Tables:
    """V6, and the tables of the passes. ``sources`` holds the text of each deleted row."""
    folders = emptied_folders(config, tracked)
    tables = Tables(packages={name.replace("/", ".") for name in [config.old, *folders]}, folders=folders)
    problems = []
    for key, new in sorted(config.files.items()):
        if new is None:
            tables.deleted.add(key)
            problems.append(classify(config, key, sources.get(key), tracked, tables))
        else:
            tables.modules[dotted(key)] = dotted(new)
            tables.files[key] = new
    check([problem for problem in problems if problem])
    return tables


def deleted_sources(git: Git, config: Config, texts: dict[str, str]) -> dict[str, str | None]:
    """The text of each deleted row: from the index, else from git history."""
    paths = [config.full(key) for key, new in config.files.items() if new is None]
    return {config.key(path): texts[path] if path in texts else former_text(git, path) for path in paths}


# ---------------------------------------------------------------------------------------------------------------------
# The patch (V7, P2), the history passages (V8), the removals (V9), a clean tree (V10)
# ---------------------------------------------------------------------------------------------------------------------


def patched_texts(git: Git, scope: Scope, patch: Path, folder: Path) -> tuple[dict[str, str], dict[str, str], int]:
    """V7 and P2: the patch applied, all or nothing, to a temporary index read from HEAD; the text of each file it
    changes, as HEAD holds it and as the patch leaves it, and its number of hunks. It may change files, and neither
    create nor delete one."""
    try:
        text = patch.read_text(encoding="utf-8")
    except OSError as error:
        raise Refused([f"{patch}: the patch cannot be read: {error}"]) from None
    paths = PATCHED_FILE.findall(text)
    check(
        [
            f"{patch.name}: a hunk in {path}, which the script may not write"
            for path in paths
            if not scope.writable(path)
        ]
    )
    work = Git(git.repo, folder / "index")
    work.run("read-tree", "HEAD")
    head = work.blobs()
    applied = work.run("apply", "--cached", str(patch.resolve()), check=False)
    if applied.returncode != 0:
        raise Refused([f"{patch.name} does not apply to HEAD: {applied.stderr.strip().partition(chr(10))[0]}"])
    blobs = work.blobs()
    check([f"{patch.name} creates or deletes {path}" for path in sorted(set(head) ^ set(blobs))])
    return read_texts(work, head, paths), read_texts(work, blobs, paths), len(HUNK.findall(text))


def passages(config: Config, texts: dict[str, str]) -> tuple[dict[str, list[range]], list[str]]:
    """V8: each history passage as a range of 0-based lines of its file, and the refusals."""
    ranges: dict[str, list[range]] = {}
    problems = []
    for entry in config.history:
        lines = texts.get(entry["file"], "").split("\n")
        found = [[n for n, line in enumerate(lines) if line.startswith(entry[end])] for end in ("start", "end")]
        problem = passage_problem(entry, found)
        if problem:
            problems.append(problem)
        else:
            ranges.setdefault(entry["file"], []).append(range(found[0][0], found[1][0]))
    return ranges, problems


def passage_problem(entry: dict[str, str], found: list[list[int]]) -> str | None:
    """V8 for one passage: each marker found once, the end below the start."""
    for marker, lines in zip((entry["start"], entry["end"]), found):
        if len(lines) != 1:
            return f"{entry['file']}: the history marker {marker!r} is found {len(lines)} times, not once"
    if found[1][0] < found[0][0]:
        return f"{entry['file']}:{found[1][0] + 1}: a history passage ends here, above its start"
    return None


def test_ids(name: str, text: str) -> set[str]:
    """The node ids, without parameters, of the tests pytest collects from a file: ``test*`` functions, and ``test*``
    methods of ``Test*`` classes."""
    ids = set()
    for statement in ast.parse(text).body:
        if isinstance(statement, ast.ClassDef) and statement.name.startswith("Test"):
            ids.update(f"{name}::{statement.name}::{method}" for method in test_names(statement.body))
        else:
            ids.update(f"{name}::{function}" for function in test_names([statement]))
    return ids


def test_names(statements: list[ast.stmt]) -> list[str]:
    """The names of the ``test*`` functions among ``statements``."""
    functions = [s for s in statements if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    return [function.name for function in functions if function.name.startswith("test")]


def removal_problems(config: Config, head: dict[str, str], patched: dict[str, str]) -> list[str]:
    """V9: the patch removes exactly the tests of ``removed_tests`` and adds none. ``head`` and ``patched`` hold each
    file the patch changes, as HEAD holds it and as the patch leaves it."""
    declared = {node.split("[")[0] for node in config.removed_tests}
    removed: set[str] = set()
    problems = []
    for path in sorted(path for path in patched if collected(path)):
        key = config.key(path) or path
        old, new = test_ids(key, head[path]), test_ids(key, patched[path])
        problems += [f"{path}: the patch adds the test {node}" for node in sorted(new - old)]
        problems += [
            f"{path}: the patch removes {node}, which removed_tests does not name"
            for node in sorted(old - new - declared)
        ]
        removed |= old - new
    return problems + [f"removed_tests names {node}, which the patch keeps" for node in sorted(declared - removed)]


def dirty_problems(git: Git, config: Config, before: bool) -> list[str]:
    """V10: before the move nothing under ``write`` differs from HEAD; after it nothing there is unstaged or
    untracked."""
    status = git.run("status", "--porcelain", "--untracked-files=all", "--", *config.scope["write"]).stdout
    lines = [line for line in status.splitlines() if before or line[1] != " "]
    return [f"git status shows {line!r}, a change in the paths the script writes" for line in lines]


# ---------------------------------------------------------------------------------------------------------------------
# Texts, offsets and edits
# ---------------------------------------------------------------------------------------------------------------------


def split_lines(text: str) -> list[str]:
    """Split ``text`` at '\\n' only, as ``ast`` and ``tokenize`` count lines, keeping the line ends."""
    return io.StringIO(text, newline="\n").readlines()


class Lines:
    """A text's line starts, to turn ``ast`` and ``tokenize`` positions into offsets and back."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.lines = split_lines(text)
        self.starts = [0, *itertools.accumulate(len(line) for line in self.lines)]

    def offset(self, line: int, column: int) -> int:
        """The offset of a ``tokenize`` position: a 1-based line and a column in characters."""
        return self.starts[line - 1] + column

    def at(self, line: int, column: int) -> int:
        """The offset of an ``ast`` position, whose column counts UTF-8 bytes."""
        return self.starts[line - 1] + len(self.lines[line - 1].encode()[:column].decode())

    def start(self, node: ast.AST) -> int:
        """The offset of a node's first character."""
        return self.at(node.lineno, node.col_offset)

    def end(self, node: ast.AST) -> int:
        """The offset just past a node's last character."""
        return self.at(node.end_lineno, node.end_col_offset)

    def line_of(self, offset: int) -> int:
        """The 1-based line that holds ``offset``."""
        return bisect.bisect_right(self.starts, offset)


def applied(text: str, edits: list[Edit]) -> str:
    """``text`` with the ``edits`` applied, from the last one backwards."""
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def line_map(before: str, after: str, replaced: bool) -> dict[int, int]:
    """The 1-based lines of ``before`` that map one to one onto lines of ``after``: those of equal blocks, and when
    ``replaced``, those of replaced blocks of equal length. difflib's junk heuristic is off: it misaligns the many
    identical blank and bracket lines of a long file."""
    mapping = {}
    matcher = difflib.SequenceMatcher(None, split_lines(before), split_lines(after), autojunk=False)
    for tag, first, last, new_first, new_last in matcher.get_opcodes():
        if tag == "equal" or (replaced and tag == "replace" and last - first == new_last - new_first):
            mapping.update((first + n + 1, new_first + n + 1) for n in range(last - first))
    return mapping


# ---------------------------------------------------------------------------------------------------------------------
# P3, the import pass
# ---------------------------------------------------------------------------------------------------------------------


def package_of(config: Config, path: str) -> str:
    """The dotted package of a file under ``root``; the top level for any other file."""
    return posixpath.dirname(config.key(path) or "").replace("/", ".")


def absolute_target(node: ast.ImportFrom, package: str) -> str:
    """The absolute module a from-import names, its dots resolved against the file's package; empty when they climb
    above the top package."""
    try:
        return importlib.util.resolve_name("." * node.level + (node.module or ""), package)
    except ImportError:
        return ""


def module_span(statement: str) -> tuple[int, int]:
    """Where the module of a from-import statement's text lies: from the first to the last token between ``from``
    and ``import``."""
    lines = Lines(statement)
    tokens = tokenize.generate_tokens(io.StringIO(statement).readline)
    words = [token for token in tokens if token.type in (tokenize.NAME, tokenize.OP)][1:]
    module = list(itertools.takewhile(lambda token: token.string != "import", words))
    return lines.offset(*module[0].start), lines.offset(*module[-1].end)


class ImportPass:
    """P3 over one file: each import of a module the move takes away, rewritten to the module that holds its code."""

    def __init__(self, tables: Tables, where: str, lines: Lines) -> None:
        self.tables, self.where, self.lines = tables, where, lines
        self.edits: list[Edit] = []
        self.problems: list[str] = []
        self.counts: Counter[str] = Counter()

    def visit(self, tree: ast.Module, package: str) -> None:
        """Plan every import of the file, at any depth."""
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.plain(node)
            elif isinstance(node, ast.ImportFrom):
                self.from_import(node, absolute_target(node, package))

    def refuse(self, node: ast.stmt, problem: str) -> None:
        """Record a refusal at the statement's line."""
        self.problems.append(f"{self.where}:{node.lineno}: {problem}")

    def plain(self, node: ast.Import) -> None:
        """``import M`` of an old module cannot keep its binding: refused."""
        for alias in node.names:
            if self.tables.is_old(alias.name):
                self.refuse(node, f"imports {alias.name}, a module the move takes away")

    def from_import(self, node: ast.ImportFrom, target: str) -> None:
        """One ``from ... import`` statement whose module is ``target``."""
        if not self.tables.is_old(target):
            return
        if node.level > 1:
            self.refuse(node, f"imports {target} by a relative import of level {node.level}")
        elif target in self.tables.names:
            self.split(node, target)
        elif target in self.tables.modules:
            self.rename(node, self.tables.modules[target])
        elif target in self.tables.packages:
            self.module_objects(node, target)
        else:
            self.refuse(node, f"imports {target}, which the map does not name")

    def rename(self, node: ast.ImportFrom, module: str) -> None:
        """``from M import ...``: only the module's tokens change."""
        start = self.lines.start(node)
        first, last = module_span(self.lines.text[start : self.lines.end(node)])
        self.edits.append((start + first, start + last, module))
        self.counts["imports: module renamed"] += 1

    def module_objects(self, node: ast.ImportFrom, package: str) -> None:
        """``from P import X [as Y]``: ``from <parent> import <last> as Y``, each name keeping its binding."""
        missing = [alias.name for alias in node.names if f"{package}.{alias.name}" not in self.tables.modules]
        if missing:
            self.refuse(node, f"imports {package}.{missing[0]}, which the map does not name")
            return
        statements = []
        for alias in node.names:
            parent, _, last = self.tables.modules[f"{package}.{alias.name}"].rpartition(".")
            bound = alias.asname or alias.name
            statements.append(f"from {parent} import {last}" + ("" if bound == last else f" as {bound}"))
        self.replace(node, statements, "imports: module object")

    def split(self, node: ast.ImportFrom, forwarder: str) -> None:
        """``from <name forwarder> import ...``: one statement per module that holds the names."""
        table = self.tables.names[forwarder]
        missing = [alias.name for alias in node.names if alias.name not in table]
        if missing:
            self.refuse(node, f"imports {missing[0]} from {forwarder}, which does not offer it")
            return
        groups: dict[str, list[str]] = {}
        for alias in node.names:
            module, name = table[alias.name]
            bound = alias.asname or alias.name
            groups.setdefault(module, []).append(name if name == bound else f"{name} as {bound}")
        self.replace(
            node, [f"from {module} import {', '.join(names)}" for module, names in groups.items()], "imports: split"
        )

    def replace(self, node: ast.ImportFrom, statements: list[str], form: str) -> None:
        """Replace a whole statement (an import holds no string, so a ``#`` in it starts a comment)."""
        start, end = self.lines.start(node), self.lines.end(node)
        indent = self.lines.text[self.lines.starts[node.lineno - 1] : start]
        if "#" in self.lines.text[start:end]:
            self.refuse(node, "a comment inside an import whose names change")
        elif indent.strip():
            self.refuse(node, "an import whose names change shares its line with other code")
        else:
            self.edits.append((start, end, ("\n" + indent).join(statements)))
            self.counts[form] += 1


# ---------------------------------------------------------------------------------------------------------------------
# P4, the path pass
# ---------------------------------------------------------------------------------------------------------------------


def is_own_parents(node: ast.AST) -> bool:
    """Whether ``node`` is ``Path(__file__).resolve().parents[N]`` with a literal N."""
    if not isinstance(node, ast.Subscript) or not isinstance(node.slice, ast.Constant):
        return False
    return type(node.slice.value) is int and ast.unparse(node.value) in OWN_PARENTS


def own_file_problems(where: str, tree: ast.Module, chains: list[ast.Subscript], depth: int) -> list[str]:
    """P4's refusals: a use of the own ``__file__`` outside an own-file chain, and a chain whose N names a folder
    below ``root``."""
    inside = {id(name) for chain in chains for name in ast.walk(chain)}
    others = [node for node in own_file_names(tree) if id(node) not in inside]
    problems = [f"{where}:{node.lineno}: uses its own __file__ other than in {OWN_PARENTS[0]}[N]" for node in others]
    low = [chain for chain in chains if chain.slice.value < depth]
    return problems + [f"{where}:{c.lineno}: parents[{c.slice.value}] names a folder the move changes" for c in low]


def own_file_names(tree: ast.Module) -> list[ast.Name]:
    """Each use of the module's own ``__file__``."""
    return [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "__file__"]


def path_edits(where: str, tree: ast.Module, lines: Lines, depth: int, shift: int) -> tuple[list[Edit], list[str]]:
    """P4 in a moved file ``depth`` folders below ``root``, moving ``shift`` folders deeper: each own-file
    ``parents[N]`` gets N + ``shift``."""
    chains = [node for node in ast.walk(tree) if is_own_parents(node)]
    edits = [(lines.start(chain.slice), lines.end(chain.slice), str(chain.slice.value + shift)) for chain in chains]
    return edits if shift else [], own_file_problems(where, tree, chains, depth)


# ---------------------------------------------------------------------------------------------------------------------
# P5, the citation pass
# ---------------------------------------------------------------------------------------------------------------------


def trie(words: Iterable[str]) -> str:
    """A regular expression that matches any of ``words`` (nothing for no word), built as a trie, so a failed match
    stops at the first character no word continues with, and a longer word wins over its prefix."""
    root: dict[str, dict] = {}
    for word in words:
        node = root
        for char in word:
            node = node.setdefault(char, {})
        node[""] = {}
    return trie_branch(root) if root else "(?!)"


def trie_branch(node: dict[str, dict]) -> str:
    """The regular expression of one node of a trie: its branches, optional where a word ends."""
    branches = "|".join(re.escape(char) + trie_branch(child) for char, child in sorted(node.items()) if char)
    return f"(?:{branches})" + ("?" if "" in node else "")


def slug(heading: str) -> str:
    """The anchor GitHub gives a Markdown heading."""
    text = heading.strip().lstrip("#").strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def citation_pattern(config: Config, tables: Tables, bases: list[str], outside: list[str]) -> re.Pattern[str]:
    """P5's forms as one regular expression, one named group per form, tried in order at each position that does not
    follow a letter, digit, ``_``, ``.``, ``/`` or ``-``. A name ends at ``NAME_END``, but a module may go on with an
    attribute, the attribute of a stem is never ``py`` (that is a file's base name), and a folder ends with its ``/``
    (a folder the move empties is refused when no letter, digit or ``_`` follows)."""
    root, old = re.escape(config.root), re.escape(config.old)
    names, stems = trie(bases), trie(base[:-3] for base in bases)
    alternatives = {
        "glob": rf"(?:(?:{root}/)?{old}/[\w*]*\*[\w*]*|(?:{root}/)?(?:{old}/)?test[\w*]*\*[\w*]*)\.py{NAME_END}",
        "full": rf"{root}/{old}/(?P<full_base>{names}){NAME_END}",
        "unknown": rf"{root}/{old}/[\w.-]*[\w-]",
        "folder": rf"{root}/{old}/",
        "old_file": rf"{old}/(?P<old_file_base>{names}){NAME_END}",
        "outside": rf"(?:{root}/)?(?P<outside_path>{trie(outside)}){NAME_END}",
        "name_file": rf"(?:{root}/)?(?:{trie(tables.name_files)}){NAME_END}",
        "emptied_folder": rf"(?:{root}/)?(?:{trie(tables.folders)})/(?!\w)",
        "base": rf"(?P<base_base>{names}){NAME_END}",
        "dotted": rf"(?:{trie(tables.modules)})(?=\.[A-Za-z_]|{NAME_END})",
        "attr": rf"(?:{stems})(?=\.(?!py\b)[A-Za-z_])",
        "stem": rf"(?:{stems}){NAME_END}",
    }
    body = "|".join(f"(?P<{name}>{pattern})" for name, pattern in alternatives.items())
    return re.compile(rf"(?<![\w./-])(?:{body})")


class Forms:
    """P5's citation forms for one map, and the new text of each."""

    def __init__(self, config: Config, tables: Tables) -> None:
        self.root, self.old, self.folder = config.root, config.old, f"{config.root}/{config.new}/"
        own = [key for key in tables.files if posixpath.dirname(key) == config.old]
        self.bases = {posixpath.basename(key): tables.files[key] for key in own}
        self.stems = {base[:-3]: new for base, new in self.bases.items()}
        self.stem_modules = {posixpath.basename(key)[:-3]: tables.modules[dotted(key)] for key in own}
        self.outside = {key: new for key, new in tables.files.items() if posixpath.dirname(key) != config.old}
        self.modules, self.deleted = tables.modules, tables.deleted
        renamed = [base[:-3] for base, new in self.bases.items() if posixpath.basename(new) != base]
        self.renamed = re.compile(rf"(?<!\w)(?:{trie(renamed)})(?:\.py)?(?!\w)")
        self.pattern = citation_pattern(config, tables, list(self.bases), list(self.outside))

    def replacement(self, match: re.Match[str]) -> str:
        """The new text of a citation; a refusal for a form no rule can rewrite."""
        kind, text = match.lastgroup or "", match.group()
        if kind in REFUSED_FORMS:
            raise Refused([REFUSED_FORMS[kind].format(text=text)])
        if kind == "folder":
            return self.folder
        if kind in ("full", "old_file", "base"):
            new = self.bases[match.group(f"{kind}_base")]
            return f"{self.root}/{new}" if kind == "full" else new
        if kind == "outside":
            new = self.outside[match.group("outside_path")]
            return f"{self.root}/{new}" if text.startswith(self.root + "/") else new
        return {"dotted": self.modules, "attr": self.stem_modules, "stem": self.stems}[kind][text]

    def cited(self, match: re.Match[str]) -> str:
        """The row, from ``root``, that a file citation names."""
        if match.lastgroup == "outside":
            return match.group("outside_path")
        return f"{self.old}/{match.group(f'{match.lastgroup}_base')}"


class CitationPass:
    """P5 over one file: the citations of its segments (comments and docstrings, or the whole text) rewritten."""

    def __init__(self, forms: Forms, path: str, lines: Lines, history: list[range], line_maps: dict | None) -> None:
        self.forms, self.path, self.lines, self.history, self.line_maps = forms, path, lines, history, line_maps
        self.edits: list[Edit] = []
        self.found: list[str] = []
        self.problems: list[str] = []
        self.counts: Counter[str] = Counter()
        self.cites_lines = False

    def segment(self, start: int, end: int) -> None:
        """Plan the citations between two offsets, ``-k`` arguments and history passages aside."""
        guarded = [argument.span() for argument in K_ARGUMENT.finditer(self.lines.text, start, end)]
        for argument in K_ARGUMENT.finditer(self.lines.text, start, end):
            self.check_k(argument)
        for match in self.forms.pattern.finditer(self.lines.text, start, end):
            if not any(first <= match.start() < last for first, last in guarded) and not self.in_history(match.start()):
                self.citation(match)

    def in_history(self, offset: int) -> bool:
        """Whether ``offset`` lies in a history passage."""
        line = self.lines.line_of(offset) - 1
        return any(line in passage for passage in self.history)

    def check_k(self, argument: re.Match[str]) -> None:
        """A ``-k`` argument that names a renamed file would select other tests after the move: refused."""
        named = self.forms.renamed.search(argument.group(1))
        if named and not self.in_history(argument.start()):
            line = self.lines.line_of(argument.start())
            problem = f"the -k argument {argument.group(1)} names {named.group()}, which the move renames"
            self.problems.append(f"{self.path}:{line}: {problem}")

    def citation(self, match: re.Match[str]) -> None:
        """Plan one citation, or record its refusal."""
        line = self.lines.line_of(match.start())
        try:
            new, end = self.rewritten(match)
        except Refused as refusal:
            self.problems += [f"{self.path}:{line}: {problem}" for problem in refusal.problems]
            return
        self.edits.append((match.start(), end, new))
        self.found.append(f"{self.path}:{line}: {self.lines.text[match.start() : end]} → {new}")
        self.counts[f"citations: {match.lastgroup}"] += 1

    def rewritten(self, match: re.Match[str]) -> tuple[str, int]:
        """The new text of a citation, with a ``:N[-M]`` after a file mapped, and where the citation ends."""
        new = self.forms.replacement(match)
        suffix = LINE_SUFFIX.match(self.lines.text, match.end()) if match.lastgroup in FILE_FORMS else None
        if suffix is None:
            return new, match.end()
        return new + self.mapped(self.forms.cited(match), match.group(), suffix), suffix.end()

    def mapped(self, key: str, cited: str, suffix: re.Match[str]) -> str:
        """The line numbers of ``path:N[-M]`` in the planned file."""
        if key in self.forms.deleted:
            raise Refused([f"cites a line of {cited}, a module the move deletes"])
        self.cites_lines = True
        mapping = (self.line_maps or {}).get(key)
        if mapping is None:
            return suffix.group()
        first, last = int(suffix.group(1)), int(suffix.group(2) or suffix.group(1))
        if any(line not in mapping for line in range(first, last + 1)):
            raise Refused([f"cites {cited}{suffix.group()}, lines the move does not keep one to one"])
        return f":{mapping[first]}" + (f"-{mapping[last]}" if suffix.group(2) else "")


def python_segments(text: str, tree: ast.Module, lines: Lines) -> list[tuple[int, int]]:
    """Where a Python file's citations may stand: its comments and its docstrings."""
    tokens = tokenize.generate_tokens(io.StringIO(text).readline)
    spans = [(lines.offset(*t.start), lines.offset(*t.end)) for t in tokens if t.type == tokenize.COMMENT]
    owners = [node for node in ast.walk(tree) if isinstance(node, DOCSTRING_OWNERS) and node.body]
    docstrings = [owner.body[0] for owner in owners if is_docstring(owner.body[0])]
    return spans + [(lines.start(node), lines.end(node)) for node in docstrings]


def changed_anchors(path: str, before: str, after: str) -> set[tuple[str, str]]:
    """The anchors of the headings of a Markdown file whose text the plan changes (the pass keeps every line count)."""
    pairs = zip(before.split("\n"), after.split("\n")) if path.endswith(".md") else []
    return {(path, slug(old)) for old, new in pairs if HEADING.match(old) and slug(old) != slug(new)}


def anchor_problems(anchors: set[tuple[str, str]], texts: dict[str, str]) -> list[str]:
    """A link to a heading whose text the plan rewrites would break: refused."""
    problems = []
    for path, text in sorted(texts.items()):
        for link in LINK.finditer(text):
            target = (
                posixpath.normpath(posixpath.join(posixpath.dirname(path), link.group(1))) if link.group(1) else path
            )
            if (target, link.group(2)) in anchors:
                line = text.count("\n", 0, link.start()) + 1
                problems.append(f"{path}:{line}: links to {target}#{link.group(2)}, a heading the move rewrites")
    return problems


# ---------------------------------------------------------------------------------------------------------------------
# P6 Black, P7 packages
# ---------------------------------------------------------------------------------------------------------------------


def black_text(where: str, text: str) -> str:
    """``text`` as Black formats it with the repository's options."""
    try:
        return black.format_str(text, mode=BLACK_MODE)
    except black.InvalidInput as error:
        raise Refused([f"{where}: Black cannot parse it: {error}"]) from None


def logical_lines(text: str) -> list[range]:
    """The 0-based line ranges of the logical lines of a Python text."""
    spans: list[range] = []
    first = None
    skipped = (tokenize.COMMENT, tokenize.DEDENT, tokenize.ENDMARKER, tokenize.INDENT, tokenize.NL)
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in skipped:
            continue
        first = token.start[0] if first is None else first
        if token.type == tokenize.NEWLINE:
            spans.append(range(first - 1, token.start[0]))
            first = None
    return spans


def edited_lines(original: str, edited: str) -> set[int]:
    """The 0-based lines of ``edited`` inside the logical lines the edits touched."""
    touched: set[int] = set()
    matcher = difflib.SequenceMatcher(None, split_lines(original), split_lines(edited), autojunk=False)
    for tag, _, _, first, last in matcher.get_opcodes():
        if tag != "equal":
            touched.update(range(first, last) if last > first else (first - 1, first))
    return {line for span in logical_lines(edited) if touched.intersection(span) for line in span}


def stray_line(original: str, edited: str, formatted: str) -> int | None:
    """The first 1-based line of ``edited`` that Black changed outside the logical lines the edits touched, blank
    lines aside, or None (as tools/migrate/strip_markers.py checks its own output)."""
    middle, after = split_lines(edited), split_lines(formatted)
    allowed = edited_lines(original, edited)
    opcodes = difflib.SequenceMatcher(None, middle, after, autojunk=False).get_opcodes()
    strays = [opcode[1] for opcode in opcodes if opcode[0] != "equal" and is_stray(opcode, middle, after, allowed)]
    return strays[0] + 1 if strays else None


def is_stray(opcode: tuple[str, int, int, int, int], middle: list[str], after: list[str], allowed: set[int]) -> bool:
    """Whether one change Black made reaches past the lines the edits touched: it inserts a line that is not blank
    beside none of them, or replaces or deletes a line that is not blank outside them."""
    tag, first, last, new_first, new_last = opcode
    if tag == "insert":
        return any(line.strip() for line in after[new_first:new_last]) and not {first - 1, first} & allowed
    return any(middle[n].strip() and n not in allowed for n in range(first, last))


def formatted(where: str, original: str, patched: str, edited: str) -> str:
    """P6: a changed Python text through Black. The file must be Black-clean before, and Black may change only the
    logical lines the passes edited."""
    if edited == original:
        return edited
    if black_text(where, original) != original:
        raise Refused([f"{where}: Black would change it as it stands, so the plan cannot check its own edits"])
    result = black_text(where, edited)
    line = stray_line(patched, edited, result)
    if line is not None:
        raise Refused([f"{where}:{line}: Black changes a line the plan does not edit"])
    return result


def package_text(text: str) -> str:
    """P7: a package file holding its docstring alone."""
    if len(text) + 6 <= WIDTH:
        return f'"""{text}"""\n'
    return "\n".join([*textwrap.wrap(text, WIDTH, initial_indent='"""'), '"""']) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Context:
    """What every plan of a run shares: the map, its scope, the tables, the citation forms, the history passages."""

    config: Config
    scope: Scope
    tables: Tables
    forms: Forms
    history: dict[str, list[range]]


@dataclass
class FileResult:
    """One file's plan: where it is and goes, its text as read, patched and planned, and what the passes found."""

    path: str
    target: str
    before: str
    patched: str
    kind: str | None = None
    after: str = ""
    problems: list[str] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    found: list[str] = field(default_factory=list)
    cites_lines: bool = False

    def is_listed(self) -> bool:
        """Whether the file is ``report_only``: its citations are listed, and it is never written."""
        return self.kind == "report_only"

    def is_changed(self) -> bool:
        """Whether a write changes or moves the file."""
        return self.after != self.before or self.target != self.path


@dataclass
class Plan:
    """What a run would do."""

    before: bool
    moves: dict[str, str]
    deletions: list[str]
    results: list[FileResult]
    packages: dict[str, str]
    hunks: int = 0

    def changed(self) -> list[FileResult]:
        """The files a write moves or changes."""
        return [result for result in self.results if result.is_changed()]

    def has_changes(self) -> bool:
        """Whether a write would change anything (each move is a changed file)."""
        return bool(self.deletions or self.packages or self.changed())


class Planner:
    """One plan over a tree: P3-P7 for each file, then the line citations and the anchors."""

    def __init__(self, context: Context, tree: Tree, before: bool, patched: dict[str, str]) -> None:
        self.context, self.tree, self.before, self.patched = context, tree, before, patched
        config = context.config
        rows = [(config.full(key), config.full(new)) for key, new in config.files.items() if new is not None]
        self.moves = {old: new for old, new in sorted(rows) if old in tree.tracked}

    def plan(self) -> Plan:
        """Plan every file the scope names, every file the patch changes, and every move."""
        paths = [path for path in sorted(self.tree.texts) if self.is_planned(path)]
        results = {path: self.plan_file(path, None) for path in paths}
        maps = {self.context.config.key(path): cited_map(results[path]) for path in self.moves}
        results.update({path: self.plan_file(path, maps) for path, result in results.items() if result.cites_lines})
        check(self.problems(results))
        return Plan(self.before, self.moves, self.deletions(), list(results.values()), self.package_files())

    def is_planned(self, path: str) -> bool:
        """Whether the plan reads ``path``: a file the scope names, the patch changes or the plan moves, but no
        deleted row."""
        if self.context.config.key(path) in self.context.tables.deleted:
            return False
        return path in self.moves or path in self.patched or self.context.scope.kind(path) is not None

    def problems(self, results: dict[str, FileResult]) -> list[str]:
        """The refusals of every file, and those of the links to a heading the plan rewrites."""
        problems = [problem for result in results.values() for problem in result.problems]
        anchors = set().union(*(changed_anchors(r.path, r.patched, r.after) for r in results.values()))
        return problems + anchor_problems(anchors, {path: result.patched for path, result in results.items()})

    def deletions(self) -> list[str]:
        """The deleted rows the index still holds."""
        paths = [self.context.config.full(key) for key in sorted(self.context.tables.deleted)]
        return [path for path in paths if path in self.tree.tracked]

    def package_files(self) -> dict[str, str]:
        """P7: the package files the index lacks."""
        config = self.context.config
        files = {f"{config.full(folder)}/__init__.py": package_text(text) for folder, text in config.packages.items()}
        return {path: text for path, text in files.items() if path not in self.tree.tracked}

    def plan_file(self, path: str, line_maps: dict | None) -> FileResult:
        """P3-P6 for one file."""
        before = self.tree.texts[path]
        result = FileResult(path, self.moves.get(path, path), before, self.patched.get(path, before))
        result.kind = self.context.scope.kind(path)
        result.after = result.patched
        if result.kind is None:
            return result
        try:
            result.after = self.finished(result, applied(result.patched, self.edits(result, line_maps)))
        except SyntaxError as error:
            result.problems.append(f"{path}:{error.lineno}: does not parse: {error.msg}")
        except Refused as refusal:
            result.problems += refusal.problems
        return result

    @staticmethod
    def finished(result: FileResult, edited: str) -> str:
        """The planned text: Black for a Python file."""
        if not result.path.endswith(".py"):
            return edited
        return formatted(result.path, result.before, result.patched, edited)

    def edits(self, result: FileResult, line_maps: dict | None) -> list[Edit]:
        """The edits of the import, path and citation passes."""
        text, lines = result.patched, Lines(result.patched)
        history = self.context.history.get(result.path, [])
        citations = CitationPass(self.context.forms, result.path, lines, history, line_maps)
        if not result.path.endswith(".py"):
            citations.segment(0, len(text))
            return collected_edits(result, citations, [])
        tree = ast.parse(text, filename=result.path)
        for start, end in python_segments(text, tree, lines):
            citations.segment(start, end)
        code = [] if result.is_listed() else self.code_edits(result, tree, lines)
        return collected_edits(result, citations, code)

    def code_edits(self, result: FileResult, tree: ast.Module, lines: Lines) -> list[Edit]:
        """P3 and P4 for one Python file."""
        imports = ImportPass(self.context.tables, result.path, lines)
        imports.visit(tree, package_of(self.context.config, result.path))
        result.problems += imports.problems
        result.counts.update(imports.counts)
        if result.target == result.path:
            return imports.edits
        depth = result.path.count("/") - self.context.config.root.count("/") - 1
        shift = result.target.count("/") - result.path.count("/")
        edits, problems = path_edits(result.path, tree, lines, depth, shift)
        result.problems += problems
        result.counts["paths"] += len(edits)
        return imports.edits + edits


def cited_map(result: FileResult) -> dict[int, int]:
    """How a moved file's lines map from the text read to the planned text: the lines the patch left alone that the
    passes kept or rewrote one to one."""
    patch = line_map(result.before, result.patched, replaced=False)
    passes = line_map(result.patched, result.after, replaced=True)
    return {old: passes[new] for old, new in patch.items() if new in passes}


def collected_edits(result: FileResult, citations: CitationPass, edits: list[Edit]) -> list[Edit]:
    """Merge a citation pass into the file's result; a ``report_only`` file lists what it found, and keeps its text."""
    result.cites_lines = citations.cites_lines
    if result.is_listed():
        result.found = citations.found + [f"{problem} (by hand)" for problem in citations.problems]
        return []
    result.found = citations.found
    result.problems += citations.problems
    result.counts.update(citations.counts)
    return edits + citations.edits


# ---------------------------------------------------------------------------------------------------------------------
# P8, the self-checks
# ---------------------------------------------------------------------------------------------------------------------


def shape(node: object) -> object:
    """A comparable form of a syntax tree (S1): docstrings set aside, each run of imports as the sorted names it binds,
    and each own-file ``parents[N]`` without its N."""
    if isinstance(node, list):
        return statements_shape(node)
    if not isinstance(node, ast.AST):
        return node
    if is_own_parents(node):
        return "parents[N]"
    return (type(node).__name__, [(name, shape(value)) for name, value in ast.iter_fields(node)])


def statements_shape(items: list) -> list:
    """The form of a list of nodes: its first string statement dropped, each run of imports as the names it binds."""
    shaped: list = []
    bound: list[str] = []
    for index, item in enumerate(items):
        if isinstance(item, (ast.Import, ast.ImportFrom)):
            bound += [alias.asname or alias.name.split(".")[0] for alias in item.names]
            continue
        if bound:
            shaped.append(sorted(bound))
            bound = []
        if index or not is_docstring(item):
            shaped.append(shape(item))
    return shaped + ([sorted(bound)] if bound else [])


def python_problems(result: FileResult) -> list[str]:
    """S4 and S1 for one planned Python file."""
    try:
        compile(result.after, result.target, "exec", dont_inherit=True)
    except SyntaxError as error:
        return [f"S4: {result.target}:{error.lineno}: the planned file does not compile: {error.msg}"]
    if shape(ast.parse(result.patched)) != shape(ast.parse(result.after)):
        return [f"S1: {result.target}: the planned code differs from the old beyond imports, docstrings and parents[N]"]
    return []


def planned_tree(plan: Plan, tree: Tree) -> Tree:
    """The tree a write of ``plan`` leaves: files moved, rewritten, deleted and added."""
    gone = set(plan.moves) | set(plan.deletions)
    tracked = (tree.tracked - gone) | set(plan.moves.values()) | set(plan.packages)
    texts = {path: text for path, text in tree.texts.items() if path not in gone}
    texts.update({result.target: result.after for result in plan.results})
    return Tree(tracked, texts | plan.packages)


def replanned(context: Context, plan: Plan, tree: Tree) -> Plan:
    """A plan of the planned tree, in the state after the move."""
    planned = planned_tree(plan, tree)
    history, problems = passages(context.config, planned.texts)
    check(problems)
    return Planner(dataclasses.replace(context, history=history), planned, False, {}).plan()


def replan_problems(context: Context, plan: Plan, tree: Tree) -> list[str]:
    """S2 and S3: a plan of the planned tree finds no old name, and nothing else to do."""
    try:
        again = replanned(context, plan, tree)
    except Refused as refusal:
        return [f"S2: a plan of the planned tree refuses: {problem}" for problem in refusal.problems]
    left = [f"{result.target}: {form}" for result in again.results for form, count in result.counts.items() if count]
    if left:
        return [f"S2: a plan of the planned tree finds old names: {found}" for found in left]
    more = [*again.deletions, *again.packages, *(result.target for result in again.changed())]
    return [f"S3: a plan of the planned tree finds more to do: {path}" for path in more]


def self_check(context: Context, plan: Plan, tree: Tree) -> None:
    """P8: S4 and S1 on each planned Python file, then S2 and S3."""
    results = [result for result in plan.changed() if result.target.endswith(".py")]
    check([problem for result in results for problem in python_problems(result)])
    check(replan_problems(context, plan, tree))


# ---------------------------------------------------------------------------------------------------------------------
# P9, the report
# ---------------------------------------------------------------------------------------------------------------------


def hunk_range(start: int, stop: int) -> str:
    """A unified-diff range of the 0-based lines [start, stop)."""
    length = stop - start
    return f"{start + 1 if length else start},{length}"


def unified(old_name: str, new_name: str, old_text: str, new_text: str) -> Iterator[str]:
    """The unified diff of two texts, with three lines of context; each line ends with a newline."""
    old, new = split_lines(old_text), split_lines(new_text)
    yield f"--- {old_name}\n+++ {new_name}\n"
    for group in difflib.SequenceMatcher(None, old, new, autojunk=False).get_grouped_opcodes(3):
        (_, first, _, new_first, _), (_, _, last, _, new_last) = group[0], group[-1]
        yield f"@@ -{hunk_range(first, last)} +{hunk_range(new_first, new_last)} @@\n"
        for tag, start, stop, new_start, new_stop in group:
            marks = (
                [(" ", old[start:stop])] if tag == "equal" else [("-", old[start:stop]), ("+", new[new_start:new_stop])]
            )
            yield from (f"{mark}{line.rstrip(chr(10))}\n" for mark, lines in marks for line in lines)


def diffs(plan: Plan) -> Iterator[str]:
    """The unified diff of every change of the plan, a rename without a change named alone."""
    for result in plan.changed():
        if result.after == result.before:
            yield f"rename {result.path} → {result.target}\n"
        else:
            yield from unified(f"a/{result.path}", f"b/{result.target}", result.before, result.after)
    for path, text in sorted(plan.packages.items()):
        yield from unified("/dev/null", f"b/{path}", "", text)
    yield from (f"delete {path}\n" for path in plan.deletions)


def pushed_lines(result: FileResult) -> list[tuple[str, str]]:
    """Each line of a planned file that the plan pushes past 120 columns, as ``file:line: N columns`` and its text."""
    origins = {new: old for old, new in line_map(result.patched, result.after, replaced=True).items()}
    old_lines, new_lines = result.patched.split("\n"), result.after.split("\n")
    long = [(number, line) for number, line in enumerate(new_lines, 1) if len(line) > WIDTH]
    pushed = [(n, line) for n, line in long if n not in origins or len(old_lines[origins[n] - 1]) <= WIDTH]
    return [(f"{result.target}:{n}: {len(line)} columns", line) for n, line in pushed]


def summary(plan: Plan) -> list[str]:
    """The counts of the plan."""
    counts: Counter[str] = Counter()
    for result in plan.results:
        counts.update(result.counts)
    tests = sum(collected(path) for path in plan.moves)
    edited = sum(result.after != result.before for result in plan.changed())
    lines = [
        "rehome: " + ("before the move" if plan.before else "after the move"),
        f"  moves: {len(plan.moves)} ({tests} test files)",
        f"  deletions: {len(plan.deletions)}",
        f"  package files: {len(plan.packages)}",
        f"  patch hunks: {plan.hunks}",
        f"  files whose text changes: {edited}",
    ]
    return lines + [f"  {form}: {count}" for form, count in sorted(counts.items()) if count]


def sections(plan: Plan) -> list[tuple[str, list[str]]]:
    """The lists of the report, each under its title."""
    pushed = [pair for result in plan.changed() for pair in pushed_lines(result)]
    tables = [where for where, line in pushed if line.lstrip().startswith("|")]
    return [
        ("citation rewrites", found(plan, listed=False)),
        ("lines pushed past 120 columns, table rows (left as they are)", tables),
        ("lines pushed past 120 columns, other lines (rewrap by hand)", [w for w, _ in pushed if w not in tables]),
        ("citations in report-only files, to edit by hand", found(plan, listed=True)),
    ]


def found(plan: Plan, listed: bool) -> list[str]:
    """The citations the plan rewrites, or those it lists in report-only files."""
    return [line for result in plan.results if result.is_listed() == listed for line in result.found]


def report(plan: Plan, write: bool) -> None:
    """P9: the diffs (dry run), the counts, the citation rewrites, the long lines and the report-only citations."""
    if not write:
        sys.stdout.writelines(diffs(plan))
    print("\n".join(summary(plan)))
    for title, lines in sections(plan):
        print("\n".join([f"{title}: {len(lines)}", *(f"  {line}" for line in lines)]))


# ---------------------------------------------------------------------------------------------------------------------
# --write
# ---------------------------------------------------------------------------------------------------------------------


def restore_commands(config: Config) -> list[str]:
    """The commands that put the paths the script writes back as HEAD has them; the script never runs them."""
    return [
        f"git restore --source=HEAD --staged --worktree -- {' '.join(config.scope['write'])}",
        f"git clean -fd -- {config.full(config.new)}",
    ]


def write_text(path: Path, text: str) -> None:
    """Write a planned text (git mv made its folder)."""
    path.write_bytes(text.encode("utf-8"))


def remove_caches(repo: Path, config: Config) -> None:
    """W5: the ``__pycache__`` folders of the rows' old folders, and those folders once empty."""
    folders = sorted({posixpath.dirname(config.full(key)) for key in config.files} - {config.root}, reverse=True)
    for folder in (repo / name for name in folders):
        shutil.rmtree(folder / "__pycache__", ignore_errors=True)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def write_steps(git: Git, config: Config, plan: Plan) -> None:
    """W1-W6."""
    for source, target in sorted(plan.moves.items()):
        (git.repo / target).parent.mkdir(parents=True, exist_ok=True)
        git.run("mv", "--", source, target)
    texts = {result.target: result.after for result in plan.changed()} | plan.packages
    for path, text in sorted(texts.items()):
        write_text(git.repo / path, text)
    if plan.deletions:
        git.run("rm", "-q", "--", *plan.deletions)
    remove_caches(git.repo, config)
    git.run("add", "--", *sorted(texts))


def write(git: Git, config: Config, plan: Plan) -> None:
    """W1-W6; a failure names the commands that restore the paths the script writes."""
    try:
        write_steps(git, config, plan)
    except (OSError, Refused) as error:
        restore = ["the write stopped part way; restore the paths the script writes with:", *restore_commands(config)]
        raise Refused([str(error), *restore]) from None


def next_steps(plan: Plan) -> list[str]:
    """W7."""
    listed = sorted({result.path for result in plan.results if result.is_listed() and result.found})
    return [
        "Next steps:",
        f"  1. Edit by hand what the report-only files cite ({', '.join(listed) or 'none'}), and stage it.",
        "  2. Run the gate; a dry run of this script must exit 0.",
        "  3. Commit.",
    ]


# ---------------------------------------------------------------------------------------------------------------------
# A run
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class Inputs:
    """What validation hands the plan."""

    context: Context
    tree: Tree
    before: bool
    patched: dict[str, str]
    hunks: int


def read_tree(git: Git, config: Config, scope: Scope) -> tuple[Tree, dict[str, str]]:
    """The index's paths and the text of each file of the scope or the map, and the index's blobs."""
    blobs = git.blobs()
    wanted = [path for path in blobs if scope.kind(path) is not None or config.key(path) in config.files]
    return Tree(set(blobs), read_texts(git, blobs, wanted)), blobs


def hand_edits(git: Git, config: Config, scope: Scope, patch: Path) -> tuple[dict[str, str], int]:
    """P2, V7 and V9, before the move: the texts the patch changes, and its number of hunks."""
    with tempfile.TemporaryDirectory() as folder:
        head, patched, hunks = patched_texts(git, scope, patch, Path(folder))
    check(removal_problems(config, head, patched))
    return patched, hunks


def validated(git: Git, config: Config, patch: Path) -> Inputs:
    """V2-V10, and what the plan reads."""
    scope = Scope(config.scope)
    tree, blobs = read_tree(git, config, scope)
    before = not is_started(config, tree.tracked)
    check(row_problems(config, git.repo, tree.tracked, before))
    tables = build_tables(config, deleted_sources(git, config, tree.texts), tree.tracked)
    patched, hunks = hand_edits(git, config, scope, patch) if before else ({}, 0)
    tree.texts |= read_texts(git, blobs, [path for path in patched if path not in tree.texts])
    history, problems = passages(config, tree.texts | patched)
    check(problems)
    check(dirty_problems(git, config, before))
    return Inputs(Context(config, scope, tables, Forms(config, tables), history), tree, before, patched, hunks)


def run(args: argparse.Namespace) -> int:
    """Validate, plan, check, report, and write when asked; return the exit status."""
    git = Git(args.repo)
    config = load_map(args.map)
    inputs = validated(git, config, args.patch)
    plan = Planner(inputs.context, inputs.tree, inputs.before, inputs.patched).plan()
    plan.hunks = inputs.hunks
    self_check(inputs.context, plan, inputs.tree)
    report(plan, args.write)
    if not plan.has_changes():
        print("Nothing to do.")
        return 0
    if not args.write:
        print("Dry run: nothing was written. Run again with --write to apply the plan.")
        return 1
    write(git, config, plan)
    print("\n".join(["Written and staged.", *next_steps(plan)]))
    return 0


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """The command line: ``--write``, and the hidden ``--repo`` (by default the repository that holds the script),
    ``--map`` and ``--patch``."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--write", action="store_true", help="apply the plan and stage what it wrote (default: dry run)"
    )
    parser.add_argument("--repo", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--map", type=Path, default=HERE / "rehome_map.json", help=argparse.SUPPRESS)
    parser.add_argument("--patch", type=Path, default=HERE / "rehome_edits.patch", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    args.repo = (args.repo or toplevel(HERE)).resolve()
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Run the script; return its exit status."""
    try:
        return run(parse_args(argv))
    except Refused as refusal:
        print("\n".join(f"rehome: {problem}" for problem in refusal.problems), file=sys.stderr)
        print("rehome: refused; nothing was written", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
