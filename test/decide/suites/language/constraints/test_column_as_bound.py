"""C1: a bare data column as the bound of a reduced constraint, over `by` groups.

`IsAllowedDecisionFreeBoundExpression` used to switch on `ExpressionClass` with no
`COLUMN_REF` case, so a bare column fell to `default: return false` and every reduced
constraint whose bound was a plain column was rejected — including both of the paper's
own running-example constraints (Figure 1, lines 8-9). Adding the missing case did not
require any change downstream: the tightest bound per group was already taken (paper
§3.2.1; today by the bound-side window rewrite, RewriteRhsAggregates). This was
unblocking, not building.

See `suites/pipeline/s04_canonicalizer/test_placement.py::test_row_varying_bound_collapses_to_tightest_on_either_side`
for the ungrouped case.

Cites: guide §5, guide §5.2, D52, D70, S3.
"""

import pytest

from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle


def test_column_bound_reduces_to_tightest_per_group(decidb_cli, oracle_solver):
    """`sum(x) by (grp) <= cap`: each group takes the tightest of its own rows' caps.

    The clause has no per key, so every row bounds its group's sum by its own cap.
    Group 'a' has two rows (caps 10 and 15) so its bound is MIN(10, 15) = 10; group
    'b' has one row (cap 7) so its bound is just 7. Verified against an independently
    built model carrying the same per-row conjunction, not a hand-computed MIN.
    """
    rows, cols = decidb_cli.execute(
        """
        SELECT id, grp, x FROM (
            VALUES (1, 'a', 10), (2, 'a', 15), (3, 'b', 7)
        ) t(id, grp, cap)
        DECIDE x(INT)
        SUCH THAT sum(x) by (grp) <= cap
        MAXIMIZE SUM(x)
    """
    )
    gi, xi = cols.index("grp"), cols.index("x")
    by_group: dict[str, int] = {}
    for r in rows:
        by_group[r[gi]] = by_group.get(r[gi], 0) + int(r[xi])

    oracle_solver.create_model("column_bound_per_group")
    for i in (1, 2, 3):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0)
    # Group 'a' (rows 1, 2): the conjunction of both rows' own caps.
    oracle_solver.add_constraint({"x_1": 1.0, "x_2": 1.0}, "<=", 10.0, name="a_row1")
    oracle_solver.add_constraint({"x_1": 1.0, "x_2": 1.0}, "<=", 15.0, name="a_row2")
    # Group 'b' (row 3 alone).
    oracle_solver.add_constraint({"x_3": 1.0}, "<=", 7.0, name="b_row3")
    oracle_solver.set_objective({"x_1": 1.0, "x_2": 1.0, "x_3": 1.0}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL

    assert by_group == {"a": 10, "b": 7}
    assert sum(by_group.values()) == pytest.approx(result.objective_value)
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}))


def test_column_bound_varying_within_a_per_class_is_one_instance_per_cap(decidb_cli):
    """The `per grp:` spelling of the clause above is one instance per variant of the class
    (D70): 'a' is bounded by 10 and by 15, so its tightest cap, 10, holds, as above."""
    rows, cols = decidb_cli.execute(
        """
        SELECT id, grp, x FROM (
            VALUES (1, 'a', 10), (2, 'a', 15), (3, 'b', 7)
        ) t(id, grp, cap)
        DECIDE x(INT)
        SUCH THAT per grp: sum(x) by (grp) <= cap
        MAXIMIZE SUM(x)
    """
    )
    gi, xi = cols.index("grp"), cols.index("x")
    by_group: dict[str, int] = {}
    for r in rows:
        by_group[r[gi]] = by_group.get(r[gi], 0) + int(r[xi])
    assert by_group == {"a": 10, "b": 7}


