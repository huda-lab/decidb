"""Point the DECIDE Python tests at the one judge: the language oracle's ``.judge(`` calls and the brute-force judges.

Phase 4 of the test-suite redesign moves ``AnrModel.judge`` to ``testkit/judge/answer.py`` as
``judge_language(model, answer, clauses, objective)``, and ``judge`` and ``judge_rows`` from
``testkit/oracle/brute_force.py`` to the same module (``judge`` as ``judge_assignment``). In each Python file under
ROOT (hidden folders, ``__pycache__`` and this script's own folder skipped), the script makes three edits:

1. A call ``R.judge(a, c, o)`` that the recording (``--sites``) lists with receivers that are all ``AnrModel``
   becomes ``judge_language(R, a, c, o)``. A call the recording lists with any other receiver (the scope oracle's
   ``ScopeModel``, a test's own class) stays. A ``.judge(`` call the recording does not list, a listed call whose
   receivers are of both kinds, and a rewritten call without exactly three positional arguments stop the run.
2. An import ``from testkit.oracle.brute_force import ...``, at any depth, hands ``judge_rows`` and ``judge`` to
   ``from testkit.judge.answer import ...`` (``judge`` as ``judge_assignment``, under the name the file gave it:
   ``judge_assignment as judge``); the names that stay (``optimum``, ``assert_none_feasible``) keep a brute-force
   import on the next line, at the same indentation.
3. A file edited by rule 1 gets ``from testkit.judge.answer import judge_language`` after its last module-level
   import, unless it already has it.

The recording is the JSON a run writes with a plugin that notes, for every ``.judge(`` call, the call expression's
start (line and column, as ``ast.Call`` gives them, relative to ROOT) and whether its receiver is an ``AnrModel``:
``{"sites": [{"file", "line", "col", "receiver", "anr_model"}]}``, one record per site and receiver class.

Each edit replaces only the source bytes of the node it changes, so every other line stays byte for byte. A changed
file that was Black-clean before is then formatted with Black, with the repository's options (120 columns, string
normalization off); one that was not is left as edited. Every changed file is checked before anything is written: its
new syntax tree must equal the old tree with the same three edits made on the tree. A dry run prints the unified diff
of every change.

Usage, from the repository root, with the test environment's Python (it provides Black)::

    test/decide/.venv/bin/python3 -B p4_judges.py ROOT --sites SITES.json           # dry run
    test/decide/.venv/bin/python3 -B p4_judges.py ROOT --sites SITES.json --write   # apply it
    test/decide/.venv/bin/python3 -B p4_judges.py --self-test                       # the built-in probes

``--write`` runs only when git reports no unstaged change and no untracked file under ROOT outside this script's
folder. Exit status: 0 nothing to change, or every change written; 1 a dry run with changes pending; 2 a site the
recording does not list or cannot be rewritten, a statement the script cannot edit alone on its lines, a file that
does not parse or fails its self-check, or an unstaged change for ``--write``; nothing is written then.
``--self-test`` runs the script on its probe inputs and exits 0 when every probe gives its expected result, else 1.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import difflib
import io
import json
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import black

#: The module the moved judges leave, and the one they move to.
OLD_HOME = "testkit.oracle.brute_force"
NEW_HOME = "testkit.judge.answer"
#: The names that move, by their old name: the new name.
MOVED = {"judge_rows": "judge_rows", "judge": "judge_assignment"}
#: The import rule 3 adds.
LANGUAGE_IMPORT = f"from {NEW_HOME} import judge_language"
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


# --------------------------------------------------------------------------- the recording


def read_sites(path: Path) -> dict[tuple[str, int, int], set[bool]]:
    """Each recorded site (file, line, column): whether its receivers are AnrModels, one entry per receiver class."""
    sites: dict[tuple[str, int, int], set[bool]] = defaultdict(set)
    for record in json.loads(path.read_text(encoding="utf-8"))["sites"]:
        sites[(record["file"], int(record["line"]), int(record["col"]))].add(bool(record["anr_model"]))
    return sites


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


def _judge_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "judge"
    ]


def _rewritten(call: ast.Call, where: str, kinds: set[bool] | None) -> bool:
    """Whether rule 1 rewrites ``call``; Refusal when the recording does not settle it or the call has another shape."""
    if kinds is None:
        raise Refusal(f"{where}: a .judge( call the recording does not list")
    if len(kinds) != 1:
        raise Refusal(f"{where}: a .judge( call the recording lists with receivers of both kinds")
    if not kinds.pop():
        return False
    if call.keywords or len(call.args) != 3 or any(isinstance(arg, ast.Starred) for arg in call.args):
        raise Refusal(f"{where}: an AnrModel .judge( call without exactly three positional arguments")
    return True


def _call_edit(source: bytes, starts: list[int], call: ast.Call, where: str) -> Edit:
    start, func_end = _span(starts, call.func)
    receiver_start, receiver_end = _span(starts, call.func.value)
    opening = source.index(b"(", func_end)
    if source[func_end:opening].strip():
        raise Refusal(f"{where}: text between .judge and its parenthesis")
    receiver = source[receiver_start:receiver_end]
    return Edit(start, opening + 1, b"judge_language(" + receiver + b", ")


def _alone(source: bytes, starts: list[int], node: ast.stmt, where: str) -> tuple[int, int, bytes]:
    """The statement's span and its indentation, when nothing else shares its lines."""
    start, end = _span(starts, node)
    indent = source[starts[node.lineno] : start]
    line_end = source.find(b"\n", end)
    tail = source[end : len(source) if line_end < 0 else line_end]
    if indent.strip() or (tail.strip() and not tail.strip().startswith(b"#")):
        raise Refusal(f"{where}: an import that shares its line with other code")
    return start, end, indent


