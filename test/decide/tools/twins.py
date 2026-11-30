"""Write or refresh the twin modules: one ``test_<name>_strict.py`` beside each test module whose tests reach
``compare_solutions``.

A twin module (``testkit/plugins/twins.py``) runs its module's tests again inside ``strictly()``, where
``compare_solutions`` also judges DeciDB's rows against the whole model the oracle solved. For each Python file
``test_<name>.py`` under ROOT/suites (hidden folders, ``__pycache__`` and ``suites/tooling``, the kit's own tests,
which call ``compare_solutions`` on stand-in results, skipped; a twin itself skipped), the script
reads the module's syntax tree: a test function (``test...`` at module level) that is not marked ``large_scale``
reaches ``compare_solutions`` when its source names it, itself or through a function the module defines, at any
depth (the closure ``twins()`` takes at run time); a name the module imports from an engine of ``ENGINES``
(``from testkit.cases.engine import run``, a case table's engine) reaches the name that engine's last call reads, as
``twins()`` reads the global by its ``__module__`` and ``__qualname__``. When one does, the script writes the twin
module from its template (``TEMPLATE``), keeping the ``DEFECTS`` and ``UNJUDGED`` of a twin already there, source text
as it is; a twin equal to what it would write stays. It writes nothing else.

Usage, from the repository root, with the test environment's Python (it provides Black)::

    test/decide/.venv/bin/python3 -B test/decide/tools/twins.py ROOT            # dry run: the twins to write
    test/decide/.venv/bin/python3 -B test/decide/tools/twins.py ROOT --write    # write them
    test/decide/.venv/bin/python3 -B test/decide/tools/twins.py --self-test     # the built-in probes

It runs again after a merge of ``master``, so a new test module gets its twin and a twin its module's new tests.
``--write`` runs only when git reports no unstaged change under ROOT outside this script's folder and outside the twin
modules themselves (they are its output, written before they are committed). Exit status: 0 nothing to write, or every
twin written; 1 a dry run with twins to write; 2 a test module that does not parse, a twin whose module reaches
``compare_solutions`` no more (remove it by hand: its ``DEFECTS`` name defects), a twin whose ``DEFECTS`` or
``UNJUDGED`` is not one assignment, or an unstaged change for ``--write``; nothing is written then. ``--self-test``
runs the script on its probe trees and exits 0 when every probe gives its expected result, else 1.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import io
import subprocess
import sys
import tempfile
from pathlib import Path

import black

#: The name a test reaches to get a twin.
REACHING = frozenset({"compare_solutions"})
#: The engines whose call reaches a name, by (module, name), as ``testkit/plugins/twins.py`` states them.
ENGINES = {("testkit.cases.engine", "run"): "compare_solutions"}
LARGE_SCALE = "large_scale"
_MODE = black.Mode(line_length=120, string_normalization=False)
_HERE = Path(__file__).resolve().parent

TEMPLATE = '''\
"""The twin of `{name}.py`: its tests that reach `compare_solutions`, run again and judged
against the oracle's whole model (`testkit/plugins/twins.py`). Written by `tools/twins.py`, which keeps
`DEFECTS` and `UNJUDGED`."""

from {package} import {name} as _module
from testkit.plugins.twins import {imports}

DEFECTS = {defects}
UNJUDGED = {unjudged}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
'''


class Refusal(Exception):
    """A file the script cannot handle: its path, and why."""


# --------------------------------------------------------------------------- reaching


def _marked_large_scale(function: ast.FunctionDef) -> bool:
    return any(
        isinstance(node, ast.Attribute) and node.attr == LARGE_SCALE
        for decorator in function.decorator_list
        for node in ast.walk(decorator)
    )


def _names(node: ast.AST) -> set[str]:
    found = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            found.add(child.id)
        elif isinstance(child, ast.Attribute):
            found.add(child.attr)
    return found


def engine_names(tree: ast.Module) -> set[str]:
    """The names the module binds, at module level, to an engine of ``ENGINES`` whose call reaches ``REACHING``."""
    return {
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if ENGINES.get((node.module, alias.name)) in REACHING
    }


def reaching_tests(tree: ast.Module) -> list[str]:
    """The module-level test functions that reach ``REACHING`` through the module's own functions, or call an engine
    that does, not large_scale."""
    functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    names = {name: _names(node) for name, node in functions.items()}
    reached = REACHING | engine_names(tree)

    def reaches(name: str) -> bool:
        seen, todo = set(), [name]
        while todo:
            current = todo.pop()
            if current in seen:
                continue
            seen.add(current)
            if names[current] & reached:
                return True
            todo += [called for called in names[current] if called in functions]
        return False

    return [
        name
        for name, node in functions.items()
        if name.startswith("test") and not _marked_large_scale(node) and reaches(name)
    ]


# --------------------------------------------------------------------------- one twin


def _kept(twin: Path) -> dict[str, str]:
    """The source text of an existing twin's ``DEFECTS`` and ``UNJUDGED``; Refusal when one is not one assignment."""
    if not twin.exists():
        return {"DEFECTS": "{}", "UNJUDGED": "{}"}
    source = twin.read_text(encoding="utf-8")
    tree = ast.parse(source)
    kept = {}
    for name in ("DEFECTS", "UNJUDGED"):
        values = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == [name]
        ]
        if len(values) != 1:
            raise Refusal(f"{twin}: {name} is not one assignment")
        kept[name] = ast.get_source_segment(source, values[0])
    return kept


