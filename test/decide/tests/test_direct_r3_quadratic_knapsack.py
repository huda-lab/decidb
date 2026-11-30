"""R3 (continuous quadratic knapsack), checked three ways: the independent oracle, the solver path, the direct path.

Every case is one DECIDE query with one `REAL` decision `x` on each row, in a box, under one budget `L <= SUM(w * x) <=
U` (a constant or column weight, possibly per group, under a `when`, or with a limit read from the data), minimizing a
sum of one square per row and linear terms. The rows are a temporary table that declares the target and the linear
coefficient NOT NULL: a square that reads a nullable column is missing on the rows where it is NULL, which R3 declines
(D3). A parent query reads the same problem with the square written apart from its target. The oracle builds its own
model from the raw rows, from the targets, weights, ends and limits each case states in Python (never from DeciDB's
reading of the SQL): one variable per row and one linear constraint per budget, under the expanded quadratic objective.
DeciDB then runs the query with `decide_direct_solve='off'` (the solver) and `'require'` (direct solve; a query the rule
does not apply to fails instead of quietly using the solver). The case passes when all three agree:

- the oracle finds the problem feasible: both DeciDB runs return an assignment inside every box and budget whose
  objective is the oracle's, and whose amounts are the oracle's (the objective is strictly convex, so they are unique);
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


BIG = 1e30  # the oracle reads a bound this large as none

# The solver path and the oracle stop at a barrier tolerance, as N1's do.
_FEASIBILITY_TOLERANCE = 1e-5
_OBJECTIVE_TOLERANCE = 5e-6
# An objective off by d moves the amounts of a square of curvature K >= 1 by at most about sqrt(d).
_AMOUNT_TOLERANCE = 2e-3

# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

COLUMNS = (
    ("id", "INTEGER"),
    ("t", "DOUBLE NOT NULL"),  # the row's target
    ("w", "DOUBLE"),  # the weight of a row in the budget
    ("lo", "DOUBLE"),  # the lower end of the box
    ("hi", "DOUBLE"),  # the upper end of the box
    ("s", "DOUBLE NOT NULL"),  # a linear coefficient of the objective
    ("f", "BOOLEAN"),  # `when` membership
    ("k", "VARCHAR"),  # a budget group
    ("l", "DOUBLE"),  # a budget limit read from the data
)
NAMES = [name for name, _ in COLUMNS]
TYPES = {name: declared.removesuffix(" NOT NULL") for name, declared in COLUMNS}


def _row(id, t, lo=0.0, hi=10.0, w=1.0, s=0.0, f=True, k="a", l=10.0):
    return dict(id=id, t=t, w=w, lo=lo, hi=hi, s=s, f=f, k=k, l=l)


# The worked example of the class: targets 4 and 8 in [0, 10], and at most 10 in all, give 3 and 7.
WORKED = (_row(1, 4.0), _row(2, 8.0))
# Three rows that reach their ends at different prices: the budget moves row 1 to its lower end first.
THREE = (_row(1, 1.0, lo=0.5), _row(2, 6.0), _row(3, 9.0, hi=8.0))
# At the price 2 row 1 leaves its upper end and row 2 reaches its lower one; row 3 is free throughout. The budget 9
# needs the price 4: 3, 2 and 4.
COINCIDENT = (_row(1, 5.0, hi=4.0), _row(2, 3.0, lo=2.0), _row(3, 6.0))
# Every row starts at an end of its box: their own minima lie outside it.
ALL_CLAMPED = (_row(1, -3.0, lo=0.0, hi=5.0), _row(2, 20.0, lo=0.0, hi=5.0))
# Weights of any sign, and 0: a negative weight raises its row when the budget binds from above.
MIXED_WEIGHTS = (_row(1, 4.0, w=1.0), _row(2, 8.0, w=2.0), _row(3, 5.0, w=-1.0), _row(4, 3.0, w=0.0))
NULL_WEIGHT = (_row(1, 4.0, w=None), _row(2, 8.0, w=1.0), _row(3, 6.0, w=1.0))
# A box with no upper end and one with no end at all: a row free from the lowest price, or to the highest.
OPEN_ABOVE = (_row(1, 4.0, hi=None), _row(2, 8.0, hi=None))
FREE = (_row(1, 4.0, lo=None, hi=None), _row(2, -8.0, lo=None, hi=None))
OPEN_BELOW = (_row(1, 4.0, lo=None, hi=5.0), _row(2, 8.0, lo=0.0, hi=9.0))
# Linear coefficients beside the square.
LINEAR = (_row(1, 4.0, s=2.0), _row(2, 8.0, s=-4.0), _row(3, 5.0, s=0.0))
# Infeasible: an empty box, and a budget no assignment reaches.
EMPTY_BOX = (_row(1, 4.0, lo=3.0, hi=2.0), _row(2, 8.0))
NARROW = (_row(1, 4.0, hi=1.0), _row(2, 8.0, hi=1.0))
# Groups: each has a price of its own, a NULL key is in no budget, and a `when` that is false leaves its row out.
TWO_GROUPS = (
    _row(1, 4.0, k="a"),
    _row(2, 8.0, k="a"),
    _row(3, 1.0, k="b"),
    _row(4, 2.0, k="b"),
    _row(5, 9.0, k=None),
)
OUTSIDE_WHEN = (_row(1, 4.0, f=True), _row(2, 8.0, f=True), _row(3, 9.0, f=False))
WHEN_AND_KEYS = (
    _row(1, 4.0, f=True, k="a"),
    _row(2, 8.0, f=True, k="a"),
    _row(3, 9.0, f=False, k="a"),
    _row(4, 7.0, f=True, k="b"),
    _row(5, 5.0, f=True, k=None),
)
# Limits read from the data: the tightest of a group applies, and a group of NULLs has no budget.
DATA_LIMITS = (
    _row(1, 4.0, k="a", l=10.0),
    _row(2, 8.0, k="a", l=8.0),
    _row(3, 5.0, k="b", l=None),
    _row(4, 6.0, k="b", l=None),
    _row(5, 7.0, k="c", l=3.0),
)
# A lower limit read from the data: the tightest of a group, its largest, applies.
DATA_LOWER = (_row(1, 1.0, k="a", l=6.0), _row(2, 2.0, k="a", l=5.0), _row(3, 3.0, k="b", l=None))
# A `when` bound that lowers the floor below 0 on the rows it keeps.
WHEN_FLOOR = (_row(1, 1.0, f=True), _row(2, 2.0, f=False))
DATA_LIMIT_UNREACHABLE = (_row(1, 4.0, k="a", l=10.0), _row(2, 8.0, k="b", l=-1.0))


def _values(rows):
    return values_clause(rows, NAMES, TYPES, sql_literal)


# ---------------------------------------------------------------------------
# Budget, box and objective: each the SQL and what the oracle reads of it
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Budget:
    sql: str
    #: row -> the weight of the row in the budget.
    weight: object
    #: (the rows of a group, all rows) -> (lower, upper) limits of the group, None for no limit on a side.
    limits: object
    #: row -> the key of the group whose budget holds the row, or None when no budget holds it.
    group: object = lambda row: ()


@dataclass(frozen=True)
class Box:
    #: The SUCH THAT clauses on the decision, without the budget.
    sql: str
    #: row -> (lower, upper) ends of the decision on that row; None for no end.
    ends: object


@dataclass(frozen=True)
class Objective:
    sql: str
    #: row -> (the factor `k` of the square `k*(m*x - t)^2`, its slope m, and the linear coefficient of x).
    terms: object


def _constant(number):
    return lambda row: number


def _column_weight(row):
    return 0.0 if row["w"] is None else row["w"]


def _limits(lower=None, upper=None):
    return lambda members, rows: (lower, upper)


def _data_upper(members, rows):
    limits = [row["l"] for row in members if row["l"] is not None]
    return (None, min(limits) if limits else None)


def _data_lower(members, rows):
    limits = [row["l"] for row in members if row["l"] is not None]
    return (max(limits) if limits else None, None)


def _by_k(row):
    return None if row["k"] is None else (row["k"],)


def _everyone(row):
    return ()


def _where_f(group):
    return lambda row: group(row) if row["f"] else None


BUDGETS = {
    "le": Budget("SUM(x) <= 10", _constant(1.0), _limits(upper=10.0)),
    "loose": Budget("SUM(x) <= 1000", _constant(1.0), _limits(upper=1000.0)),
    "le9": Budget("SUM(x) <= 9", _constant(1.0), _limits(upper=9.0)),
    "le3": Budget("SUM(x) <= 3", _constant(1.0), _limits(upper=3.0)),
    "ge": Budget("SUM(x) >= 20", _constant(1.0), _limits(lower=20.0)),
    "eq": Budget("SUM(x) = 12", _constant(1.0), _limits(12.0, 12.0)),
    "between_upper_binds": Budget("SUM(x) BETWEEN 2 AND 10", _constant(1.0), _limits(2.0, 10.0)),
    "between_lower_binds": Budget("SUM(x) BETWEEN 18 AND 30", _constant(1.0), _limits(18.0, 30.0)),
    "repeated": Budget("SUM(x) <= 10 AND SUM(x) >= 2", _constant(1.0), _limits(2.0, 10.0)),
    "crossing": Budget("SUM(x) <= 1 AND SUM(x) >= 2", _constant(1.0), _limits(2.0, 1.0)),
    "scaled": Budget("SUM(2 * x) <= 10", _constant(2.0), _limits(upper=10.0)),
    "column": Budget("SUM(w * x) <= 10", _column_weight, _limits(upper=10.0)),
    "column_ge": Budget("SUM(w * x) >= 25", _column_weight, _limits(lower=25.0)),
    "by": Budget("SUM(w * x) by (k) <= 5", _column_weight, _limits(upper=5.0), _by_k),
    # `per k:` with no `by` states the budget of every row once per class of k: one budget over all rows.
    "per": Budget("per k: SUM(w * x) <= 5", _column_weight, _limits(upper=5.0)),
    "per_by": Budget("per k: SUM(w * x) by (k) <= 5", _column_weight, _limits(upper=5.0), _by_k),
    "when": Budget("when f: SUM(w * x) <= 10", _column_weight, _limits(upper=10.0), _where_f(_everyone)),
    "sum_when": Budget("SUM(when f: w * x) <= 10", _column_weight, _limits(upper=10.0), _where_f(_everyone)),
    "when_by": Budget("when f: SUM(w * x) by (k) <= 5", _column_weight, _limits(upper=5.0), _where_f(_by_k)),
    "data_limit": Budget("SUM(w * x) <= l", _column_weight, _data_upper),
    "by_data_limit": Budget("SUM(w * x) by (k) <= l", _column_weight, _data_upper, _by_k),
    "by_data_lower": Budget("SUM(w * x) by (k) >= l", _column_weight, _data_lower, _by_k),
    "le_minus2": Budget("SUM(x) <= -2", _constant(1.0), _limits(upper=-2.0)),
}


def _row_ends(row):
    return (row["lo"], row["hi"])


BOXES = {
    "column": Box("x >= lo AND x <= hi", _row_ends),
    "between": Box("x BETWEEN lo AND hi", _row_ends),
    "default": Box("x <= 1e30", lambda row: (0.0, None)),
    "free": Box("x >= -1e30", lambda row: (None, None)),
    "constant": Box("x BETWEEN 1 AND 6", lambda row: (1.0, 6.0)),
    "when_floor": Box("when f: x >= -5 AND x <= hi", lambda row: (-5.0 if row["f"] else 0.0, row["hi"])),
}


OBJECTIVES = {
    "target": Objective("MINIMIZE SUM(POWER(x - t, 2))", lambda row: (1.0, 1.0, 0.0)),
    "weighted": Objective("MINIMIZE SUM(3 * POWER(x - t, 2))", lambda row: (3.0, 1.0, 0.0)),
    "slope": Objective("MINIMIZE SUM(POWER(2 * x - t, 2))", lambda row: (1.0, 2.0, 0.0)),
    "maximize": Objective("MAXIMIZE SUM(-POWER(x - t, 2))", lambda row: (1.0, 1.0, 0.0)),
    "linear_part": Objective("MINIMIZE SUM(POWER(x - t, 2)) + SUM(s * x)", lambda row: (1.0, 1.0, row["s"])),
    "linear_inside": Objective("MINIMIZE SUM(POWER(x - t, 2) + s * x)", lambda row: (1.0, 1.0, row["s"])),
    # The square apart from its target: (x - t)^2 less the constant t^2. Its square reads no column, so it is on every
    # row whatever the source declares.
    "apart": Objective("MINIMIZE SUM(POWER(x, 2)) - SUM(2 * t * x)", lambda row: (1.0, 1.0, 0.0)),
    # (x - t/4)^2 is (4x - t)^2 / 16. The quotient is NULL only where t is, which the table declares NOT NULL.
    "divided": Objective("MINIMIZE SUM(POWER(x - t / 4, 2))", lambda row: (1.0 / 16.0, 4.0, 0.0)),
}


@dataclass(frozen=True)
class Case:
    rows: tuple
    budget: str = "le"
    box: str = "column"
    objective: str = "target"


R3_CASES = {}


def add(name, rows, **kwargs):
    assert name not in R3_CASES, name
    R3_CASES[name] = Case(rows, **kwargs)


# One budget over every row, with constant limits.
add("worked_example_the_budget_binds", WORKED)
add("budget_does_not_bind", WORKED, budget="loose")
add("three_rows_a_row_reaches_its_lower_end", THREE)
add("three_rows_lower_limit_binds", THREE, budget="ge")
add("equality", THREE, budget="eq")
add("between_upper_side_binds", THREE, budget="between_upper_binds")
add("between_lower_side_binds", THREE, budget="between_lower_binds")
add("limits_written_apart", THREE, budget="repeated")
add("limits_that_cross_are_infeasible", WORKED, budget="crossing")
add("constant_weight", WORKED, budget="scaled")
add("coincident_breakpoints_one_leaves_one_reaches", COINCIDENT, budget="le9")
add("every_row_starts_clamped", ALL_CLAMPED, budget="le3")
# Weights read from the data.
add("weights_of_mixed_signs_and_zero", MIXED_WEIGHTS, budget="column")
add("weights_of_mixed_signs_lower_limit", MIXED_WEIGHTS, budget="column_ge")
add("weight_null_adds_nothing", NULL_WEIGHT, budget="column")
# The box.
add("box_between", THREE, box="between")
add("box_open_above", OPEN_ABOVE, box="default", budget="ge")
add("box_free", FREE, box="free", budget="ge")
add("box_constant", THREE, box="constant")
add("box_open_below", OPEN_BELOW)
add("box_when_lowers_the_floor", WHEN_FLOOR, box="when_floor", budget="le_minus2")
add("box_empty_is_infeasible", EMPTY_BOX)
add("budget_out_of_reach_is_infeasible", NARROW, budget="ge")
# The objective.
add("square_weighted", THREE, objective="weighted")
add("square_with_a_slope", THREE, objective="slope", budget="le3")
add("maximize_a_concave_square", THREE, objective="maximize")
add("linear_part_beside_the_square", LINEAR, objective="linear_part")
add("linear_term_inside_the_square_part", LINEAR, objective="linear_inside")
add("square_apart_from_its_target", THREE, objective="apart")
add("square_of_a_target_divided_by_a_constant", THREE, objective="divided")
# Groups, a `when` and data limits.
add("groups_each_have_a_price", TWO_GROUPS, budget="by")
add("groups_per_class", TWO_GROUPS, budget="per")
add("groups_per_class_and_key", TWO_GROUPS, budget="per_by")
add("when_rows_it_drops_are_outside_the_budget", OUTSIDE_WHEN, budget="when")
add("when_inside_the_sum", OUTSIDE_WHEN, budget="sum_when")
add("when_and_a_key", WHEN_AND_KEYS, budget="when_by")
add("data_limit_one_budget_takes_the_tightest", DATA_LIMITS, budget="data_limit")
add("data_limit_per_group", DATA_LIMITS, budget="by_data_limit")
add("data_limit_from_below_per_group", DATA_LOWER, budget="by_data_lower")
add("data_limit_a_group_cannot_reach_it", DATA_LIMIT_UNREACHABLE, budget="by_data_limit", box="column")


def _sql_body(case_, objective=None):
    box = BOXES[case_.box]
    budget = BUDGETS[case_.budget]
    objective = OBJECTIVES[objective or case_.objective]
    return f"DECIDE x(REAL) SUCH THAT {box.sql} AND {budget.sql} {objective.sql}"


def _table(case_):
    """The statements that make the rows a table `r3_rows` with the columns COLUMNS declares."""
    columns = ", ".join(f"{name} {declared}" for name, declared in COLUMNS)
    return f"CREATE OR REPLACE TEMP TABLE r3_rows({columns}); INSERT INTO r3_rows VALUES {_values(case_.rows)}; "


def _sql(case_):
    return f"{_table(case_)}SELECT id, x FROM (FROM r3_rows {_sql_body(case_)}) q ORDER BY id"


def _sql_in_context(case_, wrap):
    """The case inside a parent query, over a VALUES list, with the square apart from its target."""
    source = f"(VALUES {_values(case_.rows)}) v({', '.join(NAMES)})"
    body = _sql_body(case_, "apart")
    if wrap == "joined_source":
        ids = ", ".join(f"({row['id']})" for row in case_.rows)
        return f"SELECT id, x FROM (FROM {source} JOIN (VALUES {ids}) j(jid) ON v.id = j.jid {body}) q ORDER BY id"
    if wrap == "cte":
        return f"WITH c AS (SELECT * FROM {source}) SELECT id, x FROM (FROM c {body}) q ORDER BY id"
    assert wrap == "projection_above", wrap
    return f"SELECT id, x FROM (SELECT id, x FROM (FROM {source} {body}) q) p ORDER BY id"


def _groups(case_):
    """The budgets that exist: {key: (rows, lower, upper)}. A group with no limit on either side has no budget."""
    budget = BUDGETS[case_.budget]
    members = {}
    for row in case_.rows:
        key = budget.group(row)
        if key is not None:
            members.setdefault(key, []).append(row)
    groups = {key: (rows, *budget.limits(rows, case_.rows)) for key, rows in members.items()}
    return {key: group for key, group in groups.items() if group[1] is not None or group[2] is not None}


def _coefficients(case_, row):
    """The row's objective as `K*x^2 + b*x` (the constant left out), oriented as a minimization."""
    k, m, s = OBJECTIVES[case_.objective].terms(row)
    return k * m * m, -2.0 * k * m * row["t"] + s


