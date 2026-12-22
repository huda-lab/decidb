"""Differential tests for the norm(expr, p) regularization function.

norm() is desugared at bind time into existing supported forms:
  norm(e, 1)     -> SUM(ABS(e))         L1
  norm(e, 2)     -> SUM(POWER(e, 2))    squared L2 / ridge
  norm(e, 'inf') -> MAX(ABS(e))         L-infinity
  norm(e, 0, M)  -> indicator + Big-M; term becomes SUM(z)   L0 / count

Each correctness test judges DeciDB's answer, for the norm and for its hand-written equivalent, against a gurobipy
model that states the norm from its definition, plus the error paths.

Cites: guide §5, guide §5.2, D35.
"""

import pytest

from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.answer import judge_rows
from suites.language.scope_cases import answer, dump_counts
from testkit.oracle.tolerance import L0, ORACLE_GAP, QUADRATIC
from testkit.judge.alignment import by_data, by_template
from testkit.judge.answer import judge_against_oracle
from testkit.judge.errors import INFEASIBLE

# Sole-norm objective so the achieved norm value *is* the objective (unique at
# the optimum even when the assignment is not). l_orderkey <= 3 keeps it small.
_BASE = """
    SELECT l_orderkey, l_linenumber, l_quantity, new_qty
    FROM lineitem WHERE l_orderkey <= 3
    DECIDE new_qty(REAL)
    SUCH THAT SUM(new_qty) = 100
    MINIMIZE {obj}
"""


class _Deviations:
    """The oracle's model of a query over the rows of `_BASE`, `_MIXED` and `_CAPPED` (Builder): a REAL `new_qty_i` per row, at least ``lb``,
    and `SUM(new_qty) = total` when ``total`` is given. Its methods add what a norm of `d_i = new_qty_i - l_quantity_i`
    is defined by and return its terms: `|d_i|` a helper at least `d_i` and `-d_i`; the count's indicator `z_i`, with
    `z_i = 0` forcing `d_i = 0` and an explicit M bounding `|d_i|`; the largest `|d_i|` a helper at least each."""

    def __init__(self, oracle_solver, duckdb_conn, name, total=None, lb=0.0):
        self.solver = oracle_solver
        # Each row led by the columns the answer prints before `new_qty`.
        self.data = duckdb_conn.execute(
            "SELECT CAST(l_orderkey AS BIGINT), CAST(l_linenumber AS BIGINT), CAST(l_quantity AS DOUBLE) "
            "FROM lineitem WHERE l_orderkey <= 3"
        ).fetchall()
        self.qty = [f"new_qty_{i}" for i in range(len(self.data))]
        self.made = set()
        oracle_solver.create_model(name)
        for v in self.qty:
            oracle_solver.add_variable(v, VarType.CONTINUOUS, lb=lb)
        if total is not None:
            oracle_solver.add_constraint(self.total(), "=", total, name="total")

    def rows(self, keep=None):
        return [i for i, row in enumerate(self.data) if keep is None or keep(row)]

    def l1(self, rows=None):
        terms = {}
        for i in self.rows() if rows is None else rows:
            helper, quantity = f"abs_{i}", self.data[i][2]
            if helper not in self.made:
                self.made.add(helper)
                self.solver.add_variable(helper, VarType.CONTINUOUS, lb=0.0)
                self.solver.add_constraint({helper: 1.0, self.qty[i]: -1.0}, ">=", -quantity, name=f"{helper}_up")
                self.solver.add_constraint({helper: 1.0, self.qty[i]: 1.0}, ">=", quantity, name=f"{helper}_dn")
            terms[helper] = 1.0
        return terms

    def linf(self):
        self.solver.add_variable("largest", VarType.CONTINUOUS, lb=0.0)
        for helper in self.l1():
            self.solver.add_constraint({"largest": 1.0, helper: -1.0}, ">=", 0.0, name=f"largest_{helper}")
        return {"largest": 1.0}

    def l0(self, big_m=None):
        terms = {}
        for i, (_, _, quantity) in enumerate(self.data):
            z = f"z_{i}"
            self.solver.add_variable(z, VarType.BINARY)
            self.solver.add_indicator_constraint(z, 0, {self.qty[i]: 1.0}, "=", quantity, name=f"{z}_zero")
            if big_m is not None:
                self.solver.add_constraint({self.qty[i]: 1.0}, "<=", quantity + big_m, name=f"{z}_up")
                self.solver.add_constraint({self.qty[i]: 1.0}, ">=", quantity - big_m, name=f"{z}_dn")
            terms[z] = 1.0
        return terms

    def l2(self):
        """`SUM(d_i^2)` as (linear, quadratic, constant)."""
        linear = {v: -2.0 * row[2] for v, row in zip(self.qty, self.data)}
        quadratic = {(v, v): 1.0 for v in self.qty}
        return linear, quadratic, sum(row[2] ** 2 for row in self.data)

    def total(self):
        return {v: 1.0 for v in self.qty}

    def value(self):
        """`SUM(new_qty * l_quantity)`."""
        return {v: row[2] for v, row in zip(self.qty, self.data)}

    def solve(self, linear, sense=ObjSense.MINIMIZE, quadratic=None, constant=0.0):
        if quadratic is None:
            self.solver.set_objective(linear, sense)
        else:
            self.solver.set_quadratic_objective(linear, quadratic, sense, constant)
        result = self.solver.solve()
        assert result.status == SolverStatus.OPTIMAL, result.status
        return result

    def judge(self, cli, sql, result, tolerance=ORACLE_GAP):
        """DeciDB's answer to ``sql`` judged against ``result``, the oracle's solve of this model."""
        rows, columns = cli.execute(sql)
        judge_against_oracle(rows, columns, result, by_data(self.data, ["new_qty"]), tolerance=tolerance)


