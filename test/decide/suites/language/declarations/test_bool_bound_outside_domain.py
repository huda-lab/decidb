"""A bound outside the values a decision can take is a constraint like any other: the solver answers it.

A BOOL decision only ever takes 0 or 1, and an INT or REAL with no lower bound written starts at 0. A bound that lies
outside that range does not widen the variable: one that always holds (`x >= -3`, `x > -3`, `x <= 5` on a BOOL)
changes nothing, and one no value meets (`x >= 2`, `x <= -1`, `x < 0`, `x > 1.5`, `x = -1`) makes the query
infeasible, which DIAGNOSE repairs. Each BOOL case runs alone and next to an aggregate that would exploit a widened box
(`SUM(x) <= -2` is satisfiable by a signed x, `SUM(x) >= 4` over three rows is satisfiable by x above 1). The
independent oracle reads each bound as plain arithmetic on a binary variable.

Covers:
  - test_bool_bound_outside_domain_matches_oracle: every bound alone, and beside the aggregate that exploits it (_RUNS)
  - test_bool_bound_outside_domain_with_when_matches_oracle: the `when` form of the same bounds
  - test_a_bound_no_value_meets_is_repaired_to_the_nearest_value: DIAGNOSE's edit, for a decision, an ABS and a MAX
  - test_a_bound_no_value_meets_holds_over_no_rows: an empty source has no decision to bound
  - test_the_direct_rules_and_the_solver_agree_on_a_bound_no_value_meets: each rule that reads a bound

Cites: guide §2, D64.
"""

import csv
import io

import pytest
from testkit.harness.output import DeciDBCliError

from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.errors import INFEASIBLE
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle

_ROWS = [(0, 1), (1, 2), (2, 3)]
_SOURCE = "(VALUES (0, 1), (1, 2), (2, 3)) t(id, v)"

# (written bound, oracle sense, oracle rhs). A strict bound on a whole-numbered decision means the first whole value
# past it, so the oracle row for `x > -3` is `x >= -2`.
_BOUNDS = [
    ("x >= -3", ">=", -3.0),
    ("x > -3", ">=", -2.0),
    ("x <= 5", "<=", 5.0),
    ("x >= 2", ">=", 2.0),
    ("x <= -1", "<=", -1.0),
    ("x < 0", "<=", -1.0),
    ("x > 1.5", ">=", 2.0),
    ("x = -1", "=", -1.0),
]

# (written aggregate or None, oracle sense, oracle rhs)
_AGGREGATES = [
    (None, None, None),
    ("SUM(x) <= -2", "<=", -2.0),
    ("SUM(x) >= 4", ">=", 4.0),
    ("SUM(x) >= 1", ">=", 1.0),
]

#: The bounds no BOOL meets: infeasible alone, so only `x >= 2` runs beside an aggregate too.
_CANNOT_HOLD = {"x >= 2", "x <= -1", "x < 0", "x > 1.5", "x = -1"}


# The (bound, aggregate) runs. A bound that always holds is exploited at one end only: a floor below 0 by
# `SUM(x) <= -2` (satisfiable by a signed x), a ceiling above 1 by `SUM(x) >= 4` (satisfiable by an x above 1); the
# aggregate of the other direction cannot tell a widened box from the Boolean one. `SUM(x) >= 1` is satisfiable either
# way.
_FLOOR_BELOW_ZERO = {"x >= -3", "x > -3"}
_RUNS = [
    (bound, aggregate)
    for bound in _BOUNDS
    for aggregate in _AGGREGATES
    if (
        aggregate[0] is None
        or (bound[0] == "x >= 2" and aggregate[0] == "SUM(x) >= 1")
        or (
            bound[0] not in _CANNOT_HOLD
            and aggregate[0] != ("SUM(x) >= 4" if bound[0] in _FLOOR_BELOW_ZERO else "SUM(x) <= -2")
        )
    )
]


def _solve_oracle(oracle_solver, model_name, bound, aggregate, *, rows=_ROWS):
    oracle_solver.create_model(model_name)
    names = [f"x_{i}" for i in range(len(rows))]
    for name in names:
        oracle_solver.add_variable(name, VarType.BINARY, lb=0.0, ub=1.0)
    _, sense, rhs = bound
    for i, name in enumerate(names):
        oracle_solver.add_constraint({name: 1.0}, sense, rhs, name=f"bound_{i}")
    _, agg_sense, agg_rhs = aggregate
    if agg_sense is not None:
        oracle_solver.add_constraint({name: 1.0 for name in names}, agg_sense, agg_rhs, name="aggregate")
    oracle_solver.set_objective({names[i]: float(rows[i][1]) for i in range(len(rows))}, ObjSense.MINIMIZE)
    return oracle_solver.solve()


def _judge(cli, sql, result):
    if result.status == SolverStatus.INFEASIBLE:
        cli.assert_error(sql, verdict=INFEASIBLE)
        return
    assert result.status == SolverStatus.OPTIMAL
    rows, cols = cli.execute(sql)
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}))


@pytest.mark.parametrize("bound, aggregate", _RUNS, ids=[f"{b[0]}-{a[0] or 'alone'}" for b, a in _RUNS])
def test_bool_bound_outside_domain_matches_oracle(decidb_cli, oracle_solver, bound, aggregate):
    constraints = bound[0] if aggregate[0] is None else f"{bound[0]} AND {aggregate[0]}"
    sql = f"""
        SELECT id, x FROM (
            SELECT * FROM {_SOURCE}
            DECIDE x(BOOL)
            SUCH THAT {constraints}
            MINIMIZE SUM(v * x)
        ) q ORDER BY id
    """
    _judge(decidb_cli, sql, _solve_oracle(oracle_solver, "bool_bound_outside_domain", bound, aggregate))


