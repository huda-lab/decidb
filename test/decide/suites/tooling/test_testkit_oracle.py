"""The oracle's recording, content key, cache and Gurobi replay (``testkit/oracle``), and the plugin that holds the
cache's session (``testkit/plugins/oracle_session.py``).

No test reads or writes the suite's own cache file: every cache lives in ``tmp_path``, the plugin's session is built on
a stand-in config, and its ``oracle_solver`` fixture is called on a stand-in request. The replay tests solve with
gurobipy, and skip where it does not import.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Iterable
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import execnet
import pytest

from testkit.oracle import cache as cache_module
from testkit.oracle import model as model_module
from testkit.oracle.cache import DEFINITIVE, CacheReport, Conflict, MergeOutcome, ResultCache, dumps, encode_entry
from testkit.oracle.cache import merge_reports
from testkit.oracle.model import (
    LinearConstraint,
    ObjSense,
    RecordedModel,
    SolverResult,
    SolverStatus,
    SolveSettings,
    Variable,
    VarType,
    canonical_bytes,
    content_key,
)
from testkit.oracle.recorder import OracleUnavailable, RecordingSolver, SolveRecord
from testkit.oracle.solvers import gurobi
from testkit.oracle.solvers.gurobi import REPLAY_DIGEST, REPLAY_NAME, GurobiBackend
from testkit.plugins import oracle_session
from testkit.plugins.oracle_session import prune_refusal, summary_lines
from testkit.plugins.workers import is_distributed
from testkit.oracle.tolerance import QUADRATIC, SOLVER

#: §5.3's pinned example: its canonical bytes with the backend ("fake", "00000000"), and their sha256.
PINNED_BYTES = (
    '["decidb-oracle",2,"fake","00000000",[["x","INTEGER",0.0,10.0],["y","BINARY",0.0,null]],'
    '[["L",[[0,1.0],[1,2.5]],"<=",7.0]],["L",[[0,1.0],[1,-0.0]],"MAXIMIZE"],[60.0]]'
)
PINNED_KEY = "3370bebcfaea6c78b5f4766ad75abef1b296b0ced2adb36b30fc76d8e9797662"

#: The words no reason and no summary line may hold: the suite's scripts take a line holding one for pytest's tally.
TALLY_WORDS = re.compile(r"passed|failed|error")

#: Why a test that solves with gurobipy skips where it does not import: a reason the skip audit declares.
NO_GUROBI = "Gurobi not available — the replay tests solve with gurobipy"


class FakeBackend:
    """A backend that keeps what it is asked to solve and answers with ``answer``."""

    def __init__(self, *, name: str = "fake", digest: str = "00000000", available: bool = True) -> None:
        self.name, self.digest = name, digest
        self._available = available
        self.solved: list[tuple[RecordedModel, SolveSettings]] = []
        self.answer = SolverResult(status=SolverStatus.OPTIMAL, objective_value=7.0, variable_values={"x": 7.0})

    def available(self) -> bool:
        return self._available

    def require(self) -> None:
        pass

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult:
        self.solved.append((model, settings))
        answer = self.answer
        return SolverResult(answer.status, answer.objective_value, dict(answer.variable_values))


def record_pinned(solver: RecordingSolver, *, model: str = "pinned", label: str = "") -> None:
    """Build §5.3's pinned model: x INTEGER [0, 10], y BINARY, x + 2.5 y <= 7, maximize x - 0.0 y."""
    solver.create_model(model)
    solver.add_variable("x", VarType.INTEGER, 0, 10)
    solver.add_variable("y", VarType.BINARY)
    solver.add_constraint({"x": 1, "y": 2.5}, "<=", 7, name=label)
    solver.set_objective({"x": 1.0, "y": -0.0}, ObjSense.MAXIMIZE)


def started(*names: str) -> tuple[RecordingSolver, FakeBackend]:
    """A solver over a fake backend, with a model started and a continuous variable for each name."""
    backend = FakeBackend()
    solver = RecordingSolver(backend)
    solver.create_model("m")
    for name in names:
        solver.add_variable(name, VarType.CONTINUOUS)
    return solver, backend


def recorded(solver: RecordingSolver, backend: FakeBackend) -> RecordedModel:
    """Solve what ``solver`` recorded, and return the model the backend received."""
    solver.solve()
    return backend.solved[-1][0]


def key_of(build) -> str:
    """The key of the model ``build`` records on a new solver over the fake backend."""
    records: list[SolveRecord] = []
    solver = RecordingSolver(FakeBackend(), on_solve=records.append)
    build(solver)
    solver.solve()
    return records[-1].key


def result(status: SolverStatus = SolverStatus.OPTIMAL, objective: float | None = 1.5, **values: float) -> SolverResult:
    return SolverResult(status=status, objective_value=objective, variable_values=dict(values))


def cache_report(
    stored: dict | None = None, accessed: Iterable[str] = (), hits: int = 0, misses: int = 0
) -> CacheReport:
    return CacheReport(stored=stored or {}, accessed=frozenset(accessed), hits=hits, misses=misses)


# --------------------------------------------------------------------------- the recording and its key


def test_the_pinned_model_records_to_the_pinned_bytes_and_key():
    backend = FakeBackend()
    records: list[SolveRecord] = []
    solver = RecordingSolver(backend, on_solve=records.append)
    record_pinned(solver)
    model = recorded(solver, backend)
    settings = backend.solved[-1][1]
    assert settings == SolveSettings(time_limit=60.0)
    assert canonical_bytes(model, settings, backend="fake", digest="00000000").decode() == PINNED_BYTES
    assert content_key(model, settings, backend="fake", digest="00000000") == PINNED_KEY
    assert records[-1].key == PINNED_KEY


def test_every_constraint_kind_and_a_quadratic_objective_are_written_in_call_order():
    solver, backend = started("x", "y")
    solver.add_indicator_constraint("x", 0, {"y": 1}, ">=", 2, "i")
    solver.add_quadratic_constraint({"x": 1}, {("y", "x"): 2}, "=", 3, "q")
    solver.add_constraint({"y": 4}, "<=", 5, "l")
    solver.set_quadratic_objective({"y": 1}, {("x", "x"): 0.5}, ObjSense.MINIMIZE, 6)
    model = recorded(solver, backend)
    document = json.loads(canonical_bytes(model, SolveSettings(time_limit=1.0), backend="b", digest="d"))
    assert document[5] == [
        ["I", 0, False, [[1, 1.0]], ">=", 2.0],
        ["Q", [[0, 1.0]], [[0, 1, 2.0]], "=", 3.0],
        ["L", [[1, 4.0]], "<=", 5.0],
    ]
    assert document[6] == ["Q", [[1, 1.0]], [[0, 0, 0.5]], "MINIMIZE", 6.0]
    assert document[7] == [1.0]


def test_a_model_without_an_objective_writes_null_for_it():
    solver, backend = started("x")
    model = recorded(solver, backend)
    assert model.objective is None
    assert json.loads(canonical_bytes(model, SolveSettings(time_limit=1.0), backend="b", digest="d"))[6] is None


def test_labels_are_outside_the_key():
    assert key_of(lambda solver: record_pinned(solver, model="another", label="capacity")) == PINNED_KEY


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda solver: solver.add_variable("z", VarType.BINARY), id="another-variable"),
        pytest.param(lambda solver: solver.add_constraint({"x": 1}, ">=", 0), id="another-constraint"),
    ],
)
def test_a_change_to_the_model_changes_the_key(change):
    def build(solver):
        record_pinned(solver)
        change(solver)

    assert key_of(build) != PINNED_KEY


