"""The script that re-homes the tests (``tools/rehome.py``), run on small git repositories of its own.

Each test copies a template repository, changes what it needs, and runs the script in this process on the copy, with
a map and a patch kept outside it. The template mirrors the real layout under other names: ``lab/bench`` is the suite's
folder; its old test folder ``checks/`` holds two test files, a helper, an alias forwarder and an empty package file;
beside it are a name forwarder ``shim.py``, a package ``fwd/`` of one alias forwarder, and the kit they forward to.
``docs/`` holds a document with a history passage, a file the script only lists and one it never reads, and
``.claude/`` another file it only lists. The patch removes one test and edits ``pytest.ini``. Git runs as a
subprocess, with a configuration of its own; no test starts DeciDB.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import black
import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "rehome.py"
SPEC = importlib.util.spec_from_file_location("rehome_under_test", TOOL)
REHOME = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = REHOME  # dataclasses look the module up here while the tool's classes are built
SPEC.loader.exec_module(REHOME)

#: Git's settings for every repository of these tests: no user or system configuration, and a fixed author.
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "bench",
    "GIT_AUTHOR_EMAIL": "bench@example.invalid",
    "GIT_COMMITTER_NAME": "bench",
    "GIT_COMMITTER_EMAIL": "bench@example.invalid",
}

ONE = '''"""The first tests."""

from ._helper import VALUE


def test_value():
    assert VALUE == 1
'''

TWO = '''"""The second tests."""

SHARED = 2


def test_kept():
    assert SHARED == 2


def test_gone():
    assert SHARED
'''

#: The second test file as the template's patch leaves it.
TWO_PATCHED = '''"""The second tests."""

SHARED = 2


def test_kept():
    assert SHARED == 2
'''

SHIM = '''"""A name forwarder: each name it offers is a name of the kit."""

from __future__ import annotations

import sys
import types

from kit.harness import run as _run, scaled
from kit.wrapper import Cli as Wrapper


class _Forwarder(types.ModuleType):
    """Writes reach the kit."""


sys.modules[__name__].__class__ = _Forwarder
'''

ALIAS = '''"""An alias forwarder in the old folder."""

import sys

from kit import harness

sys.modules[__name__] = harness
'''

TYPES = '''"""An alias forwarder outside the old folder."""

from __future__ import annotations

import sys

from kit import oracle

sys.modules[__name__] = oracle
'''

CONFTEST = '''"""Fixtures."""

from fwd.types import Sense


def sense():
    return Sense
'''

TEMPLATE = {
    ".gitignore": "__pycache__/\n",
    "outside.txt": "outside the paths the script writes\n",
    ".claude/notes.md": "Run `lab/bench/checks/` alone.\n",
    "docs/guide.md": (
        "# Guide\n\n## History\n\nOnce `checks/test_one.py` held every test.\n\n## After\n\nNothing yet.\n"
    ),
    "docs/agents.md": "Agents run `lab/bench/checks/`.\n",
    "docs/private.md": "Never read: shim.py and test_*.py.\n",
    "lab/Makefile": "check:\n\techo checks\n",
    "lab/bench/README.md": "# Bench\n\nThe tests live in `lab/bench/checks/`.\n",
    "lab/bench/pytest.ini": "[pytest]\ntestpaths = checks\n",
    "lab/bench/conftest.py": CONFTEST,
    "lab/bench/kit/__init__.py": '"""The kit."""\n',
    "lab/bench/kit/oracle.py": '"""The oracle."""\n\nSense = "sense"\n',
    "lab/bench/kit/harness.py": (
        '"""The harness."""\n\n\ndef run():\n    return 0\n\n\ndef scaled(value):\n    return value\n'
    ),
    "lab/bench/kit/wrapper.py": '"""The wrapper."""\n\n\nclass Cli:\n    """A wrapper."""\n',
    "lab/bench/shim.py": SHIM,
    "lab/bench/fwd/__init__.py": '"""Alias forwarders."""\n',
    "lab/bench/fwd/types.py": TYPES,
    "lab/bench/checks/__init__.py": "",
    "lab/bench/checks/_alias.py": ALIAS,
    "lab/bench/checks/_helper.py": '"""A helper."""\n\nVALUE = 1\n',
    "lab/bench/checks/test_one.py": ONE,
    "lab/bench/checks/test_two.py": TWO,
}

#: The hand edits of the template's patch.
EDITS = {"lab/bench/pytest.ini": "[pytest]\ntestpaths = homes\n", "lab/bench/checks/test_two.py": TWO_PATCHED}

MAP = {
    "format": 1,
    "root": "lab/bench",
    "old": "checks",
    "new": "homes",
    "files": {
        "checks/__init__.py": None,
        "checks/_alias.py": None,
        "checks/_helper.py": "homes/alpha/helper.py",
        "checks/test_one.py": "homes/alpha/test_first.py",
        "checks/test_two.py": "homes/beta/test_two.py",
        "fwd/__init__.py": None,
        "fwd/types.py": None,
        "shim.py": None,
    },
    "packages": {"homes": "The tests.", "homes/alpha": "The first folder.", "homes/beta": "The second folder."},
    "removed_tests": ["checks/test_two.py::test_gone"],
    "new_tests": [],
    "same": [],
    "history": [{"file": "docs/guide.md", "start": "## History", "end": "## After"}],
    "scope": {
        "write": ["lab", "docs"],
        "cite": ["docs/**/*.md", "lab/bench/**/*.md", "lab/bench/**/*.py", "lab/bench/**/*.ini"],
        "report_only": [".claude/**", "docs/agents.md"],
        "never": ["docs/private.md", "lab/bench/results"],
    },
}


def git(repo: Path, *arguments: str) -> str:
    """Run git in ``repo`` with the tests' own settings; its output."""
    command = ["git", *arguments]
    completed = subprocess.run(command, cwd=repo, capture_output=True, text=True, env={**os.environ, **GIT_ENV})
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def write(repo: Path, files: dict[str, str | None]) -> None:
    """Write each of ``files`` in ``repo``, or delete it for None."""
    for path, text in files.items():
        target = repo / path
        if text is None:
            target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def make_patch(repo: Path, files: dict[str, str | None]) -> str:
    """The patch that turns HEAD into HEAD with ``files`` written; the tree is left as HEAD has it."""
    write(repo, files)
    git(repo, "add", "-A")
    patch = git(repo, "diff", "--cached")
    git(repo, "reset", "-q", "--hard")
    return patch


@dataclass
class Outcome:
    """What a run of the script returned and printed."""

    code: int
    out: str
    err: str


