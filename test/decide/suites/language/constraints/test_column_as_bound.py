"""C1: a bare data column as the bound of a reduced constraint, over `by` groups.

`IsAllowedDecisionFreeBoundExpression` used to switch on `ExpressionClass` with no
`COLUMN_REF` case, so a bare column fell to `default: return false` and every reduced
constraint whose bound was a plain column was rejected — including both of the paper's
own running-example constraints (Figure 1, lines 8-9). Adding the missing case did not
require any change downstream: the tightest bound per group was already taken (paper
§3.2; today by the bound-side window rewrite, RewriteRhsAggregates). This was
unblocking, not building.

See `suites/pipeline/s04_canonicalizer/test_placement.py::test_row_varying_bound_collapses_to_tightest_on_either_side`
for the ungrouped case.

Cites: guide §5, guide §5.2, D52, D70, S3.
"""

import pytest

from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle


@pytest.mark.parametrize(
    "scope",
    [
        pytest.param("", id="no_per_key"),
        pytest.param("per grp: ", id="one_instance_per_cap"),
    ],
)
def test_column_bound_reduces_to_tightest_per_group(decidb_cli, oracle_solver, scope):
    """`sum(x) by (grp) <= cap`: each group takes the tightest of its own rows' caps.

    The clause has no per key, so every row bounds its group's sum by its own cap.
    Group 'a' has two rows (caps 10 and 15) so its bound is MIN(10, 15) = 10; group
    'b' has one row (cap 7) so its bound is just 7. Verified against an independently
    built model carrying the same per-row conjunction, not a hand-computed MIN.

    The `per grp:` spelling is one instance per variant of the class (D70): 'a' is
    bounded by 10 and by 15, so the same model holds.
    """
    rows, cols = decidb_cli.execute(f"""
        SELECT id, grp, x FROM (
            VALUES (1, 'a', 10), (2, 'a', 15), (3, 'b', 7)
        ) t(id, grp, cap)
        DECIDE x(INT)
        SUCH THAT {scope}sum(x) by (grp) <= cap
        MAXIMIZE SUM(x)
    """)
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
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}))