def _weighted(*parts):
    """The sum of ``(weight, terms)`` parts."""
    out = {}
    for weight, terms in parts:
        for name, coefficient in terms.items():
            out[name] = out.get(name, 0.0) + weight * coefficient
    return out


def test_norm_l1_matches_sum_abs(decidb_cli, duckdb_conn, oracle_solver):
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l1", total=100)
    expected = model.solve(model.l1())
    for obj in ("norm(new_qty - l_quantity, 1)", "SUM(ABS(new_qty - l_quantity))"):
        model.judge(decidb_cli, _BASE.format(obj=obj), expected)


def test_norm_l2_matches_sum_power(decidb_cli, duckdb_conn, oracle_solver):
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l2", total=100)
    linear, quadratic, constant = model.l2()
    expected = model.solve(linear, quadratic=quadratic, constant=constant)
    for obj in ("norm(new_qty - l_quantity, 2)", "SUM(POWER(new_qty - l_quantity, 2))"):
        model.judge(decidb_cli, _BASE.format(obj=obj), expected, tolerance=QUADRATIC)


def test_norm_linf_matches_max_abs(decidb_cli, duckdb_conn, oracle_solver):
    model = _Deviations(oracle_solver, duckdb_conn, "norm_linf", total=100)
    expected = model.solve(model.linf())
    for obj in ("norm(new_qty - l_quantity, 'inf')", "MAX(ABS(new_qty - l_quantity))"):
        model.judge(decidb_cli, _BASE.format(obj=obj), expected)


def test_norm_l0_matches_handrolled(decidb_cli, duckdb_conn, oracle_solver):
    """norm(e, 0, M) (auto indicator) and the hand-rolled z + ABS(e)<=M*z + SUM(z) reach the oracle's count."""
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l0", total=100)
    expected = model.solve(model.l0(big_m=100))
    model.judge(decidb_cli, _BASE.format(obj="norm(new_qty - l_quantity, 0, 100)"), expected)
    hand = """
        SELECT l_orderkey, l_linenumber, l_quantity, new_qty
        FROM lineitem WHERE l_orderkey <= 3
        DECIDE new_qty(REAL), z(BOOL)
        SUCH THAT SUM(new_qty) = 100 AND ABS(new_qty - l_quantity) <= 100 * z
        MINIMIZE SUM(z)
    """
    model.judge(decidb_cli, hand, expected)


def test_norm_l0_count_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """norm(e, 0, M) <= K caps the number of changed rows at K."""
    # Target just above the baseline sum so it is reachable by changing one row,
    # keeping the <= 2 cap feasible (a target far from baseline would need many).
    base_rows, _ = decidb_cli.execute("SELECT SUM(l_quantity) AS s FROM lineitem WHERE l_orderkey <= 3")
    target = float(base_rows[0][0]) + 5
    sql = f"""
        SELECT l_orderkey, l_linenumber, l_quantity, new_qty
        FROM lineitem WHERE l_orderkey <= 3
        DECIDE new_qty(REAL)
        SUCH THAT SUM(new_qty) = {target} AND norm(new_qty - l_quantity, 0, 1000) <= 2
        MINIMIZE SUM(ABS(new_qty - l_quantity))
    """
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l0_cap", total=target)
    oracle_solver.add_constraint(model.l0(big_m=1000), "<=", 2.0, name="count")
    model.judge(decidb_cli, sql, model.solve(model.l1()))


def test_norm_l0_auto_m_matches_explicit(decidb_cli, duckdb_conn, oracle_solver):
    """norm(e, 0) (auto, data-driven M) and explicit norm(e, 0, M) with a safe M reach the oracle's count, which
    holds no M at all."""
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l0_auto", total=100)
    expected = model.solve(model.l0())
    for obj in ("norm(new_qty - l_quantity, 0)", "norm(new_qty - l_quantity, 0, 1000)"):
        model.judge(decidb_cli, _BASE.format(obj=obj), expected)


def test_norm_l0_negative_bound_rejected(decidb_cli):
    decidb_cli.assert_error_at(_BASE.format(obj="norm(new_qty - l_quantity, 0, -5)"), kind="Binder Error", at="-5")


