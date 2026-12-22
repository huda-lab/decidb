"""A message about a clause points at it, and a diagnosis quotes it with its `when c per K:` qualifier.

A refusal of a clause points at the clause in the query (the caret), whatever scope it is written under. Every site
of a diagnosis that quotes a clause goes through `QuoteWrittenClause` / `QuoteEditedClause`
(`decide_source_info.hpp`), which attach the qualifier the clause was written under. One test per site, each failing if
that site points at nothing or quotes the clause bare. A bare `per row:` is never printed (D32), so it is not tested
here.
"""

import csv
import io

import pytest
from testkit.oracle.model import ObjSense, VarType
from testkit.judge.errors import INFEASIBLE
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle

_DATA = "(VALUES (1, true, 'a', 5), (2, true, 'a', 5)) t(id, p, g, cap)"
#: The four shapes of `ScopeQualifier` (`decide_source_provenance.cpp`): a `when` alone, a `per` alone, both and
#: `per ()`. The qualifier is a string by the time a site quotes it (`AttachDecideQualifier`), so one site carries all
#: four shapes and each other site one.
_SCOPES = ["when p:", "per g:", "when p per g:", "per ():"]


def _select(clauses, objective="MAXIMIZE SUM(x)", var="x(INT)"):
    return f"SELECT id, x FROM {_DATA} DECIDE {var} SUCH THAT {clauses} {objective}"


def _diagnosis(cli, sql):
    """The findings of `DIAGNOSE <sql>`, keyed by the clause each names."""
    result = cli.execute_script(".mode csv\n" + f"DIAGNOSE {sql};\n")
    return {row["clause"]: row for row in csv.DictReader(io.StringIO(result.stdout))}, result.stdout + result.stderr


@pytest.mark.parametrize("scope", ["when p per g:"])
def test_product_not_equal_refusal_quotes_the_scope(decidb_cli, scope):
    """`decide_rewrite_notequal_avg.cpp`: the `<>` refusal over a product of decisions points at the clause."""
    decidb_cli.assert_error_at(
        _select(f"x <= 3 AND {scope} x * x <> 2"),
        kind="Not implemented Error",
        at="x * x <> 2",
        word="<> over a product",
    )


@pytest.mark.smoke
def test_drop_label_quotes_the_scope(decidb_cli):
    """`MakeDropEdit`: the clause offered for removal keeps its `when` and `per`."""
    sql = f"""SELECT id, x FROM (VALUES (1, true, 'a'), (2, true, 'a')) t(id, p, g)
        DECIDE x(BOOL) SUCH THAT when p per g: sum(x) <> 1 AND when p per g: sum(x) <> 0 AND
        when p per g: sum(x) <> 2 MINIMIZE SUM(x)"""
    findings, text = _diagnosis(decidb_cli, sql)
    assert findings["when p per g: sum(x) <> 0"]["kind"] == "remove rule", text


def test_loosen_label_and_suggestion_quote_the_scope(decidb_cli):
    """`MakeLoosenEdit`: both the clause and the suggested change carry the scope."""
    findings, text = _diagnosis(decidb_cli, _select("when p per g: sum(x) >= 5", var="x(BOOL)"))
    assert findings["when p per g: sum(x) >= 5"]["repair"] == "when p per g: sum(x) >= 2", text


@pytest.mark.parametrize("scope", _SCOPES)
def test_a_bound_on_one_decision_quotes_the_scope(decidb_cli, scope):
    """The bound on one decision, which folds into its box or stands as a row by its scope, is quoted with it."""
    findings, text = _diagnosis(decidb_cli, _select(f"{scope} x <= -1", var="x(BOOL)"))
    assert findings[f"{scope} x <= -1"]["repair"] == f"{scope} x <= 0", text


def test_virtual_offset_label_and_suggestion_quote_the_scope(decidb_cli):
    """`MakeVirtualOffsetEdit`: a data-backed bound's offset keeps the scope, in the label and the change."""
    sql = f"SELECT id, x FROM {_DATA} DECIDE x(BOOL) SUCH THAT when p: x >= cap MAXIMIZE SUM(x)"
    findings, text = _diagnosis(decidb_cli, sql)
    assert findings["when p: x >= cap"]["repair"] == "when p: x >= cap - 4", text


