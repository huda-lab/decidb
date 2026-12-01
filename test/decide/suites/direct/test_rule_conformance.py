"""The conformance suite: what every direct-solve rule owes the user, checked for every registered rule.

Each rule supplies a `RuleFixture` (`suites/direct/rule_fixtures.py`). Its own mathematics is
tested in its own file; this suite checks what must hold whichever rule applied to
the query: the DECIDE schema and rows, the all-rows read, prepared plans, serialization,
EXPLAIN, `require` declines, and the solver path under `off`, a forced backend and
`DIAGNOSE`.
"""

import math
import re

import pytest

from testkit.harness.config import Mode
from testkit.harness.output import DeciDBCliError
from testkit.judge.errors import INFEASIBLE, UNBOUNDED, assert_error_text
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle

from suites.direct.differential import error_class
from testkit.oracle.number_range import writes_number_out_of_range
from suites.direct.rule_fixtures import (
    At,
    RULE_FIXTURES,
    S1_AGGREGATE_BOUNDS_NOW_APPLIED,
    late_error_cases,
    near_miss_cases,
)

pytestmark = pytest.mark.usefixtures("unforced_solver")


def _run(cli, sql, mode="require"):
    return cli.execute(f"SET decide_direct_solve='{mode}'; {sql}")


def _raw(cli, sql, mode="require", expect_number_range=False):
    return cli.execute_raw(f"SET decide_direct_solve='{mode}'; {sql}", expect_number_range=expect_number_range)


def _unboxed(plan):
    """The plan's text with the box bars and spaces removed: the box wraps long lines, even inside a word."""
    return "".join(plan.replace("│", " ").split())


def _has_decide_operator(plan):
    # The operator's box title. A plain substring test would also match the DECIDE: prefix of the error text that
    # a direct plan carries.
    return re.search(r"│\s+DECIDE(_DIAGNOSE)?\s+│", plan) is not None


def _outcome(cli, sql, mode):
    """("ok", rows) or ("error", class of the message). The rows may be empty."""
    try:
        return "ok", _run(cli, sql, mode)[0]
    except DeciDBCliError as error:
        return "error", error_class(str(error))


_RULES = pytest.mark.parametrize("fixture", RULE_FIXTURES, ids=lambda fixture: fixture.rule)
#: One rule's fixture, for a gate that ChooseDecideAnswer passes before it tries any rule (`off`, a forced backend,
#: DIAGNOSE): no rule can change what it does.
_ONE_RULE = pytest.mark.parametrize("fixture", RULE_FIXTURES[:1], ids=lambda fixture: fixture.rule)


def _case_ids(cases):
    # Numbered within each rule, so a failure names the rule and the case.
    counts = {}
    ids = []
    for fixture, _ in cases:
        counts[fixture.rule] = counts.get(fixture.rule, -1) + 1
        ids.append(f"{fixture.rule}-{counts[fixture.rule]:02d}")
    return ids


_NEAR_MISSES = near_miss_cases()
_LATE_ERRORS = late_error_cases()


@_RULES
def test_applying_rule_keeps_the_decide_schema_and_rows(decidb_cli, fixture):
    direct_rows, direct_columns = _run(decidb_cli, fixture.applies)
    solver_rows, solver_columns = _run(decidb_cli, fixture.applies, mode="off")
    assert direct_columns == solver_columns
    assert direct_rows == solver_rows
    plan = _raw(decidb_cli, f"EXPLAIN {fixture.applies}").stdout
    assert fixture.rule in _unboxed(plan) and not _has_decide_operator(plan)


@_RULES
def test_empty_source_gives_the_solvers_outcome(decidb_cli, fixture):
    # The solver answers an empty source, and it must also give the same outcome under every mode. The rule applies to
    # this query, so `require` is not allowed to decline it.
    solver = _outcome(decidb_cli, fixture.empty_applies, "off")
    assert solver == ("ok", []), solver
    assert _outcome(decidb_cli, fixture.empty_applies, "auto") == solver
    assert _outcome(decidb_cli, fixture.empty_applies, "require") == solver
    plan = _raw(decidb_cli, f"EXPLAIN {fixture.empty_applies}").stdout
    assert fixture.rule in _unboxed(plan) and not _has_decide_operator(plan)


