"""R2 (discrete separable convex resource allocation), checked three ways: the independent oracle, the solver path,
the direct path.

Every case is one DECIDE query with one `INT` decision `x` on each row, in a box, under one budget `L <= SUM(c*x) <= U`
(possibly per group, under a `when`, or with a limit read from the data, and `c` a whole constant), minimizing a sum of one square per row and
linear terms. The rows are a temporary
table that declares the target and the linear coefficient NOT NULL: a square that reads a nullable column is missing on
the rows where it is NULL, which R2 declines as R3 does. A parent query reads the same problem with the square written
apart from its target. The oracle builds its own model from the raw rows, from the targets, ends and limits each case
states in Python (never from DeciDB's reading of the SQL): one integer variable per row and one linear constraint per
side of each budget, under the expanded quadratic objective. A limit that is no whole number goes to the oracle as it
is, and its integer variables round it; a strict one goes as the whole number it admits. DeciDB then runs the query with `decide_direct_solve='off'`
(the solver) and `'require'` (direct solve; a query the rule does not apply to fails instead of quietly using the
solver). The case passes when all three agree:

- the oracle finds the problem feasible: both DeciDB runs return whole numbers inside every box and the budget whose
  objective is the oracle's. Units tied at the cut may go to other rows than the solver gives them (D4), so the amounts
  are not compared;
- the oracle finds it infeasible: both DeciDB runs raise that error.

A box read from a column never lowers the decision below its default floor of 0, as the solver path folds it; a
constant lower bound does.

What a result comparison cannot see (which plan ran, EXPLAIN, prepared plans, DIAGNOSE, pruning) stays in
`test_direct_rule_conformance.py`.

Note: `oracle_solver` caches each result under the test node id plus a hash of the test function's source. The case
tables live outside that source, so editing a case does not invalidate the cache; a stale value fails loudly with an
objective mismatch. After changing a case or the model builder, remove its entries from `results/oracle_cache.json`.
"""

import math
from dataclasses import dataclass

import pytest

from solver.types import ObjSense, VarType

from ._direct_oracle_common import _allow_direct_path  # noqa: F401  (autouse fixture)
from ._direct_oracle_common import agree_with_oracle, outcome, run, sql_literal, values_clause


BIG = 1e30  # the oracle reads a bound this large as none

# Every answer is a whole number, so the objective is exact up to the solver's own gap.
_OBJECTIVE_TOLERANCE = 1e-6

# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

COLUMNS = (
    ("id", "INTEGER"),
    ("t", "DOUBLE NOT NULL"),  # the row's target
    ("lo", "DOUBLE"),  # the lower end of the box
    ("hi", "DOUBLE"),  # the upper end of the box
    ("s", "DOUBLE NOT NULL"),  # a linear coefficient of the objective
    ("k", "VARCHAR"),  # the group key
    ("f", "BOOLEAN"),  # `when` membership
    ("l", "DOUBLE"),  # a budget limit read from the data
)
NAMES = [name for name, _ in COLUMNS]
TYPES = {name: declared.removesuffix(" NOT NULL") for name, declared in COLUMNS}


def _row(id, t, lo=0.0, hi=10.0, s=0.0, k=None, f=True, l=None):
    return dict(id=id, t=t, lo=lo, hi=hi, s=s, k=k, f=f, l=l)


