"""Variant signatures in the engine (language/guide.md §7.1; D70-D72, D83).

A scoped expression is one instance per class of its key and distinct value of its
signature: its data terms by value (those of one additive context summed into one, D77),
its decisions by instance, its reducers' ``by`` keys. Every phase-0 and phase-1 fixture of
``suites/language/cases.py`` runs through DeciDB and is judged by ``testkit/oracle/language.py``, which reads no SQL;
the shape of the model is pinned where the rows shape makes one row per instance; and
EXPLAIN ANALYZE and DIAGNOSE name the variants.

Cites: guide §7.1, D5, D67, D68, D70, D71, D72, D83.
"""

import re
import pytest

from suites.language.cases import CASES, F10_SPLIT, F10_SUM, F11_VARYING, F20_JOINED_TERMS, F20_SPLIT_TERMS
from testkit.oracle.language import (
    PER_ROW,
    AnrModel,
    Col,
    Decision,
    Objective,
    Var,
    clause,
    eq,
    le,
    ne,
    reduce,
)
from suites.diagnose.relation import rows as diagnose_rows
from suites.diagnose.relation import run as run_diagnose
from testkit.harness.output import assert_no_internal_leak
from suites.language.scope_cases import answer, dump_counts, scope_solver, table, table_rows  # noqa: F401 -- fixture
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle, judge_language
from testkit.oracle.tolerance import SOLVER
from testkit.judge.errors import INFEASIBLE

X = Var("x")
MAXIMIZE_X = Objective(ObjSense.MAXIMIZE, reduce("sum", X))


def _named(cases):
    return [pytest.param(case, id=case.name) for case in cases]


def _judged(cli, solver, sql, rows, decisions, clauses, objective=MAXIMIZE_X):
    """DeciDB's answer, judged by the oracle; returns the optimum both reach."""
    model = AnrModel(rows, decisions)
    expected = model.solve(solver, clauses, objective)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    reached = judge_language(model, answer(cli, sql, model.warnings(clauses, objective)), clauses, objective)
    assert reached == pytest.approx(expected.objective, abs=SOLVER)
    return reached


# ---------------------------------------------------------------------------
# The phase-0 and phase-1 fixtures, judged by the oracle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", _named(c for c in CASES if c.phase <= 1))
def test_the_engine_answers_each_fixture(decidb_cli, scope_solver, case):
    """F3, F10, F11, F12, F13, F20, count(e) over a NULL, a NULL bound and a reducer that keeps no row (D67,
    D68): the oracle's optimum, or the error the data raises."""
    result = decidb_cli.execute_raw(case.sql)
    assert_no_internal_leak(result, case.name)
    if case.error:
        case.assert_raised(result.stderr)
        return
    model = case.model()
    warnings = model.warnings(case.clauses, case.objective)
    assert result.returncode == 0 and not decidb_cli.settle_warnings(result.stderr, warnings).strip(), result.stderr
    reached = judge_language(model, answer(decidb_cli, case.sql, warnings), case.clauses, case.objective)
    expected = model.solve(scope_solver, case.clauses, case.objective)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    assert reached == pytest.approx(expected.objective, abs=SOLVER)


# ---------------------------------------------------------------------------
# The rows shape: one model row per instance
# ---------------------------------------------------------------------------


@pytest.mark.smoke
@pytest.mark.parametrize("case, rows", [pytest.param(F10_SUM, 2, id="F10_sum")])
def test_a_class_is_one_instance_per_variant(decidb_cli, case, rows):
    """D83: `a + b` reads the fields `a` and `b` (deck pp. 81, 110), so F10's class is two
    instances whether the sums agree (3, 3) or `a` alone differs (1, 2) -- as many as the
    oracle generates, and as many as EXPLAIN ANALYZE counts (a bound on one decision folds
    into its box, so the model has no row to count)."""
    assert len(case.model().instances(case.clauses[0])) == rows
    text = _profile(decidb_cli, case.sql).replace(" ", "")
    assert ("pert.g:2constraintsfrom1class" in text) == (rows == 2), text


