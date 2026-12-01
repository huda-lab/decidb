"""Nested reducers in the engine (language/guide.md §5.5; D79-D81).

A reducer nests in another to any depth, with `when`, `per` and `by` at every level. A
nested reducer reads, at the row it stands for, the rows its path keeps -- the clause's
`when` and every enclosing reducer's -- grouped by its path key: every enclosing `by` key
and its own. Every reducer of a nest is a helper decision keyed by that path, defined
once per group, and read by the reducers around it. Every phase-2 fixture of
``suites/language/cases.py`` runs through DeciDB on both solvers and is judged by ``testkit/oracle/language.py``,
which reads no SQL; a grid of nests at depth 2 and 3 is judged cell by cell; F1's model
is pinned; and the refusals of D80 are named.

Cites: guide §5.5, D5, D67, D68, D70, D79, D80, D81, D83, D87, D88, D89.
"""

import re
import itertools

import pytest

from suites.language.cases import CASES, F1_COLUMNS, F1_DATA, F1_MAX, F1_SUM
from testkit.oracle.language import (
    GLOBAL,
    PER_ROW,
    Abs,
    AnrModel,
    Col,
    Decision,
    Objective,
    Var,
    clause,
    eq,
    ge,
    le,
    reduce,
)
from testkit.harness.output import assert_no_internal_leak
from suites.language.scope_cases import (
    answer,
    dump_counts,
    scope_solver,
    table,
    table_rows,
    on_highs_too,
)  # noqa: F401 -- fixture
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.answer import judge_against_oracle, judge_language, judge_rows
from testkit.judge.alignment import by_data
from testkit.harness.config import Mode, Native
from testkit.oracle.tolerance import ORACLE_GAP, SOLVER
from testkit.judge.errors import INFEASIBLE

X = Var("x")
MAXIMIZE_X = Objective(ObjSense.MAXIMIZE, reduce("sum", X))
BOTH_SOLVERS = pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi", "decidb_cli_highs"], indirect=["mode_cli"])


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
# The phase-2 fixtures, judged by the oracle, on both solvers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", _named(c for c in CASES if c.phase == 2))
def test_the_engine_answers_each_fixture(scope_solver, decidb_cli, case):
    """F1 (both inner reducers), F14, F16, F16_small, count(e) over a NULL, and an empty
    group inside a nest (D68): the oracle's optimum, or the error the data raises."""
    result = decidb_cli.execute_raw(case.sql)
    assert_no_internal_leak(result, case.name)
    if case.error:
        case.assert_raised(result.stderr)
        return
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    model = case.model()
    reached = judge_language(model, answer(decidb_cli, case.sql), case.clauses, case.objective)
    expected = model.solve(scope_solver, case.clauses, case.objective)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    assert reached == pytest.approx(expected.objective, abs=SOLVER)


@pytest.mark.parametrize("case", _named([F1_MAX, F1_SUM]))
def test_the_answer_does_not_depend_on_how_many_rows_the_descent_reads_at_once(scope_solver, decidb_cli, case):
    """The descent reads the input in chunks; read one row at a time, F1's rows that its `when` drops reach none of the
    keys below it, so a window reads no key (DecideDescent::KeyReads::Reset of a window that held nothing), and the
    answer is the optimum of the oracle's model all the same."""
    model = case.model()
    reached = judge_language(
        model, answer(decidb_cli, "SET decide_debug = 'chunk=1'; " + case.sql), case.clauses, case.objective
    )
    expected = model.solve(scope_solver, case.clauses, case.objective).objective
    assert reached == pytest.approx(expected, abs=SOLVER)


@pytest.mark.parametrize(
    "case, counts, rows",
    [
        pytest.param(
            F1_SUM,
            {"num_vars": 6, "num_rows": 3},
            [
                "row 0: sense=< rhs=22.5 nnz=2 | 0:1 1:1",
                "row 1: sense=< rhs=48.5 nnz=3 | 2:1 4:1 5:1",
                "row 2: sense=< rhs=37.5 nnz=3 | 2:1 4:1 5:1",
            ],
            id="F1_sum",
        ),
        pytest.param(
            F1_MAX,
            {"num_vars": 8, "num_rows": 7},
            [
                "row 0: sense=> rhs=0 nnz=2 | 0:-1 6:1",
                "row 1: sense=> rhs=0 nnz=2 | 1:-1 6:1",
                "row 2: sense=> rhs=0 nnz=2 | 4:-1 7:1",
                "row 3: sense=> rhs=0 nnz=2 | 5:-1 7:1",
                "row 4: sense=< rhs=22.5 nnz=1 | 6:1",
                "row 5: sense=< rhs=48.5 nnz=2 | 2:1 7:1",
                "row 6: sense=< rhs=37.5 nnz=2 | 2:1 7:1",
            ],
            id="F1_max",
        ),
    ],
)
def test_the_running_example_is_a_helper_per_path_group(decidb_cli, tmp_path, case, counts, rows):
    """F1 is the deck's model (pp. 111-119). Each region's sum is written into the three
    clause rows that read it -- East once, West twice -- as each costs no more nonzeros there
    than defined (D89), the bound a row on it rather than its box. For F1_sum the inner sums
    are written into the regions in turn: the six shipments and three rows (p. 119). For
    F1_max the inner MAX of c1 and of c4, two members each, keep their columns and an
    envelope row per member; c2's one member is the MAX (p. 112), and the group `when t.p`
    leaves empty, c3, has no value and no column: eight columns, four envelope rows and the
    three clause rows (p. 115)."""
    dump = decidb_cli.under(Mode(native=Native.OFF)).dump_model(case.sql, tmp_path / "f1.dump")
    assert dump_counts(dump) == counts
    assert [line for line in dump.splitlines() if line.startswith("row ")] == rows, dump
    # A MAX pushed down needs only its envelope: no indicator, no Big-M (D79).
    assert "bin=1" not in dump, dump


def test_a_nested_extremum_under_a_max_takes_its_push(scope_solver, tmp_path, decidb_cli):
    """D79: a MIN or MAX does not decrease when a member grows, so it passes its push on, as
    a SUM does. Minimizing the largest region total pushes each customer's MAX down, which
    its envelope alone holds: an LP of nine columns -- the six shipments, c1's and c4's MAX
    and the regions' -- and seven rows -- the total, four envelope rows and one per region
    --, and no bound above the shipments is needed. The optimum, worked by hand: East reads
    c1's 20, West c2's 10 plus c4's 25, so 35."""
    sql = f"""
        SELECT tid, ship {table('t', F1_COLUMNS, F1_DATA)}
        DECIDE ship(REAL)
        SUCH THAT ship >= t.d AND sum(ship) >= 150
        MINIMIZE max(per t.rid: sum(when t.p per t.cid: max(ship) by (t.cid)) by (t.rid))
        ORDER BY tid"""
    ship = Var("ship")
    clauses = [clause(ge(ship, Col("d"))), clause(ge(reduce("sum", ship), 150), per=())]
    regions = reduce("sum", reduce("max", ship, by=("cid",)), when=lambda r: r["p"], per=("cid",), by=("rid",))
    objective = Objective(ObjSense.MINIMIZE, reduce("max", regions, per=("rid",)))
    model = AnrModel(table_rows(F1_COLUMNS, F1_DATA), [Decision("ship", var_type=VarType.CONTINUOUS)])
    expected = model.solve(scope_solver, clauses, objective)
    assert expected.objective == pytest.approx(35)
    result = decidb_cli.execute_raw(sql)
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    assert judge_language(model, answer(decidb_cli, sql), clauses, objective) == pytest.approx(
        expected.objective, abs=SOLVER
    )
    dump = decidb_cli.under(Mode(native=Native.OFF)).dump_model(sql, tmp_path / "m.dump")
    assert dump_counts(dump) == {"num_vars": 9, "num_rows": 7}
    assert "bin=1" not in dump, dump


# ---------------------------------------------------------------------------
# The grid: depth 2 and depth 3, every level's kind and scope
# ---------------------------------------------------------------------------

#: Two groups of g, two of h crossing them, two of k: every (g, h, k) group a row the
#: condition keeps (rows 3 and 8 it drops), a per-row bound v and a per-g cap.
COLUMNS = ("id", "g", "h", "k", "c", "v", "cap")
ROWS = (
    (1, "a", "p", "m", True, 6, 12),
    (2, "a", "p", "n", True, 4, 12),
    (3, "a", "q", "m", False, 5, 12),
    (4, "a", "q", "m", True, 3, 12),
    (5, "b", "p", "m", True, 7, 9),
    (6, "b", "p", "n", True, 2, 9),
    (7, "b", "q", "n", True, 6, 9),
    (8, "b", "q", "n", False, 4, 9),
)
C = lambda r: r["c"]  # noqa: E731
KINDS = ("sum", "avg", "min", "max")
#: A level's own scope: SQL prefix of its argument -> (when, per), `{key}` its `per` key.
SCOPES = {
    "": (None, PER_ROW),
    "when t.c: ": (C, PER_ROW),
    "per t.{key}: ": (None, "{key}"),
    "when t.c per t.{key}: ": (C, "{key}"),
}
DECISIONS = {"x(INT)": Decision("x"), "per t.h: x(INT)": Decision("x", ("h",))}


def _level(kind, scope, key, operand, by):
    """One reducer of a nest, as SQL and as the oracle states it."""
    when, per = SCOPES[scope]
    sql_scope = scope.format(key=key)
    sql = f"{kind}({sql_scope}{operand[0]}) by ({', '.join('t.' + b for b in by)})"
    return sql, reduce(kind, operand[1], when=when, per=(key,) if per == "{key}" else per, by=by)