class Bench:
    """A copy of the template repository, the map and the patch the script reads, and how to run it."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.repo, self.capsys = root / "repo", capsys
        self.map_file, self.patch_file = root / "map.json", root / "edits.patch"
        self.map: object = copy.deepcopy(MAP)

    def commit(self, files: dict[str, str | None]) -> None:
        """Write ``files`` and commit them; the commit is empty when HEAD holds them already."""
        write(self.repo, files)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "change")

    def patch(self, files: dict[str, str | None]) -> None:
        """Make the patch write ``files`` beside the template's own edits."""
        self.patch_file.write_text(make_patch(self.repo, {**EDITS, **files}))

    def run(self, *arguments: str) -> Outcome:
        """Run the script on the copy with the map and the patch; what it returned and printed."""
        self.map_file.write_text(self.map if isinstance(self.map, str) else json.dumps(self.map))
        files = ["--repo", str(self.repo), "--map", str(self.map_file), "--patch", str(self.patch_file)]
        code = REHOME.main([*arguments, *files])
        captured = self.capsys.readouterr()
        return Outcome(code, captured.out, captured.err)

    def move(self) -> None:
        """Write the move and commit it, as the lead does."""
        outcome = self.run("--write")
        assert outcome.code == 0, outcome.err
        git(self.repo, "commit", "-q", "-m", "move")

    def read(self, path: str) -> str:
        """A file of the copy."""
        return (self.repo / path).read_text()

    def status(self) -> list[str]:
        """``git status`` of the copy, one line per path, renames shown as a deletion and an addition."""
        return sorted(git(self.repo, "status", "--porcelain", "--no-renames", "--untracked-files=all").splitlines())


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The template repository, committed once, and its patch beside it."""
    root = tmp_path_factory.mktemp("rehome")
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, TEMPLATE)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    (root / "edits.patch").write_text(make_patch(repo, EDITS))
    return root


@pytest.fixture
def bench(template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Bench:
    """A fresh copy of the template; the script's own git calls read the tests' git settings."""
    for name, value in GIT_ENV.items():
        monkeypatch.setenv(name, value)
    shutil.copytree(template, tmp_path / "bench", symlinks=True)
    return Bench(tmp_path / "bench", capsys)


def planned(bench: Bench, files: dict[str, str | None], path: str) -> str:
    """Commit ``files``, write the move, and read ``path`` as the move left it."""
    bench.commit(files)
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    return bench.read(path)


def cited(bench: Bench, text: str) -> str:
    """A document holding ``text``, as the move rewrites it."""
    return planned(bench, {"docs/cite.md": text + "\n"}, "docs/cite.md").removesuffix("\n")


def refused(bench: Bench, *arguments: str) -> str:
    """Run the script, check that it refused and wrote nothing, and return what it printed on stderr."""
    head = git(bench.repo, "rev-parse", "HEAD")
    before = bench.status()
    outcome = bench.run(*arguments)
    assert outcome.code == 2, outcome.out + outcome.err
    assert outcome.err.endswith("rehome: refused; nothing was written\n"), outcome.err
    assert bench.status() == before and git(bench.repo, "rev-parse", "HEAD") == head
    return outcome.err


def section(out: str, title: str) -> list[str]:
    """The lines of the report listed under ``title``."""
    lines = out.splitlines()
    start = next(n for n, line in enumerate(lines) if line.startswith(f"{title}: "))
    count = int(lines[start].rsplit(": ", 1)[1])
    return [line.strip() for line in lines[start + 1 : start + 1 + count]]


# ---------------------------------------------------------------------------------------------------------------------
# V1, the map
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("data", [{**MAP, "format": 2}, [MAP]], ids=["format-2", "a-list"])
def test_a_map_of_another_format_is_refused(bench, data):
    bench.map = data
    assert "this script reads format 1" in refused(bench)


def test_a_map_that_is_not_json_is_refused(bench):
    bench.map = "{"
    assert "the map cannot be read" in refused(bench)


def test_a_map_that_cannot_be_read_is_refused(bench, capsys):
    absent = bench.map_file.with_name("absent.json")
    assert REHOME.main(["--repo", str(bench.repo), "--map", str(absent), "--patch", str(bench.patch_file)]) == 2
    assert f"rehome: {absent}: the map cannot be read: " in capsys.readouterr().err


@pytest.mark.parametrize(("section_name", "parent"), [("history", None), ("never", "scope")])
def test_a_map_without_a_section_is_refused(bench, section_name, parent):
    del (bench.map[parent] if parent else bench.map)[section_name]
    name = f"{parent}.{section_name}" if parent else section_name
    assert f"the map lacks its section {name}\n" in refused(bench)


@pytest.mark.parametrize("path", ["../escape.py", "/checks/test_one.py", "checks/./test_one.py", "."])
def test_a_path_that_is_not_plain_is_refused(bench, path):
    bench.map["files"][path] = "homes/alpha/test_escape.py"
    assert f"the map names {path!r}, which is not a plain path from root" in refused(bench)


def test_a_path_of_same_that_is_not_plain_is_refused(bench):
    bench.map["same"] = ["checks/../test_one.py"]
    assert "the map names 'checks/../test_one.py', which is not a plain path from root" in refused(bench)


@pytest.mark.parametrize(
    ("where", "destination"),
    [("files", "elsewhere/test_one.py"), ("files", "homes/../test_one.py"), ("new_tests", "elsewhere/test_new.py")],
)
def test_a_destination_outside_the_new_folder_is_refused(bench, where, destination):
    if where == "files":
        bench.map["files"]["checks/test_one.py"] = destination
    else:
        bench.map["new_tests"] = [destination]
    assert f"the map sends a file to {destination!r}, not a .py file under homes/" in refused(bench)


def test_a_destination_that_is_not_a_python_file_is_refused(bench):
    bench.map["files"]["checks/_helper.py"] = "homes/alpha/helper.txt"
    assert "the map sends a file to 'homes/alpha/helper.txt'" in refused(bench)


@pytest.mark.parametrize(
    ("entry", "path", "expected"),
    [
        ("docs", "docs/a/b.md", True),
        ("docs", "docsx/b.md", False),
        ("docs/**/*.md", "docs/a.md", True),
        ("docs/**/*.md", "docs/a/b/c.md", True),
        ("docs/*.md", "docs/a/b.md", False),
        (".claude/**", ".claude/a/b", True),
    ],
)
def test_a_scope_entry_reads_as_a_git_glob_pathspec(entry, path, expected):
    assert REHOME.Scope({key: [entry] for key in REHOME.SCOPES}).has("cite", path) is expected


# ---------------------------------------------------------------------------------------------------------------------
# V2-V5, the rows
# ---------------------------------------------------------------------------------------------------------------------


def test_a_file_of_the_old_folder_the_map_leaves_out_is_refused(bench):
    bench.commit({"lab/bench/checks/test_three.py": "def test_three():\n    pass\n"})
    assert "lab/bench/checks/test_three.py: a file of checks/ that the map leaves out" in refused(bench)


def test_a_row_that_names_no_tracked_file_is_refused(bench):
    bench.map["files"]["checks/test_absent.py"] = "homes/beta/test_absent.py"
    assert "lab/bench/checks/test_absent.py: the map names it, and git does not track it" in refused(bench)


def test_two_rows_with_one_destination_are_refused(bench):
    bench.map["files"]["checks/test_two.py"] = "homes/alpha/test_first.py"
    expected = (
        "lab/bench/checks/test_one.py and lab/bench/checks/test_two.py both go to lab/bench/homes/alpha/test_first.py"
    )
    assert expected in refused(bench)


def test_a_destination_that_exists_before_the_move_is_refused(bench):
    write(bench.repo, {"lab/bench/homes/alpha/helper.py": "VALUE = 1\n"})
    expected = "lab/bench/homes/alpha/helper.py: the destination of lab/bench/checks/_helper.py exists before the move"
    assert expected in refused(bench)


@pytest.mark.parametrize(
    ("row", "destination"),
    [
        ("checks/test_one.py", "homes/alpha/first.py"),
        ("checks/_helper.py", "homes/alpha/test_helper.py"),
        ("checks/_helper.py", "homes/alpha/helper_test.py"),
    ],
)
def test_a_move_that_changes_whether_pytest_collects_a_file_is_refused(bench, row, destination):
    bench.map["files"][row] = destination
    assert f"lab/bench/{row}: pytest collects it or lab/bench/{destination}, not both" in refused(bench)


def test_a_conftest_destination_is_refused(bench):
    bench.map["files"]["checks/_helper.py"] = "homes/alpha/conftest.py"
    assert "its destination lab/bench/homes/alpha/conftest.py is a conftest.py" in refused(bench)


@pytest.mark.parametrize("folder", ["homes", "homes/beta"])
def test_a_folder_without_a_package_docstring_is_refused(bench, folder):
    del bench.map["packages"][folder]
    assert f"lab/bench/{folder}/: a folder of destinations with no package docstring" in refused(bench)


def test_a_package_docstring_for_no_folder_is_refused(bench):
    bench.map["packages"]["homes/gamma"] = "Nothing."
    assert "lab/bench/homes/gamma/: a package docstring for a folder with no destination" in refused(bench)


# ---------------------------------------------------------------------------------------------------------------------
# V6, the forwarders
# ---------------------------------------------------------------------------------------------------------------------


def test_an_alias_forwarder_is_read_from_its_source(bench):
    source = TYPES.replace("from kit import oracle\n", "from kit import oracle as kit_oracle\n")
    files = {"lab/bench/fwd/types.py": source.replace("= oracle\n", "= kit_oracle\n")}
    assert "from kit.oracle import Sense\n" in planned(bench, files, "lab/bench/conftest.py")


def test_a_package_file_that_is_an_alias_forwarder_names_its_package(bench):
    files = {"lab/bench/fwd/__init__.py": TYPES, "lab/bench/conftest.py": CONFTEST.replace("fwd.types", "fwd")}
    assert "from kit.oracle import Sense\n" in planned(bench, files, "lab/bench/conftest.py")


def test_an_alias_forwarder_in_a_folder_the_move_keeps_is_an_old_module(bench):
    bench.map["files"]["kit/legacy.py"] = None
    files = {"lab/bench/kit/legacy.py": TYPES, "lab/bench/conftest.py": CONFTEST.replace("fwd.types", "kit.legacy")}
    assert "from kit.oracle import Sense\n" in planned(bench, files, "lab/bench/conftest.py")


def test_the_name_forwarders_table_is_read_from_its_imports(bench):
    shim = SHIM.replace("import Cli as Wrapper\n", "import Cli as Wrapper\nfrom kit.oracle import Sense as Direction\n")
    files = {
        "lab/bench/shim.py": shim,
        "lab/bench/checks/test_one.py": ONE.replace("._helper import VALUE", "shim import Direction"),
    }
    text = planned(bench, files, "lab/bench/homes/alpha/test_first.py")
    assert "from kit.oracle import Sense as Direction\n" in text


@pytest.mark.parametrize("text", ["", '"""The old package."""\n'], ids=["empty", "docstring"])
def test_an_empty_or_docstring_package_file_may_be_deleted(bench, text):
    bench.commit({"lab/bench/checks/__init__.py": text})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err
    assert "delete lab/bench/checks/__init__.py\n" in outcome.out


@pytest.mark.parametrize(
    ("row", "text"),
    [
        ("checks/__init__.py", "VALUE = 1\n"),
        ("checks/__init__.py", '"""One."""\n"""Two."""\n'),
        ("checks/__init__.py", "...\n"),
        ("fwd/types.py", '"""A docstring alone."""\n'),
        ("fwd/types.py", "import sys\n\nfrom kit import oracle\n\nsys.modules[__name__] = oracle\nVALUE = 1\n"),
        ("fwd/types.py", "import sys\n\nfrom . import oracle\n\nsys.modules[__name__] = oracle\n"),
        ("fwd/types.py", "import sys\n\nfrom kit import oracle, harness\n\nsys.modules[__name__] = oracle\n"),
        ("fwd/types.py", "import sys\n\nfrom kit import oracle\n\nsys.modules[__name__] = harness\n"),
        ("fwd/types.py", "import sys\n\nimport kit\n\nsys.modules[__name__] = kit\n"),
    ],
    ids=[
        *["init-with-code", "init-with-two-strings", "init-with-an-ellipsis", "module-with-a-docstring-alone"],
        *["extra-statement", "relative", "two-names", "other-name", "import"],
    ],
)
def test_a_deleted_file_of_another_shape_is_refused(bench, row, text):
    bench.commit({f"lab/bench/{row}": text})
    expected = f"lab/bench/{row}: the map deletes it, and it is no forwarder and no package file holding a docstring"
    assert expected in refused(bench)


def test_an_alias_forwarder_to_a_module_outside_the_root_is_refused(bench):
    bench.commit(
        {"lab/bench/fwd/types.py": "import sys\n\nfrom json import decoder\n\nsys.modules[__name__] = decoder\n"}
    )
    assert "lab/bench/fwd/types.py: forwards to json.decoder, which is no module file under lab/bench/" in refused(
        bench
    )


def test_a_deleted_file_that_does_not_parse_is_refused(bench):
    bench.commit({"lab/bench/fwd/types.py": "def (:\n"})
    assert "lab/bench/fwd/types.py:1: the map deletes it, and it does not parse" in refused(bench)


def test_a_deleted_row_is_read_from_the_index(bench):
    write(bench.repo, {"lab/bench/fwd/types.py": "VALUE = 1\n"})
    git(bench.repo, "add", "-A")
    assert "lab/bench/fwd/types.py: the map deletes it, and it is no forwarder" in refused(bench)


def test_a_deleted_row_is_not_rewritten_before_git_removes_it(bench):
    bench.commit({"lab/bench/fwd/types.py": TYPES.replace("outside the old folder", "beside checks/test_one.py")})
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert not (bench.repo / "lab/bench/fwd/types.py").exists()


def test_after_the_move_a_deleted_row_git_never_held_is_refused(bench):
    bench.move()
    bench.map["files"]["checks/_never.py"] = None
    assert "lab/bench/checks/_never.py: the map deletes it, and neither the index nor git history holds it" in refused(
        bench
    )


# ---------------------------------------------------------------------------------------------------------------------
# V7-V10: the patch, the history passages, the removals, a clean tree
# ---------------------------------------------------------------------------------------------------------------------


def test_a_patch_that_does_not_apply_is_refused_and_nothing_is_written(bench):
    bench.commit({"lab/bench/pytest.ini": "[pytest]\ntestpaths = checks\naddopts = -q\n"})
    assert "edits.patch does not apply to HEAD: " in refused(bench, "--write")
    assert (bench.repo / "lab/bench/checks/test_one.py").exists() and not (bench.repo / "lab/bench/homes").exists()


@pytest.mark.parametrize(
    "path", ["docs/private.md", "docs/agents.md", "outside.txt"], ids=["never", "report-only", "unwritten"]
)
def test_a_patch_hunk_in_a_never_or_report_only_path_is_refused(bench, path):
    bench.patch({path: "changed\n"})
    assert f"edits.patch: a hunk in {path}, which the script may not write" in refused(bench)


@pytest.mark.parametrize(
    ("files", "path"),
    [({"docs/new.md": "new\n"}, "docs/new.md"), ({"lab/bench/kit/wrapper.py": None}, "lab/bench/kit/wrapper.py")],
    ids=["create", "delete"],
)
def test_a_patch_that_creates_or_deletes_a_file_is_refused(bench, files, path):
    bench.patch(files)
    assert f"edits.patch creates or deletes {path}" in refused(bench)


def test_a_missing_patch_is_refused(bench):
    bench.patch_file.unlink()
    assert "edits.patch: the patch cannot be read" in refused(bench)


def test_a_history_marker_not_found_is_refused(bench):
    bench.map["history"][0]["end"] = "## Nowhere"
    assert "docs/guide.md: the history marker '## Nowhere' is found 0 times, not once" in refused(bench)


def test_a_history_marker_found_twice_is_refused(bench):
    bench.commit({"docs/guide.md": TEMPLATE["docs/guide.md"] + "\n## History\n"})
    assert "docs/guide.md: the history marker '## History' is found 2 times, not once" in refused(bench)


def test_a_history_marker_matches_the_start_of_a_line(bench):
    bench.commit({"docs/guide.md": TEMPLATE["docs/guide.md"] + "\n### History of the kit\n"})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err


def test_a_history_end_before_its_start_is_refused(bench):
    bench.map["history"][0] = {"file": "docs/guide.md", "start": "## After", "end": "## History"}
    assert "docs/guide.md:3: a history passage ends here, above its start" in refused(bench)


def test_a_history_marker_is_checked_before_any_plan(bench):
    """V8 refuses on its own, before the second plan of the self-check would."""
    bench.map["history"][0]["end"] = "## Nowhere"
    assert refused(bench).startswith("rehome: docs/guide.md: the history marker '## Nowhere' is found 0 times")


def test_a_history_marker_the_patch_writes_is_found(bench):
    bench.map["history"][0]["end"] = "## Later"
    bench.patch({"docs/guide.md": TEMPLATE["docs/guide.md"].replace("## After", "## Later")})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err


def test_a_patch_that_removes_an_undeclared_test_is_refused(bench):
    bench.patch({"lab/bench/checks/test_one.py": ONE.replace("def test_value", "def check_value")})
    expected = "the patch removes checks/test_one.py::test_value, which removed_tests does not name"
    assert expected in refused(bench)


def test_a_patch_that_removes_an_undeclared_test_outside_the_cited_files_is_refused(bench):
    bench.commit({"lab/test_tool.py": "def test_tool():\n    pass\n"})
    bench.patch({"lab/test_tool.py": "def check_tool():\n    pass\n"})
    expected = "lab/test_tool.py: the patch removes lab/test_tool.py::test_tool, which removed_tests does not name"
    assert expected in refused(bench)


def test_a_file_pytest_does_not_collect_may_lose_a_test_named_function(bench):
    helper = '"""A helper."""\n\nVALUE = 1\n'
    bench.commit({"lab/bench/checks/_helper.py": helper + "\n\ndef test_like():\n    return VALUE\n"})
    bench.patch({"lab/bench/checks/_helper.py": helper})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err


def test_a_declared_removal_the_patch_keeps_is_refused(bench):
    bench.patch({"lab/bench/checks/test_two.py": TWO})
    assert "removed_tests names checks/test_two.py::test_gone, which the patch keeps" in refused(bench)


def test_a_patch_that_adds_a_test_is_refused(bench):
    bench.patch({"lab/bench/checks/test_two.py": TWO_PATCHED + "\n\ndef test_new():\n    assert SHARED\n"})
    assert "lab/bench/checks/test_two.py: the patch adds the test checks/test_two.py::test_new" in refused(bench)


@pytest.mark.parametrize(
    ("added", "declared"),
    [
        (
            "class TestGroup:\n    def test_inner(self):\n        assert SHARED\n",
            "checks/test_two.py::TestGroup::test_inner",
        ),
        ("@pytest.mark.parametrize('n', [1])\ndef test_cases(n):\n    assert n\n", "checks/test_two.py::test_cases[1]"),
        ("async def test_waits():\n    assert SHARED\n", "checks/test_two.py::test_waits"),
    ],
    ids=["method", "parametrized", "async"],
)
def test_a_declared_removal_names_a_method_with_its_class_and_a_case_with_its_id(bench, added, declared):
    imports = "import pytest\n\n" if "pytest" in added else ""
    bench.commit({"lab/bench/checks/test_two.py": imports + TWO + "\n\n" + added})
    bench.patch({"lab/bench/checks/test_two.py": imports + TWO_PATCHED})
    bench.map["removed_tests"].append(declared)
    outcome = bench.run()
    assert outcome.code == 1, outcome.err


def test_code_that_pytest_does_not_collect_may_go_without_a_declaration(bench):
    extra = "\n\ndef helper():\n    return SHARED\n\n\nclass Group:\n    def test_inner(self):\n        assert SHARED\n"
    bench.commit({"lab/bench/checks/test_two.py": TWO + extra})
    bench.patch({})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err


@pytest.mark.parametrize("change", ["modified", "untracked", "staged"])
def test_an_uncommitted_change_in_the_write_set_is_refused(bench, change):
    write(bench.repo, {"lab/bench/kit/oracle.py" if change != "untracked" else "docs/loose.md": "changed\n"})
    if change == "staged":
        git(bench.repo, "add", "-A")
    assert "a change in the paths the script writes" in refused(bench)


def test_a_staged_deletion_of_a_patched_file_is_refused(bench):
    git(bench.repo, "rm", "-q", "lab/bench/pytest.ini")
    assert "git status shows 'D  lab/bench/pytest.ini', a change in the paths the script writes" in refused(bench)


def test_an_uncommitted_change_outside_the_write_set_is_accepted(bench):
    write(bench.repo, {"outside.txt": "changed\n", "loose.txt": "new\n", ".claude/notes.md": "changed\n"})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err


def test_after_the_move_a_staged_change_is_accepted_and_an_unstaged_one_refused(bench):
    assert bench.run("--write").code == 0
    outcome = bench.run()
    assert (outcome.code, outcome.out.splitlines()[-1]) == (0, "Nothing to do."), outcome.err
    write(bench.repo, {"lab/bench/kit/oracle.py": "changed\n"})
    assert "git status shows ' M lab/bench/kit/oracle.py'" in refused(bench)


def test_a_file_that_is_not_utf8_is_refused(bench):
    (bench.repo / "docs/latin.md").write_bytes(b"caf\xe9\n")
    git(bench.repo, "add", "-A")
    git(bench.repo, "commit", "-q", "-m", "latin")
    assert "docs/latin.md: not UTF-8 text" in refused(bench)


# ---------------------------------------------------------------------------------------------------------------------
# The states
# ---------------------------------------------------------------------------------------------------------------------


def test_before_the_move_a_dry_run_reports_and_exits_1(bench):
    outcome = bench.run()
    assert outcome.code == 1, outcome.err
    out = outcome.out
    assert "rename lab/bench/checks/_helper.py → lab/bench/homes/alpha/helper.py\n" in out
    assert "--- a/lab/bench/checks/test_one.py\n+++ b/lab/bench/homes/alpha/test_first.py\n" in out
    assert '--- /dev/null\n+++ b/lab/bench/homes/__init__.py\n@@ -0,0 +1,1 @@\n+"""The tests."""\n' in out
    assert "delete lab/bench/shim.py\n" in out
    counts = [
        "moves: 3 (2 test files)",
        "deletions: 5",
        "package files: 3",
        "patch hunks: 2",
        "files whose text changes: 5",
    ]
    assert all(f"\n  {count}\n" in out for count in counts), out
    assert section(out, "citation rewrites") == ["lab/bench/README.md:3: lab/bench/checks/ → lab/bench/homes/"]
    assert out.endswith("Dry run: nothing was written. Run again with --write to apply the plan.\n")
    assert bench.status() == []


def test_after_the_move_a_clean_tree_exits_0(bench):
    bench.move()
    outcome = bench.run()
    assert outcome.code == 0, outcome.err
    assert "rehome: after the move\n" in outcome.out and outcome.out.endswith("Nothing to do.\n")


def test_after_the_move_a_pending_row_is_moved(bench):
    bench.move()
    bench.commit({"lab/bench/checks/test_three.py": "def test_three():\n    pass\n"})
    bench.map["files"]["checks/test_three.py"] = "homes/beta/test_three.py"
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert "  moves: 1 (1 test files)\n" in outcome.out
    assert (bench.repo / "lab/bench/homes/beta/test_three.py").exists() and not (
        bench.repo / "lab/bench/checks"
    ).exists()


def test_after_the_move_an_old_citation_is_rewritten(bench):
    bench.move()
    bench.commit({"docs/new.md": "Read checks/test_one.py.\n"})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err
    assert section(outcome.out, "citation rewrites") == [
        "docs/new.md:1: checks/test_one.py → homes/alpha/test_first.py"
    ]


def test_a_row_with_both_files_is_refused(bench):
    bench.move()
    bench.commit({"lab/bench/checks/test_one.py": ONE})
    expected = "lab/bench/checks/test_one.py: it and its destination lab/bench/homes/alpha/test_first.py both exist"
    assert expected in refused(bench)


def test_a_row_with_neither_file_is_refused(bench):
    bench.move()
    bench.commit({"lab/bench/homes/alpha/test_first.py": None})
    expected = "lab/bench/checks/test_one.py: neither it nor its destination lab/bench/homes/alpha/test_first.py exists"
    assert expected in refused(bench)


def test_the_new_folder_with_every_row_pending_is_refused(bench):
    bench.commit({"lab/bench/homes/stray.py": "VALUE = 1\n"})
    assert "lab/bench/homes/ exists while every file of the map is still to move" in refused(bench)


@pytest.mark.parametrize(
    ("staged", "expected"),
    [
        ({"lab/bench/shim.py": SHIM}, "delete lab/bench/shim.py\n"),
        ({"lab/bench/homes/alpha/__init__.py": None}, "+++ b/lab/bench/homes/alpha/__init__.py\n"),
    ],
    ids=["deletion", "package-file"],
)
def test_after_the_move_a_deletion_or_a_package_file_is_still_to_do(bench, staged, expected):
    bench.move()
    write(bench.repo, staged)
    git(bench.repo, "add", "-A")
    outcome = bench.run()
    assert outcome.code == 1, outcome.err
    assert expected in outcome.out


def test_the_new_folder_with_no_row_to_move_is_accepted(bench):
    bench.move()
    bench.map["files"] = {key: new for key, new in MAP["files"].items() if new is None}
    bench.map["packages"] = {}
    outcome = bench.run()
    assert (outcome.code, outcome.out.splitlines()[-1]) == (0, "Nothing to do."), outcome.err


# ---------------------------------------------------------------------------------------------------------------------
# P3, the imports
# ---------------------------------------------------------------------------------------------------------------------


def first_file(bench: Bench, statements: str) -> str:
    """The first test file, its import replaced by ``statements``, as the move writes it."""
    files = {"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE\n", statements)}
    return planned(bench, files, "lab/bench/homes/alpha/test_first.py")


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("from ._alias import run\n", "from kit.harness import run\n"),
        ("from checks._alias import scaled\n", "from kit.harness import scaled\n"),
        ("from fwd.types import Sense\n", "from kit.oracle import Sense\n"),
    ],
)
def test_an_import_through_an_alias_forwarder_names_the_kit_module(bench, written, expected):
    assert expected in first_file(bench, written + "\nVALUE = 1\n")


def test_an_import_of_a_moved_helper_is_absolute(bench):
    assert "from homes.alpha.helper import VALUE\n" in first_file(bench, "from ._helper import VALUE\n")


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("from . import _helper\n", "from homes.alpha import helper as _helper\n"),
        ("from . import _helper as aid\n", "from homes.alpha import helper as aid\n"),
        ("from checks import _helper as helper\n", "from homes.alpha import helper\n"),
        ("from fwd import types as oracle\n", "from kit import oracle\n"),
        (
            "from . import _alias, _helper\n",
            "from kit import harness as _alias\nfrom homes.alpha import helper as _helper\n",
        ),
    ],
)
def test_a_module_object_import_keeps_its_bound_name(bench, written, expected):
    assert expected in first_file(bench, written + "\nVALUE = 1\n")


def test_a_name_forwarder_import_splits_by_owning_module_keeping_each_bound_name(bench):
    text = first_file(bench, "from shim import Wrapper, scaled, _run\n\nVALUE = 1\n")
    assert "from kit.wrapper import Cli as Wrapper\nfrom kit.harness import scaled, run as _run\n" in text


def test_a_nested_import_is_rewritten_in_place(bench):
    nested = '''"""Nested imports."""


def test_value():
    from ._helper import VALUE
    from shim import Wrapper, scaled

    assert VALUE and Wrapper and scaled
'''
    text = planned(bench, {"lab/bench/checks/test_one.py": nested}, "lab/bench/homes/alpha/test_first.py")
    expected = "    from homes.alpha.helper import VALUE\n    from kit.wrapper import Cli as Wrapper\n"
    assert expected + "    from kit.harness import scaled\n" in text


def test_an_import_of_another_test_file_names_its_new_module(bench):
    assert "from homes.beta.test_two import SHARED\n" in first_file(
        bench, "from .test_two import SHARED\n\nVALUE = 1\n"
    )


def test_a_comment_inside_a_rewritten_module_name_is_kept(bench):
    written = "from ._helper import (  # the one value\n    VALUE,\n)\n"
    assert "from homes.alpha.helper import (  # the one value\n    VALUE,\n)\n" in first_file(bench, written)


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("from ._helper import VALUE  # noqa: F401\n", "from homes.alpha.helper import VALUE  # noqa: F401\n"),
        ("from . import _helper  # the helper\n", "from homes.alpha import helper as _helper  # the helper\n"),
    ],
)
def test_a_trailing_comment_is_kept(bench, written, expected):
    assert expected in first_file(bench, written + "\nVALUE = 1\n")


def test_a_comment_inside_a_split_import_is_refused(bench):
    written = "from shim import (  # two modules\n    Wrapper,\n    scaled,\n)\n"
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE\n", written)})
    assert "lab/bench/checks/test_one.py:3: a comment inside an import whose names change" in refused(bench)


def test_a_split_import_that_shares_its_line_is_refused(bench):
    written = "VALUE = 1; from shim import Wrapper, scaled\n"
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE\n", written)})
    assert "lab/bench/checks/test_one.py:3: an import whose names change shares its line with other code" in refused(
        bench
    )


@pytest.mark.parametrize("statement", ["import shim", "import checks._helper", "import fwd.types as types"])
def test_a_plain_import_of_an_old_path_is_refused(bench, statement):
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE", statement)})
    module = statement.split()[1]
    assert f"lab/bench/checks/test_one.py:3: imports {module}, a module the move takes away" in refused(bench)


def test_a_relative_import_of_level_two_is_refused(bench):
    deep = "from .. import _helper\n\n\ndef test_deep():\n    assert _helper\n"
    bench.commit({"lab/bench/checks/inner/__init__.py": "", "lab/bench/checks/inner/test_deep.py": deep})
    bench.map["files"].update(
        {"checks/inner/__init__.py": None, "checks/inner/test_deep.py": "homes/beta/test_deep.py"}
    )
    assert "lab/bench/checks/inner/test_deep.py:1: imports checks by a relative import of level 2" in refused(bench)


def test_a_relative_import_above_the_top_package_is_left_alone(bench):
    files = {"lab/bench/conftest.py": CONFTEST.replace("from fwd.types import Sense\n", "from . import shim\n")}
    assert "from . import shim\n" in planned(bench, files, "lab/bench/conftest.py")


def test_a_name_the_forwarder_lacks_is_refused(bench):
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("._helper import VALUE", "shim import Missing")})
    assert "lab/bench/checks/test_one.py:3: imports Missing from shim, which does not offer it" in refused(bench)


@pytest.mark.parametrize("statement", ["from checks._missing import VALUE", "from . import _missing"])
def test_an_unmapped_module_of_the_old_folder_is_refused(bench, statement):
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE", statement)})
    assert "lab/bench/checks/test_one.py:3: imports checks._missing, which the map does not name" in refused(bench)


# ---------------------------------------------------------------------------------------------------------------------
# P4, the paths
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("chain", ["Path(__file__).resolve().parents", "pathlib.Path(__file__).resolve().parents"])
def test_an_own_file_path_shifts_by_the_change_in_depth(bench, chain):
    written = f"import pathlib\nfrom pathlib import Path\n\nROOT = {chain}[1]\n"
    text = first_file(bench, written)
    assert f"ROOT = {chain}[2]\n" in text


def test_a_move_that_keeps_the_depth_keeps_the_path(bench):
    bench.map["files"]["checks/test_one.py"] = "homes/test_first.py"
    text = first_file_at(bench, "from pathlib import Path\n\nROOT = Path(__file__).resolve().parents[1]\n", "homes")
    assert "ROOT = Path(__file__).resolve().parents[1]\n" in text


def test_a_move_that_keeps_the_depth_counts_no_path(bench):
    bench.map["files"]["checks/test_one.py"] = "homes/test_first.py"
    written = "from pathlib import Path\n\nROOT = Path(__file__).resolve().parents[1]\n"
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE\n", written)})
    outcome = bench.run()
    assert outcome.code == 1 and "\n  paths: " not in outcome.out, outcome.out


def first_file_at(bench: Bench, statements: str, folder: str) -> str:
    """The first test file, its import replaced by ``statements``, as the move writes it into ``folder``."""
    files = {"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE\n", statements)}
    return planned(bench, files, f"lab/bench/{folder}/test_first.py")


def test_a_path_from_another_modules_file_is_left_alone(bench):
    written = "from pathlib import Path\n\nfrom kit import oracle\n\nKIT = Path(oracle.__file__).resolve().parents[0]\n"
    assert "KIT = Path(oracle.__file__).resolve().parents[0]\n" in first_file(bench, written)


def test_a_parent_of_the_own_file_is_refused(bench):
    written = "from pathlib import Path\n\nHERE = Path(__file__).resolve().parents[0]\n"
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE\n", written)})
    assert "lab/bench/checks/test_one.py:5: parents[0] names a folder the move changes" in refused(bench)


@pytest.mark.parametrize(
    "use",
    [
        *["os.path.dirname(__file__)", "Path(__file__).parent", "Path(__file__).resolve().parents[DEPTH]"],
        "Path(__file__).resolve().parents['1']",
    ],
)
def test_dirname_of_the_own_file_is_refused(bench, use):
    written = f"import os\nfrom pathlib import Path\n\nDEPTH = 1\nHERE = {use}\n"
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("from ._helper import VALUE\n", written)})
    assert "lab/bench/checks/test_one.py:7: uses its own __file__ other than in" in refused(bench)


def test_a_file_that_stays_keeps_its_own_paths(bench):
    files = {"lab/bench/conftest.py": CONFTEST + "\n\nHERE = __file__\n"}
    assert "HERE = __file__\n" in planned(bench, files, "lab/bench/conftest.py")


# ---------------------------------------------------------------------------------------------------------------------
# P5, the citations
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "text", "expected"), [([], "", None), (["ab", "abc"], "ab", "ab"), (["ab", "abc"], "abcd", "abc")]
)
def test_a_trie_matches_no_text_for_no_word_and_the_longest_word_first(words, text, expected):
    found = re.match(REHOME.trie(words), text)
    assert (found and found.group()) == expected


def test_a_full_path_names_the_new_path(bench):
    assert cited(bench, "See lab/bench/checks/test_one.py.") == "See lab/bench/homes/alpha/test_first.py."


def test_a_path_from_the_root_names_the_new_path(bench):
    assert cited(bench, "See `checks/test_one.py`.") == "See `homes/alpha/test_first.py`."


def test_a_base_name_names_the_new_path(bench):
    assert (
        cited(bench, "See test_one.py and test_two.py.") == "See homes/alpha/test_first.py and homes/beta/test_two.py."
    )


@pytest.mark.parametrize("prefix", ["", "checks/", "lab/bench/checks/"])
def test_a_node_citation_keeps_its_node(bench, prefix):
    new = {"": "", "checks/": "", "lab/bench/checks/": "lab/bench/"}[prefix] + "homes/alpha/test_first.py"
    assert cited(bench, f"Run {prefix}test_one.py::test_value.") == f"Run {new}::test_value."


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("checks/_alias.py", "kit/harness.py"),
        ("_alias.py", "kit/harness.py"),
        ("fwd/types.py", "kit/oracle.py"),
        ("lab/bench/fwd/types.py", "lab/bench/kit/oracle.py"),
    ],
)
def test_a_forwarder_file_names_its_kit_module(bench, written, expected):
    assert cited(bench, f"See {written}.") == f"See {expected}."


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("checks._alias", "kit.harness"),
        ("fwd.types.Sense", "kit.oracle.Sense"),
        ("checks.test_one", "homes.alpha.test_first"),
    ],
)
def test_a_dotted_old_module_names_the_new_module(bench, written, expected):
    assert cited(bench, f"Import {written} here.") == f"Import {expected} here."


def test_a_dotted_test_attribute_names_the_new_module(bench):
    assert (
        cited(bench, "Call test_one.check and _helper.VALUE.")
        == "Call homes.alpha.test_first.check and homes.alpha.helper.VALUE."
    )


def test_a_bare_stem_names_the_new_path(bench):
    assert cited(bench, "As test_one does, and _alias.") == "As homes/alpha/test_first.py does, and kit/harness.py."


def test_a_row_outside_the_old_folder_is_cited_by_its_path_alone(bench):
    assert cited(bench, "The types.py file holds types.") == "The types.py file holds types."


def test_the_old_folder_names_the_new_folder(bench):
    assert cited(bench, "Under lab/bench/checks/ only.") == "Under lab/bench/homes/ only."


def test_a_comment_and_a_docstring_are_rewritten(bench):
    text = '"""Beside test_two.py."""\n\n# Read test_two.py.\n\n\ndef test_value():\n    """As test_two.py does."""\n'
    planned_text = planned_file(bench, text)
    expected = '"""Beside homes/beta/test_two.py."""\n\n# Read homes/beta/test_two.py.\n\n\ndef test_value():\n'
    assert planned_text.startswith(expected) and '    """As homes/beta/test_two.py does."""\n' in planned_text


def planned_file(bench: Bench, text: str) -> str:
    """The first test file replaced by ``text``, as the move writes it."""
    return planned(bench, {"lab/bench/checks/test_one.py": text}, "lab/bench/homes/alpha/test_first.py")


def test_an_empty_python_file_is_read(bench):
    bench.commit({"lab/bench/kit/empty.py": ""})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err


def test_a_python_string_constant_is_left_alone(bench):
    text = (
        '"""Strings."""\n\nNAME = "test_two.py"\nNODE = f"{NAME}::test_kept"\n\n\ndef test_value():\n    assert NAME\n'
    )
    assert planned_file(bench, text) == text


def test_an_ast_column_counts_utf8_bytes():
    text = '"""Reads a → b."""\nNAME = "test_two.py"\n'
    assert REHOME.Lines(text).end(ast.parse(text).body[0]) == text.index("\n")


@pytest.mark.parametrize(
    "argument", ["-k test_two", "-k 'test_two or value'", '-k "test_two.py"', "-k pre_test_one", "-k test_one_more"]
)
def test_a_k_argument_is_left_alone(bench, argument):
    assert cited(bench, f"Run pytest {argument} now.") == f"Run pytest {argument} now."


def test_a_history_passage_is_left_alone(bench):
    text = planned(bench, {"docs/guide.md": TEMPLATE["docs/guide.md"] + "Read test_one.py.\n"}, "docs/guide.md")
    assert "Once `checks/test_one.py` held every test.\n" in text and "Read homes/alpha/test_first.py.\n" in text


def test_the_fixture_name_is_left_alone(bench):
    assert cited(bench, "The fixture shim.Wrapper and shim stay.") == "The fixture shim.Wrapper and shim stay."


def test_a_function_name_glob_is_left_alone(bench):
    assert cited(bench, "Every test_value_*_case and test_*_kept.") == "Every test_value_*_case and test_*_kept."


def test_the_bare_old_folder_is_left_alone(bench):
    assert cited(bench, "The checks/ folder, and kit/ too.") == "The checks/ folder, and kit/ too."


def test_after_the_move_the_bare_old_folder_is_no_deleted_folder(bench):
    bench.move()
    bench.commit({"docs/new.md": "The checks/ folder.\n"})
    outcome = bench.run()
    assert (outcome.code, outcome.out.splitlines()[-1]) == (0, "Nothing to do."), outcome.err


@pytest.mark.parametrize(
    "written",
    [
        *["x/test_one.py", "my_test_one.py", "other/checks/test_one.py", "fwd/typesetting"],
        *["test_*.py.bak", "checks/test_one.py-old", "fwd/types.py.bak", "shim.py.bak", "test_one.py.orig"],
        *["fwd.types-x", "test_one-two"],
    ],
)
def test_a_name_inside_a_longer_path_is_left_alone(bench, written):
    """A name of each form that goes on to the left, or to the right, is part of another name."""
    assert cited(bench, f"See {written}.") == f"See {written}."


def test_report_only_paths_are_listed_not_written(bench):
    bench.commit({".claude/notes.md": "Run `lab/bench/checks/` alone, not shim.py.\n"})
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert section(outcome.out, "citations in report-only files, to edit by hand") == [
        ".claude/notes.md:1: lab/bench/checks/ → lab/bench/homes/",
        ".claude/notes.md:1: cites shim.py, whose names the move spreads over several modules (by hand)",
        "docs/agents.md:1: lab/bench/checks/ → lab/bench/homes/",
    ]
    assert bench.read(".claude/notes.md") == "Run `lab/bench/checks/` alone, not shim.py.\n"
    assert (
        "  1. Edit by hand what the report-only files cite (.claude/notes.md, docs/agents.md), and stage it.\n"
        in outcome.out
    )


def test_the_import_pass_leaves_a_report_only_python_file_alone(bench):
    """P3 reads the ``.py`` files of ``cite`` only: an old import in a report-only file is no old name of the plan."""
    bench.commit({".claude/hook.py": '"""A hook."""\n\nfrom checks._helper import VALUE\n'})
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert bench.read(".claude/hook.py") == '"""A hook."""\n\nfrom checks._helper import VALUE\n'


def test_a_file_outside_the_cite_scope_is_not_rewritten(bench):
    assert planned(bench, {"lab/notes.txt": "See test_one.py.\n"}, "lab/notes.txt") == "See test_one.py.\n"


def test_a_never_path_is_not_read(bench):
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert "docs/private.md" not in outcome.out and bench.read("docs/private.md") == TEMPLATE["docs/private.md"]


@pytest.mark.parametrize(
    "scope",
    [
        {"cite": ["docs/**/*.md", "lab/bench/checks/test_*.py"]},
        {"report_only": [".claude/**", "docs/agents.md", "lab/bench/checks/_helper.py"]},
    ],
    ids=["outside-cite", "report-only"],
)
def test_a_move_of_a_file_the_passes_do_not_rewrite_is_still_reported(bench, scope):
    bench.map["scope"] |= scope
    outcome = bench.run()
    assert outcome.code == 1, outcome.err
    assert "rename lab/bench/checks/_helper.py → lab/bench/homes/alpha/helper.py\n" in outcome.out


@pytest.mark.parametrize("written", ["shim.py", "lab/bench/shim.py"])
def test_a_name_forwarder_file_citation_is_refused(bench, written):
    bench.commit({"docs/cite.md": f"See {written}.\n"})
    assert f"docs/cite.md:1: cites {written}, whose names the move spreads over several modules" in refused(bench)


@pytest.mark.parametrize("written", ["fwd/", "lab/bench/fwd/"])
def test_a_deleted_folder_citation_is_refused(bench, written):
    bench.commit({"docs/cite.md": f"See `{written}`.\n"})
    assert f"docs/cite.md:1: cites the folder {written}, which the move deletes" in refused(bench)


def test_a_folder_that_keeps_a_file_is_not_a_deleted_folder(bench):
    legacy = "import sys\n\nfrom kit import oracle\n\nsys.modules[__name__] = oracle\n"
    bench.map["files"]["kit/legacy.py"] = None
    files = {"lab/bench/kit/legacy.py": legacy, "docs/cite.md": "See `kit/` and `fwd/types.py`.\n"}
    assert planned(bench, files, "docs/cite.md") == "See `kit/` and `kit/oracle.py`.\n"


@pytest.mark.parametrize("written", ["test_*.py", "checks/test_*.py", "lab/bench/checks/test_*.py"])
def test_a_test_file_glob_is_refused(bench, written):
    bench.commit({"docs/cite.md": f"See {written}.\n"})
    assert (
        f"docs/cite.md:1: names test files by the glob {written}, which has no single home after the move"
        in refused(bench)
    )


@pytest.mark.parametrize("written", ["checks/_*.py", "lab/bench/checks/*.py"])
def test_an_old_folder_glob_is_refused(bench, written):
    bench.commit({"docs/cite.md": f"See {written}.\n"})
    assert f"docs/cite.md:1: names test files by the glob {written}" in refused(bench)


@pytest.mark.parametrize("name", ["test_long_gone.py", "test_one.py.orig"])
def test_a_file_of_the_old_folder_the_map_does_not_name_is_refused(bench, name):
    """The period that ends the sentence is not part of the name, and a longer name of a mapped file is another."""
    bench.commit({"docs/cite.md": f"See lab/bench/checks/{name}.\n"})
    expected = f"docs/cite.md:1: cites lab/bench/checks/{name}, a file of the old folder that the map does not name\n"
    assert expected in refused(bench)


@pytest.mark.parametrize("argument", ["-k test_one", "-k 'test_one.py or x'"])
def test_a_k_argument_naming_a_renamed_file_is_refused(bench, argument):
    bench.commit({"docs/cite.md": f"Run pytest {argument}.\n"})
    assert "docs/cite.md:1: the -k argument " in refused(bench)


def test_a_k_argument_in_a_history_passage_is_left_alone(bench):
    files = {"docs/guide.md": TEMPLATE["docs/guide.md"].replace("held every test.", "held every test: -k test_one.")}
    assert "-k test_one.\n" in planned(bench, files, "docs/guide.md")


SPLIT = '''"""Line citations."""

from shim import Wrapper, scaled


def test_value():
    assert Wrapper and scaled
'''


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("test_one.py:6", "homes/alpha/test_first.py:7"),
        ("checks/test_one.py:6-7", "homes/alpha/test_first.py:7-8"),
        ("lab/bench/checks/test_one.py:1", "lab/bench/homes/alpha/test_first.py:1"),
        ("lab/bench/checks/test_one.py:6", "lab/bench/homes/alpha/test_first.py:7"),
    ],
)
def test_a_line_citation_follows_its_line(bench, written, expected):
    files = {"lab/bench/checks/test_one.py": SPLIT, "docs/cite.md": f"See {written}.\n"}
    assert planned(bench, files, "docs/cite.md") == f"See {expected}.\n"


def test_a_number_after_a_module_is_no_line_citation(bench):
    assert cited(bench, "See checks.test_one:3.") == "See homes.alpha.test_first:3."


@pytest.mark.parametrize("written", ["test_one.py:3", "test_one.py:2-3", "test_two.py:13"])
def test_a_line_citation_whose_text_changed_is_refused(bench, written):
    bench.commit({"lab/bench/checks/test_one.py": SPLIT, "docs/cite.md": f"See {written}.\n"})
    assert f"docs/cite.md:1: cites {written}, lines the move does not keep one to one" in refused(bench)


def test_a_line_citation_of_a_line_the_patch_changes_is_refused(bench):
    bench.commit({"docs/cite.md": "See test_two.py:3.\n"})
    bench.patch({"lab/bench/checks/test_two.py": TWO_PATCHED.replace("SHARED = 2\n", "SHARED = 3\n")})
    assert "docs/cite.md:1: cites test_two.py:3, lines the move does not keep one to one" in refused(bench)


@pytest.mark.parametrize("written", ["checks/_alias.py:3", "fwd/types.py:5"])
def test_a_line_citation_into_a_deleted_forwarder_is_refused(bench, written):
    bench.commit({"docs/cite.md": f"See {written}.\n"})
    cited_file = written.split(":")[0]
    assert f"docs/cite.md:1: cites a line of {cited_file}, a module the move deletes" in refused(bench)


HEADING = "# Cite\n\n## Running test_one.py\n"


@pytest.mark.parametrize(
    ("files", "where"),
    [
        ({"docs/cite.md": HEADING + "\nSee [the run](#running-test_onepy).\n"}, "docs/cite.md:5"),
        ({"docs/cite.md": HEADING, "docs/other.md": "See [the run](cite.md#running-test_onepy).\n"}, "docs/other.md:1"),
    ],
    ids=["same-file", "other-file"],
)
def test_a_rewritten_heading_a_link_targets_is_refused(bench, files, where):
    bench.commit(files)
    assert f"{where}: links to docs/cite.md#running-test_onepy, a heading the move rewrites" in refused(bench)


@pytest.mark.parametrize(
    "files",
    [
        {"docs/cite.md": "# Cite\n\n## Running\n\nRun test_one.py, as [the run](#running) says.\n"},
        {"docs/cite.md": "# Cite\n\nRead test_one.py\n\nSee [it](#read-test_onepy).\n"},
        {
            "lab/bench/conftest.py": CONFTEST.replace("\nfrom fwd", "\n# Read test_one.py\nfrom fwd"),
            "docs/cite.md": "See [it](../lab/bench/conftest.py#read-test_onepy).\n",
        },
    ],
    ids=["heading-kept", "no-heading", "no-markdown"],
)
def test_a_link_the_move_does_not_break_is_accepted(bench, files):
    bench.commit(files)
    outcome = bench.run()
    assert outcome.code == 1, outcome.err


# ---------------------------------------------------------------------------------------------------------------------
# P6 Black and P7 packages
# ---------------------------------------------------------------------------------------------------------------------


def test_a_file_black_would_change_at_head_is_refused(bench):
    bench.commit({"lab/bench/checks/test_one.py": ONE.replace("assert VALUE == 1", "assert VALUE==1")})
    assert "lab/bench/checks/test_one.py: Black would change it as it stands" in refused(bench)


def test_black_reflows_only_the_rewritten_import(bench):
    names = ["VALUE", *(f"NAME_{n:02}" for n in range(7))]
    written = f"from ._helper import {', '.join(names)}  # fits before the move\n"
    assert len(written) <= 121 < len(written.replace("._helper", "homes.alpha.helper"))
    text = first_file(bench, written + "\nLONG_TABLE = {'x': 1}\n")
    reflowed = "".join(f"    {name},\n" for name in names)
    assert f"from homes.alpha.helper import (\n{reflowed})  # fits before the move\n\nLONG_TABLE = {{'x': 1}}\n" in text


def test_a_black_change_outside_the_edited_lines_is_refused(bench):
    bench.patch({"lab/bench/checks/test_two.py": TWO_PATCHED.replace("SHARED = 2\n", "SHARED=2\n")})
    assert "lab/bench/checks/test_two.py:3: Black changes a line the plan does not edit" in refused(bench)


def test_the_refusals_of_every_file_are_reported_together(bench):
    bench.commit({"docs/cite.md": "See checks/test_*.py.\n"})
    bench.patch({"lab/bench/checks/test_two.py": TWO_PATCHED.replace("SHARED = 2\n", "SHARED=2\n")})
    err = refused(bench)
    assert "docs/cite.md:1: names test files by the glob checks/test_*.py" in err
    assert "lab/bench/checks/test_two.py:3: Black changes a line the plan does not edit" in err


def test_a_file_with_a_refused_citation_still_goes_through_black(bench):
    patched = TWO_PATCHED.replace("SHARED = 2\n", "SHARED=2  # checks/test_*.py\n")
    bench.patch({"lab/bench/checks/test_two.py": patched})
    err = refused(bench)
    assert "lab/bench/checks/test_two.py:3: names test files by the glob checks/test_*.py" in err
    assert "lab/bench/checks/test_two.py:3: Black changes a line the plan does not edit" in err


@pytest.mark.parametrize(
    ("text", "expected"),
    [("# A comment.\n\nVALUE = 1\n", [range(2, 3)]), ("VALUE = (\n    1\n)\nOTHER = 2\n", [range(0, 3), range(3, 4)])],
    ids=["comment-and-blank-line", "three-lines"],
)
def test_a_logical_line_runs_from_its_first_token_to_its_end(text, expected):
    assert REHOME.logical_lines(text) == expected


def test_a_deletion_touches_the_lines_beside_it():
    assert REHOME.edited_lines("A = 1\nB = 2\nC = 3\n", "A = 1\nC = 3\n") == {0, 1}


@pytest.mark.parametrize(
    ("formatted", "expected"),
    [("A = 10\nX = 0\nB = 2\nC = 3\n", None), ("A = 10\nB = 2\nX = 0\nC = 3\n", 3)],
    ids=["beside-the-edit", "away-from-it"],
)
def test_a_line_black_inserts_strays_unless_it_is_beside_an_edit(formatted, expected):
    assert REHOME.stray_line("A = 1\nB = 2\nC = 3\n", "A = 10\nB = 2\nC = 3\n", formatted) == expected


def test_a_black_change_to_a_comment_above_an_edited_line_is_refused(bench):
    bench.patch({"lab/bench/checks/test_one.py": ONE.replace("from ._helper", "#note\nfrom ._helper")})
    assert "lab/bench/checks/test_one.py:3: Black changes a line the plan does not edit" in refused(bench)


@pytest.mark.parametrize("blanks", ["\n", "\n\n\n"], ids=["one-missing", "one-extra"])
def test_a_blank_line_black_adds_or_removes_is_no_stray_change(bench, blanks):
    bench.patch({"lab/bench/checks/test_two.py": TWO_PATCHED.replace("SHARED = 2\n\n\n", f"SHARED = 2\n{blanks}")})
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert bench.read("lab/bench/homes/beta/test_two.py") == TWO_PATCHED


def test_a_file_the_plan_does_not_change_need_not_be_black_clean(bench):
    bench.commit({"lab/bench/kit/loose.py": "VALUE=1\n"})
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert bench.read("lab/bench/kit/loose.py") == "VALUE=1\n"


def test_a_file_black_cannot_parse_is_refused(bench, monkeypatch):
    def unparsable(text, mode):
        raise black.InvalidInput("cannot parse")

    monkeypatch.setattr(REHOME.black, "format_str", unparsable)
    assert "Black cannot parse it: cannot parse" in refused(bench)


def test_long_lines_are_reported_as_table_rows_or_others(bench):
    row = "| a | " + "x" * 100 + " test_one.py |"
    prose = "y" * 104 + " test_one.py"
    long_before = "z" * 121 + " test_one.py"
    bench.commit({"docs/long.md": "\n".join([row, "", prose, "", long_before]) + "\n"})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err
    assert section(outcome.out, "lines pushed past 120 columns, table rows (left as they are)") == [
        "docs/long.md:1: 134 columns"
    ]
    assert section(outcome.out, "lines pushed past 120 columns, other lines (rewrap by hand)") == [
        "docs/long.md:3: 130 columns"
    ]


def test_a_line_pushed_to_120_columns_is_not_reported(bench):
    bench.commit({"docs/long.md": "y" * 94 + " test_one.py\n"})
    outcome = bench.run()
    assert outcome.code == 1, outcome.err
    assert section(outcome.out, "lines pushed past 120 columns, other lines (rewrap by hand)") == []


def test_a_dry_run_diff_shows_the_lines_around_a_change_as_context(bench):
    outcome = bench.run()
    hunk = "@@ -1,2 +1,2 @@\n [pytest]\n-testpaths = checks\n+testpaths = homes\n"
    assert f"--- a/lab/bench/pytest.ini\n+++ b/lab/bench/pytest.ini\n{hunk}" in outcome.out


@pytest.mark.parametrize("length", [113, 114])
def test_a_short_package_docstring_is_one_line(length):
    text = "w" * length
    assert REHOME.package_text(text) == f'"""{text}"""\n'
    assert black.format_str(REHOME.package_text(text), mode=REHOME.BLACK_MODE) == REHOME.package_text(text)


@pytest.mark.parametrize(("length", "count"), [(115, 2), (400, 5)])
def test_a_long_package_docstring_wraps_at_120_columns(length, count):
    text = " ".join(["word"] * length)[: length - 1] + "."
    package = REHOME.package_text(text)
    lines = package.splitlines()
    assert (len(text), len(lines), lines[-1]) == (length, count, '"""') and max(map(len, lines)) <= 120
    assert " ".join(package.strip('"\n').split()) == text
    assert black.format_str(package, mode=REHOME.BLACK_MODE) == package