# The worked example of the class: A in [0, 3] wants 2 and B in [0, 4] wants 4, and the two sum to 5. A = 2, B = 3
# and A = 1, B = 4 both cost 1: a tie at the cut.
WORKED = (_row(1, 2.0, hi=3.0), _row(2, 4.0, hi=4.0))
# Three rows with fractional targets and ends: 0.5 rounds up to 1, and row 3 stops at 8.
THREE = (_row(1, 1.3, lo=0.5), _row(2, 6.2), _row(3, 9.4, hi=8.0))
# Each row's own whole minimum is 1, three in all, though the continuous minima spend 4.2: under `SUM(x) <= 4` the
# budget binds only for the continuous answers.
ROUND_DOWN = (_row(1, 1.4), _row(2, 1.4), _row(3, 1.4))
# Each row's own whole minimum is 1, three in all, though the continuous minima spend 1.8: under `SUM(x) <= 2` the
# budget binds only for the whole answers, and its price is on the other side of 0.
ROUND_UP = (_row(1, 0.6), _row(2, 0.6), _row(3, 0.6))
# Targets that round, not floor: 2, 2 and 0 when the budget does not bind.
ROUNDED = (_row(1, 1.7), _row(2, 2.2), _row(3, 0.4))
# Targets halfway between two whole numbers: every unit owed ties with another row's.
HALVES = (_row(1, 0.5), _row(2, 0.5), _row(3, 0.5), _row(4, 0.5))
# Every row starts at an end of its box: their own minima lie outside it.
ALL_CLAMPED = (_row(1, -3.0, lo=0.0, hi=5.0), _row(2, 20.0, lo=0.0, hi=5.0))
# A box with no upper end: the budget holds the rows.
OPEN_ABOVE = (_row(1, 4.3, hi=None), _row(2, 8.6, hi=None))
# Negative targets under a constant box that reaches below 0.
NEGATIVE = (_row(1, -2.4), _row(2, -1.2), _row(3, 3.7))
# Linear coefficients beside the square.
LINEAR = (_row(1, 4.0, s=2.5), _row(2, 8.0, s=-3.0), _row(3, 5.0, s=0.0))
# Infeasible: an empty box, and a budget no assignment reaches.
EMPTY_BOX = (_row(1, 4.0, lo=3.0, hi=2.0), _row(2, 8.0))
NARROW = (_row(1, 4.0, hi=1.0), _row(2, 8.0, hi=1.5))
# Upper ends of 2.5 read from a column: rows 1 and 2 stop at 2, and a lower limit sends the rest to row 3.
CAPPED_HALF = (_row(1, 5.0, hi=2.5), _row(2, 5.0, hi=2.5), _row(3, 0.0))
# Lower ends of 1.5 read from a column: rows 1 and 2 start at 2, and an upper limit takes units from row 3.
FLOORED_HALF = (_row(1, 0.0, lo=1.5), _row(2, 0.0, lo=1.5), _row(3, 9.0))
# Fifty rows with targets spread over [-3, 12] and boxes of several widths.
# Groups: each has a price of its own, a NULL key is in no budget and takes its own whole minimum (2.7 rounds to 3),
# and a rank over all rows would give group a's unit owed to group b, whose next units cost less.
TWO_GROUPS = (
    _row(1, 1.6, k="a"),
    _row(2, 1.6, k="a"),
    _row(3, 1.9, k="b"),
    _row(4, 1.9, k="b"),
    _row(5, 2.7, k=None),
)
# A `when` that is false leaves its row out of the budget: its 3 is not part of the budget's spend.
OUTSIDE_WHEN = (_row(1, 1.6), _row(2, 1.6), _row(3, 2.7, f=False))
# Under a lower limit, rows a `when` drops (targets of 0.2, so 0) take none of the units the budget's rows owe.
OUTSIDE_WHEN_BELOW = (_row(1, 0.2, f=False), _row(2, 0.2, f=False), _row(3, 1.4), _row(4, 1.4), _row(5, 1.4))
WHEN_AND_KEYS = (
    _row(1, 1.6, k="a"),
    _row(2, 1.6, k="a"),
    _row(3, 2.7, f=False, k="a"),
    _row(4, 1.9, k="b"),
    _row(5, 2.7, k=None),
)
# Limits read from the data, no whole numbers: the tightest of a group applies, and a group of NULLs has no budget.
DATA_LIMITS = (
    _row(1, 1.6, k="a", l=3.5),
    _row(2, 1.6, k="a", l=4.9),
    _row(3, 1.6, k="b", l=2.5),
    _row(4, 1.2, k="b", l=2.5),
    _row(5, 0.6, k="c", l=None),
)
# Whole limits read from the data, where a strict limit admits one unit less (or more) than its number.
DATA_WHOLE = (
    _row(1, 1.6, k="a", l=3.0),
    _row(2, 1.6, k="a", l=4.0),
    _row(3, 1.6, k="b", l=2.0),
    _row(4, 1.2, k="b", l=2.0),
    _row(5, 0.6, k="c", l=None),
)
# Own whole minima of 2, 2 and 3 that the floors at price 0 fall two units short of: both units owed are needed.
SHORT_TWO = (_row(1, 1.6), _row(2, 1.6), _row(3, 3.3))
MANY = tuple(
    _row(i, round(-3.0 + (i * 7.31) % 15.0, 2), lo=float(i % 3), hi=float(4 + i % 9), s=round((i % 5) * 0.37, 2))
    for i in range(1, 51)
)