def _depth2(outer, outer_scope, inner, inner_scope):
    nest = _level(inner, inner_scope, "k", ("x", X), ("g", "h"))
    return _level(outer, outer_scope, "h", nest, ("g",))


def _depth3(outer, outer_scope, middle, middle_scope, inner, inner_scope):
    nest = _level(inner, inner_scope, "id", ("x", X), ("g", "h", "k"))
    nest = _level(middle, middle_scope, "k", nest, ("g", "h"))
    return _level(outer, outer_scope, "h", nest, ("g",))


W, P, WP, K = "when t.c: ", "per t.{key}: ", "when t.c per t.{key}: ", "per t.h: x(INT)"

#: Depth 2, a strength-2 orthogonal array over (declaration, outer kind, outer scope, inner kind, inner scope): every
#: pair of kinds once, and every pair of values of any two axes. The bound `t.cap` varies per row, so every cell takes
#: the value-link path; the kinds pick SUM/AVG flattening, an extremum inside a sum, a sum inside a MIN that needs its
#: closing side, or an extremum in an extremum, and an inner MIN/MAX under a `when`, or keyed under a `per`, is written
#: in partly.
DEPTH_2 = [
    ("x(INT)", "sum", "", "sum", ""),
    (K, "sum", W, "avg", P),
    (K, "sum", P, "min", WP),
    ("x(INT)", "sum", WP, "max", W),
    (K, "avg", W, "sum", W),
    ("x(INT)", "avg", "", "avg", WP),
    ("x(INT)", "avg", WP, "min", P),
    (K, "avg", P, "max", ""),
    ("x(INT)", "min", P, "sum", P),
    (K, "min", WP, "avg", ""),
    (K, "min", "", "min", W),
    ("x(INT)", "min", W, "max", WP),
    (K, "max", WP, "sum", WP),
    ("x(INT)", "max", P, "avg", W),
    ("x(INT)", "max", W, "min", ""),
    (K, "max", "", "max", P),
]
#: Depth 3, (outer, outer scope, middle, middle scope, inner, inner scope): every middle kind with every middle scope,
#: the two-valued axes balanced pairwise; the first cell is the three-level inline chain.
DEPTH_3 = [
    ("sum", "", "sum", "", "sum", ""),
    ("max", "", "sum", W, "sum", W),
    ("sum", P, "sum", P, "max", ""),
    ("max", P, "sum", WP, "max", W),
    ("max", "", "avg", "", "max", ""),
    ("sum", "", "avg", W, "max", W),
    ("max", P, "avg", P, "sum", ""),
    ("sum", P, "avg", WP, "sum", W),
    ("sum", P, "min", "", "sum", W),
    ("max", P, "min", W, "sum", ""),
    ("sum", "", "min", P, "max", W),
    ("max", "", "min", WP, "max", ""),
    ("max", P, "max", "", "max", W),
    ("sum", P, "max", W, "max", ""),
    ("max", "", "max", P, "sum", W),
    ("sum", "", "max", WP, "sum", ""),
]


def _cells():
    for declaration, outer, outer_scope, inner, inner_scope in DEPTH_2:
        label = f"2|{declaration}|{outer}:{outer_scope}|{inner}:{inner_scope}".replace(" ", "_")
        yield pytest.param(declaration, _depth2(outer, outer_scope, inner, inner_scope), id=label)
    for outer, outer_scope, middle, middle_scope, inner, inner_scope in DEPTH_3:
        label = f"3|{outer}:{outer_scope}|{middle}:{middle_scope}|{inner}:{inner_scope}".replace(" ", "_")
        yield pytest.param("x(INT)", _depth3(outer, outer_scope, middle, middle_scope, inner, inner_scope), id=label)


@pytest.mark.parametrize("declaration, nest", list(_cells()))
def test_grid_cell(decidb_cli, scope_solver, declaration, nest):
    """`per t.g: <nest> <= t.cap`: the oracle's optimum -- never a refusal, never a wrong answer, never an internal
    error. The data raises no error in any cell."""
    nest_sql, nest_oracle = nest
    sql = f"""
        SELECT id, x {table('t', COLUMNS, ROWS)}
        DECIDE {declaration}
        SUCH THAT x <= t.v AND per t.g: {nest_sql} <= t.cap
        MAXIMIZE SUM(x)
        ORDER BY id"""
    clauses = [clause(le(X, Col("v"))), clause(le(nest_oracle, Col("cap")), per=("g",))]
    model = AnrModel(table_rows(COLUMNS, ROWS), [DECISIONS[declaration]])
    expected = model.solve(scope_solver, clauses, MAXIMIZE_X)
    result = decidb_cli.execute_raw(sql)
    assert_no_internal_leak(result, f"grid cell {nest_sql}")
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    assert judge_language(model, answer(decidb_cli, sql), clauses, MAXIMIZE_X) == pytest.approx(
        expected.objective, abs=ORACLE_GAP
    )


def _data_cells():
    """A reducer over data alone inside one over decisions. The inner reducer is DuckDB's own
    aggregate (`MakeReducerColumn`), with no branch on its kind, so the cells pair the axes that
    have one: each outer kind and scope, each inner scope, and `count`, which takes no scope.
    The inner's own `by (t.h)` is under the outer `by (t.g)`, so its path key is `(t.g, t.h)`,
    and the outer `when` keeps the rows it reads."""
    when, per, when_per = "when t.c: ", "per t.{key}: ", "when t.c per t.{key}: "
    cells = [
        ("sum", "", "sum", ""),
        ("avg", "", "avg", when),
        ("min", "", "min", per),
        ("max", "", "max", when_per),
        ("sum", when, "avg", ""),
        ("avg", per, "min", ""),
        ("min", when_per, "max", ""),
        ("max", when, "sum", when),
        ("min", "", "count", ""),
    ]
    for outer, outer_scope, inner, inner_scope in cells:
        data = _level(inner, inner_scope, "k", ("t.v", Col("v")), ("h",))
        nest = _level(outer, outer_scope, "h", (f"x - {data[0]}", X - data[1]), ("g",))
        yield pytest.param(nest, id=f"{outer}:{outer_scope}|{inner}:{inner_scope}".replace(" ", "_"))


@pytest.mark.parametrize("nest", list(_data_cells()))
def test_a_data_reducer_inside_a_nest(decidb_cli, scope_solver, nest):
    """A reducer over data alone inside one over decisions is a value of its path's group,
    computed as a bound's is (language/guide.md §5.5): `per t.g: <nest> <= 0`, judged by
    the oracle."""
    nest_sql, nest_oracle = nest
    sql = f"""
        SELECT id, x {table('t', COLUMNS, ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND per t.g: {nest_sql} <= 0
        MAXIMIZE SUM(x)
        ORDER BY id"""
    clauses = [clause(le(X, Col("v"))), clause(le(nest_oracle, 0), per=("g",))]
    model = AnrModel(table_rows(COLUMNS, ROWS), [Decision("x")])
    expected = model.solve(scope_solver, clauses, MAXIMIZE_X)
    result = decidb_cli.execute_raw(sql)
    assert_no_internal_leak(result, f"data nest {nest_sql}")
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    assert judge_language(model, answer(decidb_cli, sql), clauses, MAXIMIZE_X) == pytest.approx(
        expected.objective, abs=ORACLE_GAP
    )


ROW_CLAUSE_COLUMNS = ("id", "h", "wv", "cap")
ROW_CLAUSE_ROWS = ((1, "q", 3, 7), (2, "p", 6, 12), (3, "p", 5, 5), (4, "p", 5, 5))


@pytest.mark.parametrize("spelling, per", [("per row: ", PER_ROW), ("per (): ", GLOBAL)])
def test_a_bound_that_reads_the_rows_holds_on_each_under_a_whole_table_nest(decidb_cli, scope_solver, spelling, per):
    """`sum(per (): max(x) by (t.h, t.wv)) >= t.cap - 1` is one value against a bound each row
    holds: under `per row:` a row per row, under `per ():` a variant per value of the bound, and
    either way row 2's bound, 11, holds. The outer sum stays in the clause only where the bound
    is one value for the whole query; kept with this one, the clause was once a single row with
    the first row's bound, 6."""
    sql = f"""
        SELECT id, x {table('t', ROW_CLAUSE_COLUMNS, ROW_CLAUSE_ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= 5 AND {spelling}sum(per (): max(x) by (t.h, t.wv)) >= t.cap - 1
        MINIMIZE SUM(x)
        ORDER BY id"""
    nest = reduce("sum", reduce("max", X, by=("h", "wv")), per=GLOBAL)
    clauses = [clause(le(X, 5)), clause(ge(nest, Col("cap") - 1), per=per)]
    objective = Objective(ObjSense.MINIMIZE, reduce("sum", X))
    rows = table_rows(ROW_CLAUSE_COLUMNS, ROW_CLAUSE_ROWS)
    _judged(decidb_cli, scope_solver, sql, rows, [Decision("x")], clauses, objective)


SCALE_COLUMNS = ("id", "p")
SCALE_ROWS = ((1, 10), (2, 30))