def _solve_with_oracle(oracle_solver, case_):
    oracle_solver.create_model("direct_r3_quadratic_knapsack")
    box, budget = BOXES[case_.box], BUDGETS[case_.budget]
    linear, quadratic = {}, {}
    for row in case_.rows:
        name = f"x_{row['id']}"
        lower, upper = box.ends(row)
        oracle_solver.add_variable(
            name, VarType.CONTINUOUS, -BIG if lower is None else lower, BIG if upper is None else upper
        )
        a, b = _coefficients(case_, row)
        quadratic[(name, name)] = a
        linear[name] = b
    for index, (members, lower, upper) in enumerate(_groups(case_).values()):
        weights = {f"x_{row['id']}": budget.weight(row) for row in members}
        if lower is not None:
            oracle_solver.add_constraint(weights, ">=", lower, name=f"budget_{index}_lower")
        if upper is not None:
            oracle_solver.add_constraint(weights, "<=", upper, name=f"budget_{index}_upper")
    oracle_solver.set_quadratic_objective(linear, quadratic, ObjSense.MINIMIZE)
    return oracle_solver.solve()


def _check_assignment(case_, rows, columns, oracle, mode):
    assert columns == ["id", "x"], mode
    assert [row[0] for row in rows] == [row["id"] for row in case_.rows], mode
    values = {row[0]: row[1] for row in rows}
    box, budget = BOXES[case_.box], BUDGETS[case_.budget]
    for source in case_.rows:
        value = values[source["id"]]
        assert isinstance(value, float), (mode, source["id"], value)
        lower, upper = box.ends(source)
        assert lower is None or value >= lower - _FEASIBILITY_TOLERANCE * max(1.0, abs(lower)), (mode, value, lower)
        assert upper is None or value <= upper + _FEASIBILITY_TOLERANCE * max(1.0, abs(upper)), (mode, value, upper)
    for key, (members, lower, upper) in _groups(case_).items():
        spent = sum(budget.weight(source) * values[source["id"]] for source in members)
        if lower is not None:
            assert spent >= lower - _FEASIBILITY_TOLERANCE * max(1.0, abs(lower)), (mode, key, spent, lower)
        if upper is not None:
            assert spent <= upper + _FEASIBILITY_TOLERANCE * max(1.0, abs(upper)), (mode, key, spent, upper)
    objective = 0.0
    for source in case_.rows:
        a, b = _coefficients(case_, source)
        value = values[source["id"]]
        objective += a * value * value + b * value
    expected = oracle.objective_value
    assert abs(objective - expected) <= _OBJECTIVE_TOLERANCE * max(1.0, abs(expected)), (mode, objective, expected)
    for source in case_.rows:
        value, oracle_value = values[source["id"]], oracle.variable_values[f"x_{source['id']}"]
        assert abs(value - oracle_value) <= _AMOUNT_TOLERANCE * max(1.0, abs(oracle_value)), (
            mode,
            source["id"],
            value,
            oracle_value,
        )


