"""A3 (multilinear optimization over a box), checked three ways: the independent oracle, the solver path, the direct path.

Every case is one DECIDE query with two to four `REAL` decisions on each row, each in a constant box that a column may
narrow, and an objective of linear terms and products of two of them. The oracle builds its own model from the raw
rows, from the boxes and the expanded objective each case states in Python (never from DeciDB's reading of the SQL):
one variable per row and decision, under a bilinear objective that Gurobi solves to a global optimum. DeciDB then runs
the query with `decide_direct_solve='off'` (the solver) and `'require'` (direct solve; a query the rule does not apply
to fails instead of quietly using the solver). The case passes when all three agree:

- the oracle finds the problem feasible: both DeciDB runs return an assignment inside every row's box whose objective
  is the oracle's (several corners may tie, so the assignment itself is not compared);
- the oracle finds it infeasible: both DeciDB runs raise that error.

What a result comparison cannot see (which plan ran, EXPLAIN, prepared plans, DIAGNOSE, pruning) stays in
`test_direct_rule_conformance.py`.

Note: `oracle_solver` caches each result under the test node id plus a hash of the test function's source. The case
tables live outside that source, so editing a case does not invalidate the cache; a stale value fails loudly with an
objective mismatch. After changing a case or the model builder, remove its entries from `results/oracle_cache.json`.
"""

from dataclasses import dataclass

import pytest

from solver.types import ObjSense, VarType

from ._direct_oracle_common import _allow_direct_path  # noqa: F401  (autouse fixture)
from ._direct_oracle_common import agree_with_oracle, outcome, run, sql_literal, values_clause


# Gurobi's global optimum of a bilinear objective is exact at a corner; its tolerances bound what it may miss.
_FEASIBILITY_TOLERANCE = 1e-6
_OBJECTIVE_TOLERANCE = 1e-6

# ---------------------------------------------------------------------------
# Data. Every value is a dyadic rational, so the products the objective forms are exact in a double.
# ---------------------------------------------------------------------------

COLUMNS = (
    ("id", "INTEGER"),
    ("w", "DOUBLE"),  # the weight of a product, with positive, negative and zero values
    ("cap", "DOUBLE"),  # an upper end read from the row
    ("lo", "DOUBLE"),  # a lower end read from the row
)
NAMES = [name for name, _ in COLUMNS]
TYPES = dict(COLUMNS)


def _row(id, w, cap=1.0, lo=0.0):
    return dict(id=id, w=w, cap=cap, lo=lo)


ROWS = (
    _row(1, 2.0, cap=0.5, lo=-0.5),
    _row(2, -1.0, cap=0.75),
    _row(3, 0.25, cap=2.0, lo=-1.0),
    _row(4, 0.0),
    _row(5, 100.0, cap=10.0),
)
# One row worked as definition.md works it.
ONE_ROW = (_row(1, 3.0),)
# The ends read from the row: a NULL end narrows nothing, and an infinite one leaves the constant end.
ROW_ENDS = (
    _row(1, 2.0, cap=0.5, lo=-0.5),
    _row(2, -1.0, cap=None, lo=None),
    _row(3, 0.25, cap=float("inf"), lo=-1.0),
    _row(4, 1.0, cap=0.25, lo=-0.75),
)
# A NULL weight skips the row's whole SUM body, as SQL's SUM skips a NULL.
NULL_WEIGHT = (_row(1, 2.0), _row(2, None), _row(3, -1.0))
# An upper end below the box's lower end: the box of row 2 is empty.
EMPTY_BOX = (_row(1, 2.0), _row(2, 1.0, cap=-1.0))


def _values(rows):
    return values_clause(rows, NAMES, TYPES, sql_literal)


# ---------------------------------------------------------------------------
# Boxes and objectives: each the SQL and what the oracle reads of it
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Box:
    sql: str
    #: row -> {decision: (lower, upper)}.
    ends: object


@dataclass(frozen=True)
class Objective:
    sql: str
    #: The decisions the query declares, in order.
    decisions: tuple
    sense: ObjSense
    #: row -> [(coefficient, decisions)] of the expanded objective, each with no, one or two decisions.
    terms: object
    #: The columns the SUM body reads: a NULL in any of them skips the row.
    reads: tuple = ()


def _constant_box(**ends):
    return lambda row: dict(ends)


def _narrowed(row):
    """x in [0, 1] and y in [-1, 2], narrowed by `x <= cap` and `y >= lo`, each skipped when its value is NULL."""
    x_upper = 1.0 if row["cap"] is None else min(1.0, row["cap"])
    y_lower = -1.0 if row["lo"] is None else max(-1.0, row["lo"])
    return {"x": (0.0, x_upper), "y": (y_lower, 2.0)}