def test_a_variable_name_is_inside_the_key():
    def build(solver):
        solver.create_model("pinned")
        solver.add_variable("x2", VarType.INTEGER, 0, 10)
        solver.add_variable("y", VarType.BINARY)
        solver.add_constraint({"x2": 1, "y": 2.5}, "<=", 7)
        solver.set_objective({"x2": 1.0, "y": -0.0}, ObjSense.MAXIMIZE)

    assert key_of(build) != PINNED_KEY


def test_a_name_outside_ascii_is_written_as_itself_in_utf_8():
    solver, backend = started()
    solver.add_variable("Zürich", VarType.BINARY)
    model = recorded(solver, backend)
    expected = '["decidb-oracle",2,"b","d",[["Zürich","BINARY",0.0,null]],[],null,[1.0]]'
    assert canonical_bytes(model, SolveSettings(time_limit=1.0), backend="b", digest="d") == expected.encode("utf-8")


def test_the_time_limit_is_inside_the_key_and_an_int_keys_as_its_float():
    records: list[SolveRecord] = []
    solver = RecordingSolver(FakeBackend(), on_solve=records.append)
    record_pinned(solver)
    solver.solve(time_limit=60)
    solver.solve(time_limit=30)
    assert [record.key == PINNED_KEY for record in records] == [True, False]


def indicator_model(solver: RecordingSolver, value: object) -> None:
    """x and y binary, and y <= 1 when x takes ``value``."""
    solver.create_model("m")
    solver.add_variable("x")
    solver.add_variable("y")
    solver.add_indicator_constraint("x", value, {"y": 1}, "<=", 1)


def test_an_indicator_value_of_1_keys_as_true():
    assert key_of(lambda solver: indicator_model(solver, 1)) == key_of(lambda solver: indicator_model(solver, True))


def test_the_schema_the_backend_and_its_digest_are_inside_the_key(monkeypatch):
    solver, backend = started()
    model = recorded(solver, backend)
    settings = SolveSettings(time_limit=60.0)
    keys = {
        content_key(model, settings, backend="fake", digest="00000000"),
        content_key(model, settings, backend="other", digest="00000000"),
        content_key(model, settings, backend="fake", digest="00000001"),
    }
    monkeypatch.setattr(model_module, "SCHEMA_VERSION", 3)
    keys.add(content_key(model, settings, backend="fake", digest="00000000"))
    assert len(keys) == 4


def test_the_recorder_keys_a_model_with_its_backends_name_and_digest():
    for backend in [FakeBackend(name="other"), FakeBackend(digest="00000001")]:
        records: list[SolveRecord] = []
        solver = RecordingSolver(backend, on_solve=records.append)
        record_pinned(solver)
        solver.solve()
        assert records[-1].key != PINNED_KEY


def test_a_repeated_name_points_at_its_newest_variable_from_the_call_on():
    solver, backend = started("x", "y")
    solver.add_constraint({"x": 1}, "<=", 1)
    solver.add_variable("x", VarType.INTEGER, 0, 5)
    solver.add_constraint({"x": 1, "y": 1}, "<=", 2)
    model = recorded(solver, backend)
    assert [constraint.terms for constraint in model.constraints] == [((0, 1.0),), ((2, 1.0), (1, 1.0))]


def test_symmetric_quadratic_pairs_merge_by_name_in_first_seen_order():
    solver, backend = started("x", "y")
    solver.set_quadratic_objective({}, {("y", "x"): 1, ("x", "x"): 3, ("x", "y"): 2}, ObjSense.MINIMIZE)
    assert recorded(solver, backend).objective.quadratic == ((0, 1, 3.0), (0, 0, 3.0))


def test_a_decimal_and_a_fraction_are_numbers_and_are_recorded_as_floats():
    solver, backend = started("x")
    solver.add_variable("b", VarType.BINARY, ub=Decimal("1.0"))
    solver.add_constraint({"x": Decimal("2.5"), "b": Fraction(1, 4)}, "<=", True)
    model = recorded(solver, backend)
    assert model.variables[1] == Variable(name="b", var_type=VarType.BINARY, lb=0.0, ub=1.0)
    assert model.constraints[0] == LinearConstraint(terms=((0, 2.5), (1, 0.25)), sense="<=", rhs=1.0)
    numbers = [model.variables[1].ub, model.constraints[0].rhs, *(value for _, value in model.constraints[0].terms)]
    assert {type(number) for number in numbers} == {float}


class IndexOnly:
    """A type that converts to a float through ``__index__`` alone, as an integer type of another library may."""

    def __index__(self) -> int:
        return 3


def test_a_type_that_converts_through_index_alone_is_a_number():
    solver, backend = started()
    solver.add_variable("n", VarType.INTEGER, ub=IndexOnly())
    assert recorded(solver, backend).variables[0] == Variable(name="n", var_type=VarType.INTEGER, lb=0.0, ub=3.0)


@pytest.mark.parametrize("value", ["1", None, [1.0]], ids=["str", "None", "list"])
def test_a_value_whose_type_converts_to_no_float_is_not_a_number(value):
    solver, _ = started()
    with pytest.raises(TypeError, match=r"^not a number: "):
        solver.add_variable("y", VarType.CONTINUOUS, lb=value)


def test_a_quadratic_coefficient_that_is_not_a_number_fails_at_the_call():
    """The merge adds each coefficient to 0.0, which a str or None fails already; a complex number passes it."""
    solver, _ = started("x")
    with pytest.raises(TypeError, match=r"^not a number: 1j$"):
        solver.set_quadratic_objective({}, {("x", "x"): 1j}, ObjSense.MINIMIZE)


def test_add_variable_checks_the_type_then_the_bounds():
    solver, _ = started()
    with pytest.raises(KeyError) as raised:
        solver.add_variable("x", "BINARY", lb="0")
    assert raised.value.args == ("BINARY",)
    with pytest.raises(TypeError):
        solver.add_variable("x", VarType.BINARY, lb="0")
    with pytest.raises(TypeError):
        solver.add_variable("x", VarType.BINARY, ub="1")


def test_add_constraint_checks_the_names_then_the_sense_then_the_numbers():
    solver, _ = started("x")
    with pytest.raises(KeyError) as raised:
        solver.add_constraint({"x": "1", "a": 1, "b": 1}, "<>", "r")
    assert raised.value.args == ("a",)
    with pytest.raises(ValueError, match=r"^unsupported sense: '<>'$"):
        solver.add_constraint({"x": "1"}, "<>", "r")
    with pytest.raises(TypeError):
        solver.add_constraint({"x": "1"}, "<=", 1)
    with pytest.raises(TypeError):
        solver.add_constraint({"x": 1}, "<=", "r")


def test_an_objective_call_checks_for_an_objective_then_the_names_then_the_numbers():
    solver, _ = started("x")
    with pytest.raises(KeyError):
        solver.set_objective({"x": "1", "a": 1}, ObjSense.MAXIMIZE)
    with pytest.raises(TypeError):
        solver.set_objective({"x": "1"}, ObjSense.MAXIMIZE)
    solver.set_objective({"x": 1}, ObjSense.MAXIMIZE)
    message = r"^the model has an objective; call create_model\(\) to build another$"
    with pytest.raises(RuntimeError, match=message):
        solver.set_objective({"a": 1}, ObjSense.MAXIMIZE)
    with pytest.raises(RuntimeError, match=message):
        solver.set_quadratic_objective({"a": 1}, {}, ObjSense.MAXIMIZE)


