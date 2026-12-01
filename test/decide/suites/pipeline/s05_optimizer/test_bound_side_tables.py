"""The reducers a bound reads from the data are computed once per group and joined back to the rows.

`sum(x) by (g) <= sum(cap) by (g)` reads `sum(cap) by (g)` as one column of the source: a grouped aggregate over a read
of the source (a side table), joined to each row by `g` (with `=` for a written column, where a NULL is in no group, and
with IS NOT DISTINCT FROM for a column of a relation, where it is a value), the way DuckDB decorrelates a scalar
subquery. Every case is judged by the language oracle (`testkit/cases/scoped.py`), which states the rule independently:
the solver
path (`off`) and the plan the default mode picks (`auto`, a direct-solve rule where one applies) must reach the oracle's
optimum, and a case a rule takes also runs under `require`. Each case names the branch of the side table it reaches.
"""

import math
import re

import pytest

from suites.direct.oracle_common import run
from suites.language.scope_cases import aligned, scope_solver  # noqa: F401
from testkit.harness.config import Mode
from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle, judge_language
from testkit.oracle.language import CONSTANT, GLOBAL, Abs, AnrModel, Decision, Objective, RelationColumns, Var, clause
from testkit.oracle.language import le, reduce
from testkit.oracle.scoped import Reduce, Scoped, ScopedObjective
from testkit.cases.scoped import ScopedModel
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.errors import assert_error_text
from testkit.oracle.tolerance import ORACLE_GAP, SOLVER

pytestmark = pytest.mark.usefixtures("unforced_solver")

COLUMNS = ("id", "g", "k", "f", "v", "cap", "p")
NAN = float("nan")
# `k` determines `v` and `g` determines `cap`, so a `per k: v` or `per g: cap` reducer holds. Ids 1 and 2 differ in the
# case of `g` and the sign of `f`; ids 3 and 4 share a NaN `f`; ids 5 and 6 have no `g`; ids 7 and 8 differ in `k`.
ROWS = (
    (1, "a", 1, 0.0, 2.0, 3.0, 5.0),
    (2, "A", 1, -0.0, 2.0, 3.0, 4.0),
    (3, "b", 2, NAN, 3.0, 2.0, 3.0),
    (4, "b", 2, NAN, 3.0, 2.0, 2.0),
    (5, None, 3, 1.0, 1.0, 4.0, 6.0),
    (6, None, 3, 1.0, 1.0, 4.0, 1.0),
    (7, "c", 4, 2.0, 4.0, 1.0, 7.0),
    (8, "c", 5, 2.0, 5.0, 3.0, 2.0),
)
RECORDS = [dict(zip(COLUMNS, row)) for row in ROWS]
X = Decision("x", var_type=VarType.BINARY)
MAXIMIZE_P = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", lambda row: {"x": row["p"]}),))


def _literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, str):
        return "'" + value + "'"
    if isinstance(value, float) and math.isnan(value):
        return "CAST('NaN' AS DOUBLE)"
    if isinstance(value, float):
        return f"CAST('{value!r}' AS DOUBLE)"
    return str(value)


VALUES = "(VALUES " + ", ".join("(" + ", ".join(_literal(v) for v in row) + ")" for row in ROWS) + ")"
TABLE = f"{VALUES} t({', '.join(COLUMNS)})"
# `d` is the distinct (g, cap) pairs: a relation whose columns compare NULL as a value, so ids 5 and 6 are one group.
RELATION = (
    f"{TABLE} JOIN (SELECT DISTINCT g AS dg, cap AS dcap FROM {TABLE}) d "
    "ON t.g IS NOT DISTINCT FROM d.dg AND t.cap = d.dcap"
)
# The same rows as a join, so the source is not a chain over one scan (the reader materializes it once).
JOINED = f"{TABLE} JOIN (VALUES (1), (2), (3), (4), (5)) u(k2) ON k = k2"


def _x(row):
    return {"x": 1}


def _const(fn):
    return lambda row: {CONSTANT: fn(row)}


def _sum_x(by):
    return Reduce("sum", _x, by=by)


def _folded_f(row):
    # DuckDB groups -0.0 with 0.0 and one NaN with another; Python's `nan != nan` would not.
    return ("nan",) if math.isnan(row["f"]) else (row["f"] + 0.0,)


def _folded_g(row):
    return (None if row["g"] is None else row["g"].lower(),)


def _capsum_by_k(row):
    return sum(r["cap"] for r in RECORDS if r["k"] == row["k"])