def _empty_box(row):
    return {"x": (0.0, min(1.0, row["cap"])), "y": (0.0, 2.0)}


UNIT = {d: (0.0, 1.0) for d in "xyzu"}

BOXES = {
    "worked": Box("x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 1", _constant_box(x=(0.0, 1.0), y=(0.0, 1.0))),
    "two": Box("x BETWEEN -1 AND 1 AND y BETWEEN 0 AND 2", _constant_box(x=(-1.0, 1.0), y=(0.0, 2.0))),
    "three": Box("x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 1 AND z BETWEEN 0 AND 1", lambda row: UNIT),
    "four": Box(
        "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 1 AND z BETWEEN 0 AND 1 AND u BETWEEN 0 AND 1", lambda row: UNIT
    ),
    "row_ends": Box("x BETWEEN 0 AND 1 AND y BETWEEN -1 AND 2 AND x <= cap AND y >= lo", _narrowed),
    "pricing": Box("x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 0.3", _constant_box(x=(0.0, 1.0), y=(0.0, 0.3))),
    "empty": Box("x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 2 AND x <= cap", _empty_box),
}


def _worked(row):
    return [(3.0, ("x", "y")), (-1.0, ("x",)), (2.0, ("y",))]


def _weighted(row):
    return [(row["w"], ("x", "y")), (-1.0, ("x",)), (0.5, ("y",))]


def _affine(row):
    # (x - cap) * (y - w) = x*y - w*x - cap*y + cap*w.
    return [(1.0, ("x", "y")), (-row["w"], ("x",)), (-row["cap"], ("y",)), (row["cap"] * row["w"], ())]


def _three(row):
    return [
        (row["w"], ("x", "y")),
        (-1.0, ("y", "z")),
        (2.0, ("z", "x")),
        (-1.0, ("x",)),
        (1.0, ("y",)),
        (-0.5, ("z",)),
    ]


def _four(row):
    return [
        (1.0, ("x", "y")),
        (-row["w"], ("y", "z")),
        (1.0, ("z", "u")),
        (-0.5, ("u", "x")),
        (1.0, ("x",)),
        (-1.0, ("u",)),
    ]


def _pricing(row):
    # D2: x is the fraction shipped and y the markup, on the offer's value w * cap.
    value = row["w"] * row["cap"]
    return [(value, ("x", "y")), (-0.02 * value, ("x",)), (-50.0, ("y",))]


def _ties(row):
    return [(1.0, ("x", "y"))]


def _zero(row):
    return [(0.0, ("x", "y")), (1.0, ("x",)), (-1.0, ("y",))]


XY = ("x", "y")

OBJECTIVES = {
    "worked": Objective("MAXIMIZE SUM(3*x*y - x + 2*y)", XY, ObjSense.MAXIMIZE, _worked),
    "worked_min": Objective("MINIMIZE SUM(3*x*y - x + 2*y)", XY, ObjSense.MINIMIZE, _worked),
    "weighted": Objective("MAXIMIZE SUM(w*x*y - x + 0.5*y)", XY, ObjSense.MAXIMIZE, _weighted, ("w",)),
    "weighted_min": Objective("MINIMIZE SUM(w*x*y - x + 0.5*y)", XY, ObjSense.MINIMIZE, _weighted, ("w",)),
    "affine": Objective("MINIMIZE SUM((x - cap)*(y - w))", XY, ObjSense.MINIMIZE, _affine, ("cap", "w")),
    "three": Objective(
        "MAXIMIZE SUM(w*x*y - y*z + 2*z*x - x + y - 0.5*z)", ("x", "y", "z"), ObjSense.MAXIMIZE, _three, ("w",)
    ),
    "four": Objective(
        "MINIMIZE SUM(x*y - w*y*z + z*u - 0.5*u*x + x - u)", ("x", "y", "z", "u"), ObjSense.MINIMIZE, _four, ("w",)
    ),
    "pricing": Objective(
        "MAXIMIZE SUM(x*y*w*cap - 0.02*x*cap*w - 50*y)", XY, ObjSense.MAXIMIZE, _pricing, ("w", "cap")
    ),
    # Every corner where x or y is 0 has the value 0.
    "ties": Objective("MINIMIZE SUM(x*y)", XY, ObjSense.MINIMIZE, _ties),
    "zero": Objective("MAXIMIZE SUM(0*x*y + x - y)", XY, ObjSense.MAXIMIZE, _zero),
}