def _agree(decidb_cli, oracle_solver, case_, sql):
    """Runs the case on the oracle and on both DeciDB paths, and checks they agree."""
    oracle = _solve_with_oracle(oracle_solver, case_)

    def check_assignment(rows, columns, mode):
        _check_assignment(case_, rows, columns, oracle, mode)

    agree_with_oracle(decidb_cli, sql, oracle, check_assignment)


@pytest.mark.var_real
@pytest.mark.cons_aggregate
@pytest.mark.correctness
@pytest.mark.parametrize("name", sorted(R3_CASES))
def test_r3_oracle_solver_and_direct_agree(decidb_cli, oracle_solver, name):
    case_ = R3_CASES[name]
    _agree(decidb_cli, oracle_solver, case_, _sql(case_))


# The same problem inside a parent query: the rule reads through a join and a CTE in its source, and its columns pass
# through a projection above it.
CONTEXT_CASES = [
    ("worked_example_the_budget_binds", "joined_source"),
    ("groups_each_have_a_price", "cte"),
    ("weights_of_mixed_signs_and_zero", "projection_above"),
]


@pytest.mark.correctness
@pytest.mark.parametrize("base,wrap", CONTEXT_CASES)
def test_r3_agrees_inside_a_parent_query(decidb_cli, oracle_solver, base, wrap):
    case_ = R3_CASES[base]
    _agree(decidb_cli, oracle_solver, case_, _sql_in_context(case_, wrap))