@_RULES
def test_unused_outputs_keep_the_row_count(decidb_cli, fixture):
    count = f"SELECT COUNT(*) FROM ({fixture.applies}) q"
    assert _run(decidb_cli, count)[0] == _run(decidb_cli, count, mode="off")[0]


_VERDICTS = {"infeasible": INFEASIBLE, "unbounded": UNBOUNDED}


@pytest.mark.parametrize("fixture,case", _LATE_ERRORS, ids=_case_ids(_LATE_ERRORS))
def test_every_input_row_is_read_before_any_row_is_released(decidb_cli, fixture, case):
    # The solver reads every row before it returns, so a bad value on the last row raises however little of the
    # result a parent reads. Only LIMIT 0, which reads nothing, may skip it.
    decide, message = case
    for outer in (
        f"SELECT {fixture.late_column} FROM ({decide}) q LIMIT 1",
        f"SELECT COUNT(*) FROM ({decide}) q",
        f"SELECT {fixture.late_column} FROM ({decide}) q WHERE {fixture.late_column}=0",
    ):
        if isinstance(message, At):
            decidb_cli.assert_error_at(
                f"SET decide_direct_solve='require'; {outer}", kind="Invalid Input Error", at=str(message)
            )
        elif message in _VERDICTS:
            stderr = _raw(decidb_cli, outer).stderr
            assert re.search(_VERDICTS[message], stderr), (outer, stderr)
        else:
            # A DuckDB function's own error on the row's data: it gives no place, so its wording is all there is.
            assert_error_text(_raw(decidb_cli, outer).stderr, kind="Out of Range Error", word=message)
    rows, _ = _run(decidb_cli, f"SELECT {fixture.late_column} FROM ({decide}) q LIMIT 0")
    assert rows == []


@_RULES
def test_serializer_explain_and_model_dump(decidb_cli, fixture, tmp_path):
    rows, _ = _run(decidb_cli.under(Mode(serializer=True)), fixture.applies)
    assert rows == _run(decidb_cli, fixture.applies, mode="off")[0]
    logical = _raw(decidb_cli, f"PRAGMA explain_output='optimized_only'; EXPLAIN {fixture.applies}").stdout
    physical = _raw(decidb_cli, f"EXPLAIN {fixture.applies}").stdout
    profile = _raw(decidb_cli, f"EXPLAIN ANALYZE {fixture.applies}").stdout
    for plan in (logical, physical, profile):
        assert "Direct solve rule" in plan and "Direct solve condition" in plan
        text = _unboxed(plan)
        assert fixture.rule in text and "".join(fixture.condition.split()) in text, plan
        assert "Direct solve guards" not in plan

    # A direct plan builds no solver model, so there is nothing to dump.
    dump_path = tmp_path / "direct_model.txt"
    _run(decidb_cli.with_env({"DECIDB_DUMP_MODEL": str(dump_path)}), fixture.applies)
    assert not dump_path.exists()


@_RULES
def test_prepared_plan_keeps_its_selection_until_rebound(decidb_cli, fixture):
    prepared = _raw(
        decidb_cli,
        f"""
        PREPARE direct_conformance AS {fixture.applies};
        SET decide_direct_solve='off';
        EXPLAIN EXECUTE direct_conformance;
    """,
    ).stdout
    assert "Direct solve rule" in prepared and "require" in prepared

    rebound = decidb_cli.execute_raw(
        f"""
        {fixture.table_setup}
        SET decide_direct_solve='require';
        PREPARE direct_conformance_table AS {fixture.table_applies};
        SET decide_direct_solve='off';
        {fixture.table_change}
        EXPLAIN EXECUTE direct_conformance_table;
    """
    ).stdout
    assert _has_decide_operator(rebound) and "Direct solve" not in rebound