# name -> (source, SUCH THAT ..., clauses, direct solve takes it)
CASES = {
    # A reducer with no `by`: the table has no key, and every row is joined to its one row.
    "no_key": (
        TABLE,
        "sum(x) <= sum(cap) / 3",
        [Scoped((Reduce("sum", _x),), "<=", (Reduce("sum", _const(lambda r: r["cap"] / 3)),), per=GLOBAL)],
        True,
    ),
    # `sum(per k: v)` counts each class of k once: 2 + 3 + 1 + 4 + 5, not the 21 of all rows.
    "count_each_class_once": (
        TABLE,
        "sum(x) <= sum(per k: v) / 2.5",
        [Scoped((Reduce("sum", _x),), "<=", (Reduce("sum", _const(lambda r: r["v"] / 2.5), per=("k",)),), per=GLOBAL)],
        False,
    ),
    "count_each_class_once_by_a_key": (
        TABLE,
        "sum(x) by (g) <= sum(per k: v) by (g) - 1",
        [
            Scoped(
                (_sum_x(("g",)),),
                "<=",
                (Reduce("sum", _const(lambda r: r["v"]), per=("k",), by=("g",)), _const(lambda r: -1)),
            )
        ],
        False,
    ),
    # The clause's `when` keeps ids 1, 2, 5 and 7: the classes 'a', 'A' and 'c' (3 + 3 + 1), and the kept id 5, whose
    # `g` is NULL, is in none. Counting class 'b' too gives 9; counting id 5 gives 11.
    "a_class_count_on_the_clauses_rows": (
        TABLE,
        "when p > 3: sum(x) <= sum(per g: cap) / 2",
        [
            Scoped(
                (Reduce("sum", _x),),
                "<=",
                (Reduce("sum", _const(lambda r: r["cap"] / 2), per=("g",)),),
                per=GLOBAL,
                when=lambda r: r["p"] > 3,
            )
        ],
        False,
    ),
    # A row whose written `per` column is NULL is in no class: ids 5 and 6 are not counted (4 classes, not 5).
    "a_null_class_is_not_counted": (
        TABLE,
        "sum(x) <= sum(per g: 1)",
        [Scoped((Reduce("sum", _x),), "<=", (Reduce("sum", _const(lambda r: 1), per=("g",)),), per=GLOBAL)],
        False,
    ),
    # COUNT(*) has no argument to hold back, so only the aggregate's filter keeps the rows of the clause's `when` out.
    "a_count_of_the_clauses_rows": (
        TABLE,
        "when p > 3: sum(x) by (g) <= count(*) by (g) - 1",
        [
            Scoped(
                (_sum_x(("g",)),),
                "<=",
                (Reduce("sum", _const(lambda r: 1), by=("g",)), _const(lambda r: -1)),
                when=lambda r: r["p"] > 3,
            )
        ],
        True,
    ),
    # A group in which the reducer's own `when` keeps no row has a NULL bound, which skips its instance.
    "a_group_the_reducer_reads_no_row_of": (
        TABLE,
        "sum(x) by (g) <= sum(when v > 3: v) by (g)",
        [
            Scoped(
                (_sum_x(("g",)),),
                "<=",
                (Reduce("sum", _const(lambda r: r["v"]), when=lambda r: r["v"] > 3, by=("g",)),),
            )
        ],
        True,
    ),
    # A row whose written `by` column is NULL is in no group.
    "a_null_key_is_no_group": (
        TABLE,
        "sum(x) by (g) <= sum(cap) by (g) - 2",
        [Scoped((_sum_x(("g",)),), "<=", (Reduce("sum", _const(lambda r: r["cap"]), by=("g",)), _const(lambda r: -2)))],
        True,
    ),
    # 'a' and 'A' are one group under NOCASE: the table is grouped and joined under the collation.
    "a_collated_key": (
        TABLE,
        "sum(x) by (g COLLATE NOCASE) <= sum(cap) by (g COLLATE NOCASE) - 2",
        [
            Scoped(
                (_sum_x(_folded_g),),
                "<=",
                (Reduce("sum", _const(lambda r: r["cap"]), by=_folded_g), _const(lambda r: -2)),
            )
        ],
        True,
    ),
    # 0.0 and -0.0 are one group, and so are two NaNs, in the table and in the join.
    "zero_and_nan_keys": (
        TABLE,
        "sum(x) by (f) <= sum(cap) by (f) - 2",
        [
            Scoped(
                (_sum_x(_folded_f),),
                "<=",
                (Reduce("sum", _const(lambda r: r["cap"]), by=_folded_f), _const(lambda r: -2)),
            )
        ],
        True,
    ),
    # A relation's columns compare NULL as a value: ids 5 and 6 are one group, and the join finds it.
    "a_relation_key_with_a_null": (
        RELATION,
        "sum(x) by (d) <= sum(cap) by (d) / 8",
        [
            Scoped(
                (_sum_x((RelationColumns(("g", "cap")),)),),
                "<=",
                (Reduce("sum", _const(lambda r: r["cap"] / 8), by=(RelationColumns(("g", "cap")),)),),
            )
        ],
        False,
    ),
    # The bound has one value per `k` and a group of `g` holds two (ids 7 and 8): the group's tightest value bounds it,
    # which is a group bound over another bound's column.
    "a_bound_that_reads_another_bound": (
        TABLE,
        "sum(x) by (g) <= sum(cap) by (k) - 1",
        [Scoped((_sum_x(("g",)),), "<=", (_const(lambda r: _capsum_by_k(r) - 1),))],
        False,
    ),
    # The source is a join, which the reader materializes once; every read of it joins the table.
    "a_materialized_source": (
        JOINED,
        "sum(x) by (g) <= sum(cap) by (g) - 2",
        [Scoped((_sum_x(("g",)),), "<=", (Reduce("sum", _const(lambda r: r["cap"]), by=("g",)), _const(lambda r: -2)))],
        True,
    ),
}


def _sql(source, constraints):
    return f"SELECT id, x FROM {source} DECIDE x(BOOL) SUCH THAT {constraints} MAXIMIZE SUM(p * x) ORDER BY id"


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_bound_read_from_the_data_is_the_oracles(decidb_cli, scope_solver, name):
    source, constraints, clauses, direct = CASES[name]
    model = ScopedModel(RECORDS, [X])
    optimum = model.solve(scope_solver, clauses, MAXIMIZE_P)
    for mode in ("off", "auto", "require") if direct else ("off", "auto"):
        rows, columns = run(decidb_cli, _sql(source, constraints), mode)
        result = aligned([dict(zip(columns, row)) for row in rows], model, "id")
        assert model.judge(result, clauses, MAXIMIZE_P) == pytest.approx(optimum), mode