# `per row:` binds as the clause with no `per`, so the two spellings below are the two scopes.
@pytest.mark.parametrize("spelling", ["", "per (): "])
@pytest.mark.parametrize(
    "clause_sql, body, expected",
    [
        pytest.param(
            "sum(avg(t.p) * x) <= 25", le(reduce("sum", reduce("avg", Col("p")) * X), 25), [0, 1], id="avg-scales"
        ),
        pytest.param(
            "sum(x * min(t.p)) <= 25", le(reduce("sum", X * reduce("min", Col("p"))), 25), [1, 1], id="min-scales"
        ),
        pytest.param(
            "sum(x * max(t.p)) <= 25", le(reduce("sum", X * reduce("max", Col("p"))), 25), [0, 0], id="max-scales"
        ),
        pytest.param("sum(x / avg(t.p)) <= 0.05", le(reduce("sum", X * (1 / 20)), 0.05), [0, 1], id="divides"),
        pytest.param(
            "sum((x + avg(t.p)) / 20) <= 2.05",
            le(reduce("sum", (X + reduce("avg", Col("p"))) * (1 / 20)), 2.05),
            [0, 1],
            id="divided-together",
        ),
    ],
)
def test_a_data_reducer_scaling_a_decision_inside_a_reducer(
    decidb_cli, scope_solver, spelling, clause_sql, body, expected
):
    """Inside a reducer over decisions a reducer over data alone is a value of its path's
    group (deck p. 51), so it may scale or divide a decision as any data does, whatever the
    clause's spelling. The data tells it from the decision distributed into the aggregate,
    `avg(p * x)`, a once silently wrong reading: over p = 10, 30, `sum(avg(p) * x) <= 25` is
    `20 (x1 + x2) <= 25`, one shipment, the one worth 30 -- where `avg(p * x)` would keep x1
    alone."""
    sql = f"""
        SELECT id, x {table('t', SCALE_COLUMNS, SCALE_ROWS)}
        DECIDE x(BOOL)
        SUCH THAT {spelling}{clause_sql}
        MAXIMIZE SUM(t.p * x)
        ORDER BY id"""
    per = GLOBAL if spelling == "per (): " else PER_ROW
    model = AnrModel(table_rows(SCALE_COLUMNS, SCALE_ROWS), [Decision("x", var_type=VarType.BINARY)])
    objective = Objective(ObjSense.MAXIMIZE, reduce("sum", Col("p") * X))
    clauses = [clause(body, per=per)]
    expected_value = sum(p * x for (_, p), x in zip(SCALE_ROWS, expected))
    optimum = model.solve(scope_solver, clauses, objective).objective
    assert optimum == pytest.approx(expected_value)
    result = decidb_cli.execute_raw(sql)
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    found = answer(decidb_cli, sql)
    assert judge_language(model, found, clauses, objective) == pytest.approx(optimum, abs=SOLVER)


FACTOR_COLUMNS = ("id", "g", "h", "v", "w")
FACTOR_ROWS = ((1, "a", "u", 2, 1), (2, "a", "v", 3, 2), (3, "b", "u", 5, 3))


@pytest.mark.parametrize(
    "clause_sql, body, optimum",
    [
        pytest.param(
            "2 * sum(x - avg(t.v) by (t.h)) by (t.g) <= 8",
            le(2 * reduce("sum", X - reduce("avg", Col("v"), by=("h",)), by=("g",)), 8),
            18,
            id="constant",
        ),
        pytest.param(
            "t.w * sum(x - avg(t.v) by (t.h)) by (t.g) <= 8",
            le(Col("w") * reduce("sum", X - reduce("avg", Col("v"), by=("h",)), by=("g",)), 8),
            16,
            id="row-varying",
        ),
        pytest.param(
            "per t.g: sum(3 * max(x - avg(t.v) by (t.h)) by (t.h)) by (t.g) <= 9",
            le(reduce("sum", 3 * reduce("max", X - reduce("avg", Col("v"), by=("h",)), by=("h",)), by=("g",)), 9),
            16,
            id="inside-the-nest",
        ),
    ],
)
def test_a_factor_on_a_nest_reading_a_data_reducer(decidb_cli, scope_solver, clause_sql, body, optimum):
    """A factor on a reducer over decisions scales the reducer, not the reducer over data
    inside its operand: that one is a term of the operand's own scope (deck p. 29), so
    `2 * sum(x - avg(t.v) by (t.h)) by (t.g)` is linear, as its distributed spelling is. The
    optimum is worked by hand: group a's sum is x1 + x2 - 5 and group b's x3 - 5."""
    sql = f"""
        SELECT id, x {table('t', FACTOR_COLUMNS, FACTOR_ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= 10 AND {clause_sql}
        MAXIMIZE SUM(x)
        ORDER BY id"""
    per = ("g",) if clause_sql.startswith("per ") else PER_ROW
    clauses = [clause(le(X, 10)), clause(body, per=per)]
    model = AnrModel(table_rows(FACTOR_COLUMNS, FACTOR_ROWS), [Decision("x")])
    expected = model.solve(scope_solver, clauses, MAXIMIZE_X)
    result = decidb_cli.execute_raw(sql)
    assert_no_internal_leak(result, clause_sql)
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    assert judge_language(model, answer(decidb_cli, sql), clauses, MAXIMIZE_X) == pytest.approx(
        expected.objective, abs=SOLVER
    )
    assert expected.objective == optimum


#: A NULL `h` puts row 1 in no group of it (D5); `q` keeps no row a `when t.v > 4` reads.
NULL_COLUMNS = ("id", "g", "h", "v")
NULL_ROWS = ((1, "a", None, 3), (2, "a", "q", 4), (3, "b", "p", 5), (4, "b", "q", None))


@pytest.mark.parametrize(
    "clause_sql, body",
    [
        pytest.param(
            "sum(x - avg(t.v) by (t.h)) <= 10",
            le(reduce("sum", X - reduce("avg", Col("v"), by=("h",))), 10),
            id="no-group",
        ),
        pytest.param(
            "sum(x - max(when t.v > 4: t.v) by (t.h)) <= 10",
            le(
                reduce("sum", X - reduce("max", Col("v"), when=lambda r: r["v"] is not None and r["v"] > 4, by=("h",))),
                10,
            ),
            id="no-row-kept",
        ),
        pytest.param(
            "per t.g: sum(x + max(t.v) by (t.h)) by (t.g) <= 12",
            le(reduce("sum", X + reduce("max", Col("v"), by=("h",)), by=("g",)), 12),
            id="per-path-group",
        ),
    ],
)
def test_a_data_reducer_with_no_value_drops_its_member(scope_solver, decidb_cli, clause_sql, body):
    """A reducer over data alone has no value where its path group has none -- a NULL key
    puts the row in no group, a `when` may keep no row of one -- and the reducer around it
    skips that member, as it skips any NULL it reads (deck p. 50)."""
    sql = f"""
        SELECT id, x {table('t', NULL_COLUMNS, NULL_ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= 9 AND {clause_sql}
        MAXIMIZE SUM(x)
        ORDER BY id"""
    per = ("g",) if clause_sql.startswith("per") else PER_ROW
    clauses = [clause(le(X, 9)), clause(body, per=per)]
    _judged(decidb_cli, scope_solver, sql, table_rows(NULL_COLUMNS, NULL_ROWS), [Decision("x")], clauses)


#: Row 3, which the condition drops, moves its group's mean from 3 to 12.
MEAN_COLUMNS = ("id", "g", "c", "v")
MEAN_ROWS = ((1, "a", True, 2), (2, "a", True, 4), (3, "a", False, 30), (4, "b", True, 5))


@BOTH_SOLVERS
@pytest.mark.parametrize(
    "objective_sql, objective",
    [
        pytest.param(
            "MINIMIZE sum(abs(x - avg(t.v) by (t.g)))",
            Objective(ObjSense.MINIMIZE, reduce("sum", Abs(X - reduce("avg", Col("v"), by=("g",))))),
            id="deviation-from-the-group-mean",
        ),
        pytest.param(
            "MINIMIZE when t.c: sum(abs(x - avg(t.v) by (t.g)))",
            Objective(ObjSense.MINIMIZE, reduce("sum", Abs(X - reduce("avg", Col("v"), by=("g",))), when=C)),
            id="under-the-objectives-when",
        ),
    ],
)
def test_a_data_reducer_inside_the_objective(scope_solver, mode_cli, objective_sql, objective):
    """In the objective too, a reducer over data alone inside one over decisions is a value
    of its path's group, the objective's `when` among what its path keeps: under `when t.c`
    group a's mean is 3, not 12."""
    cli = mode_cli
    sql = f"""
        SELECT id, x {table('t', MEAN_COLUMNS, MEAN_ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= 9
        {objective_sql}
        ORDER BY id"""
    _judged(cli, scope_solver, sql, table_rows(MEAN_COLUMNS, MEAN_ROWS), [Decision("x")], [clause(le(X, 9))], objective)


def test_a_data_reducer_read_as_a_coefficient_must_be_finite(decidb_cli):
    """Inside a reducer over decisions a data reducer's value is a coefficient, so what it
    reads must be finite, and the message names what it reads; on a bound, infinity is a
    value (no bound)."""
    rows = ((1, "a", 3), (2, "b", 4))
    query = f"SELECT id, x {table('t', ('id', 'g', 'v'), rows)} DECIDE x(INT) SUCH THAT x <= 9 AND {{}} MAXIMIZE sum(x)"
    sql = query.format("sum(x + max(t.v / 0.0) by (t.g)) <= 30")
    result = decidb_cli.execute_raw(sql)
    decidb_cli.assert_error_at(sql, kind="Invalid Input Error", at="t.v / 0.0")
    assert_no_internal_leak(result, "an infinite data reducer")
    bound = decidb_cli.execute_raw(query.format("sum(x) <= max(t.v / 0.0) by (t.g)"))
    assert bound.returncode == 0 and not bound.stderr.strip(), bound.stderr


#: A comparison by its SQL sense.
SENSES = {"<=": le, ">=": ge, "=": eq}


#: Every (outer, inner) pair once, the sense rotating so that each sense meets each outer kind and each inner kind: the
#: outer kind picks the path (SUM stays in the clause, AVG becomes a row, MIN and MAX a box), the sense the inner push.
CONSTANT_BOUNDS = [
    pytest.param(outer, inner, sense, id=f"{outer}-{inner}-{sense}")
    for (o, outer), (i, inner) in itertools.product(enumerate(KINDS), enumerate(KINDS))
    for sense in [list(SENSES)[(o + i) % len(SENSES)]]
]