def _values(rows):
    return values_clause(rows, NAMES, TYPES, sql_literal)


# ---------------------------------------------------------------------------
# Budget, box and objective: each the SQL and what the oracle reads of it
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Budget:
    sql: str
    #: (the rows of a group, all rows) -> (lower, upper) limits of the group, None for no limit on a side.
    limits: object
    #: row -> the key of the group whose budget holds the row, or None when no budget holds it.
    group: object = lambda row: ()
    #: The constant coefficient `c` of every term of the sum; the limits are on `c * SUM(x)`.
    weight: float = 1.0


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


def _limits(lower, upper):
    return lambda members, rows: (lower, upper)


def _data(pick, side, strict=False):
    """The tightest data limit of a group on one side, `pick` being min or max; a strict one as the whole number past
    it, as the sum is whole."""

    def limits(members, rows):
        values = [row["l"] for row in members if row["l"] is not None]
        if strict:
            values = [math.ceil(v) - 1 if side == "upper" else math.floor(v) + 1 for v in values]
        limit = pick(values) if values else None
        return (None, limit) if side == "upper" else (limit, None)

    return limits


def _data_and_strict_two(members, rows):
    values = [row["l"] for row in members if row["l"] is not None]
    return (None, min(values + [2]))


def _negative_data_strict(members, rows):
    """`SUM(-x) > -l`: the tightest of the group's lower limits on `-SUM(x)`, each the whole number past `-l`."""
    values = [-row["l"] + 1 for row in members if row["l"] is not None]
    return (max(values) if values else None, None)


def _by_k(row):
    return None if row["k"] is None else (row["k"],)


def _everyone(row):
    return ()


def _where_f(group):
    return lambda row: group(row) if row["f"] else None