def test_a_bound_over_a_stored_table_is_the_oracles(decidb_cli, scope_solver):
    """A stored source carries its row id past the plan (late materialization): the bound's column is dropped from the
    adapter's outputs as the row id is, and the answer is the oracle's."""
    source, constraints, clauses, _ = CASES["a_null_key_is_no_group"]
    model = ScopedModel(RECORDS, [X])
    optimum = model.solve(scope_solver, clauses, MAXIMIZE_P)
    sql = f"CREATE TEMP TABLE bound_rows AS SELECT * FROM {source}; {_sql('bound_rows', constraints)}"
    for mode in ("off", "require"):
        rows, columns = run(decidb_cli, sql, mode)
        result = aligned([dict(zip(columns, row)) for row in rows], model, "id")
        assert model.judge(result, clauses, MAXIMIZE_P) == pytest.approx(optimum), mode


# The side table's aggregate is a copy of the reducer, whose alias carries its tags; the plan shows none
# (execute_raw fails on an internal tag). The solver path keeps the side table in its plan.
@pytest.mark.parametrize("explain", ["EXPLAIN", "EXPLAIN (FORMAT JSON)"])
def test_a_side_table_shows_no_internal_tag(decidb_cli, explain):
    result = decidb_cli.execute_raw(
        f"SET decide_direct_solve = 'off'; {explain} SELECT id, x FROM {TABLE} DECIDE x(BOOL) "
        "SUCH THAT SUM(x) by (g) <= SUM(cap) by (g) AND SUM(x) <= SUM(per k: v) MAXIMIZE SUM(p * x)"
    )
    assert result.returncode == 0 and "DECIDE" in result.stdout, result.stderr


KEYED_COLUMNS = ("id", "g", "h", "c", "v", "t")
# The key's values differ from the bound's, so a bound read from the key's column gives another answer.
KEYED_ROWS = (
    (1, 5, 7, 1, 5, True),
    (2, 5, 7, 1, 4, True),
    (3, 5, 8, 2, 3, False),
    (4, 6, 8, 2, 2, True),
    (5, 6, 9, 2, 1, True),
)
_SUM_X_WHEN_T = Reduce("sum", _x, by=("g",), when=lambda r: r["t"])
KEYED_CLAUSES = [
    pytest.param(
        "sum(x) by (k.g) <= max(k.c) by (k.h)",
        [Scoped((_sum_x(("g",)),), "<=", (Reduce("max", _const(lambda r: r["c"]), by=("h",)),))],
        id="another-key",
    ),
    # A reducer's `when` leaves row 3 out of the sum.
    pytest.param(
        "sum(when k.t: x) by (k.g) <= k.c",
        [Scoped((_SUM_X_WHEN_T,), "<=", (_const(lambda r: r["c"]),))],
        id="deck-example-7",
    ),
    pytest.param(
        "per k.g: sum(when k.t: x) by (k.g) <= k.c",
        [Scoped((_SUM_X_WHEN_T,), "<=", (_const(lambda r: r["c"]),), per=("g",))],
        id="under-its-per",
    ),
]
MAXIMIZE_V = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", lambda row: {"x": row["v"]}),))


@pytest.mark.parametrize("key_type", ["INT", "VARCHAR", "HUGEINT"])
@pytest.mark.parametrize("clause, clauses", KEYED_CLAUSES)
def test_a_side_tables_value_is_read_past_its_key(decidb_cli, scope_solver, key_type, clause, clauses):
    """A stored source a rule reads directly joins each side table's value, not its key columns: the bound is the value,
    whatever the key's type, on the plan the default mode picks as on the solver path."""
    rows = ", ".join(str(row).replace("True", "true").replace("False", "false") for row in KEYED_ROWS)
    sql = f"""CREATE TEMP TABLE keyed AS SELECT id, CAST(g AS {key_type}) AS g, h, c, v, t
            FROM (VALUES {rows}) r({', '.join(KEYED_COLUMNS)});
        SELECT id, x FROM keyed k DECIDE x(BOOL) SUCH THAT {clause} MAXIMIZE SUM(x * k.v) ORDER BY id"""
    model = ScopedModel([dict(zip(KEYED_COLUMNS, row)) for row in KEYED_ROWS], [X])
    optimum = model.solve(scope_solver, clauses, MAXIMIZE_V)
    for mode in ("off", "auto"):
        rows, columns = run(decidb_cli, sql, mode)
        result = aligned([dict(zip(columns, row)) for row in rows], model, "id")
        assert model.judge(result, clauses, MAXIMIZE_V) == pytest.approx(optimum), mode


#: Each norm as its definition (language/guide.md, `norm(e, p)`) over a column `v`, for DuckDB to evaluate.
NORM_DEFINITIONS = {
    "1": "SUM(ABS(v))",
    "2": "SUM(POWER(v, 2))",
    "'inf'": "MAX(ABS(v))",
    "0": "COUNT(*) FILTER (WHERE v <> 0)",
}


def _judged_box(cli, oracle_solver, sql, bounds, lb=0.0, cap=5000.0, modes=("off", "auto")):
    """`sql` is `x >= lb AND x <= bound AND x <= cap MAXIMIZE sum(x)` over rows with ids 0, 1, ..., one bound each:
    each mode's answer is judged against the oracle's model of it."""
    oracle_solver.create_model("bound_box")
    for i, bound in enumerate(bounds):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=lb, ub=cap)
        oracle_solver.add_constraint({f"x_{i}": 1.0}, "<=", float(bound))
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(bounds))}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    for mode in modes:
        rows, columns = run(cli, sql, mode) if mode else cli.execute(sql)
        judge_against_oracle(rows, columns, result, by_data([(i,) for i in range(len(bounds))], ["x"]))


NORM_BODIES = {
    "INT": (30, 30, 30, 0),
    "DECIMAL(9,2)": (1.5, 2.5, -3.5, 0),
    "DOUBLE": (1.5, 2.5, -3.5, 0),
}


