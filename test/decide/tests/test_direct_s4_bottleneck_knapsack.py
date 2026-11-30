"""S4 (cardinality-constrained bottleneck knapsack), checked three ways: the independent oracle, the solver path, the
direct path.

Every case is one DECIDE query: a `BOOL` decision `x` on each row, a count `SUM(x) = k`, one budget `SUM(w*x) <= B`
(a constant or a column on the right, both optionally `by (g)`), and the objective `MAXIMIZE MAX(r*x)`, optionally
under a `when`. The oracle builds a 0-1 model of its own from the raw rows and what each case states in Python (never
from DeciDB's reading of the SQL): binary `x`, a count and a budget per group, and the MAX as a variable `z` that one
selector `y` ties to one read row (`y_i = 1` implies `z <= r_i * x_i`). A row the MAX does not read (a NULL reward, a
row its `when` drops) has no selector. DeciDB then runs the query with `decide_direct_solve='off'` (the solver) and
`'require'` (direct solve; a query the rule does not apply to fails instead of quietly using the solver). The case
passes when all three agree:

- the oracle finds the problem feasible: both DeciDB runs return an assignment that meets the count and the budget in
  every group, and whose MAX over the rows it reads reaches the oracle's (rows may differ on ties);
- the oracle finds it infeasible, or the data is invalid (NaN): both DeciDB runs raise that error.

Every weight and limit is a dyadic rational, so sums of them are exact in a double and the budget is checked without a
tolerance. A total within rounding of the budget goes in the boundary test, where direct solve is compared with the
solver path alone.

Note: `oracle_solver` caches each result under the test node id plus a hash of the test function's source. The case
table and the model builder live outside that source, so editing a case does not invalidate the cache; a stale value
fails loudly with an objective mismatch. After changing a case or the model builder, remove its entries from
`results/oracle_cache.json`.
"""

import math
from dataclasses import dataclass

import pytest

from decidb_cli import DeciDBCliError
from solver.types import ObjSense, VarType

from ._direct_differential import error_class
from ._direct_oracle_common import _allow_direct_path  # noqa: F401  (autouse fixture)
from ._direct_oracle_common import agree_with_oracle
from ._direct_oracle_common import outcome as _outcome, run as _run, sql_literal, values_clause

# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

COLUMNS = (
    ("id", "INTEGER"),
    ("g", "VARCHAR"),  # the `by` key
    ("r", "DOUBLE"),  # the reward the MAX reads, of any sign or NULL
    ("w", "DOUBLE"),  # the weight of the row in the budget, of any sign
    ("cap", "DOUBLE"),  # a limit read from the data
    ("flag", "BOOLEAN"),  # the `when` of the MAX
)
NAMES = [name for name, _ in COLUMNS]
TYPES = dict(COLUMNS)
X = len(NAMES)  # the column of x in a result row

# A reward bound for the oracle's MAX variable: every reward is far inside it.
BIG = 1000.0


def _rows(rewards, weights, group="a", caps=None, flags=None):
    """One row per reward and weight, numbered from 1, in one group (or in the groups `group` lists)."""
    groups = group if isinstance(group, (list, tuple)) else [group] * len(rewards)
    caps = caps if caps is not None else [0.0] * len(rewards)
    flags = flags if flags is not None else [True] * len(rewards)
    return tuple(
        dict(id=i, g=g, r=r, w=w, cap=c, flag=f)
        for i, (r, w, g, c, f) in enumerate(zip(rewards, weights, groups, caps, flags), 1)
    )


def _values(rows):
    return values_clause(rows, NAMES, TYPES, sql_literal)


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    rows: tuple
    #: The count's k as written, and its number of rows (None when no number of rows meets it).
    k: str
    #: The budget's limit as written, and (row) -> the limit the row's instance states.
    limit: str
    limit_of: object
    #: True when the count and the budget are `by (g)`: a row with a NULL key is in no group.
    by: bool = False
    #: True when the MAX reads the rows under `when flag`.
    when: bool = False


CASES = {}


