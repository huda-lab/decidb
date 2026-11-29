"""Name the mode a ``with_env`` call sets with ``Mode``, when the call sets one mode variable to one of its values.

A test that runs some queries under a mode of its own lays that mode's variable on a wrapper::

    cli = decidb_cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": "off"})

``DeciDBCli.under(mode)`` (testkit/harness/cli.py) is ``with_env(mode.to_env())``, and ``Mode(native=Native.OFF)
.to_env()`` is ``{"DECIDB_NATIVE_CONSTRUCTS": "off"}``, the same overlay with the same plain ``str`` value
(testkit/harness/config.py). So the call becomes::

    cli = decidb_cli.under(Mode(native=Native.OFF))

and the module imports ``Mode`` and the enums it names from ``testkit.harness.config``, on a line of its own after
its last top-level import.

In each Python file under ROOT/suites (hidden folders and ``__pycache__`` skipped), a call is rewritten when it is
``<anything>.with_env({V: "<value>"})``: one positional argument and no keyword, a dict literal of one item, ``V`` a
string literal naming the variable of a field of ``Mode`` (``VARIABLES``), and the value a string literal that spells a
member of that field's enum. Everything else stays as it is: a variable given by its constant's name (a kit test of
``with_env`` itself), instrumentation (``DECIDB_DUMP_MODEL``, ``DECIDB_TIME_LIMIT``, ``DECIDB_PROFILE``), a value that
is no member (``"unknown_backend"``, ``""``), a value or a dict held in a variable, and a dict of several items.

The run stops (exit 2) with the file and line, for a person to convert, where a call it would rewrite holds a comment
or anything else between its brackets than the dict, where the module already imports from ``testkit.harness.config``
or binds one of the names the rewrite imports, or where a call it would rewrite comes before the module's last
top-level import.

Usage, with the test environment's Python (it provides Black), from the repository root::

    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_under.py test/decide            # dry run
    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_under.py test/decide --write    # apply it
    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_under.py --self-test            # the probes

The run, its checks, its exit status and the self-test are those of ``codemod_kit.py``; the self-test also checks
``VARIABLES`` against ``Mode`` itself.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import codemod_kit as kit

#: The module that defines ``Mode`` and its enums, imported by the rewritten files.
CONFIG = "testkit.harness.config"
#: Its file, which the self-test reads to check ``VARIABLES``.
CONFIG_FILE = kit.OWN_FOLDER.parents[1] / "testkit" / "harness" / "config.py"
#: Each variable a field of ``Mode`` sets: that field, its enum's name, and each member's name by its value.
VARIABLES = {
    "DECIDB_FORCE_SOLVER": ("solver", "Solver", {"gurobi": "GUROBI", "highs": "HIGHS"}),
    "DECIDB_TEST_DIRECT_SOLVE": ("direct", "DirectSolve", {"off": "OFF", "auto": "AUTO", "require": "REQUIRE"}),
    "DECIDB_NATIVE_CONSTRUCTS": ("native", "Native", {"off": "OFF", "force": "FORCE", "on": "ON"}),
}

Problem = tuple[int, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class Call:
    """A ``with_env`` call the codemod rewrites: the call, the field it sets and the member, by its enum's name."""

    node: ast.Call
    field: str
    enum: str
    member: str


def member_of(node: ast.Call) -> Call | None:
    """The call as a ``Call`` when it sets one mode variable to a member of its field's enum, else None."""
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "with_env"):
        return None
    if node.keywords or len(node.args) != 1 or not isinstance(node.args[0], ast.Dict) or len(node.args[0].keys) != 1:
        return None
    key, value = node.args[0].keys[0], node.args[0].values[0]
    field, enum, members = VARIABLES.get(literal(key), (None, None, {}))
    member = members.get(literal(value))
    return None if member is None else Call(node=node, field=field, enum=enum, member=member)


def literal(node: ast.AST | None) -> object:
    """The value of a literal, or None for anything else (a name, a call, the ``**`` of an unpacked dict)."""
    return node.value if isinstance(node, ast.Constant) else None


def replacement(call: Call) -> str:
    """The text that takes the place of ``with_env(...)``."""
    return f"under(Mode({call.field}={call.enum}.{call.member}))"