def _alias(alias: ast.alias) -> str:
    return alias.name if alias.asname is None else f"{alias.name} as {alias.asname}"


def split_import(node: ast.ImportFrom) -> tuple[list[ast.alias], list[ast.alias]]:
    """The names an old import hands to the new home (renamed, under the file's own name), and those it keeps."""
    moved, kept = [], []
    for alias in node.names:
        if alias.name in MOVED:
            new = MOVED[alias.name]
            local = alias.asname or alias.name
            moved.append(ast.alias(name=new, asname=None if local == new else local))
        else:
            kept.append(alias)
    return moved, kept


def _kept_first(node: ast.ImportFrom) -> bool:
    """Whether the import's first name stays, so that its line comes first and the names keep the order they bind in."""
    return node.names[0].name not in MOVED


def _import_edit(source: bytes, starts: list[int], node: ast.ImportFrom, where: str) -> Edit | None:
    moved, kept = split_import(node)
    if not moved:
        return None
    start, end, indent = _alone(source, starts, node, where)
    lines = [f"from {NEW_HOME} import {', '.join(map(_alias, moved))}"]
    if kept:
        lines.append(f"from {OLD_HOME} import {', '.join(map(_alias, kept))}")
    if kept and _kept_first(node):
        lines.reverse()
    return Edit(start, end, ("\n" + indent.decode()).join(lines).encode())


def _old_imports(tree: ast.AST) -> list[ast.ImportFrom]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == OLD_HOME]


def _has_language_import(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == NEW_HOME
        and any(a.name == "judge_language" for a in node.names)
        for node in tree.body
    )


def _language_import_edit(source: bytes, starts: list[int], tree: ast.Module, where: str) -> Edit:
    imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    if not imports:
        raise Refusal(f"{where}: no module-level import to add judge_language after")
    _alone(source, starts, imports[-1], where)
    line_end = source.find(b"\n", _span(starts, imports[-1])[1])
    at = len(source) if line_end < 0 else line_end
    return Edit(at, at, b"\n" + LANGUAGE_IMPORT.encode())