BUDGETS = {
    "le": Budget("SUM(x) <= 10", _limits(None, 10)),
    "le4": Budget("SUM(x) <= 4", _limits(None, 4)),
    "le2": Budget("SUM(x) <= 2", _limits(None, 2)),
    "eq2": Budget("SUM(x) = 2", _limits(2, 2)),
    "eq5": Budget("SUM(x) = 5", _limits(5, 5)),
    "loose": Budget("SUM(x) <= 1000", _limits(None, 1000)),
    "ge": Budget("SUM(x) >= 20", _limits(20, None)),
    "eq": Budget("SUM(x) = 12", _limits(12, 12)),
    "between_upper_binds": Budget("SUM(x) BETWEEN 2 AND 10", _limits(2, 10)),
    "between_lower_binds": Budget("SUM(x) BETWEEN 18 AND 30", _limits(18, 30)),
    "repeated": Budget("SUM(x) <= 10 AND SUM(x) >= 2", _limits(2, 10)),
    "crossing": Budget("SUM(x) <= 1 AND SUM(x) >= 2", _limits(2, 1)),
    # A limit that is no whole number rounds toward the feasible side, and a strict one steps past it.
    "fraction_upper": Budget("SUM(x) <= 9.5", _limits(None, 9)),
    "fraction_lower": Budget("SUM(x) >= 18.5", _limits(19, None)),
    "strict_upper": Budget("SUM(x) < 10", _limits(None, 9)),
    "strict_lower": Budget("SUM(x) > 19", _limits(20, None)),
    "strict_fraction": Budget("SUM(x) < 9.5", _limits(None, 9)),
    # Of two equal limits on one side, the strict one holds.
    "strict_and_not": Budget("SUM(x) <= 10 AND SUM(x) < 10", _limits(None, 9)),
    "not_and_strict": Budget("SUM(x) < 10 AND SUM(x) <= 10", _limits(None, 9)),
    # Of two limits on one side, the tighter one holds, strict or not.
    "strict_looser": Budget("SUM(x) < 12 AND SUM(x) <= 10", _limits(None, 10)),
    "strict_looser_after": Budget("SUM(x) <= 10 AND SUM(x) < 12", _limits(None, 10)),
    "strict_tighter": Budget("SUM(x) <= 12 AND SUM(x) < 10", _limits(None, 9)),
    "strict_tighter_after": Budget("SUM(x) < 10 AND SUM(x) <= 12", _limits(None, 9)),
    "ge7": Budget("SUM(x) >= 7", _limits(7, None)),
    "le8": Budget("SUM(x) <= 8", _limits(None, 8)),
    # An equality that is no whole number has no whole answer.
    "eq_fraction": Budget("SUM(x) = 11.5", _limits(12, 11)),
    "le_minus4": Budget("SUM(x) <= -4", _limits(None, -4)),
    "ge_minus3": Budget("SUM(x) >= -3", _limits(-3, None)),
    "many": Budget("SUM(x) = 200", _limits(200, 200)),
    "many_le": Budget("SUM(x) <= 140", _limits(None, 140)),
    # Scopes.
    "by": Budget("SUM(x) by (k) <= 3", _limits(None, 3), _by_k),
    # `per k:` with no `by` states the budget of every row once per class of k: one budget over all rows.
    "per": Budget("per k: SUM(x) <= 5", _limits(None, 5)),
    "per_by": Budget("per k: SUM(x) by (k) <= 3", _limits(None, 3), _by_k),
    "when": Budget("when f: SUM(x) <= 3", _limits(None, 3), _where_f(_everyone)),
    "when_ge": Budget("when f: SUM(x) >= 5", _limits(5, None), _where_f(_everyone)),
    "sum_when": Budget("SUM(when f: x) <= 3", _limits(None, 3), _where_f(_everyone)),
    "when_by": Budget("when f: SUM(x) by (k) <= 2", _limits(None, 2), _where_f(_by_k)),
    # Limits read from the data.
    "data_upper": Budget("SUM(x) <= l", _data(min, "upper")),
    "by_data_upper": Budget("SUM(x) by (k) <= l", _data(min, "upper"), _by_k),
    "by_data_lower": Budget("SUM(x) by (k) >= l", _data(max, "lower"), _by_k),
    "by_data_strict_upper": Budget("SUM(x) by (k) < l", _data(min, "upper", strict=True), _by_k),
    "by_data_strict_lower": Budget("SUM(x) by (k) > l", _data(max, "lower", strict=True), _by_k),
    "data_and_strict_constant": Budget("SUM(x) <= l AND SUM(x) < 3", _data_and_strict_two),
    # A constant coefficient: the limits divide by it, round toward the feasible side, and swap when it is negative.
    "coefficient_divides": Budget("SUM(2*x) <= 10", _limits(None, 10), weight=2.0),
    "coefficient_rounds_down": Budget("SUM(2*x) <= 9", _limits(None, 9), weight=2.0),
    "coefficient_rounds_up": Budget("SUM(3*x) >= 61", _limits(61, None), weight=3.0),
    "coefficient_written_twice": Budget("SUM(x + x) <= 9", _limits(None, 9), weight=2.0),
    # Six terms of one coefficient: the weight is their sum divided by 6, where six quotients of 1/6 fall short of 1.
    "coefficient_written_six_times": Budget("SUM(x + x + x + x + x + x) <= 1000", _limits(None, 1000), weight=6.0),
    "coefficient_negative": Budget("SUM(-x) >= -5", _limits(-5, None), weight=-1.0),
    "coefficient_negative_strict": Budget("SUM(-2*x) < -40", _limits(None, -41), weight=-2.0),
    "coefficient_odd_equality": Budget("SUM(2*x) = 9", _limits(9, 9), weight=2.0),
    "coefficient_data": Budget("SUM(2*x) by (k) <= l", _data(min, "upper"), _by_k, weight=2.0),
    "coefficient_negative_data_strict": Budget("SUM(-x) by (k) > -l", _negative_data_strict, _by_k, weight=-1.0),
}