def test_set_quadratic_objective_checks_linear_names_then_merged_names_a_then_b_then_the_numbers():
    solver, _ = started("x")
    with pytest.raises(KeyError) as raised:
        solver.set_quadratic_objective({"x": "1", "a": 1}, {("zz", "yy"): 1}, ObjSense.MINIMIZE, constant="c")
    assert raised.value.args == ("a",)
    with pytest.raises(KeyError) as raised:
        solver.set_quadratic_objective({"x": "1"}, {("zz", "yy"): 1}, ObjSense.MINIMIZE, constant="c")
    assert raised.value.args == ("yy",)
    with pytest.raises(TypeError):
        solver.set_quadratic_objective({"x": 1}, {("x", "x"): 1}, ObjSense.MINIMIZE, constant="c")


def test_add_quadratic_constraint_checks_linear_names_then_merged_names_then_the_sense_then_the_numbers():
    solver, _ = started("x")
    with pytest.raises(KeyError) as raised:
        solver.add_quadratic_constraint({"x": "1", "a": 1}, {("x", "b"): 1}, "<>", "r")
    assert raised.value.args == ("a",)
    with pytest.raises(KeyError) as raised:
        solver.add_quadratic_constraint({"x": "1"}, {("x", "b"): 1}, "<>", "r")
    assert raised.value.args == ("b",)
    with pytest.raises(ValueError, match=r"^unsupported sense: '<>'$"):
        solver.add_quadratic_constraint({"x": "1"}, {("x", "x"): 1}, "<>", "r")
    with pytest.raises(TypeError):
        solver.add_quadratic_constraint({"x": 1}, {("x", "x"): 1}, "<=", "r")


def test_add_indicator_constraint_checks_the_terms_then_the_sense_then_the_indicator_then_the_numbers():
    solver, _ = started("x")
    with pytest.raises(KeyError) as raised:
        solver.add_indicator_constraint("z", 1, {"x": "1", "a": 1}, "<>", "r")
    assert raised.value.args == ("a",)
    with pytest.raises(ValueError, match=r"^unsupported sense: '<>'$"):
        solver.add_indicator_constraint("z", 1, {"x": "1"}, "<>", "r")
    with pytest.raises(KeyError) as raised:
        solver.add_indicator_constraint("z", 1, {"x": "1"}, "<=", "r")
    assert raised.value.args == ("z",)
    with pytest.raises(TypeError):
        solver.add_indicator_constraint("x", 1, {"x": 1}, "<=", "r")


BUILD_CALLS = [
    pytest.param(lambda solver: solver.add_variable("v"), id="add_variable"),
    pytest.param(lambda solver: solver.add_constraint({}, "<=", 1), id="add_constraint"),
    pytest.param(lambda solver: solver.set_objective({}, ObjSense.MAXIMIZE), id="set_objective"),
    pytest.param(
        lambda solver: solver.set_quadratic_objective({}, {}, ObjSense.MAXIMIZE), id="set_quadratic_objective"
    ),
    pytest.param(lambda solver: solver.add_quadratic_constraint({}, {}, "<=", 1), id="add_quadratic_constraint"),
    pytest.param(lambda solver: solver.add_indicator_constraint("x", 1, {}, "<=", 1), id="add_indicator_constraint"),
]


@pytest.mark.parametrize("call", [*BUILD_CALLS, pytest.param(lambda solver: solver.solve(), id="solve")])
def test_a_call_before_create_model_says_to_call_it_first(call):
    with pytest.raises(RuntimeError, match=r"^call create_model\(\) first$"):
        call(RecordingSolver(FakeBackend()))


@pytest.mark.parametrize("call", BUILD_CALLS)
def test_a_build_call_after_solve_says_to_start_another_model(call):
    solver, _ = started("x")
    solver.solve()
    with pytest.raises(RuntimeError, match=r"^the model was solved; call create_model\(\) to build another$"):
        call(solver)


def test_solving_again_solves_the_same_model_and_create_model_starts_another():
    backend = FakeBackend()
    records: list[SolveRecord] = []
    solver = RecordingSolver(backend, on_solve=records.append)
    record_pinned(solver)
    solver.solve()
    solver.solve()
    record_pinned(solver)
    solver.add_variable("z")
    solver.solve()
    assert [(record.key == PINNED_KEY, record.model_index) for record in records] == [(True, 1), (True, 1), (False, 2)]
    assert backend.solved[0][0] == backend.solved[1][0]


# --------------------------------------------------------------------------- solving through the cache


def test_a_miss_solves_with_the_backend_and_stores_the_result_and_a_hit_does_not_solve():
    backend = FakeBackend()
    cache = ResultCache()
    records: list[SolveRecord] = []
    solver = RecordingSolver(backend, cache=cache, on_solve=records.append)
    record_pinned(solver)
    first = solver.solve()
    record_pinned(solver)
    second = solver.solve()
    assert len(backend.solved) == 1
    assert [(record.hit, record.model_index) for record in records] == [(False, 1), (True, 2)]
    assert second == first
    assert (cache.report().hits, cache.report().misses) == (1, 1)


def test_a_hit_returns_a_new_result_each_time():
    solver = RecordingSolver(FakeBackend(), cache=ResultCache({PINNED_KEY: encode_entry(result(x=1.0))}))
    record_pinned(solver)
    solver.solve().variable_values["x"] = 99.0
    assert solver.solve().variable_values == {"x": 1.0}


def test_a_miss_that_no_backend_can_solve_calls_unavailable_with_the_declared_reason():
    solver = RecordingSolver(FakeBackend(available=False), cache=ResultCache())
    record_pinned(solver, model="knapsack")
    with pytest.raises(OracleUnavailable) as raised:
        solver.solve()
    expected = f"No ILP solver available and no oracle cache entry for model 'knapsack' ({PINNED_KEY[:16]})"
    assert str(raised.value) == expected


def test_without_a_cache_each_solve_runs_the_backend():
    backend = FakeBackend()
    solver = RecordingSolver(backend)
    record_pinned(solver)
    solver.solve()
    solver.solve()
    assert len(backend.solved) == 2


# --------------------------------------------------------------------------- the replay's identity


def test_the_replay_digest_is_the_sha256_of_its_module_text():
    text = Path(gurobi.__file__).read_text(encoding="utf-8")
    assert REPLAY_DIGEST == hashlib.sha256(text.encode()).hexdigest()
    assert GurobiBackend.digest == REPLAY_DIGEST
    assert GurobiBackend.name == REPLAY_NAME == "gurobi"


@pytest.fixture
def fresh_availability():
    """Forget whether gurobipy imports, before and after the test."""
    gurobi._gurobipy_available.cache_clear()
    yield
    gurobi._gurobipy_available.cache_clear()


def test_a_backend_is_unavailable_where_gurobipy_does_not_import(monkeypatch, fresh_availability):
    monkeypatch.setitem(sys.modules, "gurobipy", None)
    assert GurobiBackend().available() is False


def test_a_backend_is_available_where_gurobipy_imports(fresh_availability):
    try:
        import gurobipy  # noqa: F401
    except ImportError:
        pytest.skip(NO_GUROBI)
    assert GurobiBackend().available() is True


# --------------------------------------------------------------------------- the cache file