class Planner:
    """The plan of one file: the calls it rewrites and the import it adds, or the problems that stop the run."""

    def __init__(self, data: bytes) -> None:
        self.source = kit.Source(data)
        self.tree = ast.parse(data)
        self.calls = [call for node in ast.walk(self.tree) if isinstance(node, ast.Call) if (call := member_of(node))]
        imports = [node for node in self.tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
        self.last_import = imports[-1] if imports else None

    def names(self) -> list[str]:
        """The names the rewrite imports: ``Mode`` and the enums of the fields it names, sorted."""
        return sorted({"Mode", *(call.enum for call in self.calls)})

    def span(self, call: Call) -> tuple[int, int]:
        """The bytes of ``with_env(...)``: from the attribute's name to the call's closing bracket."""
        return self.source.end(call.node.func) - len("with_env"), self.source.end(call.node)

    def problems(self) -> list[Problem]:
        """The shapes this codemod leaves for a person, each with its line."""
        found = [problem for call in self.calls if (problem := self.call_problem(call))]
        return found + self.import_problems()

    def call_problem(self, call: Call) -> Problem | None:
        """Why one call cannot be rewritten as a whole, or None."""
        dictionary = call.node.args[0]
        key, value = (self.source.text(node).encode() for node in (dictionary.keys[0], dictionary.values[0]))
        pattern = rb"with_env\(\s*\{\s*" + re.escape(key) + rb"\s*:\s*" + re.escape(value) + rb"\s*,?\s*\}\s*,?\s*\)"
        start, end = self.span(call)
        if not re.fullmatch(pattern, self.source.data[start:end]):
            return call.node.lineno, "the with_env call holds more than its dict (a comment?); convert it by hand"
        if self.last_import is None or call.node.lineno <= self.last_import.end_lineno:
            return call.node.lineno, "the with_env call comes before the module's last import; convert it by hand"
        return None

    def import_problems(self) -> list[Problem]:
        """What the added import would meet in the module: an import from the config module, or a name the import adds
        that the module holds already."""
        found = []
        wanted = set(self.names())
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.module == CONFIG:
                found.append((node.lineno, f"the module imports from {CONFIG} already; convert it by hand"))
            elif held(node) & wanted:
                names = ", ".join(sorted(held(node) & wanted))
                found.append((node.lineno, f"the module holds {names}, which the rewrite imports; convert it by hand"))
        return found

    def planned(self) -> kit.Plan:
        """The edits, the expected tree and the summary of the rewrite."""
        line = f"from {CONFIG} import {', '.join(self.names())}\n".encode()
        after = self.source.starts[self.last_import.end_lineno]
        edits = [(*self.span(call), replacement(call).encode()) for call in self.calls]
        edits.append((after, after, line))
        changes = [(call.node.lineno, f"with_env becomes {replacement(call)}") for call in self.calls]
        changes.append((self.last_import.end_lineno, f"imports {', '.join(self.names())} from {CONFIG}"))
        self.rewrite_tree(line.decode())
        return kit.Plan(edits=tuple(edits), expected=self.tree, changes=tuple(sorted(changes)))

    def rewrite_tree(self, line: str) -> None:
        """The rule applied to ``self.tree`` itself, node by node: the tree the edited file must parse to."""
        for call in self.calls:
            mode = ast.Call(
                func=ast.Name(id="Mode", ctx=ast.Load()),
                args=[],
                keywords=[ast.keyword(arg=call.field, value=ast.parse(f"{call.enum}.{call.member}", mode="eval").body)],
            )
            call.node.func.attr = "under"
            call.node.args = [mode]
        index = self.tree.body.index(self.last_import) + 1
        self.tree.body.insert(index, ast.parse(line).body[0])


def held(node: ast.AST) -> set[str]:
    """The names one node holds: a name read or stored, a function's or class's name, an argument, an import's
    alias."""
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.arg):
        return {node.arg}
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {(alias.asname or alias.name).split(".")[0] for alias in node.names}
    return set()


def plan(data: bytes) -> kit.Plan:
    """The rule on one file's bytes (see the module's docstring)."""
    planner = Planner(data)
    if not planner.calls:
        return kit.Plan()
    problems = planner.problems()
    if problems:
        return kit.Plan(problems=tuple(sorted(problems)))
    return planner.planned()


def load_config() -> ModuleType:
    """testkit/harness/config.py, loaded from its file (it imports only the standard library)."""
    spec = importlib.util.spec_from_file_location("p4_under_config", CONFIG_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def table_problem(variables: dict[str, tuple[str, str, dict[str, str]]]) -> str | None:
    """``variables`` (``VARIABLES``) must be what testkit/harness/config.py says: one entry per field of ``Mode``, the
    variable that field's overlay sets, its enum, and each member of that enum by its value."""
    config = load_config()
    found = []
    for variable, (field, enum, members) in variables.items():
        actual = {member.value: member.name for member in getattr(config, enum)}
        found += [] if actual == members else [f"{enum} has {actual}, VARIABLES says {members}"]
        overlays = [config.Mode(**{field: member}).to_env() for member in getattr(config, enum)]
        found += [] if all(list(overlay) == [variable] for overlay in overlays) else [f"{field} sets {overlays}"]
    fields = sorted(field for field, _, _ in variables.values())
    every = sorted(config.Mode.__dataclass_fields__)
    found += [] if fields == every else [f"VARIABLES names the fields {fields}, Mode has {every}"]
    return "; ".join(found) or None


def wrong_tables_problem() -> str | None:
    """The check of ``VARIABLES`` must catch a member spelled wrong, two fields under each other's variables, and a
    field left out."""
    solver, native = VARIABLES["DECIDB_FORCE_SOLVER"], VARIABLES["DECIDB_NATIVE_CONSTRUCTS"]
    wrong = [
        {**VARIABLES, "DECIDB_NATIVE_CONSTRUCTS": (*native[:2], {**native[2], "on": "ONE"})},
        {**VARIABLES, "DECIDB_FORCE_SOLVER": native, "DECIDB_NATIVE_CONSTRUCTS": solver},
        {name: entry for name, entry in VARIABLES.items() if name != "DECIDB_NATIVE_CONSTRUCTS"},
    ]
    missed = [index for index, table in enumerate(wrong) if table_problem(table) is None]
    return f"wrong tables {missed} pass" if missed else None


SAMPLE = (
    "import pytest\n\n\ndef test_g(decidb_cli):\n"
    '    assert decidb_cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": "off"})\n',
    "import pytest\nfrom testkit.harness.config import Mode, Native\n\n\ndef test_g(decidb_cli):\n"
    "    assert decidb_cli.under(Mode(native=Native.OFF))\n",
)

CODEMOD = kit.Codemod(
    name="p4_under",
    plan=plan,
    script=Path(__file__).resolve(),
    doc=__doc__,
    sample=SAMPLE,
    checks=(
        ("VARIABLES: each field of Mode, its variable and its enum", functools.partial(table_problem, VARIABLES)),
        ("VARIABLES: a wrong table is caught", wrong_tables_problem),
    ),
)

if __name__ == "__main__":
    sys.exit(kit.main(CODEMOD))
