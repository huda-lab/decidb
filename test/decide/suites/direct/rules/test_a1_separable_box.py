"""A1 (separable box-constrained problem), checked three ways: the independent oracle, the solver path, the direct path.

Every case is one DECIDE query over rows whose decisions do not interact. The oracle builds its own model from the
raw rows, from the bounds and objective coefficients each case states in Python (never from DeciDB's reading of the
SQL). DeciDB then runs the query with `decide_direct_solve='off'` (the solver) and `'require'` (direct solve; a query
the rule does not apply to fails instead of quietly using the solver). The case passes when all three agree:

- the oracle finds the problem feasible: both DeciDB runs return an assignment inside every row's box, whole-numbered
  for INT and BOOL, that reaches the oracle's objective (rows may differ on ties; on the direct path a concave or
  linear row answers the point the tie rule names, `_ruled_end`);
- the oracle finds it infeasible or unbounded: both DeciDB runs raise that error.

The solver has one behavior the oracle cannot derive from the SQL, so each bound states it: a lower bound replaces the
variable's default lower bound of 0 (D41), a constant (`x >= -3`) or data (`x >= lo`), with a constant coefficient or
offset on x or none (`2*x >= -6`, `x + 1 >= -2`). It replaces the default on the rows it has a value on, and under a
`when` on the rows the `when` keeps alone; a NULL `when` keeps no row. A coefficient read from a column (`w*x >= -4`),
whose sign picks the side it binds, leaves the default. `Bound.replaces_default`
pins that, and the cases that use it are the ones that would notice if the two paths ever disagreed about it.

A bare strict bound against a fractional literal on a whole-numbered decision (`x > 0.5`, `x < 2.5`) rounds to the first
whole value inside the bound: `x > 0.5` gives 1 and `x < 2.5` gives 2. The solver once moved the bound by a whole unit
before rounding and got 2 and 1; both paths now share one function for the shift (`DecideStrictBound`). Those cases are
checked against the oracle on the direct path and on the solver path.

What a result comparison cannot see (which plan ran, EXPLAIN, prepared plans, DIAGNOSE, pruning) stays in
`suites/direct/test_rule_conformance.py`.

Note: `oracle_solver` keys each result by the model the test builds (`testkit/oracle/cache.py`), so a change to a case
or to the model builder solves it again, and moving or renaming a test keeps its entries.
"""

import json
import math
import random
from dataclasses import dataclass, replace
from fractions import Fraction

import pytest

from testkit.harness.output import DeciDBCliError
from testkit.oracle.model import ObjSense, VarType

from suites.direct.oracle_common import (
    agree_with_oracle,
    json_plan,
    missing_in_rows,
    outcome as _run_all,
    run as _run,
    same_error_on_both_paths,
    sql_literal,
    values_clause,
)
from testkit.oracle.number_range import writes_number_out_of_range
from testkit.oracle.tolerance import FLOAT, ORACLE_GAP
from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle
from testkit.judge.errors import INFEASIBLE, UNBOUNDED

pytestmark = pytest.mark.usefixtures("unforced_solver")


INF = math.inf
BIG = 1e30  # the oracle reads a bound this large as none

# ---------------------------------------------------------------------------
# Data. Every value is a dyadic rational, so a product or a quotient of two of them is exact in a double.
# ---------------------------------------------------------------------------

COLUMNS = (
    ("id", "INTEGER"),
    ("t", "DOUBLE"),  # a target to move toward
    ("cap", "DOUBLE"),  # a per-row upper bound
    ("lo", "DOUBLE"),  # a per-row lower bound
    ("w", "DOUBLE"),  # a per-row coefficient, with positive, negative and zero values
    ("f", "BOOLEAN"),  # `when` membership
    ("s", "DOUBLE"),  # a per-row score
)
NAMES = [name for name, _ in COLUMNS]


def _row(id, t, cap, lo, w, f, s):
    return dict(id=id, t=t, cap=cap, lo=lo, w=w, f=f, s=s)


ROWS = (
    _row(1, 8.0, 12.0, 2.0, 1.0, True, 2.0),
    _row(2, 8.0, 5.0, -3.0, -1.0, False, -3.0),
    _row(3, -3.0, 10.0, 4.0, 2.0, True, 4.0),
    _row(4, 2.5, 7.5, 0.0, 0.0, False, 0.0),
    _row(5, 6.25, 4.0, 1.5, 0.5, True, -0.5),
)


def _values(rows):
    return values_clause(rows, NAMES, dict(COLUMNS), sql_literal)


# ---------------------------------------------------------------------------
# Bounds, objectives and cases
# ---------------------------------------------------------------------------


def _interval(a, op, rhs, domain):
    """The interval a clause `a*x op rhs` allows x, derived here in Python and not read from DeciDB."""
    whole = domain != "REAL"
    strict = op in ("<", ">")
    if a == 0:
        holds = {"<=": 0 <= rhs, "<": 0 < rhs, ">=": 0 >= rhs, ">": 0 > rhs, "=": 0 == rhs}[op]
        return (-INF, INF) if holds else (INF, -INF)
    value = rhs / a
    if op == "=":
        return (value, value)
    upper_side = (op in ("<=", "<") and a > 0) or (op in (">=", ">") and a < 0)
    if upper_side:
        if strict and whole and not math.isinf(value):
            value = math.ceil(value) - 1
        return (-INF, value)
    if strict and whole and not math.isinf(value):
        value = math.floor(value) + 1
    return (value, INF)


@dataclass(frozen=True)
class Bound:
    #: The clause as written.
    sql: str
    #: (row, domain) -> (lower, upper) this clause puts on the decision on that row.
    box: object
    decision: str = "x"
    #: The solver folds this clause into the variable, replacing its default lower bound of 0 on the rows it keeps.
    replaces_default: bool = False
    #: row -> whether the clause bounds the row: its `when` keeps it (a NULL one keeps none), and no value is NULL.
    keeps: object = lambda row: True


def clause(sql, op, rhs, a=lambda row: 1.0, when=None, replaces=False, decision="x"):
    def box(row, domain):
        if when is not None and not when(row):
            return (-INF, INF)
        # A NULL coefficient or right side skips the row's instance (B1).
        if a(row) is None or rhs(row) is None:
            return (-INF, INF)
        return _interval(a(row), op, rhs(row), domain)

    def keeps(row):
        return (when is None or bool(when(row))) and a(row) is not None and rhs(row) is not None

    return Bound(sql, box, decision, replaces, keeps)


def const(value):
    return lambda row: value


def col(name):
    return lambda row: row[name]


@dataclass(frozen=True)
class Objective:
    sql: str
    maximize: bool
    #: row -> {decision: (a, b)}: the objective function's per-row `a*x^2 + b*x`, before the sense is applied.
    coefficients: object


def objective(sql, maximize, fn):
    return Objective(sql, maximize, fn)


def _masked(row, a, b, mask):
    return (a, b) if mask is None or mask(row) else (0.0, 0.0)


OBJECTIVES = {
    "lin_min": objective("MINIMIZE SUM(s*x)", False, lambda r: {"x": (0.0, r["s"])}),
    "lin_max": objective("MAXIMIZE SUM(s*x)", True, lambda r: {"x": (0.0, r["s"])}),
    "lin_const": objective("MINIMIZE SUM(s*x + 5)", False, lambda r: {"x": (0.0, r["s"])}),
    "lin_sums": objective("MAXIMIZE SUM(s*x) - SUM(w*x)", True, lambda r: {"x": (0.0, r["s"] - r["w"])}),
    "lin_scaled": objective("MINIMIZE 4*SUM(s*x)/2", False, lambda r: {"x": (0.0, 2.0 * r["s"])}),
    "lin_when": objective(
        "MAXIMIZE when f: SUM(s*x)", True, lambda r: {"x": _masked(r, 0.0, r["s"], lambda q: q["f"])}
    ),
    "sq": objective("MINIMIZE SUM(POWER(x - t, 2))", False, lambda r: {"x": (1.0, -2.0 * r["t"])}),
    "sq_plus_nine": objective("MINIMIZE SUM(POWER(x + 9, 2))", False, lambda r: {"x": (1.0, 18.0)}),
    "sq_max": objective("MAXIMIZE SUM(POWER(x - t, 2))", True, lambda r: {"x": (1.0, -2.0 * r["t"])}),
    "sq_neg_max": objective("MAXIMIZE -SUM(POWER(x - t, 2))", True, lambda r: {"x": (-1.0, 2.0 * r["t"])}),
    "sq_neg_min": objective("MINIMIZE SUM(-POWER(x - t, 2))", False, lambda r: {"x": (-1.0, 2.0 * r["t"])}),
    "sq_xx": objective("MINIMIZE SUM(x*x - 2*t*x)", False, lambda r: {"x": (1.0, -2.0 * r["t"])}),
    "sq_times": objective("MINIMIZE SUM((x - t)*(x - t))", False, lambda r: {"x": (1.0, -2.0 * r["t"])}),
    "sq_lin": objective("MINIMIZE SUM(POWER(x - t, 2) + s*x)", False, lambda r: {"x": (1.0, -2.0 * r["t"] + r["s"])}),
    "sq_const": objective("MINIMIZE SUM(POWER(x - t, 2) + 5)", False, lambda r: {"x": (1.0, -2.0 * r["t"])}),
    "sq_scaled": objective("MINIMIZE 3*SUM(POWER(x - t, 2))/2", False, lambda r: {"x": (1.5, -3.0 * r["t"])}),
    "sq_inside": objective("MINIMIZE SUM(2*POWER(x - t, 2) - x)", False, lambda r: {"x": (2.0, -4.0 * r["t"] - 1.0)}),
    "sq_sums": objective(
        "MINIMIZE SUM(POWER(x - t, 2)) + SUM(s*x)", False, lambda r: {"x": (1.0, -2.0 * r["t"] + r["s"])}
    ),
    "sq_inner_w": objective(
        "MINIMIZE SUM(POWER(w*x - t, 2))", False, lambda r: {"x": (r["w"] ** 2, -2.0 * r["w"] * r["t"])}
    ),
    "sq_inner_w_max": objective(
        "MAXIMIZE SUM(POWER(w*x - t, 2))", True, lambda r: {"x": (r["w"] ** 2, -2.0 * r["w"] * r["t"])}
    ),
    "sq_when": objective(
        "MINIMIZE when f: SUM(POWER(x - t, 2))",
        False,
        lambda r: {"x": _masked(r, 1.0, -2.0 * r["t"], lambda q: q["f"])},
    ),
    "sq_lin_when": objective(
        "MINIMIZE when f: SUM(POWER(x - t, 2) + s*x)",
        False,
        lambda r: {"x": _masked(r, 1.0, -2.0 * r["t"] + r["s"], lambda q: q["f"])},
    ),
}