def plan(relative: str, source: bytes, sites: dict[tuple[str, int, int], set[bool]]) -> tuple[list[Edit], set]:
    """The edits of one file, and the positions of the calls rule 1 rewrites; Refusal on a shape it cannot edit."""
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise Refusal(f"{relative}:{error.lineno}: does not parse") from None
    starts = _offsets(source)
    edits, rewritten = [], set()
    for call in _judge_calls(tree):
        position = (relative, call.lineno, call.col_offset)
        where = f"{relative}:{call.lineno}"
        kinds = sites.get(position)
        if _rewritten(call, where, None if kinds is None else set(kinds)):
            edits.append(_call_edit(source, starts, call, where))
            rewritten.add((call.lineno, call.col_offset))
    for node in _old_imports(tree):
        edit = _import_edit(source, starts, node, f"{relative}:{node.lineno}")
        if edit is not None:
            edits.append(edit)
    if rewritten and not _has_language_import(tree):
        edits.append(_language_import_edit(source, starts, tree, relative))
    return edits, rewritten


def apply(source: bytes, edits: list[Edit]) -> bytes:
    out, at = [], 0
    for edit in sorted(edits, key=lambda e: (e.start, e.end)):
        if edit.start < at:
            raise Refusal("two edits overlap")
        out += [source[at : edit.start], edit.text]
        at = edit.end
    return b"".join(out + [source[at:]])


# --------------------------------------------------------------------------- the self-check


class _Expected(ast.NodeTransformer):
    """The three edits made on the tree."""

    def __init__(self, rewritten: set) -> None:
        self.rewritten = rewritten

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        judge = isinstance(node.func, ast.Attribute) and node.func.attr == "judge"
        if judge and (node.lineno, node.col_offset) in self.rewritten:
            return ast.Call(
                func=ast.Name("judge_language", ast.Load()), args=[node.func.value, *node.args], keywords=[]
            )
        return node

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST | list[ast.AST]:
        if node.module != OLD_HOME:
            return node
        moved, kept = split_import(node)
        if not moved:
            return node
        new = [ast.ImportFrom(module=NEW_HOME, names=moved, level=0)]
        new += [ast.ImportFrom(module=OLD_HOME, names=kept, level=0)] if kept else []
        return new[::-1] if kept and _kept_first(node) else new


def expected_tree(source: bytes, rewritten: set) -> ast.Module:
    tree = ast.parse(source)
    had = _has_language_import(tree)
    tree = _Expected(rewritten).visit(tree)
    if rewritten and not had:
        last = max(i for i, node in enumerate(tree.body) if isinstance(node, (ast.Import, ast.ImportFrom)))
        tree.body.insert(last + 1, ast.parse(LANGUAGE_IMPORT).body[0])
    return tree


def checked(relative: str, source: bytes, new: bytes, rewritten: set) -> None:
    try:
        got = ast.parse(new)
    except SyntaxError:
        raise Refusal(f"{relative}: the edited file does not parse") from None
    if ast.dump(got) != ast.dump(expected_tree(source, rewritten)):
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


def changes(root: Path, sites: dict) -> dict[Path, tuple[bytes, bytes]]:
    """Every file the run changes: its old and new bytes; Refusal on the first file it cannot edit."""
    out = {}
    for path in python_files(root):
        relative = path.relative_to(root).as_posix()
        source = path.read_bytes()
        edits, rewritten = plan(relative, source, sites)
        if not edits:
            continue
        new = apply(source, edits)
        checked(relative, source, new, rewritten)
        new = formatted(source, new)
        checked(relative, source, new, rewritten)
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


def run(root: Path, sites_path: Path, write: bool) -> int:
    try:
        sites = read_sites(sites_path)
        found = changes(root, sites)
    except (Refusal, OSError, KeyError, ValueError) as error:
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
    parser.add_argument("--sites", type=Path, help="the recording of each .judge( call's receivers")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.root is None or args.sites is None:
        parser.error("give ROOT and --sites, or --self-test")
    return run(args.root, args.sites, args.write)


# --------------------------------------------------------------------------- self-test