@pytest.mark.parametrize("plus", ["", " + 1"], ids=["bare", "under-a-sum"])
@pytest.mark.parametrize(
    "body, norm",
    [
        # Each norm's definition has another type than the SUM(e) it parses as: what reads it binds to the definition's.
        pytest.param("INT", "2", id="square-of-whole-numbers-is-a-double"),
        pytest.param("INT", "'inf'", id="greatest-whole-number-is-no-hugeint"),
        pytest.param("DECIMAL(9,2)", "2", id="square-of-a-decimal-is-a-double"),
        pytest.param("DECIMAL(9,2)", "'inf'", id="greatest-decimal-keeps-its-width"),
        pytest.param("DOUBLE", "0", id="count-of-doubles-is-whole"),
    ],
)
def test_a_norm_reads_as_its_definition(decidb_cli, duckdb_conn, oracle_solver, body, norm, plus):
    """`norm(e, p)` holds its definition's value in its definition's type, however it is read and on either path."""
    rows = ", ".join(f"({i}, {v})" for i, v in enumerate(NORM_BODIES[body]))
    source = f"(SELECT id, CAST(v AS {body}) AS v FROM (VALUES {rows}) r(id, v)) t"
    sql = f"""SELECT id, x FROM {source}
        DECIDE x(REAL) SUCH THAT x <= norm(t.v, {norm}){plus} AND x <= 5000 MAXIMIZE sum(x) ORDER BY id"""
    (bound,) = duckdb_conn.execute(f"SELECT {NORM_DEFINITIONS[norm]}{plus} FROM {source}").fetchone()
    _judged_box(decidb_cli, oracle_solver, sql, [bound] * len(NORM_BODIES[body]))


NORM_ROWS = "(VALUES (0, 3), (1, -4), (2, 5), (3, 0)) t(id, v)"


@pytest.mark.parametrize(
    "norm",
    [
        pytest.param("1", id="sum-of-sizes"),
        pytest.param("2", id="sum-of-squares"),
        pytest.param("'inf'", id="greatest-size"),
        pytest.param("0", id="count-of-nonzero-rows"),
    ],
)
def test_a_norm_body_holds_a_subquery(decidb_cli, duckdb_conn, oracle_solver, norm):
    """Binding sizes the norm before planning, when a bound subquery cannot be copied: it needs only the body's type."""
    sql = f"""SELECT id, x FROM {NORM_ROWS} DECIDE x(REAL)
        SUCH THAT x <= norm(t.v - (SELECT 1), {norm}) AND x <= 5000 MAXIMIZE sum(x) ORDER BY id"""
    (bound,) = duckdb_conn.execute(
        f"SELECT {NORM_DEFINITIONS[norm]} FROM (SELECT t.v - 1 AS v FROM {NORM_ROWS})"
    ).fetchone()
    _judged_box(decidb_cli, oracle_solver, sql, [bound] * 4)


CAST_ROWS = "(SELECT * FROM (VALUES (0, 'a', 3), (1, 'a', -4), (2, 'b', 5), (3, 'b', 0)) r(id, g, v)) t"


@pytest.mark.parametrize(
    "bound, window",
    [
        pytest.param(
            "CAST(norm(t.v, 2) AS DOUBLE) + 1",
            "CAST(SUM(POWER(v, 2)) OVER () AS DOUBLE) + 1",
            id="a-cast-keeps-the-norm",
        ),
        pytest.param(
            "TRY_CAST(norm(t.v, 2) AS DOUBLE)",
            "TRY_CAST(SUM(POWER(v, 2)) OVER () AS DOUBLE)",
            id="a-try-cast-keeps-the-norm",
        ),
        pytest.param(
            "CAST(sum(t.v + 0.0) by (t.g) AS DOUBLE) + 2",
            "CAST(SUM(v + 0.0) OVER (PARTITION BY g) AS DOUBLE) + 2",
            id="a-cast-keeps-the-by",
        ),
    ],
)
def test_a_cast_that_changes_nothing_keeps_what_its_operand_carries(
    decidb_cli, duckdb_conn, oracle_solver, bound, window
):
    """A cast to the operand's own type binds to the operand: its tags stay, or the norm reads as SUM(e) and the
    reducer as the whole table's. Each row's bound is DuckDB's value of the bound written as a window."""
    sql = f"""SELECT id, x FROM {CAST_ROWS} DECIDE x(REAL)
        SUCH THAT x <= {bound} AND x <= 5000 MAXIMIZE sum(x) ORDER BY id"""
    bounds = [b for (b,) in duckdb_conn.execute(f"SELECT {window} FROM {CAST_ROWS} ORDER BY id").fetchall()]
    _judged_box(decidb_cli, oracle_solver, sql, bounds)


def test_nested_casts_that_change_nothing_print_as_the_outer(decidb_cli):
    """Each cast records its text, and they all bind to the column, which prints as what was written around it."""
    bound = "CAST(CAST(t.w AS DOUBLE) AS DOUBLE)"
    sql = f"""SELECT id, x FROM (VALUES (0, 'a', 1.0::DOUBLE), (1, 'a', 2.0::DOUBLE)) t(id, g, w) DECIDE x(REAL)
        SUCH THAT sum(x) by (t.g) = {bound} MAXIMIZE sum(x)"""
    decidb_cli.assert_error_at(sql, kind="Invalid Input Error", at=bound)