def twin_text(root: Path, module: Path, kept: dict[str, str]) -> str:
    relative = module.relative_to(root).with_suffix("")
    imports = "Defect, twins" if "Defect(" in kept["DEFECTS"] else "twins"
    text = TEMPLATE.format(
        name=relative.name,
        package=".".join(relative.parent.parts),
        imports=imports,
        defects=kept["DEFECTS"],
        unjudged=kept["UNJUDGED"],
    )
    return black.format_str(text, mode=_MODE)


def twin_path(module: Path) -> Path:
    return module.with_name(f"{module.stem}_strict.py")


def is_twin(path: Path) -> bool:
    return path.stem.endswith("_strict")


# --------------------------------------------------------------------------- the run


def test_modules(root: Path) -> list[Path]:
    suites = root / "suites"

    def skipped(path: Path) -> bool:
        parts = path.relative_to(suites).parts
        return parts[0] == "tooling" or any(p.startswith(".") or p == "__pycache__" for p in parts)

    return sorted(p for p in suites.rglob("test_*.py") if not skipped(p))


def plan(root: Path) -> dict[Path, str]:
    """Each twin to write, with its text; Refusal on a module that does not parse or a twin left without its tests."""
    writes = {}
    for path in test_modules(root):
        if is_twin(path):
            module = path.with_name(path.name.removesuffix("_strict.py") + ".py")
            if not module.exists():
                raise Refusal(f"{path}: a twin without its module")
            continue
        try:
            tree = ast.parse(path.read_bytes())
        except SyntaxError as error:
            raise Refusal(f"{path}:{error.lineno}: does not parse") from None
        twin = twin_path(path)
        if not reaching_tests(tree):
            if twin.exists():
                raise Refusal(f"{twin}: its module reaches compare_solutions no more; remove the twin by hand")
            continue
        text = twin_text(root, path, _kept(twin))
        if not twin.exists() or twin.read_text(encoding="utf-8") != text:
            writes[twin] = text
    return writes


def dirty(root: Path, ignored: Path = _HERE) -> list[str]:
    """Unstaged changes and untracked files under ``root``, outside ``ignored`` and the twin modules."""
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
        if line[1] != " " and not path.is_relative_to(ignored.resolve()) and not is_twin(path):
            found.append(line)
    return found


def run(root: Path, write: bool) -> int:
    try:
        writes = plan(root)
    except (Refusal, OSError, ValueError) as error:
        print(f"refused: {error}")
        return 2
    if write:
        unstaged = dirty(root)
        if unstaged:
            print("refused: --write needs a tree with no unstaged change or untracked file:\n" + "\n".join(unstaged))
            return 2
        for path, text in writes.items():
            path.write_text(text, encoding="utf-8")
        print(f"wrote {len(writes)} twins")
        return 0
    for path in writes:
        print(f"would write {path.relative_to(root).as_posix()}")
    print(f"{len(writes)} twins to write")
    return 1 if writes else 0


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

_REACHES = '''\
from testkit.judge.answer import compare_solutions


def _check(rows):
    _deeper(rows)


def _deeper(rows):
    compare_solutions(rows)


def test_through_a_helper():
    _check([])


def test_alone():
    assert True
'''
_LARGE = '''\
import pytest


@pytest.mark.large_scale
def test_big(compare_solutions):
    compare_solutions()
'''
_KEPT = '''\
"""Old."""

from suites.pkg import test_a as _module
from testkit.plugins.twins import Defect, twins

DEFECTS = {"test_through_a_helper": Defect("BUG-55", "a wrong answer")}
UNJUDGED = {}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
'''

_ENGINE = """\
import pytest

from testkit.cases.engine import run as run_case

CASES = []


@pytest.mark.parametrize("case", CASES)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run_case(case, decidb_cli, duckdb_conn, oracle_solver)
"""