@dataclass(frozen=True)
class Case:
    rows: tuple
    box: str
    objective: str


A3_CASES = {}


def add(name, rows, box, objective):
    assert name not in A3_CASES, name
    A3_CASES[name] = Case(rows, box, objective)


add("worked_example", ONE_ROW, "worked", "worked")
add("worked_example_minimized", ONE_ROW, "worked", "worked_min")
add("two_decisions_weight_read_from_the_row", ROWS, "two", "weighted")
add("two_decisions_minimized", ROWS, "two", "weighted_min")
add("two_decisions_affine_factors", ROWS, "two", "affine")
add("three_decisions", ROWS, "three", "three")
add("four_decisions", ROWS, "four", "four")
add("ends_read_from_the_row", ROW_ENDS, "row_ends", "weighted")
add("ends_read_from_the_row_minimized", ROW_ENDS, "row_ends", "weighted_min")
add("pricing_query", ROWS, "pricing", "pricing")
add("equal_corner_values", ROWS, "two", "ties")
add("coefficient_of_zero", ROWS, "two", "zero")
add("weight_null_skips_the_row", NULL_WEIGHT, "two", "weighted")
add("empty_box_is_infeasible", EMPTY_BOX, "empty", "weighted")


def _sql_body(case_):
    objective = OBJECTIVES[case_.objective]
    declaration = ", ".join(f"{d}(REAL)" for d in objective.decisions)
    return f"DECIDE {declaration} SUCH THAT {BOXES[case_.box].sql} {objective.sql}"


def _source(case_):
    return f"(VALUES {_values(case_.rows)}) v({', '.join(NAMES)})"


def _sql(case_):
    columns = ", ".join(OBJECTIVES[case_.objective].decisions)
    return f"SELECT id, {columns} FROM (FROM {_source(case_)} {_sql_body(case_)}) q ORDER BY id"


def _sql_in_context(case_, wrap):
    """The case inside a parent query."""
    columns = ", ".join(OBJECTIVES[case_.objective].decisions)
    body = _sql_body(case_)
    source = _source(case_)
    if wrap == "joined_source":
        ids = ", ".join(f"({row['id']})" for row in case_.rows)
        return (
            f"SELECT id, {columns} FROM (FROM {source} JOIN (VALUES {ids}) j(jid) ON v.id = j.jid {body}) q "
            "ORDER BY id"
        )
    if wrap == "cte":
        return f"WITH c AS (SELECT * FROM {source}) SELECT id, {columns} FROM (FROM c {body}) q ORDER BY id"
    assert wrap == "projection_above", wrap
    return f"SELECT id, {columns} FROM (SELECT id, {columns} FROM (FROM {source} {body}) q) p ORDER BY id"


def _row_terms(objective, row):
    """The row's expanded terms, or none when the SUM skips the row (a NULL it reads)."""
    if any(row[column] is None for column in objective.reads):
        return []
    return objective.terms(row)


def _solve_with_oracle(oracle_solver, case_):
    oracle_solver.create_model("direct_a3_multilinear_box")
    box, objective = BOXES[case_.box], OBJECTIVES[case_.objective]
    linear, quadratic = {}, {}
    for row in case_.rows:
        ends = box.ends(row)
        for d in objective.decisions:
            lower, upper = ends[d]
            oracle_solver.add_variable(f"{d}_{row['id']}", VarType.CONTINUOUS, lower, upper)
        for coefficient, decisions in _row_terms(objective, row):
            names = tuple(f"{d}_{row['id']}" for d in decisions)
            if len(names) == 1:
                linear[names[0]] = linear.get(names[0], 0.0) + coefficient
            elif len(names) == 2:
                quadratic[names] = quadratic.get(names, 0.0) + coefficient
    oracle_solver.set_quadratic_objective(linear, quadratic, objective.sense)
    return oracle_solver.solve()


def _check_assignment(case_, rows, columns, oracle, mode):
    box, objective = BOXES[case_.box], OBJECTIVES[case_.objective]
    assert columns == ["id", *objective.decisions], mode
    assert [row[0] for row in rows] == [row["id"] for row in case_.rows], mode
    values = {row[0]: dict(zip(objective.decisions, row[1:])) for row in rows}
    total = 0.0
    for source in case_.rows:
        value = values[source["id"]]
        for d, (lower, upper) in box.ends(source).items():
            if d not in value:
                continue
            assert isinstance(value[d], float), (mode, source["id"], d, value[d])
            within = lower - _FEASIBILITY_TOLERANCE <= value[d] <= upper + _FEASIBILITY_TOLERANCE
            assert within, (mode, source["id"], d, value[d], lower, upper)
        for coefficient, decisions in _row_terms(objective, source):
            product = coefficient
            for d in decisions:
                product *= value[d]
            total += product
    # The oracle's objective leaves out the constant terms.
    constant = sum(
        coefficient
        for source in case_.rows
        for coefficient, decisions in _row_terms(objective, source)
        if not decisions
    )
    expected = oracle.objective_value + constant
    assert abs(total - expected) <= _OBJECTIVE_TOLERANCE * max(1.0, abs(expected)), (mode, total, expected)