def test_the_file_holds_one_entry_per_line_with_the_keys_sorted():
    entries = {
        "b" * 64: encode_entry(result(SolverStatus.INFEASIBLE, None)),
        "a" * 64: encode_entry(result(y=0.0, x=1)),
    }
    assert dumps(entries) == (
        '{"schema":2,"entries":{\n'
        f'"{"a" * 64}":{{"objective":1.5,"status":"OPTIMAL","values":[["y",0.0],["x",1]]}},\n'
        f'"{"b" * 64}":{{"objective":null,"status":"INFEASIBLE","values":[]}}\n'
        "}}\n"
    )
    assert dumps({}) == '{"schema":2,"entries":{\n}}\n'


def test_an_entry_reads_back_as_its_result_in_definition_order(tmp_path):
    path = tmp_path / "oracle_cache.v2.json"
    stored = result(objective=-0.0, z=float("inf"), a=-0.0)
    path.write_text(dumps({"k": encode_entry(stored)}), encoding="utf-8")
    loaded = ResultCache.load(path).get("k")
    assert loaded == stored
    assert list(loaded.variable_values) == ["z", "a"]
    assert (str(loaded.objective_value), str(loaded.variable_values["a"])) == ("-0.0", "-0.0")


def test_only_a_definitive_result_is_stored():
    cache = ResultCache()
    for status in SolverStatus:
        cache.put(status.name, result(status))
    assert sorted(cache.report().stored) == sorted(status.name for status in DEFINITIVE)
    assert DEFINITIVE == {
        SolverStatus.OPTIMAL,
        SolverStatus.INFEASIBLE,
        SolverStatus.UNBOUNDED,
        SolverStatus.INF_OR_UNBD,
    }


def test_a_report_of_every_definitive_status_crosses_execnet_and_reads_back():
    cache = ResultCache({"seen": encode_entry(result())})
    cache.get("seen")
    cache.get("unseen")
    for status in DEFINITIVE:
        cache.put(status.name, result(status, float("nan") if status == SolverStatus.OPTIMAL else None, x=-0.0))
    sent = cache.report()
    back = CacheReport.from_wire(execnet.loads(execnet.dumps(sent.to_wire())))
    assert (back.accessed, back.hits, back.misses) == (sent.accessed, 1, 1) == ({"seen", "unseen"}, 1, 1)
    assert sorted(back.stored) == sorted(sent.stored) == sorted(status.name for status in DEFINITIVE)
    for key, entry in sent.stored.items():
        assert json.dumps(back.stored[key], sort_keys=True) == json.dumps(entry, sort_keys=True)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (None, "no file"),
        (b"{not json", "unreadable"),
        (b"\xff", "unreadable"),
        (b'{"schema":1,"entries":{"k":{}}}', "another schema"),
        (b"[2]", "another schema"),
        (b'{"schema":2,"entries":null}', "unreadable"),
    ],
    ids=["missing", "unreadable", "not-utf-8", "schema-1", "not-an-object", "entries-not-an-object"],
)
def test_a_file_that_holds_no_cache_reads_as_empty_and_the_summary_says_why(tmp_path, content, reason):
    """The merge replaces the file; one that is not UTF-8 also fails the comparison made before the write."""
    path = tmp_path / "oracle_cache.v2.json"
    if content is not None:
        path.write_bytes(content)
    assert ResultCache.load(path).keys() == frozenset()
    outcome = merge_reports(path, {}, snapshot=frozenset(), prune=False)
    assert outcome.empty_because == reason
    [line] = summary_lines(outcome, [], shown="c.json", refusal="not requested")
    assert f"(c.json, started empty: {reason});" in line


def test_a_cache_path_that_is_a_directory_loads_as_an_empty_cache(tmp_path):
    path = tmp_path / "oracle_cache.v2.json"
    path.mkdir()  # reading it raises IsADirectoryError, an OSError
    assert ResultCache.load(path).keys() == frozenset()


def test_a_schema_2_file_without_entries_is_an_empty_cache(tmp_path):
    path = tmp_path / "oracle_cache.v2.json"
    path.write_text('{"schema":2}', encoding="utf-8")
    assert ResultCache.load(path).keys() == frozenset()
    assert merge_reports(path, {}, snapshot=frozenset(), prune=False).empty_because is None


def test_the_merge_keeps_the_files_entry_then_the_first_workers_and_counts_each_conflict(tmp_path):
    path = tmp_path / "oracle_cache.v2.json"
    one, two, three = (encode_entry(result(objective=value)) for value in (1.0, 2.0, 3.0))
    path.write_text(dumps({"f" * 64: one}), encoding="utf-8")
    reports = {
        "gw1": cache_report({"f" * 64: three, "k" * 64: three}),
        "gw0": cache_report({"f" * 64: one, "k" * 64: two}),
    }
    outcome = merge_reports(path, reports, snapshot=frozenset(), prune=False)
    on_file = ResultCache.load(path)
    assert (on_file.get("f" * 64).objective_value, on_file.get("k" * 64).objective_value) == (1.0, 2.0)
    assert outcome.stored == 1
    assert outcome.conflicts == (
        Conflict(key="f" * 64, kept=one, other=three, worker="gw1"),
        Conflict(key="k" * 64, kept=two, other=three, worker="gw1"),
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(result(SolverStatus.INFEASIBLE, None), result(SolverStatus.INF_OR_UNBD, None), id="status"),
        pytest.param(result(objective=1.0), result(objective=2.0), id="objective"),
        pytest.param(result(x=1.0, y=0.0), result(y=0.0, x=1.0), id="values-in-another-order"),
    ],
)
def test_entries_that_differ_in_status_objective_or_value_order_conflict(tmp_path, first, second):
    reports = {"gw0": cache_report({"k": encode_entry(first)}), "gw1": cache_report({"k": encode_entry(second)})}
    assert len(merge_reports(tmp_path / "c.json", reports, snapshot=frozenset(), prune=False).conflicts) == 1


def test_the_conflicts_line_names_up_to_five_keys_by_their_first_sixteen_digits():
    conflicts = tuple(Conflict(key=f"{n}" * 64, kept={}, other={}, worker="gw0") for n in range(7))
    lines = summary_lines(
        MergeOutcome(stored=0, pruned=0, conflicts=conflicts, empty_because=None), [], shown="c", refusal=None
    )
    assert lines[1] == "DECIDE oracle cache conflicts: " + ", ".join(f"{n}" * 16 for n in range(5))
    assert " 7 conflicts " in lines[0]


def test_pruning_drops_only_the_snapshot_keys_no_report_looked_up(tmp_path):
    path = tmp_path / "oracle_cache.v2.json"
    entry = encode_entry(result())
    path.write_text(dumps({"used": entry, "unused": entry, "written-meanwhile": entry}), encoding="utf-8")
    reports = {"gw0": cache_report(accessed={"used"}), "gw1": cache_report({"new": entry}, accessed={"new"})}
    outcome = merge_reports(path, reports, snapshot=frozenset({"used", "unused"}), prune=True)
    assert ResultCache.load(path).keys() == {"used", "written-meanwhile", "new"}
    assert (outcome.stored, outcome.pruned) == (1, 1)


def test_without_prune_the_merge_keeps_every_entry(tmp_path):
    path = tmp_path / "oracle_cache.v2.json"
    path.write_text(dumps({"unused": encode_entry(result())}), encoding="utf-8")
    outcome = merge_reports(path, {"main": cache_report()}, snapshot=frozenset({"unused"}), prune=False)
    assert ResultCache.load(path).keys() == {"unused"}
    assert outcome.pruned == 0


