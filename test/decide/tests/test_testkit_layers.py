"""The test kit's import contract (``testkit/layers.py``): each rule on a tree that breaks it, and the kit itself; and
the suite's old import paths, which reach the kit.

A tree is ``CLEAN`` with some modules changed or added, written under ``tmp_path``. This process only parses a tree: no
test imports a module of one or starts DeciDB. One test runs ``python -m testkit.layers`` in a child process, on a tree
that holds a copy of the real ``layers.py``. A broken tree must be reported for its rule alone, at the module that
breaks it.

An old import path that is an alias (a Phase 2 forwarder) must be the kit's module itself, so a name, an enum above all,
is one object whichever path imported it. ``get_solver``, whose gurobipy probe the third-party rule puts in
``oracle/solvers/``, must still raise its old error where gurobipy cannot be imported.
"""

from __future__ import annotations

import importlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from testkit import layers
from testkit.layers import Rule, Violation, check
from testkit.oracle import language, model, recorder

from . import _scope_oracle

#: How every module of a tree opens, as every module of the kit does: a docstring, then the future import.
HEAD = '"""A module of a tree."""\n\nfrom __future__ import annotations\n\n'

#: A tree that keeps every rule. Each layer imports what it may, one import is relative, the meta layer imports the
#: standard library alone, and gurobipy is imported inside a function of oracle/solvers/, in a ``try`` as an
#: availability probe does: a function body holds every statement nested in it. The meta layer reads an attribute of
#: ``sys`` and imports a name from it, and ``harness/config.py`` reads ``os.path`` and imports ``path`` from ``os``:
#: none of them is the import system's state.
CLEAN = {
    "__init__.py": "",
    "layers.py": "import ast\nimport sys\nfrom sys import exit\n\nNAMES = sys.stdlib_module_names\n",
    "harness/__init__.py": "",
    "harness/config.py": "import os\nfrom os import path\n\nHOME = path.join(os.path.expanduser('~'), '.decidb')\n",
    "harness/output.py": "import re\n\nfrom testkit.harness import config\n",
    "oracle/__init__.py": "",
    "oracle/model.py": "from enum import Enum\n",
    "oracle/solvers/__init__.py": "",
    "oracle/solvers/gurobi.py": (
        "from testkit.oracle import model\n\n\n"
        "def available():\n"
        "    try:\n"
        "        import gurobipy\n"
        "    except ImportError:\n"
        "        return False\n"
        "    return True\n"
    ),
    "judge/__init__.py": "",
    "judge/errors.py": "from testkit.harness import output\n\nfrom ..oracle import model\n",
    "cases/__init__.py": "",
    "cases/sqltext.py": "from testkit.judge import errors\n",
    "plugins/__init__.py": "",
    "plugins/workers.py": "import _pytest.nodes\nimport pytest\nimport xdist\n",
    "plugins/skip_audit.py": "from testkit import cases\nfrom testkit.plugins import workers\n",
}

#: Each rule, and a change to ``CLEAN`` that breaks it; a rule with several ways to break has one case for each. In
#: "layer-meta", a module outside the five packages is in the meta layer. In "sys-bound-otherwise", the name ``sys``
#: comes from an import of another module. In "init", a package resolves a relative import against itself. In "cycle",
#: importing a name reads the module that holds it.
BROKEN = [
    pytest.param(Rule.LAYER, {"oracle/model.py": "from ..harness import config\n"}, id="layer"),
    pytest.param(Rule.LAYER, {"layers.py": "from testkit.harness import config\n"}, id="layer-meta"),
    pytest.param(Rule.THIRD_PARTY, {"cases/sqltext.py": "import pytest\n"}, id="third-party-outside-its-package"),
    pytest.param(Rule.THIRD_PARTY, {"judge/errors.py": "import numpy\n"}, id="third-party-not-allowed"),
    pytest.param(Rule.THIRD_PARTY, {"oracle/solvers/gurobi.py": "import gurobipy\n"}, id="third-party-module-level"),
    pytest.param(Rule.OLD_PATH, {"judge/errors.py": "from decidb_cli import DeciDBCli\n"}, id="old-path"),
    pytest.param(Rule.SYS, {"harness/config.py": "import sys\n\nsys.path.insert(0, '.')\n"}, id="sys-path"),
    pytest.param(Rule.SYS, {"harness/config.py": "import sys\n\nsys.modules[__name__] = sys\n"}, id="sys-modules"),
    pytest.param(
        Rule.SYS,
        {"harness/config.py": "import sys as interpreter\n\ninterpreter.path.insert(0, '.')\n"},
        id="sys-under-another-name",
    ),
    pytest.param(
        Rule.SYS,
        {"harness/config.py": "from os import sys\n\nsys.modules[__name__] = sys\n"},
        id="sys-bound-otherwise",
    ),
    pytest.param(
        Rule.SYS,
        {"harness/config.py": "from sys import modules\n\nmodules[__name__] = None\n"},
        id="sys-modules-by-name",
    ),
    pytest.param(Rule.SYS, {"harness/config.py": "from sys import *\n\npath.insert(0, '.')\n"}, id="sys-star"),
    pytest.param(Rule.INIT, {"judge/__init__.py": "from . import errors\n"}, id="init"),
    pytest.param(Rule.CYCLE, {"harness/config.py": "from testkit.harness.output import parse\n"}, id="cycle"),
]