@pytest.mark.parametrize("outer, inner, sense", CONSTANT_BOUNDS)
def test_a_constant_bound_on_a_nest(decidb_cli, scope_solver, sense, outer, inner):
    """`per t.g: outer(inner(x) by (t.g, t.h)) by (t.g) <sense> 4`: rewritten, the clause
    is a bound on the outer helper alone, which bound absorption folds into its box, and
    the box must keep it -- a helper's default floor is freed, a written one is not. The
    objective pushes against the bound (MINIMIZE under `>=` and `=`), so a lost bound shows
    as a wrong answer, and an `=` the data cannot meet as the infeasibility it is."""
    nest_sql = f"{outer}({inner}(x) by (t.g, t.h)) by (t.g)"
    nest = reduce(outer, reduce(inner, X, by=("g", "h")), by=("g",))
    goal = Objective(ObjSense.MAXIMIZE if sense == "<=" else ObjSense.MINIMIZE, reduce("sum", X))
    sql = f"""
        SELECT id, x {table('t', COLUMNS, ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND per t.g: {nest_sql} {sense} 4
        {'MAXIMIZE' if sense == '<=' else 'MINIMIZE'} SUM(x)
        ORDER BY id"""
    clauses = [clause(le(X, Col("v"))), clause(SENSES[sense](nest, 4), per=("g",))]
    model = AnrModel(table_rows(COLUMNS, ROWS), [Decision("x")])
    solved = model.solve(scope_solver, clauses, goal)
    result = decidb_cli.execute_raw(sql)
    assert_no_internal_leak(result, f"a constant bound on {nest_sql}")
    if solved.status != SolverStatus.OPTIMAL:
        assert re.search(INFEASIBLE, result.stderr), (solved.status, result.stderr)
        return
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    assert judge_language(model, answer(decidb_cli, sql), clauses, goal) == pytest.approx(
        solved.objective, abs=ORACLE_GAP
    )


# ---------------------------------------------------------------------------
# Members, and what a level reads
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode_cli, native",
    [
        pytest.param("decidb_cli_gurobi", "on", id="gurobi"),
        pytest.param("decidb_cli_highs", "on", id="highs"),
    ],
    indirect=["mode_cli"],
)
@pytest.mark.parametrize(
    "nest_sql, sense, bound",
    [
        pytest.param("sum(max(x) by (t.g, t.h)) by (t.g)", ">=", 50, id="sum-max-above-reach"),
        pytest.param("sum(max(x) by (t.g, t.h)) by (t.g)", "=", 50, id="sum-max-equal-above-reach"),
        pytest.param("avg(min(x) by (t.g, t.h)) by (t.g)", ">=", 50, id="avg-min-above-reach"),
        pytest.param("max(sum(x) by (t.g, t.h)) by (t.g)", ">=", 50, id="max-sum-above-reach"),
        pytest.param("min(avg(x) by (t.g, t.h)) by (t.g)", "=", 50, id="min-avg-equal-above-reach"),
    ],
)
def test_a_nest_no_value_can_meet_is_infeasible(mode_cli, native, nest_sql, sense, bound):
    """A bound past a nest's reach makes the boxes its helpers derive from each other
    cross, and each pass pushed their ends further apart: the query is infeasible, as for
    any empty box -- once an internal error -- and DIAGNOSE still names the clause."""
    cli = mode_cli.with_env({"DECIDB_NATIVE_CONSTRUCTS": native})
    sql = f"""
        SELECT id, x {table('t', COLUMNS, ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND per t.g: {nest_sql} {sense} {bound}
        MAXIMIZE SUM(x)"""
    result = cli.execute_raw(sql)
    assert_no_internal_leak(result, nest_sql)
    cli.assert_error(sql, verdict=INFEASIBLE)
    diagnosis = cli.execute_raw("DIAGNOSE " + sql)
    assert_no_internal_leak(diagnosis, "DIAGNOSE " + nest_sql)
    assert diagnosis.returncode == 0 and "infeasible" in diagnosis.stdout, diagnosis.stderr


@pytest.mark.parametrize(
    "mode_cli, outer, inner, sense, bound",
    on_highs_too(
        [
            pytest.param("sum", "sum", "<=", -4, id="sum-sum"),
            pytest.param("max", "sum", "<=", -4, id="max-sum"),
            pytest.param("sum", "min", "<=", -4, id="sum-min"),
            pytest.param("avg", "min", "=", -5, id="avg-min-equal"),
        ],
        {"sum-min", "avg-min-equal"},
    ),
    indirect=["mode_cli"],
)
def test_a_negative_bound_on_a_nest_over_negative_terms(scope_solver, mode_cli, outer, inner, sense, bound):
    """A helper holds a reducer's value, negative where its terms are: `sum(sum(t.w * x)
    ...) <= -4` over a negative `w` is a bound to meet, not one that contradicts a
    non-negative decision (the static check an ABS auxiliary takes once refused it as
    infeasible)."""
    cli = mode_cli
    columns = ("id", "g", "h", "w", "v")
    rows = ((1, "a", "p", -2, 5), (2, "a", "q", -2, 5), (3, "b", "p", -1, 6), (4, "b", "q", -3, 6))
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND per t.g: {outer}({inner}(t.w * x) by (t.g, t.h)) by (t.g) {sense} {bound}
        MINIMIZE SUM(x)
        ORDER BY id"""
    nest = reduce(outer, reduce(inner, Col("w") * X, by=("g", "h")), by=("g",))
    clauses = [clause(le(X, Col("v"))), clause(SENSES[sense](nest, bound), per=("g",))]
    goal = Objective(ObjSense.MINIMIZE, reduce("sum", X))
    model = AnrModel(table_rows(columns, rows), [Decision("x")])
    expected = model.solve(scope_solver, clauses, goal)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    result = cli.execute_raw(sql)
    assert_no_internal_leak(result, "a negative bound on a nest")
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    assert judge_language(model, answer(cli, sql), clauses, goal) == pytest.approx(expected.objective, abs=SOLVER)


@BOTH_SOLVERS
def test_a_max_objective_over_group_averages(scope_solver, mode_cli):
    """`MAXIMIZE max(avg(t.w * x) by (t.g))`: a helper per group average and one over them,
    whose Big-M closing rows (1/3 coefficients) left HiGHS's optimum 1e-6 off a row: HiGHS
    then called it a solve error, which leaked as an internal one. It is solved again
    with integrality held tighter, and answers on both backends."""
    cli = mode_cli
    columns = ("id", "g", "v", "w")
    rows = ((1, "b", 3, 1), (2, "a", 1, 1), (3, "b", 8, 4), (4, "a", 6, 4), (5, "a", 3, -2), (6, "b", 3, 0))
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(REAL)
        SUCH THAT x <= t.v
        MAXIMIZE max(avg(t.w * x) by (t.g))
        ORDER BY id"""
    goal = Objective(ObjSense.MAXIMIZE, reduce("max", reduce("avg", Col("w") * X, by=("g",))))
    clauses = [clause(le(X, Col("v")))]
    model = AnrModel(table_rows(columns, rows), [Decision("x", var_type=VarType.CONTINUOUS)])
    result = cli.execute_raw(sql)
    assert_no_internal_leak(result, "a MAX objective over group averages")
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    expected = model.solve(scope_solver, clauses, goal)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    assert judge_language(model, answer(cli, sql), clauses, goal) == pytest.approx(expected.objective, abs=SOLVER)


@pytest.mark.smoke
def test_an_inner_avg_divides_by_its_members(decidb_cli, scope_solver):
    """`avg(per t.h: sum(x) by (t.g, t.h)) by (t.g)`: group 'a' holds two h classes, so the
    average is half the two sums, whatever the rows; 'b' one class, its sum."""
    rows = ((1, "a", "p", 10), (2, "a", "p", 10), (3, "a", "q", 10), (4, "b", "p", 10))
    columns = ("id", "g", "h", "v")
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND per t.g: avg(per t.h: sum(x) by (t.g, t.h)) by (t.g) <= 6
        MAXIMIZE SUM(x)
        ORDER BY id"""
    nest = reduce("avg", reduce("sum", X, by=("g", "h")), per=("h",), by=("g",))
    clauses = [clause(le(X, Col("v"))), clause(le(nest, 6), per=("g",))]
    _judged(decidb_cli, scope_solver, sql, table_rows(columns, rows), [Decision("x")], clauses)


def test_an_inner_count_counts_members(decidb_cli, scope_solver):
    """`sum(per t.g: count(*) by (t.g))` on the bound side: one member per class of g, each
    its group's row count -- the three rows, once."""
    rows = ((1, "a", 9), (2, "a", 9), (3, "b", 9))
    columns = ("id", "g", "v")
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(INT)
        SUCH THAT x <= sum(per t.g: count(*) by (t.g))
        MAXIMIZE SUM(x)
        ORDER BY id"""
    clauses = [clause(le(X, reduce("sum", reduce("count", Col("v"), by=("g",)), per=("g",))))]
    _judged(decidb_cli, scope_solver, sql, table_rows(columns, rows), [Decision("x")], clauses)


def test_an_inner_by_reads_the_outer_group_only(decidb_cli, scope_solver):
    """`sum(max(x) by (t.g)) by (t.h)`: the inner maximum is per (h, g) pair -- the path
    key -- not per g across the h groups (the path rule). Row 1 and row 3 share h = 'p' but not g, so
    each reads its own row, and x1 + x3 <= 5 is all the clause says of them."""
    rows = ((1, "a", "p", 3), (2, "a", "q", 4), (3, "b", "p", 5))
    columns = ("id", "g", "h", "v")
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND sum(max(x) by (t.g)) by (t.h) <= 5
        MAXIMIZE SUM(x)
        ORDER BY id"""
    clauses = [clause(le(X, Col("v"))), clause(le(reduce("sum", reduce("max", X, by=("g",)), by=("h",)), 5))]
    _judged(decidb_cli, scope_solver, sql, table_rows(columns, rows), [Decision("x")], clauses)


