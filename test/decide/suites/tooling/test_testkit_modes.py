"""The kit's names for the mode a test runs a query under: ``Mode`` and ``DeciDBCli.under``
(``testkit/harness/config.py``, ``testkit/harness/cli.py``), and the two fixtures of ``conftest.py`` that stand for a
mode, ``mode_cli`` and ``unforced_solver``.

No test starts DeciDB. A wrapper is built on a binary that is never run, and ``dump_model``'s process is a stand-in that
records what it was given; the CLI fixtures' wrappers are only compared. A test that reads ``DECIDB_FORCE_SOLVER`` sets
or removes it first, with a ``MonkeyPatch`` of its own, so every test reads the same in each mode of the matrix.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from testkit.cases.checked_cli import CheckedCli
from testkit.harness import cli as cli_module
from testkit.harness.config import FORCE_SOLVER_ENV, DirectSolve, Mode, Native, Solver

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
