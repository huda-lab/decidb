"""Point the scope suites' imports at the owners of the names they take from the scope oracle.

Phase 4 of the test-suite redesign states the scope oracle's statements as constructors over the language oracle
(``testkit/oracle/scoped.py``) and its model over them (``testkit/cases/scoped.py``). In each Python file under ROOT
(hidden folders, ``__pycache__`` and this script's own folder skipped), an import ``from suites.language.scope_oracle
import ...``, at any depth, hands each name to its owner (``OWNERS``): one ``from OWNER import ...`` per owner, in the
order of ``OWNERS``' modules, each with its names in the order the file gave them and under the names it gave them.
An import of the module itself (``from suites.language import scope_oracle``) stays: the tests that compare the scope
oracle with the language oracle read it as a module.

A name ``OWNERS`` does not list, ``import *``, a relative import of the scope oracle, ``import
suites.language.scope_oracle``, a comment inside an import it would rewrite and an import that shares its lines with
other code stop the run.

Each edit replaces only the source bytes of the import it changes, so every other line stays byte for byte. A changed
file that was Black-clean before is then formatted with Black, with the repository's options (120 columns, string
normalization off); one that was not is left as edited. Every changed file is checked before anything is written: its
new syntax tree must equal the old tree with the same edits made on the tree. A dry run prints the unified diff of
every change.

Usage, from the repository root, with the test environment's Python (it provides Black)::

    test/decide/.venv/bin/python3 -B p4_scope_imports.py ROOT            # dry run
    test/decide/.venv/bin/python3 -B p4_scope_imports.py ROOT --write    # apply it
    test/decide/.venv/bin/python3 -B p4_scope_imports.py --self-test     # the built-in probes

``--write`` runs only when git reports no unstaged change and no untracked file under ROOT outside this script's
folder. Exit status: 0 nothing to change, or every change written; 1 a dry run with changes pending; 2 a shape the
script cannot edit (above), a file that does not parse or fails its self-check, or an unstaged change for
``--write``; nothing is written then. ``--self-test`` runs the script on its probe inputs and exits 0 when every probe
gives its expected result, else 1.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import difflib
import io
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import black

#: The module the names leave.
OLD_HOME = "suites.language.scope_oracle"
#: Each owner and the names it owns, in the order the new imports take.
OWNERS = {
    "testkit.oracle.language": (
        "Decision",
        "CONSTANT",
        "GLOBAL",
        "PER_ROW",
        "RelationColumns",
        "key_value",
        "ScopeError",
    ),
    "testkit.oracle.scoped": ("Reduce", "Nested", "Scoped", "ScopedObjective", "RowClause", "SumClause", "Objective"),
    "testkit.cases.scoped": ("ScopeModel", "ScopedModel"),
}
_OWNER = {name: module for module, names in OWNERS.items() for name in names}
_MODE = black.Mode(line_length=120, string_normalization=False)
_HERE = Path(__file__).resolve().parent


class Refusal(Exception):
    """A shape the script cannot prove safe to edit: file and line, and why."""


@dataclass(frozen=True)
class Edit:
    """Replace ``source[start:end]`` (bytes) with ``text``."""

    start: int
    end: int
    text: bytes


# --------------------------------------------------------------------------- planning one file


def _offsets(source: bytes) -> list[int]:
    """The byte offset where each line (1-based) starts."""
    starts = [0, 0]
    for index, byte in enumerate(source):
        if byte == 0x0A:
            starts.append(index + 1)
    return starts


def _span(starts: list[int], node: ast.AST) -> tuple[int, int]:
    return starts[node.lineno] + node.col_offset, starts[node.end_lineno] + node.end_col_offset


def _alias(alias: ast.alias) -> str:
    return alias.name if alias.asname is None else f"{alias.name} as {alias.asname}"


def split(node: ast.ImportFrom, where: str) -> list[ast.ImportFrom]:
    """The imports that replace ``node``: one per owner, in ``OWNERS``' order; Refusal on a name no owner holds."""
    by_owner: dict[str, list[ast.alias]] = {module: [] for module in OWNERS}
    for alias in node.names:
        if alias.name not in _OWNER:
            raise Refusal(f"{where}: {alias.name!r} has no owner in OWNERS")
        by_owner[_OWNER[alias.name]].append(ast.alias(name=alias.name, asname=alias.asname))
    return [ast.ImportFrom(module=module, names=names, level=0) for module, names in by_owner.items() if names]


