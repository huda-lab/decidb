"""A query-wide (`scalar`) decision as a term of an aggregate constraint.

Canonical form K3 says every term on the left of an aggregate constraint is either
a reducer **or row-invariant** — and names a scalar-scoped variable as the
row-invariant case. The code did not agree: `SUM(x) - s <= K` was rejected with
"aggregate constraint LHS contains a non-aggregate term: s", even though the
objective path had accepted the same term for as long as it existed.

Two things had to change, and they fail differently:

  - the clause's term extraction (``ExtractAtomTerms``) threw. That is a visible rejection.
  - the model builder's aggregate accumulator fans every term out over the group's
    rows, which for a one-column variable multiplies its coefficient by the row
    count. That is a **silent wrong answer**, so these tests pin the coefficient by
    choosing data where `n*s` and `s` give different optima.

The paper's `max_shortfall` shape (§3.1) is the motivating example: a query-wide
slack variable that absorbs whatever an aggregate constraint cannot meet.

Cites: guide §2.2, guide §5.
"""

from testkit.judge.answer import compare_solutions
from testkit.oracle.model import VarType, ObjSense, SolverStatus
from testkit.oracle.tolerance import SOLVER
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle


def _judge_with_scalar(oracle_solver, name, rows, cols, data, x_bounds, s_bounds, groups, cap, sense):
    """DeciDB's answer against ``x_lo <= x <= x_hi``, ``s_lo <= s <= s_hi`` and ``sum(x over a group) + cap[1] * s <=
    cap[0]`` for each group of row indices, optimizing SUM(x) (``sense`` MAXIMIZE) or s (MINIMIZE). The query-wide
    ``s`` is one copy per row, every copy equal to the first; each constraint and the objective read the first."""
    oracle_solver.create_model(name)
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=x_bounds[0], ub=x_bounds[1])
        oracle_solver.add_variable(f"s_{i}", VarType.INTEGER, lb=s_bounds[0], ub=s_bounds[1])
        if i:
            oracle_solver.add_constraint({f"s_{i}": 1.0, "s_0": -1.0}, "=", 0.0, name=f"one_s_{i}")
    for k, group in enumerate(groups):
        row = {f"x_{i}": 1.0 for i in group}
        row["s_0"] = cap[1]
        oracle_solver.add_constraint(row, "<=", cap[0], name=f"agg_{k}")
    if sense == ObjSense.MAXIMIZE:
        oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(data))}, sense)
        objective = lambda answer, columns: sum(float(r[columns.index("x")]) for r in answer)  # noqa: E731
    else:
        oracle_solver.set_objective({"s_0": 1.0}, sense)
        objective = lambda answer, columns: float(answer[0][columns.index("s")])  # noqa: E731
    compare_solutions(rows, cols, oracle_solver.solve(), data, ["x", "s"], decidb_objective_fn=objective)


def test_scalar_slack_absorbs_aggregate_shortfall(decidb_cli, duckdb_conn, oracle_solver):
    """``SUM(x) - s <= 4`` with ``MINIMIZE s`` — the paper's max_shortfall shape.

    Four rows, each x forced to 3 by a lower bound, so SUM(x) = 12 and s must be at
    least 8. If the accumulator fanned `s` out over the 4 rows the row would read
    ``SUM(x) - 4s <= 4``, giving s = 2 — a different, smaller answer that still
    looks perfectly reasonable.
    """
    rows, cols = decidb_cli.execute(
        """
        SELECT id, x, s FROM (VALUES (1), (2), (3), (4)) t(id)
        DECIDE x(INT), per (): s(INT)
        SUCH THAT x >= 3 AND x <= 3 AND SUM(x) - s <= 4
        MINIMIZE s
    """
    )
    data = duckdb_conn.execute("SELECT id FROM (VALUES (1), (2), (3), (4)) t(id)").fetchall()
    every = [list(range(len(data)))]
    _judge_with_scalar(
        oracle_solver,
        "scalar_slack_shortfall",
        rows,
        cols,
        data,
        (3, 3),
        (0, None),
        every,
        (4.0, -1.0),
        ObjSense.MINIMIZE,
    )