@pytest.mark.parametrize("body", ["l_comment", "l_quantity > 1", "NULL"])
def test_norm_body_that_is_no_number_rejected(decidb_cli, body):
    """A norm's body is bound as a scalar and typed by the norm's definition, which reads numbers: text, a truth
    value and NULL are refused at the body (the IsNumeric branch of the binder's norm binding)."""
    decidb_cli.assert_error_at(_BASE.format(obj=f"norm({body}, 1)"), kind="Binder Error", at=body, word="not a number")


def test_norm_unsupported_order(decidb_cli):
    decidb_cli.assert_error_at(
        _BASE.format(obj="norm(new_qty - l_quantity, 3)"), kind="Not implemented Error", at="3", word="'3'"
    )


@pytest.mark.parametrize("spelling", ["infinity", "max"])
def test_norm_linf_spellings_agree(decidb_cli, duckdb_conn, oracle_solver, spelling):
    """'infinity' and 'max' name the same order as 'inf' (BindFunction's order check lets all three through)."""
    model = _Deviations(oracle_solver, duckdb_conn, "norm_linf_spelling", total=100)
    model.judge(decidb_cli, _BASE.format(obj=f"norm(new_qty - l_quantity, '{spelling}')"), model.solve(model.linf()))


_SHAPE_ROWS = "SELECT id, x FROM (VALUES (1, 10.0, 1, 2), (2, 20.0, 1, 3)) t(id, w, k, c) DECIDE x(INT)"


@pytest.mark.parametrize(
    "clause, kind, at",
    [
        # A strict comparison also asks IsIntegerValuedReducer, which declines on each of the first two shapes.
        ("norm(x) < 5", "Binder Error", "norm(x)"),
        ("norm(x, c) < 5", "Binder Error", "c) < 5"),
        ("norm(x, 0, 5, 7) <= 5", "Binder Error", "norm(x, 0, 5, 7)"),
        ("norm(x, 'a') <= 5", "Not implemented Error", "'a'"),
        ("norm(x, 'inf', 3) <= 5", "Binder Error", "3) <= 5"),
        ("norm(x, 1, 3) <= 5", "Binder Error", "3) <= 5"),
        ("norm(x, 2, 3) <= 5", "Binder Error", "3) <= 5"),
        ("norm(x, 0, c) <= 5", "Binder Error", "c) <= 5"),
        ("norm(x, NULL) <= 5", "Not implemented Error", "NULL"),
    ],
)
def test_norm_shape_rejected(decidb_cli, clause, kind, at):
    decidb_cli.assert_error_at(f"{_SHAPE_ROWS} SUCH THAT x <= 3 AND {clause} MAXIMIZE SUM(x)", kind=kind, at=at)


# --- compositions ---------------------------------------------------------


def test_norm_with_when_objective(decidb_cli, duckdb_conn, oracle_solver):
    """when cond: norm(e,1)  ==  when cond: sum(abs(e)) (penalize one group only)."""
    model = _Deviations(oracle_solver, duckdb_conn, "norm_when", total=100)
    expected = model.solve(model.l1(model.rows(lambda row: row[0] == 1)))
    for obj in (
        "when l_orderkey = 1: norm(new_qty - l_quantity, 1)",
        "when l_orderkey = 1: sum(abs(new_qty - l_quantity))",
    ):
        model.judge(decidb_cli, _BASE.format(obj=obj), expected)


def test_norm_with_per_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """per g: norm(e, 1) by (g) <= K  ==  per g: sum(abs(e)) by (g) <= K: one cap per group."""
    norm_sql = """
        SELECT l_orderkey, l_linenumber, l_quantity, new_qty
        FROM lineitem WHERE l_orderkey <= 3
        DECIDE new_qty(REAL)
        SUCH THAT new_qty >= 1 AND per l_orderkey: norm(new_qty - l_quantity, 1) by (l_orderkey) <= 5
        MINIMIZE SUM(new_qty)
    """
    plain_sql = norm_sql.replace(
        "norm(new_qty - l_quantity, 1) by (l_orderkey)", "sum(abs(new_qty - l_quantity)) by (l_orderkey)"
    )
    model = _Deviations(oracle_solver, duckdb_conn, "norm_per", lb=1.0)
    for key in sorted({row[0] for row in model.data}):
        oracle_solver.add_constraint(model.l1(model.rows(lambda row: row[0] == key)), "<=", 5.0, name=f"cap_{key}")
    expected = model.solve(model.total())
    for sql in (norm_sql, plain_sql):
        model.judge(decidb_cli, sql, expected)


# --- HiGHS backend (L2 is a QP, L0 is a MILP — confirm both backends agree) ---