def _refused(node: ast.AST, where: str) -> None:
    """Refusal on a shape of importing the scope oracle the script does not rewrite."""
    if isinstance(node, ast.Import) and any(alias.name == OLD_HOME for alias in node.names):
        raise Refusal(f"{where}: import {OLD_HOME}")
    if isinstance(node, ast.ImportFrom) and node.level and (node.module or "").endswith("scope_oracle"):
        raise Refusal(f"{where}: a relative import of the scope oracle")


def _old_imports(tree: ast.AST, relative: str) -> list[ast.ImportFrom]:
    found = []
    for node in ast.walk(tree):
        _refused(node, f"{relative}:{getattr(node, 'lineno', 0)}")
        if isinstance(node, ast.ImportFrom) and node.module == OLD_HOME:
            found.append(node)
    return found


def _import_edit(source: bytes, starts: list[int], node: ast.ImportFrom, where: str) -> Edit:
    start, end = _span(starts, node)
    indent = source[starts[node.lineno] : start]
    line_end = source.find(b"\n", end)
    tail = source[end : len(source) if line_end < 0 else line_end]
    if indent.strip() or (tail.strip() and not tail.strip().startswith(b"#")):
        raise Refusal(f"{where}: an import that shares its line with other code")
    if b"#" in source[start:end]:
        raise Refusal(f"{where}: a comment inside the import")
    lines = [f"from {new.module} import {', '.join(map(_alias, new.names))}" for new in split(node, where)]
    return Edit(start, end, ("\n" + indent.decode()).join(lines).encode())


def plan(relative: str, source: bytes) -> list[Edit]:
    """The edits of one file; Refusal on a shape it cannot edit."""
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise Refusal(f"{relative}:{error.lineno}: does not parse") from None
    starts = _offsets(source)
    return [_import_edit(source, starts, node, f"{relative}:{node.lineno}") for node in _old_imports(tree, relative)]


def apply(source: bytes, edits: list[Edit]) -> bytes:
    out, at = [], 0
    for edit in sorted(edits, key=lambda e: e.start):
        out += [source[at : edit.start], edit.text]
        at = edit.end
    return b"".join(out + [source[at:]])


# --------------------------------------------------------------------------- the self-check


class _Expected(ast.NodeTransformer):
    """The edits made on the tree."""

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST | list[ast.AST]:
        if node.module != OLD_HOME:
            return node
        return split(node, "the self-check")


def checked(relative: str, source: bytes, new: bytes) -> None:
    try:
        got = ast.parse(new)
    except SyntaxError:
        raise Refusal(f"{relative}: the edited file does not parse") from None
    if ast.dump(got) != ast.dump(_Expected().visit(ast.parse(source))):
        raise Refusal(f"{relative}: the edited file's tree is not the old tree with the planned edits")


def formatted(old: bytes, new: bytes) -> bytes:
    """``new`` through Black when ``old`` was Black-clean."""
    text = old.decode()
    try:
        clean = black.format_str(text, mode=_MODE) == text
    except black.InvalidInput:
        clean = False
    return black.format_str(new.decode(), mode=_MODE).encode() if clean else new


# --------------------------------------------------------------------------- the run


def python_files(root: Path) -> list[Path]:
    def skipped(path: Path) -> bool:
        parts = path.relative_to(root).parts
        return any(p.startswith(".") or p == "__pycache__" for p in parts) or path.resolve().is_relative_to(_HERE)

    return sorted(path for path in root.rglob("*.py") if not skipped(path))


def changes(root: Path) -> dict[Path, tuple[bytes, bytes]]:
    """Every file the run changes: its old and new bytes; Refusal on the first file it cannot edit."""
    out = {}
    for path in python_files(root):
        relative = path.relative_to(root).as_posix()
        source = path.read_bytes()
        edits = plan(relative, source)
        if not edits:
            continue
        new = apply(source, edits)
        checked(relative, source, new)
        new = formatted(source, new)
        checked(relative, source, new)
        out[path] = (source, new)
    return out