# ---------------------------------------------------------------------------------------------------------------------
# P8, the self-checks
# ---------------------------------------------------------------------------------------------------------------------


def test_a_plan_that_changes_a_test_body_fails_s1(bench, monkeypatch):
    finished = REHOME.Planner.finished

    def changed(result, edited):
        return finished(result, edited).replace("VALUE == 1", "VALUE == 2")

    monkeypatch.setattr(REHOME.Planner, "finished", staticmethod(changed))
    expected = "S1: lab/bench/homes/alpha/test_first.py: the planned code differs from the old beyond imports"
    assert expected in refused(bench)


@pytest.mark.parametrize(
    "change",
    [
        lambda text: re.sub(r"^(from \S+ import VALUE\n)(.*)", r"\2\1", text, flags=re.MULTILINE | re.DOTALL),
        lambda text: text + '\n"""A string statement."""\n',
    ],
    ids=["import-past-code", "string-statement"],
)
def test_a_plan_that_moves_an_import_or_adds_a_string_fails_s1(bench, monkeypatch, change):
    """S1 compares each run of imports where it stands, and sets aside the first string statement only."""
    finished = REHOME.Planner.finished
    monkeypatch.setattr(
        REHOME.Planner, "finished", staticmethod(lambda result, edited: change(finished(result, edited)))
    )
    expected = "S1: lab/bench/homes/alpha/test_first.py: the planned code differs from the old beyond imports"
    assert expected in refused(bench)


