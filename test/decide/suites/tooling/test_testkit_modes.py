"""The kit's names for the mode a test runs a query under: ``Mode`` and ``DeciDBCli.under``
(``testkit/harness/config.py``, ``testkit/harness/cli.py``), and the two fixtures of ``conftest.py`` that stand for a
mode, ``mode_cli`` and ``unforced_solver``; and the scan that finds a test file wiring a mode by hand where the kit
names it.

No test starts DeciDB. A wrapper is built on a binary that is never run, and ``dump_model``'s process is a stand-in that
records what it was given; the CLI fixtures' wrappers are only compared. A test that reads ``DECIDB_FORCE_SOLVER`` sets
or removes it first, with a ``MonkeyPatch`` of its own, so every test reads the same in each mode of the matrix.
"""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

from testkit.cases.checked_cli import CheckedCli
from testkit.harness import cli as cli_module
from testkit.harness.config import (
    DIRECT_SOLVE_ENV,
    FORCE_SOLVER_ENV,
    NATIVE_CONSTRUCTS_ENV,
    DirectSolve,
    Mode,
    Native,
    Solver,
)

#: A binary and a database no test runs.
EXE, DB = "/no/such/decidb", "/no/such/decidb.db"

#: Each field of ``Mode``, the variable DeciDB or the wrapper reads for it, and each member with its spelling.
FIELDS = [
    ("solver", "DECIDB_FORCE_SOLVER", Solver, {Solver.GUROBI: "gurobi", Solver.HIGHS: "highs"}),
    (
        "direct",
        "DECIDB_TEST_DIRECT_SOLVE",
        DirectSolve,
        {DirectSolve.OFF: "off", DirectSolve.AUTO: "auto", DirectSolve.REQUIRE: "require"},
    ),
    ("native", "DECIDB_NATIVE_CONSTRUCTS", Native, {Native.OFF: "off", Native.FORCE: "force", Native.ON: "on"}),
]

#: Every (field, variable, member, spelling) of ``FIELDS``.
MEMBERS = [
    pytest.param(field, variable, member, spelling, id=f"{field}-{spelling}")
    for field, variable, kind, spellings in FIELDS
    for member, spelling in spellings.items()
]

#: The CLI fixtures a test's parametrization may name for ``mode_cli``.
CLI_FIXTURES = ["decidb_cli", "decidb_cli_highs", "decidb_cli_gurobi"]


# ---------------------------------------------------------------------------
# Mode and under
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("kind", "spellings"), [entry[2:] for entry in FIELDS], ids=[entry[0] for entry in FIELDS])
def test_the_table_spells_every_member_of_each_fields_enum(kind, spellings):
    assert list(spellings) == list(kind)


@pytest.mark.parametrize(("field", "variable", "member", "spelling"), MEMBERS)
def test_a_mode_of_one_field_sets_its_variable_to_the_members_spelling(field, variable, member, spelling):
    overlay = Mode(**{field: member}).to_env()
    assert overlay == {variable: spelling}
    assert type(overlay[variable]) is str


def test_a_mode_that_names_no_field_sets_no_variable():
    assert Mode().to_env() == {}


def test_a_mode_of_every_field_sets_every_variable():
    mode = Mode(solver=Solver.HIGHS, direct=DirectSolve.OFF, native=Native.FORCE)
    assert mode.to_env() == {
        "DECIDB_FORCE_SOLVER": "highs",
        "DECIDB_TEST_DIRECT_SOLVE": "off",
        "DECIDB_NATIVE_CONSTRUCTS": "force",
    }


@pytest.mark.parametrize("verify", [False, True], ids=["serializer-off", "serializer-on"])
def test_under_is_with_env_of_the_modes_overlay(verify):
    cli = CheckedCli(EXE, DB, env={FORCE_SOLVER_ENV: "gurobi"}, verify_serializer=verify)
    under = cli.under(Mode(solver=Solver.HIGHS, native=Native.OFF))
    with_env = cli.with_env({"DECIDB_FORCE_SOLVER": "highs", "DECIDB_NATIVE_CONSTRUCTS": "off"})
    assert (type(under), under.exe, under.db, under.verify_serializer) == (CheckedCli, EXE, DB, verify)
    assert (type(with_env), with_env.exe, with_env.db, with_env.verify_serializer) == (CheckedCli, EXE, DB, verify)
    assert list(under.env.items()) == list(with_env.env.items())
    assert [type(value) for value in under.env.values()] == [str, str]
    assert cli.env == {FORCE_SOLVER_ENV: "gurobi"}