def _near_miss_sql(fixture, case):
    declaration, constraint, objective = case
    return (
        f"SELECT {fixture.near_miss_column} FROM ({fixture.near_miss_source} "
        f"DECIDE {declaration} SUCH THAT {constraint} {objective}) q"
    )


#: The near misses whose bound a BOOL decision cannot hold: S1 declines them, and the solver plan is refused at planning.
_REFUSED_AT_PLANNING = [
    case
    for fixture in RULE_FIXTURES
    if fixture.rule == "S1_UNIFORM_MATROID"
    for case in fixture.near_misses
    if re.search(r"AND x>(1|1\.5|2)$", case[1])
]


@pytest.mark.parametrize("fixture,case", _NEAR_MISSES, ids=_case_ids(_NEAR_MISSES))
def test_near_misses_name_their_reason_and_keep_the_solver_plan(decidb_cli, fixture, case):
    sql = _near_miss_sql(fixture, case)
    required = _raw(decidb_cli, sql).stderr
    assert_error_text(required, kind="Invalid Input Error", at="require", word="no direct rule applies to this query")
    if fixture.rule == "S1_UNIFORM_MATROID" and case in _REFUSED_AT_PLANNING:
        # The rule declines (its reason above) and the solver plan refuses the bound at physical planning
        # (PhysicalDecide::CheckDecisionDomains), so EXPLAIN and the run raise one error, whichever way they are
        # answered, instead of showing a plan.
        messages = set()
        for mode in ("auto", "off"):
            for statement in (f"EXPLAIN {sql}", sql):
                with pytest.raises(DeciDBCliError) as refused:
                    decidb_cli.execute(f"SET decide_direct_solve='{mode}'; {statement}")
                # The error's first line: DuckDB's verifier (DECIDB_VERIFY_SERIALIZER) parses an EXPLAIN again from
                # its printed text, so its caret is not the run's.
                first = refused.value.message.splitlines()[0]
                assert_error_text(first, kind="Invalid Input Error", at="x", word="is a BOOL decision")
                messages.add(first)
        assert len(messages) == 1, messages
        return
    plan = _raw(decidb_cli, f"EXPLAIN {sql}", mode="auto")
    assert _has_decide_operator(plan.stdout) and "Direct solve" not in plan.stdout, (sql, plan.stderr)

    # A decline is invisible to the user: under `auto` the query still answers, exactly as it does under `off`.
    # Both run the solver, so a number of 1e6 or more in the query reaches its model and is warned about.
    large = writes_number_out_of_range(sql)
    auto = _raw(decidb_cli, sql, mode="auto", expect_number_range=large)
    off = _raw(decidb_cli, sql, mode="off", expect_number_range=large)
    assert (auto.stdout, auto.stderr) == (off.stdout, off.stderr), sql


_PLAIN_FORMS = [(fixture, case) for fixture in RULE_FIXTURES for case in fixture.near_miss_applies]


@pytest.mark.parametrize("fixture,case", _PLAIN_FORMS, ids=_case_ids(_PLAIN_FORMS))
def test_plain_forms_of_the_near_misses_apply(decidb_cli, fixture, case):
    # A form that looks like a near miss and is not (a right-hand aggregate is a window column of the source, H-19)
    # applies. The three modes answer alike; `test_aggregate_bounds_that_apply_agree_with_the_oracle` checks the answer
    # itself.
    sql = _near_miss_sql(fixture, case)
    required = _raw(decidb_cli, sql)
    assert "decide_direct_solve is 'require'" not in required.stderr, (sql, required.stderr)
    assert "Direct solve" not in required.stderr, (sql, required.stderr)
    plan = _raw(decidb_cli, f"EXPLAIN {sql}", mode="require")
    assert fixture.rule in _unboxed(plan.stdout) and not _has_decide_operator(plan.stdout), (sql, plan.stderr)
    # A direct plan may return the rows in another order than the solver path (the query has no ORDER BY).
    require, off, auto = (_outcome(decidb_cli, sql, mode) for mode in ("require", "off", "auto"))
    assert require[0] == off[0] == auto[0], (sql, require, off, auto)
    assert sorted(require[1], key=str) == sorted(off[1], key=str) == sorted(auto[1], key=str), (sql, require, off)


