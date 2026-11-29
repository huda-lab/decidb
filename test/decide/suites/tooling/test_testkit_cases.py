"""The raw case and its engine (``testkit/cases/case.py``, ``testkit/cases/engine.py``), and the twin rule's clause for
a case table (``testkit/plugins/twins.py``).

No test runs the binary or Gurobi: the CLI and the connection are stand-ins that log their calls, and the oracle is a
``RecordingSolver`` over a stand-in backend that answers per objective sense. The model is 3 rows with ``v=(5, 4, 3)``
and ``w=(2, 2, 3)``, ``SUM(x * w) <= 4``: maximizing ``SUM(x * v)`` gives 9 at ``x=(1, 1, 0)``, minimizing gives 0.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from testkit.cases import engine
from testkit.cases.case import RawCase
from testkit.oracle.model import ObjSense, RecordedModel, SolverResult, SolverStatus, SolveSettings, VarType
from testkit.oracle.recorder import RecordingSolver
from testkit.plugins.twins import twins

COLUMNS = ["id", "v", "w", "x"]
DATA = [(1, 5.0, 2.0), (2, 4.0, 2.0), (3, 3.0, 3.0)]
RIGHT = [(1, 5.0, 2.0, 1), (2, 4.0, 2.0, 1), (3, 3.0, 3.0, 0)]
WRONG = [(1, 5.0, 2.0, 1), (2, 4.0, 2.0, 0), (3, 3.0, 3.0, 1)]


class SenseBackend:
    """A backend that keeps what it is asked to solve and answers per objective sense: 9 at ``x=(1, 1, 0)`` for a
    maximum, 0 at ``x=(0, 0, 0)`` for a minimum."""

    name, digest = "fake", "00000000"

    def __init__(self, log: list | None = None, *, maximum: float = 9.0) -> None:
        self.log = [] if log is None else log
        self.maximum = maximum
        self.solved: list[RecordedModel] = []

    def available(self) -> bool:
        return True

    def require(self) -> None:
        pass

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult:
        self.solved.append(model)
        self.log.append(("solve", model.name))
        if model.objective.sense is ObjSense.MAXIMIZE:
            return SolverResult(SolverStatus.OPTIMAL, self.maximum, {"x_0": 1.0, "x_1": 1.0, "x_2": 0.0})
        return SolverResult(SolverStatus.OPTIMAL, 0.0, {"x_0": 0.0, "x_1": 0.0, "x_2": 0.0})


class LoggedSolver(RecordingSolver):
    """A ``RecordingSolver`` that logs the model it starts."""

    def __init__(self, backend: SenseBackend) -> None:
        super().__init__(backend)
        self.log = backend.log

    def create_model(self, name: str) -> None:
        self.log.append(("create_model", name))
        super().create_model(name)


class FakeCli:
    """DeciDB's stand-in: logs each query and answers with ``rows``."""

    def __init__(self, log: list, rows: list[tuple]) -> None:
        self.log, self.rows = log, rows

    def execute(self, sql: str) -> tuple[list[tuple], list[str]]:
        self.log.append(("execute", sql))
        return self.rows, list(COLUMNS)


class FakeConn:
    """The data connection's stand-in: logs each query and fetches ``DATA``."""

    def __init__(self, log: list) -> None:
        self.log = log

    def execute(self, sql: str) -> FakeConn:
        self.log.append(("fetch", sql))
        return self

    def fetchall(self) -> list[tuple]:
        return list(DATA)


def knapsack(sense: ObjSense):
    """The model function of a case: 3 binaries, ``SUM(x * w) <= 4``, ``sense`` ``SUM(x * v)``."""

    def model(oracle: RecordingSolver, data: list[tuple]) -> None:
        names = [f"x_{i}" for i in range(len(data))]
        for name in names:
            oracle.add_variable(name, VarType.BINARY)
        oracle.add_constraint({n: row[2] for n, row in zip(names, data)}, "<=", 4.0, name="capacity")
        oracle.set_objective({n: row[1] for n, row in zip(names, data)}, sense)

    return model


def by_value(cols: list[str]):
    """The coefficients of ``MAXIMIZE SUM(x * v)`` from the answer's columns."""
    return lambda row: {"x": float(row[cols.index("v")])}


CASE = RawCase(
    "test_knapsack",
    sql="SELECT id, v, w, x FROM t DECIDE x(BOOL) SUCH THAT SUM(x * w) <= 4 MAXIMIZE SUM(x * v)",
    data_sql="SELECT id, v, w FROM t",
    label="knapsack",
    model=knapsack(ObjSense.MAXIMIZE),
    coeff=by_value,
)