def test_a_plan_that_leaves_an_old_name_fails_s2(bench, monkeypatch):
    code_edits = REHOME.Planner.code_edits
    monkeypatch.setattr(
        REHOME.Planner, "code_edits", lambda self, *args: [] if self.before else code_edits(self, *args)
    )
    assert "S2: a plan of the planned tree finds old names: lab/bench/conftest.py: imports: module renamed" in refused(
        bench
    )


def test_a_plan_whose_text_the_next_plan_refuses_fails_s2(bench, monkeypatch):
    replacement = REHOME.Forms.replacement
    monkeypatch.setattr(
        REHOME.Forms,
        "replacement",
        lambda self, match: "shim.py" if match.lastgroup == "folder" else replacement(self, match),
    )
    assert "S2: a plan of the planned tree refuses: lab/bench/README.md:3: cites shim.py" in refused(bench)


def test_a_history_marker_the_plan_rewrites_fails_s2(bench):
    bench.map["history"][0]["end"] = "## After checks"
    bench.commit({"docs/guide.md": TEMPLATE["docs/guide.md"].replace("## After", "## After checks/test_one.py")})
    expected = "S2: a plan of the planned tree refuses: docs/guide.md: the history marker '## After checks' is found 0"
    assert expected in refused(bench)


def test_a_package_docstring_that_cites_an_old_name_fails_s2(bench):
    bench.map["packages"]["homes"] = "The tests, once in checks/test_one.py."
    assert "S2: a plan of the planned tree finds old names: lab/bench/homes/__init__.py: citations: " in refused(bench)


