"""Differential tests for the norm(expr, p) regularization function.

norm() is desugared at bind time into existing supported forms:
  norm(e, 1)     -> SUM(ABS(e))         L1
  norm(e, 2)     -> SUM(POWER(e, 2))    squared L2 / ridge
  norm(e, 'inf') -> MAX(ABS(e))         L-infinity
  norm(e, 0, M)  -> indicator + Big-M; term becomes SUM(z)   L0 / count

Each correctness test asserts norm() reaches the SAME optimal objective value as
its hand-written equivalent (robust to alternate optima), plus the error paths.

Cites: guide §5, guide §5.2, D35.
"""

import pytest

from testkit.oracle.model import ObjSense, VarType
from testkit.judge.answer import judge_rows
from suites.language.scope_cases import answer, dump_counts
from testkit.oracle.tolerance import L0, QUADRATIC, SOLVER
from testkit.judge.alignment import by_template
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


def _devs(rows, cols):
    """new_qty - l_quantity for each row."""
    nq, lq = cols.index("new_qty"), cols.index("l_quantity")
    return [float(r[nq]) - float(r[lq]) for r in rows]


def test_norm_l1_matches_sum_abs(decidb_cli):
    r1, c1 = decidb_cli.execute(_BASE.format(obj="norm(new_qty - l_quantity, 1)"))
    r2, c2 = decidb_cli.execute(_BASE.format(obj="SUM(ABS(new_qty - l_quantity))"))
    v1 = sum(abs(d) for d in _devs(r1, c1))
    v2 = sum(abs(d) for d in _devs(r2, c2))
    assert v1 == pytest.approx(v2, abs=1e-4)  # DeciDB against DeciDB: no oracle side, so not ORACLE_GAP


def test_norm_l2_matches_sum_power(decidb_cli):
    r1, c1 = decidb_cli.execute(_BASE.format(obj="norm(new_qty - l_quantity, 2)"))
    r2, c2 = decidb_cli.execute(_BASE.format(obj="SUM(POWER(new_qty - l_quantity, 2))"))
    v1 = sum(d * d for d in _devs(r1, c1))
    v2 = sum(d * d for d in _devs(r2, c2))
    assert v1 == pytest.approx(v2, abs=QUADRATIC)


def test_norm_linf_matches_max_abs(decidb_cli):
    r1, c1 = decidb_cli.execute(_BASE.format(obj="norm(new_qty - l_quantity, 'inf')"))
    r2, c2 = decidb_cli.execute(_BASE.format(obj="MAX(ABS(new_qty - l_quantity))"))
    v1 = max(abs(d) for d in _devs(r1, c1))
    v2 = max(abs(d) for d in _devs(r2, c2))
    assert v1 == pytest.approx(v2, abs=1e-4)  # DeciDB against DeciDB: no oracle side, so not ORACLE_GAP


def test_norm_l0_matches_handrolled(decidb_cli):
    """norm(e, 0, M) (auto indicator) == hand-rolled z + ABS(e)<=M*z + SUM(z)."""
    r1, c1 = decidb_cli.execute(_BASE.format(obj="norm(new_qty - l_quantity, 0, 100)"))
    hand = """
        SELECT l_orderkey, l_linenumber, l_quantity, new_qty
        FROM lineitem WHERE l_orderkey <= 3
        DECIDE new_qty(REAL), z(BOOL)
        SUCH THAT SUM(new_qty) = 100 AND ABS(new_qty - l_quantity) <= 100 * z
        MINIMIZE SUM(z)
    """
    r2, c2 = decidb_cli.execute(hand)
    n1 = sum(1 for d in _devs(r1, c1) if abs(d) > SOLVER)
    n2 = sum(1 for d in _devs(r2, c2) if abs(d) > SOLVER)
    assert n1 == n2


def test_norm_l0_count_constraint(decidb_cli):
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
    rows, cols = decidb_cli.execute(sql)
    changed = sum(1 for d in _devs(rows, cols) if abs(d) > SOLVER)
    assert changed <= 2