def test_scalar_var_added_to_aggregate(decidb_cli, duckdb_conn, oracle_solver):
    """``SUM(x) + s <= 10`` with ``s`` forced to 4 — leaves SUM(x) <= 6.

    Fanning `s` out over 3 rows would leave ``SUM(x) <= 10 - 12``, i.e. infeasible
    or zero, so the two readings are far apart.
    """
    rows, cols = decidb_cli.execute(
        """
        SELECT id, x, s FROM (VALUES (1), (2), (3)) t(id)
        DECIDE x(INT), per (): s(INT)
        SUCH THAT x <= 9 AND s >= 4 AND s <= 4 AND SUM(x) + s <= 10
        MAXIMIZE SUM(x)
    """
    )
    data = duckdb_conn.execute("SELECT id FROM (VALUES (1), (2), (3)) t(id)").fetchall()
    every = [list(range(len(data)))]
    _judge_with_scalar(
        oracle_solver,
        "scalar_added_to_aggregate",
        rows,
        cols,
        data,
        (0, 9),
        (4, 4),
        every,
        (10.0, 1.0),
        ObjSense.MAXIMIZE,
    )


def test_scalar_slack_oracle_verified(decidb_cli, oracle_solver):
    """The same shape with a real trade-off, checked against an independent model.

    ``SUM(x * v) - s <= 20`` and ``MINIMIZE 10*s - SUM(x)``: the solver must weigh
    buying more x against the slack it forces. One solver column for `s`, shared
    across every row.
    """

    data = [(1, 3.0), (2, 5.0), (3, 7.0)]
    rows, cols = decidb_cli.execute(
        """
        SELECT id, v, x, s FROM (VALUES (1, 3.0), (2, 5.0), (3, 7.0)) t(id, v)
        DECIDE x(INT), per (): s(INT)
        SUCH THAT x <= 4 AND s <= 100 AND SUM(x * v) - s <= 20
        MINIMIZE 10 * s - SUM(x)
    """
    )

    oracle_solver.create_model("scalar_slack")
    names = [f"x_{row_id}" for row_id, _ in data]
    for n in names:
        oracle_solver.add_variable(n, VarType.INTEGER, lb=0.0, ub=4.0)
    oracle_solver.add_variable("s", VarType.INTEGER, lb=0.0, ub=100.0)
    row = {names[i]: data[i][1] for i in range(len(data))}
    row["s"] = -1.0
    oracle_solver.add_constraint(row, "<=", 20.0, name="agg_with_slack")
    obj = {n: -1.0 for n in names}
    obj["s"] = 10.0
    oracle_solver.set_objective(obj, ObjSense.MINIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL

    ci = {c: i for i, c in enumerate(cols)}
    sval = int(rows[0][ci["s"]])
    decidb_obj = 10.0 * sval - sum(int(r[ci["x"]]) for r in rows)
    assert (
        abs(decidb_obj - result.objective_value) <= SOLVER
    ), f"Objective mismatch: DeciDB={decidb_obj}, Oracle={result.objective_value}"
    # `s` is one decision for the whole query, so every output row repeats it.
    assert len({int(r[ci["s"]]) for r in rows}) == 1
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}", "s": "s"}), tolerance=SOLVER)


def test_scalar_var_in_per_aggregate(decidb_cli, duckdb_conn, oracle_solver):
    """``per g: sum(x) by (g) + s <= 8`` — the `per` accumulator fans out separately from the
    ungrouped one, so it needs the same rule and would otherwise be wrong only for
    grouped constraints.

    Two groups of two rows each, ``s`` pinned to 2: each group gets SUM(x) <= 6.
    Fanning `s` over a group's 2 rows would give SUM(x) <= 4 per group.
    """
    rows, cols = decidb_cli.execute(
        """
        SELECT id, g, x, s FROM (
            VALUES (1, 'A'), (2, 'A'), (3, 'B'), (4, 'B')
        ) t(id, g)
        DECIDE x(INT), per (): s(INT)
        SUCH THAT x <= 9 AND s >= 2 AND s <= 2 AND per g: sum(x) by (g) + s <= 8
        MAXIMIZE SUM(x)
    """
    )
    data = duckdb_conn.execute("SELECT id, g FROM (VALUES (1, 'A'), (2, 'A'), (3, 'B'), (4, 'B')) t(id, g)").fetchall()
    groups = [[i for i, row in enumerate(data) if row[1] == g] for g in sorted({row[1] for row in data})]
    _judge_with_scalar(
        oracle_solver,
        "scalar_in_per_aggregate",
        rows,
        cols,
        data,
        (0, 9),
        (2, 2),
        groups,
        (8.0, 1.0),
        ObjSense.MAXIMIZE,
    )