def test_norm_on_highs(decidb_cli_highs, duckdb_conn, oracle_solver):
    # L1
    model = _Deviations(oracle_solver, duckdb_conn, "norm_highs_l1", total=100)
    expected = model.solve(model.l1())
    for obj in ("norm(new_qty - l_quantity, 1)", "SUM(ABS(new_qty - l_quantity))"):
        model.judge(decidb_cli_highs, _BASE.format(obj=obj), expected, tolerance=QUADRATIC)
    # L2 (QP on HiGHS)
    model = _Deviations(oracle_solver, duckdb_conn, "norm_highs_l2", total=100)
    linear, quadratic, constant = model.l2()
    expected = model.solve(linear, quadratic=quadratic, constant=constant)
    for obj in ("norm(new_qty - l_quantity, 2)", "SUM(POWER(new_qty - l_quantity, 2))"):
        model.judge(decidb_cli_highs, _BASE.format(obj=obj), expected, tolerance=QUADRATIC)
    # L0 (MILP on HiGHS)
    model = _Deviations(oracle_solver, duckdb_conn, "norm_highs_l0", total=100)
    model.judge(
        decidb_cli_highs, _BASE.format(obj="norm(new_qty - l_quantity, 0, 100)"), model.solve(model.l0(big_m=100))
    )


# --- L0 soundness: the reverse indicator link makes SUM(z) the EXACT count ---
# Before the reverse link, SUM(z) was only an upper bound on the nonzero count, so
# a spurious z=1 could satisfy a lower-bound / equality / maximize on the count even
# when the true count was smaller. These pin that down.


def _count_model(oracle_solver, name, rows, lb=0.0, ub=None, big_m=100.0):
    """The oracle's `norm(x, 0, big_m)` over ``rows`` non-negative REAL `x_i` in [lb, ub]: `z_i` is 1 exactly when
    `x_i` is nonzero, at least the count's tolerance `L0`, and `x_i` is at most ``big_m``. Returns the count's terms."""
    oracle_solver.create_model(name)
    for i in range(rows):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=lb, ub=ub)
        oracle_solver.add_variable(f"z_{i}", VarType.BINARY)
        oracle_solver.add_indicator_constraint(f"z_{i}", 0, {f"x_{i}": 1.0}, "=", 0.0, name=f"zero_{i}")
        oracle_solver.add_indicator_constraint(f"z_{i}", 1, {f"x_{i}": 1.0}, ">=", L0, name=f"nonzero_{i}")
        if big_m is not None:
            oracle_solver.add_constraint({f"x_{i}": 1.0}, "<=", big_m, name=f"reach_{i}")
    return {f"z_{i}": 1.0 for i in range(rows)}


def _ids(rows):
    return [(i + 1,) for i in range(rows)]


def test_norm_l0_lower_bound_infeasible_explicit_m(decidb_cli):
    # All x pinned to 0 -> true L0 count is 0, so `>= 2` is unsatisfiable. The old
    # one-way link let phantom z=1 inflate the count and return a (wrong) solution.
    decidb_cli.assert_error(
        """
        SELECT id, x FROM (VALUES (1), (2)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 0 AND norm(x, 0, 100) >= 2
        MINIMIZE SUM(x)
    """,
        verdict=INFEASIBLE,
    )


def test_norm_l0_lower_bound_infeasible_auto_m(decidb_cli):
    # Same, via the auto-M path (placeholder M refilled at execution).
    decidb_cli.assert_error(
        """
        SELECT id, x FROM (VALUES (1), (2)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 0 AND norm(x, 0) >= 2
        MINIMIZE SUM(x)
    """,
        verdict=INFEASIBLE,
    )


def test_norm_l0_equality_infeasible(decidb_cli):
    decidb_cli.assert_error(
        """
        SELECT id, x FROM (VALUES (1), (2)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 0 AND norm(x, 0, 100) = 2
        MINIMIZE SUM(x)
    """,
        verdict=INFEASIBLE,
    )


def test_norm_l0_lower_bound_infeasible_highs(decidb_cli_highs):
    # Solver-agnostic: the reverse link is in our model builder, so HiGHS enforces it too.
    decidb_cli_highs.assert_error(
        """
        SELECT id, x FROM (VALUES (1), (2)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 0 AND norm(x, 0, 100) >= 2
        MINIMIZE SUM(x)
    """,
        verdict=INFEASIBLE,
    )


def test_norm_l0_maximize_not_inflated(decidb_cli, oracle_solver):
    # MAXIMIZE rewards z=1; with all x pinned to 0 the true max count is 0, so the
    # objective must not be inflated. The solve succeeds, judged against the exact count ...
    rows, cols = decidb_cli.execute("""
        SELECT id, x FROM (VALUES (1), (2), (3)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 0
        MAXIMIZE norm(x, 0, 100)
    """)
    count = _count_model(oracle_solver, "norm_l0_maximize", 3, ub=0.0)
    oracle_solver.set_objective(count, ObjSense.MAXIMIZE)
    expected = oracle_solver.solve()
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    judge_against_oracle(rows, cols, expected, by_data(_ids(3), ["x"]))
    # ... and demanding even one nonzero is then infeasible (count cannot exceed 0).
    decidb_cli.assert_error(
        """
        SELECT id, x FROM (VALUES (1), (2), (3)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 0 AND norm(x, 0, 100) >= 1
        MAXIMIZE norm(x, 0, 100)
    """,
        verdict=INFEASIBLE,
    )