@pytest.mark.smoke
def test_unreachable_bound_label_quotes_the_scope(decidb_cli):
    """`CollectUnreachableClauses`: the clause named as out of reach keeps its scope."""
    sql = """WITH data AS (SELECT 0 AS g, -1e1000::DOUBLE AS cap, true AS p UNION ALL
        SELECT 0, -1e1000::DOUBLE, true UNION ALL SELECT 1, 3.0, true UNION ALL SELECT 1, 1.0, true)
        SELECT g, x FROM data DECIDE x(INT)
        SUCH THAT x >= 0 AND x <= 6 AND when p per g: min(x) by (g) <= max(cap) by (g) MAXIMIZE SUM(x)"""
    findings, text = _diagnosis(decidb_cli, sql)
    assert findings["when p per g: min(x) by (g) <= -inf"]["repair"] == "when p per g: min(x) by (g) <= <bound>", text


def _solves_as_the_oracle(cli, oracle, name, rows, clauses, bounds, mode="auto"):
    """DeciDB's answer on `rows` ((id, g) pairs; `g` None is NULL) under `clauses`, judged against the oracle over the
    interval `bounds[id]` each `x` takes, which the oracle states itself."""
    values = ", ".join(f"({i}, {'NULL::VARCHAR' if g is None else repr(g)})" for i, g in rows)
    sql = f"SELECT id, x FROM (VALUES {values}) t(id, g) DECIDE x(INT) SUCH THAT {clauses} MAXIMIZE SUM(x)"
    found, columns = cli.execute(f"SET decide_direct_solve = '{mode}'; {sql}")
    oracle.create_model(name)
    for i, _ in rows:
        low, high = bounds[i]
        oracle.add_variable(f"x_{i}", VarType.INTEGER, lb=low, ub=high)
    oracle.set_objective({f"x_{i}": 1.0 for i, _ in rows}, ObjSense.MAXIMIZE)
    result = oracle.solve()
    judge_against_oracle(found, columns, result, by_template({"x": "x_{id}"}))


def test_a_per_bound_no_row_reaches_is_not_checked(decidb_cli, oracle_solver):
    """Every `g` is NULL, so no row is in a class of `per g:` and `per g: x <= -1` writes none. The query solves, `x` at
    its other bound."""
    _solves_as_the_oracle(
        decidb_cli,
        oracle_solver,
        "per_bound_no_row_reaches",
        [(1, None), (2, None)],
        "x <= 4 AND per g: x <= -1",
        {1: (0, 4), 2: (0, 4)},
    )


@pytest.mark.parametrize("mode", ["off", "auto"])
def test_an_easy_extremum_bound_no_row_reaches_is_not_checked(decidb_cli, oracle_solver, mode):
    """The members of `per g: max(x) <= -1` are the rows in a class of `g`: with every `g` NULL it writes none."""
    _solves_as_the_oracle(
        decidb_cli,
        oracle_solver,
        f"easy_extremum_bound_no_row_reaches_{mode}",
        [(1, None), (2, None)],
        "x <= 4 AND per g: max(x) <= -1",
        {1: (0, 4), 2: (0, 4)},
        mode,
    )


def test_a_per_floor_that_lowers_the_domain_lets_the_upper_bound_below_zero_hold(decidb_cli, oracle_solver):
    """`per g: x >= -5` lowers the floor of the decisions of its classes, so `per g: x <= -3` on them holds. The row
    in no class keeps the floor of 0."""
    _solves_as_the_oracle(
        decidb_cli,
        oracle_solver,
        "per_floor_lowers_the_domain",
        [(1, "a"), (2, "a"), (3, None)],
        "x <= 4 AND per g: x >= -5 AND per g: x <= -3",
        {1: (-5, -3), 2: (-5, -3), 3: (0, 4)},
    )


def test_highs_coefficient_refusal_quotes_the_scope(decidb_cli_highs):
    """HiGHS's refusal of a limit it cannot hold points at the clause, under any scope."""
    sql = _select("x >= 0 AND x <= 5 AND when p per g: SUM(x) >= 1e40", var="x(REAL)")
    decidb_cli_highs.assert_error_at(
        sql,
        kind="Not implemented Error",
        at="SUM(x) >= 1e40",
        word="the constraint holds numbers too far apart in size",
        expect_number_range=True,
    )