@pytest.mark.smoke
@pytest.mark.parametrize(
    "fixture, mode_cli",
    [(fixture, fixture.forced_backend_cli) for fixture in RULE_FIXTURES[:1]],
    ids=[fixture.rule for fixture in RULE_FIXTURES[:1]],
    indirect=["mode_cli"],
)
def test_off_and_a_forced_backend_keep_the_solver_path(decidb_cli, fixture, mode_cli):
    off = _raw(decidb_cli, f"EXPLAIN {fixture.applies}", mode="off").stdout
    assert _has_decide_operator(off) and "Direct solve" not in off

    forced_cli = mode_cli
    forced = _raw(forced_cli, f"EXPLAIN {fixture.applies}", mode="auto")
    assert _has_decide_operator(forced.stdout) and "Direct solve" not in forced.stdout
    rows, _ = _run(forced_cli, fixture.applies, mode="auto")
    assert rows == _run(decidb_cli, fixture.applies, mode="off")[0]
    assert_error_text(
        _raw(forced_cli, fixture.applies).stderr,
        kind="Invalid Input Error",
        at="require",
        word="decide_direct_solve is 'require' and DECIDB_FORCE_SOLVER is set",
    )


@_ONE_RULE
def test_diagnose_keeps_the_solver_path(decidb_cli, fixture):
    decidb_cli.assert_error_at(
        f"SET decide_direct_solve='require'; DIAGNOSE {fixture.applies}",
        kind="Invalid Input Error",
        at="require",
        word="the query is DIAGNOSE",
    )
    diagnose_plan = _raw(decidb_cli, f"EXPLAIN DIAGNOSE {fixture.applies}", mode="auto").stdout
    assert "DECIDE_DIAGNOSE" in diagnose_plan and "Direct solve" not in diagnose_plan


@pytest.mark.parametrize(
    "constraint,bound", S1_AGGREGATE_BOUNDS_NOW_APPLIED, ids=[c for c, _ in S1_AGGREGATE_BOUNDS_NOW_APPLIED]
)
def test_aggregate_bounds_that_apply_agree_with_the_oracle(decidb_cli, oracle_solver, constraint, bound):
    """The bound is a window column of the source: `require` applies and `off` and `require` reach the oracle's best."""
    fixture = next(f for f in RULE_FIXTURES if f.rule == "S1_UNIFORM_MATROID")
    sql = (
        f"SELECT id, x FROM ({fixture.near_miss_source} DECIDE x(BOOL) SUCH THAT {constraint} "
        f"MAXIMIZE SUM(p*x)) q ORDER BY id"
    )
    scores = {1: 9.0, 2: 10.0}
    limit = 2 if bound == math.inf else min(math.floor(bound), 2)
    oracle_solver.create_model("direct_s1_aggregate_bound")
    for i in scores:
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i in scores}, "<=", float(limit))
    oracle_solver.set_objective({f"x_{i}": score for i, score in scores.items()}, ObjSense.MAXIMIZE)
    oracle = oracle_solver.solve()
    assert oracle.status == SolverStatus.OPTIMAL
    for mode in ("off", "require"):
        rows, cols = _run(decidb_cli, sql, mode)
        chosen = {row[0]: row[1] for row in rows}
        assert sum(chosen.values()) <= limit, (mode, rows)
        assert sum(scores[i] * chosen[i] for i in scores) == oracle.objective_value, (
            mode,
            rows,
            oracle.objective_value,
        )
        judge_against_oracle(rows, cols, oracle, by_template({"x": "x_{id}"}))