def dirty(root: Path, ignored: Path = _HERE) -> list[str]:
    """Unstaged changes and untracked files under ``root``, outside ``ignored`` (this script's folder)."""
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", "."],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    top = Path(
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()
    )
    found = []
    for line in status.splitlines():
        path = (top / line[3:]).resolve()
        if line[1] != " " and not path.is_relative_to(ignored.resolve()):
            found.append(line)
    return found


def run(root: Path, write: bool) -> int:
    try:
        found = changes(root)
    except (Refusal, OSError, ValueError) as error:
        print(f"refused: {error}")
        return 2
    if write:
        unstaged = dirty(root)
        if unstaged:
            print("refused: --write needs a tree with no unstaged change or untracked file:\n" + "\n".join(unstaged))
            return 2
        for path, (_, new) in found.items():
            path.write_bytes(new)
        print(f"wrote {len(found)} files")
        return 0
    for path, (old, new) in found.items():
        name = path.relative_to(root).as_posix()
        diff = difflib.unified_diff(old.decode().splitlines(True), new.decode().splitlines(True), name, name)
        sys.stdout.writelines(diff)
    print(f"{len(found)} files to change")
    return 1 if found else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root", type=Path, nargs="?")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.root is None:
        parser.error("give ROOT, or --self-test")
    return run(args.root, args.write)


# --------------------------------------------------------------------------- self-test

_SPLIT = """\
import pytest
from suites.language.scope_oracle import CONSTANT, Decision, Reduce, Scoped, ScopedModel, ScopedObjective  # noqa: F401
from testkit.oracle.model import ObjSense
"""
_SPLIT_AFTER = """\
import pytest
from testkit.oracle.language import CONSTANT, Decision
from testkit.oracle.scoped import Reduce, Scoped, ScopedObjective
from testkit.cases.scoped import ScopedModel  # noqa: F401
from testkit.oracle.model import ObjSense
"""
_NESTED = """\
def test_a():
    from suites.language.scope_oracle import (
        ScopeModel as Model,
        RowClause,
        GLOBAL,
    )

    return Model, RowClause, GLOBAL
"""
_NESTED_AFTER = """\
def test_a():
    from testkit.oracle.language import GLOBAL
    from testkit.oracle.scoped import RowClause
    from testkit.cases.scoped import ScopeModel as Model

    return Model, RowClause, GLOBAL
"""
_LONG = """\
from suites.language.scope_oracle import (
    CONSTANT,
    GLOBAL,
    PER_ROW,
    Decision as LanguageDecision,
    RelationColumns,
    key_value,
    ScopeError,
    Reduce,
)
"""
_LONG_AFTER = """\
from testkit.oracle.language import (
    CONSTANT,
    GLOBAL,
    PER_ROW,
    Decision as LanguageDecision,
    RelationColumns,
    key_value,
    ScopeError,
)
from testkit.oracle.scoped import Reduce
"""
_MODULE = "from suites.language import scope_oracle as scope\n\nscope.Reduce\n"