@pytest.mark.parametrize(
    "keys, rows, group",
    [
        pytest.param(
            "t.g",
            "(1, 'a', 1, 1, 2.0), (2, 'a', 1, 1, 1.0), (3, 'b', 1, 1, 5.0), (4, 'b', 1, 2, 4.0)",
            "t.g = 'b'",
            id="one-key-column",
        ),
        pytest.param(
            "t.g, t.h",
            "(1, 'a', 1, 1, 2.0), (2, 'a', 2, 1, 1.0), (3, 'b', 2, 1, 5.0), (4, 'b', 2, 2, 4.0)",
            "t.g = 'b', t.h = 2",
            id="two-key-columns-a-number-bare",
        ),
    ],
)
def test_an_equal_bound_with_two_values_names_its_group_on_every_path(decidb_cli, keys, rows, group):
    """The group the two values differ in is named as the query writes its key (DescribeKeyValues). The solver, the
    rewrite's plan and a direct rule's plan state one text, at the bound: `off` is the solver, `auto` and `require` a
    rule."""
    sql = f"""SELECT id, x FROM (VALUES {rows}) t(id, g, h, cap, score) DECIDE x(BOOL)
        SUCH THAT SUM(x) by ({keys}) = t.cap MAXIMIZE SUM(t.score * x)"""
    for mode in ("off", "auto", "require"):
        decidb_cli.assert_error_at(
            f"SET decide_direct_solve = '{mode}'; {sql}",
            kind="Invalid Input Error",
            at="t.cap",
            word=f"(1 and 2) in the group {group}",
        )


CLASS_BOUND_ROWS = "(VALUES (1, 'a', 1, 3), (2, 'a', 1, 4), (3, 'b', 1, 2), (4, 'b', 2, 5)) t(id, g, h, cap)"


@pytest.mark.parametrize(
    "clause",
    [
        # Class a holds 3 and 4 and class b holds 2: the group of the whole query takes 2 and 4.
        pytest.param("per g: sum(x) = t.cap", id="per-class-whole-query-group"),
        # Class a's rows read 3 and 4 in the group h = 1, where class b reads 2.
        pytest.param("per g: sum(x) by (h) = t.cap", id="per-class-by-group"),
        # The class lies in the `by` group: one group of the key is one class.
        pytest.param("per g: sum(x) by (g, h) = t.cap", id="a-class-within-the-by-key"),
    ],
)
def test_an_equal_bound_under_per_takes_one_value_in_each_by_group(decidb_cli, clause):
    """`per K:` is one instance per class and the groups merge them, so the bound holds one value in each `by` group:
    one check per group raises when it takes two, whatever the classes of K are."""
    sql = f"""SELECT id, x FROM {CLASS_BOUND_ROWS} DECIDE x(INT) SUCH THAT x >= 0 AND x <= 10 AND {clause}
        MAXIMIZE SUM(x)"""
    for mode in ("off", "auto"):
        decidb_cli.assert_error_at(f"SET decide_direct_solve = '{mode}'; {sql}", kind="Invalid Input Error", at="t.cap")


def test_a_serialized_plan_keeps_the_caret_of_an_equal_bound_that_takes_two_values(decidb_cli):
    """The raising call carries the bound's place as its own query location, which the plan's serialized copy keeps."""
    sql = f"""SELECT id, x FROM {CLASS_BOUND_ROWS} DECIDE x(INT) SUCH THAT x >= 0 AND x <= 10 AND sum(x) by (g) = t.cap
        MAXIMIZE SUM(x)"""
    decidb_cli.under(Mode(serializer=True)).assert_error_at(
        f"SET decide_direct_solve = 'off'; {sql}", kind="Invalid Input Error", at="t.cap"
    )


def test_an_equal_bound_in_a_macro_tail_names_its_group_with_no_caret(decidb_cli):
    """A tail a table macro expanded has locations relative to the macro body, not to the query, so the message points
    at no place there: it quotes the bound as it prints."""
    create = (
        "CREATE TEMP MACRO m(c) AS TABLE SELECT id, x FROM (VALUES (1, 'a', 1), (2, 'a', 2)) t(id, g, cap) "
        "DECIDE x(INT) SUCH THAT x <= 9 AND sum(x) by (g) = c MAXIMIZE sum(x)"
    )
    cli = decidb_cli.under(Mode(serializer=False))  # a TEMP MACRO cannot be replayed by the serializer round trip
    for mode in ("off", "auto"):
        message = cli.execute_raw(f"SET decide_direct_solve = '{mode}'; {create}; SELECT * FROM m(cap)").stderr
        assert_error_text(
            message, kind="Invalid Input Error", at="cap", word="takes two values (1 and 2) in the group g = 'a'"
        )
        assert "LINE" not in message, (mode, message)


@pytest.mark.xfail(strict=True, reason="BUG-56: the two values of an = bound print alike at six significant digits")
def test_an_equal_bound_names_two_close_values_as_two_numbers(decidb_cli):
    """2^53 and 2^53 + 2 are two DOUBLEs: the message prints each as a number that reads back to it."""
    low, high = 9007199254740992.0, 9007199254740994.0
    sql = (
        f"SELECT id, x FROM (VALUES (1, 'a', {low:.0f}::DOUBLE), (2, 'a', {high:.0f}::DOUBLE)) t(id, g, cap) "
        "DECIDE x(REAL) SUCH THAT x <= 9 AND sum(x) by (g) = t.cap MAXIMIZE sum(x)"
    )
    message = decidb_cli.execute_raw(f"SET decide_direct_solve = 'off'; {sql}").stderr
    assert_error_text(message, kind="Invalid Input Error", at="t.cap", word="takes two values")
    printed = re.search(r"takes two values \((\S+) and (\S+)\)", message)
    assert printed and sorted(map(float, printed.groups())) == [low, high], message


RULE_BOUND_ROWS = (
    "(VALUES (1, 'a', 'p', 3, 4.0, 1.0), (2, 'a', 'p', 4, 2.0, 2.0), (3, 'a', 'q', 3, 5.0, 1.0), "
    "(4, 'b', 'q', 2, 1.0, 3.0)) t(id, g, h, cap, score, w)"
)