def test_norm_l0_auto_m_matches_explicit(decidb_cli):
    """norm(e, 0) (auto, data-driven M) matches explicit norm(e, 0, M) with a safe M."""
    auto, ca = decidb_cli.execute(_BASE.format(obj="norm(new_qty - l_quantity, 0)"))
    exp, ce = decidb_cli.execute(_BASE.format(obj="norm(new_qty - l_quantity, 0, 1000)"))
    n_auto = sum(1 for d in _devs(auto, ca) if abs(d) > SOLVER)
    n_exp = sum(1 for d in _devs(exp, ce) if abs(d) > SOLVER)
    assert n_auto == n_exp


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
def test_norm_linf_spellings_agree(decidb_cli, spelling):
    """'infinity' and 'max' name the same order as 'inf' (BindFunction's order check lets all three through)."""
    r1, c1 = decidb_cli.execute(_BASE.format(obj="norm(new_qty - l_quantity, 'inf')"))
    r2, c2 = decidb_cli.execute(_BASE.format(obj=f"norm(new_qty - l_quantity, '{spelling}')"))
    # DeciDB against DeciDB: no oracle side, so not ORACLE_GAP
    assert max(abs(d) for d in _devs(r2, c2)) == pytest.approx(max(abs(d) for d in _devs(r1, c1)), abs=1e-4)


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


def test_norm_with_when_objective(decidb_cli):
    """when cond: norm(e,1)  ==  when cond: sum(abs(e)) (penalize one group only)."""
    r1, c1 = decidb_cli.execute(_BASE.format(obj="when l_orderkey = 1: norm(new_qty - l_quantity, 1)"))
    r2, c2 = decidb_cli.execute(_BASE.format(obj="when l_orderkey = 1: sum(abs(new_qty - l_quantity))"))

    def val(rows, cols):
        ok, nq, lq = cols.index("l_orderkey"), cols.index("new_qty"), cols.index("l_quantity")
        return sum(abs(float(r[nq]) - float(r[lq])) for r in rows if int(r[ok]) == 1)

    # DeciDB against DeciDB: no oracle side, so not ORACLE_GAP
    assert val(r1, c1) == pytest.approx(val(r2, c2), abs=1e-4)


def test_norm_with_per_constraint(decidb_cli):
    """per g: norm(e, 1) by (g) <= K  ==  per g: sum(abs(e)) by (g) <= K, and the
    per-group cap holds."""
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
    r1, c1 = decidb_cli.execute(norm_sql)
    r2, c2 = decidb_cli.execute(plain_sql)
    tot1 = sum(float(r[c1.index("new_qty")]) for r in r1)
    tot2 = sum(float(r[c2.index("new_qty")]) for r in r2)
    assert tot1 == pytest.approx(tot2, abs=1e-4)  # DeciDB against DeciDB: no oracle side, so not ORACLE_GAP
    # per-group total deviation must respect the cap of 5
    ok, nq, lq = c1.index("l_orderkey"), c1.index("new_qty"), c1.index("l_quantity")
    by_grp = {}
    for r in r1:
        by_grp[int(r[ok])] = by_grp.get(int(r[ok]), 0.0) + abs(float(r[nq]) - float(r[lq]))
    for v in by_grp.values():
        assert v <= 5 + 1e-4  # a slack on DeciDB's rows: no oracle side, so not ORACLE_GAP


# --- HiGHS backend (L2 is a QP, L0 is a MILP — confirm both backends agree) ---


def test_norm_on_highs(decidb_cli_highs):
    # L1
    r1, c1 = decidb_cli_highs.execute(_BASE.format(obj="norm(new_qty - l_quantity, 1)"))
    r2, c2 = decidb_cli_highs.execute(_BASE.format(obj="SUM(ABS(new_qty - l_quantity))"))
    assert sum(abs(d) for d in _devs(r1, c1)) == pytest.approx(sum(abs(d) for d in _devs(r2, c2)), abs=QUADRATIC)
    # L2 (QP on HiGHS)
    r3, c3 = decidb_cli_highs.execute(_BASE.format(obj="norm(new_qty - l_quantity, 2)"))
    r4, c4 = decidb_cli_highs.execute(_BASE.format(obj="SUM(POWER(new_qty - l_quantity, 2))"))
    assert sum(d * d for d in _devs(r3, c3)) == pytest.approx(sum(d * d for d in _devs(r4, c4)), abs=QUADRATIC)
    # L0 (MILP on HiGHS)
    r5, c5 = decidb_cli_highs.execute(_BASE.format(obj="norm(new_qty - l_quantity, 0, 100)"))
    assert r5  # solved and returned rows


# --- L0 soundness: the reverse indicator link makes SUM(z) the EXACT count ---
# Before the reverse link, SUM(z) was only an upper bound on the nonzero count, so
# a spurious z=1 could satisfy a lower-bound / equality / maximize on the count even
# when the true count was smaller. These pin that down.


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