def test_a_merge_that_changes_nothing_leaves_the_file_unwritten(tmp_path, monkeypatch):
    path = tmp_path / "oracle_cache.v2.json"
    path.write_text(dumps({"k": encode_entry(result())}), encoding="utf-8")
    monkeypatch.setattr(cache_module.tempfile, "mkstemp", None)  # a write would call it
    outcome = merge_reports(path, {"main": cache_report(accessed={"k"})}, snapshot=frozenset({"k"}), prune=True)
    assert outcome == MergeOutcome(stored=0, pruned=0, conflicts=(), empty_because=None)


def test_the_merge_writes_a_temporary_file_beside_the_cache_and_renames_it(tmp_path, monkeypatch):
    path = tmp_path / "results" / "oracle_cache.v2.json"
    made = []
    mkstemp = cache_module.tempfile.mkstemp

    def recording_mkstemp(**kwargs):
        made.append(kwargs)
        return mkstemp(**kwargs)

    monkeypatch.setattr(cache_module.tempfile, "mkstemp", recording_mkstemp)
    merge_reports(path, {"main": cache_report({"k": encode_entry(result())})}, snapshot=frozenset(), prune=False)
    assert made == [{"dir": path.parent, "prefix": "oracle_cache.v2.", "suffix": ".json"}]
    assert [found.name for found in path.parent.iterdir()] == ["oracle_cache.v2.json"]
    assert ResultCache.load(path).keys() == {"k"}


@pytest.fixture
def umask_002():
    """The process's umask is 0o002 during the test, and is set back after it."""
    before = os.umask(0o002)
    yield
    os.umask(before)


@pytest.mark.parametrize(("before", "after"), [(None, 0o664), (0o640, 0o640)], ids=["new", "rewritten"])
def test_the_written_cache_has_the_mode_a_write_in_place_would_leave(tmp_path, umask_002, before, after):
    """``mkstemp`` makes the temporary file readable by its owner only, and the rename gives the cache its mode."""
    path = tmp_path / "oracle_cache.v2.json"
    if before is not None:
        path.write_text(dumps({}), encoding="utf-8")
        path.chmod(before)
    merge_reports(path, {"main": cache_report({"k": encode_entry(result())})}, snapshot=frozenset(), prune=False)
    assert stat.S_IMODE(path.stat().st_mode) == after


def test_a_failed_write_removes_its_temporary_file_and_leaves_the_cache_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "oracle_cache.v2.json"
    before = dumps({"old": encode_entry(result())})
    path.write_text(before, encoding="utf-8")

    def failing_replace(source, target):
        raise OSError("disk full")

    monkeypatch.setattr(cache_module.os, "replace", failing_replace)
    new = {"main": cache_report({"new": encode_entry(result())})}
    with pytest.raises(OSError, match="disk full"):
        merge_reports(path, new, snapshot=frozenset(), prune=False)
    assert [found.name for found in tmp_path.iterdir()] == ["oracle_cache.v2.json"]
    assert path.read_text(encoding="utf-8") == before


# --------------------------------------------------------------------------- when to prune

WHOLE = dict(
    requested=True,
    exitstatus=0,
    complete=True,
    args=["suites/"],
    invocation_dir=Path("/repo/test/decide"),
    rootpath=Path("/repo/test/decide"),
    ignored=[],
    last_failed=False,
    deselected=0,
    teardowns=10,
    collected=10,
)

#: Each reason, with the condition that gives it and, to show the order, one the reasons after it check.
REFUSALS = [
    pytest.param({"requested": False, "exitstatus": 1}, "not requested", id="not-requested"),
    pytest.param({"exitstatus": 1, "complete": False}, "exit status 1", id="exit-status"),
    pytest.param({"complete": False, "args": ["suites/test_a.py"]}, "a worker sent no report", id="worker"),
    pytest.param({"args": ["suites/test_a.py"], "last_failed": True}, "not the whole suite", id="a-file"),
    pytest.param({"args": ["suites/", "suites/test_a.py::t"]}, "not the whole suite", id="a-node-id-too"),
    pytest.param({"args": ["."]}, "not the whole suite", id="another-directory"),
    pytest.param({"ignored": ["suites/test_a.py"], "last_failed": True}, "not the whole suite", id="ignored"),
    pytest.param({"last_failed": True, "deselected": 3}, "--lf given", id="lf"),
    pytest.param({"deselected": 3, "teardowns": 9}, "3 tests deselected", id="deselected"),
    pytest.param({"teardowns": 9}, "not every test ran", id="stopped"),
]


@pytest.mark.parametrize(("changes", "reason"), REFUSALS)
def test_prune_refusal_gives_the_first_reason_not_to_prune(changes, reason):
    assert prune_refusal(**{**WHOLE, **changes}) == reason


@pytest.mark.parametrize("args", [["suites/"], ["suites"], ["/repo/test/decide/suites"], ["./suites/"]])
def test_a_complete_run_of_the_whole_suite_that_exits_0_may_prune(args):
    assert prune_refusal(**{**WHOLE, "args": args}) is None


def test_no_reason_and_no_summary_line_holds_a_word_of_pytests_tally():
    reasons = [prune_refusal(**{**WHOLE, **param.values[0]}) for param in REFUSALS]
    conflict = Conflict(key="0" * 64, kept={}, other={}, worker="gw0")
    lines = [
        line
        for refusal in [None, *reasons]
        for empty_because in [None, "no file", "unreadable", "another schema"]
        for line in summary_lines(
            MergeOutcome(stored=1, pruned=2, conflicts=(conflict,), empty_because=empty_because),
            [cache_report(hits=3, misses=4)],
            shown="results/oracle_cache.v2.json",
            refusal=refusal,
        )
    ]
    assert len(lines) == 2 * 4 * (len(REFUSALS) + 1)
    assert [text for text in [*reasons, *lines] if TALLY_WORDS.search(text)] == []


def test_the_counters_line_sums_the_reports():
    outcome = MergeOutcome(stored=2, pruned=1, conflicts=(), empty_because=None)
    reports = [cache_report(hits=3, misses=1), cache_report(hits=4)]
    assert summary_lines(outcome, reports, shown="results/c.json", refusal=None) == [
        "DECIDE oracle cache: 8 lookups, 7 hits, 1 misses, 2 stored, 1 pruned, 0 conflicts (results/c.json); "
        "pruning done"
    ]


# --------------------------------------------------------------------------- the plugin's session


#: An option of ``config_for`` set to this is one no plugin added.
ABSENT = object()


def config_for(
    tmp_path: Path,
    *,
    worker: str | None = None,
    distributed: bool = False,
    args: Iterable[str] = ("suites/",),
    invoked_in: str = "",
    **options,
) -> SimpleNamespace:
    """A stand-in for pytest's config, with the attributes and options the session reads.

    The run's root is ``tmp_path``; it was invoked in ``tmp_path / invoked_in`` with ``args``. Its ``getoption`` answers
    as pytest's: the default for an option no plugin added, and ``ValueError`` without one.
    """
    values = {
        "oracle_cache": "results/oracle_cache.v2.json",
        "oracle_provenance": None,
        "oracle_prune": True,
        "ignore": None,
        "ignore_glob": None,
        "lf": False,
        **options,
    }

    def getoption(name: str, default: object = ABSENT) -> object:
        if values.get(name, ABSENT) is not ABSENT:
            return values[name]
        if default is ABSENT:
            raise ValueError(f"no option named {name!r}")
        return default

    plugins = SimpleNamespace(has_plugin=lambda name: distributed and name == "dsession", register=None)
    config = SimpleNamespace(
        stash=pytest.Stash(),
        invocation_params=SimpleNamespace(dir=tmp_path / invoked_in),
        rootpath=tmp_path,
        args=list(args),
        getoption=getoption,
        pluginmanager=plugins,
    )
    if worker is not None:
        config.workerinput = {"workerid": worker}
        config.workeroutput = {}
    return config