@pytest.mark.parametrize(
    "decide, values",
    [
        # S1 (the ranked prefix): a count limit by group, and one per class (whose group is the whole query).
        pytest.param(
            "x(BOOL) SUCH THAT SUM(x) by (g) = t.cap MAXIMIZE SUM(score * x)",
            "(3 and 4) in the group g = 'a'",
            id="s1-by-group",
        ),
        pytest.param("x(BOOL) SUCH THAT per g: SUM(x) = t.cap MAXIMIZE SUM(score * x)", "(2 and 4)", id="s1-per-class"),
        # R1 (the continuous knapsack): the budget by group, per class, and by group and class.
        pytest.param(
            "x(REAL) SUCH THAT x <= 5 AND SUM(w * x) by (g) = t.cap MAXIMIZE SUM(score * x)",
            "(3 and 4) in the group g = 'a'",
            id="r1-by-group",
        ),
        pytest.param(
            "x(REAL) SUCH THAT x <= 5 AND per g: SUM(w * x) = t.cap MAXIMIZE SUM(score * x)",
            "(2 and 4)",
            id="r1-per-class",
        ),
        pytest.param(
            "x(REAL) SUCH THAT x <= 5 AND per h: SUM(w * x) by (g) = t.cap MAXIMIZE SUM(score * x)",
            "(3 and 4) in the group g = 'a'",
            id="r1-by-group-and-class",
        ),
    ],
)
def test_an_equal_bound_is_checked_before_a_rule_runs(decidb_cli, decide, values):
    """The bound-side rewrite checks an `=` bound before any rule runs, so `require` (a rule takes each of these) states
    what `off` does. R4, N1 and A2 take no `=` bound: their budget, ball and ends are `<=` and `>=`."""
    sql = f"SELECT id, x FROM {RULE_BOUND_ROWS} DECIDE {decide}"
    for mode in ("off", "auto", "require"):
        decidb_cli.assert_error_at(
            f"SET decide_direct_solve = '{mode}'; {sql}",
            kind="Invalid Input Error",
            at="t.cap",
            word=f"takes two values {values}",
        )


def test_an_equal_bound_of_one_value_in_each_class_is_the_oracles(decidb_cli, scope_solver):
    """`per g: sum(x) = cap` with the one cap of each class holds in every class at once: the oracle's optimum."""
    records = [
        {"id": 1, "g": "a", "cap": 3.0, "p": 5.0},
        {"id": 2, "g": "a", "cap": 3.0, "p": 4.0},
        {"id": 3, "g": "b", "cap": 3.0, "p": 3.0},
        {"id": 4, "g": "b", "cap": 3.0, "p": 2.0},
    ]
    clauses = [Scoped((Reduce("sum", _x),), "=", (_const(lambda r: r["cap"]),), per=("g",))]
    model = ScopedModel(records, [X])
    optimum = model.solve(scope_solver, clauses, MAXIMIZE_P)
    rows = ", ".join(f"({r['id']}, '{r['g']}', {int(r['cap'])}, {int(r['p'])})" for r in records)
    source = f"(VALUES {rows}) t(id, g, cap, p)"
    sql = f"SELECT id, x FROM {source} DECIDE x(BOOL) SUCH THAT per g: sum(x) = cap MAXIMIZE SUM(p * x) ORDER BY id"
    for mode in ("off", "auto"):
        rows, columns = run(decidb_cli, sql, mode)
        result = aligned([dict(zip(columns, row)) for row in rows], model, "id")
        assert model.judge(result, clauses, MAXIMIZE_P) == pytest.approx(optimum), mode


@pytest.mark.parametrize("macro", ["a", "max(a)"], ids=["a-scalar-macro", "an-aggregate-macro"])
def test_a_macro_named_sum_does_not_capture_a_norm(decidb_cli, duckdb_conn, oracle_solver, macro):
    """A norm is DECIDE syntax. Its marker parses as SUM(e), so a macro by that name took it: a scalar one raised
    INTERNAL, and an aggregate one read max(v)'s bits as a DOUBLE."""
    sql = f"""ATTACH ':memory:' AS scratch (READ_ONLY false); USE scratch; CREATE MACRO sum(a) AS {macro};
        SELECT id, x FROM {NORM_ROWS} DECIDE x(REAL) SUCH THAT x <= norm(t.v, 2) AND x <= 5000
        MAXIMIZE system.main.sum(x) ORDER BY id"""
    (bound,) = duckdb_conn.execute(f"SELECT {NORM_DEFINITIONS['2']} FROM {NORM_ROWS}").fetchone()
    _judged_box(decidb_cli, oracle_solver, sql, [bound] * 4, modes=(None,))


RESCAN_SETUP = """SET threads=1; SET memory_limit='32MB';
    CREATE TEMP TABLE w AS SELECT i AS id, i % 4 AS g, i % 5 AS h, i % 2 AS k, i % 3 + 1 AS c, i + 1 AS v
    FROM range(200000) t(i); SET decide_direct_solve='require';"""


#: `w`'s rows with each side table's value on them, as DuckDB computes it: the bounds the oracle's instances read.
RESCAN_ROWS = """SELECT i % 4 AS g, i + 1 AS v, MAX(i % 3 + 1) OVER (PARTITION BY i % 5) AS by_h,
    MAX(i % 3 + 1) OVER (PARTITION BY i % 2) AS by_k, MAX(i % 3 + 1) OVER (PARTITION BY i % 4) AS by_g
    FROM range(200000) t(i) ORDER BY i"""


def _rescan_s1(oracle, rows):
    """`sum(x) by (g) <= max(c) by (h) AND sum(x) by (g) <= max(c) by (k)` over BOOL x: one instance per group of `g`
    and value its rows read (instances alike are one row)."""
    members = {}
    for i, (g, *_rest) in enumerate(rows):
        oracle.add_variable(f"x_{i}", VarType.BINARY)
        members.setdefault(g, []).append(f"x_{i}")
    for g, bound in sorted({(g, b) for g, _, by_h, by_k, _ in rows for b in (by_h, by_k)}):
        oracle.add_constraint({x: 1.0 for x in members[g]}, "<=", float(bound))