def test_a_second_plan_that_finds_a_deletion_fails_s3(bench, monkeypatch):
    deletions = REHOME.Planner.deletions
    monkeypatch.setattr(REHOME.Planner, "deletions", lambda self: [] if self.before else deletions(self))
    assert "S3: a plan of the planned tree finds more to do: lab/bench/shim.py" in refused(bench)


def test_a_second_plan_that_finds_a_move_fails_s3(bench, monkeypatch):
    planned_tree = REHOME.planned_tree

    def kept(plan, tree):
        planned = planned_tree(plan, tree)
        planned.tracked.add("lab/bench/checks/_helper.py")
        planned.texts["lab/bench/checks/_helper.py"] = tree.texts["lab/bench/checks/_helper.py"]
        return planned

    monkeypatch.setattr(REHOME, "planned_tree", kept)
    assert "S3: a plan of the planned tree finds more to do: lab/bench/homes/alpha/helper.py" in refused(bench)


def test_a_second_plan_of_the_planned_tree_finds_nothing(bench, monkeypatch):
    package_files = REHOME.Planner.package_files
    monkeypatch.setattr(REHOME.Planner, "package_files", lambda self: {} if self.before else package_files(self))
    assert "S3: a plan of the planned tree finds more to do: lab/bench/homes/__init__.py" in refused(bench)


