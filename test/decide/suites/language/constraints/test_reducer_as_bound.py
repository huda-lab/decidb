"""Data-only aggregate RHS in aggregate constraints.

`SUM(x*val) <= SUM(val)` (RHS aggregate over data columns only) is evaluated by the
bound-side rewrite (RewriteRhsAggregates): each data reducer becomes a column holding its value
per group (a side table joined back to the rows), honouring the reducer's own `when`, the constraint's
`when`/`per`, and relation-qualifier de-duplication. These tests pin (a) parity with
the same bound written on the left (`SUM(x*val) - SUM(val) <= 0`), (b) parity with the
scalar-bound equivalent, and (c) `when` / `per` / AVG composition, including
per-group RHS values.

See context/docs/language/functions.md.

Cites: guide §5, guide §5.3, S10.
"""

import pytest

from suites.language.scope_cases import answer, scope_solver  # noqa: F401 -- scope_solver is a fixture
from testkit.oracle.language import CONSTANT, Decision
from testkit.oracle.scoped import Reduce, Scoped, ScopedObjective
from testkit.cases.scoped import ScopedModel
from testkit.oracle.model import ObjSense, VarType
from testkit.oracle.tolerance import ORACLE_GAP


# Deterministic knapsack: 4 unit-weight-10 items, unique optimum in every case.
#   b = per-item budget contribution (SUM over active rows = the bound)
_DATA = """
    WITH k(id, grp, weight, profit, b, w) AS (
        VALUES (1, 0, 10.0, 1.0, 5.0, true),
               (2, 0, 10.0, 2.0, 5.0, false),
               (3, 1, 10.0, 3.0, 5.0, true),
               (4, 1, 10.0, 4.0, 5.0, true)
    )
    SELECT id, x FROM k
    DECIDE x(BOOL)
    SUCH THAT {cons}
    MAXIMIZE SUM(x * profit)
"""


def _selected(decidb_cli, cons):
    rows, cols = decidb_cli.execute(_DATA.format(cons=cons))
    xi, ii = cols.index("x"), cols.index("id")
    return sorted(int(r[ii]) for r in rows if int(round(float(r[xi]))) == 1)


# `_DATA`'s rows and objective, as the oracle reads them.
_ROWS = [
    {"id": 1, "grp": 0, "weight": 10.0, "profit": 1.0, "b": 5.0, "w": True},
    {"id": 2, "grp": 0, "weight": 10.0, "profit": 2.0, "b": 5.0, "w": False},
    {"id": 3, "grp": 1, "weight": 10.0, "profit": 3.0, "b": 5.0, "w": True},
    {"id": 4, "grp": 1, "weight": 10.0, "profit": 4.0, "b": 5.0, "w": True},
]
_BINARY_X = [Decision("x", var_type=VarType.BINARY)]
_MAX_PROFIT = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", lambda r: {"x": r["profit"]}),))
_SUM_WEIGHT = Reduce("sum", lambda r: {"x": r["weight"]})


def _judged(cli, solver, sql, clauses, rows=_ROWS, objective=_MAX_PROFIT):
    """DeciDB's answer to `sql`, read in `id` order, judged by the oracle against its own optimum."""
    model = ScopedModel(rows, _BINARY_X)
    result = answer(cli, f"{sql} ORDER BY id")
    assert model.judge_scoped(result, clauses, objective) == pytest.approx(
        model.solve_scoped(solver, clauses, objective), abs=ORACLE_GAP
    )


def test_rhs_sum_matches_explicit_hoist(decidb_cli, scope_solver):
    """SUM(x*weight) <= SUM(b) is identical to SUM(x*weight) - SUM(b) <= 0."""
    direct = _selected(decidb_cli, "SUM(x * weight) <= SUM(b)")
    hoist = _selected(decidb_cli, "SUM(x * weight) - SUM(b) <= 0")
    assert direct == hoist
    clauses = [Scoped((_SUM_WEIGHT,), "<=", (Reduce("sum", lambda r: {CONSTANT: r["b"]}),))]
    for cons in ("SUM(x * weight) <= SUM(b)", "SUM(x * weight) - SUM(b) <= 0"):
        _judged(decidb_cli, scope_solver, _DATA.format(cons=cons), clauses)