def test_associativity_does_not_change_the_rows(decidb_cli, tmp_path):
    """D83: `t.a + sum(y) + t.b` and `t.a + t.b + sum(y)` read the same fields, `t.a` and `t.b`."""
    split = dump_counts(decidb_cli.dump_model(F20_SPLIT_TERMS.sql, tmp_path / "split.dump"))
    joined = dump_counts(decidb_cli.dump_model(F20_JOINED_TERMS.sql, tmp_path / "joined.dump"))
    assert split == joined


COLUMNS = ("id", "g", "h", "b", "v")


def _query(decide, clause_sql, rows, objective="MAXIMIZE sum(x)", select="id, x"):
    return f"""
        SELECT {select} {table('t', COLUMNS, rows)}
        DECIDE {decide}
        SUCH THAT {clause_sql}
        {objective}
        ORDER BY id"""


def test_a_row_in_no_by_group_is_a_variant_with_no_value(decidb_cli, scope_solver):
    """Under `per t.g`, the row whose `h` is NULL is in no group of the bound's reducer (D5),
    so its variant reads no value and is skipped (D67); class 'a' is bounded by the 'p'
    group's 5 alone."""
    rows = ((1, "a", "p", 0, 4), (2, "a", None, 0, 6), (3, "a", "p", 0, 1))
    sql = _query("per t.g: x(INT)", "per t.g: x <= sum(t.v) by (t.h)", rows)
    decisions = [Decision("x", ("g",))]
    clauses = [clause(le(X, reduce("sum", Col("v"), by=("h",))), per=("g",))]
    model = AnrModel(table_rows(COLUMNS, rows), decisions)
    assert len(model.instances(clauses[0])) == 1
    _judged(decidb_cli, scope_solver, sql, table_rows(COLUMNS, rows), decisions, clauses)


def test_variants_are_numbered_across_vectors(decidb_cli, oracle_solver):
    """About 3,300 distinct (`g`, `v`) in classes, more than a vector of 2,048: a row whose `g` is NULL lies in no
    class, so the entries numbered are not a vector's own and span two (`DecideColumns::Read`). The reducer counts each distinct (`g`, `v`) once, and `per` bounds each class by its
    least `v`. `testkit/oracle/language.py` compares every pair of rows, so the classes are stated one by one here."""
    data = [(None if i % 3 == 0 else i % 2500, i % 7 + (3 if i < 4500 else 1)) for i in range(5000)]
    values = {}
    for g, v in data:
        if g is not None:
            values.setdefault(g, set()).add(v)
    oracle_solver.create_model("variants_across_vectors")
    for g, bounds in values.items():
        oracle_solver.add_variable(f"x_{g}", VarType.CONTINUOUS, 0.0, float(min(bounds)))
    oracle_solver.add_constraint({f"x_{g}": sum(bounds) for g, bounds in values.items()}, "<=", 20000.0)
    weights = {g: 1.0 + g % 5 for g in values}
    oracle_solver.set_objective({f"x_{g}": weights[g] * len(values[g]) for g in values}, ObjSense.MAXIMIZE)
    oracle = oracle_solver.solve()
    sql = """
        SELECT DISTINCT g, x FROM (
            SELECT g, x
            FROM (SELECT CASE WHEN i % 3 = 0 THEN NULL ELSE i % 2500 END AS g,
                         i % 7 + CASE WHEN i < 4500 THEN 3 ELSE 1 END AS v FROM range(5000) r(i)) t
            DECIDE per t.g: x(REAL)
            SUCH THAT per t.g: x <= t.v AND sum(per t.g: t.v * x) <= 20000
            MAXIMIZE sum(per t.g, t.v: (1 + t.g % 5) * x)) WHERE g IS NOT NULL ORDER BY g"""
    rows, columns = decidb_cli.execute(sql)
    assert len(rows) == len(values)
    judge_against_oracle(rows, columns, oracle, by_template({"x": "x_{g}"}))