@pytest.mark.parametrize("serializer", [False, True], ids=["serializer-off", "serializer-on"])
def test_under_a_mode_that_names_the_serializer_pins_it(serializer):
    cli = CheckedCli(EXE, DB, env={FORCE_SOLVER_ENV: "gurobi"}, verify_serializer=not serializer)
    under = cli.under(Mode(serializer=serializer))
    assert (type(under), under.env, under.verify_serializer) == (CheckedCli, {FORCE_SOLVER_ENV: "gurobi"}, serializer)
    assert cli.verify_serializer is not serializer


def test_dump_model_runs_its_query_under_direct_solve_off(monkeypatch, tmp_path):
    """``dump_model`` lays ``Mode(direct=DirectSolve.OFF)`` over the wrapper's own overlay, which it otherwise keeps."""
    calls = []

    def stand_in(argv, sql, *, timeout=None, env=None, input=None):
        calls.append((argv, sql, env))
        Path(env["DECIDB_DUMP_MODEL"]).write_text("model\n")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(cli_module, "run", stand_in)
    overlay = {"DECIDB_TEST_DIRECT_SOLVE": "require", FORCE_SOLVER_ENV: "highs"}
    cli = CheckedCli(EXE, DB, env=overlay, verify_serializer=False)
    assert cli.dump_model("SELECT 1", tmp_path / "m.dump") == "model\n"
    [(argv, sql, env)] = calls
    assert sql == "SET threads=1; SELECT 1"
    assert argv[:3] == [EXE, DB, "-readonly"] and argv[-2:] == ["-c", sql]
    assert "SET decide_direct_solve='off';" in argv and "SET decide_direct_solve='require';" not in argv
    assert (env["DECIDB_TEST_DIRECT_SOLVE"], env[FORCE_SOLVER_ENV]) == ("off", "highs")
    assert cli.env == {"DECIDB_TEST_DIRECT_SOLVE": "require", FORCE_SOLVER_ENV: "highs"}


# ---------------------------------------------------------------------------
# The fixtures mode_cli and unforced_solver
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode_cli", CLI_FIXTURES, indirect=["mode_cli"])
def test_mode_cli_is_the_cli_fixture_its_parameter_names(
    request, mode_cli, decidb_cli, decidb_cli_highs, decidb_cli_gurobi
):
    name = request.node.callspec.params["mode_cli"]
    taken = {"decidb_cli": decidb_cli, "decidb_cli_highs": decidb_cli_highs, "decidb_cli_gurobi": decidb_cli_gurobi}
    assert mode_cli is taken[name]
    assert request.node.callspec.id == name


@pytest.fixture(params=["highs", None], ids=["forced", "unforced"])
def run_solver(request):
    """The run's ``DECIDB_FORCE_SOLVER`` for the test, ``highs`` or none, set with a ``MonkeyPatch`` of its own, so
    that the test's ``monkeypatch`` holds only what ``unforced_solver`` changed."""
    with pytest.MonkeyPatch.context() as patch:
        if request.param is None:
            patch.delenv(FORCE_SOLVER_ENV, raising=False)
        else:
            patch.setenv(FORCE_SOLVER_ENV, request.param)
        yield request.param


def test_unforced_solver_removes_the_runs_forced_solver_until_the_test_ends(run_solver, unforced_solver, monkeypatch):
    assert FORCE_SOLVER_ENV not in os.environ
    monkeypatch.undo()
    assert os.environ.get(FORCE_SOLVER_ENV) == run_solver


# ---------------------------------------------------------------------------
# No test wires a mode by hand
# ---------------------------------------------------------------------------

#: The folder of the tests.
SUITES = Path(__file__).resolve().parents[1]

#: Each variable a field of ``Mode`` sets, with that field's enum.
MODE_ENUMS = {FORCE_SOLVER_ENV: Solver, DIRECT_SOLVE_ENV: DirectSolve, NATIVE_CONSTRUCTS_ENV: Native}


def fetches_by_name(node: ast.AST) -> bool:
    """A call of ``getfixturevalue``, where ``mode_cli`` takes the fixture its parametrization names."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "getfixturevalue"


def imports_the_autouse_fixture(node: ast.AST) -> bool:
    """An import of ``_allow_direct_path``, where a module declares ``unforced_solver``."""
    imports = isinstance(node, (ast.Import, ast.ImportFrom))
    return imports and any(alias.name == "_allow_direct_path" for alias in node.names)


def sets_one_mode(node: ast.AST) -> bool:
    """A ``with_env`` call that sets one mode variable to a member of its field's enum, written as literals, where
    ``under(Mode(...))`` names it instead."""
    overlay = one_item_overlay(node)
    key, value = (overlay.keys[0], overlay.values[0]) if overlay is not None else (None, None)
    return literal(value) in {member.value for member in MODE_ENUMS.get(literal(key), ())}


def one_item_overlay(node: ast.AST) -> ast.Dict | None:
    """The argument of a ``with_env`` call given one dict literal of one item and nothing else, or None."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "with_env"):
        return None
    overlay = node.args[0] if len(node.args) == 1 and not node.keywords else None
    return overlay if isinstance(overlay, ast.Dict) and len(overlay.keys) == 1 else None