def _row_ends(row):
    # A bound read from a column never lowers the default floor of 0; a NULL bound is none.
    return (max(0.0, row["lo"]) if row["lo"] is not None else 0.0, row["hi"])


BOXES = {
    "column": Box("x >= lo AND x <= hi", _row_ends),
    "between": Box("x BETWEEN lo AND hi", _row_ends),
    "default": Box("x <= 1e30", lambda row: (0.0, None)),
    "free": Box("x >= -1e30", lambda row: (None, None)),
    "constant": Box("x BETWEEN 1 AND 6", lambda row: (1.0, 6.0)),
    "below_zero": Box("x BETWEEN -3 AND 6", lambda row: (-3.0, 6.0)),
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
}


@dataclass(frozen=True)
class Case:
    rows: tuple
    budget: str = "le"
    box: str = "column"
    objective: str = "target"


R2_CASES = {}


def add(name, rows, **kwargs):
    assert name not in R2_CASES, name
    R2_CASES[name] = Case(rows, **kwargs)


# Where the budget binds: the whole answers' sum against the continuous one.
add("worked_example_ties_at_the_cut", WORKED, budget="eq5")
add("binds_for_the_continuous_answers_only", ROUND_DOWN, budget="le4")
add("binds_for_the_whole_answers_only", ROUND_UP, budget="le2")
add("budget_does_not_bind_targets_round", ROUNDED, budget="loose")
add("every_unit_owed_is_tied", HALVES, budget="eq2")
add("three_rows_upper_limit_binds", THREE)
add("three_rows_lower_limit_binds", THREE, budget="ge")
add("equality", THREE, budget="eq")
add("between_upper_side_binds", THREE, budget="between_upper_binds")
add("between_lower_side_binds", THREE, budget="between_lower_binds")
add("limits_written_apart", THREE, budget="repeated")
add("limits_that_cross_are_infeasible", THREE, budget="crossing")
add("every_row_starts_clamped", ALL_CLAMPED, budget="le4")
# Limits that are no whole number, and strict ones.
add("upper_limit_rounds_down", THREE, budget="fraction_upper")
add("lower_limit_rounds_up", THREE, budget="fraction_lower")
add("strict_upper_limit", THREE, budget="strict_upper")
add("strict_lower_limit", THREE, budget="strict_lower")
add("strict_fractional_limit", THREE, budget="strict_fraction")
add("strict_limit_after_an_equal_one", THREE, budget="strict_and_not")
add("strict_limit_before_an_equal_one", THREE, budget="not_and_strict")
add("looser_strict_limit_before_a_tighter_one", THREE, budget="strict_looser")
add("looser_strict_limit_after_a_tighter_one", THREE, budget="strict_looser_after")
add("tighter_strict_limit_after_a_looser_one", THREE, budget="strict_tighter")
add("tighter_strict_limit_before_a_looser_one", THREE, budget="strict_tighter_after")
add("equality_between_whole_numbers_is_infeasible", THREE, budget="eq_fraction")
# The box.
add("box_between", THREE, box="between")
add("box_open_above", OPEN_ABOVE, box="default", budget="eq")
add("box_free_lower_limit_binds", NEGATIVE, box="free", budget="ge")
add("box_free_negative_limit_does_not_bind", NEGATIVE, box="free", budget="ge_minus3")
add("box_free_upper_limit_binds", NEGATIVE, box="free", budget="le_minus4")
add("box_constant", THREE, box="constant")
add("box_below_zero", NEGATIVE, box="below_zero", budget="le_minus4")
add("box_empty_is_infeasible", EMPTY_BOX)
add("box_fractional_upper_end_from_a_column", CAPPED_HALF, budget="ge7")
add("box_fractional_lower_end_from_a_column", FLOORED_HALF, budget="le8")
add("budget_out_of_reach_is_infeasible", NARROW, budget="ge")
# The objective.
add("square_weighted", THREE, objective="weighted")
add("square_with_a_slope", THREE, objective="slope", budget="le4")
add("maximize_a_concave_square", THREE, objective="maximize")
add("linear_part_beside_the_square", LINEAR, objective="linear_part")
add("linear_term_inside_the_square_part", LINEAR, objective="linear_inside")
add("square_apart_from_its_target", THREE, objective="apart")
# Many rows.
# Scopes.
add("groups_each_have_a_price", TWO_GROUPS, budget="by")
add("groups_per_class", TWO_GROUPS, budget="per")
add("groups_per_class_and_key", TWO_GROUPS, budget="per_by")
add("when_rows_it_drops_are_outside_the_budget", OUTSIDE_WHEN, budget="when")
add("when_inside_the_sum", OUTSIDE_WHEN, budget="sum_when")
add("when_rows_it_drops_take_no_unit_owed", OUTSIDE_WHEN_BELOW, budget="when_ge")
add("when_and_a_key", WHEN_AND_KEYS, budget="when_by")
# Limits read from the data.
add("data_limit_one_budget_takes_the_tightest", DATA_LIMITS, budget="data_upper")
add("data_limit_per_group_rounds_down", DATA_LIMITS, budget="by_data_upper")
add("data_limit_from_below_per_group_rounds_up", DATA_LIMITS, budget="by_data_lower")
add("data_limit_strict_per_group", DATA_WHOLE, budget="by_data_strict_upper")
add("data_limit_strict_from_below_per_group", DATA_WHOLE, budget="by_data_strict_lower")
add("data_limit_beside_a_strict_constant", DATA_LIMITS, budget="data_and_strict_constant")
# A constant coefficient.
add("coefficient_that_divides_the_limit", THREE, budget="coefficient_divides")
add("coefficient_upper_limit_rounds_down", THREE, budget="coefficient_rounds_down")
add("coefficient_lower_limit_rounds_up", THREE, budget="coefficient_rounds_up")
add("coefficient_written_as_two_terms", THREE, budget="coefficient_written_twice")
add("coefficient_written_as_six_terms", SHORT_TWO, budget="coefficient_written_six_times")
add("coefficient_negative_swaps_the_sides", THREE, budget="coefficient_negative")
add("coefficient_negative_strict_limit", THREE, budget="coefficient_negative_strict")
add("coefficient_odd_equality_is_infeasible", THREE, budget="coefficient_odd_equality")
add("coefficient_with_data_limits", DATA_LIMITS, budget="coefficient_data")
add("coefficient_negative_with_strict_data_limits", DATA_WHOLE, budget="coefficient_negative_data_strict")
add("fifty_rows_equality", MANY, budget="many")
add("fifty_rows_upper_limit", MANY, budget="many_le", objective="linear_part")