@pytest.mark.parametrize("bound", _BOUNDS, ids=[b[0] for b in _BOUNDS])
def test_bool_bound_outside_domain_with_when_matches_oracle(decidb_cli, oracle_solver, bound):
    # The same bound under a `when` that holds on every row is plain arithmetic.
    sql = f"""
        SELECT id, x FROM (
            SELECT * FROM {_SOURCE}
            DECIDE x(BOOL)
            SUCH THAT SUM(x) >= 1 AND when id >= 0: {bound[0]}
            MINIMIZE SUM(v * x)
        ) q ORDER BY id
    """
    _judge(
        decidb_cli,
        sql,
        _solve_oracle(oracle_solver, "bool_bound_outside_domain_when", bound, ("SUM(x) >= 1", ">=", 1.0)),
    )


@pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi", "decidb_cli_highs"], indirect=["mode_cli"])
@pytest.mark.parametrize(
    "decide, clause, repair",
    [
        ("x(BOOL)", "x >= 2", "x >= 1"),
        ("x(BOOL)", "x = 2", "x = 1"),
        ("x(INT)", "x <= -1", "x <= 0"),
        # A strict bound is quoted as written, not as the whole number it steps to.
        ("x(INT)", "x < 0", "x < 1"),
        ("x(INT)", "abs(x) <= -1", "abs(x) <= 0"),
        ("x(INT)", "max(x) by (v) <= -1", "max(x) by (v) <= 0"),
    ],
)
def test_a_bound_no_value_meets_is_repaired_to_the_nearest_value(mode_cli, decide, clause, repair):
    sql = f"SELECT id, x FROM {_SOURCE} DECIDE {decide} SUCH THAT x <= 9 AND {clause} MINIMIZE SUM(v * x)"
    mode_cli.assert_error(sql, verdict=INFEASIBLE)
    result = mode_cli.execute_script(f".mode csv\nDIAGNOSE {sql};\n")
    findings = [row for row in csv.DictReader(io.StringIO(result.stdout)) if row["clause"] != "NULL"]
    assert [(row["clause"], row["repair"]) for row in findings] == [(clause, repair)], result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["off", "auto"])
def test_a_bound_no_value_meets_holds_over_no_rows(decidb_cli, mode):
    sql = f"SELECT * FROM {_SOURCE} WHERE false DECIDE x(BOOL) SUCH THAT x >= 2 MINIMIZE SUM(v * x)"
    rows, _ = decidb_cli.execute(f"SET decide_direct_solve='{mode}'; {sql}")
    assert rows == []


@pytest.mark.parametrize(
    "decide, clauses, objective",
    [
        pytest.param("x(BOOL)", "x >= 2 AND SUM(x) <= 2", "MAXIMIZE SUM(v * x)", id="S1"),
        pytest.param("x(BOOL)", "x >= 2 AND SUM(v * x) <= 9", "MAXIMIZE SUM(x)", id="S3"),
        pytest.param("x(INT)", "x <= -1", "MAXIMIZE SUM(v * x)", id="A1"),
        pytest.param("x(REAL)", "x <= -1 AND SUM(v * x) <= 5", "MAXIMIZE SUM(id * x)", id="R1"),
        pytest.param("per (): x(REAL)", "x <= -1", "MINIMIZE SUM(POWER(x - v, 2))", id="A2"),
    ],
)
def test_the_direct_rules_and_the_solver_agree_on_a_bound_no_value_meets(
    decidb_cli, monkeypatch, decide, clauses, objective
):
    # `require` proves a rule applied. A forced solver backend rejects `require`, so the run that forces one leaves it
    # unset here.
    monkeypatch.delenv("DECIDB_FORCE_SOLVER", raising=False)
    sql = f"SELECT id, x FROM {_SOURCE} DECIDE {decide} SUCH THAT {clauses} {objective}"
    for mode in ("off", "require"):
        decidb_cli.assert_error(f"SET decide_direct_solve='{mode}'; {sql}", verdict=INFEASIBLE)


@pytest.mark.parametrize("bound", ["x >= (SELECT 2)"])
def test_bool_bound_outside_domain_unfolded_spelling_is_read_per_row(decidb_cli, monkeypatch, bound):
    # A bound is folded into the variable's box by value (D41), so arithmetic no longer keeps it out; a scalar subquery
    # does, being no constant at plan time. S1's direct solve then reads it per row, finds no value of x allowed, and
    # raises the infeasible error the solver raises. `require`
    # proves direct solve applied, because a declined query would raise the "did not apply" error instead. A forced
    # solver backend rejects `require`, so the run that forces one leaves it unset here.
    monkeypatch.delenv("DECIDB_FORCE_SOLVER", raising=False)
    sql = f"""
        SELECT id, x FROM (
            SELECT * FROM {_SOURCE}
            DECIDE x(BOOL) SUCH THAT {bound} AND SUM(x) <= 2 MINIMIZE SUM(v * x)
        ) q
    """
    messages = {}
    for mode in ("off", "require"):
        with pytest.raises(DeciDBCliError, match=INFEASIBLE) as error:
            decidb_cli.execute(f"SET decide_direct_solve='{mode}'; {sql}")
        messages[mode] = str(error.value)
    assert messages["off"] == messages["require"]