# The table declares the target NOT NULL, and that reaches the square through a subquery, a CTE and an inner join
# (DirectSourceFacts), so the square is on every row and the direct path answers.
NOT_NULL_SOURCES = {
    "subquery": "FROM (SELECT * FROM r3_rows) s",
    "cte": "WITH c AS (SELECT * FROM r3_rows) FROM c",
    "join": "FROM r3_rows JOIN (SELECT id AS jid FROM r3_rows) j ON r3_rows.id = j.jid",
}


@pytest.mark.correctness
@pytest.mark.parametrize("source", sorted(NOT_NULL_SOURCES))
def test_r3_a_not_null_target_reaches_the_square_through_the_source(decidb_cli, oracle_solver, source):
    case_ = R3_CASES["worked_example_the_budget_binds"]
    sql = f"{_table(case_)}SELECT id, x FROM ({NOT_NULL_SOURCES[source]} {_sql_body(case_)}) q ORDER BY id"
    _agree(decidb_cli, oracle_solver, case_, sql)


@pytest.mark.correctness
def test_r3_the_worked_example_gives_three_and_seven(decidb_cli):
    sql = _sql(R3_CASES["worked_example_the_budget_binds"])
    for mode in ("off", "require"):
        rows, _ = run(decidb_cli, sql, mode)
        assert [row[1] for row in rows] == pytest.approx([3.0, 7.0], abs=1e-6), mode