def test_a_planned_file_that_does_not_compile_fails_s4(bench, monkeypatch):
    finished = REHOME.Planner.finished

    def late_future(result, edited):
        text = finished(result, edited)
        return text + "from __future__ import annotations\n" if result.path == "lab/bench/conftest.py" else text

    monkeypatch.setattr(REHOME.Planner, "finished", staticmethod(late_future))
    assert refused(bench).startswith("rehome: S4: lab/bench/conftest.py:8: the planned file does not compile: ")


def test_a_python_file_that_does_not_parse_is_refused(bench):
    bench.commit({"lab/bench/kit/broken.py": "def (:\n"})
    assert "lab/bench/kit/broken.py:1: does not parse" in refused(bench)


# ---------------------------------------------------------------------------------------------------------------------
# --write
# ---------------------------------------------------------------------------------------------------------------------


def test_write_moves_rewrites_adds_packages_deletes_and_stages(bench):
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert "--- a/" not in outcome.out and "Written and staged.\n" in outcome.out
    staged = {line[3:]: line[:2] for line in bench.status()}
    assert staged == {
        **{f"lab/bench/{path}": "D " for path in ["checks/__init__.py", "checks/_alias.py", "checks/_helper.py"]},
        **{f"lab/bench/{path}": "D " for path in ["checks/test_one.py", "checks/test_two.py", "fwd/__init__.py"]},
        **{f"lab/bench/{path}": "D " for path in ["fwd/types.py", "shim.py"]},
        **{f"lab/bench/homes/{path}": "A " for path in ["__init__.py", "alpha/__init__.py", "beta/__init__.py"]},
        **{f"lab/bench/homes/{path}": "A " for path in ["alpha/helper.py", "alpha/test_first.py", "beta/test_two.py"]},
        **{f"lab/bench/{path}": "M " for path in ["README.md", "conftest.py", "pytest.ini"]},
    }
    assert bench.read("lab/bench/homes/alpha/test_first.py") == ONE.replace("._helper", "homes.alpha.helper")
    assert bench.read("lab/bench/homes/beta/test_two.py") == TWO_PATCHED
    assert bench.read("lab/bench/homes/alpha/__init__.py") == '"""The first folder."""\n'
    assert bench.run().code == 0