def add(name, rows, k, limit, by=False, when=False):
    if isinstance(limit, str):
        limit_of = lambda row: row["cap"]  # noqa: E731  (a column)
    else:
        number = float(limit)
        limit_of = lambda row: number  # noqa: E731
        limit = repr(number)
    CASES[name] = Case(tuple(rows), str(k), limit, limit_of, by, when)


# The worked example of definition.md: two of A, B, C, D under 9. A (reward 10, weight 8) is the anchor, outside the two
# lightest, and D (weight 1) completes it.
WORKED = _rows([10.0, 9.0, 4.0, 3.0], [8.0, 6.0, 2.0, 1.0])
add("worked_example", WORKED, 2, 9)
# k = 1: the best row that fits alone: B (reward 9, weight 6), since A weighs 8.
add("k_one", WORKED, 1, 7)
# k = 0: nothing is selected, and the empty selection fits 5.
add("k_zero", WORKED, 0, 5)
# k is every row: everything is selected when the total (17) fits.
add("k_equal_to_the_rows", WORKED, 4, 17)
# The anchor is among the k lightest: B (reward 8, weight 2) is the second lightest, and the two lightest fit 3.
add("anchor_among_the_lightest", _rows([1.0, 8.0, 2.0, 3.0], [1.0, 2.0, 3.0, 4.0]), 2, 3)
# The anchor is outside the k lightest: the heaviest row has the best reward, and fits beside the two lightest.
add("anchor_outside_the_lightest", _rows([1.0, 2.0, 3.0, 9.0], [1.0, 2.0, 3.0, 4.0]), 3, 7)
# A heavier anchor that does not fit gives way to the best one that does.
add("best_anchor_does_not_fit", _rows([1.0, 2.0, 3.0, 9.0], [1.0, 2.0, 3.0, 5.0]), 3, 7)
# Negative weights: -3 makes room for the reward 10 (weight 5) under a budget of 3.
add("negative_weights", _rows([1.0, 2.0, 3.0, 4.0, 10.0], [-3.0, -1.0, 2.0, 4.0, 5.0]), 2, 3)
# A negative budget met only with a negative weight.
add("negative_budget", _rows([1.0, 5.0, 3.0], [-4.0, 2.0, 1.0]), 2, -2)
# Negative rewards, fewer picks than rows: a row left out adds 0 to the MAX, so the objective is 0.
add("negative_rewards", _rows([-10.0, -9.0, -4.0, -3.0], [8.0, 6.0, 2.0, 1.0]), 2, 9)
# Negative rewards, every row picked: the MAX is the best of them.
add("negative_rewards_every_row", _rows([-10.0, -9.0, -4.0], [8.0, 6.0, 2.0]), 3, 16)
# A reward of -1 beside five NULL rewards, five of six rows: the MAX reads only the -1 row, so leaving it out scores 0.
NULLS = _rows([-1.0, None, None, None, None, None], [1.0] * 6)
add("null_rewards_beside_a_negative_one", NULLS, 5, 10)
# Every reward NULL: the MAX reads no row, so the objective is 0 whatever the pick and any 2 rows that fit 4 answer.
add("null_rewards_every_row", _rows([None, None, None, None], [3.0, 1.0, 2.0, 4.0]), 2, 4)
# The row the MAX reads is among the k lightest, so leaving it out takes the next lightest row: 2 + 3 fits 5, not 4.
LEFT_OUT = _rows([-1.0, None, None], [1.0, 2.0, 3.0])
add("left_out_row_needs_the_next_lightest", LEFT_OUT, 2, 5)
add("left_out_row_does_not_fit", LEFT_OUT, 2, 4)
# The MAX under a `when`: it reads rows 1 and 3 alone. Rows 2 and 4 have the best rewards but count for nothing.
WHEN_ROWS = _rows([-2.0, 20.0, -1.0, 30.0], [1.0, 1.0, 1.0, 1.0], flags=[True, False, True, False])
add("objective_when_drops_rows", WHEN_ROWS, 2, 4, when=True)
add("objective_when_every_read_row_selected", WHEN_ROWS, 4, 4, when=True)
# Tied rewards and tied weights: any of the optimal selections.
add("tied_rewards", _rows([5.0, 5.0, 5.0, 1.0], [3.0, 2.0, 1.0, 1.0]), 2, 4)
add("tied_weights", _rows([1.0, 7.0, 3.0, 7.0, 2.0], [2.0, 2.0, 2.0, 2.0, 1.0]), 3, 5)
# A limit read from the data: the tightest of the rows' limits (7) rules.
add("data_limit", _rows([10.0, 9.0, 4.0, 3.0], [8.0, 6.0, 2.0, 1.0], caps=[9.0, 7.0, 12.0, 8.0]), 2, "cap")
# Groups. a holds the worked example (9), b selects its one reward of 6 under 5, c's rewards are all NULL (any two
# rows that fit), d has negative rewards only and leaves one out, and the rows with a NULL key are in no group: the
# reward 50 is selected and the reward -50 is not.
GROUPED = _rows(
    [10.0, 9.0, 4.0, 3.0, 6.0, 1.0, 2.0, None, None, None, -5.0, -6.0, -7.0, 50.0, -50.0],
    [8.0, 6.0, 2.0, 1.0, 3.0, 1.0, 1.0, 2.0, 1.0, 3.0, 1.0, 1.0, 1.0, 100.0, 100.0],
    group=["a"] * 4 + ["b"] * 3 + ["c"] * 3 + ["d"] * 3 + [None, None],
    caps=[9.0] * 4 + [5.0] * 3 + [4.0] * 3 + [9.0] * 3 + [0.0, 0.0],
)
add("by_groups_with_different_budgets", GROUPED, 2, "cap", by=True)
add("by_groups_with_one_constant_budget", GROUPED, 2, 9, by=True)