def ended(config, *, tests: int, exitstatus: int = 0) -> SimpleNamespace:
    """A stand-in for pytest's session at its end, after ``tests`` tests were collected."""
    return SimpleNamespace(config=config, exitstatus=exitstatus, testscollected=tests)


def ran(session: oracle_session._OracleSession, tests: int) -> None:
    """Tell the session that ``tests`` tests ran: a setup, a call and a teardown report each."""
    for when in ["setup", "call", "teardown"] * tests:
        session.pytest_runtest_logreport(SimpleNamespace(when=when))


def summary(session: oracle_session._OracleSession) -> list[str]:
    written: list[str] = []
    session.pytest_terminal_summary(SimpleNamespace(write_line=written.append))
    return written


def test_configure_keeps_the_session_in_the_stash_and_registers_it_as_a_plugin(tmp_path):
    registered = []
    config = config_for(tmp_path)
    config.pluginmanager.register = lambda plugin, name: registered.append((plugin, name))
    oracle_session.pytest_configure(config)
    session = config.stash[oracle_session._ORACLE_KEY]
    assert registered == [(session, "decidb-oracle-session")]
    assert (session.path, session.process) == (tmp_path / "results" / "oracle_cache.v2.json", "main")


def test_the_default_cache_is_the_suites_results_file(tmp_path):
    assert oracle_session._OracleSession(config_for(tmp_path, oracle_cache=None)).path == cache_module.CACHE_PATH
    suite = Path(oracle_session.__file__).resolve().parents[2]
    assert cache_module.CACHE_PATH == suite / "results" / "oracle_cache.v2.json"


def test_a_serial_run_merges_its_own_report_and_prunes_only_what_it_did_not_look_up(tmp_path):
    path = tmp_path / "results" / "oracle_cache.v2.json"
    path.parent.mkdir()
    path.write_text(dumps({"used": encode_entry(result()), "unused": encode_entry(result())}), encoding="utf-8")
    config = config_for(tmp_path)
    session = oracle_session._OracleSession(config)
    session.pytest_sessionstart(ended(config, tests=0))
    cache = session.cache()
    assert cache is session.cache()
    cache.get("used")
    cache.get("new")
    cache.put("new", result(SolverStatus.INFEASIBLE, None))
    ran(session, 2)
    session.pytest_sessionfinish(ended(config, tests=2))
    assert ResultCache.load(path).keys() == {"used", "new"}
    assert summary(session) == [
        "DECIDE oracle cache: 2 lookups, 1 hits, 1 misses, 1 stored, 1 pruned, 0 conflicts "
        "(results/oracle_cache.v2.json); pruning done"
    ]


def test_a_cache_outside_the_root_is_shown_by_its_full_path(tmp_path):
    outside = tmp_path / "elsewhere" / "c.json"
    config = config_for(tmp_path / "root", oracle_cache=str(outside), oracle_prune=False)
    session = oracle_session._OracleSession(config)
    session.pytest_sessionfinish(ended(config, tests=0))
    [line] = summary(session)
    assert line.endswith(f"({outside}, started empty: no file); pruning off: not requested")


def test_a_worker_takes_no_snapshot_and_hands_back_its_report_and_deselections_through_workeroutput(tmp_path):
    config = config_for(tmp_path, worker="gw3")
    session = oracle_session._OracleSession(config)
    session.path.parent.mkdir()
    on_file = dumps({"other": encode_entry(result())})
    session.path.write_text(on_file, encoding="utf-8")
    session.pytest_sessionstart(ended(config, tests=0))
    assert session.snapshot == frozenset()  # only the controller prunes, so only it reads the keys at the start
    session.pytest_deselected([object()] * 4)
    session.cache().get("k")
    session.pytest_sessionfinish(ended(config, tests=0))
    payload = execnet.loads(execnet.dumps(config.workeroutput["decidb_oracle"]))
    assert payload["deselected"] == 4
    assert CacheReport.from_wire(payload["cache"]) == cache_report(accessed={"k"}, misses=1)
    assert session.path.read_text(encoding="utf-8") == on_file
    assert summary(session) == []


def test_a_worker_that_used_no_oracle_hands_back_an_empty_report(tmp_path):
    config = config_for(tmp_path, worker="gw0")
    oracle_session._OracleSession(config).pytest_sessionfinish(ended(config, tests=0))
    assert config.workeroutput["decidb_oracle"] == {"cache": cache_report().to_wire(), "deselected": 0}


def test_a_worker_logs_its_solves_to_a_file_named_after_it(tmp_path):
    config = config_for(tmp_path, worker="gw2", oracle_provenance="provenance")
    log = oracle_session._OracleSession(config).observer("tests/t.py::t")
    log(SolveRecord(key="k", model_index=1, hit=False, result=result()))
    assert [found.name for found in (tmp_path / "provenance").iterdir()] == ["gw2.jsonl"]


def node(worker: str, payload: dict | None) -> SimpleNamespace:
    """A stand-in for xdist's node of a worker, with the payload it sent when it has one."""
    found = SimpleNamespace(workerinput={"workerid": worker})
    if payload is not None:
        found.workeroutput = {"decidb_oracle": payload}
    return found


def distributed_session(tmp_path: Path) -> tuple[SimpleNamespace, oracle_session._OracleSession]:
    config = config_for(tmp_path, distributed=True)
    session = oracle_session._OracleSession(config)
    session.pytest_sessionstart(ended(config, tests=0))
    return config, session


def test_the_controller_merges_each_workers_report_and_takes_the_runs_deselections(tmp_path):
    config, session = distributed_session(tmp_path)
    for worker in ["gw0", "gw1"]:
        session.pytest_testnodeready(node(worker, None))
        sent = cache_report({worker: encode_entry(result())}, accessed={worker}, misses=1).to_wire()
        session.pytest_testnodedown(node(worker, {"cache": sent, "deselected": 2}), None)
    ran(session, 3)
    session.pytest_sessionfinish(ended(config, tests=3))
    assert ResultCache.load(session.path).keys() == {"gw0", "gw1"}
    assert session.refusal == "2 tests deselected"
    assert summary(session)[0].startswith("DECIDE oracle cache: 2 lookups, 0 hits, 2 misses, 2 stored,")


@pytest.mark.parametrize(
    "down",
    [
        pytest.param(lambda session, payload: session.pytest_testnodedown(node("gw1", payload), "crashed"), id="error"),
        pytest.param(lambda session, payload: session.pytest_testnodedown(node("gw1", None), None), id="no-payload"),
        pytest.param(lambda session, payload: None, id="fewer-payloads-than-nodes"),
    ],
)
def test_a_worker_without_a_clean_report_leaves_the_run_incomplete(tmp_path, down):
    config, session = distributed_session(tmp_path)
    payload = {"cache": cache_report().to_wire(), "deselected": 0}
    session.pytest_testnodeready(node("gw0", None))
    session.pytest_testnodeready(node("gw1", None))
    session.pytest_testnodedown(node("gw0", payload), None)
    down(session, payload)
    ran(session, 1)
    session.pytest_sessionfinish(ended(config, tests=1))
    assert session.refusal == "a worker sent no report"