def test_write_stages_only_its_own_paths(bench):
    write(bench.repo, {"outside.txt": "changed\n", "loose.txt": "new\n"})
    assert bench.run("--write").code == 0
    assert [line for line in bench.status() if not line.startswith(("A ", "D ", "M "))] == [
        " M outside.txt",
        "?? loose.txt",
    ]


def test_write_removes_caches_and_empty_old_folders(bench):
    write(bench.repo, {"lab/bench/checks/__pycache__/test_one.pyc": "", "lab/bench/fwd/__pycache__/types.pyc": ""})
    write(bench.repo, {"lab/bench/kit/__pycache__/oracle.pyc": ""})
    assert bench.run("--write").code == 0
    assert not (bench.repo / "lab/bench/checks").exists() and not (bench.repo / "lab/bench/fwd").exists()
    assert (bench.repo / "lab/bench/kit/__pycache__/oracle.pyc").exists()


def test_a_failure_during_the_write_prints_the_restore_commands(bench, monkeypatch):
    def full_disk(path, text):
        raise OSError("no space left")

    monkeypatch.setattr(REHOME, "write_text", full_disk)
    outcome = bench.run("--write")
    assert outcome.code == 2
    assert outcome.err.splitlines()[:4] == [
        "rehome: no space left",
        "rehome: the write stopped part way; restore the paths the script writes with:",
        "rehome: git restore --source=HEAD --staged --worktree -- lab docs",
        "rehome: git clean -fd -- lab/bench/homes",
    ]