# Infeasible: k above the rows, k below 0, k not whole, no anchor fits, the empty selection over a negative budget, and
# one group's k lightest rows over its budget.
add("k_above_the_rows", WORKED, 5, 100)
add("k_below_zero", WORKED, -1, 100)
add("k_not_whole", WORKED, 1.5, 100)
add("no_anchor_fits", WORKED, 2, 2)
add("k_zero_over_a_negative_budget", WORKED, 0, -1)
add("one_group_infeasible", GROUPED, 3, "cap", by=True)


# ---------------------------------------------------------------------------
# Running a case
# ---------------------------------------------------------------------------


def _decide(case):
    by = " by (g)" if case.by else ""
    objective = "MAX(when flag: r*x)" if case.when else "MAX(r*x)"
    return f"DECIDE x(BOOL) SUCH THAT SUM(x){by} = {case.k} AND SUM(w*x){by} <= {case.limit} MAXIMIZE {objective}"


def _sql(case, wrap="plain"):
    """The case as a query. `plain` selects every source column and `x`, ordered by id."""
    decide = _decide(case)
    columns = ", ".join(NAMES)
    select = f"SELECT {columns}, x"
    if wrap == "plain":
        return f"{select} FROM (FROM (VALUES {_values(case.rows)}) t({columns}) {decide}) q ORDER BY id"
    if wrap == "joined_source":
        # The weights come from a second table through a join, so the source is not a scan.
        others = [name for name in NAMES if name != "w"]
        base = f"(VALUES {values_clause(case.rows, others, TYPES, sql_literal)}) t({', '.join(others)})"
        weights = f"(VALUES {values_clause(case.rows, ['id', 'w'], TYPES, sql_literal)}) z(id, w)"
        picked = ", ".join("z.w" if name == "w" else f"t.{name}" for name in NAMES)
        joined = f"SELECT {picked} FROM {base} JOIN {weights} ON z.id = t.id"
        return f"{select} FROM (FROM ({joined}) j {decide}) q ORDER BY id"
    raise ValueError(wrap)


def _read(case, row):
    """Whether the MAX reads the row: its reward is not NULL, and its `when` keeps it."""
    return row["r"] is not None and (not case.when or row["flag"])


def _groups(case):
    """key -> the rows of that group; the rows with a NULL key under `by` are in none."""
    groups = {}
    for row in case.rows:
        if case.by and row["g"] is None:
            continue
        groups.setdefault(row["g"] if case.by else None, []).append(row)
    return groups