def _sql_body(case_, objective=None):
    box = BOXES[case_.box]
    budget = BUDGETS[case_.budget]
    objective = OBJECTIVES[objective or case_.objective]
    return f"DECIDE x(INT) SUCH THAT {box.sql} AND {budget.sql} {objective.sql}"


def _table(case_):
    """The statements that make the rows a table `r2_rows` with the columns COLUMNS declares."""
    columns = ", ".join(f"{name} {declared}" for name, declared in COLUMNS)
    return f"CREATE OR REPLACE TEMP TABLE r2_rows({columns}); INSERT INTO r2_rows VALUES {_values(case_.rows)}; "


def _sql(case_):
    return f"{_table(case_)}SELECT id, x FROM (FROM r2_rows {_sql_body(case_)}) q ORDER BY id"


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


def _coefficients(case_, row):
    """The row's objective as `K*x^2 + b*x` (the constant left out), oriented as a minimization."""
    k, m, s = OBJECTIVES[case_.objective].terms(row)
    return k * m * m, -2.0 * k * m * row["t"] + s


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


def _solve_with_oracle(oracle_solver, case_):
    oracle_solver.create_model("direct_r2_discrete_resource_allocation")
    box = BOXES[case_.box]
    linear, quadratic = {}, {}
    for row in case_.rows:
        name = f"x_{row['id']}"
        low, high = box.ends(row)
        oracle_solver.add_variable(name, VarType.INTEGER, -BIG if low is None else low, BIG if high is None else high)
        a, b = _coefficients(case_, row)
        quadratic[(name, name)] = a
        linear[name] = b
    for index, (members, lower, upper) in enumerate(_groups(case_).values()):
        weights = {f"x_{row['id']}": BUDGETS[case_.budget].weight for row in members}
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
    box = BOXES[case_.box]
    for source in case_.rows:
        value = values[source["id"]]
        assert isinstance(value, int), (mode, source["id"], value)
        low, high = box.ends(source)
        assert low is None or value >= math.ceil(low), (mode, value, low)
        assert high is None or value <= math.floor(high), (mode, value, high)
    for key, (members, lower, upper) in _groups(case_).items():
        spent = BUDGETS[case_.budget].weight * sum(values[source["id"]] for source in members)
        assert lower is None or spent >= lower, (mode, key, spent, lower)
        assert upper is None or spent <= upper, (mode, key, spent, upper)
    objective = 0.0
    for source in case_.rows:
        a, b = _coefficients(case_, source)
        value = values[source["id"]]
        objective += a * value * value + b * value
    expected = oracle.objective_value
    assert abs(objective - expected) <= _OBJECTIVE_TOLERANCE * max(1.0, abs(expected)), (mode, objective, expected)


