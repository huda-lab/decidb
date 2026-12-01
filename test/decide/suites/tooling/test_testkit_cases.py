"""The raw case and its engine (``testkit/cases/case.py``, ``testkit/cases/engine.py``).

No test runs the binary or Gurobi: the CLI and the connection are stand-ins that log their calls, and the oracle is a
``RecordingSolver`` over a stand-in backend that answers per objective sense. The model is 3 rows with ``v=(5, 4, 3)``
and ``w=(2, 2, 3)``, ``SUM(x * w) <= 4``: maximizing ``SUM(x * v)`` gives 9 at ``x=(1, 1, 0)``, minimizing gives 0.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from testkit.cases import engine
from testkit.cases.case import RawCase
from testkit.judge.answer import JudgeFailure
from testkit.oracle.model import ObjSense, RecordedModel, SolverResult, SolverStatus, SolveSettings, VarType
from testkit.oracle.recorder import RecordingSolver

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


CASE = RawCase(
    "test_knapsack",
    sql="SELECT id, v, w, x FROM t DECIDE x(BOOL) SUCH THAT SUM(x * w) <= 4 MAXIMIZE SUM(x * v)",
    data_sql="SELECT id, v, w FROM t",
    label="knapsack",
    model=knapsack(ObjSense.MAXIMIZE),
)


def ran(case: RawCase, rows: list[tuple], *, maximum: float = 9.0) -> list:
    """Run ``case`` with the real ``judge_against_oracle`` over the stand-ins; return the log."""
    log: list = []
    engine.run(case, FakeCli(log, rows), FakeConn(log), LoggedSolver(SenseBackend(log, maximum=maximum)))
    return log


# --------------------------------------------------------------------------- the steps


def test_a_case_takes_the_steps_of_the_test_it_restates_in_order(monkeypatch):
    log: list = []

    def model(oracle, data):
        log.append(("model", data))
        knapsack(ObjSense.MAXIMIZE)(oracle, data)

    def check(*args, **kwargs):
        log.append(("check", args, kwargs))

    monkeypatch.setattr(engine, "judge_against_oracle", check)
    backend = SenseBackend(log)
    case = replace(CASE, model=model, decisions=("x", "y"))
    engine.run(case, FakeCli(log, RIGHT), FakeConn(log), LoggedSolver(backend))
    assert [entry[0] for entry in log] == ["execute", "fetch", "create_model", "model", "solve", "check"]
    assert log[0] == ("execute", CASE.sql) and log[1] == ("fetch", CASE.data_sql)
    assert log[2] == ("create_model", "knapsack") and log[4] == ("solve", "knapsack")
    assert log[3] == ("model", DATA)
    args, kwargs = log[5][1], log[5][2]
    assert args[:2] == (RIGHT, COLUMNS) and args[2].objective_value == 9.0
    assert args[3].decisions == {"x", "y"} and kwargs == {}
    assert [model.name for model in backend.solved] == ["knapsack"]


# --------------------------------------------------------------------------- broken on purpose


def test_the_right_answer_passes():
    assert ran(CASE, RIGHT)[-1] == ("solve", "knapsack")


def test_a_wrong_answer_fails():
    with pytest.raises(JudgeFailure, match="^constraint: DeciDB's answer breaks the oracle's 'capacity'"):
        ran(CASE, WRONG)


def test_a_wrong_oracle_fails():
    with pytest.raises(JudgeFailure, match=r"^optimum: DeciDB's answer reaches 9\.0, and the optimum is 10\.0"):
        ran(CASE, RIGHT, maximum=10.0)


def test_a_flipped_sense_fails():
    with pytest.raises(JudgeFailure, match=r"^optimum: DeciDB's answer reaches 9\.0, and the optimum is 0\.0"):
        ran(replace(CASE, model=knapsack(ObjSense.MINIMIZE)), RIGHT)