_LANGUAGE = """\
import pytest
from testkit.oracle.language import AnrModel


def test_a(model, answer, clauses, goal):
    reached = model.judge(answer, clauses, goal)
    assert scope.judge(answer, clauses, goal) == reached
    case.model().judge(answer, clauses, goal)
"""
_LANGUAGE_AFTER = """\
import pytest
from testkit.oracle.language import AnrModel
from testkit.judge.answer import judge_language


def test_a(model, answer, clauses, goal):
    reached = judge_language(model, answer, clauses, goal)
    assert scope.judge(answer, clauses, goal) == reached
    judge_language(case.model(), answer, clauses, goal)
"""
_IMPORTS = """\
from testkit.oracle.brute_force import judge, judge_rows, optimum
from testkit.oracle.brute_force import assert_none_feasible  # stays
from testkit.oracle.brute_force import judge as start_judge  # moves


def test_b():
    from testkit.oracle.brute_force import judge_rows as rows

    rows([], {}, bool, len)
"""
_IMPORTS_AFTER = """\
from testkit.judge.answer import judge_assignment as judge, judge_rows
from testkit.oracle.brute_force import optimum
from testkit.oracle.brute_force import assert_none_feasible  # stays
from testkit.judge.answer import judge_assignment as start_judge  # moves


def test_b():
    from testkit.judge.answer import judge_rows as rows

    rows([], {}, bool, len)
"""
_LONG = (
    "from testkit.oracle.language import AnrModel\n"
    "from testkit.judge.answer import judge_language\n\n\n"
    "def test_c(model):\n"
    "    assert model.judge(answer_with_a_name_long_enough(cli, sql), the_clauses_of_this_test, the_objective_of_it) == 1\n"
)
_LONG_AFTER = (
    "from testkit.oracle.language import AnrModel\n"
    "from testkit.judge.answer import judge_language\n\n\n"
    "def test_c(model):\n"
    "    assert (\n"
    "        judge_language(model, answer_with_a_name_long_enough(cli, sql), the_clauses_of_this_test, the_objective_of_it)\n"
    "        == 1\n"
    "    )\n"
)
_SITES = [("t.py", 6, 14, True), ("t.py", 7, 11, False), ("t.py", 8, 4, True), ("l.py", 6, 11, True)]

#: (label, file name, source, sites, expected exit, expected source after --write or None, text the output holds)
_CASES = [
    ("rule 1 and rule 3", "t.py", _LANGUAGE, _SITES, 1, _LANGUAGE_AFTER, "1 files to change"),
    ("rule 2 at any depth", "i.py", _IMPORTS, [], 1, _IMPORTS_AFTER, "+from testkit.judge.answer import judge_ass"),
    (
        "a name that stays first keeps its line first",
        "f.py",
        "from testkit.oracle.brute_force import assert_none_feasible, judge_rows\n",
        [],
        1,
        "from testkit.oracle.brute_force import assert_none_feasible\nfrom testkit.judge.answer import judge_rows\n",
        "1 files to change",
    ),
    ("Black reformats a clean file, rule 3 once", "l.py", _LONG, _SITES, 1, _LONG_AFTER, "1 files to change"),
    ("nothing to change", "n.py", "from testkit.oracle.brute_force import optimum\n", [], 0, None, "0 files"),
    ("an unlisted site", "t.py", _LANGUAGE, _SITES[1:], 2, None, "t.py:6: a .judge( call the recording does not"),
    ("both kinds", "t.py", _LANGUAGE, _SITES + [("t.py", 6, 14, False)], 2, None, "receivers of both kinds"),
    (
        "a file Black would change is left as edited",
        "b.py",
        "import x\nm.judge(a,b,c)\n",
        [("b.py", 2, 0, True)],
        1,
        "import x\nfrom testkit.judge.answer import judge_language\njudge_language(m, a,b,c)\n",
        "1 files to change",
    ),
    ("a hidden folder is skipped", ".venv/h.py", "m.judge(a)\n", [], 0, None, "0 files to change"),
    ("__pycache__ is skipped", "__pycache__/c.py", "m.judge(a)\n", [], 0, None, "0 files to change"),
    ("a starred argument", "k.py", "import x\nm.judge(*a, b, c)\n", [("k.py", 2, 0, True)], 2, None, "three"),
    ("a keyword argument", "k.py", "m.judge(a, b, c, extra=d)\nimport x\n", [("k.py", 1, 0, True)], 2, None, "three"),
    ("two arguments", "k.py", "m.judge(a, b)\n", [("k.py", 1, 0, True)], 2, None, "exactly three positional"),
    (
        "text before the parenthesis",
        "p.py",
        "m.judge \\\n(a, b, c)\nimport x\n",
        [("p.py", 1, 0, True)],
        2,
        None,
        "between .judge",
    ),
    ("no import to follow", "q.py", "m.judge(a, b, c)\n", [("q.py", 1, 0, True)], 2, None, "no module-level import"),
    (
        "an import that shares its line",
        "s.py",
        "import os; from testkit.oracle.brute_force import judge\n",
        [],
        2,
        None,
        "shares its line",
    ),
    ("code after an import", "s.py", "from testkit.oracle.brute_force import judge; x = 1\n", [], 2, None, "shares"),
    ("a file that does not parse", "x.py", "def (\n", [], 2, None, "does not parse"),
]