@pytest.mark.correctness
@pytest.mark.parametrize("budget", ["SUM(x) <= -1", "SUM(x) >= 25", "SUM(x) <= 1 AND SUM(x) >= 2"])
def test_r3_empty_source_returns_no_rows_whatever_the_budget_says(decidb_cli, budget):
    # The checks run on rows, and there are none: a budget no row can meet has no row to make infeasible.
    sql = (
        "SELECT id, x FROM (SELECT 1 AS id, 2.0::DOUBLE AS t WHERE false) "
        f"DECIDE x(REAL) SUCH THAT x <= 10 AND {budget} MINIMIZE SUM(POWER(x, 2)) - SUM(2 * t * x)"
    )
    for mode in ("off", "require"):
        assert run(decidb_cli, sql, mode)[0] == []


# ---------------------------------------------------------------------------
# Errors: both paths fail, in the same class.
# ---------------------------------------------------------------------------

_PLAIN = "x BETWEEN lo AND hi AND SUM(w * x) <= 10 MINIMIZE SUM(POWER(x - t, 2))"
_LIMIT = "x BETWEEN lo AND hi AND SUM(w * x) <= l MINIMIZE SUM(POWER(x - t, 2))"
_LINEAR = "x BETWEEN lo AND hi AND SUM(w * x) <= 10 MINIMIZE SUM(POWER(x - t, 2)) + SUM(s * x)"