def ran(case: RawCase, rows: list[tuple], *, maximum: float = 9.0) -> list:
    """Run ``case`` with the real ``compare_solutions`` over the stand-ins; return the log."""
    log: list = []
    engine.run(case, FakeCli(log, rows), FakeConn(log), LoggedSolver(SenseBackend(log, maximum=maximum)))
    return log


@pytest.fixture
def checks(monkeypatch) -> list:
    """The calls of ``compare_solutions`` the engine makes, as (args, kwargs), in place of the real check."""
    calls: list = []
    monkeypatch.setattr(engine, "compare_solutions", lambda *args, **kwargs: calls.append((args, kwargs)))
    return calls


# --------------------------------------------------------------------------- the steps


def test_a_case_takes_the_steps_of_the_test_it_restates_in_order(monkeypatch):
    log: list = []

    def model(oracle, data):
        log.append(("model", data))
        knapsack(ObjSense.MAXIMIZE)(oracle, data)

    def coeff(cols):
        log.append(("coeff", cols))
        return by_value(cols)

    def check(*args, **kwargs):
        log.append(("check", args, kwargs))

    monkeypatch.setattr(engine, "compare_solutions", check)
    backend = SenseBackend(log)
    case = replace(CASE, model=model, coeff=coeff, decisions=("x", "y"))
    engine.run(case, FakeCli(log, RIGHT), FakeConn(log), LoggedSolver(backend))
    assert [entry[0] for entry in log] == ["execute", "fetch", "create_model", "model", "solve", "coeff", "check"]
    assert log[0] == ("execute", CASE.sql) and log[1] == ("fetch", CASE.data_sql)
    assert log[2] == ("create_model", "knapsack") and log[4] == ("solve", "knapsack")
    assert log[3] == ("model", DATA) and log[5] == ("coeff", COLUMNS)
    args, kwargs = log[6][1], log[6][2]
    assert args[:2] == (RIGHT, COLUMNS) and args[3:] == (DATA, ["x", "y"])
    assert args[2].objective_value == 9.0 and type(args[4]) is list
    assert sorted(kwargs) == ["coeff_fn", "decidb_objective_fn"]
    assert [model.name for model in backend.solved] == ["knapsack"]


def test_coefficients_are_built_from_the_answer_columns(checks):
    engine.run(CASE, FakeCli([], RIGHT), FakeConn([]), LoggedSolver(SenseBackend()))
    (_, kwargs), row = checks[0], RIGHT[1]
    assert kwargs["coeff_fn"](row) == {"x": 4.0} and kwargs["decidb_objective_fn"] is None


def test_a_total_replaces_coefficients(checks):
    def total(rows, cols):
        return 9.0

    case = replace(CASE, coeff=None, total=total)
    engine.run(case, FakeCli([], RIGHT), FakeConn([]), LoggedSolver(SenseBackend()))
    assert checks[0][1] == {"coeff_fn": None, "decidb_objective_fn": total}


# --------------------------------------------------------------------------- broken on purpose


def test_the_right_answer_passes():
    assert ran(CASE, RIGHT)[-1] == ("solve", "knapsack")


def test_a_wrong_answer_fails():
    with pytest.raises(AssertionError, match="Objective mismatch: DeciDB=8.000000, Oracle=9.000000"):
        ran(CASE, WRONG)


def test_a_wrong_oracle_fails():
    with pytest.raises(AssertionError, match="Objective mismatch: DeciDB=9.000000, Oracle=10.000000"):
        ran(CASE, RIGHT, maximum=10.0)


def test_a_flipped_sense_fails():
    with pytest.raises(AssertionError, match="Objective mismatch: DeciDB=9.000000, Oracle=0.000000"):
        ran(replace(CASE, model=knapsack(ObjSense.MINIMIZE)), RIGHT)


# --------------------------------------------------------------------------- the twins of a case table

_TABLE = """\
import pytest

{imports}

CASES = []


@pytest.mark.parametrize("case", CASES)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
"""


def loaded(tmp_path: Path, imports: str, **names: object):
    """A test module from ``_TABLE`` with ``imports``, and ``names`` set on it after loading."""
    name = f"test_table_{uuid.uuid4().hex[:8]}"
    path = tmp_path / f"{name}.py"
    path.write_text(_TABLE.format(imports=imports), encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name)
    vars(module).update(names)
    return module


def test_a_case_table_has_strict_twins(tmp_path):
    module = loaded(tmp_path, "from testkit.cases.engine import run")
    namespace = twins(module)
    assert namespace["test_case"].__wrapped__ is module.test_case


def _engine_module_elsewhere():
    pass


_engine_module_elsewhere.__module__ = "testkit.cases.engine"


def test_a_function_named_run_elsewhere_reaches_nothing(tmp_path):
    for other in (subprocess.run, _engine_module_elsewhere):  # another module's run; the engine module's other name
        module = loaded(tmp_path, "", run=other)
        assert "test_case" not in twins(module), other