def _solve_with_oracle(oracle_solver, case):
    oracle_solver.create_model("direct_s4_bottleneck_knapsack")
    for row in case.rows:
        oracle_solver.add_variable(f"x_{row['id']}", VarType.BINARY)
    k = float(case.k)
    for members in _groups(case).values():
        oracle_solver.add_constraint({f"x_{row['id']}": 1.0 for row in members}, "=", k)
        weights = {f"x_{row['id']}": row["w"] for row in members}
        for limit in {case.limit_of(row) for row in members}:
            oracle_solver.add_constraint(weights, "<=", limit)
    read = [row for row in case.rows if _read(case, row)]
    if not read:
        oracle_solver.set_objective({}, ObjSense.MAXIMIZE)
        return oracle_solver.solve()
    oracle_solver.add_variable("z", VarType.CONTINUOUS, lb=-BIG, ub=BIG)
    for row in read:
        oracle_solver.add_variable(f"y_{row['id']}", VarType.BINARY)
        oracle_solver.add_indicator_constraint(f"y_{row['id']}", 1, {"z": 1.0, f"x_{row['id']}": -row["r"]}, "<=", 0.0)
    oracle_solver.add_constraint({f"y_{row['id']}": 1.0 for row in read}, "=", 1.0)
    oracle_solver.set_objective({"z": 1.0}, ObjSense.MAXIMIZE)
    return oracle_solver.solve()


def _check_assignment(case, rows, columns, oracle, mode):
    assert columns == NAMES + ["x"], mode
    assert [row[0] for row in rows] == [row["id"] for row in case.rows], mode
    assert all(type(row[X]) is int and row[X] in (0, 1) for row in rows), (mode, rows)
    selected = {row[0]: row[X] for row in rows}
    for key, members in _groups(case).items():
        assert sum(selected[row["id"]] for row in members) == float(case.k), (mode, key)
        spent = sum(row["w"] * selected[row["id"]] for row in members)
        assert all(spent <= case.limit_of(row) for row in members), (mode, key, spent)
    values = [row["r"] * selected[row["id"]] for row in case.rows if _read(case, row)]
    if values:
        assert math.isclose(max(values), oracle.objective_value, abs_tol=1e-6), (mode, max(values), oracle)


def _agree(decidb_cli, oracle_solver, case, wrap="plain"):
    """Runs the case on the oracle and on the chosen DeciDB paths, and checks they agree."""
    sql = _sql(case, wrap)
    oracle = _solve_with_oracle(oracle_solver, case)

    def check_assignment(rows, columns, mode):
        _check_assignment(case, rows, columns, oracle, mode)

    # The solver path warns of an objective that is 0 on every row when the MAX reads no row of the source.
    reads_none = not any(_read(case, row) for row in case.rows)
    warnings = ("the objective is 0 whatever the decisions",) if reads_none else ()
    agree_with_oracle(decidb_cli, sql, oracle, check_assignment, warnings=warnings)


@pytest.mark.var_boolean
@pytest.mark.cons_aggregate
@pytest.mark.correctness
@pytest.mark.parametrize("name", sorted(CASES))
def test_s4_oracle_solver_and_direct_agree(decidb_cli, oracle_solver, name):
    _agree(decidb_cli, oracle_solver, CASES[name])


# The same problem inside a parent query: a join in the source, which the rule reads through, is checked against the
# oracle.
@pytest.mark.var_boolean
@pytest.mark.cons_aggregate
@pytest.mark.sql_subquery
@pytest.mark.correctness
def test_s4_agrees_with_the_oracle_over_a_joined_source(decidb_cli, oracle_solver):
    _agree(decidb_cli, oracle_solver, CASES["worked_example"], wrap="joined_source")