def test_norm_l0_lower_bound_feasible_is_honest(decidb_cli, oracle_solver):
    # A genuinely feasible `>= 2`: the returned solution must have at least two
    # actually-nonzero rows (the constraint is met by real nonzeros, not phantom z).
    rows, cols = decidb_cli.execute("""
        SELECT id, x FROM (VALUES (1), (2), (3)) t(id)
        DECIDE x(REAL)
        SUCH THAT x <= 10 AND norm(x, 0, 100) >= 2 AND SUM(x) >= 4
        MINIMIZE SUM(x)
    """)
    count = _count_model(oracle_solver, "norm_l0_honest", 3, ub=10.0)
    oracle_solver.add_constraint(count, ">=", 2.0, name="count")
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i in range(3)}, ">=", 4.0, name="sum")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(3)}, ObjSense.MINIMIZE)
    expected = oracle_solver.solve()
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    judge_against_oracle(rows, cols, expected, by_data(_ids(3), ["x"]))


def test_norm_l0_tolerance_pragma(decidb_cli, oracle_solver):
    # The nonzero threshold is configurable. With the default (1e-4) a forced x=1
    # counts as nonzero, so `>= 1` is feasible. Raising the tolerance above 1 makes
    # x=1 count as zero, so the same `>= 1` becomes infeasible.
    sql = """
        SELECT id, x FROM (VALUES (1)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 1 AND norm(x, 0, 100) >= 1
        MINIMIZE SUM(x)
    """
    rows, cols = decidb_cli.execute(sql)
    count = _count_model(oracle_solver, "norm_l0_pragma", 1, lb=1.0, ub=1.0)
    oracle_solver.add_constraint(count, ">=", 1.0, name="count")
    oracle_solver.set_objective({"x_0": 1.0}, ObjSense.MINIMIZE)
    expected = oracle_solver.solve()
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    judge_against_oracle(rows, cols, expected, by_data(_ids(1), ["x"]))  # default tolerance: x=1 is nonzero

    decidb_cli.assert_error("SET decide_l0_tolerance=2.0;\n" + sql, verdict=INFEASIBLE)

    # Below the floor is rejected up front.
    decidb_cli.assert_error_at(
        "SET decide_l0_tolerance=1e-9;", kind="Invalid Input Error", word="decide_l0_tolerance must be at least 1e-5"
    )


# --- norm() inside arithmetic ---------------------------------------------
#
# A regularizer is normally written as one term of a larger objective —
# `MINIMIZE SUM(cost*x) + 0.5 * norm(x - base, 1)`. The marker the binder leaves
# behind is a real SUM aggregate carrying the order in its alias, so a marker the
# optimizer fails to lower does not fail loudly: it reads downstream as the plain
# SUM it is built on, and the norm silently vanishes from the model. Each test
# below therefore judges the *composed* objective, and the same composition written
# out by hand, against an oracle that states the norm term.

# Deviations are large under the = 100 target (total l_quantity is 360), so the
# second term is a genuine trade-off rather than a constant offset.
_MIXED = """
    SELECT l_orderkey, l_linenumber, l_quantity, new_qty
    FROM lineitem WHERE l_orderkey <= 3
    DECIDE new_qty(REAL)
    SUCH THAT SUM(new_qty) = 100
    MINIMIZE {obj}
"""


def test_norm_l1_in_arithmetic_objective(decidb_cli, duckdb_conn, oracle_solver):
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l1_mixed", total=100)
    expected = model.solve(_weighted((1.0, model.l1()), (0.5, model.total())))
    for obj in (
        "norm(new_qty - l_quantity, 1) + 0.5 * SUM(new_qty)",
        "SUM(ABS(new_qty - l_quantity)) + 0.5 * SUM(new_qty)",
    ):
        model.judge(decidb_cli, _MIXED.format(obj=obj), expected)


def test_norm_l2_in_arithmetic_objective(decidb_cli, duckdb_conn, oracle_solver):
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l2_mixed", total=100)
    linear, quadratic, constant = model.l2()
    expected = model.solve(_weighted((1.0, linear), (0.5, model.total())), quadratic=quadratic, constant=constant)
    for obj in (
        "norm(new_qty - l_quantity, 2) + 0.5 * SUM(new_qty)",
        "SUM(POWER(new_qty - l_quantity, 2)) + 0.5 * SUM(new_qty)",
    ):
        model.judge(decidb_cli, _MIXED.format(obj=obj), expected, tolerance=QUADRATIC)