#: (label, files under ROOT, exit of the dry run, the twin's text after --write holds, a line the output holds)
_CASES = [
    (
        "a module that reaches through a helper",
        {"suites/pkg/test_a.py": _REACHES},
        1,
        ("from suites.pkg import test_a as _module\n", "from testkit.plugins.twins import twins\n"),
        "would write suites/pkg/test_a_strict.py",
    ),
    ("a module that does not reach", {"suites/pkg/test_b.py": "def test_b():\n    pass\n"}, 0, None, "0 twins"),
    ("a large_scale test is left out", {"suites/pkg/test_c.py": _LARGE}, 0, None, "0 twins"),
    (
        "an existing twin keeps its defects",
        {"suites/pkg/test_a.py": _REACHES, "suites/pkg/test_a_strict.py": _KEPT},
        1,
        ('Defect("BUG-55", "a wrong answer")', "from testkit.plugins.twins import Defect, twins\n"),
        "would write",
    ),
    (
        "a helper alone does not reach",
        {"suites/pkg/test_a.py": "def _h():\n    compare_solutions\n\n\ndef test_x():\n    pass\n"},
        0,
        None,
        "0 twins",
    ),
    (
        "an attribute reaches",
        {"suites/pkg/test_a.py": "def test_x(m):\n    m.compare_solutions()\n"},
        1,
        ("from suites.pkg import test_a",),
        "would write",
    ),
    (
        "a twin of a module that reaches no more",
        {"suites/pkg/test_b.py": "def test_b():\n    pass\n", "suites/pkg/test_b_strict.py": _KEPT},
        2,
        None,
        "reaches compare_solutions no more",
    ),
    ("a twin without its module", {"suites/pkg/test_d_strict.py": _KEPT}, 2, None, "a twin without its module"),
    (
        "a twin whose DEFECTS is not one assignment",
        {
            "suites/pkg/test_a.py": _REACHES,
            "suites/pkg/test_a_strict.py": "DEFECTS = {}\nDEFECTS = {}\nUNJUDGED = {}\n",
        },
        2,
        None,
        "DEFECTS is not one",
    ),
    ("a module that does not parse", {"suites/pkg/test_e.py": "def (\n"}, 2, None, "does not parse"),
    (
        "a case table's engine reaches",
        {"suites/pkg/test_a.py": _ENGINE},
        1,
        ("from suites.pkg import test_a as _module\n",),
        "would write suites/pkg/test_a_strict.py",
    ),
    (
        "a run from elsewhere does not reach",
        {"suites/pkg/test_a.py": _ENGINE.replace("testkit.cases.engine", "subprocess")},
        0,
        None,
        "0 twins",
    ),
    ("a hidden folder is skipped", {"suites/.hidden/test_f.py": "def (\n"}, 0, None, "0 twins"),
    ("__pycache__ is skipped", {"suites/__pycache__/test_g.py": "def (\n"}, 0, None, "0 twins"),
    ("the kit's own tests are skipped", {"suites/tooling/test_h.py": _REACHES}, 0, None, "0 twins"),
]


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _tree(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")


def _main(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(list(argv))
    return code, out.getvalue()


def _probe(label, files, code, after, needle) -> list[str]:
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _tree(root, files)
        status, text = _main(str(root))
        if status != code or needle not in text:
            failed.append(f"{label}: dry run exit {status}\n{text}")
        if after is not None:
            status, text = _main(str(root), "--write")
            written = (root / "suites/pkg/test_a_strict.py").read_text(encoding="utf-8")
            again, _ = _main(str(root))
            if status != 0 or not all(needle in written for needle in after) or again != 0:
                failed.append(f"{label}: --write exit {status}, then {again}\n{text}\n{written}")
    return failed


def _write_refusals() -> list[str]:
    """--write refuses an unstaged change, and writes beside an untracked twin and the script's own folder."""
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _tree(root, {"suites/pkg/test_a.py": _REACHES})
        (root / "suites/pkg/test_a.py").write_text(_REACHES + "\n", encoding="utf-8")
        status, text = _main(str(root), "--write")
        if status != 2 or "refused: --write needs" not in text or (root / "suites/pkg/test_a_strict.py").exists():
            failed.append(f"--write with an unstaged change: exit {status}\n{text}")
    for label, extra, code in (
        ("an unstaged change", "suites/pkg/test_b.py", 2),
        ("an untracked twin", "suites/pkg/test_z_strict.py", 0),
        ("the ignored folder", "migrate/new.py", 0),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _tree(root, {"suites/pkg/test_a.py": _REACHES, "suites/pkg/test_b.py": "x = 1\n"})
            (root / extra).parent.mkdir(parents=True, exist_ok=True)
            (root / extra).write_text("x = 2\n", encoding="utf-8")
            if extra.endswith("_strict.py"):
                (root / "suites/pkg/test_z.py").write_text(_REACHES, encoding="utf-8")
                _git(root, "add", "suites/pkg/test_z.py")
            found = dirty(root, root / "migrate")
            status = 2 if found else 0
            if status != code:
                failed.append(f"--write with {label}: {found}")
    return failed


def self_test() -> int:
    failed = []
    for case in _CASES:
        failed += _probe(*case)
    failed += _write_refusals()
    for failure in failed:
        print(f"self-test FAILED: {failure}")
    total = len(_CASES) + sum(1 for case in _CASES if case[3] is not None) + 4
    print(f"self-test: {'ok' if not failed else 'FAIL'} ({total} checks, {len(failed)} failed)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