@dataclass(frozen=True)
class Case:
    bounds: tuple
    objective: Objective
    decisions: tuple = (("x", "REAL"),)
    rows: tuple = ROWS


def case(domain, bounds, objective_name, **kwargs):
    return Case(tuple(bounds), OBJECTIVES[objective_name], (("x", domain),), **kwargs)


def _domains(case_):
    return dict(case_.decisions)


def _box(case_, row, decision):
    """The box the oracle gives one decision on one row."""
    domain = _domains(case_)[decision]
    lower, upper = -INF, INF
    replaced = False
    for bound in case_.bounds:
        if bound.decision != decision:
            continue
        lo, up = bound.box(row, domain)
        lower, upper = max(lower, lo), min(upper, up)
        replaced = replaced or (bound.replaces_default and bound.keeps(row))
    if domain == "BOOL":
        return (max(lower, 0.0), min(upper, 1.0))
    # A lower bound replaces the default of 0 on the rows it bounds.
    return (lower if replaced else max(lower, 0.0), upper)


# ---------------------------------------------------------------------------
# Running a case
# ---------------------------------------------------------------------------


def _sql(case_, wrap="plain"):
    declaration = ", ".join(f"{name}({domain})" for name, domain in case_.decisions)
    constraints = " AND ".join(bound.sql for bound in case_.bounds)
    names = ", ".join(name for name, _ in case_.decisions)
    decide = f"DECIDE {declaration} SUCH THAT {constraints} {case_.objective.sql}"
    cols = ", ".join(NAMES)
    source = f"(VALUES {_values(case_.rows)}) t({cols})"
    select = f"SELECT id, {names}"
    without_s = [n for n in NAMES if n != "s"]
    base = f"(VALUES {_values_without(case_.rows, 's')}) t({', '.join(without_s)})"
    scores = f"(VALUES {', '.join('(' + str(r['id']) + ', ' + sql_literal(r['s'], 'DOUBLE') + ')' for r in case_.rows)}) z(id, s)"
    ids = ", ".join(f"({r['id']})" for r in case_.rows)
    middle = case_.rows[len(case_.rows) // 2]["id"]
    if wrap == "plain":
        return f"{select} FROM (FROM {source} {decide}) q ORDER BY id"
    if wrap == "cte_materialized":
        return f"WITH src AS MATERIALIZED (SELECT * FROM {source}) {select} FROM (FROM src {decide}) q ORDER BY id"
    if wrap == "cte_inlined":
        return f"WITH src AS (SELECT * FROM {source}) {select} FROM (FROM src {decide}) q ORDER BY id"
    if wrap == "wide_source":
        wide = f"SELECT *, repeat('p', 200) AS payload, NULL::VARCHAR AS unused FROM {source}"
        return f"{select} FROM (FROM ({wide}) w {decide}) q ORDER BY id"
    if wrap == "joined_source":
        picked = ", ".join("z.s" if n == "s" else f"t.{n}" for n in NAMES)
        joined = f"SELECT {picked} FROM {base} JOIN {scores} ON z.id = t.id"
        return f"{select} FROM (FROM ({joined}) j {decide}) q ORDER BY id"
    if wrap == "correlated_source":
        picked = ", ".join(f"t.{n}" for n in without_s)
        lookup = f"(SELECT z.s FROM {scores} WHERE z.id = t.id) AS s"
        return f"{select} FROM (FROM (SELECT {picked}, {lookup} FROM {base}) u {decide}) q ORDER BY id"
    if wrap == "parent_join":
        return f"{select} FROM (FROM {source} {decide}) q JOIN (VALUES {ids}) k(id) USING (id) ORDER BY id"
    if wrap == "recombined_filters":
        # A filter pushed into the DECIDE input would solve a smaller problem. Rows are independent here, so the
        # answer is the same either way; the point is that the plan still returns every row once.
        return (
            f"WITH solved AS MATERIALIZED (FROM {source} {decide}) "
            f"{select} FROM solved WHERE id < {middle} UNION ALL "
            f"{select} FROM solved WHERE id >= {middle} ORDER BY id"
        )
    raise ValueError(wrap)


def _values_without(rows, dropped):
    return values_clause(rows, [n for n in NAMES if n != dropped], dict(COLUMNS), sql_literal)


def _solve_with_oracle(oracle_solver, case_):
    oracle_solver.create_model("direct_a1_separable_box")
    domains = _domains(case_)
    linear, quadratic = {}, {}
    for decision, domain in case_.decisions:
        for index, row in enumerate(case_.rows):
            lower, upper = _box(case_, row, decision)
            name = f"{decision}_{index}"
            kind = VarType.CONTINUOUS if domain == "REAL" else VarType.INTEGER
            oracle_solver.add_variable(name, kind, max(lower, -BIG), min(upper, BIG))
            for key, (a, b) in case_.objective.coefficients(row).items():
                if key == decision:
                    if b:
                        linear[name] = b
                    if a:
                        quadratic[(name, name)] = a
    sense = ObjSense.MAXIMIZE if case_.objective.maximize else ObjSense.MINIMIZE
    if quadratic:
        oracle_solver.set_quadratic_objective(linear, quadratic, sense)
    else:
        oracle_solver.set_objective(linear, sense)
    return oracle_solver.solve()


def _ruled_end(domain, a, b, lower, upper):
    """The point the tie rule names for a row that minimizes `a*x^2 + b*x` on [lower, upper] with `a <= 0`, derived by
    enumeration and not by the plan's formula: the better end, and among equally good points the one nearest 0 (the lower
    of two as near). A flat objective (`a = b = 0`) takes the point of the box nearest 0. An open end that is best is
    unbounded, which raises and never reaches this."""
    if domain != "REAL":
        lower = lower if math.isinf(lower) else math.ceil(lower)
        upper = upper if math.isinf(upper) else math.floor(upper)
    if a == 0 and b == 0:
        return min(max(0.0, lower), upper)
    if a == 0:
        return upper if b < 0 else lower
    best = min(a * lower * lower + b * lower, a * upper * upper + b * upper)
    return min((c for c in (lower, upper) if a * c * c + b * c == best), key=lambda c: (abs(c), c))


def _check_assignment(case_, rows, columns, oracle, mode):
    names = [name for name, _ in case_.decisions]
    assert columns == ["id", *names], mode
    assert [row[0] for row in rows] == [row["id"] for row in case_.rows], mode
    judge_against_oracle(
        rows,
        columns,
        oracle,
        by_data([(row["id"],) for row in case_.rows], names),
        tolerance=ORACLE_GAP * max(1.0, abs(oracle.objective_value)),
    )
    domains = _domains(case_)
    for result, source in zip(rows, case_.rows):
        for position, decision in enumerate(names, start=1):
            value = result[position]
            domain = domains[decision]
            if domain == "REAL":
                assert isinstance(value, float), (mode, decision, value)
            else:
                assert isinstance(value, int) and not isinstance(value, bool), (mode, decision, value)
            a, b = case_.objective.coefficients(source).get(decision, (0.0, 0.0))
            minimum_a, minimum_b = (-a, -b) if case_.objective.maximize else (a, b)
            if mode == "require" and minimum_a <= 0:
                lower, upper = _box(case_, source, decision)
                ruled = _ruled_end(domain, minimum_a, minimum_b, lower, upper)
                assert value == ruled, (mode, source["id"], decision, value, ruled, (lower, upper))


def _agree(decidb_cli, oracle_solver, case_, wrap="plain"):
    """Runs the case on the oracle and on both DeciDB paths, and checks they agree."""
    sql = _sql(case_, wrap)
    oracle = _solve_with_oracle(oracle_solver, case_)

    def check_assignment(rows, columns, mode):
        _check_assignment(case_, rows, columns, oracle, mode)

    large = writes_number_out_of_range(sql, bounded=[name for name, _ in case_.decisions])
    # An objective whose every coefficient is 0 is 0 whatever the decisions, which the solver path warns of.
    zero = all(c == 0 for row in case_.rows for pair in case_.objective.coefficients(row).values() for c in pair)
    warnings = ["the objective is 0 whatever the decisions"] if zero else ()
    missing = missing_in_rows(" AND ".join(bound.sql for bound in case_.bounds), case_.rows)
    agree_with_oracle(decidb_cli, sql, oracle, check_assignment, number_range=large, warnings=warnings, missing=missing)


# ---------------------------------------------------------------------------
# The case tables
# ---------------------------------------------------------------------------

le, lt, ge, gt, eq = "<=", "<", ">=", ">", "="

A1_CASES = {}


def add(name, domain, bounds, objective_name):
    A1_CASES[name] = case(domain, bounds, objective_name)


UPPER_CAP = clause("x <= cap", le, col("cap"))
LOWER_ZERO_BOX = clause("x BETWEEN 0 AND cap", le, col("cap"))

# --- Constant boxes, REAL ----------------------------------------------------------------------------------------
add("real_default_lower_only_upper", "REAL", [UPPER_CAP], "sq")
add(
    "real_const_both", "REAL", [clause("x >= 1", ge, const(1.0), replaces=True), clause("x <= 6", le, const(6.0))], "sq"
)
add("real_const_equality", "REAL", [clause("x = 2", eq, const(2.0), replaces=True)], "sq")
add("real_const_upper_only", "REAL", [clause("x <= 6", le, const(6.0))], "sq")
add(
    "real_const_negative_lower_replaces_default",
    "REAL",
    [clause("x >= -3", ge, const(-3.0), replaces=True), clause("x <= 9", le, const(9.0))],
    "lin_min",
)
add(
    "real_const_negative_lower_replaces_default_sq",
    "REAL",
    [clause("x >= -3", ge, const(-3.0), replaces=True), clause("x <= cap", le, col("cap"))],
    "sq",
)
add(
    "real_flipped_constant_lower",
    "REAL",
    [clause("-3 <= x", ge, const(-3.0), replaces=True), clause("x <= 9", le, const(9.0))],
    "lin_min",
)
add(
    "real_negative_lower_under_when_intersects",
    "REAL",
    [clause("when f: x >= -3", ge, const(-3.0), when=col("f"), replaces=True), clause("x <= 9", le, const(9.0))],
    "lin_min",
)
# A written lower bound already replaces the default floor, so a negative floor under a `when` beside it lifts nothing.
add(
    "real_floor_under_when_beside_a_written_lower_bound",
    "REAL",
    [
        clause("x >= 1", ge, const(1.0), replaces=True),
        clause("when f: x >= -3", ge, const(-3.0), when=col("f"), replaces=True),
        clause("x <= 9", le, const(9.0)),
    ],
    "lin_min",
)
# An upper bound read from the rows: COUNT(*) has no argument to record.
add("real_upper_is_the_row_count", "REAL", [clause("x <= COUNT(*)", le, const(float(len(ROWS))))], "lin_max")
add(
    "real_column_negative_lower_replaces_default",
    "REAL",
    [clause("x >= lo - 5", ge, lambda r: r["lo"] - 5.0, replaces=True), clause("x <= 9", le, const(9.0))],
    "lin_min",
)
add(
    "real_arithmetic_constant_replaces_default",
    "REAL",
    [clause("x >= 0 - 3", ge, const(-3.0), replaces=True), clause("x <= 9", le, const(9.0))],
    "lin_min",
)
add(
    "real_scaled_lower_replaces_default",
    "REAL",
    [clause("2*x >= -6", ge, const(-6.0), a=const(2.0), replaces=True), clause("x <= 9", le, const(9.0))],
    "lin_min",
)
add(
    "real_negated_upper_replaces_default",
    "REAL",
    [clause("-x <= 3", le, const(3.0), a=const(-1.0), replaces=True), clause("x <= 9", le, const(9.0))],
    "lin_min",
)
add(
    "real_offset_lower_replaces_default",
    "REAL",
    [clause("x + 1 >= -2", ge, const(-3.0), replaces=True), clause("x <= 9", le, const(9.0))],
    "lin_min",
)
add(
    "real_several_lowers",
    "REAL",
    [
        clause("x >= -1", ge, const(-1.0), replaces=True),
        clause("x >= lo", ge, col("lo"), replaces=True),
        clause("x <= cap", le, col("cap")),
    ],
    "sq",
)
add(
    "real_several_uppers",
    "REAL",
    [
        clause("x <= 6", le, const(6.0)),
        clause("x <= cap", le, col("cap")),
        clause("x <= 3 + lo", le, lambda r: 3.0 + r["lo"]),
    ],
    "sq_max",
)

# --- Row-valued bounds, with and without a `when` ---------------------------------------------------------------------
add(
    "real_column_lower_upper",
    "REAL",
    [clause("x >= lo", ge, col("lo"), replaces=True), clause("x <= cap", le, col("cap"))],
    "sq",
)
add(
    "real_column_equality_when",
    "REAL",
    [clause("when f: x = lo", eq, col("lo"), when=col("f"), replaces=True), clause("x <= cap", le, col("cap"))],
    "sq",
)
add(
    "real_upper_when",
    "REAL",
    [clause("when f: x <= 1", le, const(1.0), when=col("f")), clause("x <= 9", le, const(9.0))],
    "sq_lin",
)
add(
    "real_cap_when",
    "REAL",
    [clause("when f: x <= cap", le, col("cap"), when=col("f")), clause("x <= 20", le, const(20.0))],
    "sq_max",
)
add(
    "real_lower_when",
    "REAL",
    [clause("when f: x >= lo", ge, col("lo"), when=col("f"), replaces=True), clause("x <= cap", le, col("cap"))],
    "sq",
)
add(
    "real_two_whens",
    "REAL",
    [
        clause("when f: x >= 2", ge, const(2.0), when=col("f"), replaces=True),
        clause("when id > 3: x <= 3", le, const(3.0), when=lambda r: r["id"] > 3),
        clause("x <= 9", le, const(9.0)),
    ],
    "lin_min",
)

# --- Coefficient forms -----------------------------------------------------------------------------------------------
add("real_scaled_upper", "REAL", [clause("2*x <= cap", le, col("cap"), a=const(2.0))], "lin_max")
add("real_negated_lower", "REAL", [clause("-x >= -cap", ge, lambda r: -r["cap"], a=const(-1.0))], "lin_max")
add("real_reversed_sides", "REAL", [clause("cap >= x", le, col("cap"))], "lin_max")
add("real_offset_upper", "REAL", [clause("x - 3 <= 0", le, const(3.0))], "lin_max")
add("real_offset_column", "REAL", [clause("x + 1 <= cap", le, lambda r: r["cap"] - 1.0)], "lin_max")
add(
    "real_row_coefficient_upper",
    "REAL",
    [clause("w*x <= cap", le, col("cap"), a=col("w")), clause("x <= 100", le, const(100.0))],
    "sq",
)
add(
    "real_row_coefficient_lower",
    "REAL",
    [clause("w*x >= -cap", ge, lambda r: -r["cap"], a=col("w")), clause("x <= 100", le, const(100.0))],
    "lin_min",
)
add(
    "real_zero_coefficient_holds",
    "REAL",
    [clause("w*x <= 5", le, const(5.0), a=col("w")), clause("x <= 4", le, const(4.0))],
    "lin_max",
)
add(
    "real_zero_constant_coefficient_holds",
    "REAL",
    [clause("0*x <= 5", le, const(5.0), a=const(0.0)), clause("x <= 4", le, const(4.0))],
    "lin_max",
)
add("real_like_terms", "REAL", [clause("2*x + 3*x <= cap", le, col("cap"), a=const(5.0))], "lin_max")

# --- Infeasible and unbounded ---------------------------------------------------------------------------------------
add("unbounded_concave", "REAL", [clause("x >= 0", ge, const(0.0), replaces=True)], "sq_neg_min")
add("unbounded_convex_max", "REAL", [clause("x >= 0", ge, const(0.0), replaces=True)], "sq_max")
add("unbounded_one_row", "REAL", [clause("when f: x <= cap", le, col("cap"), when=col("f"))], "lin_min")
add(
    "optimal_when_the_open_row_is_outside_the_objective",
    "REAL",
    [clause("when f: x <= cap", le, col("cap"), when=col("f"))],
    "lin_when",
)

# --- Objectives, REAL, over a box ------------------------------------------------------------------------------------
for objective_name in OBJECTIVES:
    add(
        f"real_objective_{objective_name}",
        "REAL",
        [clause("x >= 0", ge, const(0.0), replaces=True), clause("x <= cap", le, col("cap"))],
        objective_name,
    )
add(
    "real_linear_zero_slope",
    "REAL",
    [clause("x >= 1", ge, const(1.0), replaces=True), clause("x <= cap", le, col("cap"))],
    "lin_when",
)

# --- INT -------------------------------------------------------------------------------------------------------------
INT_BOX = [clause("x >= 0", ge, const(0.0), replaces=True), clause("x <= cap", le, col("cap"))]
for objective_name in ("lin_min", "lin_max", "sq", "sq_max"):
    add(f"int_objective_{objective_name}", "INT", INT_BOX, objective_name)
add("int_fractional_cap", "INT", [clause("x <= cap/3", le, lambda r: r["cap"] / 3.0)], "lin_max")
add(
    "int_fractional_lower",
    "INT",
    [clause("x >= lo/3", ge, lambda r: r["lo"] / 3.0, replaces=True), clause("x <= cap", le, col("cap"))],
    "lin_min",
)
add(
    "int_fractional_constants",
    "INT",
    [clause("x >= 0.5", ge, const(0.5), replaces=True), clause("x <= 6.5", le, const(6.5))],
    "sq",
)
add(
    "int_empty_window",
    "INT",
    [clause("x >= 0.3", ge, const(0.3), replaces=True), clause("x <= 0.7", le, const(0.7))],
    "lin_min",
)
add("int_equality_whole", "INT", [clause("x = 2", eq, const(2.0), replaces=True)], "lin_min")
add(
    "int_strict_whole_constants",
    "INT",
    [clause("x > 1", gt, const(1.0), replaces=True), clause("x < 7", lt, const(7.0))],
    "sq",
)
add("int_strict_column", "INT", [clause("x < cap", lt, col("cap"))], "lin_max")
add(
    "int_strict_lower_column",
    "INT",
    [clause("x > lo", gt, col("lo"), replaces=True), clause("x <= cap", le, col("cap"))],
    "lin_min",
)
add(
    "int_strict_when",
    "INT",
    [clause("when f: x < 2.5", lt, const(2.5), when=col("f")), clause("x <= 7", le, const(7.0))],
    "lin_max",
)
add("int_strict_affine", "INT", [clause("2*x < cap", lt, col("cap"), a=const(2.0))], "lin_max")
add(
    "int_strict_affine_lower",
    "INT",
    [clause("2*x > lo", gt, col("lo"), a=const(2.0), replaces=True), clause("x <= cap", le, col("cap"))],
    "lin_min",
)
add(
    "int_row_coefficient_upper",
    "INT",
    [clause("w*x <= cap", le, col("cap"), a=col("w")), clause("x <= 50", le, const(50.0))],
    "lin_max",
)
add("int_row_coefficient_fraction", "INT", [clause("3*x <= cap", le, col("cap"), a=const(3.0))], "lin_max")
add("int_row_coefficient_negative", "INT", [clause("-3*x >= -cap", ge, lambda r: -r["cap"], a=const(-3.0))], "lin_max")
add("int_tie_half", "INT", [clause("x <= 9", le, const(9.0))], "sq_scaled")
add(
    "int_negative_lower",
    "INT",
    [clause("x >= -4", ge, const(-4.0), replaces=True), clause("x <= 4", le, const(4.0))],
    "sq_inner_w",
)
add(
    "int_negative_lower_column_replaces_default",
    "INT",
    [clause("x >= lo - 6", ge, lambda r: r["lo"] - 6.0, replaces=True), clause("x <= 4", le, const(4.0))],
    "lin_min",
)
add("int_large_bound", "INT", [clause("x <= 1000000000000", le, const(1e12))], "lin_when")
add(
    "int_upper_when_default_open",
    "INT",
    [clause("when f: x <= 3", le, const(3.0), when=col("f")), clause("x <= 10", le, const(10.0))],
    "lin_max",
)

# --- BOOL ------------------------------------------------------------------------------------------------------------
BOOL_BOX = [clause("x <= 1", le, const(1.0))]
for objective_name in ("lin_min", "lin_max", "sq"):
    add(f"bool_objective_{objective_name}", "BOOL", BOOL_BOX, objective_name)
add("bool_fixed_one", "BOOL", [clause("x = 1", eq, const(1.0), replaces=True)], "lin_min")
add("bool_fixed_zero", "BOOL", [clause("x <= 0", le, const(0.0))], "lin_max")
add(
    "bool_fixed_when",
    "BOOL",
    [clause("when f: x = 1", eq, const(1.0), when=col("f"), replaces=False), clause("x <= 1", le, const(1.0))],
    "lin_min",
)
add("bool_fractional_cap", "BOOL", [clause("x <= cap/10", le, lambda r: r["cap"] / 10.0)], "lin_max")
add("bool_strict_upper", "BOOL", [clause("x < 1", lt, const(1.0))], "lin_max")
add("bool_strict_lower", "BOOL", [clause("x > 0", gt, const(0.0), replaces=True)], "lin_min")
add("bool_scaled", "BOOL", [clause("2*x <= 1", le, const(1.0), a=const(2.0))], "lin_max")
add("bool_row_coefficient", "BOOL", [clause("w*x <= 1", le, const(1.0), a=col("w"))], "lin_max")
# A written lower bound below 0 never moves a BOOL out of {0, 1}.
add("bool_lower_below_zero", "BOOL", [clause("x >= -1", ge, const(-1.0), replaces=True)], "lin_min")

# --- Several independent decisions -----------------------------------------------------------------------------------
A1_CASES["two_decisions_mixed"] = Case(
    (
        clause("x >= 0", ge, const(0.0), replaces=True),
        clause("x <= cap", le, col("cap")),
        clause("y >= 0", ge, const(0.0), replaces=True, decision="y"),
        clause("y <= 5", le, const(5.0), decision="y"),
    ),
    Objective(
        "MINIMIZE SUM(POWER(x - t, 2)) + SUM(s*y)",
        False,
        lambda r: {"x": (1.0, -2.0 * r["t"]), "y": (0.0, r["s"])},
    ),
    (("x", "REAL"), ("y", "INT")),
)
A1_CASES["three_decisions_all_domains"] = Case(
    (
        clause("x <= cap", le, col("cap")),
        clause("y <= 4", le, const(4.0), decision="y"),
        clause("z <= 1", le, const(1.0), decision="z"),
    ),
    Objective(
        "MAXIMIZE SUM(s*x) + SUM(w*y) + SUM(t*z)",
        True,
        lambda r: {"x": (0.0, r["s"]), "y": (0.0, r["w"]), "z": (0.0, r["t"])},
    ),
    (("x", "REAL"), ("y", "INT"), ("z", "BOOL")),
)
A1_CASES["decision_unused_in_objective"] = Case(
    (
        clause("x <= cap", le, col("cap")),
        clause("y >= 2", ge, const(2.0), replaces=True, decision="y"),
        clause("y <= 8", le, const(8.0), decision="y"),
    ),
    Objective("MAXIMIZE SUM(s*x)", True, lambda r: {"x": (0.0, r["s"])}),
    (("x", "REAL"), ("y", "INT")),
)

# An objective with a `when` over a sum of parts: every part shares the one membership mask. And a part with two terms
# that read no decision: each is validated on its own.
A1_CASES["real_objective_parenthesized_sums_when"] = Case(
    (LOWER_ZERO_BOX,),
    Objective(
        "MINIMIZE when f: (SUM(POWER(x - t, 2)) + SUM(s*x))",
        False,
        lambda r: {"x": _masked(r, 1.0, -2.0 * r["t"] + r["s"], lambda q: q["f"])},
    ),
    (("x", "REAL"),),
)
# A zero slope over a box that is open below (a written -1e30 is no bound): the answer is 0 clamped into the box.
A1_CASES["real_zero_slope_open_below"] = Case(
    (clause("x >= -1e30", ge, const(-1e30), replaces=True), clause("x <= lo", le, col("lo"))),
    Objective("MAXIMIZE SUM(0*x)", True, lambda r: {"x": (0.0, 0.0)}),
    (("x", "REAL"),),
)

# A tie takes the point of the box nearest 0. A flat objective: every point of the box is optimal, whether the box lies
# across 0, below it, or is open above.
FLAT = Objective("MAXIMIZE SUM(0*x)", True, lambda r: {"x": (0.0, 0.0)})
for _domain in ("REAL", "INT"):
    A1_CASES[f"{_domain.lower()}_flat_objective_across_zero"] = Case(
        (clause("x >= -3", ge, const(-3.0), replaces=True), clause("x <= cap", le, col("cap"))),
        FLAT,
        (("x", _domain),),
    )
    A1_CASES[f"{_domain.lower()}_flat_objective_below_zero"] = Case(
        (clause("x >= -9", ge, const(-9.0), replaces=True), clause("x <= -2", le, const(-2.0))),
        FLAT,
        (("x", _domain),),
    )
    A1_CASES[f"{_domain.lower()}_flat_objective_open_above"] = Case(
        (clause("x >= -3", ge, const(-3.0), replaces=True),), FLAT, (("x", _domain),)
    )
# Two equal ends of a concave objective: -(x - t)^2 on [-4, cap] has f(-4) = f(cap) when t is the middle. Row 1's upper
# end is the nearer to 0, row 2's lower end is, and row 3's two ends are as near, which takes the lower.
TIE_ROWS = (
    _row(1, -1.0, 2.0, 0.0, 1.0, True, 0.0),
    _row(2, 2.0, 8.0, 0.0, 1.0, True, 0.0),
    _row(3, 0.0, 4.0, 0.0, 1.0, True, 0.0),
)
for _domain in ("REAL", "INT"):
    A1_CASES[f"{_domain.lower()}_concave_equal_ends"] = Case(
        (clause("x >= -4", ge, const(-4.0), replaces=True), UPPER_CAP),
        OBJECTIVES["sq_neg_min"],
        (("x", _domain),),
        rows=TIE_ROWS,
    )
A1_CASES["real_objective_two_constant_terms"] = Case(
    (LOWER_ZERO_BOX,),
    Objective("MINIMIZE SUM(s*x + 5 + w)", False, lambda r: {"x": (0.0, r["s"])}),
    (("x", "REAL"),),
)

# A NULL is dropped where it is read (B1), each on its own row: row 2's score, row 3's target, row 4's cap and row 5's
# weight. A NULL bound or coefficient skips the row's instance, and a NULL in an objective summand drops the summand.
NULL_ROWS = (
    ROWS[0],
    dict(ROWS[1], s=None),
    dict(ROWS[2], t=None),
    dict(ROWS[3], cap=None),
    dict(ROWS[4], w=None),
)


A1_CASES["null_bound_and_coefficient_skip_their_instance"] = Case(
    (
        UPPER_CAP,
        clause("w*x <= cap + lo", le, lambda r: None if r["cap"] is None else r["cap"] + r["lo"], a=col("w")),
    ),
    Objective("MAXIMIZE SUM(s*x)", True, lambda r: {"x": (0.0, 0.0 if r["s"] is None else r["s"])}),
    rows=NULL_ROWS,
)
# A NULL lower bound is no bound, so row 1 keeps the default of 0, while the others go down to `lo - 5`.
A1_CASES["real_null_lower_column_keeps_default"] = Case(
    (clause("x >= lo - 5", ge, lambda r: None if r["lo"] is None else r["lo"] - 5.0, replaces=True),),
    OBJECTIVES["sq_plus_nine"],
    rows=(dict(ROWS[0], lo=None),) + ROWS[1:],
)
# A NULL `when` keeps no row, so a negative floor under it leaves the default of 0 there (rows 3 and 5), while row 1,
# where the `when` holds, takes -3. Row 3's score is positive, so the default floor decides its answer.
NULL_WHEN_ROWS = (ROWS[0], ROWS[1], dict(ROWS[2], f=None), ROWS[3], dict(ROWS[4], f=None))
A1_CASES["real_negative_lower_under_null_when_keeps_default"] = Case(
    (clause("when f: x >= -3", ge, const(-3.0), when=col("f"), replaces=True), clause("x <= 9", le, const(9.0))),
    OBJECTIVES["lin_min"],
    (("x", "REAL"),),
    rows=NULL_WHEN_ROWS,
)
# An upper bound below 0 beside a negative floor under a `when`: the early check of the built-in domain counts the floor
# as lowering the default, so both paths leave the query to the solve. With every row kept the box [-3, -2] holds a
# value; with a row the `when` leaves out, that row's default floor of 0 is above its upper bound.
UPPER_BELOW_ZERO = (
    clause("x <= -2", le, const(-2.0)),
    clause("when f: x >= -3", ge, const(-3.0), when=col("f"), replaces=True),
)
A1_CASES["real_upper_below_zero_with_every_row_kept"] = Case(
    UPPER_BELOW_ZERO, OBJECTIVES["lin_min"], (("x", "REAL"),), rows=tuple(dict(row, f=True) for row in ROWS)
)
A1_CASES["real_upper_below_zero_with_a_row_the_when_leaves_out"] = Case(
    UPPER_BELOW_ZERO, OBJECTIVES["lin_min"], (("x", "REAL"),)
)
A1_CASES["null_like_terms_drop_the_whole_summand"] = Case(
    (UPPER_CAP,),
    Objective(
        "MAXIMIZE SUM(s*x - w*x)",
        True,
        lambda r: {"x": (0.0, 0.0 if r["s"] is None or r["w"] is None else r["s"] - r["w"])},
    ),
    rows=NULL_ROWS,
)
A1_CASES["null_target_drops_the_square"] = Case(
    (UPPER_CAP,),
    Objective(
        "MINIMIZE SUM(POWER(x - t, 2))",
        False,
        lambda r: {"x": (0.0, 0.0) if r["t"] is None else (1.0, -2.0 * r["t"])},
    ),
    rows=NULL_ROWS,
)

# A bare strict bound against a fractional literal on a whole-numbered decision (the solver once moved it by a whole unit
# before rounding). Checked against the oracle on the direct path and on the solver path.
SOLVER_OFF_BY_ONE = {
    "int_strict_lower_fraction": case(
        "INT", [clause("x > 0.5", gt, const(0.5), replaces=True), clause("x <= 9", le, const(9.0))], "lin_min"
    ),
    "int_strict_upper_fraction": case(
        "INT", [clause("x >= 0", ge, const(0.0), replaces=True), clause("x < 2.5", lt, const(2.5))], "lin_max"
    ),
    "int_strict_both_fractions": case(
        "INT", [clause("x > 1.5", gt, const(1.5), replaces=True), clause("x < 6.5", lt, const(6.5))], "sq"
    ),
    "int_strict_fraction_quadratic": case(
        "INT", [clause("x > 0.25", gt, const(0.25), replaces=True), clause("x < 3.75", lt, const(3.75))], "sq_scaled"
    ),
    "bool_strict_lower_fraction": case("BOOL", [clause("x > 0.5", gt, const(0.5), replaces=True)], "lin_min"),
    "bool_strict_upper_fraction": case("BOOL", [clause("x < 1.5", lt, const(1.5))], "lin_max"),
}


@pytest.mark.parametrize("name", sorted(A1_CASES))
def test_a1_oracle_solver_and_direct_agree(decidb_cli, oracle_solver, name):
    _agree(decidb_cli, oracle_solver, A1_CASES[name])


@pytest.mark.parametrize("name", sorted(SOLVER_OFF_BY_ONE))
def test_a1_reads_a_fractional_strict_bound_correctly(decidb_cli, oracle_solver, name):
    _agree(decidb_cli, oracle_solver, SOLVER_OFF_BY_ONE[name])


# The same problem inside a parent query. One base case meets every context; a context does not interact with the kind
# of bound.
CONTEXTS = (
    "cte_materialized",
    "cte_inlined",
    "wide_source",
    "joined_source",
    "correlated_source",
    "parent_join",
    "recombined_filters",
)
CONTEXT_CASES = [(base, wrap) for base in ("real_objective_sq_when", "two_decisions_mixed") for wrap in CONTEXTS]


@pytest.mark.parametrize("base,wrap", CONTEXT_CASES)
def test_a1_agrees_inside_a_parent_context(decidb_cli, oracle_solver, base, wrap):
    _agree(decidb_cli, oracle_solver, A1_CASES[base], wrap=wrap)


# Targets under 0.89, so that b = -2 * 1e308 * t is finite: 2 * 1e308 passes a DOUBLE. Both signs, and a tie-free
# rounding for a whole number (0.75 -> 1, -0.75 -> -1, 0.25 -> 0).
HUGE_FACTOR_ROWS = (
    _row(1, 0.75, 9.0, -3.0, 1.0, True, 0.0),
    _row(2, -0.75, 9.0, -3.0, 1.0, True, 0.0),
    _row(3, 0.25, 9.0, -3.0, 1.0, True, 0.0),
)


@pytest.mark.parametrize("domain", ["REAL", "INT"])
def test_a1_a_square_factor_of_1e308_has_the_turning_point_of_the_factor_one_problem(decidb_cli, oracle_solver, domain):
    # Multiplying the objective by a positive constant leaves its minimizer where it was, so the oracle solves the
    # factor-1 problem. 2 * a passes a DOUBLE for a = 1e308; the turning point is (-0.5 * b) / a, and for a whole number
    # ceil((-0.5 * b - 0.5 * a) / a), neither of which does.
    unit = case(
        domain,
        [clause("x >= -3", ge, const(-3.0), replaces=True), clause("x <= cap", le, col("cap"))],
        "sq",
        rows=HUGE_FACTOR_ROWS,
    )
    oracle = _solve_with_oracle(oracle_solver, unit)
    huge = replace(
        unit, objective=Objective("MINIMIZE SUM(1e308 * POWER(x - t, 2))", False, unit.objective.coefficients)
    )
    rows, columns = _run(decidb_cli, _sql(huge), "require")
    _check_assignment(unit, rows, columns, oracle, "require")


def test_a1_empty_source_returns_no_rows_whatever_the_bounds_say(decidb_cli):
    for bounds in ("x >= 5 AND x <= 3", "x >= 0"):
        for objective_sql in ("MAXIMIZE SUM(x)", "MINIMIZE SUM(POWER(x - 1, 2))", ""):
            sql = (
                "SELECT id, x FROM (SELECT 1 AS id, 1.0 AS t WHERE false) "
                f"DECIDE x(REAL) SUCH THAT {bounds} {objective_sql}"
            )
            for mode in ("off", "require"):
                assert _run(decidb_cli, sql, mode)[0] == []


def test_a1_binder_rejects_strict_bounds_on_real_before_direct_solve_is_asked(decidb_cli):
    for mode in ("off", "require"):
        decidb_cli.assert_error_at(
            f"SET decide_direct_solve='{mode}'; "
            "SELECT x FROM (SELECT 1 AS id) DECIDE x(REAL) SUCH THAT x < 3 MAXIMIZE SUM(x)",
            kind="Not implemented Error",
            at="x < 3",
        )


# ---------------------------------------------------------------------------
# Errors: both paths must raise
# ---------------------------------------------------------------------------


def _problem(
    rows, bounds="x BETWEEN 0 AND cap", obj="MINIMIZE SUM(POWER(x - t, 2))", decl="x(REAL)", tail="ORDER BY id"
):
    return (
        f"SELECT id, x FROM (SELECT * FROM (VALUES {_values(rows)}) v({', '.join(NAMES)})) "
        f"DECIDE {decl} SUCH THAT {bounds} {obj} {tail}"
    )


def _with(index, **changes):
    rows = [dict(row) for row in ROWS]
    rows[index].update(changes)
    return rows


def _late(decide_text, t_sql="1.0"):
    """A 5,000-row problem whose target is built by the given SQL. Rows 0 to 4998 are ordinary."""
    return f"SELECT i, x FROM (SELECT i, {t_sql} AS t, 10.0 AS cap FROM range(5000) r(i)) DECIDE {decide_text}"


# name -> (sql, the verdict or the (kind, place) of the error both paths raise).
A1_ERROR_CASES = {
    "unbounded_linear_max": (_problem(ROWS, bounds="x >= 0", obj="MAXIMIZE SUM(x)"), UNBOUNDED),
    "unbounded_cap_is_1e20": (_problem(ROWS, bounds="x <= 1e20", obj="MAXIMIZE SUM(x)"), UNBOUNDED),
    "unbounded_row_cap_is_1e20": (_problem(_with(1, cap=1e20), bounds="x <= cap", obj="MAXIMIZE SUM(x)"), UNBOUNDED),
    "unbounded_row_cap_infinite": (_problem(_with(1, cap=INF), bounds="x <= cap", obj="MAXIMIZE SUM(x)"), UNBOUNDED),
    "int_just_beyond_2_53": (
        _problem(ROWS, decl="x(INT)", bounds="x <= 9007199254740994 AND x >= 0", obj="MAXIMIZE SUM(x)"),
        ("Invalid Input Error", "x(INT)"),
    ),
}


@pytest.mark.parametrize("name", sorted(A1_ERROR_CASES))
def test_a1_error_cases_fail_on_both_paths(decidb_cli, name):
    sql, expected = A1_ERROR_CASES[name]
    # An answer beyond the whole-number range is raised after the solve, so the solver's model held the bound.
    same_error_on_both_paths(decidb_cli, sql, expected, number_range=name == "int_just_beyond_2_53")


def test_a1_late_bad_row_raises_under_count_and_where(decidb_cli):
    inner = _late(
        "x(REAL) SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - t, 2))",
        t_sql="CASE WHEN i = 4999 THEN 'NaN'::DOUBLE ELSE 1.0 END",
    )
    for outer in (f"SELECT COUNT(*) FROM ({inner}) q", f"SELECT i FROM ({inner}) q WHERE i = 0"):
        decidb_cli.assert_error_at(
            f"SET decide_direct_solve='require'; {outer}", kind="Invalid Input Error", at="x - t"
        )
    assert _run(decidb_cli, f"SELECT i FROM ({inner}) q LIMIT 0", "require")[0] == []


def test_a1_an_unused_decision_still_raises(decidb_cli):
    # The solver reads the whole problem even when no column of x is selected.
    sql = f"SELECT id FROM ({_problem(ROWS, bounds='x >= 0', obj='MAXIMIZE SUM(x)', tail='')}) q"
    for mode in ("off", "require"):
        with pytest.raises(DeciDBCliError, match=UNBOUNDED):
            _run(decidb_cli, sql, mode)


# ---------------------------------------------------------------------------
# Values the oracle cannot hold: direct solve is compared with the solver path alone
# ---------------------------------------------------------------------------

BOUNDARY_CASES = {
    "infinite_cap_is_no_bound": _problem(_with(1, cap=INF), bounds="x <= cap AND x >= 0"),
    "infinite_cap_when_excluded": _problem(_with(1, cap=INF), bounds="when f: x <= cap AND x >= 0 AND x <= 20"),
    "negative_infinite_lower_keeps_default": _problem(_with(1, lo=-INF), bounds="x >= lo AND x <= cap"),
    # A literal floor of -inf replaces the default of 0, as -1e30 does (D41): row 2 reaches t = -3.
    "negative_infinite_constant_lower_frees_x": _problem(ROWS, bounds="x >= ('-Infinity'::DOUBLE) AND x <= cap"),
    "row_lower_1e25": _problem(_with(1, cap=1e25), bounds="x >= cap", obj="MINIMIZE SUM(x)"),
    "int_exactly_2_53": _problem(ROWS, decl="x(INT)", bounds="x <= 9007199254740992 AND x >= 0", obj="MAXIMIZE SUM(x)"),
    "int_2_53_minus_1": _problem(ROWS, decl="x(INT)", bounds="x <= 9007199254740991 AND x >= 0", obj="MAXIMIZE SUM(x)"),
    "int_large_whole_bound": _problem(
        ROWS, decl="x(INT)", bounds="x <= 1000000000000000 AND x >= 0", obj="MAXIMIZE SUM(x)"
    ),
    "int_negative_2_53": _problem(
        ROWS, decl="x(INT)", bounds="x >= -9007199254740992 AND x <= 0", obj="MINIMIZE SUM(x)"
    ),
    # 4.3 / 0.1 is 42.99999999999999 in a double, but DuckDB reads 0.1 * 43 <= 4.3 in DECIMAL, where it holds: 43.
    "int_upper_quotient_just_below_a_whole_number": _problem(
        ROWS, decl="x(INT)", bounds="0.1*x <= 4.3 AND x >= 0", obj="MAXIMIZE SUM(x)"
    ),
    "real_large_values": _problem(ROWS, bounds="x <= 1e17 AND x >= 0", obj="MAXIMIZE SUM(x)"),
    "real_tiny_quadratic": _problem(ROWS, bounds="x <= 1e6 AND x >= 0", obj="MINIMIZE SUM(1e-9*POWER(x - t, 2))"),
    "decimal_source": (
        "SELECT id, x FROM (SELECT 1 AS id, 2.50::DECIMAL(9,2) AS t, 4.00::DECIMAL(9,2) AS cap) "
        "DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - t, 2))"
    ),
    "float_source": (
        "SELECT id, x FROM (SELECT 1 AS id, 2.5::FLOAT AS t, 4.0::FLOAT AS cap) "
        "DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - t, 2))"
    ),
    "tinyint_source": (
        "SELECT id, x FROM (SELECT 1 AS id, 3::TINYINT AS t, 9::TINYINT AS cap) "
        "DECIDE x(INT) SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - t, 2))"
    ),
    "hugeint_source": (
        "SELECT id, x FROM (SELECT 1 AS id, 25::HUGEINT AS t, 40::HUGEINT AS cap) "
        "DECIDE x(INT) SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - t, 2))"
    ),
    "unsigned_bigint_source": (
        "SELECT id, x FROM (SELECT 1 AS id, 25::UBIGINT AS t, 40::UBIGINT AS cap) "
        "DECIDE x(INT) SUCH THAT x BETWEEN 0 AND cap MINIMIZE SUM(POWER(x - t, 2))"
    ),
    "boolean_column_bound_int": (
        "SELECT id, x FROM (SELECT * FROM (VALUES (1, true, 2.0::DOUBLE), (2, false, 3.0::DOUBLE)) v(id, f, s)) "
        "DECIDE x(INT) SUCH THAT x <= f MAXIMIZE SUM(s*x)"
    ),
    "boolean_column_bound_bool": (
        "SELECT id, x FROM (SELECT * FROM (VALUES (1, true, 2.0::DOUBLE), (2, false, 3.0::DOUBLE)) v(id, f, s)) "
        "DECIDE x(BOOL) SUCH THAT x >= f MINIMIZE SUM(s*x)"
    ),
    "scalar_subquery_bound": (
        "SELECT id, x FROM (SELECT * FROM (VALUES (1, 2.0::DOUBLE), (2, -3.0::DOUBLE)) v(id, s)) "
        "DECIDE x(REAL) SUCH THAT x <= (SELECT 5) AND x >= 0 MAXIMIZE SUM(s*x)"
    ),
    "ties_two_equal_integers": _problem(
        ROWS, decl="x(INT)", bounds="x BETWEEN 0 AND 9", obj="MINIMIZE SUM(POWER(x - 2.5, 2))"
    ),
}


@pytest.mark.parametrize("name", sorted(BOUNDARY_CASES))
def test_a1_boundary_values_read_like_the_solver(decidb_cli, name):
    sql = BOUNDARY_CASES[name]
    direct = _run_all(decidb_cli, sql, "require")
    solver = _run_all(decidb_cli, sql, "off", writes_number_out_of_range(sql))
    assert direct[0] != "error" or "decide_direct_solve is 'require'" not in direct[1], "no rule applied to the query"
    assert _all_close(direct, solver), (direct, solver)


def _all_close(left, right):
    if left[0] != right[0]:
        return False
    if left[0] == "error":
        return left[1] == right[1]
    if len(left[1]) != len(right[1]):
        return False
    for a_row, b_row in zip(left[1], right[1]):
        for a, b in zip(a_row, b_row):
            if isinstance(a, float) and isinstance(b, float):
                if abs(a - b) > FLOAT * max(1.0, abs(a)):
                    return False
            elif a != b:
                return False
    return True


# ---------------------------------------------------------------------------
# The exact reference: random per-row problems against exact arithmetic
# ---------------------------------------------------------------------------


def _exact_best(domain, a, b, lower, upper):
    """The exact optimum of `a*x^2 + b*x` on [lower, upper], with values as Fractions. Returns the smallest argmin."""
    f = lambda x: a * x * x + b * x
    candidates = {lower, upper}
    if a > 0:
        turning = -b / (2 * a)
        if domain == "REAL":
            candidates.add(min(max(turning, lower), upper))
        else:
            for x in (math.floor(turning) - 1, math.floor(turning), math.floor(turning) + 1, math.floor(turning) + 2):
                if lower <= x <= upper:
                    candidates.add(Fraction(x))
    return min(candidates, key=lambda x: (f(x), x))


@pytest.mark.parametrize("domain", ["REAL", "INT", "BOOL"])
@pytest.mark.parametrize("seed", [3, 4])
def test_a1_matches_exact_arithmetic_on_random_rows(decidb_cli, domain, seed):
    rng = random.Random(seed * 1000 + len(domain))
    rows = []
    for index in range(150):
        w = rng.choice([-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0, 4.0])
        t = rng.randrange(-40, 80) / 4.0
        s = rng.randrange(-12, 12) / 4.0
        # Whole-number bounds for INT keep every row feasible; REAL rows take half steps.
        step = 1.0 if domain == "INT" else 0.5
        lo = rng.randrange(-8, 8) * step
        cap = max(lo, 0.0) + rng.randrange(0, 24) * step
        rows.append(_row(index, t, cap, lo, w, True, s))
    # Per row: minimize w^2 x^2 - 2 w t x + s x over [lo, cap], or the BOOL box.
    bounds = "x >= lo AND x <= cap" if domain != "BOOL" else "x <= 1"
    sql = _problem(rows, bounds=bounds, obj="MINIMIZE SUM(POWER(w*x - t, 2) + s*x)", decl=f"x({domain})")
    got, _ = _run(decidb_cli, sql, "require")
    by_id = {row["id"]: row for row in rows}
    for id_, x in got:
        row = by_id[id_]
        a = Fraction(row["w"]) ** 2
        b = -2 * Fraction(row["w"]) * Fraction(row["t"]) + Fraction(row["s"])
        lower, upper = Fraction(row["lo"]), Fraction(row["cap"])
        if domain == "BOOL":
            lower, upper = Fraction(0), Fraction(1)
        elif domain == "INT":
            lower, upper = Fraction(math.ceil(lower)), Fraction(math.floor(upper))
        if lower > upper:
            pytest.fail(f"row {id_} is infeasible but the query answered")
        best = _exact_best("REAL" if domain == "REAL" else "INT", a, b, lower, upper)
        value = a * Fraction(x) ** 2 + b * Fraction(x)
        optimum = a * best * best + b * best
        assert lower <= Fraction(x) <= upper, (id_, x, lower, upper)
        assert abs(value - optimum) <= Fraction(1, 10**9), (id_, x, float(best), float(value), float(optimum))


# ---------------------------------------------------------------------------
# A problem made only of constants is pipelined; any other problem reads every row before releasing one
# ---------------------------------------------------------------------------

CONSTANT_PROBLEMS = {
    "linear_max": "x BETWEEN 0 AND 10 MAXIMIZE SUM(3*x)",
    "square": "x BETWEEN -2 AND 10 MINIMIZE SUM(POWER(x - 4, 2) + 2)",
    "scaled_square_int": "x BETWEEN 0 AND 9 MINIMIZE 2*SUM(POWER(2*x - 7, 2))/3",
}


def _constant_query(decision, problem, parent="SELECT id, x FROM ({}) q ORDER BY id"):
    inner = f"SELECT * FROM (VALUES (1), (2), (3)) t(id) DECIDE {decision} SUCH THAT {problem}"
    return parent.format(inner)


@pytest.mark.parametrize("name", sorted(CONSTANT_PROBLEMS))
@pytest.mark.parametrize("decision", ["x(REAL)", "x(INT)"])
def test_a1_a_constant_problem_is_pipelined_and_matches_the_solver(decidb_cli, name, decision):
    sql = _constant_query(decision, CONSTANT_PROBLEMS[name])
    assert _run(decidb_cli, sql, "require") == _run(decidb_cli, sql, "off")
    plan = decidb_cli.execute_raw(f"SET decide_direct_solve='require'; EXPLAIN {sql}").stdout
    assert "A1_SEPARABLE_BOX" in plan and "direct_verdict" not in plan, plan


def test_a1_a_problem_that_reads_a_column_waits_for_a_verdict_on_every_row(decidb_cli):
    # The rows are not held (no window): a verdict over a first read gates the second, which streams.
    sql = _constant_query("x(REAL)", "x BETWEEN 0 AND id MAXIMIZE SUM(3*x)")
    plan = decidb_cli.execute_raw(f"SET decide_direct_solve='require'; EXPLAIN {sql}").stdout
    assert "A1_SEPARABLE_BOX" in plan and "direct_verdict" in plan and "WINDOW" not in plan, plan
    conditional = _constant_query("x(REAL)", "when id > 1: x BETWEEN 0 AND 10 MAXIMIZE SUM(3*x)")
    plan = decidb_cli.execute_raw(f"SET decide_direct_solve='require'; EXPLAIN {conditional}").stdout
    assert "direct_verdict" in plan and "WINDOW" not in plan, plan


def test_a1_a_problem_that_reads_a_column_raises_however_little_of_the_result_is_read(decidb_cli):
    # The verdict is the only thing that reads the last row when the outer query stops early.
    problem = "x BETWEEN 0 AND id - 2 MAXIMIZE SUM(x)"
    for parent in (
        "SELECT id FROM ({}) q LIMIT 1",
        "SELECT COUNT(*) FROM ({}) q",
        "SELECT id FROM ({}) q WHERE id = 3",
    ):
        with pytest.raises(DeciDBCliError, match=INFEASIBLE):
            _run(decidb_cli, _constant_query("x(REAL)", problem, parent), "require")
    # No row, no verdict to fail: an empty source answers with no rows.
    empty = (
        "SELECT id, x FROM (SELECT 1 AS id WHERE false) DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND id - 2 MAXIMIZE SUM(x)"
    )
    assert _run(decidb_cli, empty, "require")[0] == []


def _reducer_bound(decide_text, q_sql="(i % 3 + 1)::DOUBLE", lo_sql="0.0", tail=""):
    """A 5,000-row problem whose rows share two groups, with a bound read from the group's sum (2,500 rows each).
    The bound is a column, so the source has a row check on it."""
    return (
        f"SELECT i, x FROM (SELECT i, {q_sql} AS q, {lo_sql} AS lo, i % 2 AS g FROM range(5000) r(i)) "
        f"DECIDE {decide_text} {tail}"
    )


def test_a1_each_verdict_gates_one_read_and_the_rows_wait_for_the_newest(decidb_cli, tmp_path):
    # A materialized CTE runs whether or not anything reads it, so the error alone cannot tell a read that waits for
    # its verdict from one that does not. The plan can: every verdict is the gate of exactly one read. With a row check
    # the first gates the read that counts the instances skipped for missing data (a SUM may be NULL), the count gates
    # the verdict's own read, and the verdict gates the rows.
    path = tmp_path / "profile.json"
    plain = _reducer_bound("x(REAL) SUCH THAT x >= lo AND x <= 9 MAXIMIZE SUM(x)")
    checked = _reducer_bound("x(REAL) SUCH THAT x >= lo AND x <= sum(q) by (g) / 1000 MAXIMIZE SUM(x)")

    def verdicts_and_gates(sql):
        decidb_cli.execute_raw(
            f"SET decide_direct_solve='require'; PRAGMA enable_profiling='json'; PRAGMA profiling_output='{path}'; {sql}"
        )
        verdicts, gates = [], []

        def visit(node):
            info = node.get("extra_info", {})
            if node.get("operator_type") == "CTE" and info.get("CTE Name") == "direct_verdict":
                verdicts.append(info["Table Index"])
            if node.get("operator_type") == "FILTER":
                # A debug build puts verification projections between an operator and its child.
                for child in node["children"]:
                    while child["operator_type"] == "PROJECTION" and len(child["children"]) == 1:
                        child = child["children"][0]
                    if child["operator_type"] == "CTE_SCAN":
                        gates.append(child["extra_info"]["CTE Index"])
            for child in node.get("children", []):
                visit(child)

        visit(json.loads(path.read_text()))
        return verdicts, gates

    verdicts, gates = verdicts_and_gates(plain)
    assert len(verdicts) == 1 and gates == verdicts
    verdicts, gates = verdicts_and_gates(checked)
    assert len(verdicts) == 3 and sorted(gates) == sorted(verdicts), (verdicts, gates)


def test_a1_streamed_from_a_copy_reads_the_stored_strings_back_by_row_id(decidb_cli):
    # The stream holds nothing, but the copy it reads from holds every row: the reducer bound, its row check and the
    # count of the instances with no bound make five reads, so the source is copied, and the string the parent reads comes from a second scan instead.
    setup = (
        "CREATE OR REPLACE TEMP TABLE a1_wide AS SELECT i, (i % 3 + 1)::DOUBLE AS q, i % 2 AS g, "
        "'pad-' || i::VARCHAR AS pad FROM range(5000) r(i);"
    )
    query = "FROM a1_wide DECIDE x(REAL) SUCH THAT x >= 0 AND x <= sum(q) by (g) / 1000 MAXIMIZE SUM(x)"
    plan = json_plan(decidb_cli, f"SELECT i, x, pad FROM ({query})", setup)
    assert "A1_SEPARABLE_BOX" in plan and "direct_source" in plan, plan
    assert plan.count("SEQ_SCAN") == 2, plan
    answer = f"{setup} SELECT COUNT(*), ROUND(SUM(x), 6), SUM(length(pad)) FROM ({query})"
    assert _run(decidb_cli, answer, "require") == _run(decidb_cli, answer, "off")


# A source that is a chain of projections and filters over one stored table is read twice by re-scanning the chain: A1
# reads the source twice, below the three reads at which a copy of the source pays (DirectSourceCopyIsCheaper).
A1_CHAIN_SETUP = (
    "CREATE OR REPLACE TEMP TABLE a1_chain AS SELECT i AS id, ((i * 7) % 5 + 1)::DOUBLE AS w, "
    "((i * 3) % 7 + 1)::DOUBLE AS v, (i % 4)::DOUBLE AS cap, i % 3 AS g FROM range(60) r(i);"
)
A1_CHAIN_SOURCES = {
    # A filter operator above the scan, which the copy must keep (a filter of the scan itself needs no operator).
    "filter": "SELECT * FROM a1_chain WHERE w * v > g + 3",
    # A projection that computes the columns the problem reads, over two filters.
    "projection_over_filter": "SELECT id, w * 2 AS w, v + g AS v, cap, g FROM a1_chain WHERE g > 0 AND w * v > 4",
}


@pytest.mark.parametrize("name", sorted(A1_CHAIN_SOURCES))
def test_a1_a_chain_over_a_stored_table_is_scanned_again_for_each_read(decidb_cli, name):
    # DirectSourceReader::CopyOfChain rebuilds each operator of the chain over a fresh scan: a filter or a projection
    # left out would change the rows or their values, and the answers differ from the solver's.
    query = f"FROM ({A1_CHAIN_SOURCES[name]}) DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND cap MAXIMIZE SUM(v*x)"
    plan = decidb_cli.execute_raw(
        f"SET decide_direct_solve='require'; {A1_CHAIN_SETUP} EXPLAIN SELECT id, x FROM ({query})"
    ).stdout
    assert "A1_SEPARABLE_BOX" in plan and plan.count("SEQ_SCAN") == 2 and "direct_source" not in plan, plan
    answer = f"{A1_CHAIN_SETUP} SELECT id, x FROM ({query}) ORDER BY id"
    direct = _run(decidb_cli, answer, "require")[0]
    assert len(direct) > 0 and direct == _run(decidb_cli, answer, "off")[0]


def test_a1_a_late_bad_row_raises_with_a_row_check_in_front_of_the_verdict(decidb_cli):
    # The bound reads a reducer, so the source has a row check (the NaN of q) and A1 a verdict after it. The last row's
    # empty box is found by the verdict alone, however little of the result is read.
    decide = "x(REAL) SUCH THAT x >= lo AND x <= sum(q) by (g) / 1000 MAXIMIZE SUM(x)"
    late = _reducer_bound(
        decide, q_sql="(i % 3 + 1)::DOUBLE", lo_sql="CASE WHEN i = 4999 THEN 10.0 ELSE 0.0 END", tail="LIMIT 1"
    )
    with pytest.raises(DeciDBCliError, match=INFEASIBLE):
        _run(decidb_cli, late, "require")
    # The row check is the first obligation: with a NaN on row 0 as well, its message is the one raised.
    both = _reducer_bound(
        decide,
        q_sql="CASE WHEN i = 0 THEN 'NaN'::DOUBLE ELSE (i % 3 + 1)::DOUBLE END",
        lo_sql="CASE WHEN i = 4999 THEN 10.0 ELSE 0.0 END",
        tail="LIMIT 1",
    )
    decidb_cli.assert_error_at(
        f"SET decide_direct_solve='require'; {both}", kind="Invalid Input Error", at="sum(q)", word="NaN"
    )


@pytest.mark.parametrize(
    "problem,verdict",
    [
        pytest.param("x >= 5 AND x <= 3 MINIMIZE SUM(x)", INFEASIBLE, id="infeasible"),
        pytest.param("x >= 0 MAXIMIZE SUM(x)", UNBOUNDED, id="unbounded"),
        # No verdict: the answer is past 2^53, raised at the declaration.
        pytest.param("x <= 1e17 AND x >= 0 MAXIMIZE SUM(x)", None, id="past-2^53"),
    ],
)
def test_a1_a_constant_problem_raises_however_little_of_the_result_is_read(decidb_cli, problem, verdict):
    decision = "x(INT)" if "1e17" in problem else "x(REAL)"
    for parent in (
        "SELECT id FROM ({}) q LIMIT 1",
        "SELECT COUNT(*) FROM ({}) q",
        "SELECT id FROM ({}) q WHERE id = 2",
        "SELECT id, x FROM ({}) q ORDER BY id",
    ):
        sql = _constant_query(decision, problem, parent)
        if verdict is None:
            decidb_cli.assert_error_at(
                f"SET decide_direct_solve='require'; {sql}", kind="Invalid Input Error", at="x(INT)", word="past 2^53"
            )
            continue
        with pytest.raises(DeciDBCliError, match=verdict):
            _run(decidb_cli, sql, "require")
    assert _run(decidb_cli, _constant_query(decision, problem, "SELECT id FROM ({}) q LIMIT 0"), "require")[0] == []
    empty = "SELECT id, x FROM (SELECT 1 AS id WHERE false) DECIDE " + decision + " SUCH THAT " + problem
    assert _run(decidb_cli, empty, "require")[0] == []


@pytest.mark.smoke
def test_a1_nested_decisions_agree(decidb_cli):
    # The outer DECIDE reads the inner decision's answer as data, so the inner plan's types and bindings must be exact.
    sql = """
        SELECT id, y FROM (
            SELECT id, x, s, cap FROM (VALUES (1, 2.0, 5.0), (2, -3.0, 4.0), (3, 4.0, 6.0), (4, 0.5, 3.0)) t(id, s, cap)
            DECIDE x(INT) SUCH THAT x BETWEEN 0 AND cap MAXIMIZE SUM(s*x)
        ) DECIDE y(REAL) SUCH THAT y BETWEEN 0 AND x + 1 MAXIMIZE SUM(s*y) ORDER BY id
    """
    assert _run(decidb_cli, sql, "require") == _run(decidb_cli, sql, "off")
    plan = decidb_cli.execute_raw(f"SET decide_direct_solve='require'; EXPLAIN {sql}").stdout
    assert plan.count("A1_SEPARABLE_BOX") >= 2, plan


def test_a1_duplicate_rows_stay_separate_rows(decidb_cli, oracle_solver):
    sql = (
        "SELECT id, x FROM (VALUES (1, 5.0), (2, 4.0), (2, 4.0), (3, 6.0)) t(id, cap) "
        "DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND cap MAXIMIZE SUM(x) ORDER BY id"
    )
    data = [(1, 5.0), (2, 4.0), (2, 4.0), (3, 6.0)]
    oracle_solver.create_model("direct_a1_duplicate_rows")
    for index, (_, cap) in enumerate(data):
        oracle_solver.add_variable(f"x_{index}", VarType.CONTINUOUS, 0.0, cap)
    oracle_solver.set_objective({f"x_{index}": 1.0 for index in range(len(data))}, ObjSense.MAXIMIZE)
    oracle = oracle_solver.solve()
    rows, columns = _run(decidb_cli, sql, "require")
    judge_against_oracle(rows, columns, oracle, by_data([(id_,) for id_, _ in data], ["x"]))
    assert rows == _run(decidb_cli, sql, "off")[0]


# ---------------------------------------------------------------------------
# A lower bound written as "no bound" (1e30 or more in magnitude) is read as no bound
# ---------------------------------------------------------------------------
#
# Both paths fold unconditional bounds into a decision's box with one function (`DecideFoldSingletonRow`). A lower bound that
# was written is a bound even when it is -1e30 or below: it removes the default floor of 0, as -1e29 does, and leaves the
# decision unbounded below. Only a decision with no lower bound written at all keeps the floor. Each case states the box
# its bounds give every row, -INF for none, and the oracle solves it.
LOWER_BOUND_AS_NO_BOUND_CASES = {
    f"{domain}_{_tag}_{objective.lower()}": (domain, constraint, objective, box)
    for domain in ("REAL", "INT")
    for _tag, bound in (("1e30", "-1e30"), ("1e31", "-1e31"), ("1e29", "-1e29"))
    for objective, constraint, box in (
        # MINIMIZE has nothing to stop it from going down.
        ("MINIMIZE", f"x >= {bound} AND x <= 5", (-INF, 5.0)),
        # A second, tighter lower bound decides the answer, as it does without the -1e30.
        ("MINIMIZE", f"x >= {bound} AND x >= 1 AND x <= 5", (1.0, 5.0)),
    )
}
LOWER_BOUND_AS_NO_BOUND_CASES.update(
    {
        # No lower bound written: the floor of 0 holds.
        "REAL_none_written": ("REAL", "x <= 5", "MINIMIZE", (0.0, 5.0)),
        "INT_none_written": ("INT", "x <= 5", "MINIMIZE", (0.0, 5.0)),
        # A written lower bound of -1e30 with an upper bound below 0 is a valid box, not a contradiction of the floor.
        "REAL_upper_below_zero": ("REAL", "x >= -1e31 AND x <= -1", "MAXIMIZE", (-INF, -1.0)),
        "INT_upper_below_zero": ("INT", "x >= -1e30 AND x <= -1", "MAXIMIZE", (-INF, -1.0)),
        "REAL_upper_below_zero_minimized": ("REAL", "x >= -1e31 AND x <= -1", "MINIMIZE", (-INF, -1.0)),
        # An ordinary written bound still replaces the floor.
        "REAL_written_below_zero": ("REAL", "x >= -3 AND x <= 5", "MINIMIZE", (-3.0, 5.0)),
    }
)


@pytest.mark.parametrize("name", sorted(LOWER_BOUND_AS_NO_BOUND_CASES))
def test_a1_written_lower_bound_of_no_bound_matches_the_solver(decidb_cli, oracle_solver, name):
    domain, constraint, objective, (lower, upper) = LOWER_BOUND_AS_NO_BOUND_CASES[name]
    sql = (
        f"SELECT id, x FROM (FROM (VALUES (1, 2.0), (2, 3.0)) t(id, s) "
        f"DECIDE x({domain}) SUCH THAT {constraint} {objective} SUM(s * x)) q ORDER BY id"
    )
    oracle_solver.create_model("direct_a1_written_lower_bound")
    kind = VarType.CONTINUOUS if domain == "REAL" else VarType.INTEGER
    for index in range(2):
        oracle_solver.add_variable(f"x_{index}", kind, max(lower, -BIG), upper)
    sense = ObjSense.MAXIMIZE if objective == "MAXIMIZE" else ObjSense.MINIMIZE
    oracle_solver.set_objective({"x_0": 2.0, "x_1": 3.0}, sense)
    oracle = oracle_solver.solve()

    def check_assignment(rows, columns, mode):
        judge_against_oracle(rows, columns, oracle, by_data([(1,), (2,)], ["x"]))

    agree_with_oracle(decidb_cli, sql, oracle, check_assignment)


# ---------------------------------------------------------------------------
# The number-range warning a direct plan prints where its own arithmetic loses precision: on a decision with a square,
# a square or linear coefficient below the normal range of a DOUBLE. The solver path warns on every objective coefficient
# at or under 1e-6 and answers 0 on these, so the tests read the direct path alone. Scaling an objective does not move
# its optimum, so a silent case's answer is the answer of its unscaled objective.
# ---------------------------------------------------------------------------


def _one_decision(objective):
    return f"SELECT x FROM (FROM (VALUES (1)) t(id) DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 10 {objective}) q"


@pytest.mark.parametrize(
    "objective, unscaled",
    [
        # a = 1e-300 and b = -6.7e-301 are in the normal range: the turning point holds its precision.
        pytest.param(
            "MINIMIZE SUM(1e-300 * POWER(x - 0.3333333333333333, 2))",
            "MINIMIZE SUM(POWER(x - 0.3333333333333333, 2))",
            id="square-in-range",
        ),
        # b = 0 beside a square holds no value to lose.
        pytest.param("MINIMIZE SUM(1e-300 * POWER(x, 2))", "MINIMIZE SUM(POWER(x, 2))", id="square-without-linear"),
        # With no square the answer reads only the sign of b.
        pytest.param("MAXIMIZE SUM(1e-310 * x)", "MAXIMIZE SUM(x)", id="linear-alone"),
    ],
)
def test_a1_coefficients_that_keep_their_precision_are_silent(decidb_cli, objective, unscaled):
    direct = _run(decidb_cli, _one_decision(objective), "require")[0]
    assert direct == _run(decidb_cli, _one_decision(unscaled), "require")[0]


@pytest.mark.parametrize(
    "objective",
    [
        # a = 2e-308 is below the normal range and b = -2.3e-308 in it.
        pytest.param("MINIMIZE SUM(2e-308 * POWER(x, 2) - 2.3e-308 * x)", id="square-below-range"),
        # a = 1 and b = -1e-310.
        pytest.param("MINIMIZE SUM(POWER(x, 2) - 1e-310 * x)", id="linear-below-range-beside-a-square"),
    ],
)
def test_a1_warns_when_a_coefficient_beside_a_square_leaves_the_normal_range(decidb_cli, objective):
    _run(decidb_cli, _one_decision(objective), "require", expect_number_range=True)


def test_a1_warns_when_only_a_later_decision_loses_precision(decidb_cli):
    sql = (
        "SELECT x, y FROM (FROM (VALUES (1)) t(id) DECIDE x(REAL), y(REAL) SUCH THAT x <= 10 AND y <= 10 "
        "MAXIMIZE SUM(x) - SUM(1e-310 * POWER(y - 0.3333333333333333, 2))) q"
    )
    _run(decidb_cli, sql, "require", expect_number_range=True)