class At(str):
    """A NaN or infinite value an error points at: the text of the query the caret stands inside (`assert_error_at`)."""


# (the class of the error, the text it has or where it points, the clauses, and the bad row's t, w, lo, hi, s, l).
# Row 0 is ordinary.
ERROR_CASES = {
    "target_nan": ("invalid_value", At("x - t"), _PLAIN, "'NaN'", "1.0", "0.0", "10.0", "0.0", "10.0"),
    "weight_nan": ("invalid_value", At("w * x"), _PLAIN, "4.0", "'NaN'", "0.0", "10.0", "0.0", "10.0"),
    "linear_infinite": ("invalid_value", At("s * x"), _LINEAR, "4.0", "1.0", "0.0", "10.0", "'Infinity'", "10.0"),
    "upper_end_nan": ("null_bound", At("lo AND hi"), _PLAIN, "4.0", "1.0", "0.0", "'NaN'", "0.0", "10.0"),
    "limit_nan": ("null_bound", At("<= l"), _LIMIT, "4.0", "1.0", "0.0", "10.0", "0.0", "'NaN'"),
    "empty_box": ("infeasible", "infeasible", _PLAIN, "4.0", "1.0", "3.0", "2.0", "0.0", "10.0"),
}


def _error_sql(decide, target, weight, lower, upper, linear, limit):
    def typed(value):
        return f"CAST({value} AS DOUBLE)"

    def column(normal, value, name):
        return f"CASE WHEN i = 0 THEN {normal} ELSE {typed(value)} END AS {name}"

    source = ", ".join(
        [
            "i",
            column("4.0", target, "t"),
            column("1.0", weight, "w"),
            column("0.0", lower, "lo"),
            column("10.0", upper, "hi"),
            column("0.0", linear, "s"),
            column("10.0", limit, "l"),
        ]
    )
    return (
        "CREATE OR REPLACE TEMP TABLE r3_errors(id INTEGER, t DOUBLE NOT NULL, w DOUBLE, lo DOUBLE, hi DOUBLE, "
        f"s DOUBLE NOT NULL, l DOUBLE); INSERT INTO r3_errors SELECT {source} FROM range(2) t(i); "
        f"SELECT id, x FROM (FROM r3_errors DECIDE x(REAL) SUCH THAT {decide}) q"
    )