def _sites_file(work: Path, sites: list) -> Path:
    path = work / "sites.json"
    records = [{"file": f, "line": line, "col": col, "receiver": "R", "anr_model": a} for f, line, col, a in sites]
    path.write_text(json.dumps({"sites": records}), encoding="utf-8")
    return path


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _case(work: Path, name: str, source: str, sites: list, write: bool) -> tuple[int, str, str]:
    root = work / "root"
    (root / name).parent.mkdir(parents=True)
    (root / name).write_text(source, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main([str(root), "--sites", str(_sites_file(work, sites))] + (["--write"] if write else []))
    return code, out.getvalue(), (root / name).read_text(encoding="utf-8")


def _probe(label, name, source, sites, code, after, needle) -> list[str]:
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        status, text, _ = _case(Path(tmp), name, source, sites, write=False)
        if status != code or needle not in text:
            failed.append(f"{label}: dry run exit {status}\n{text}")
    if after is not None:
        with tempfile.TemporaryDirectory() as tmp:
            status, text, written = _case(Path(tmp), name, source, sites, write=True)
            if status != 0 or written != after:
                failed.append(f"{label}: --write exit {status}\n{text}\n{written}")
    return failed


def _write_refusals() -> list[str]:
    """--write refuses an unstaged change and an untracked file, and writes beside a staged one."""
    failed = []
    for label, prepare, code in (
        ("unstaged", lambda root: (root / "t.py").write_text(_LANGUAGE + "\n", encoding="utf-8"), 2),
        ("untracked", lambda root: (root / "u.py").write_text("x = 1\n", encoding="utf-8"), 2),
        (
            "staged",
            lambda root: ((root / "u.py").write_text("x = 1\n", encoding="utf-8"), _git(root, "add", "u.py")),
            0,
        ),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            root = work / "root"
            root.mkdir()
            (root / "t.py").write_text(_LANGUAGE, encoding="utf-8")
            _git(root, "init", "-q")
            _git(root, "add", "-A")
            prepare(root)
            with contextlib.redirect_stdout(io.StringIO()):
                status = main([str(root), "--sites", str(_sites_file(work, _SITES)), "--write"])
            if status != code:
                failed.append(f"--write with an {label} file: exit {status}")
    return failed


def _checks() -> list[str]:
    """The self-check refuses a file whose edit changed more than planned, and an overlap of two edits."""
    failed = []
    try:
        new = b"import x\n" + LANGUAGE_IMPORT.encode() + b"\njudge_language(m, a, b, d)\n"
        checked("c.py", b"import x\nm.judge(a, b, c)\n", new, {(2, 0)})
        failed.append("the self-check passed a changed argument")
    except Refusal:
        pass
    try:
        checked("c.py", b"x\n", b"def (\n", set())
        failed.append("the self-check passed a file that does not parse")
    except Refusal:
        pass
    try:
        apply(b"abcdef", [Edit(0, 3, b"x"), Edit(2, 4, b"y")])
        failed.append("two overlapping edits applied")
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
    total = len(_CASES) + sum(1 for case in _CASES if case[5] is not None) + 3 + 5
    print(f"self-test: {'ok' if not failed else 'FAIL'} ({total} checks, {len(failed)} failed)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