def test_norm_l0_maximize_not_inflated(decidb_cli):
    # MAXIMIZE rewards z=1; with all x pinned to 0 the true max count is 0, so the
    # objective must not be inflated. The solve succeeds with x all 0 ...
    rows, cols = decidb_cli.execute(
        """
        SELECT id, x FROM (VALUES (1), (2), (3)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 0
        MAXIMIZE norm(x, 0, 100)
    """
    )
    xi = cols.index("x")
    assert all(abs(float(r[xi])) < L0 for r in rows)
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


def test_norm_l0_lower_bound_feasible_is_honest(decidb_cli):
    # A genuinely feasible `>= 2`: the returned solution must have at least two
    # actually-nonzero rows (the constraint is met by real nonzeros, not phantom z).
    rows, cols = decidb_cli.execute(
        """
        SELECT id, x FROM (VALUES (1), (2), (3)) t(id)
        DECIDE x(REAL)
        SUCH THAT x <= 10 AND norm(x, 0, 100) >= 2 AND SUM(x) >= 4
        MINIMIZE SUM(x)
    """
    )
    xi = cols.index("x")
    nonzeros = sum(1 for r in rows if abs(float(r[xi])) >= L0)
    assert nonzeros >= 2


def test_norm_l0_tolerance_pragma(decidb_cli):
    # The nonzero threshold is configurable. With the default (1e-4) a forced x=1
    # counts as nonzero, so `>= 1` is feasible. Raising the tolerance above 1 makes
    # x=1 count as zero, so the same `>= 1` becomes infeasible.
    sql = """
        SELECT id, x FROM (VALUES (1)) t(id)
        DECIDE x(REAL)
        SUCH THAT x = 1 AND norm(x, 0, 100) >= 1
        MINIMIZE SUM(x)
    """
    rows, _ = decidb_cli.execute(sql)
    assert rows  # default tolerance: x=1 is nonzero -> feasible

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
# below therefore compares the *composed* objective against the same composition
# written out by hand, which is the only spelling that can tell the two apart.

# Deviations are large under the = 100 target (total l_quantity is 360), so the
# second term is a genuine trade-off rather than a constant offset.
_MIXED = """
    SELECT l_orderkey, l_linenumber, l_quantity, new_qty
    FROM lineitem WHERE l_orderkey <= 3
    DECIDE new_qty(REAL)
    SUCH THAT SUM(new_qty) = 100
    MINIMIZE {obj}
"""


def _qty(rows, cols):
    """new_qty for each row."""
    i = cols.index("new_qty")
    return [float(r[i]) for r in rows]


def _assert_same_objective(cli, norm_obj, hand_obj, score, tol=QUADRATIC):
    """The norm spelling must reach the same objective value as the hand-written one."""
    r1, c1 = cli.execute(_MIXED.format(obj=norm_obj))
    r2, c2 = cli.execute(_MIXED.format(obj=hand_obj))
    assert score(r1, c1) == pytest.approx(score(r2, c2), abs=tol)


def _l1_plus_linear(rows, cols):
    return sum(abs(d) for d in _devs(rows, cols)) + 0.5 * sum(_qty(rows, cols))


def test_norm_l1_in_arithmetic_objective(decidb_cli):
    _assert_same_objective(
        decidb_cli,
        "norm(new_qty - l_quantity, 1) + 0.5 * SUM(new_qty)",
        "SUM(ABS(new_qty - l_quantity)) + 0.5 * SUM(new_qty)",
        _l1_plus_linear,
    )


def test_norm_l2_in_arithmetic_objective(decidb_cli):
    _assert_same_objective(
        decidb_cli,
        "norm(new_qty - l_quantity, 2) + 0.5 * SUM(new_qty)",
        "SUM(POWER(new_qty - l_quantity, 2)) + 0.5 * SUM(new_qty)",
        lambda r, c: sum(d * d for d in _devs(r, c)) + 0.5 * sum(_qty(r, c)),
    )


def test_norm_linf_in_arithmetic_objective(decidb_cli):
    _assert_same_objective(
        decidb_cli,
        "norm(new_qty - l_quantity, 'inf') + 0.5 * SUM(new_qty)",
        "MAX(ABS(new_qty - l_quantity)) + 0.5 * SUM(new_qty)",
        lambda r, c: max(abs(d) for d in _devs(r, c)) + 0.5 * sum(_qty(r, c)),
    )


def test_norm_scaled_objective(decidb_cli):
    """A norm under a bare multiplication, with nothing else in the objective."""
    _assert_same_objective(
        decidb_cli,
        "2 * norm(new_qty - l_quantity, 1)",
        "2 * SUM(ABS(new_qty - l_quantity))",
        lambda r, c: 2 * sum(abs(d) for d in _devs(r, c)),
    )


