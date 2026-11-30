"""The twins (``testkit/plugins/twins.py``): the namespace a twin module gets, the outcomes of a twin, the strict branch
of ``compare_solutions`` inside ``strictly()`` (``testkit/judge/strict.py``), and the solves ``observe_solves()``
hears (``testkit/oracle/recorder.py``).

No test runs the binary or Gurobi: each builds a module from text in a temporary folder, or an oracle model over a
stand-in backend, and checks what a function returns or raises.
"""

from __future__ import annotations

import importlib.util
import sys
import textwrap
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from testkit.judge import strict
from testkit.judge.alignment import unaligned
from testkit.judge.answer import Answer, Check, JudgeFailure, Verdict, compare_solutions, judge
from testkit.judge.reference import recorded
from testkit.oracle.cache import ResultCache
from testkit.oracle.model import ObjSense, RecordedModel, SolverResult, SolverStatus, SolveSettings, VarType
from testkit.oracle.recorder import RecordingSolver, observe_solves
from testkit.oracle.tolerance import Abs
from testkit.plugins import twins as twins_module
from testkit.plugins.twins import Defect, judged_tests, node_id, open_bugs, reaches, twin, twins, unfiled

BUGS_MD = Path(__file__).resolve().parents[4] / "context" / "docs" / "issues" / "bugs.md"

# --------------------------------------------------------------------------- the namespace

_FIXTURES = """\
import pytest
from testkit.judge.answer import compare_solutions


@pytest.fixture(autouse=True)
def imported_autouse():
    yield


def helper_elsewhere():
    return compare_solutions


def test_imported():
    compare_solutions
"""

_MODULE = """\
import pytest
import testkit.judge.answer as answer_module
from {fixtures} import helper_elsewhere, imported_autouse, test_imported
from testkit.judge.answer import compare_solutions

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def rows():
    return []


def pytest_generate_tests(metafunc):
    pass


def _helper():
    return _deeper()


def _deeper():
    return compare_solutions


@pytest.mark.parametrize("k", [1])
def test_through_a_helper(rows, k):
    _helper()


def test_by_attribute():
    answer_module.compare_solutions


def test_through_an_import():
    helper_elsewhere()


class tester_kind:
    pass


test_rows = [1, 2]


def test_that_does_not_reach():
    pass


@pytest.mark.large_scale
def test_large():
    compare_solutions


def test_left_unjudged():
    compare_solutions


class TestKind:
    def test_method(self):
        compare_solutions
"""