def _agree(decidb_cli, oracle_solver, case_, sql):
    """Runs the case on the oracle and on both DeciDB paths, and checks they agree."""
    oracle = _solve_with_oracle(oracle_solver, case_)

    def check_assignment(rows, columns, mode):
        _check_assignment(case_, rows, columns, oracle, mode)

    agree_with_oracle(decidb_cli, sql, oracle, check_assignment)


@pytest.mark.var_integer
@pytest.mark.cons_aggregate
@pytest.mark.correctness
@pytest.mark.parametrize("name", sorted(R2_CASES))
def test_r2_oracle_solver_and_direct_agree(decidb_cli, oracle_solver, name):
    case_ = R2_CASES[name]
    _agree(decidb_cli, oracle_solver, case_, _sql(case_))


# The same problem inside a parent query: the rule reads through a join and a CTE in its source, and its columns pass
# through a projection above it.
CONTEXT_CASES = [
    ("three_rows_upper_limit_binds", "joined_source"),
    ("binds_for_the_whole_answers_only", "cte"),
    ("fifty_rows_equality", "projection_above"),
]


@pytest.mark.correctness
@pytest.mark.parametrize("base,wrap", CONTEXT_CASES)
def test_r2_agrees_inside_a_parent_query(decidb_cli, oracle_solver, base, wrap):
    case_ = R2_CASES[base]
    _agree(decidb_cli, oracle_solver, case_, _sql_in_context(case_, wrap))