def test_the_write_keeps_the_cache_of_the_root(bench):
    cache = bench.repo / "lab/bench/__pycache__"
    cache.mkdir()
    (cache / "conftest.pyc").write_bytes(b"")
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert (cache / "conftest.pyc").exists()


def test_the_write_removes_a_nested_old_folder(bench):
    bench.map["files"]["checks/deep/test_three.py"] = "homes/beta/test_three.py"
    bench.commit({"lab/bench/checks/deep/test_three.py": '"""The third tests."""\n'})
    outcome = bench.run("--write")
    assert outcome.code == 0, outcome.err
    assert not (bench.repo / "lab/bench/checks").exists()


def test_a_git_failure_during_the_write_prints_the_restore_commands(bench):
    (bench.repo / ".git/index.lock").touch()
    err = refused(bench, "--write")
    assert "rehome: git mv -- lab/bench/checks/_helper.py lab/bench/homes/alpha/helper.py failed: fatal: " in err
    assert "rehome: the write stopped part way; restore the paths the script writes with:\n" in err


@pytest.mark.parametrize("text", ["check:\n\techo homes\n", "check:\n\techo checks/test_one.py\n"])
def test_a_hand_edit_of_a_file_outside_the_cited_ones_is_written(bench, text):
    """The passes do not read it: an old name the patch writes stays."""
    bench.patch({"lab/Makefile": text})
    assert bench.run("--write").code == 0
    assert bench.read("lab/Makefile") == text


def test_the_next_steps_name_no_file_when_nothing_is_listed(bench):
    bench.commit({".claude/notes.md": "Nothing to list.\n", "docs/agents.md": "Nothing either.\n"})
    outcome = bench.run("--write")
    assert "  1. Edit by hand what the report-only files cite (none), and stage it.\n" in outcome.out


def test_the_defaults_name_the_repository_and_the_files_beside_the_script():
    args = REHOME.parse_args([])
    assert (args.repo, args.write) == (TOOL.parents[3], False)
    assert (args.map, args.patch) == (TOOL.parent / "rehome_map.json", TOOL.parent / "rehome_edits.patch")