def test_figure1_paper_query_matches_published_output(decidb_cli, oracle_solver):
    """The paper's own running example (Figure 1), verbatim data and both constraints.

    Both `SUCH THAT` lines bound a group's sum by a bare column — line 8
    (`per depotID: sum(ship) by (depotID) <= stock`) and line 9
    (`when priority = 'critical' per regionID: sum(ship) by (regionID) >= demand`) — and
    both were a `Binder Error` before C1. This is the query that motivated the whole batch: one
    missing `case` blocked the paper's central worked example.

    D1 (stock 800) serves routes T1 (cap 500, region R1, demand 450, critical) and T2
    (cap 350, region R2, demand n/a — not critical, so line 9 doesn't apply to it). D2
    (stock 500, opening cost 8000) serves only T3 (cap 300, region R2). Opening D2 to
    ship along T3 costs 8000 up front for at most a 900 (300 * 3) shipping saving, so
    the minimizer leaves it closed — matching the paper's published output exactly.
    """
    # The paper's Figure 1.
    query = """
        WITH Depots(depotID, stock, opening_cost) AS (
            VALUES ('D1', 800, 12000), ('D2', 500, 8000)
        ),
        Routes(routeID, depotID, regionID, capacity, unit_cost) AS (
            VALUES ('T1', 'D1', 'R1', 500, 6),
                   ('T2', 'D1', 'R2', 350, 6),
                   ('T3', 'D2', 'R2', 300, 3)
        ),
        Regions(regionID, demand, priority) AS (
            VALUES ('R1', 450, 'critical'), ('R2', 600, 'standard')
        )
        SELECT routeID, depotID, regionID, open, ship
        DECIDE per D: open(BOOL), per T: ship(INT)
        FROM Depots D JOIN Routes T USING (depotID) JOIN Regions R USING (regionID)
        SUCH THAT
            ship BETWEEN 0 AND capacity * open AND
            per depotID: sum(ship) by (depotID) <= stock AND
            when priority = 'critical' per regionID: sum(ship) by (regionID) >= demand
        MINIMIZE SUM(unit_cost * ship) + SUM(per D: opening_cost * open)
    """
    rows, cols = decidb_cli.execute(query)
    ri, oi, si = cols.index("routeID"), cols.index("open"), cols.index("ship")
    by_route = {r[ri]: (bool(r[oi]), int(r[si])) for r in rows}

    assert by_route == {
        "T1": (True, 450),
        "T2": (True, 0),
        "T3": (False, 0),
    }

    # Independent cross-check: the same MP, built directly.
    oracle_solver.create_model("figure1_paper_query")
    oracle_solver.add_variable("open_D1", VarType.BINARY)
    oracle_solver.add_variable("open_D2", VarType.BINARY)
    oracle_solver.add_variable("ship_T1", VarType.INTEGER, lb=0.0)
    oracle_solver.add_variable("ship_T2", VarType.INTEGER, lb=0.0)
    oracle_solver.add_variable("ship_T3", VarType.INTEGER, lb=0.0)

    # ship <= capacity * open, per route.
    oracle_solver.add_constraint({"ship_T1": 1.0, "open_D1": -500.0}, "<=", 0.0, name="cap_t1")
    oracle_solver.add_constraint({"ship_T2": 1.0, "open_D1": -350.0}, "<=", 0.0, name="cap_t2")
    oracle_solver.add_constraint({"ship_T3": 1.0, "open_D2": -300.0}, "<=", 0.0, name="cap_t3")

    # SUM(ship) <= stock, per depot.
    oracle_solver.add_constraint({"ship_T1": 1.0, "ship_T2": 1.0}, "<=", 800.0, name="stock_d1")
    oracle_solver.add_constraint({"ship_T3": 1.0}, "<=", 500.0, name="stock_d2")

    # SUM(ship) >= demand, per region, only where priority = 'critical' (R1 only).
    oracle_solver.add_constraint({"ship_T1": 1.0}, ">=", 450.0, name="demand_r1")

    oracle_solver.set_objective(
        {
            "ship_T1": 6.0,
            "ship_T2": 6.0,
            "ship_T3": 3.0,
            "open_D1": 12000.0,
            "open_D2": 8000.0,
        },
        ObjSense.MINIMIZE,
    )
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    assert result.variable_values["ship_T1"] == pytest.approx(450.0)
    assert result.variable_values["ship_T2"] == pytest.approx(0.0)
    assert result.variable_values["ship_T3"] == pytest.approx(0.0)
    assert result.variable_values["open_D1"] == pytest.approx(1.0)
    assert result.variable_values["open_D2"] == pytest.approx(0.0)
    judge_against_oracle(rows, cols, result, by_template({"open": "open_{depotID}", "ship": "ship_{routeID}"}))