def test_a_worker_that_went_down_before_it_was_ready_leaves_the_run_incomplete(tmp_path):
    """xdist counts a worker when it is ready, so one that crashed while starting shows by its error alone."""
    config, session = distributed_session(tmp_path)
    session.pytest_testnodedown(node("gw0", None), "crashed")
    session.pytest_testnodeready(node("gw1", None))
    session.pytest_testnodedown(node("gw1", {"cache": cache_report().to_wire(), "deselected": 0}), None)
    ran(session, 1)
    session.pytest_sessionfinish(ended(config, tests=1))
    assert session.refusal == "a worker sent no report"


def test_a_complete_distributed_run_may_prune(tmp_path):
    config, session = distributed_session(tmp_path)
    session.pytest_testnodeready(node("gw0", None))
    session.pytest_testnodedown(node("gw0", {"cache": cache_report().to_wire(), "deselected": 0}), None)
    ran(session, 1)
    session.pytest_sessionfinish(ended(config, tests=1))
    assert session.refusal is None


#: What the session reads of its run, each with the reason it then gives: ``config_for``'s keywords, the exit status.
RUN_READS = [
    pytest.param({}, 1, "exit status 1", id="exit-status"),
    pytest.param({"args": ["suites/test_a.py"]}, 0, "not the whole suite", id="args"),
    pytest.param({"args": ["."], "invoked_in": "suites"}, 0, None, id="invocation-dir"),
    pytest.param({"ignore": ["suites/test_a.py"]}, 0, "not the whole suite", id="ignore"),
    pytest.param({"ignore_glob": ["suites/x*"]}, 0, "not the whole suite", id="ignore-glob"),
    pytest.param({"lf": True}, 0, "--lf given", id="lf"),
    # -p no:cacheprovider: the plugin that adds --lf is not loaded, so the run has no such option
    pytest.param({"lf": ABSENT}, 0, None, id="cache-provider-blocked"),
]


@pytest.mark.parametrize(("run", "exitstatus", "reason"), RUN_READS)
def test_the_session_reads_the_exit_status_and_the_options_of_its_run(tmp_path, run, exitstatus, reason):
    config = config_for(tmp_path, **run)
    session = oracle_session._OracleSession(config)
    ran(session, 1)
    session.pytest_sessionfinish(ended(config, tests=1, exitstatus=exitstatus))
    assert session.refusal == reason


def test_provenance_records_each_solve_and_each_conflict(tmp_path):
    config = config_for(tmp_path, oracle_provenance="provenance", oracle_prune=False)
    session = oracle_session._OracleSession(config)
    backend = FakeBackend()
    solver = RecordingSolver(backend, cache=session.cache(), on_solve=session.observer("tests/t.py::t"))
    record_pinned(solver)
    solver.solve()
    ours = encode_entry(backend.answer)
    theirs = encode_entry(result(objective=8.0))
    session.path.parent.mkdir()
    session.path.write_text(dumps({PINNED_KEY: theirs}), encoding="utf-8")  # another session finished first
    session.pytest_sessionfinish(ended(config, tests=0))
    lines = (tmp_path / "provenance" / "main.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == [
        {"test": "tests/t.py::t", "model": 1, "key": PINNED_KEY, "hit": False, "result": ours}
    ]
    lines = (tmp_path / "provenance" / "conflicts.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == [
        {"key": PINNED_KEY, "kept": theirs, "other": ours, "worker": "main"}
    ]
    assert summary(session)[1] == f"DECIDE oracle cache conflicts: {PINNED_KEY[:16]}"


def test_without_provenance_there_is_no_observer_and_a_conflict_is_only_counted(tmp_path):
    config = config_for(tmp_path, oracle_prune=False)
    session = oracle_session._OracleSession(config)
    assert session.observer("t") is None
    session.cache().put("k", result(objective=2.0))
    session.path.parent.mkdir()
    session.path.write_text(dumps({"k": encode_entry(result(objective=1.0))}), encoding="utf-8")  # another session
    session.pytest_sessionfinish(ended(config, tests=0))
    assert summary(session)[1] == "DECIDE oracle cache conflicts: k"
    assert [found.name for found in tmp_path.iterdir()] == ["results"]


def fixture_solver(config: SimpleNamespace, test: str) -> RecordingSolver:
    """The solver the ``oracle_solver`` fixture gives the test ``test`` of the run that ``config`` stands for."""
    request = SimpleNamespace(config=config, node=SimpleNamespace(nodeid=test))
    return oracle_session.oracle_solver.__wrapped__(request)


def test_the_oracle_solver_fixture_shares_the_sessions_cache_and_logs_each_solve_under_its_test(tmp_path, monkeypatch):
    """Two tests build one model: the first solves it, the cache answers the second, and the log names both."""
    backend = FakeBackend()
    monkeypatch.setattr(oracle_session, "GurobiBackend", lambda: backend)
    config = config_for(tmp_path, oracle_provenance="provenance")
    session = oracle_session._OracleSession(config)
    config.stash[oracle_session._ORACLE_KEY] = session
    for test in ["tests/a.py::a", "tests/b.py::b"]:
        solver = fixture_solver(config, test)
        record_pinned(solver)
        solver.solve()
    assert len(backend.solved) == 1
    assert (session.report().hits, session.report().misses) == (1, 1)
    lines = (tmp_path / "provenance" / "main.jsonl").read_text(encoding="utf-8").splitlines()
    solves = [json.loads(line) for line in lines]
    assert [(solve["test"], solve["hit"]) for solve in solves] == [("tests/a.py::a", False), ("tests/b.py::b", True)]


def test_the_oracle_solver_fixture_skips_a_miss_where_gurobipy_does_not_import(
    tmp_path, monkeypatch, fresh_availability
):
    monkeypatch.setitem(sys.modules, "gurobipy", None)
    config = config_for(tmp_path)
    config.stash[oracle_session._ORACLE_KEY] = oracle_session._OracleSession(config)
    solver = fixture_solver(config, "tests/t.py::t")
    record_pinned(solver, model="knapsack")
    with pytest.raises(pytest.skip.Exception, match=r"^No ILP solver available and no oracle cache entry for model "):
        solver.solve()


@pytest.mark.parametrize("distributed", [True, False])
def test_a_run_is_distributed_when_xdist_registered_its_dsession(tmp_path, distributed):
    assert is_distributed(config_for(tmp_path, distributed=distributed)) is distributed


# --------------------------------------------------------------------------- the Gurobi replay


@pytest.fixture
def backend() -> GurobiBackend:
    found = GurobiBackend()
    if not found.available():
        pytest.skip(NO_GUROBI)
    return found


@pytest.fixture
def optimizations(backend, monkeypatch) -> list[dict[str, int]]:
    """``NonConvex`` and ``DualReductions`` at each optimize of the test's replays, as a spy on ``gurobipy.Model``."""
    import gurobipy

    seen: list[dict[str, int]] = []

    class Spy(gurobipy.Model):
        def optimize(self, *args, **kwargs):
            seen.append({"NonConvex": self.Params.NonConvex, "DualReductions": self.Params.DualReductions})
            return super().optimize(*args, **kwargs)

    monkeypatch.setattr(gurobipy, "Model", Spy)
    return seen