#: (label, file name, source, expected exit, expected source after --write or None, text the output holds)
_CASES = [
    ("one import split among the owners", "t.py", _SPLIT, 1, _SPLIT_AFTER, "1 files to change"),
    ("a nested import keeps its indentation and aliases", "n.py", _NESTED, 1, _NESTED_AFTER, "1 files to change"),
    ("Black reformats a clean file", "l.py", _LONG, 1, _LONG_AFTER, "1 files to change"),
    (
        "a file Black would change is left as edited",
        "b.py",
        "x=1\nfrom suites.language.scope_oracle import Decision\n",
        1,
        "x=1\nfrom testkit.oracle.language import Decision\n",
        "1 files to change",
    ),
    ("an import of the module stays", "m.py", _MODULE, 0, None, "0 files to change"),
    ("a hidden folder is skipped", ".venv/h.py", "from suites.language.scope_oracle import Foo\n", 0, None, "0 files"),
    ("__pycache__ is skipped", "__pycache__/c.py", "from suites.language.scope_oracle import Foo\n", 0, None, "0 f"),
    ("a name with no owner", "u.py", "from suites.language.scope_oracle import Linear\n", 2, None, "'Linear' has no"),
    ("import *", "s.py", "from suites.language.scope_oracle import *\n", 2, None, "'*' has no owner"),
    ("a relative import", "r.py", "from .scope_oracle import Reduce\n", 2, None, "a relative import"),
    ("the module by import", "i.py", "import suites.language.scope_oracle\n", 2, None, "import suites.language"),
    ("shares its line", "x.py", "import os; from suites.language.scope_oracle import Reduce\n", 2, None, "shares"),
    ("code after it", "y.py", "from suites.language.scope_oracle import Reduce; x = 1\n", 2, None, "shares its line"),
    (
        "a comment inside",
        "c.py",
        "from suites.language.scope_oracle import (\n    Reduce,  # a part\n    Scoped,\n)\n",
        2,
        None,
        "a comment inside the import",
    ),
    ("a file that does not parse", "p.py", "def (\n", 2, None, "does not parse"),
]


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _case(work: Path, name: str, source: str, write: bool) -> tuple[int, str, str]:
    root = work / "root"
    (root / name).parent.mkdir(parents=True)
    (root / name).write_text(source, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main([str(root)] + (["--write"] if write else []))
    return code, out.getvalue(), (root / name).read_text(encoding="utf-8")


def _probe(label, name, source, code, after, needle) -> list[str]:
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        status, text, _ = _case(Path(tmp), name, source, write=False)
        if status != code or needle not in text:
            failed.append(f"{label}: dry run exit {status}\n{text}")
    if after is not None:
        with tempfile.TemporaryDirectory() as tmp:
            status, text, written = _case(Path(tmp), name, source, write=True)
            if status != 0 or written != after:
                failed.append(f"{label}: --write exit {status}\n{text}\n{written}")
    return failed


def _write_refusals() -> list[str]:
    """--write refuses an unstaged change and an untracked file, and writes beside a staged one."""
    failed = []
    for label, prepare, code in (
        ("unstaged", lambda root: (root / "t.py").write_text(_SPLIT + "\n", encoding="utf-8"), 2),
        ("untracked", lambda root: (root / "u.py").write_text("x = 1\n", encoding="utf-8"), 2),
        (
            "staged",
            lambda root: ((root / "u.py").write_text("x = 1\n", encoding="utf-8"), _git(root, "add", "u.py")),
            0,
        ),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            (root / "t.py").write_text(_SPLIT, encoding="utf-8")
            _git(root, "init", "-q")
            _git(root, "add", "-A")
            prepare(root)
            with contextlib.redirect_stdout(io.StringIO()):
                status = main([str(root), "--write"])
            if status != code:
                failed.append(f"--write with an {label} file: exit {status}")
    return failed


def _checks() -> list[str]:
    """The self-check refuses a file whose edit changed more than planned, and one that does not parse."""
    failed = []
    old = b"from suites.language.scope_oracle import Decision\n"
    for label, new in (
        ("a changed name", b"from testkit.oracle.language import GLOBAL\n"),
        ("a file that does not parse", b"def (\n"),
    ):
        try:
            checked("c.py", old, new)
            failed.append(f"the self-check passed {label}")
        except Refusal:
            pass
    if any(path.resolve().is_relative_to(_HERE) for path in python_files(_HERE.parents[1])):
        failed.append("the run reads its own folder")
    return failed + _ignored_folder()


def _ignored_folder() -> list[str]:
    """An untracked file in the script's own folder does not stop --write."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _git(root, "init", "-q")
        (root / "migrate").mkdir()
        (root / "migrate" / "new.py").write_text("x = 1\n", encoding="utf-8")
        found = dirty(root, root / "migrate"), dirty(root, root / "elsewhere")
    return [] if found[0] == [] and len(found[1]) == 1 else [f"the ignored folder: {found}"]


def self_test() -> int:
    failed = []
    for case in _CASES:
        failed += _probe(*case)
    failed += _write_refusals() + _checks()
    for failure in failed:
        print(f"self-test FAILED: {failure}")
    total = len(_CASES) + sum(1 for case in _CASES if case[4] is not None) + 3 + 4
    print(f"self-test: {'ok' if not failed else 'FAIL'} ({total} checks, {len(failed)} failed)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