# ---------------------------------------------------------------------------
# Bounds through a nest (§4.6)
# ---------------------------------------------------------------------------

BOUND_COLUMNS = ("id", "g", "h")
BOUND_ROWS = ((1, "a", "p"), (2, "a", "p"), (3, "a", "q"), (4, "b", "p"))


def _bound_query(clause_sql):
    return f"""
        SELECT id, x {table('t', BOUND_COLUMNS, BOUND_ROWS)}
        DECIDE x(INT)
        SUCH THAT {clause_sql}
        MAXIMIZE SUM(x)
        ORDER BY id"""


@pytest.mark.parametrize(
    "nest_sql, nest, bound, optimum",
    [
        # Each row reads its (g, h) maximum: 2 * max(x1, x2) + x3 = 10 for 'a', x4 = 10 for 'b'.
        pytest.param(
            "sum(max(x) by (t.g, t.h)) by (t.g)",
            reduce("sum", reduce("max", X, by=("g", "h")), by=("g",)),
            10,
            20,
            id="sum-of-maxima",
        ),
        pytest.param(
            "sum(per t.h: max(x) by (t.g, t.h)) by (t.g)",
            reduce("sum", reduce("max", X, by=("g", "h")), per=("h",), by=("g",)),
            10,
            30,
            id="sum-per-class",
        ),
        pytest.param(
            "max(max(x) by (t.g, t.h)) by (t.g)",
            reduce("max", reduce("max", X, by=("g", "h")), by=("g",)),
            7,
            28,
            id="maximum-of-maxima",
        ),
    ],
)
def test_a_root_bound_reaches_a_nested_closing_link(decidb_cli_highs, scope_solver, nest_sql, nest, bound, optimum):
    """An `=` pins every MAX of the nest from both sides, and nothing bounds `x` but the
    root: the inner helper's Big-M is read off the outer one's box, which the row bounds
    (DeriveReducerMemberBounds). Lowered, on HiGHS, it answers."""
    cli = decidb_cli_highs.under(Mode(native=Native.FORCE))
    clause_sql = f"per t.g: {nest_sql} = {bound}"
    clauses = [clause(eq(nest, bound), per=("g",))]
    model = AnrModel(table_rows(BOUND_COLUMNS, BOUND_ROWS), [Decision("x", ub=50)])
    expected = model.solve(scope_solver, clauses, MAXIMIZE_X)
    assert expected.objective == pytest.approx(optimum)
    assert judge_language(model, answer(cli, _bound_query(clause_sql)), clauses, MAXIMIZE_X) == pytest.approx(
        expected.objective, abs=SOLVER
    )


def test_a_reducer_over_decisions_multiplied_inside_a_nest_is_refused_at_the_inner_reducer(decidb_cli):
    """`avg(sum(x * y) by (t.g))`: a nested reducer whose body multiplies decisions is refused (D80), at the inner
    reducer as the user wrote it (`DecideRewriteScoped`, the nested-reducer refusal)."""
    decidb_cli.assert_error_at(
        _bound_query("x <= 5 AND y <= 5")
        .replace("MAXIMIZE SUM(x)", "MAXIMIZE avg(sum(x * y) by (t.g))")
        .replace("DECIDE x(INT)", "DECIDE x(INT), y(INT)"),
        kind="Binder Error",
        at="sum(x * y) by (t.g)",
        word="'sum(x * y) by (t.g)' squares or multiplies decisions inside nested reducers, which is not allowed",
    )


def test_a_maximum_of_group_sums_of_products_is_bounded_like_every_assignment(decidb_cli_gurobi):
    """`max(sum(x * y) by (t.g)) <= 6` bounds each group's sum of products. It is judged against every assignment."""
    domains = {f"{name}{i}": range(3) for name in "xy" for i in range(4)}
    groups = ((0, 1, 2), (3,))

    def products(a):
        return [sum(a[f"x{i}"] * a[f"y{i}"] for i in group) for group in groups]

    rows = answer(
        decidb_cli_gurobi,
        f"""SELECT id, x, y {table('t', BOUND_COLUMNS, BOUND_ROWS)}
        DECIDE x(INT), y(INT)
        SUCH THAT x <= 2 AND y <= 2 AND max(sum(x * y) by (t.g)) <= 6
        MAXIMIZE SUM(x) + SUM(y)
        ORDER BY id""",
    )
    judge_rows(
        rows,
        domains,
        lambda a: max(products(a)) <= 6,
        lambda a: sum(a.values()),
    )


def test_a_minimum_with_no_bound_above_is_refused_by_name(decidb_cli_highs):
    """`min(sum(x) by (t.g, t.h)) by (t.g) = 10` caps the smallest group sum only: the
    others reach any value, so the MIN's closing side has no Big-M, and the lowering names
    the inner reducer with no bound, as written."""
    cli = decidb_cli_highs.under(Mode(native=Native.FORCE))
    sql = _bound_query("per t.g: min(sum(x) by (t.g, t.h)) by (t.g) = 10")
    cli.assert_error_at(
        sql,
        kind="Invalid Input Error",
        at="min(sum(x) by (t.g, t.h)) by (t.g) = 10",
        word="'sum(x) by (t.g, t.h)' has no finite bound, which MIN or MAX needs",
    )
    assert_no_internal_leak(cli.execute_raw(sql), "an underivable nested closing link")


def test_a_bound_through_two_helper_levels(scope_solver, decidb_cli):
    """`max(max(x) by (t.g, t.h)) by (t.g) <= 10`: both MAX levels pushed down take their
    envelopes alone, which bound every x by 10 through two helpers."""
    clauses = [clause(le(reduce("max", reduce("max", X, by=("g", "h")), by=("g",)), 10), per=("g",))]
    sql = _bound_query("per t.g: max(max(x) by (t.g, t.h)) by (t.g) <= 10")
    _judged(decidb_cli, scope_solver, sql, table_rows(BOUND_COLUMNS, BOUND_ROWS), [Decision("x", ub=50)], clauses)


def test_abs_around_a_reducer_on_a_trivial_path_answers(decidb_cli, scope_solver):
    """`sum(abs(x - avg(x)))`: no enclosing `when`, `per` or `by` chooses the inner AVG's
    rows, so the ABS rewrite reads them as the path rule does, and it answers."""
    columns = ("id", "v")
    rows = ((1, 3), (2, 5), (3, 4))
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND sum(abs(x - avg(x))) <= 4
        MAXIMIZE SUM(x)
        ORDER BY id"""
    from testkit.oracle.language import Abs

    clauses = [clause(le(X, Col("v"))), clause(le(reduce("sum", Abs(X - reduce("avg", X))), 4))]
    _judged(decidb_cli, scope_solver, sql, table_rows(columns, rows), [Decision("x")], clauses)


@BOTH_SOLVERS
def test_a_weighted_sum_of_one_helper_settles(scope_solver, mode_cli):
    """`sum(t.w * max(x)) = 9` over weights 2 and 1 reads one helper twice: the backward pass
    sums its occurrences (3m = 9) rather than bounding each by the other's ends, which
    closed in on m = 3 by halves and never settled (an internal error)."""
    cli = mode_cli
    columns = ("id", "w", "v")
    rows = ((1, 2, 9), (2, 1, 9))
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND sum(t.w * max(x)) = 9
        MAXIMIZE SUM(x)
        ORDER BY id"""
    clauses = [clause(le(X, Col("v"))), clause(eq(reduce("sum", Col("w") * reduce("max", X)), 9))]
    _judged(cli, scope_solver, sql, table_rows(columns, rows), [Decision("x")], clauses)