def test_rhs_sum_per_group_bound(decidb_cli, scope_solver):
    """`per` carries a per-group RHS. Here every group's budget is 10 (SUM(b) over
    2 rows), so each group admits exactly one item: the higher-profit one."""
    # grp 0 → id 2 (profit 2 > 1); grp 1 → id 4 (profit 4 > 3).
    cons = "per grp: sum(x * weight) by (grp) <= sum(b) by (grp)"
    assert _selected(decidb_cli, cons) == [2, 4]
    clauses = [
        Scoped(
            (Reduce("sum", lambda r: {"x": r["weight"]}, by=("grp",)),),
            "<=",
            (Reduce("sum", lambda r: {CONSTANT: r["b"]}, by=("grp",)),),
            per=("grp",),
        )
    ]
    _judged(decidb_cli, scope_solver, _DATA.format(cons=cons), clauses)


def test_rhs_avg_matches_scalar(decidb_cli, scope_solver):
    """AVG on both sides shares the group denominator. AVG(x*profit) <= AVG(cap)
    with cap = 2 everywhere reduces to SUM(x*profit) <= 2*N; here it caps the
    average profit-per-row, matching the same bound written on the left."""
    sql = """
        WITH k(id, profit, cap) AS (
            VALUES (1, 4.0, 2.0), (2, 4.0, 2.0), (3, 4.0, 2.0), (4, 4.0, 2.0)
        )
        SELECT id, x FROM k
        DECIDE x(BOOL)
        SUCH THAT {cons}
        MAXIMIZE SUM(x)
    """
    direct, dc = decidb_cli.execute(sql.format(cons="AVG(x * profit) <= AVG(cap)"))
    hoist, hc = decidb_cli.execute(sql.format(cons="AVG(x * profit) - AVG(cap) <= 0"))
    n_direct = sum(int(round(float(r[dc.index("x")]))) for r in direct)
    n_hoist = sum(int(round(float(r[hc.index("x")]))) for r in hoist)
    # AVG(4x) <= 2  ⇒  average of 4x over 4 rows <= 2  ⇒  SUM(x) <= 2.
    assert n_direct == 2
    assert n_direct == n_hoist
    rows = [{"id": i, "profit": 4.0, "cap": 2.0} for i in range(1, 5)]
    clauses = [
        Scoped((Reduce("avg", lambda r: {"x": r["profit"]}),), "<=", (Reduce("avg", lambda r: {CONSTANT: r["cap"]}),))
    ]
    objective = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", lambda r: {"x": 1}),))
    for cons in ("AVG(x * profit) <= AVG(cap)", "AVG(x * profit) - AVG(cap) <= 0"):
        _judged(decidb_cli, scope_solver, sql.format(cons=cons), clauses, rows, objective)


def test_rhs_aggregate_local_when(decidb_cli, scope_solver):
    """A `when` inside a bound-side reducer is the reducer's own: it scopes only that
    reducer's rows, not the whole constraint. In `SUM(x*weight) <= sum(when w: b)`
    the moved term keeps its filter, so the bound is SUM(b) over w-rows (= 15) while
    the LHS still sums all rows."""
    direct = _selected(decidb_cli, "SUM(x * weight) <= sum(when w: b)")
    hoist = _selected(decidb_cli, "SUM(x * weight) - sum(when w: b) <= 0")
    # 10*SUM(x) <= 15 over all rows ⇒ at most one item ⇒ highest profit (id 4).
    assert direct == [4]
    assert direct == hoist
    clauses = [Scoped((_SUM_WEIGHT,), "<=", (Reduce("sum", lambda r: {CONSTANT: r["b"]}, when=lambda r: r["w"]),))]
    for cons in ("SUM(x * weight) <= sum(when w: b)", "SUM(x * weight) - sum(when w: b) <= 0"):
        _judged(decidb_cli, scope_solver, _DATA.format(cons=cons), clauses)