def write_tree(root: Path, changes: dict[str, str]) -> Path:
    """Write ``CLEAN`` with ``changes`` applied as the package ``root/testkit``, and return its folder."""
    package = root / "testkit"
    for relative, body in {**CLEAN, **changes}.items():
        path = package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEAD + body, encoding="utf-8")
    return package


def test_a_tree_that_keeps_every_rule_has_no_violation(tmp_path):
    assert check(write_tree(tmp_path, {})) == []


@pytest.mark.parametrize(("rule", "changes"), BROKEN)
def test_a_tree_that_breaks_a_rule_is_reported_for_that_rule_alone(tmp_path, rule, changes):
    violations = check(write_tree(tmp_path, changes))
    assert {(violation.rule, violation.path) for violation in violations} == {
        (rule, f"testkit/{module}") for module in changes
    }, violations


@pytest.mark.parametrize(
    ("body", "line", "attribute"),
    [
        ("from sys import (\n    exit,\n    modules as loaded,\n)\n", 5, "modules"),
        ("import sys as interpreter\n\ninterpreter.path.insert(0, '.')\n", 7, "path"),
    ],
    ids=["from-import", "attribute"],
)
def test_a_sys_violation_is_at_the_line_that_reads_sys_and_names_its_attribute_not_the_alias(
    tmp_path, body, line, attribute
):
    violation = Violation(path="testkit/harness/config.py", line=line, rule=Rule.SYS, message=f"uses sys.{attribute}")
    assert check(write_tree(tmp_path, {"harness/config.py": body})) == [violation]


def test_an_import_inside_a_function_is_no_edge_of_the_cycle_rule(tmp_path):
    # A coroutine: the gurobi probe of CLEAN already holds an import inside a plain function.
    changes = {"harness/config.py": "async def output():\n    from testkit.harness import output\n"}
    assert check(write_tree(tmp_path, changes)) == []


def test_a_cycle_of_three_modules_is_one_violation_that_names_all_three(tmp_path):
    changes = {
        "harness/process.py": "from testkit.harness import output\n",
        "harness/config.py": "from testkit.harness import process\n",
    }
    members = "testkit.harness.config, testkit.harness.output, testkit.harness.process"
    assert check(write_tree(tmp_path, changes)) == [
        Violation(
            path="testkit/harness/config.py",
            line=5,
            rule=Rule.CYCLE,
            message=f"module-level imports form a cycle: {members}",
        )
    ]


def test_a_relative_import_that_climbs_out_of_the_kit_is_raised_at_its_statement(tmp_path):
    changes = {"harness/config.py": "from ... import config\n"}
    message = r"^testkit/harness/config\.py:5: attempted relative import beyond top-level package$"
    with pytest.raises(ImportError, match=message):
        check(write_tree(tmp_path, changes))


def test_the_kit_keeps_every_rule():
    assert check(Path(layers.__file__).resolve().parent) == []