def _rescan_a1(oracle, rows):
    """`x <= 10 AND x <= max(c) by (g)` over REAL x: one instance per row."""
    for i, (_, _, _, _, by_g) in enumerate(rows):
        oracle.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        oracle.add_constraint({f"x_{i}": 1.0}, "<=", float(by_g))


@pytest.mark.parametrize(
    "rule, query, build",
    [
        pytest.param(
            "S1",
            "DECIDE x(BOOL) SUCH THAT sum(x) by (g) <= max(c) by (h) AND sum(x) by (g) <= max(c) by (k) MAXIMIZE sum(x * v)",
            _rescan_s1,
            id="two-side-tables-under-s1",
        ),
        pytest.param(
            "A1", "DECIDE x(REAL) SUCH THAT x <= 10 AND x <= max(c) by (g) MAXIMIZE sum(x * v)", _rescan_a1, id="a1"
        ),
    ],
)
def test_a_side_tables_value_is_read_on_the_rescan_route(decidb_cli, duckdb_conn, oracle_solver, rule, query, build):
    """200000 rows pass the copy budget, so a rule scans its source again and joins each side table to it: its value is
    read past the source's columns, table by table (TakeRecomputedSource). `require` holds the rule to the query. The
    total it prints is the oracle's optimum."""
    source = f"SELECT v, x FROM w {query}"
    plan = decidb_cli.execute_raw(f"{RESCAN_SETUP} EXPLAIN {source}")
    assert rule in plan.stdout and "direct_source" not in plan.stdout, plan.stdout
    rows, _ = decidb_cli.execute(f"{RESCAN_SETUP} SELECT sum(x * v) FROM ({source})")
    data = duckdb_conn.execute(RESCAN_ROWS).fetchall()
    oracle_solver.create_model("rescan_route")
    build(oracle_solver, data)
    oracle_solver.set_objective({f"x_{i}": float(v) for i, (_, v, *_rest) in enumerate(data)}, ObjSense.MAXIMIZE)
    expected = oracle_solver.solve()
    assert expected.status == SolverStatus.OPTIMAL
    assert float(rows[0][0]) == pytest.approx(expected.objective_value, abs=SOLVER * abs(expected.objective_value))


@pytest.mark.parametrize(
    "bound, window",
    [
        pytest.param("sum(q := sum(t.v + 0.0) by (t.g))", "SUM(v + 0.0) OVER (PARTITION BY g)", id="a-reducers-by"),
        pytest.param("sum(q := at(next else 0: t.v) over (t.id))", "LEAD(v, 1, 0) OVER (ORDER BY id)", id="a-frame"),
    ],
)
def test_an_argument_name_changes_nothing(decidb_cli, duckdb_conn, oracle_solver, bound, window):
    """SQL accepts `sum(q := v)`, and the name means nothing to the aggregate, so the child keeps what it carries. The
    bound is DuckDB's sum of the child written as a window."""
    sql = f"""SELECT id, x FROM {CAST_ROWS} DECIDE x(REAL)
        SUCH THAT x >= -50 AND x <= {bound} MAXIMIZE sum(x) ORDER BY id"""
    (total,) = duckdb_conn.execute(f"SELECT SUM(w) FROM (SELECT {window} AS w FROM {CAST_ROWS})").fetchone()
    _judged_box(decidb_cli, oracle_solver, sql, [total] * 4, lb=-50.0, cap=float("inf"))


def test_a_cast_under_a_reducer_prints_as_written(decidb_cli):
    """A reducer binds its argument directly, not through ExpressionBinder::Bind, and the outer cast's text wins there
    too. The bound is 2.5, so the tightest repair adds 997.5 to reach row 2's 1000."""
    bound = "sum(CAST(CAST(t.w AS DOUBLE) AS DOUBLE))"
    rows, columns = decidb_cli.execute(
        f"""SELECT clause, suggested_change FROM (DIAGNOSE SELECT id, x
            FROM (VALUES (1, 1.0::DOUBLE, 0), (2, 1.5::DOUBLE, 1)) t(id, w, v) DECIDE x(REAL)
            SUCH THAT x <= {bound} AND x >= t.v * 1000 MAXIMIZE sum(x)) LIMIT 1"""
    )
    assert rows[0] == (f"x <= {bound}", f"x <= {bound} + 997.5"), rows


@pytest.mark.parametrize(
    "sql, expected",
    [
        pytest.param(
            """SELECT d AS "__source_fragment_99999999999999999999__" FROM (VALUES (1.5)) t(d)""",
            1.5,
            id="too-long-for-a-tag",
        ),
        pytest.param(
            """SELECT ({'e__source_fragment_1__': d, 'd__source_fragment_1__': e})."e__source_fragment_1__"
            FROM (VALUES (1.0, 2.0)) t(d, e)""",
            1.0,
            id="a-struct-key",
        ),
    ],
)
def test_outside_decide_an_alias_is_only_a_name(decidb_cli, sql, expected):
    """DECIDE's tags live in aliases, but plain SQL binds with no DECIDE binder: the same text there is a name."""
    assert decidb_cli.execute(sql)[0][0][0] == pytest.approx(expected)


def test_a_norm_of_a_decision_holds_a_subquery(decidb_cli, scope_solver):
    """`norm(x - (SELECT 1), 1)` is `SUM(ABS(x - 1))`, which the language oracle states."""
    sql = f"""SELECT id, x FROM {NORM_ROWS} DECIDE x(REAL)
        SUCH THAT x <= 10 MINIMIZE norm(x - (SELECT 1), 1) ORDER BY id"""
    x = Var("x")
    model = AnrModel([{"id": i} for i in range(4)], [Decision("x", var_type=VarType.CONTINUOUS)])
    clauses = [clause(le(x, 10))]
    objective = Objective(ObjSense.MINIMIZE, reduce("sum", Abs(x - 1)))
    expected = model.solve(scope_solver, clauses, objective)
    assert expected.status == SolverStatus.OPTIMAL
    for mode in ("off", "auto"):
        rows, columns = run(decidb_cli, sql, mode)
        reached = judge_language(model, [dict(zip(columns, row)) for row in rows], clauses, objective)
        assert reached == pytest.approx(expected.objective, abs=ORACLE_GAP), mode