# A parent that limits or filters the result still gets the answer of the whole problem: the anchor of the worked
# example is row 1, and a plan that solved only the rows the parent keeps would select rows 3 and 4. The optimum is
# unique, so the rows of the two paths are equal.
@pytest.mark.var_boolean
@pytest.mark.cons_aggregate
@pytest.mark.sql_subquery
@pytest.mark.correctness
def test_s4_a_parent_limit_or_filter_still_solves_the_whole_problem(decidb_cli):
    source = f"(VALUES {_values(WORKED)}) t({', '.join(NAMES)})"
    inner = f"SELECT id, x FROM (FROM {source} {_decide(CASES['worked_example'])}) q"
    for outer in (f"{inner} ORDER BY id LIMIT 1", f"SELECT * FROM ({inner}) WHERE id >= 3 ORDER BY id"):
        off = _run(decidb_cli, outer, "off")[0]
        assert _run(decidb_cli, outer, "require")[0] == off, outer


# Tied weights at scale. The rank and the running total must come from one sort: two sorts of rows that tie could order
# them differently, and the total at rank k would not be the total of the rows ranked up to k. DuckDB sorts in parallel
# only over a source that scans in parallel, which a table of more than a couple of row groups (122,880 rows each) does.
# A third of the weights are 1, 2 and 3; the 100,000 lightest are 83,334 ones and 16,666 twos, 116,666 in all, so a
# budget of exactly that fits only the lightest rows, with the last pick inside the run of twos. The direct answer must
# meet the count and the budget as DuckDB evaluates them; the solver path is not run at this size.
TIE_ROWS = 250_000
TIE_K = 100_000
TIE_BUDGET = 116_666


@pytest.mark.var_boolean
@pytest.mark.cons_aggregate
@pytest.mark.correctness
def test_s4_a_count_that_ends_inside_a_run_of_ties_holds_when_the_sort_runs_in_parallel(decidb_cli):
    sql = (
        f"SET threads=4; CREATE TEMP TABLE s4_ties AS SELECT i AS id, (1.0 + (i % 3))::DOUBLE AS w, "
        f"(i % 7)::DOUBLE AS r FROM range({TIE_ROWS}) t(i); "
        f"SELECT SUM(x), SUM(w*x) <= {TIE_BUDGET} FROM (FROM s4_ties "
        f"DECIDE x(BOOL) SUCH THAT SUM(x) = {TIE_K} AND SUM(w*x) <= {TIE_BUDGET} MAXIMIZE MAX(r*x)) q"
    )
    assert _run(decidb_cli, sql, "require")[0] == [(TIE_K, True)]


@pytest.mark.var_boolean
@pytest.mark.correctness
def test_s4_empty_source_returns_no_rows_whatever_the_count_says(decidb_cli):
    # The solver answers an empty source with no rows, even under a count no group of no rows meets.
    sql = (
        "SELECT id, x FROM (SELECT 1 AS id, 1.0 AS w, 1.0 AS r WHERE false) "
        "DECIDE x(BOOL) SUCH THAT SUM(x) = 2 AND SUM(w*x) <= 9 MAXIMIZE MAX(r*x)"
    )
    for mode in ("off", "require"):
        assert _run(decidb_cli, sql, mode)[0] == [], mode


# ---------------------------------------------------------------------------
# Errors: the oracle has no model, so `off` and `require` must both fail
# ---------------------------------------------------------------------------


def _problem(rows, constraints="SUM(x) = 2 AND SUM(w*x) <= 9"):
    return (
        f"SELECT id, x FROM (FROM (VALUES {rows}) t(id, g, r, w, cap) "
        f"DECIDE x(BOOL) SUCH THAT {constraints} MAXIMIZE MAX(r*x)) q"
    )


_SOURCE = (
    "(1, 'a', 2.0::DOUBLE, 2.0::DOUBLE, 9.0::DOUBLE), (2, 'a', {r}::DOUBLE, {w}::DOUBLE, {cap}::DOUBLE), "
    "(3, 'b', 4.0::DOUBLE, 4.0::DOUBLE, 9.0::DOUBLE)"
)

# name -> (query, the class of error both paths raise). The classes are `_direct_differential.ERROR_CLASSES`.
S4_ERROR_CASES = {
    "nan_weight": (_problem(_SOURCE.format(r="3.0", w="'NaN'", cap="9.0")), "invalid_value"),
    "nan_reward": (_problem(_SOURCE.format(r="'NaN'", w="3.0", cap="9.0")), "invalid_value"),
    "nan_limit": (
        _problem(_SOURCE.format(r="3.0", w="3.0", cap="'NaN'"), "SUM(x) = 2 AND SUM(w*x) <= cap"),
        "null_bound",
    ),
}