@pytest.fixture
def disposals(backend, monkeypatch) -> list[str]:
    """The class of each gurobipy object the test's replays disposed of, in order, as spies on ``Model`` and ``Env``.

    gurobipy also calls ``dispose`` when it frees an object, so each spy keeps its objects until the test ends: only the
    replay's own calls are seen.
    """
    import gurobipy

    seen: list[str] = []
    kept: list[object] = []

    def spy(base: type) -> type:
        class Spy(base):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                kept.append(self)

            def dispose(self):
                seen.append(base.__name__)
                return super().dispose()

        return Spy

    monkeypatch.setattr(gurobipy, "Model", spy(gurobipy.Model))
    monkeypatch.setattr(gurobipy, "Env", spy(gurobipy.Env))
    return seen


def replay(backend: GurobiBackend, build) -> SolverResult:
    """Record a model with ``build`` and solve it with the replay, with no cache."""
    solver = RecordingSolver(backend)
    solver.create_model("replay")
    build(solver)
    return solver.solve()


def solved(status: SolverStatus, objective: float, **values: float) -> SolverResult:
    """What a replay that found this optimum returns, within Gurobi's tolerances."""
    return SolverResult(status, pytest.approx(objective, abs=SOLVER), pytest.approx(values, abs=SOLVER))


def linear_model(solver: RecordingSolver, *, label: str = "") -> None:
    """Maximize 3x + 2y over integers, with x + y <= 4, x >= 1 and y = 1: x = 3, y = 1."""
    solver.add_variable("x", VarType.INTEGER, 0, 10)
    solver.add_variable("y", VarType.INTEGER, 0, 10)
    solver.add_constraint({"x": 1, "y": 1}, "<=", 4, name=label)
    solver.add_constraint({"x": 1}, ">=", 1, name=label)
    solver.add_constraint({"y": 1}, "=", 1, name=label)
    solver.set_objective({"x": 3, "y": 2}, ObjSense.MAXIMIZE)


def test_the_replay_solves_linear_constraints_of_each_sense(backend):
    assert replay(backend, linear_model) == solved(SolverStatus.OPTIMAL, 11.0, x=3.0, y=1.0)


def test_a_label_changes_no_result(backend):
    assert replay(backend, lambda solver: linear_model(solver, label="row")) == replay(backend, linear_model)


def test_the_replay_solves_a_quadratic_constraint_with_linear_and_bilinear_terms(backend):
    """Maximize x + y with y = 3 and x + x*y <= 8: x = 2."""

    def build(solver):
        solver.add_variable("x", VarType.CONTINUOUS, 0, 10)
        solver.add_variable("y", VarType.CONTINUOUS, 0, 10)
        solver.add_constraint({"y": 1}, "=", 3)
        solver.add_quadratic_constraint({"x": 1}, {("x", "y"): 1}, "<=", 8)
        solver.set_objective({"x": 1, "y": 1}, ObjSense.MAXIMIZE)

    found = replay(backend, build)
    assert found.status == SolverStatus.OPTIMAL
    assert (found.objective_value, found.variable_values["x"]) == (
        pytest.approx(5.0, rel=1e-4),  # DeciDB against a literal: no oracle side, so not ORACLE_GAP
        pytest.approx(2.0, rel=1e-4),  # DeciDB against a literal: no oracle side, so not ORACLE_GAP
    )


@pytest.mark.parametrize(("value", "objective"), [(1, 11.0), (0, 7.0)], ids=["when-one", "when-zero"])
def test_the_replay_solves_an_indicator_constraint(backend, value, objective):
    """x <= 2 when z takes ``value``: maximize x + 9z gives 11 (z = 1, x = 2), and x - 3z gives 7 (z = 1, x = 10)."""

    def build(solver):
        solver.add_variable("x", VarType.CONTINUOUS, 0, 10)
        solver.add_variable("z", VarType.BINARY)
        solver.add_indicator_constraint("z", value, {"x": 1}, "<=", 2)
        solver.set_objective({"x": 1, "z": 9 if value else -3}, ObjSense.MAXIMIZE)

    assert replay(backend, build).objective_value == pytest.approx(objective, abs=SOLVER)


def test_a_quadratic_objectives_constant_is_its_objcon(backend):
    """Minimize x^2 - 6x + 9, that is (x - 3)^2: 0 at x = 3, where the objective without its constant is -9."""

    def build(solver):
        solver.add_variable("x", VarType.CONTINUOUS, 0, 10)
        solver.set_quadratic_objective({"x": -6}, {("x", "x"): 1}, ObjSense.MINIMIZE, constant=9)

    found = replay(backend, build)
    assert found.status == SolverStatus.OPTIMAL
    assert (found.objective_value, found.variable_values["x"]) == (
        pytest.approx(0.0, abs=1e-5),  # DeciDB against a literal: no oracle side, so not ORACLE_INTEGRALITY
        pytest.approx(3.0, abs=QUADRATIC),
    )


def test_a_model_without_an_objective_minimizes_zero(backend):
    def build(solver):
        solver.add_variable("x", VarType.BINARY)
        solver.add_constraint({"x": 1}, ">=", 1)

    assert replay(backend, build) == solved(SolverStatus.OPTIMAL, 0.0, x=1.0)


def test_presolves_blur_of_infeasible_and_unbounded_is_solved_again_without_dual_reductions(backend, optimizations):
    """y <= -1 with y >= 0 is infeasible and x is unbounded: presolve says INF_OR_UNBD, the second solve INFEASIBLE."""

    def build(solver):
        solver.add_variable("x", VarType.CONTINUOUS)
        solver.add_variable("y", VarType.CONTINUOUS)
        solver.add_constraint({"y": 1}, "<=", -1)
        solver.set_objective({"x": 1}, ObjSense.MAXIMIZE)

    assert replay(backend, build) == SolverResult(SolverStatus.INFEASIBLE, None, {})
    assert [step["DualReductions"] for step in optimizations] == [1, 0]


def test_a_solve_that_is_not_blurred_runs_once(backend, optimizations):
    replay(backend, linear_model)
    assert [step["DualReductions"] for step in optimizations] == [1]


def test_the_replay_disposes_of_its_model_then_of_its_environment(backend, disposals):
    replay(backend, linear_model)
    assert disposals == ["Model", "Env"]


def test_a_repeated_name_reads_its_newest_variable_at_its_first_place(backend):
    def build(solver):
        solver.add_variable("x", VarType.BINARY)
        solver.add_variable("y", VarType.BINARY)
        solver.add_constraint({"x": 1, "y": 1}, ">=", 2)
        solver.add_variable("x", VarType.INTEGER, 0, 5)
        solver.set_objective({"x": 1, "y": 1}, ObjSense.MAXIMIZE)

    found = replay(backend, build)
    assert list(found.variable_values) == ["x", "y"]
    assert found == solved(SolverStatus.OPTIMAL, 6.0, x=5.0, y=1.0)


@pytest.mark.parametrize(
    ("build", "set_to_two"),
    [
        pytest.param(lambda s: s.set_quadratic_objective({}, {("x", "x"): 1}, ObjSense.MAXIMIZE), True, id="objective"),
        pytest.param(lambda s: s.add_quadratic_constraint({}, {("x", "x"): 1}, ">=", 1), True, id="constraint"),
        pytest.param(lambda s: s.set_quadratic_objective({"x": 1}, {}, ObjSense.MAXIMIZE), False, id="no-terms"),
    ],
)
def test_nonconvex_is_two_when_a_quadratic_term_is_present(backend, optimizations, build, set_to_two):
    def model(solver):
        solver.add_variable("x", VarType.CONTINUOUS, -1, 2)
        build(solver)

    assert replay(backend, model).status == SolverStatus.OPTIMAL
    assert [step["NonConvex"] == 2 for step in optimizations] == [set_to_two]