def test_norm_linf_in_arithmetic_objective(decidb_cli, duckdb_conn, oracle_solver):
    model = _Deviations(oracle_solver, duckdb_conn, "norm_linf_mixed", total=100)
    expected = model.solve(_weighted((1.0, model.linf()), (0.5, model.total())))
    for obj in (
        "norm(new_qty - l_quantity, 'inf') + 0.5 * SUM(new_qty)",
        "MAX(ABS(new_qty - l_quantity)) + 0.5 * SUM(new_qty)",
    ):
        model.judge(decidb_cli, _MIXED.format(obj=obj), expected)


def test_norm_scaled_objective(decidb_cli, duckdb_conn, oracle_solver):
    """A norm under a bare multiplication, with nothing else in the objective."""
    model = _Deviations(oracle_solver, duckdb_conn, "norm_scaled", total=100)
    expected = model.solve(_weighted((2.0, model.l1())))
    for obj in ("2 * norm(new_qty - l_quantity, 1)", "2 * SUM(ABS(new_qty - l_quantity))"):
        model.judge(decidb_cli, _MIXED.format(obj=obj), expected)


def test_norm_combined_l1_l2_objective(decidb_cli, duckdb_conn, oracle_solver):
    """Two norms of different orders in one objective (elastic-net shaped)."""
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l1_l2", total=100)
    linear, quadratic, constant = model.l2()
    expected = model.solve(
        _weighted((1.0, model.l1()), (0.25, linear)),
        quadratic={pair: 0.25 * c for pair, c in quadratic.items()},
        constant=0.25 * constant,
    )
    for obj in (
        "norm(new_qty - l_quantity, 1) + 0.25 * norm(new_qty - l_quantity, 2)",
        "SUM(ABS(new_qty - l_quantity)) + 0.25 * SUM(POWER(new_qty - l_quantity, 2))",
    ):
        model.judge(decidb_cli, _MIXED.format(obj=obj), expected, tolerance=QUADRATIC)


def test_norm_l0_in_arithmetic_objective(decidb_cli, duckdb_conn, oracle_solver):
    """L0 under arithmetic. The reducer returns an integer count where the marker
    returned the deviation's DOUBLE, so this also pins the type change down."""
    model = _Deviations(oracle_solver, duckdb_conn, "norm_l0_mixed", total=100)
    expected = model.solve(_weighted((1.0, model.l0(big_m=100)), (0.001, model.total())))
    model.judge(decidb_cli, _MIXED.format(obj="norm(new_qty - l_quantity, 0, 100) + 0.001 * SUM(new_qty)"), expected)
    hand = """
        SELECT l_orderkey, l_linenumber, l_quantity, new_qty
        FROM lineitem WHERE l_orderkey <= 3
        DECIDE new_qty(REAL), z(BOOL)
        SUCH THAT SUM(new_qty) = 100 AND ABS(new_qty - l_quantity) <= 100 * z
        MINIMIZE SUM(z) + 0.001 * SUM(new_qty)
    """
    model.judge(decidb_cli, hand, expected)


# A norm under arithmetic on the constraint side is the worse failure: the clause
# is still enforced, but as the plain SUM, so it caps the signed total instead of
# the norm. `= 400` leaves the deviations small enough for a tight cap to bind.
_CAPPED = """
    SELECT l_orderkey, l_linenumber, l_quantity, new_qty
    FROM lineitem WHERE l_orderkey <= 3
    DECIDE new_qty(REAL)
    SUCH THAT SUM(new_qty) = 400 AND {cons}
    MAXIMIZE SUM(new_qty * l_quantity)
"""


def _capped(oracle_solver, duckdb_conn, name, terms, rhs):
    """The oracle's `_CAPPED`: ``terms(model)`` at most ``rhs``, solved."""
    model = _Deviations(oracle_solver, duckdb_conn, name, total=400)
    oracle_solver.add_constraint(terms(model), "<=", rhs, name="cap")
    return model, model.solve(model.value(), ObjSense.MAXIMIZE)


def test_norm_scaled_constraint(decidb_cli, duckdb_conn, oracle_solver):
    model, expected = _capped(oracle_solver, duckdb_conn, "norm_scaled_cap", lambda m: _weighted((2.0, m.l1())), 100)
    for cons in ("2 * norm(new_qty - l_quantity, 1) <= 100", "2 * SUM(ABS(new_qty - l_quantity)) <= 100"):
        model.judge(decidb_cli, _CAPPED.format(cons=cons), expected)


def test_norm_offset_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """A constant added to the norm on the left of the comparison."""
    model, expected = _capped(oracle_solver, duckdb_conn, "norm_offset_cap", lambda m: m.l1(), 100 - 5)
    model.judge(decidb_cli, _CAPPED.format(cons="norm(new_qty - l_quantity, 1) + 5 <= 100"), expected)


def test_norm_scaled_l0_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """A scaled L0 count cap: at most three rows may move."""
    model, expected = _capped(
        oracle_solver, duckdb_conn, "norm_scaled_l0_cap", lambda m: _weighted((2.0, m.l0(big_m=1000))), 6
    )
    model.judge(decidb_cli, _CAPPED.format(cons="2 * norm(new_qty - l_quantity, 0, 1000) <= 6"), expected)