@pytest.mark.parametrize(
    ("changes", "status"),
    [({}, 0), ({"harness/config.py": "from testkit.harness import output\n"}, 1)],
    ids=["clean", "cycle"],
)
def test_python_m_testkit_layers_exits_1_on_a_violation(tmp_path, changes, status):
    package = write_tree(tmp_path, changes)
    shutil.copy(layers.__file__, package / "layers.py")
    result = subprocess.run(
        [sys.executable, "-m", "testkit.layers"], cwd=tmp_path, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == status, result.stdout + result.stderr
    assert ("testkit/harness/config.py:5: cycle:" in result.stdout) == bool(status), result.stdout


# ---------------------------------------------------------------------------
# The old import paths
# ---------------------------------------------------------------------------

#: Each old import path that is an alias, and the module of the kit it is.
ALIASES = {
    "solver.types": "testkit.oracle.model",
    "solver.base": "testkit.oracle.recorder",
    "solver.factory": "testkit.oracle.recorder",
    "tests._anr_oracle": "testkit.oracle.language",
    "tests._brute_force": "testkit.oracle.brute_force",
    "tests._number_range": "testkit.oracle.number_range",
    "tests._oracle_helpers": "testkit.oracle.encodings",
    "tests._output_helpers": "testkit.harness.output",
    "comparison.compare": "testkit.judge.answer",
    "tests._diagnostic_invariants": "testkit.judge.invariants",
}


@pytest.mark.parametrize(("old", "new"), list(ALIASES.items()), ids=list(ALIASES))
def test_an_old_import_path_is_the_module_of_the_kit(old, new):
    kit_module = importlib.import_module(new)
    package, _, name = old.rpartition(".")
    assert importlib.import_module(old) is kit_module
    # What ``from . import _anr_oracle`` reads: the attribute of the package.
    assert getattr(importlib.import_module(package), name) is kit_module


def test_an_enum_from_an_old_import_path_is_the_kits_enum():
    from solver.types import ObjSense

    # An Enum compares its members by identity, so a sense read through one path equals it read through the other.
    assert ObjSense is model.ObjSense


@pytest.mark.parametrize("name", ["RelationColumns", "key_value"])
def test_the_scope_oracle_names_the_key_objects_of_the_language_oracle(name):
    # So a key built for one oracle is read alike by the other: key_value tests isinstance(element, RelationColumns).
    assert getattr(_scope_oracle, name) is getattr(language, name)


class UnloadableGurobipy:
    """A finder that fails the import of gurobipy as an installed gurobipy whose library cannot load does: with a plain
    ``ImportError``, which is not a ``ModuleNotFoundError``."""

    def find_spec(self, name: str, path: object = None, target: object = None) -> None:
        if name == "gurobipy":
            raise ImportError("dlopen(libgurobi.dylib): Library not loaded")


def gurobipy_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """gurobipy is not installed: its import raises ``ModuleNotFoundError``."""
    monkeypatch.setitem(sys.modules, "gurobipy", None)


def gurobipy_unloadable(monkeypatch: pytest.MonkeyPatch) -> None:
    """gurobipy is installed but cannot load: its import raises a plain ``ImportError``."""
    monkeypatch.delitem(sys.modules, "gurobipy", raising=False)  # so the import asks the finders, not the cache
    monkeypatch.setattr(sys, "meta_path", [UnloadableGurobipy(), *sys.meta_path])


@pytest.mark.parametrize(
    ("break_gurobipy", "cause"),
    [(gurobipy_absent, ModuleNotFoundError), (gurobipy_unloadable, ImportError)],
    ids=["absent", "unloadable"],
)
def test_get_solver_without_gurobipy_raises_its_old_import_error(monkeypatch, break_gurobipy, cause):
    break_gurobipy(monkeypatch)
    message = (
        r"^gurobipy is required for the DECIDE oracle\. Install it with: pip install 'gurobipy>=12\.0' "
        r"\(requires a valid Gurobi license\)\.$"
    )
    with pytest.raises(ImportError, match=message) as raised:
        recorder.get_solver()
    assert type(raised.value) is ImportError
    # The error gurobipy's import raised, whichever class it has, is chained as the cause.
    assert type(raised.value.__cause__) is cause