def test_equal_values_in_two_classes_stay_two_instances(decidb_cli, tmp_path):
    """Two classes whose bodies agree are two instances (the oracle's), and the model states them once: they are one
    constraint. Two decisions keep the clause a row rather than a bound folded into one column's box."""
    rows = ((1, "a", "p", 5, 0), (2, "b", "p", 5, 0))
    sql = _query("x(INT), per (): s(INT), per (): u(INT)", "x <= 1 AND per t.g: s + u <= t.b", rows, "MAXIMIZE s")
    model = AnrModel(table_rows(COLUMNS, rows), [Decision("x"), Decision("s", ()), Decision("u", ())])
    assert len(model.instances(clause(le(Var("s") + Var("u"), Col("b")), per=("g",)))) == 2
    assert dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))["num_rows"] == 1


def test_equality_with_two_values_in_a_class_is_infeasible(decidb_cli, scope_solver):
    """`per t.g: x = t.b` over a decision keyed by `g`, with two values of `b` in class 'a':
    two instances that cannot both hold. (The aggregate shape names the contradiction
    before solving; suites/messages/test_infeasible_and_unbounded.py.)"""
    rows = ((1, "a", "p", 1, 0), (2, "a", "q", 2, 0))
    model = AnrModel(table_rows(COLUMNS, rows), [Decision("x", ("g",))])
    solved = model.solve(scope_solver, [clause(eq(X, Col("b")), per=("g",))], MAXIMIZE_X)
    assert solved.status == SolverStatus.INFEASIBLE
    result = decidb_cli.execute_raw(_query("per t.g: x(INT)", "per t.g: x = t.b", rows))
    assert re.search(INFEASIBLE, result.stderr), result.stderr


def test_not_equal_keeps_every_variant(decidb_cli, scope_solver):
    """`per t.g: x <> t.b` with `b` 1 and 2 in class 'a': both values are excluded."""
    rows = ((1, "a", "p", 1, 0), (2, "a", "q", 2, 0))
    decisions = [Decision("x", ("g",), ub=2)]
    clauses = [clause(le(X, 2)), clause(ne(X, Col("b")), per=("g",))]
    sql = _query("per t.g: x(INT)", "x <= 2 AND per t.g: x <> t.b", rows)
    _judged(decidb_cli, scope_solver, sql, table_rows(COLUMNS, rows), decisions, clauses)


def test_a_decision_the_key_fixes_is_one_instance_per_class(decidb_cli, tmp_path):
    """`x` keyed by `g` and `b` one value per class: one row per class (deck p. 39). The
    query-wide `s` keeps the clause a row."""
    rows = ((1, "a", "p", 1, 0), (2, "a", "q", 1, 0), (3, "b", "p", 2, 0))
    sql = _query("per t.g: x(INT), per (): s(INT)", "per t.g: x + s <= t.b", rows)
    assert dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))["num_rows"] == 2


def test_per_empty_over_a_per_row_decision_is_one_instance_per_row(decidb_cli, scope_solver, tmp_path):
    """`per (): x + s <= t.b` with `x` per row: one class, one variant per row (the
    query-wide `s` keeps the clause a row)."""
    rows = ((1, "a", "p", 1, 0), (2, "a", "q", 2, 0), (3, "b", "p", 3, 0))
    sql = _query("x(INT), per (): s(INT)", "per (): x + s <= t.b", rows, select="id, x, s")
    decisions = [Decision("x", PER_ROW), Decision("s", ())]
    clauses = [clause(le(X + Var("s"), Col("b")), per=())]
    _judged(decidb_cli, scope_solver, sql, table_rows(COLUMNS, rows), decisions, clauses)
    assert dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))["num_rows"] == 3


# ---------------------------------------------------------------------------
# What the plan and the diagnosis say about variants
# ---------------------------------------------------------------------------


def _profile(cli, sql: str) -> str:
    result = cli.execute_raw("EXPLAIN ANALYZE " + sql)
    assert result.returncode == 0, result.stderr
    # The box renderer wraps a line at the box's width; join the box's lines back.
    return "".join(line.strip().strip("│").strip() for line in result.stdout.splitlines())


def test_explain_analyze_counts_the_variants(decidb_cli):
    """D71's trap made visible: the inner `per D` reads three values from two depots, and
    F10's class makes two constraints. A plain EXPLAIN runs nothing, so it says neither."""
    text = _profile(decidb_cli, F11_VARYING.sql).replace(" ", "")
    assert "3valuesfrom2classes,oneperdistinct(T.unit,ship)withinaclass" in text, text
    text = _profile(decidb_cli, F10_SPLIT.sql).replace(" ", "")
    assert "pert.g:2constraintsfrom1class,oneperdistinct(t.a)withinaclass" in text, text
    plain = decidb_cli.execute_raw("EXPLAIN " + F11_VARYING.sql)
    assert "within a class" not in plain.stdout