@pytest.mark.correctness
def test_r2_the_untied_example_gives_three_and_seven(decidb_cli):
    # Targets 4.2 and 7.6 under SUM(x) <= 10: the continuous answers 3.3 and 6.7 floor to 3 and 6, and the unit owed
    # goes to the second row, whose next unit is the cheaper.
    sql = (
        "SELECT id, x FROM (FROM (VALUES (1, 4.2::DOUBLE), (2, 7.6::DOUBLE)) v(id, t) DECIDE x(INT) "
        "SUCH THAT x BETWEEN 0 AND 10 AND SUM(x) <= 10 MINIMIZE SUM(POWER(x, 2)) - SUM(2 * t * x)) q ORDER BY id"
    )
    for mode in ("off", "require"):
        rows, _ = run(decidb_cli, sql, mode)
        assert [row[1] for row in rows] == [3, 7], mode


@pytest.mark.correctness
@pytest.mark.parametrize("budget", ["SUM(x) <= -1", "SUM(x) >= 25", "SUM(x) = 2.5", "SUM(x) <= 1 AND SUM(x) >= 2"])
def test_r2_empty_source_returns_no_rows_whatever_the_budget_says(decidb_cli, budget):
    # The checks run on rows, and there are none: a budget no row can meet has no row to make infeasible.
    sql = (
        "SELECT id, x FROM (SELECT 1 AS id, 2.0::DOUBLE AS t WHERE false) "
        f"DECIDE x(INT) SUCH THAT x <= 10 AND {budget} MINIMIZE SUM(POWER(x, 2)) - SUM(2 * t * x)"
    )
    for mode in ("off", "require"):
        assert run(decidb_cli, sql, mode)[0] == []


# ---------------------------------------------------------------------------
# Errors: both paths fail, in the same class.
# ---------------------------------------------------------------------------

_PLAIN = "x BETWEEN lo AND hi AND SUM(x) <= 10 MINIMIZE SUM(POWER(x - t, 2))"
_LINEAR = "x BETWEEN lo AND hi AND SUM(x) <= 10 MINIMIZE SUM(POWER(x - t, 2)) + SUM(s * x)"


class At(str):
    """A NaN or infinite value an error points at: the text of the query the caret stands inside (`assert_error_at`)."""


# (the class of the error, the text it has or where it points, the clauses, and the bad row's t, lo, hi, s).
# Row 0 is ordinary.
ERROR_CASES = {
    "target_nan": ("invalid_value", At("x - t"), _PLAIN, "'NaN'", "0.0", "10.0", "0.0"),
    "linear_infinite": ("invalid_value", At("s * x"), _LINEAR, "4.0", "0.0", "10.0", "'Infinity'"),
    "upper_end_nan": ("null_bound", At("lo AND hi"), _PLAIN, "4.0", "0.0", "'NaN'", "0.0"),
    "empty_box": ("infeasible", "infeasible", _PLAIN, "4.0", "3.0", "2.0", "0.0"),
}


def _error_sql(decide, target, lower, upper, linear):
    def typed(value):
        return f"CAST({value} AS DOUBLE)"

    def column(normal, value, name):
        return f"CASE WHEN i = 0 THEN {normal} ELSE {typed(value)} END AS {name}"

    source = ", ".join(
        [
            "i",
            column("4.0", target, "t"),
            column("0.0", lower, "lo"),
            column("10.0", upper, "hi"),
            column("0.0", linear, "s"),
        ]
    )
    return (
        "CREATE OR REPLACE TEMP TABLE r2_errors(id INTEGER, t DOUBLE NOT NULL, lo DOUBLE, hi DOUBLE, "
        f"s DOUBLE NOT NULL); INSERT INTO r2_errors SELECT {source} FROM range(2) t(i); "
        f"SELECT id, x FROM (FROM r2_errors DECIDE x(INT) SUCH THAT {decide}) q"
    )


@pytest.mark.error
@pytest.mark.parametrize("name", sorted(ERROR_CASES))
def test_r2_both_paths_raise_the_same_error(decidb_cli, name):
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