# Group a holds a NaN `c`, read as a DOUBLE column `d` or cast where the bound reads it.
NAN_BOUND_ROWS = (
    "(SELECT id, s, c, c::DOUBLE AS d, score, w FROM (VALUES (1, 'a', 'nan', 4.0, 1.0), (2, 'a', 'nan', 2.0, 2.0), "
    "(3, 'b', '1', 3.0, 1.0)) v(id, s, c, score, w)) t"
)


def _value_checks(cli, source, decide):
    """The names of the invalid-value checks in the direct-solve plan of `decide`, by role (0 a coefficient, 1 a
    bound): what `__internal_decide_invalid_value` raises with."""
    sql = f"SET decide_direct_solve = 'require'; EXPLAIN (FORMAT JSON) SELECT id, x FROM {source} DECIDE {decide}"
    out = cli.execute_raw(sql).stdout
    assert '"Direct solve rule": "R1_CONTINUOUS_KNAPSACK"' in out, out
    return re.findall(r"__internal_decide_invalid_value\((\d), '([^']*)'\)", out)


def _bound_checks(cli, column_type, clause):
    """The names of the bound NaN checks in R1's plan of `clause` over a column `cap` of `column_type`."""
    source = (
        f"(SELECT id, s, cap::{column_type} AS cap, score, w FROM (VALUES (1, 'a', 1, 4.0, 1.0), "
        "(2, 'a', 1, 2.0, 2.0), (3, 'b', 1, 3.0, 1.0)) v(id, s, cap, score, w)) t"
    )
    checks = _value_checks(cli, source, f"x(REAL) SUCH THAT x >= 0 AND x <= 5 AND {clause} MAXIMIZE SUM(score * x)")
    return [name for role, name in checks if role == "1"]


@pytest.mark.parametrize(
    "column_type, bound, checked",
    [
        # CanBeNan: an exact column, which the comparison casts to DOUBLE, holds no NaN.
        ("INTEGER", "t.cap", False),
        ("DECIMAL(15,2)", "t.cap", False),
        # A cast of a FLOAT reads through to the exact column under it.
        ("INTEGER", "t.cap::FLOAT", False),
        ("DOUBLE", "t.cap", True),
        ("DOUBLE", "t.cap::FLOAT", True),
        # A cast of a value that is not a number can be NaN: 'nan'::DOUBLE is.
        ("INTEGER", "t.cap::VARCHAR::DOUBLE", True),
    ],
)
def test_a_bound_that_cannot_be_nan_has_no_nan_check(decidb_cli, column_type, bound, checked):
    assert _bound_checks(decidb_cli, column_type, f"SUM(w * x) by (s) = {bound}") == ([bound] if checked else [])


# The clause shapes whose bound check another branch decides: `per s:` wraps the bound in a CASE (InClassOnly), and a
# bound on each row is checked by R1 itself (LayoutRawValues).
BOUND_SHAPES = {"per-class": "per s: SUM(w * x) = {}", "row-wise": "x <= {} AND SUM(w * x) <= 3"}


@pytest.mark.parametrize("column_type, checked", [("INTEGER", False), ("DOUBLE", True)])
@pytest.mark.parametrize("shape", sorted(BOUND_SHAPES))
def test_a_bound_of_an_exact_type_has_no_nan_check_in_any_shape(decidb_cli, shape, column_type, checked):
    clause = BOUND_SHAPES[shape].format("t.cap")
    assert _bound_checks(decidb_cli, column_type, clause) == (["t.cap"] if checked else [])


def test_a_coefficient_of_an_exact_type_cast_to_float_keeps_its_check(decidb_cli):
    """A coefficient refuses an infinity too, which the largest UHUGEINT is as a FLOAT: its check stays (NanCheck reads
    through casts for a bound only)."""
    source = "(SELECT id, cap::UHUGEINT AS cap, s FROM (VALUES (1, 1, 'a'), (2, 2, 'b')) v(id, cap, s)) t"
    decide = "x(REAL) SUCH THAT x <= 5 AND SUM(x) <= 4 MAXIMIZE SUM(x * sum(t.cap::FLOAT) by (t.s))"
    assert ("0", "t.cap") in _value_checks(decidb_cli, source, decide)


@pytest.mark.parametrize(
    "bound, clause",
    [
        ("t.d", "SUM(w * x) by (s) = {}"),
        ("t.c::DOUBLE", "SUM(w * x) by (s) = {}"),
        ("t.d", BOUND_SHAPES["per-class"]),
        ("t.d", BOUND_SHAPES["row-wise"]),
    ],
)
def test_a_nan_bound_is_named_on_every_path(decidb_cli, bound, clause):
    """A DOUBLE bound and a cast of a VARCHAR to one hold a NaN, which every path raises as the bound's."""
    sql = f"""SELECT id, x FROM {NAN_BOUND_ROWS} DECIDE x(REAL)
        SUCH THAT x >= 0 AND x <= 5 AND {clause.format(bound)} MAXIMIZE SUM(score * x)"""
    for mode in ("off", "auto", "require"):
        decidb_cli.assert_error_at(
            f"SET decide_direct_solve = '{mode}'; {sql}",
            kind="Invalid Input Error",
            at=bound,
            word=f"the bound '{bound}' is NaN on some rows",
        )