@pytest.mark.error
@pytest.mark.parametrize("name", sorted(ERROR_CASES))
def test_r3_both_paths_raise_the_same_error(decidb_cli, name):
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


# ---------------------------------------------------------------------------
# Several decisions in one budget: each (row, decision) is one item.
# ---------------------------------------------------------------------------

# Rows (id, t, u, k): `x` is pulled toward t with curvature 1 and `y` toward u with curvature 3, both in [0, 10].
TWO_DECISION_ROWS = ((1, 4.0, 1.0, "a"), (2, 8.0, 3.0, "a"), (3, 5.0, 6.0, "b"), (4, 2.0, 2.0, None))


@dataclass(frozen=True)
class TwoDecisionCase:
    #: The budget clause, and the weight of x and of y in it.
    budget: str
    weights: tuple
    #: (rows of a group, upper limit) from the rows.
    groups: object


def _one_group(limit):
    return lambda rows: {(): (rows, limit)}


def _by_k_groups(limit):
    def groups(rows):
        result = {}
        for row in rows:
            if row[3] is not None:
                result.setdefault(row[3], ([], limit))[0].append(row)
        return result

    return groups


TWO_DECISION_CASES = {
    "two_curvatures_share_one_budget": TwoDecisionCase("SUM(x + 2 * y) <= 12", (1.0, 2.0), _one_group(12.0)),
    "a_decision_outside_the_budget": TwoDecisionCase("SUM(x) <= 10", (1.0, 0.0), _one_group(10.0)),
    "both_under_a_key": TwoDecisionCase("SUM(x + y) by (k) <= 5", (1.0, 1.0), _by_k_groups(5.0)),
}