def test_explain_analyze_is_silent_without_variants(decidb_cli):
    """A class whose rows read one value of `b` has one variant: nothing to say."""
    sql = _query("per t.g: x(INT)", "per t.g: x <= t.b", ((1, "a", "p", 3, 0), (2, "a", "q", 3, 0)))
    assert "withinaclass" not in _profile(decidb_cli, sql).replace(" ", "")


def test_diagnose_names_the_variant_it_loosens(decidb_cli):
    """`per t.g: x = t.b` with `b` 2 and 3 in class 'a': the expanded diagnosis loosens one
    variant, labelled by its class and its own value."""
    rows = ((1, "a", "p", 2, 0), (2, "a", "q", 3, 0), (3, "b", "p", 1, 0))
    result = run_diagnose(decidb_cli, _query("per t.g: x(INT)", "per t.g: x = t.b", rows), scope="expanded")
    assert_no_internal_leak(result, "a diagnosed variant")
    findings = [row for row in diagnose_rows(result) if row["clause"] != "NULL"]
    assert [row["applies_to"] for row in findings] == ["(a, 2)"], result.stdout


def test_diagnose_tells_variants_of_one_value_apart(decidb_cli):
    """`per t.g: x <= t.v` with `v` -2 on both rows of class 'a': two variants, one per
    instance of `x`, with the same value -- each is named by the row it reads as well."""
    rows = ((1, "a", "p", -2, 0), (2, "a", "q", -2, 0), (3, "b", "p", 9, 0))
    result = run_diagnose(decidb_cli, _query("x(INT)", "per t.g: x <= t.b", rows), scope="expanded")
    assert_no_internal_leak(result, "two variants of one value")
    findings = [row for row in diagnose_rows(result) if row["clause"] != "NULL"]
    assert sorted(row["applies_to"] for row in findings) == ["(a, -2, 1)", "(a, -2, 2)"], result.stdout


def test_diagnose_names_a_variant_by_the_by_group_it_reads(decidb_cli):
    """`per t.g: x = sum(t.b) by (t.h)` with class 'a' reading the `h` groups 'p' (3) and 'q' (6): two variants that
    differ only by their `by` key, whose value (`q`) the finding names after the class's."""
    rows = ((1, "a", "p", 3, 0), (2, "a", "q", 3, 0), (3, "a", "q", 3, 0), (4, "b", "p", 9, 0))
    sql = _query("per t.g: x(INT)", "per t.g: x = sum(t.b) by (t.h) AND x >= 10", rows)
    result = run_diagnose(decidb_cli, sql, scope="expanded")
    assert_no_internal_leak(result, "a variant of a by group")
    findings = [row for row in diagnose_rows(result) if row["clause"] != "NULL"]
    assert [row["applies_to"] for row in findings] == ["(a, q)"], result.stdout


def test_diagnose_names_a_variant_by_its_frame_timeline_and_position(decidb_cli):
    """`at(previous else 5: t.v) over (t.k within t.p)` per class: each position of the class's one timeline is a
    variant, named by the class's value, the timeline's (`X`) and the position's order key (`3`)."""
    rows = ((1, "g", "X", 1, 5.0), (2, "g", "X", 2, 6.0), (3, "g", "X", 3, 7.0))
    sql = f"""
        SELECT id, y FROM (VALUES {", ".join(str(r) for r in rows)}) t(id, g, p, k, v)
        DECIDE per t.g: y(INT)
        SUCH THAT per t.g: y = at(previous else 5: t.v) over (t.k within t.p)
        MAXIMIZE sum(y)"""
    result = run_diagnose(decidb_cli, sql, scope="expanded")
    assert_no_internal_leak(result, "a variant of a frame")
    findings = [row for row in diagnose_rows(result) if row["clause"] != "NULL"]
    assert [row["applies_to"] for row in findings] == ["(g, X, 3)"], result.stdout