def literal(node: ast.AST | None) -> object:
    """The value of a literal, or None for anything else (a name, a call, the ``**`` of an unpacked dict)."""
    return node.value if isinstance(node, ast.Constant) else None


#: Each way of wiring a mode by hand, and its test.
HAND_WIRED = [
    ("fetches a fixture by name", fetches_by_name),
    ("imports _allow_direct_path", imports_the_autouse_fixture),
    ("sets one mode with with_env", sets_one_mode),
]


def hand_wired(source: str) -> list[str]:
    """Each place the source wires a mode by hand, as ``line: what``."""
    tree = ast.parse(source)
    return [f"{node.lineno}: {what}" for node in ast.walk(tree) for what, found in HAND_WIRED if found(node)]


def test_no_test_file_wires_a_mode_by_hand():
    files = sorted(SUITES.rglob("*.py"))
    found = [f"{path.relative_to(SUITES)}:{place}" for path in files for place in hand_wired(path.read_text())]
    assert len(files) > 100 and found == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("cli = request.getfixturevalue(cli_fixture)\n", ["1: fetches a fixture by name"], id="fetch"),
        pytest.param("cli = getfixturevalue(cli_fixture)\n", [], id="fetch-not-a-method"),
        pytest.param("cli = request.fixturevalue(cli_fixture)\n", [], id="fetch-another-method"),
        pytest.param(
            "from suites.direct.oracle_common import _allow_direct_path, run\n",
            ["1: imports _allow_direct_path"],
            id="autouse-from",
        ),
        pytest.param("import _allow_direct_path\n", ["1: imports _allow_direct_path"], id="autouse-module"),
        pytest.param("from suites.direct.oracle_common import run\n", [], id="autouse-another-name"),
        pytest.param(
            'cli = decidb_cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": "off"})\n',
            ["1: sets one mode with with_env"],
            id="with-env-native",
        ),
        pytest.param(
            'cli.with_env({"DECIDB_FORCE_SOLVER": "highs"})\ncli.with_env({"DECIDB_TEST_DIRECT_SOLVE": "require"})\n',
            ["1: sets one mode with with_env", "2: sets one mode with with_env"],
            id="with-env-solver-and-direct",
        ),
        pytest.param('cli.other({"DECIDB_NATIVE_CONSTRUCTS": "off"})\n', [], id="with-env-another-method"),
        pytest.param('with_env({"DECIDB_NATIVE_CONSTRUCTS": "off"})\n', [], id="with-env-not-a-method"),
        pytest.param('cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": "off"}, extra=1)\n', [], id="with-env-keyword"),
        pytest.param('cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": "off"}, env)\n', [], id="with-env-two-arguments"),
        pytest.param("cli.with_env(env)\n", [], id="with-env-a-variable"),
        pytest.param(
            'cli.with_env({"DECIDB_FORCE_SOLVER": "highs", "DECIDB_NATIVE_CONSTRUCTS": "off"})\n',
            [],
            id="with-env-two-items",
        ),
        pytest.param('cli.with_env({DIRECT_SOLVE_ENV: "off"})\n', [], id="with-env-key-a-name"),
        pytest.param('cli.with_env({"DECIDB_DUMP_MODEL": "off"})\n', [], id="with-env-no-mode-variable"),
        pytest.param('cli.with_env({"DECIDB_FORCE_SOLVER": "unknown_backend"})\n', [], id="with-env-no-member"),
        pytest.param('cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": native})\n', [], id="with-env-value-a-name"),
        pytest.param('cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": off})\n', [], id="with-env-value-a-name-like-a-member"),
        pytest.param(
            'cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": "off", "DECIDB_DUMP_MODEL": p})\n', [], id="with-env-mode-first"
        ),
        pytest.param("cli.with_env({**env})\n", [], id="with-env-unpacked"),
    ],
)
def test_the_scan_finds_each_way_of_wiring_a_mode_by_hand(source, expected):
    assert hand_wired(source) == expected