def test_norm_combined_l1_l2_objective(decidb_cli):
    """Two norms of different orders in one objective (elastic-net shaped)."""
    _assert_same_objective(
        decidb_cli,
        "norm(new_qty - l_quantity, 1) + 0.25 * norm(new_qty - l_quantity, 2)",
        "SUM(ABS(new_qty - l_quantity)) + 0.25 * SUM(POWER(new_qty - l_quantity, 2))",
        lambda r, c: sum(abs(d) for d in _devs(r, c)) + 0.25 * sum(d * d for d in _devs(r, c)),
    )


def test_norm_l0_in_arithmetic_objective(decidb_cli):
    """L0 under arithmetic. The reducer returns an integer count where the marker
    returned the deviation's DOUBLE, so this also pins the type change down."""
    r1, c1 = decidb_cli.execute(_MIXED.format(obj="norm(new_qty - l_quantity, 0, 100) + 0.001 * SUM(new_qty)"))
    hand = """
        SELECT l_orderkey, l_linenumber, l_quantity, new_qty
        FROM lineitem WHERE l_orderkey <= 3
        DECIDE new_qty(REAL), z(BOOL)
        SUCH THAT SUM(new_qty) = 100 AND ABS(new_qty - l_quantity) <= 100 * z
        MINIMIZE SUM(z) + 0.001 * SUM(new_qty)
    """
    r2, c2 = decidb_cli.execute(hand)
    n1 = sum(1 for d in _devs(r1, c1) if abs(d) > SOLVER)
    n2 = sum(1 for d in _devs(r2, c2) if abs(d) > SOLVER)
    assert n1 == n2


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


def test_norm_scaled_constraint(decidb_cli):
    rows, cols = decidb_cli.execute(_CAPPED.format(cons="2 * norm(new_qty - l_quantity, 1) <= 100"))
    # a slack on DeciDB's rows: no oracle side, so not ORACLE_GAP
    assert 2 * sum(abs(d) for d in _devs(rows, cols)) <= 100 + 1e-4
    hand, hc = decidb_cli.execute(_CAPPED.format(cons="2 * SUM(ABS(new_qty - l_quantity)) <= 100"))

    def obj(r, c):
        nq, lq = c.index("new_qty"), c.index("l_quantity")
        return sum(float(x[nq]) * float(x[lq]) for x in r)

    assert obj(rows, cols) == pytest.approx(obj(hand, hc), abs=QUADRATIC)


def test_norm_offset_constraint(decidb_cli):
    """A constant added to the norm on the left of the comparison."""
    rows, cols = decidb_cli.execute(_CAPPED.format(cons="norm(new_qty - l_quantity, 1) + 5 <= 100"))
    # a slack on DeciDB's rows: no oracle side, so not ORACLE_GAP
    assert sum(abs(d) for d in _devs(rows, cols)) + 5 <= 100 + 1e-4


def test_norm_scaled_l0_constraint(decidb_cli):
    """A scaled L0 count cap: at most three rows may move."""
    rows, cols = decidb_cli.execute(_CAPPED.format(cons="2 * norm(new_qty - l_quantity, 0, 1000) <= 6"))
    assert sum(1 for d in _devs(rows, cols) if abs(d) > L0) <= 3


def test_norm_in_arithmetic_on_highs(decidb_cli_highs):
    """Both backends agree on the composed forms: L1 is an LP, L2 a QP, L0 a MILP."""
    _assert_same_objective(
        decidb_cli_highs,
        "norm(new_qty - l_quantity, 1) + 0.5 * SUM(new_qty)",
        "SUM(ABS(new_qty - l_quantity)) + 0.5 * SUM(new_qty)",
        _l1_plus_linear,
    )
    _assert_same_objective(
        decidb_cli_highs,
        "norm(new_qty - l_quantity, 2) + 0.5 * SUM(new_qty)",
        "SUM(POWER(new_qty - l_quantity, 2)) + 0.5 * SUM(new_qty)",
        lambda r, c: sum(d * d for d in _devs(r, c)) + 0.5 * sum(_qty(r, c)),
    )
    rows, cols = decidb_cli_highs.execute(
        _MIXED.format(obj="norm(new_qty - l_quantity, 0, 100) + 0.001 * SUM(new_qty)")
    )
    assert rows  # solved and returned rows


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
    assert sum(row[1] for row in rows) == pytest.approx(result.objective_value, abs=QUADRATIC)
    assert sum(1 for row in rows if row[1] > SOLVER) <= 2
    # The oracle's rows are interchangeable: each x with its own indicator, one box, one weight.
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{row}"}), tolerance=QUADRATIC)