def _agree(decidb_cli, oracle_solver, case_, sql):
    """Runs the case on the oracle and on both DeciDB paths, and checks they agree."""
    oracle = _solve_with_oracle(oracle_solver, case_)

    def check_assignment(rows, columns, mode):
        _check_assignment(case_, rows, columns, oracle, mode)

    agree_with_oracle(decidb_cli, sql, oracle, check_assignment)


@pytest.mark.var_real
@pytest.mark.correctness
@pytest.mark.parametrize("name", sorted(A3_CASES))
def test_a3_oracle_solver_and_direct_agree(decidb_cli, oracle_solver, name):
    case_ = A3_CASES[name]
    _agree(decidb_cli, oracle_solver, case_, _sql(case_))


# The same problem inside a parent query: the rule reads through a join and a CTE in its source, and its columns pass
# through a projection above it.
CONTEXT_CASES = [
    ("two_decisions_weight_read_from_the_row", "joined_source"),
    ("three_decisions", "cte"),
    ("ends_read_from_the_row", "projection_above"),
]


@pytest.mark.correctness
@pytest.mark.parametrize("base,wrap", CONTEXT_CASES)
def test_a3_agrees_inside_a_parent_query(decidb_cli, oracle_solver, base, wrap):
    case_ = A3_CASES[base]
    _agree(decidb_cli, oracle_solver, case_, _sql_in_context(case_, wrap))


@pytest.mark.correctness
def test_a3_the_worked_example_takes_the_corner_one_one(decidb_cli):
    sql = _sql(A3_CASES["worked_example"])
    for mode in ("off", "require"):
        rows, _ = run(decidb_cli, sql, mode)
        assert [tuple(row[1:]) for row in rows] == [pytest.approx((1.0, 1.0), abs=1e-9)], mode


# ---------------------------------------------------------------------------
# Errors: both paths fail, in the same class.
# ---------------------------------------------------------------------------

_PLAIN = "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 2 AND x <= cap MAXIMIZE SUM(w*x*y - x)"


class At(str):
    """A NaN or infinite value an error points at: the text of the query the caret stands inside (`assert_error_at`)."""


# (the class of the error, the text it has or where it points, and the bad row's w and cap). Row 0 is ordinary.
ERROR_CASES = {
    "weight_nan": ("invalid_value", At("w*x*y"), "'NaN'", "1.0"),
    "weight_infinite": ("invalid_value", At("w*x*y"), "'Infinity'", "1.0"),
    "upper_end_nan": ("null_bound", At("<= cap"), "1.0", "'NaN'"),
    "empty_box": ("infeasible", "infeasible", "1.0", "-1.0"),
}


def _error_sql(weight, cap):
    def column(normal, value, name):
        return f"CASE WHEN i = 0 THEN {normal} ELSE CAST({value} AS DOUBLE) END AS {name}"

    source = ", ".join(["i", column("1.0", weight, "w"), column("1.0", cap, "cap")])
    return f"SELECT i, x, y FROM (FROM (SELECT {source} FROM range(2) t(i)) s DECIDE x(REAL), y(REAL) SUCH THAT {_PLAIN}) q"


@pytest.mark.error
@pytest.mark.parametrize("name", sorted(ERROR_CASES))
def test_a3_both_paths_raise_the_same_error(decidb_cli, name):
    error_class, text, *arguments = ERROR_CASES[name]
    sql = _error_sql(*arguments)
    direct = outcome(decidb_cli, sql, "require")
    solver = outcome(decidb_cli, sql, "off")
    assert direct[0] == "error", direct
    assert direct == solver == ("error", error_class), (direct, solver)
    for mode in ("require", "off"):
        if isinstance(text, At):
            decidb_cli.assert_error_at(
                f"SET decide_direct_solve='{mode}'; {sql}", kind="Invalid Input Error", at=str(text)
            )
        else:
            assert text in decidb_cli.execute_raw(f"SET decide_direct_solve='{mode}'; {sql}").stderr, mode