def test_rhs_count_is_group_aware(decidb_cli, scope_solver):
    """COUNT(*) counts the constraint's own rows.

    It used to be folded to the operator's total input cardinality, which was a
    wrong answer as soon as `when` or `per` made the constraint's row set smaller.
    Here COUNT(*) = 4, so `SUM(x) <= COUNT(*)` admits every item. `count(*) by (grp)`
    counts each group's two rows: less one, it admits one item per group, where the
    operator's total would admit all four.
    """
    assert _selected(decidb_cli, "SUM(x) <= COUNT(*)") == [1, 2, 3, 4]
    rows = [
        {"id": 1, "grp": 0, "profit": 1.0},
        {"id": 2, "grp": 0, "profit": 2.0},
        {"id": 3, "grp": 1, "profit": 3.0},
        {"id": 4, "grp": 1, "profit": 4.0},
    ]
    model = ScopedModel(rows, [Decision("x", var_type=VarType.BINARY)])
    clauses = [
        Scoped(
            (Reduce("sum", lambda r: {"x": 1}, by=("grp",)),),
            "<=",
            (Reduce("sum", lambda r: {CONSTANT: 1}, by=("grp",)), lambda r: {CONSTANT: -1}),
            per=("grp",),
        )
    ]
    objective = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", lambda r: {"x": r["profit"]}),))
    result = answer(decidb_cli, _DATA.format(cons="per grp: sum(x) by (grp) <= count(*) by (grp) - 1") + " ORDER BY id")
    assert model.judge_scoped(result, clauses, objective) == pytest.approx(
        model.solve_scoped(scope_solver, clauses, objective), abs=ORACLE_GAP
    )


def test_rhs_avg_mixed_with_other_terms(decidb_cli, scope_solver):
    """`<= 2 * AVG(b)` solves, and keeps AVG's fractional value.

    The bound-side evaluator (RewriteRhsAggregates) hands the value of a reducer over
    data back to the surrounding expression, here `2 * AVG(b)`, which is bound against
    the reducer's type. DecideOptimizer rewrites decision-bearing AVGs to SUM, which
    redeclares the node with SUM's integral type while its value stays fractional, so
    the rewrite skips decision-free aggregates: the node stays a real AVG and the
    round trip is DOUBLE->DOUBLE. A bare `<= AVG(b)` goes through the same path.
    """
    # AVG(b) = 5.0, so the bound is 10 and exactly one weight-10 item fits: the
    # highest-profit one.
    assert _selected(decidb_cli, "SUM(x * weight) <= 2 * AVG(b)") == [4]
    twice_avg_b = Reduce("avg", lambda r: {CONSTANT: r["b"]}, factor=lambda r: 2.0)
    _judged(
        decidb_cli,
        scope_solver,
        _DATA.format(cons="SUM(x * weight) <= 2 * AVG(b)"),
        [Scoped((_SUM_WEIGHT,), "<=", (twice_avg_b,))],
    )

    # Fractional AVG, which is what actually discriminates: AVG(b) = 1.5, so the
    # bound is 3 and three items fit. Truncating AVG to 1 would give a bound of 2
    # and select only two -- the silently wrong answer the old guard was protecting
    # against.
    rows, cols = decidb_cli.execute(
        """
        WITH k(id, profit, b) AS (
            VALUES (1, 1.0, 1.0), (2, 2.0, 1.0), (3, 3.0, 1.0), (4, 4.0, 3.0)
        )
        SELECT id, x FROM k
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 2 * AVG(b)
        MAXIMIZE SUM(x * profit)
    """
    )
    xi, ii = cols.index("x"), cols.index("id")
    picked = sorted(int(r[ii]) for r in rows if int(round(float(r[xi]))) == 1)
    assert picked == [2, 3, 4], f"expected 3 items (bound 2*1.5=3), got {picked}"
    fractional = """
        WITH k(id, profit, b) AS (
            VALUES (1, 1.0, 1.0), (2, 2.0, 1.0), (3, 3.0, 1.0), (4, 4.0, 3.0)
        )
        SELECT id, x FROM k
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 2 * AVG(b)
        MAXIMIZE SUM(x * profit)
    """
    rows = [{"id": 1, "profit": 1.0, "b": 1.0}, {"id": 2, "profit": 2.0, "b": 1.0}]
    rows += [{"id": 3, "profit": 3.0, "b": 1.0}, {"id": 4, "profit": 4.0, "b": 3.0}]
    clauses = [Scoped((Reduce("sum", lambda r: {"x": 1}),), "<=", (twice_avg_b,))]
    _judged(decidb_cli, scope_solver, fractional, clauses, rows)