@pytest.mark.parametrize(
    "objective_sql, objective",
    [
        pytest.param(
            "sum(per t.g: avg(x) by (t.g)) - avg(x)",
            reduce("sum", reduce("avg", X, by=("g",)), per=("g",)) - reduce("avg", X),
            id="minus-a-whole-average",
        ),
        pytest.param(
            "avg(x) + sum(per t.g: avg(x) by (t.g))",
            reduce("avg", X) + reduce("sum", reduce("avg", X, by=("g",)), per=("g",)),
            id="plus-a-whole-average",
        ),
    ],
)
def test_an_inlined_group_average_stays_apart_from_another(scope_solver, decidb_cli, objective_sql, objective):
    """The inlined `sum(per K: avg(e) by (G))` divides by each group's size, another AVG of
    the same decision by the relation's: two terms, not one like term (they were summed
    into one with the first's divisor, and answered x = 0, or one solver's guess)."""
    columns = ("id", "g", "v")
    rows = ((1, "a", 10), (2, "a", 10), (3, "b", 10))
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(INT)
        SUCH THAT x <= t.v AND sum(x) <= 10
        MAXIMIZE {objective_sql}
        ORDER BY id"""
    goal = Objective(ObjSense.MAXIMIZE, objective)
    clauses = [clause(le(X, Col("v"))), clause(le(reduce("sum", X), 10))]
    _judged(decidb_cli, scope_solver, sql, table_rows(columns, rows), [Decision("x")], clauses, goal)


# ---------------------------------------------------------------------------
# What stays refused (D80)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "clause_sql, at",
    [
        pytest.param("sum(norm(x, 1)) <= 5", "norm(x, 1)", id="norm"),
        # A norm is rewritten before the value rewrite reads the path rule, so the inner
        # reducer would lose the enclosing reducer's `when` and `by`.
        pytest.param(
            "per t.g: norm(max(x) by (t.h), 1) by (t.g) <= 5", "norm(max(x) by (t.h), 1)", id="reducer-in-norm"
        ),
    ],
)
def test_refused_nests(decidb_cli, clause_sql, at):
    decidb_cli.assert_error_at(_bound_query(f"x <= 9 AND {clause_sql}"), kind="Binder Error", at=at)


@BOTH_SOLVERS
@pytest.mark.parametrize(
    "clause_sql, body, optimum",
    [
        pytest.param(
            "per t.g: sum(abs(max(x) by (t.h) - 4)) by (t.g) <= 5",
            le(reduce("sum", Abs(reduce("max", X, by=("h",)) - 4), by=("g",)), 5),
            26,
            id="abs",
        ),
        pytest.param(
            "per t.g: sum(abs(max(when t.h = 'q': x) by (t.h) - 4)) by (t.g) <= 1",
            le(reduce("sum", Abs(reduce("max", X, when=lambda r: r["h"] == "q", by=("h",)) - 4), by=("g",)), 1),
            32,
            id="abs-over-an-emptied-group",
        ),
    ],
)
def test_abs_over_a_nested_reducer(scope_solver, mode_cli, clause_sql, body, optimum):
    """The deck's grammar composes any function over nested reducers (p. 51): the inner
    reducer remains a G node keyed by its path, which the ABS F node reads as a decision.
    Worked by hand: group a reads
    2 |max(x1, x2) - 4| + |x3 - 4| <= 5, at best 17, and b |x4 - 4| <= 5, 9: 26. With the
    inner `when`, (a, p) and (b, p) keep no row, so their members are dropped and group b
    has none, no instance (D68, D88): |x3 - 4| <= 1, and 9 + 9 + 5 + 9 = 32."""
    cli = mode_cli
    sql = _bound_query(f"x <= 9 AND {clause_sql}")
    clauses = [clause(le(X, 9)), clause(body, per=("g",))]
    model = AnrModel(table_rows(BOUND_COLUMNS, BOUND_ROWS), [Decision("x")])
    expected = model.solve(scope_solver, clauses, MAXIMIZE_X)
    assert expected.objective == pytest.approx(optimum)
    result = cli.execute_raw(sql)
    assert_no_internal_leak(result, clause_sql)
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    assert judge_language(model, answer(cli, sql), clauses, MAXIMIZE_X) == pytest.approx(expected.objective, abs=SOLVER)


#: Each class of g holds two rows, so a value read once per row of a class, not once per class, counts twice.
CLASS_COLUMNS = ("id", "g", "p", "k", "h", "n")
CLASS_ROWS = (
    (1, "a", True, 0, "q", 1),
    (2, "a", False, 1, "q", 1),
    (3, "b", True, 0, "q", 2),
    (4, "b", True, 1, "q", 2),
)
S, Y = Var("s"), Var("y")


def test_abs_over_a_nested_reducer_is_one_value_per_class(scope_solver, decidb_cli):
    """`sum(per t.g: abs(e))` adds one value per class of g (deck p. 30): the ABS of a nested reducer's helper is one
    instance per group of the helper (decide_optimizer.cpp, ScopeOf), so it splits no class into its rows. Worked by
    hand: |s_a - 4| + |s_b - 4| <= 2 reaches 10; a helper per row read twice per class reached 9."""
    sql = f"""
        SELECT id, x {table('t', CLASS_COLUMNS, CLASS_ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= 9 AND sum(per t.g: abs(sum(x) by (t.g) - 4)) <= 2
        MAXIMIZE SUM(x)
        ORDER BY id"""
    body = le(reduce("sum", Abs(reduce("sum", X, by=("g",)) - 4), per=("g",)), 2)
    _judged(
        decidb_cli,
        scope_solver,
        sql,
        table_rows(CLASS_COLUMNS, CLASS_ROWS),
        [Decision("x")],
        [clause(le(X, 9)), clause(body)],
    )


@BOTH_SOLVERS
def test_abs_over_a_nested_mean_inside_a_grouped_value(scope_solver, mode_cli):
    """fuzz nests seed 5261: a helper's members `per t.g: abs(avg(...))` inside `by (t.h)` read each class once. The
    mean ranges over the one h group (deck p. 30): k = 0 sums y_a + y_b = 3 and k = 1 sums y_b = 2, so it is 2.5, read
    once per class: s = 5 on every row, 20 in all. A helper per row made each row a variant, s = 10."""
    cli = mode_cli
    inner = "sum(when t.p per (): y) by (t.k)"
    sql = f"""
        SELECT id, s, y {table('t', CLASS_COLUMNS, CLASS_ROWS)}
        DECIDE s(REAL), per t.g: y(INT)
        SUCH THAT s >= -1000 AND s <= 1000 AND y <= 3 AND y = t.n
            AND s = sum(per t.g: abs(avg(per row: {inner}))) by (t.h)
        MINIMIZE SUM(s)
        ORDER BY id"""
    nested = reduce("sum", Y, when=lambda r: r["p"], per=GLOBAL, by=("k",))
    value = reduce("sum", Abs(reduce("avg", nested)), per=("g",), by=("h",))
    clauses = [
        clause(ge(S, -1000)),
        clause(le(S, 1000)),
        clause(le(Y, 3)),
        clause(eq(Y, Col("n"))),
        clause(eq(S, value)),
    ]
    decisions = [Decision("s", var_type=VarType.CONTINUOUS, lb=-1000.0), Decision("y", key=("g",))]
    objective = Objective(ObjSense.MINIMIZE, reduce("sum", S))
    rows = table_rows(CLASS_COLUMNS, CLASS_ROWS)
    _judged(cli, scope_solver, sql, rows, decisions, clauses, objective)


def _largest(x, ids):
    return max(x[i] for i in ids)


def _by_id(assignment):
    """An enumerated assignment keyed by `BOUND_ROWS`' ids."""
    return {row[0]: assignment[f"x{i}"] for i, row in enumerate(BOUND_ROWS)}


@pytest.mark.parametrize(
    "clause_sql, holds",
    [
        pytest.param(
            "sum((x - 1) * max(x) by (t.g)) <= 50",
            lambda x: sum((x[i] - 1) * _largest(x, (1, 2, 3)) for i in (1, 2, 3)) + (x[4] - 1) * x[4] <= 50,
            id="decision-times-a-nested-reducer",
        ),
        pytest.param(
            "per t.g: sum(power(max(x) by (t.h), 2)) by (t.g) <= 30",
            lambda x: 2 * _largest(x, (1, 2)) ** 2 + x[3] ** 2 <= 30 and x[4] ** 2 <= 30,
            id="square-of-a-nested-reducer",
        ),
    ],
)
def test_a_product_or_square_over_a_nested_reducer(decidb_cli_gurobi, decidb_cli_highs, clause_sql, holds):
    """A product with a decision and a square over a nested reducer read its G-node value,
    a quadratic row Gurobi states and HiGHS refuses by name. Over (a, p), (a, p), (a, q), (b, p),
    every x at most 9 and whole, the product reads `(S_a - 3) * max_a + (x4 - 1) * x4 <= 50` and
    the squares `2 * max(x1, x2)^2 + x3^2 <= 30` and `x4^2 <= 30`; Gurobi's answer is judged
    against every assignment."""
    sql = _bound_query(f"x <= 9 AND {clause_sql}")
    judge_rows(
        answer(decidb_cli_gurobi, sql),
        {f"x{i}": range(10) for i in range(4)},
        lambda a: holds(_by_id(a)),
        lambda a: sum(a.values()),
    )
    decidb_cli_highs.assert_error_at(
        sql,
        kind="Not implemented Error",
        at=clause_sql,
        word="squaring or multiplying decisions in a constraint is not supported on this installation",
    )
    assert_no_internal_leak(decidb_cli_highs.execute_raw(sql), clause_sql)


def test_a_square_inside_a_nest_is_defined_where_a_max_reads_it(decidb_cli_gurobi, decidb_cli_highs):
    """`sum(max(x * x) by (t.g)) <= 5`: each row reads its group's largest square, so
    3 * max_a + max_b <= 5 holds every x at 1. The square is a helper at least its value per
    row (the definition F node), which a MAX reads natively: Gurobi answers, and
    HiGHS, which states no MIN/MAX, is refused by name."""
    sql = _bound_query("x <= 9 AND sum(max(x * x) by (t.g)) <= 5")
    judge_rows(
        answer(decidb_cli_gurobi, sql),
        {f"x{i}": range(10) for i in range(4)},
        lambda a: 3 * _largest(_by_id(a), (1, 2, 3)) ** 2 + _by_id(a)[4] ** 2 <= 5,
        lambda a: sum(a.values()),
    )
    decidb_cli_highs.assert_error_at(
        sql,
        kind="Not implemented Error",
        at="max(x * x) by (t.g)",
        word="MIN or MAX over a squared or multiplied expression is not supported on this installation",
    )
    assert_no_internal_leak(decidb_cli_highs.execute_raw(sql), "a square under a MAX on HiGHS")


SWAP_COLUMNS = ("id", "g", "h", "v")
SWAP_ROWS = ((1, "a", "p", 2), (2, "a", "p", 4), (3, "a", "q", 3), (4, "b", "p", 5))
_SWAP = table_rows(SWAP_COLUMNS, SWAP_ROWS)


def _swap_terms(key, square, linear=0.0, outer=lambda row: True, inner=lambda row: True, mean=False):
    """`sum(when outer: sum|avg(when inner: square) by (key)) + sum(linear * x)` over `SWAP_ROWS`, as the linear,
    quadratic and constant terms of the oracle's objective: each row the outer sum keeps reads the members of its group
    that both `when`s keep (the inner reducer reads the rows the outer keeps), divided by their count for an AVG
    (``mean``). ``square`` gives a member's (a, b, c) of `a x^2 + b x + c`."""
    linear_terms = {f"x_{i}": linear for i in range(len(_SWAP))}
    quadratic, constant = {}, 0.0
    for row in (r for r in _SWAP if outer(r)):
        members = [(j, o) for j, o in enumerate(_SWAP) if o[key] == row[key] and outer(o) and inner(o)]
        for j, other in members:
            a, b, c = (term / (len(members) if mean else 1) for term in square(other))
            quadratic[(f"x_{j}", f"x_{j}")] = quadratic.get((f"x_{j}", f"x_{j}"), 0.0) + a
            linear_terms[f"x_{j}"] += b
            constant += c
    return linear_terms, quadratic, constant


@BOTH_SOLVERS
@pytest.mark.parametrize(
    "objective, terms",
    [
        pytest.param(
            "sum(sum(x * x) by (t.h)) - sum(10 * x)", _swap_terms("h", lambda r: (1, 0, 0), linear=-10), id="sum"
        ),
        pytest.param(
            "sum(avg(power(x - t.v, 2)) by (t.h))",
            _swap_terms("h", lambda r: (1, -2 * r["v"], r["v"] ** 2), mean=True),
            id="avg",
        ),
        pytest.param(
            "sum(when t.v > 2: sum(when t.v < 5: x * x) by (t.g)) - sum(8 * x)",
            _swap_terms("g", lambda r: (1, 0, 0), linear=-8, outer=lambda r: r["v"] > 2, inner=lambda r: r["v"] < 5),
            id="both-whens",
        ),
    ],
)
def test_a_square_in_an_objective_nest_is_summed_in_the_other_order(mode_cli, oracle_solver, objective, terms):
    """The objective's sum of group sums of squares is one sum of squares, each row weighted
    by the rows of its group the outer sum reads (SwapObjectiveSummation): a convex QP on both
    solvers. Worked by hand over (a, p, 2), (a, p, 4), (a, q, 3), (b, p, 5): group p is read
    by its three rows, so `3 (x1^2 + x2^2 + x4^2) + x3^2 - 10 sum(x)` is least at 10/6 and 5;
    an AVG divides by the three members again, so each `(x - v)^2` once, least at x = v; with
    both `when`s the outer keeps v > 2 and the inner v < 5, so group a's `x2^2 + x3^2` is read
    by rows 2 and 3, group b keeps no inner row and row 4 reads nothing: 2 at rows 2 and 3,
    and the bound 9 where only `-8 x` reads x."""
    cli = mode_cli
    sql = f"""
        SELECT id, x {table('t', SWAP_COLUMNS, SWAP_ROWS)}
        DECIDE x(REAL)
        SUCH THAT x <= 9
        MINIMIZE {objective}
        ORDER BY id"""
    result = cli.execute_raw(sql)
    assert_no_internal_leak(result, objective)
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    oracle_solver.create_model("swap_" + objective)
    for i in range(len(SWAP_ROWS)):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=9.0)
    linear, quadratic, constant = terms
    oracle_solver.set_quadratic_objective(linear, quadratic, ObjSense.MINIMIZE, constant)
    expected = oracle_solver.solve()
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    rows, columns = cli.execute(sql)
    judge_against_oracle(rows, columns, expected, by_data(SWAP_ROWS, ["x"]))


# ---------------------------------------------------------------------------
# Defects the review of the port found, each answer worked by hand from the deck
# ---------------------------------------------------------------------------


def _review_query(columns, rows, decide, clause_sql, objective="MAXIMIZE SUM(x)"):
    return f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE {decide}
        SUCH THAT x <= 10 AND {clause_sql}
        {objective}
        ORDER BY id"""


INT_X = [Decision("x")]
REAL_X = [Decision("x", var_type=VarType.CONTINUOUS)]
MINIMIZE_X = Objective(ObjSense.MINIMIZE, reduce("sum", X))
_clause = clause


def _review_judged(cli, solver, columns, rows, sql, clauses, objective=MAXIMIZE_X, decisions=INT_X):
    """`_judged` over `_review_query`'s cap `x <= 10` and `clauses`. The query selects every decision, so the oracle
    reads each one's answer."""
    sql = sql.replace("SELECT id, x ", f"SELECT id, {', '.join(d.name for d in decisions)} ", 1)
    return _judged(cli, solver, sql, table_rows(columns, rows), decisions, [_clause(le(X, 10))] + clauses, objective)


@pytest.mark.parametrize(
    "columns, rows, decide, clause_sql, decisions, clauses",
    [
        pytest.param(
            ("id", "g", "w"),
            ((1, "a", 1), (2, "a", None)),
            "x(INT)",
            "per (): sum(t.w * sum(x) by (t.g)) <= 5",
            INT_X,
            [clause(le(reduce("sum", Col("w") * reduce("sum", X, by=("g",))), 5), per=GLOBAL)],
            id="null-data",
        ),
        pytest.param(
            ("id", "g", "h"),
            ((1, "a", "h1"), (2, "a", None)),
            "x(INT), per t.h: y(INT)",
            "y <= 10 AND per (): sum(y + max(x) by (t.g)) <= 5",
            INT_X + [Decision("y", ("h",))],
            [
                clause(le(Var("y"), 10)),
                clause(le(reduce("sum", Var("y") + reduce("max", X, by=("g",))), 5), per=GLOBAL),
            ],
            id="absent-decision",
        ),
        pytest.param(
            ("id", "g", "w", "c"),
            ((1, "a", 1, True), (2, "a", None, True)),
            "x(INT)",
            "per (): sum(when t.c: t.w * sum(x) by (t.g)) <= 5",
            INT_X,
            [
                clause(
                    le(reduce("sum", Col("w") * reduce("sum", X, by=("g",)), when=lambda row: row["c"]), 5), per=GLOBAL
                )
            ],
            id="beside-a-when",
        ),
    ],
)
def test_an_outer_null_drops_the_outer_member_only(
    decidb_cli, scope_solver, columns, rows, decide, clause_sql, decisions, clauses
):
    """Row 2's NULL `w`, or its decision `y` whose key is NULL, drops row 2's member of the
    outer sum alone (D67): the reducer inside reads its group whole (deck p. 30), the rows
    the outer `when` keeps, so the clause is x1 + x2 <= 5 -- max(x1, x2) <= 5 -- not x1
    alone. The reducer's NULL tests had been carried into the path of every reducer inside
    it."""
    sql = _review_query(columns, rows, decide, clause_sql)
    _review_judged(decidb_cli, scope_solver, columns, rows, sql, clauses, decisions=decisions)


@pytest.mark.parametrize(
    "mode_cli, clause_sql, objective, body",
    on_highs_too(
        [
            pytest.param(
                "per (): min(sum(per t.k: x) by (t.g)) = 5",
                "MAXIMIZE SUM(x)",
                clause(eq(reduce("min", reduce("sum", X, per=("k",), by=("g",))), 5), per=GLOBAL),
                id="min-of-groups",
            ),
            pytest.param(
                "per (): max(sum(per t.k: x) by (t.g)) >= 5",
                "MINIMIZE SUM(x)",
                clause(ge(reduce("max", reduce("sum", X, per=("k",), by=("g",))), 5), per=GLOBAL),
                id="max-of-groups",
            ),
            pytest.param(
                "per (): avg(sum(per t.k: x) by (t.g)) = 5",
                "MINIMIZE SUM(x)",
                clause(eq(reduce("avg", reduce("sum", X, per=("k",), by=("g",))), 5), per=GLOBAL),
                id="avg-of-groups",
            ),
            pytest.param(
                "x + sum(per t.k: x) by (t.g) <= 5",
                "MAXIMIZE SUM(x)",
                clause(le(X + reduce("sum", X, per=("k",), by=("g",)), 5)),
                id="one-level",
            ),
        ],
        {"min-of-groups", "max-of-groups"},
    ),
    indirect=["mode_cli"],
)
def test_a_group_of_no_class_has_no_value(mode_cli, scope_solver, clause_sql, objective, body):
    """Row 1's NULL `k` puts it in no class of the inner `per t.k` (D5), so group a's sum has
    no member and no value (D68): the reducer around it skips it, and a row reading it
    skips its instance. Its helper had been left a group with no definition -- free -- or
    read where it was absent (an internal error)."""
    columns, rows = ("id", "g", "k"), ((1, "a", None), (2, "b", "m"))
    sql = _review_query(columns, rows, "x(INT)", clause_sql, objective)
    sense = MAXIMIZE_X if objective.startswith("MAXIMIZE") else MINIMIZE_X
    _review_judged(mode_cli, scope_solver, columns, rows, sql, [body], sense)


@pytest.mark.parametrize(
    "columns, rows, objective, body",
    [
        pytest.param(
            ("id", "g", "w"),
            ((1, "a", 1), (2, None, 5), (3, "b", 2)),
            "sum(per t.g: sum(t.w * x) by (t.g))",
            reduce("sum", reduce("sum", Col("w") * X, by=("g",)), per=("g",)),
            id="null-per-key",
        ),
        pytest.param(
            ("id", "g", "h", "w"),
            ((1, "a", "u", 1), (2, "a", None, 5), (3, "b", "u", 2)),
            "sum(per t.g: sum(t.w * x) by (t.g, t.h))",
            reduce("sum", reduce("sum", Col("w") * X, by=("g", "h")), per=("g",)),
            id="null-by-key",
        ),
    ],
)
def test_a_sum_of_group_sums_skips_a_row_in_no_group(decidb_cli, scope_solver, columns, rows, objective, body):
    """Row 2 is in no group of the inner `by` (D5), so it is no member of the objective's sum
    of group sums: the best use of `SUM(x) <= 10` is row 3's weight 2. Read in place as one
    sum (D81), the objective had counted row 2's weight 5."""
    sql = _review_query(columns, rows, "x(INT)", "SUM(x) <= 10", f"MAXIMIZE {objective}")
    clauses = [clause(le(reduce("sum", X), 10))]
    _review_judged(decidb_cli, scope_solver, columns, rows, sql, clauses, Objective(ObjSense.MAXIMIZE, body))


def test_groups_holding_one_value_are_two_variants(decidb_cli, scope_solver):
    """`sum(per (): max(t.v) by (t.g))` over data: groups a and b are two variants -- a
    reducer's `by` key is a signature field (D70, deck p. 37) -- although their maxima are
    both 4, so the bound is 8. The bound side had grouped the variants by value."""
    sql = f"""
        SELECT id, x {table('t', ('id', 'g', 'v'), ((1, 'a', 4), (2, 'b', 4)))}
        DECIDE x(REAL)
        SUCH THAT x <= sum(per (): max(t.v) by (t.g))
        MAXIMIZE sum(x)
        ORDER BY id"""
    rows = table_rows(("id", "g", "v"), ((1, "a", 4), (2, "b", 4)))
    clauses = [clause(le(X, reduce("sum", reduce("max", Col("v"), by=("g",)), per=GLOBAL)))]
    _judged(decidb_cli, scope_solver, sql, rows, REAL_X, clauses)


@pytest.mark.parametrize(
    "mode_cli, clause_sql, body",
    on_highs_too(
        [
            pytest.param(
                "per (): sum(max(when NOT t.c: x) by (t.g)) >= 5",
                clause(ge(reduce("sum", reduce("max", X, when=lambda row: not row["c"], by=("g",))), 5), per=GLOBAL),
                id="nest",
            ),
            pytest.param(
                "x + max(max(when NOT t.c: x) by (t.g)) >= 5",
                clause(ge(X + reduce("max", reduce("max", X, when=lambda row: not row["c"], by=("g",))), 5)),
                id="nest-in-a-row",
            ),
            pytest.param(
                "x + sum(when NOT t.c: x) >= 5",
                clause(ge(X + reduce("sum", X, when=lambda row: not row["c"]), 5)),
                id="one-level",
            ),
        ],
        {"nest", "nest-in-a-row"},
    ),
    indirect=["mode_cli"],
)
def test_a_reducer_left_with_no_member_skips_its_instance(mode_cli, scope_solver, clause_sql, body):
    """Every row has `c`, so the inner `when NOT t.c` keeps none: each group is empty, the
    reducer over them has no member and no value, and every instance reading it is skipped
    (D68, D87), so the clause constrains nothing, which stderr says. A query-wide helper had
    no way to be absent: the nest was called infeasible, and a row reading the helper raised
    an internal error."""
    columns, rows = ("id", "g", "c"), ((1, "a", True), (2, "b", True))
    sql = _review_query(columns, rows, "x(INT)", clause_sql, "MINIMIZE SUM(x)")
    warnings = [f"'{clause_sql}' constrains nothing"]
    answer(mode_cli, sql, warnings)
    _review_judged(mode_cli, scope_solver, columns, rows, sql, [body], MINIMIZE_X)


def test_a_product_with_a_factor_of_no_value_has_none(decidb_cli):
    """Group b keeps no row for `sum(when t.c: x)`, so it has no value, and nor has the
    product `b * sum(...)` on row 2 (D88): row 2's comparison is skipped and x2 keeps its cap
    of 9. Row 1 reads x1 + b1 * x1 <= 5, best at b1 = 0, x1 = 5. The product had read the
    empty group as 0, holding x2 to 5."""
    sql = f"""
        SELECT id, x, b {table('t', ('id', 'g', 'c'), ((1, 'a', True), (2, 'b', False)))}
        DECIDE x(INT), b(BOOL)
        SUCH THAT x <= 9 AND x + b * sum(when t.c: x) by (t.g) <= 5
        MAXIMIZE sum(x) + sum(b)
        ORDER BY id"""
    judge_rows(
        answer(decidb_cli, sql),
        {"x0": range(10), "x1": range(10), "b0": range(2), "b1": range(2)},
        lambda a: a["x0"] + a["b0"] * a["x0"] <= 5,
        lambda a: sum(a.values()),
    )


def test_an_objective_average_counts_the_members_with_a_value(decidb_cli, scope_solver):
    """Rows 3 and 4 read group b's empty `max(when t.c: x)`, so their `abs` has no value and
    the objective's average drops them (D67, D88): it is |x1 - x2| / 2, which pays 2.5 for
    x1 = 5 against 1.5 of the penalty. Over all four rows it would be 1.25, and every x 0."""
    sql = f"""
        SELECT id, x {table('t', ('id', 'g', 'c'), ((1, 'a', True), (2, 'a', True), (3, 'b', False), (4, 'b', False)))}
        DECIDE x(REAL)
        SUCH THAT x <= 5
        MAXIMIZE avg(abs(x - max(when t.c: x) by (t.g))) - 0.3 * sum(x)
        ORDER BY id"""
    rows = table_rows(("id", "g", "c"), ((1, "a", True), (2, "a", True), (3, "b", False), (4, "b", False)))
    largest = reduce("max", X, when=lambda row: row["c"], by=("g",))
    objective = Objective(ObjSense.MAXIMIZE, reduce("avg", Abs(X - largest)) - 0.3 * reduce("sum", X))
    clauses = [clause(le(X, 5))]
    model = AnrModel(rows, REAL_X)
    oracle = model.solve(scope_solver, clauses, objective)
    assert oracle.status == SolverStatus.OPTIMAL, oracle.status
    # The oracle's `abs` of a reducer is a MIP: its optimum is within its own gap.
    reached = judge_language(model, answer(decidb_cli, sql), clauses, objective)
    assert reached == pytest.approx(oracle.objective, abs=ORACLE_GAP)


def test_a_bound_reads_each_column_as_a_field(decidb_cli, scope_solver):
    """`sum(per (): t.a + t.b)` over data reads the fields `t.a` and `t.b` (D83, deck pp. 81,
    110): (1, 2) and (2, 1) are two instances, 3 + 3, although their sums agree. The bound
    side had grouped the instances by the sum."""
    sql = f"""
        SELECT id, x {table('t', ('id', 'g', 'a', 'b'), ((1, 'a', 1, 2), (2, 'a', 2, 1)))}
        DECIDE x(REAL)
        SUCH THAT x <= sum(per (): t.a + t.b)
        MAXIMIZE sum(x)
        ORDER BY id"""
    rows = table_rows(("id", "g", "a", "b"), ((1, "a", 1, 2), (2, "a", 2, 1)))
    clauses = [clause(le(X, reduce("sum", Col("a") + Col("b"), per=GLOBAL)))]
    _judged(decidb_cli, scope_solver, sql, rows, REAL_X, clauses)


@pytest.mark.parametrize(
    "columns, rows, clause_sql, body",
    [
        pytest.param(
            ("id", "depot", "customer", "dispatch", "transit", "demand"),
            ((1, "d1", "c1", 1, 2, 4), (2, "d1", "c1", 2, 1, 4)),
            "x <= sum(per t.customer: max(t.demand) by (t.customer)) by (t.depot, t.dispatch + t.transit)",
            clause(
                le(
                    X,
                    reduce(
                        "sum",
                        reduce("max", Col("demand"), by=("customer",)),
                        per=("customer",),
                        by=lambda row: (row["depot"], row["dispatch"] + row["transit"]),
                    ),
                )
            ),
            id="deck-p24-arrival-day",
        ),
        pytest.param(
            ("id", "k", "g", "v"),
            ((1, "u", "a", 4), (2, "u", "A", 4)),
            "x <= sum(per t.k: max(t.v) by (t.k)) by (upper(t.g))",
            clause(
                le(X, reduce("sum", reduce("max", Col("v"), by=("k",)), per=("k",), by=lambda row: (row["g"].upper(),)))
            ),
            id="function-of-one-column",
        ),
        pytest.param(
            ("id", "k", "w", "v"),
            ((1, "u", 1, 5), (2, "u", 3, 5), (3, "v", 2, 7), (4, "w", 5, 9)),
            "per (): sum(x - sum(per t.k: max(t.v) by (t.k))) by (t.w % 2) <= 20",
            clause(
                le(
                    reduce(
                        "sum",
                        X - reduce("sum", reduce("max", Col("v"), by=("k",)), per=("k",)),
                        by=lambda row: (row["w"] % 2,),
                    ),
                    20,
                ),
                per=GLOBAL,
            ),
            id="inside-a-decision-reducer",
        ),
    ],
)
def test_a_nested_reducer_is_one_field_its_key(decidb_cli, scope_solver, columns, rows, clause_sql, body):
    """A reducer nested in a data reducer with a `per` is a signature field by its key alone
    (deck p. 81), however that key is computed: customer c1 is one class of the group (d1, day
    3), and k = u one class of the odd `t.w % 2` group (rows w = 1, 3, 5), so each counts once.
    The nested value's NULL test, `(t.dispatch + t.transit) IS NULL`, had added the columns it
    reads as fields, so a class counted once per column value: x <= 8 on the deck's p. 24
    shape, and 5 + 5 + 9 for the odd group instead of 5 + 9 (x1 + x2 + x4 <= 77, not 62)."""
    sql = f"""
        SELECT id, x {table('t', columns, rows)}
        DECIDE x(INT)
        SUCH THAT x <= 100 AND {clause_sql}
        MAXIMIZE sum(t.id * x)
        ORDER BY id"""
    clauses = [clause(le(X, 100)), body]
    objective = Objective(ObjSense.MAXIMIZE, reduce("sum", Col("id") * X))
    _judged(decidb_cli, scope_solver, sql, table_rows(columns, rows), INT_X, clauses, objective)