def test_norm_in_arithmetic_on_highs(decidb_cli_highs, duckdb_conn, oracle_solver):
    """Both backends agree on the composed forms: L1 is an LP, L2 a QP, L0 a MILP."""
    model = _Deviations(oracle_solver, duckdb_conn, "norm_highs_l1_mixed", total=100)
    expected = model.solve(_weighted((1.0, model.l1()), (0.5, model.total())))
    for obj in (
        "norm(new_qty - l_quantity, 1) + 0.5 * SUM(new_qty)",
        "SUM(ABS(new_qty - l_quantity)) + 0.5 * SUM(new_qty)",
    ):
        model.judge(decidb_cli_highs, _MIXED.format(obj=obj), expected, tolerance=QUADRATIC)
    model = _Deviations(oracle_solver, duckdb_conn, "norm_highs_l2_mixed", total=100)
    linear, quadratic, constant = model.l2()
    expected = model.solve(_weighted((1.0, linear), (0.5, model.total())), quadratic=quadratic, constant=constant)
    for obj in (
        "norm(new_qty - l_quantity, 2) + 0.5 * SUM(new_qty)",
        "SUM(POWER(new_qty - l_quantity, 2)) + 0.5 * SUM(new_qty)",
    ):
        model.judge(decidb_cli_highs, _MIXED.format(obj=obj), expected, tolerance=QUADRATIC)
    model = _Deviations(oracle_solver, duckdb_conn, "norm_highs_l0_mixed", total=100)
    expected = model.solve(_weighted((1.0, model.l0(big_m=100)), (0.001, model.total())))
    model.judge(
        decidb_cli_highs, _MIXED.format(obj="norm(new_qty - l_quantity, 0, 100) + 0.001 * SUM(new_qty)"), expected
    )


# ---------------------------------------------------------------------------
# One L0 indicator per instance of the scopes the counted expression reads
# ---------------------------------------------------------------------------

_SCOPE_ROWS = "(VALUES (1, 'a', 2), (2, 'a', 3), (3, 'b', 4)) t(id, k, w)"
_SCOPE_W = (2, 3, 4)


@pytest.mark.parametrize(
    "cli_fixture, mode_cli",
    [("decidb_cli_gurobi", "decidb_cli_gurobi"), ("decidb_cli_highs", "decidb_cli_highs")],
    ids=["decidb_cli_gurobi", "decidb_cli_highs"],
    indirect=["mode_cli"],
)
@pytest.mark.parametrize(
    "declare, clause, domains, holds, objective, sizes",
    [
        pytest.param(
            "per k: d(INT)",
            "d <= 3 AND norm(d - 1, 0) <= 1",
            {f"d{i}": range(4) for i in range(3)},
            lambda a: a["d0"] == a["d1"]
            and all(a[f"d{i}"] <= 3 for i in range(3))
            and sum(a[f"d{i}"] != 1 for i in range(3)) <= 1,
            lambda a: sum(w * a[f"d{i}"] for i, w in enumerate(_SCOPE_W)),
            {"decidb_cli_gurobi": (8, 13), "decidb_cli_highs": (8, 15)},
            id="norm-l0-keyed-is-one-indicator-per-key",
        ),
    ],
)
def test_norm_l0_indicator_takes_the_scope_the_counted_expression_reads(
    cli_fixture, mode_cli, tmp_path, declare, clause, domains, holds, objective, sizes
):
    """`norm(e, 0)` counts the rows where `e` is not zero by an indicator defined by `e`: one
    per key for a keyed `e`, its links once per instance, while the count still reads it on
    every row. The automatic Big-M of the links reads the box of each instance. Judged against
    every assignment on both solvers."""
    cli = mode_cli
    sql = f"""
        SELECT id, d FROM {_SCOPE_ROWS}
        DECIDE {declare} SUCH THAT {clause} MAXIMIZE SUM(w * d) ORDER BY id"""
    num_vars, num_rows = sizes[cli_fixture]
    assert dump_counts(cli.dump_model(sql, tmp_path / "model.dump")) == {"num_vars": num_vars, "num_rows": num_rows}
    judge_rows(answer(cli, sql), domains, holds, objective)


_ABS_T = (0, 5, 9)


@pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi", "decidb_cli_highs"], indirect=["mode_cli"])
@pytest.mark.parametrize(
    "clause, goal, holds, objective",
    [
        pytest.param(
            "",
            "MINIMIZE norm(abs(x - t), 0)",
            lambda a: True,
            lambda a: sum(a[f"x{i}"] != t for i, t in enumerate(_ABS_T)),
            id="objective",
        ),
        pytest.param(
            "AND norm(abs(x - t), 0) <= 1",
            "MINIMIZE SUM(x * id)",
            lambda a: sum(a[f"x{i}"] != t for i, t in enumerate(_ABS_T)) <= 1,
            lambda a: sum((i + 1) * a[f"x{i}"] for i in range(3)),
            id="clause",
        ),
    ],
)
def test_norm_l0_of_an_abs_is_bounded_by_the_reach_of_the_abs(mode_cli, clause, goal, holds, objective):
    """The rows `M * z >= e` of a count written with no M hold only the indicator and an ABS helper when `e` is an
    ABS. Their M is the helper's reach, so one row may move by 2 where a placeholder M of 1 lets each move by 1 only.
    Judged against every assignment on both solvers."""
    cli = mode_cli
    sql = f"""
        SELECT id, x FROM (VALUES (1, 0), (2, 5), (3, 9)) d(id, t)
        DECIDE x(INT) SUCH THAT x <= 20 AND SUM(x) = 12 {clause} {goal} ORDER BY id"""
    judge_rows(
        answer(cli, sql),
        {f"x{i}": range(21) for i in range(3)},
        lambda a: sum(a.values()) == 12 and holds(a),
        objective,
        maximize=False,
    )


def test_norm_l0_beside_a_reducer_with_a_constant_term(decidb_cli, oracle_solver):
    """`SUM(x + 2) <= 100` holds a constant term (`2` per row, no decision) beside `x`, in a clause the L0 links are
    searched through for their indicator. At most two of the three x are nonzero, each at most 5: the oracle states
    the count with a binary per row."""
    sql = """
        SELECT id, x FROM (VALUES (1), (2), (3)) t(id)
        DECIDE x(REAL)
        SUCH THAT x <= 5 AND SUM(x + 2) <= 100 AND norm(x, 0) <= 2
        MAXIMIZE SUM(x)
        ORDER BY id"""
    oracle_solver.create_model("norm_l0_constant_term")
    for i in range(3):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=5.0)
        oracle_solver.add_variable(f"z_{i}", VarType.BINARY)
        oracle_solver.add_constraint({f"x_{i}": 1.0, f"z_{i}": -5.0}, "<=", 0.0, name=f"link_{i}")
    oracle_solver.add_constraint({f"z_{i}": 1.0 for i in range(3)}, "<=", 2.0, name="count")
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i in range(3)}, "<=", 100.0 - 6.0, name="sum")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(3)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    rows, cols = decidb_cli.execute(sql)
    # The oracle's rows are interchangeable: each x with its own indicator, one box, one weight.
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{row}"}), tolerance=QUADRATIC)


#: id, g, h, v, w.
_TOTALS = [(1, 1, 1, 2, 1), (2, 1, 2, 2, 2), (3, 2, 1, 3, 4), (4, 2, 2, 1, 3), (5, 2, 2, 2, 2)]


@pytest.mark.parametrize("by", ["", " by (h)"], ids=["whole", "by"])
@pytest.mark.parametrize(
    "mode_cli, order, norm, caps",
    [
        ("decidb_cli", "1", lambda values: sum(abs(value) for value in values), (20, 8)),
        # A quadratic constraint, which HiGHS does not take.
        ("decidb_cli_gurobi", "2", lambda values: sum(value**2 for value in values), (100, 40)),
        ("decidb_cli", "'inf'", lambda values: max(abs(value) for value in values), (8, 4)),
        ("decidb_cli", "0", lambda values: sum(value != 0 for value in values), (1, 1)),
    ],
    ids=["l1", "l2", "linf", "l0"],
    indirect=["mode_cli"],
)
def test_norm_of_a_total_of_data(mode_cli, order, norm, caps, by):
    """`norm(12 - x * sum(v) by (g), p)`: a reducer over data alone is a number inside a norm, the total of its path's
    group, `g` and the norm's own `by` together. Judged against every assignment.

    Cites: guide §5.5, D80.
    """
    values = ", ".join(str(row) for row in _TOTALS)
    cap = caps[bool(by)]
    sql = f"""
        SELECT id, x FROM (VALUES {values}) t(id, g, h, v, w)
        DECIDE x(INT) SUCH THAT x <= 6 AND norm(12 - x * sum(v) by (g), {order}){by} <= {cap}
        MAXIMIZE sum(w * x) ORDER BY id"""
    group = [row[2] if by else 0 for row in _TOTALS]
    total = [
        sum(other[3] for other, theirs in zip(_TOTALS, group) if other[1] == row[1] and theirs == own)
        for row, own in zip(_TOTALS, group)
    ]

    def holds(a):
        reached = [12 - a[f"x{i}"] * total[i] for i in range(len(_TOTALS))]
        return all(norm([value for value, own in zip(reached, group) if own == g]) <= cap for g in set(group))

    judge_rows(
        answer(mode_cli, sql),
        {f"x{i}": range(7) for i in range(len(_TOTALS))},
        holds,
        lambda a: sum(row[4] * a[f"x{i}"] for i, row in enumerate(_TOTALS)),
        maximize=True,
    )