def _two_decision_sql(case_):
    values = ", ".join(f"({i}, {t}, {u}, {sql_literal(k, 'VARCHAR')})" for i, t, u, k in TWO_DECISION_ROWS)
    return (
        "CREATE OR REPLACE TEMP TABLE r3_two(id INTEGER, t DOUBLE NOT NULL, u DOUBLE NOT NULL, k VARCHAR); "
        f"INSERT INTO r3_two VALUES {values}; "
        "SELECT id, x, y FROM (FROM r3_two DECIDE x(REAL), y(REAL) SUCH THAT x BETWEEN 0 AND 10 AND "
        f"y BETWEEN 0 AND 10 AND {case_.budget} MINIMIZE SUM(POWER(x - t, 2)) + SUM(3 * POWER(y - u, 2))) q ORDER BY id"
    )


def _two_decision_terms(row):
    """(K, b) of x and of y on the row."""
    _, t, u, _ = row
    return (1.0, -2.0 * t), (3.0, -6.0 * u)


def _solve_two_decisions(oracle_solver, case_):
    oracle_solver.create_model("direct_r3_two_decisions")
    linear, quadratic = {}, {}
    for row in TWO_DECISION_ROWS:
        for name, (k, b) in zip(("x", "y"), _two_decision_terms(row)):
            variable = f"{name}_{row[0]}"
            oracle_solver.add_variable(variable, VarType.CONTINUOUS, 0.0, 10.0)
            quadratic[(variable, variable)] = k
            linear[variable] = b
    for index, (members, limit) in enumerate(case_.groups(TWO_DECISION_ROWS).values()):
        weights = {}
        for row in members:
            for name, weight in zip(("x", "y"), case_.weights):
                if weight != 0.0:
                    weights[f"{name}_{row[0]}"] = weight
        oracle_solver.add_constraint(weights, "<=", limit, name=f"budget_{index}")
    oracle_solver.set_quadratic_objective(linear, quadratic, ObjSense.MINIMIZE)
    return oracle_solver.solve()


def _check_two_decisions(case_, rows, columns, oracle, mode):
    assert columns == ["id", "x", "y"], mode
    assert [row[0] for row in rows] == [row[0] for row in TWO_DECISION_ROWS], mode
    values = {row[0]: (row[1], row[2]) for row in rows}
    for x, y in values.values():
        for value in (x, y):
            assert -_FEASIBILITY_TOLERANCE <= value <= 10.0 + _FEASIBILITY_TOLERANCE, (mode, value)
    for members, limit in case_.groups(TWO_DECISION_ROWS).values():
        spent = sum(case_.weights[0] * values[row[0]][0] + case_.weights[1] * values[row[0]][1] for row in members)
        assert spent <= limit + _FEASIBILITY_TOLERANCE * max(1.0, abs(limit)), (mode, spent, limit)
    objective = 0.0
    for row in TWO_DECISION_ROWS:
        for value, (k, b) in zip(values[row[0]], _two_decision_terms(row)):
            objective += k * value * value + b * value
    expected = oracle.objective_value
    assert abs(objective - expected) <= _OBJECTIVE_TOLERANCE * max(1.0, abs(expected)), (mode, objective, expected)
    for row in TWO_DECISION_ROWS:
        for name, value in zip(("x", "y"), values[row[0]]):
            oracle_value = oracle.variable_values[f"{name}_{row[0]}"]
            assert abs(value - oracle_value) <= _AMOUNT_TOLERANCE * max(1.0, abs(oracle_value)), (
                mode,
                name,
                row[0],
                value,
                oracle_value,
            )


@pytest.mark.var_real
@pytest.mark.cons_aggregate
@pytest.mark.correctness
@pytest.mark.parametrize("name", sorted(TWO_DECISION_CASES))
def test_r3_several_decisions_agree_with_the_oracle(decidb_cli, oracle_solver, name):
    case_ = TWO_DECISION_CASES[name]
    oracle = _solve_two_decisions(oracle_solver, case_)

    def check_assignment(rows, columns, mode):
        _check_two_decisions(case_, rows, columns, oracle, mode)

    agree_with_oracle(decidb_cli, _two_decision_sql(case_), oracle, check_assignment)