def load(tmp_path: Path, name: str, text: str):
    path = tmp_path / f"{name}.py"
    path.write_text(text, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def source_module(tmp_path):
    unique = uuid.uuid4().hex[:8]
    sys.path.insert(0, str(tmp_path))
    load(tmp_path, f"fixtures_{unique}", _FIXTURES)
    module = load(tmp_path, f"test_source_{unique}", _MODULE.format(fixtures=f"fixtures_{unique}"))
    yield module
    sys.path.remove(str(tmp_path))
    sys.modules.pop(module.__name__, None)
    sys.modules.pop(f"fixtures_{unique}", None)


def test_a_twin_namespace_copies_what_pytest_does_not_collect_and_twins_the_tests_that_reach(source_module):
    namespace = twins(source_module, unjudged={"test_left_unjudged": "it states another problem"})
    copied = ("rows", "imported_autouse", "pytestmark", "pytest_generate_tests", "_helper", "compare_solutions")
    for name in copied + ("tester_kind", "test_rows"):
        assert namespace[name] is vars(source_module)[name], name
    tests = sorted(name for name in namespace if name.startswith(("test", "Test")) and callable(namespace[name]))
    assert tests == ["test_by_attribute", "test_through_a_helper", "tester_kind"]
    assert namespace["test_through_a_helper"].__wrapped__ is source_module.test_through_a_helper
    assert "__name__" not in namespace and "__file__" not in namespace
    assert namespace["__twin_of__"].unjudged == {"test_left_unjudged": "it states another problem"}


def test_a_test_reaches_through_the_modules_own_functions_only(source_module):
    reaching = frozenset({"compare_solutions"})
    assert reaches(source_module, source_module.test_through_a_helper, reaching)
    assert not reaches(source_module, source_module.test_that_does_not_reach, reaching)
    assert not reaches(source_module, source_module.test_through_an_import, reaching)
    assert [name for name, _ in judged_tests(source_module, reaching, {})] == [
        "test_through_a_helper",
        "test_by_attribute",
        "test_left_unjudged",
    ]


# --------------------------------------------------------------------------- the outcomes of a twin

ID = "suites/pkg/test_a_strict.py::test_x[1]"
BUG = Defect("BUG-55", "a wrong answer", frozenset({"auto"}))


@pytest.fixture
def running(monkeypatch):
    """The running test's id, ID, in auto mode."""
    monkeypatch.setattr(twins_module, "node_id", lambda: ID)
    for name in ("DECIDB_TEST_DIRECT_SOLVE", "DECIDB_VERIFY_SERIALIZER", "DECIDB_FORCE_SOLVER"):
        monkeypatch.delenv(name, raising=False)


def a_strict_judgment():
    result = SolverResult(SolverStatus.OPTIMAL, 1.0, {})
    judge(
        Answer.of([], []),
        recorded(result),
        unaligned("t", decisions_printed=True),
        origin="strict",
        objective_tolerance=Abs(0.0),
        checks=frozenset(),
    )


def a_judge_failure():
    raise JudgeFailure(Verdict(origin="strict", findings=(), reached=None, optimum=None, values={}), ())


def raised(call) -> BaseException | None:
    """What ``call`` raises, a pytest outcome (xfail, fail) included, which ``pytest.raises`` would let pass by."""
    try:
        call()
    except BaseException as error:  # noqa: BLE001 - the outcome is what is checked
        return error
    return None


def failing(error: Exception):
    def test_x():
        raise error

    return test_x


def test_the_node_id_is_the_running_tests_without_its_phase(monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", f"{ID} (call)")
    assert node_id() == ID


def test_a_twin_passes_when_its_test_passes_with_a_strict_judgment(running):
    def test_x(rows):
        assert strict.current() is not None
        a_strict_judgment()

    wrapped = twin(test_x, {}, {})
    assert wrapped(rows=[]) is None and wrapped.__wrapped__ is test_x


@pytest.mark.parametrize("error", [ValueError("old"), AssertionError("old")], ids=["error", "assertion"])
def test_a_twin_raises_its_tests_own_failure(running, error):
    with pytest.raises(type(error), match="old"):
        twin(failing(error), {}, {})()


def test_a_twin_raises_a_strict_failure_it_knows_no_defect_for(running):
    assert type(raised(twin(lambda: a_judge_failure(), {}, {}))) is JudgeFailure


@pytest.mark.parametrize("key", [ID, "test_x[1]"], ids=["node-id", "name"])
def test_a_known_defect_is_an_xfail_in_its_modes(running, key):
    with pytest.raises(pytest.xfail.Exception, match="^BUG-55: a wrong answer$"):
        twin(lambda: a_judge_failure(), {key: BUG}, {})()


def test_a_known_defect_of_another_mode_is_a_failure(running):
    defect = Defect("BUG-55", "a wrong answer", frozenset({"DECIDB_FORCE_SOLVER=highs"}))
    assert type(raised(twin(lambda: a_judge_failure(), {ID: defect}, {}))) is JudgeFailure
    every = raised(twin(lambda: a_judge_failure(), {ID: Defect("BUG-55", "in every mode")}, {}))
    assert type(every) is pytest.xfail.Exception


def test_a_known_defect_that_does_not_reproduce_fails(running):
    with pytest.raises(pytest.fail.Exception, match="^BUG-55 does not reproduce$"):
        twin(a_strict_judgment, {ID: BUG}, {})()


def test_a_twin_that_judged_no_answer_fails(running):
    def test_x():
        judge(
            Answer.of([], []),
            recorded(SolverResult(SolverStatus.OPTIMAL, 1.0, {})),
            unaligned("t", decisions_printed=True),
            origin="compare_solutions",
            objective_tolerance=Abs(0.0),
            checks=frozenset(),
        )

    with pytest.raises(pytest.fail.Exception, match="^the twin judged no answer$"):
        twin(test_x, {}, {})()


def test_an_unjudged_node_id_runs_as_it_is(running):
    ran = []

    def test_x():
        ran.append(strict.current())

    twin(test_x, {ID: BUG}, {ID: "it states another problem"})()
    assert ran == [None]


# --------------------------------------------------------------------------- the strict branch


@dataclass
class Backend:
    """A stand-in solver: one result for every model, counting its solves."""

    result: SolverResult
    name: str = "stand-in"
    digest: str = "stand-in"
    solved: int = 0

    def available(self) -> bool:
        return True

    def require(self) -> None:
        pass

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult:
        self.solved += 1
        return self.result


def knapsack(cache: ResultCache | None = None) -> tuple[RecordingSolver, SolverResult]:
    """TEST-20's knapsack: x_0 weighs 4 and x_1 weighs 5, each worth 5, under SUM(x * w) <= 4: the optimum is 5, at
    x_0 = 1 alone."""
    oracle = RecordingSolver(Backend(SolverResult(SolverStatus.OPTIMAL, 5.0, {"x_0": 1.0, "x_1": 0.0})), cache=cache)
    oracle.create_model("knapsack")
    oracle.add_variable("x_0", VarType.BINARY)
    oracle.add_variable("x_1", VarType.BINARY)
    oracle.add_constraint({"x_0": 4.0, "x_1": 5.0}, "<=", 4.0, name="weight")
    oracle.set_objective({"x_0": 5.0, "x_1": 5.0}, ObjSense.MAXIMIZE)
    return oracle, oracle.solve()


DATA = [("a", 4, 5), ("b", 5, 5)]


def compared(rows, result):
    return compare_solutions(rows, ["item", "w", "v", "x"], result, DATA, ["x"], coeff_fn=lambda row: {"x": row[2]})


def test_a_weight_over_the_capacity_at_the_optimal_value_fails_only_strictly():
    wrong = [("a", 4, 5, 0), ("b", 5, 5, 1)]
    _, result = knapsack()
    assert compared(wrong, result).status == "optimal"
    with strict.strictly() as state:
        _, result = knapsack()
        with pytest.raises(JudgeFailure, match="^constraint: DeciDB's answer breaks the oracle's 'weight'"):
            compared(wrong, result)
    assert [j.verdict.origin for j in state.judgments] == ["compare_solutions", "strict"]


def test_the_right_answer_passes_strictly_and_outside():
    right = [("a", 4, 5, 1), ("b", 5, 5, 0)]
    _, result = knapsack()
    assert compared(right, result).status == "identical"
    with strict.strictly() as state:
        _, result = knapsack()
        assert compared(right, result).status == "identical"
    (judgment,) = [j for j in state.judgments if j.verdict.origin == "strict"]
    assert judgment.verdict.findings == () and judgment.verdict.reached == 5.0
    assert strict.current() is None


def test_a_result_no_observed_solve_returned_has_no_recorded_model():
    with strict.strictly():
        knapsack()
        stand_in = SolverResult(SolverStatus.OPTIMAL, 5.0, {"x_0": 1.0, "x_1": 0.0})
        with pytest.raises(JudgeFailure, match="no recorded model") as failure:
            compared([("a", 4, 5, 1), ("b", 5, 5, 0)], stand_in)
    assert failure.value.verdict.failed(Check.ALIGN)


@pytest.mark.parametrize(
    ("sql", "rounded"),
    [
        ("SELECT ROUND(x, 2) AS x FROM t DECIDE x IS BOOLEAN", {"x": 2}),
        ("SELECT round(x,3) shown FROM t DECIDE x", {"shown": 3}),
        ("SELECT ROUND(x, 1) FROM t DECIDE x", {"x": 1}),
        ("SELECT ROUND(x, 2) AS x FROM t", {}),
    ],
    ids=["as", "without-as", "no-alias", "not-decide"],
)
def test_rounding_is_read_from_the_decide_sql(sql, rounded):
    assert strict.rounded_columns([sql]) == rounded


@pytest.mark.parametrize(
    ("printed", "checks"),
    [(True, []), (False, [Check.WHOLE, Check.WHOLE, Check.BOUND])],
    ids=["rounded", "not-rounded"],
)
def test_strictly_hears_each_query_and_judges_a_rounded_column_by_its_interval(printed, checks):
    """x printed to 0 places as 1.4 and -0.4 stands for [0.9, 1.9] and [-0.9, 0.1]: each holds its binary's value."""
    from testkit.harness import process

    sql = "SELECT item, w, v, ROUND(x, 0) AS x FROM t DECIDE x IS BOOLEAN"
    rows = [("a", 4, 5, 1.4), ("b", 5, 5, -0.4)]
    with strict.strictly() as state:
        assert state.query in process._LISTENERS
        if printed:
            state.query(None, sql, None)
        _, result = knapsack()
        if checks:
            with pytest.raises(JudgeFailure, match="^whole: "):
                compared(rows, result)
        else:
            assert compared(rows, result).status == "optimal"
    assert state.query not in process._LISTENERS
    a_strict_judgment()
    (judgment,) = [j for j in state.judgments if j.verdict.origin == "strict"]
    assert (
        judgment.answer.rounded == ({"x": 0} if printed else {})
        and [f.check for f in judgment.verdict.findings] == checks
    )


# --------------------------------------------------------------------------- observing solves


def test_observe_solves_hears_a_miss_and_a_hit_and_changes_neither_key_nor_entry():
    outside = ResultCache()
    knapsack(outside)
    inside = ResultCache()
    with observe_solves() as observed:
        oracle, first = knapsack(inside)
        second = oracle.solve()
    assert [solve.result for solve in observed] == [first, second]
    assert observed[0].result is first and observed[1].result is second
    assert observed[0].model.name == "knapsack" and observed[1].settings == SolveSettings(time_limit=60.0)
    assert inside.keys() == outside.keys() and inside._entries == outside._entries
    oracle.solve()
    assert len(observed) == 2
    with observe_solves() as again:
        pass
    assert again == []


# --------------------------------------------------------------------------- the audit


def test_every_bug_a_twin_names_is_open():
    namespaces = []
    for path in sorted(Path(__file__).resolve().parents[1].rglob("test_*_strict.py")):
        spec = importlib.util.spec_from_file_location(f"twin_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        namespaces.append(vars(module))
    assert unfiled(namespaces, BUGS_MD.read_text(encoding="utf-8")) == []


def test_the_audit_names_a_bug_that_is_not_open(source_module):
    bugs = textwrap.dedent(
        """\
        # Known bugs

        ## Open

        - **BUG-55.** A wrong answer.

        ## Limitations (not bugs)

        - BUG-56 was a limitation.
        """
    )
    assert open_bugs(bugs) == {"BUG-55"}
    stand_in = twins(source_module, defects={"test_through_a_helper": Defect("BUG-56", "not open")})
    assert unfiled([stand_in], bugs) == [f"{source_module.__name__}: BUG-56"]
    assert unfiled([twins(source_module, defects={"t": BUG})], bugs) == []
    assert open_bugs("# Known bugs\n") == set()