@pytest.mark.var_boolean
@pytest.mark.error
@pytest.mark.cons_aggregate
@pytest.mark.correctness
@pytest.mark.parametrize("name", sorted(S4_ERROR_CASES))
def test_s4_error_cases_fail_on_both_paths(decidb_cli, name):
    sql, expected = S4_ERROR_CASES[name]
    with pytest.raises(DeciDBCliError) as solver_error:
        _run(decidb_cli, sql, "off")
    assert error_class(str(solver_error.value)) == expected, str(solver_error.value)
    with pytest.raises(DeciDBCliError) as direct_error:
        _run(decidb_cli, sql, "require")
    assert "decide_direct_solve is 'require'" not in str(direct_error.value), "no rule applied to the query"
    assert error_class(str(direct_error.value)) == expected, str(direct_error.value)
    # A NaN value is worded by one function for both paths.
    assert str(direct_error.value) == str(solver_error.value)


# A NaN reward on a row the MAX does not read (its `when` drops it) raises on neither path.
@pytest.mark.var_boolean
@pytest.mark.error
@pytest.mark.cons_aggregate
@pytest.mark.correctness
def test_s4_a_nan_reward_on_a_row_the_max_drops_raises_on_neither_path(decidb_cli):
    rows = (
        "(1, 2.0::DOUBLE, 1.0::DOUBLE, true), (2, 'NaN'::DOUBLE, 1.0::DOUBLE, false), "
        "(3, 4.0::DOUBLE, 1.0::DOUBLE, true)"
    )
    sql = (
        f"SELECT id, x FROM (FROM (VALUES {rows}) t(id, r, w, flag) "
        "DECIDE x(BOOL) SUCH THAT SUM(x) = 1 AND SUM(w*x) <= 9 MAXIMIZE MAX(when flag: r*x)) q ORDER BY id"
    )
    for mode in ("off", "require"):
        assert _run(decidb_cli, sql, mode)[0] == [(1, 0), (2, 0), (3, 1)], mode


# ---------------------------------------------------------------------------
# Boundary: a total within rounding of the budget, direct solve against the solver path alone
# ---------------------------------------------------------------------------

# Two of three rows under 0.3: the anchor A (reward 10, weight 0.2) beside the lightest row (0.1) adds up to
# 0.30000000000000004 in a DOUBLE, over 0.3. Direct solve compares in DOUBLE exactly, as S3 does, so A does not fit and
# the two rows of 0.1 are selected. The solver accepts a violation of about 1e-6 and the two backends differ in what
# they do with it, so its answer is not asserted; it only has to answer.
ROUNDING_PROBLEM = (
    "SELECT id, w, x FROM (FROM (VALUES (1, 10.0::DOUBLE, CAST('0.2' AS DOUBLE)), "
    "(2, 1.0::DOUBLE, CAST('0.1' AS DOUBLE)), (3, 1.0::DOUBLE, CAST('0.1' AS DOUBLE))) t(id, r, w) "
    "DECIDE x(BOOL) SUCH THAT SUM(x) = 2 AND SUM(w*x) <= 0.3 MAXIMIZE MAX(r*x)) q ORDER BY id"
)


@pytest.mark.var_boolean
@pytest.mark.cons_aggregate
@pytest.mark.correctness
def test_s4_direct_compares_a_total_with_the_budget_exactly_in_a_double(decidb_cli):
    over = "SELECT CAST('0.2' AS DOUBLE) + CAST('0.1' AS DOUBLE) <= 0.3"
    assert _run(decidb_cli, over, "off")[0] == [(False,)], "the premise: DuckDB finds A and a row of 0.1 over 0.3"
    rows, _ = _run(decidb_cli, ROUNDING_PROBLEM, "require")
    assert [row[2] for row in rows] == [0, 1, 1], rows
    assert _outcome(decidb_cli, ROUNDING_PROBLEM, "off")[0] == "ok"
