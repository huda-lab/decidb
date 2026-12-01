"""Tests for relation-qualified reducers, ``agg(D: expr)``.

A qualified reducer contributes one term per tuple identity of the qualified
relation instead of one per join-result row (paper §3.2.2). The join repeats each
``nation`` row once per customer, so an unqualified ``SUM`` over a nation-scoped
decision weights that decision by the nation's customer count; the qualified form
weights it exactly once. Both semantics coexist — the unqualified form is unchanged.

Covers:
  - SUM qualified: oracle verification, and divergence from the unqualified form
  - AVG qualified: denominator is the distinct-identity count, not the row count
  - MIN / MAX qualified
  - Qualified reducer on the constraint side
  - `per` composed with a qualified reducer (de-duplication runs inside the partition)
  - Mixed qualified and unqualified reducers in one objective
  - A scalar decision multiplied by the qualified relation's own data (batch D):
    weighted and de-duplicated the same as an entity-scoped term
  - A foreign column or a row-scoped decision inside the reducer: one value per
    variant of each tuple (D71), as `sum(per n: ...)` reads it (S4)
  - Errors: unknown relation (also in a multi-relation qualifier), a query-wide
    decision standing alone (row-invariant)

Cites: guide §5.3, D71.
"""

import pytest
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle
from testkit.oracle.model import VarType, ObjSense
from testkit.oracle.encodings import emit_hard_inner_max, emit_inner_max, emit_inner_min
from testkit.oracle.tolerance import ORACLE_GAP

# A nation-scoped keepN is the oracle's keepN_<nation key>; a customer-scoped keepC is keepC_<customer key>.
_BY_NATION = by_template({"keepN": "keepN_{n_nationkey}"})
_BY_CUSTOMER = by_template({"keepC": "keepC_{c_custkey}"})

# ---------------------------------------------------------------------------
# Shared data helper
# ---------------------------------------------------------------------------


def _nation_data(duckdb_conn, where="n.n_regionkey = 0"):
    """Per-nation customer count and acctbal total over the join of the nations ``where`` keeps.

    Returns (nation_ids, row_count, acctbal_total). `row_count` differing across
    nations is what makes the row-weighted and identity-weighted optima diverge.
    """
    rows = duckdb_conn.execute(
        f"""
        SELECT CAST(n.n_nationkey AS BIGINT),
               COUNT(*),
               SUM(CAST(c.c_acctbal AS DOUBLE))
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE {where}
        GROUP BY n.n_nationkey
        ORDER BY 1
    """
    ).fetchall()
    nation_ids = [int(r[0]) for r in rows]
    row_count = {int(r[0]): int(r[1]) for r in rows}
    acctbal_total = {int(r[0]): float(r[2]) for r in rows}
    return nation_ids, row_count, acctbal_total


def _selection(result, names):
    """The oracle's 0/1 value of each name, by its key."""
    return {key: round(result.variable_values[name]) for key, name in names.items()}


def _keep_model(oracle_solver, name, nation_ids):
    """A new oracle model with one binary keepN_<n> per nation; returns the names by nation."""
    oracle_solver.create_model(name)
    names = {n: f"keepN_{n}" for n in nation_ids}
    for n in nation_ids:
        oracle_solver.add_variable(names[n], VarType.BINARY)
    return names


def _pick_chain_nation(duckdb_conn, min_customers=15):
    """Smallest-by-customer-count nation (by customer/orders/lineitem chain size)
    with enough customers for a `>= 10` keep-constraint to be meaningful — keeps
    the MIP this test solves comparable in size to the nation-scoped tests above."""
    row = duckdb_conn.execute(
        f"""
        SELECT c.c_nationkey, COUNT(DISTINCT c.c_custkey) n
        FROM customer c
        JOIN orders o ON o.o_custkey = c.c_custkey
        JOIN lineitem l ON l.l_orderkey = o.o_orderkey
        GROUP BY c.c_nationkey
        HAVING COUNT(DISTINCT c.c_custkey) >= {min_customers}
        ORDER BY n LIMIT 1
    """
    ).fetchone()
    assert row is not None, "fixture has no nation with enough customers for this test"
    return int(row[0])


def _customer_order_chain_data(duckdb_conn, nation_key):
    """Per-customer acctbal, distinct order count, and total (order, lineitem) row
    count for one nation's customer/orders/lineitem chain. `order_count` differing
    from `row_count` (which also differs across customers) is what makes the
    composite, single-relation and unqualified qualified reducers diverge: the
    composite scope's tuple identity is (customer, order), so it weights by
    `order_count`; the single-relation scope's is customer alone, weight 1; the
    unqualified form has no identity at all, weight `row_count`."""
    rows = duckdb_conn.execute(
        """
        SELECT c.c_custkey, MAX(c.c_acctbal),
               COUNT(DISTINCT o.o_orderkey), COUNT(*)
        FROM customer c
        JOIN orders o ON o.o_custkey = c.c_custkey
        JOIN lineitem l ON l.l_orderkey = o.o_orderkey
        WHERE c.c_nationkey = ?
        GROUP BY c.c_custkey
        ORDER BY 1
    """,
        [nation_key],
    ).fetchall()
    custkeys = [int(r[0]) for r in rows]
    acctbal = {int(r[0]): float(r[1]) for r in rows}
    order_count = {int(r[0]): int(r[2]) for r in rows}
    row_count = {int(r[0]): int(r[3]) for r in rows}
    return custkeys, acctbal, order_count, row_count


# ---------------------------------------------------------------------------
# Test 2: the qualified and unqualified forms are genuinely different problems
# ---------------------------------------------------------------------------


def test_qualified_and_unqualified_diverge(decidb_cli, duckdb_conn, oracle_solver):
    """Same query, qualifier removed: the unqualified reducer weights each nation by
    its customer count, and each form matches its own oracle."""
    template = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(keepN * c.c_acctbal) >= 700000
        MINIMIZE SUM({reducer})
    """
    nation_ids, row_count, acctbal_total = _nation_data(duckdb_conn)
    assert (
        len(set(row_count.values())) > 1
    ), "fixture must have nations of differing degree for this test to mean anything"

    def solve_oracle(weight, tag):
        names = _keep_model(oracle_solver, f"qualified_divergence_{tag}", nation_ids)
        oracle_solver.add_constraint(
            {names[n]: acctbal_total[n] for n in nation_ids},
            ">=",
            700000.0,
            name="acctbal_floor",
        )
        oracle_solver.set_objective(
            {names[n]: weight(n) for n in nation_ids},
            ObjSense.MINIMIZE,
        )
        return oracle_solver.solve(), names

    qualified, q_cols = decidb_cli.execute(template.format(reducer="per n: (n.n_nationkey + 1) * keepN"))
    unqualified, u_cols = decidb_cli.execute(template.format(reducer="(n.n_nationkey + 1) * keepN"))

    q_oracle, names = solve_oracle(lambda n: float(n + 1), "q")
    u_oracle, _ = solve_oracle(lambda n: float((n + 1) * row_count[n]), "u")
    judge_against_oracle(qualified, q_cols, q_oracle, _BY_NATION)
    judge_against_oracle(unqualified, u_cols, u_oracle, _BY_NATION)

    # The two forms are different optimization problems: on this fixture the unqualified optimum scores worse than the
    # qualified one under the qualified objective. If a data change makes the two coincide the test stops proving
    # anything, so pin it rather than let it pass vacuously -- retune the threshold if this fires.
    u_keep = _selection(u_oracle, names)
    u_under_q = sum((n + 1) * u_keep[n] for n in nation_ids)
    assert (
        u_under_q > q_oracle.objective_value + ORACLE_GAP
    ), "qualified and unqualified reducers have the same optimum; retune the threshold"


# ---------------------------------------------------------------------------
# Test 2b (batch E): a composite qualifier needs a third relation to prove itself
# ---------------------------------------------------------------------------


def test_three_relation_composite_qualifier_differs_from_single_and_unqualified(decidb_cli, duckdb_conn, oracle_solver):
    """`sum(per c,o: ...)` over a customer/orders/lineitem chain. The composite
    qualifier's tuple identity is (customer, order): it collapses only the fan-out
    lineitem (unnamed) contributes, keeping every distinct order a customer has —
    unlike `sum(per c: ...)` (collapses all the way to one term per customer) and the
    unqualified form (one term per join row, i.e. per lineitem). The two-relation
    case above cannot tell these apart; three relations can (batch E1)."""
    nation_key = _pick_chain_nation(duckdb_conn)
    custkeys, acctbal, order_count, row_count = _customer_order_chain_data(duckdb_conn, nation_key)
    assert (
        len(set(order_count.values())) > 1 and len(set(row_count.values())) > 1
    ), "fixture must have customers of differing order/row degree for this test to mean anything"

    template = """
        SELECT c.c_custkey, o.o_orderkey, l.l_linenumber, keepC
        FROM customer c
        JOIN orders o ON o.o_custkey = c.c_custkey
        JOIN lineitem l ON l.l_orderkey = o.o_orderkey
        WHERE c.c_nationkey = {nation_key}
        DECIDE per c: keepC(BOOL)
        SUCH THAT SUM(per c: keepC) >= 10
        MINIMIZE SUM({reducer})
    """

    names = {ck: f"keepC_{ck}" for ck in custkeys}

    def solve_oracle(weight, tag):
        oracle_solver.create_model(f"composite_qualifier_{tag}")
        for ck in custkeys:
            oracle_solver.add_variable(names[ck], VarType.BINARY)
        oracle_solver.add_constraint({names[ck]: 1.0 for ck in custkeys}, ">=", 10.0, name="keep_floor")
        oracle_solver.set_objective({names[ck]: weight(ck) for ck in custkeys}, ObjSense.MINIMIZE)
        return oracle_solver.solve()

    # A customer's objective weight of 1e6 or more is a number of the model the solver is handed.
    large = lambda weight: any(abs(weight(ck)) >= 1e6 for ck in custkeys)  # noqa: E731
    single, single_cols = decidb_cli.execute(
        template.format(nation_key=nation_key, reducer="per c: c.c_acctbal * keepC"),
        expect_number_range=large(lambda ck: acctbal[ck]),
    )
    composite, composite_cols = decidb_cli.execute(
        template.format(nation_key=nation_key, reducer="per c,o: c.c_acctbal * keepC"),
        expect_number_range=large(lambda ck: acctbal[ck] * order_count[ck]),
    )
    unqualified, unqualified_cols = decidb_cli.execute(
        template.format(nation_key=nation_key, reducer="c.c_acctbal * keepC"),
        expect_number_range=large(lambda ck: acctbal[ck] * row_count[ck]),
    )

    single_oracle = solve_oracle(lambda ck: acctbal[ck], "single")
    composite_oracle = solve_oracle(lambda ck: acctbal[ck] * order_count[ck], "composite")
    unqualified_oracle = solve_oracle(lambda ck: acctbal[ck] * row_count[ck], "unqualified")
    judge_against_oracle(single, single_cols, single_oracle, _BY_CUSTOMER)
    judge_against_oracle(composite, composite_cols, composite_oracle, _BY_CUSTOMER)
    judge_against_oracle(unqualified, unqualified_cols, unqualified_oracle, _BY_CUSTOMER)

    # Genuinely three different optimization problems, not just three spellings of
    # the same one. Composite vs. single-relation lands on a different 10-customer
    # set on this fixture; composite vs. unqualified is pinned on the objective
    # value instead — order_count and row_count are correlated enough here that the
    # cheapest-10 argmin can coincide by chance even though the two formulas (weight
    # by distinct orders vs. weight by every lineitem row) are not the same function.
    assert _selection(composite_oracle, names) != _selection(
        single_oracle, names
    ), "composite and single-relation qualifiers have the same optimum; retune the fixture"
    assert (
        abs(composite_oracle.objective_value - unqualified_oracle.objective_value) > 1e-4  # a separation margin
    ), "composite and unqualified objectives coincided; retune the fixture"


# ---------------------------------------------------------------------------
# Test 3: AVG divides by distinct identities, not by rows
# ---------------------------------------------------------------------------


def test_qualified_avg_denominator_is_distinct_entities(decidb_cli, duckdb_conn, oracle_solver):
    """`AVG(per n: cost * keepN)` averages over nations; the unqualified form averages
    over join rows, so the two scale differently."""
    sql = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(keepN * c.c_acctbal) >= 700000
        MINIMIZE AVG(per n: (n.n_nationkey + 1) * keepN)
    """
    result, cols = decidb_cli.execute(sql)

    nation_ids, _, acctbal_total = _nation_data(duckdb_conn)

    names = _keep_model(oracle_solver, "qualified_avg", nation_ids)
    oracle_solver.add_constraint(
        {names[n]: acctbal_total[n] for n in nation_ids},
        ">=",
        700000.0,
        name="acctbal_floor",
    )
    denominator = float(len(nation_ids))
    oracle_solver.set_objective(
        {names[n]: (n + 1) / denominator for n in nation_ids},
        ObjSense.MINIMIZE,
    )
    oracle = oracle_solver.solve()
    judge_against_oracle(result, cols, oracle, _BY_NATION)


# ---------------------------------------------------------------------------
# Test 4: MIN / MAX accept a qualifier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("agg,sense", [("MIN", "MAXIMIZE"), ("MAX", "MINIMIZE")])
def test_qualified_minmax(decidb_cli, duckdb_conn, oracle_solver, agg, sense):
    """MIN/MAX accept a qualifier. De-duplication cannot change an extremum — every
    row of a tuple identity carries the same value, so dropping duplicates only
    removes repeats of a value already present — so one oracle, the extremum over the
    nations, judges both forms.

    Nation 0 is excluded so no identity has a zero coefficient, which would pin MIN
    at 0 and make the comparison vacuous. The coefficient is a bare column rather
    than `n_nationkey + 1` because an additive coefficient inside a MIN/MAX objective
    trips a pre-existing Gurobi load failure — see issues/bugs.md.
    """
    template = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND n.n_nationkey > 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(keepN) >= 1
        {sense} {agg}({reducer})
    """
    qualified = decidb_cli.execute(template.format(sense=sense, agg=agg, reducer="per n: n.n_nationkey * keepN"))
    unqualified = decidb_cli.execute(template.format(sense=sense, agg=agg, reducer="n.n_nationkey * keepN"))

    nation_ids, row_count, _ = _nation_data(duckdb_conn, "n.n_regionkey = 0 AND n.n_nationkey > 0")
    names = _keep_model(oracle_solver, f"qualified_{agg.lower()}", nation_ids)
    oracle_solver.add_constraint({names[n]: float(row_count[n]) for n in nation_ids}, ">=", 1.0, name="keep_floor")
    # The easy direction: the extremum is a helper every member bounds.
    emit = emit_inner_min if agg == "MIN" else emit_inner_max
    extremum = emit(oracle_solver, "extremum", [{names[n]: float(n)} for n in nation_ids], float(max(nation_ids)))
    oracle_solver.set_objective({extremum: 1.0}, ObjSense[sense])
    oracle = oracle_solver.solve()
    judge_against_oracle(*qualified, oracle, _BY_NATION)
    judge_against_oracle(*unqualified, oracle, _BY_NATION)


# ---------------------------------------------------------------------------
# Test 5: qualified reducer on the constraint side
# ---------------------------------------------------------------------------


def test_qualified_reducer_in_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """A budget stated once per nation. Under row semantics the same budget would
    be exceeded by a nation's customer count, so the two forms admit different
    feasible sets."""
    sql = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(per n: (n.n_nationkey + 1) * keepN) <= 20
        MAXIMIZE SUM(keepN * c.c_acctbal)
    """
    result, cols = decidb_cli.execute(sql)

    nation_ids, _, acctbal_total = _nation_data(duckdb_conn)

    # The budget holds with each nation charged exactly once.
    names = _keep_model(oracle_solver, "qualified_constraint", nation_ids)
    oracle_solver.add_constraint(
        {names[n]: float(n + 1) for n in nation_ids},
        "<=",
        20.0,
        name="budget",
    )
    oracle_solver.set_objective(
        {names[n]: acctbal_total[n] for n in nation_ids},
        ObjSense.MAXIMIZE,
    )
    oracle = oracle_solver.solve()

    judge_against_oracle(result, cols, oracle, _BY_NATION)


# ---------------------------------------------------------------------------
# Test 6: `per` partitions first, de-duplication runs inside the partition
# ---------------------------------------------------------------------------


def test_qualified_reducer_with_per(decidb_cli, duckdb_conn, oracle_solver):
    """A per-nation budget stated once per nation. Each `per` class holds exactly one
    nation, so every group's charge is that nation's cost — feasible only for the
    nations under the cap."""
    sql = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT per n.n_nationkey: sum(per n: (n.n_nationkey + 1) * keepN) by (n.n_nationkey) <= 8
        MAXIMIZE SUM(keepN * c.c_acctbal)
    """
    result, cols = decidb_cli.execute(sql)

    nation_ids, _, acctbal_total = _nation_data(duckdb_conn)
    names = _keep_model(oracle_solver, "qualified_per", nation_ids)
    for n in nation_ids:
        oracle_solver.add_constraint({names[n]: float(n + 1)}, "<=", 8.0, name=f"cap_{n}")
    oracle_solver.set_objective({names[n]: acctbal_total[n] for n in nation_ids}, ObjSense.MAXIMIZE)
    oracle = oracle_solver.solve()
    judge_against_oracle(result, cols, oracle, _BY_NATION)


# ---------------------------------------------------------------------------
# Test 7: mixing qualified and unqualified reducers in one objective
# ---------------------------------------------------------------------------


def test_mixed_qualified_and_unqualified_objective(decidb_cli, duckdb_conn, oracle_solver):
    """Only the qualified term de-duplicates; the unqualified term beside it keeps
    row semantics."""
    sql = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(keepN) >= 3
        MINIMIZE SUM(per n: 1000 * keepN) + SUM(keepN * c.c_acctbal)
    """
    result, cols = decidb_cli.execute(sql)

    nation_ids, row_count, acctbal_total = _nation_data(duckdb_conn)

    names = _keep_model(oracle_solver, "qualified_mixed", nation_ids)
    oracle_solver.add_constraint(
        {names[n]: float(row_count[n]) for n in nation_ids},
        ">=",
        3.0,
        name="keep_floor",
    )
    oracle_solver.set_objective(
        {names[n]: 1000.0 + acctbal_total[n] for n in nation_ids},
        ObjSense.MINIMIZE,
    )
    oracle = oracle_solver.solve()
    judge_against_oracle(result, cols, oracle, _BY_NATION)


# ---------------------------------------------------------------------------
# Test 7b: A scalar decision multiplied by the qualified relation's own data
# (batch D). The body is not row-invariant -- `n.n_nationkey` varies per
# nation -- so `SUM(per n: (nationkey+1) * cap)` is legal and means
# `(sum over distinct nations of nationkey+1) * cap`, charged once per nation
# and not once per customer row.
# ---------------------------------------------------------------------------


def test_qualified_reducer_scalar_times_entity_data_is_weighted_and_deduplicated(
    decidb_cli, duckdb_conn, oracle_solver
):
    """D1: `SUM(per n: (nationkey+1) * cap)` charges each nation's weight once, not
    once per customer row -- the qualifier's de-duplication applies to a scalar's
    term exactly as it does to an entity-scoped one."""
    sql = """
        SELECT c.c_custkey, n.n_nationkey, cap
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0
        DECIDE per (): cap(INT)
        SUCH THAT SUM(per n: (n.n_nationkey + 1) * cap) <= 300
        MAXIMIZE cap
    """
    result, cols = decidb_cli.execute(sql)

    nation_ids, row_count, _ = _nation_data(duckdb_conn)
    assert max(row_count.values()) > 1, "fixture must have a nation with more than one customer row for dedup to matter"
    weight_sum = sum(n + 1 for n in nation_ids)  # each nation counted once

    oracle_solver.create_model("qualified_scalar_weighted")
    oracle_solver.add_variable("cap", VarType.INTEGER, lb=0.0)
    oracle_solver.add_constraint({"cap": float(weight_sum)}, "<=", 300.0, name="cap_bound")
    oracle_solver.set_objective({"cap": 1.0}, ObjSense.MAXIMIZE)
    oracle = oracle_solver.solve()
    judge_against_oracle(result, cols, oracle, by_template({"cap": "cap"}))


# ---------------------------------------------------------------------------
# Tests 8-12: rejections
# ---------------------------------------------------------------------------

_REJECT_BASE = """
    SELECT c.c_custkey, n.n_nationkey, keepN
    FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
    WHERE n.n_regionkey = 0
    DECIDE per n: keepN(BOOL){extra_decls}
    SUCH THAT {constraint}
    MINIMIZE {objective}
"""


def test_two_relation_composite_qualifier_equals_unqualified_when_query_has_only_those_two_relations(
    decidb_cli, duckdb_conn, oracle_solver
):
    """`sum(per n,c: ...)` is now legal (batch E). Its composite tuple identity is the
    concatenation of n's and c's own keys — which, in a query joining only n and c,
    *is* the join-result row, so de-duplication is a no-op and the composite form
    is the unqualified form: one oracle, weighting each nation by its customer count,
    judges both. (Batch E1: the paper's own two-relation
    example can't tell a composite scope apart from "no scope" — the two only
    diverge once a third, unnamed relation is in the join and fans out; see
    test_three_relation_composite_qualifier_differs_from_single_and_unqualified.)"""
    template = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(keepN * c.c_acctbal) >= 700000
        MINIMIZE SUM({reducer})
    """
    composite = decidb_cli.execute(template.format(reducer="per n,c: n.n_nationkey * keepN"))
    unqualified = decidb_cli.execute(template.format(reducer="n.n_nationkey * keepN"))

    nation_ids, row_count, acctbal_total = _nation_data(duckdb_conn)
    names = _keep_model(oracle_solver, "composite_two_relations", nation_ids)
    oracle_solver.add_constraint({names[n]: acctbal_total[n] for n in nation_ids}, ">=", 700000.0, name="floor")
    oracle_solver.set_objective({names[n]: float(n * row_count[n]) for n in nation_ids}, ObjSense.MINIMIZE)
    oracle = oracle_solver.solve()
    judge_against_oracle(*composite, oracle, _BY_NATION)
    judge_against_oracle(*unqualified, oracle, _BY_NATION)


def test_unknown_relation_in_multi_relation_qualifier_rejected(decidb_cli):
    """`sum(per n,bogus: ...)`: the same rejection as the single-relation case, pointing at the unresolvable
    relation."""
    decidb_cli.assert_error_at(
        _REJECT_BASE.format(
            extra_decls="", constraint="SUM(keepN) <= 5", objective="SUM(per n,bogus: n.n_nationkey * keepN)"
        ),
        kind="Binder Error",
        at="bogus",
    )


def test_foreign_column_inside_qualified_reducer_is_one_value_per_variant(decidb_cli, duckdb_conn, oracle_solver):
    """D71: a customer's balance varies within a nation, so `SUM(per n: c.c_acctbal * keepN)`
    reads one value per distinct balance of each nation -- `SUM(DISTINCT c_acctbal)`, as
    DuckDB computes it -- as each nation's weight."""
    weights = dict(
        duckdb_conn.execute(
            """
        SELECT CAST(n.n_nationkey AS BIGINT), SUM(DISTINCT CAST(c.c_acctbal AS DOUBLE))
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0
        GROUP BY n.n_nationkey"""
        ).fetchall()
    )
    result = decidb_cli.execute(
        _REJECT_BASE.format(extra_decls="", constraint="SUM(keepN) <= 5", objective="SUM(per n: c.c_acctbal * keepN)")
    )
    nation_ids, row_count, _ = _nation_data(duckdb_conn)
    names = _keep_model(oracle_solver, "qualified_foreign_column", nation_ids)
    oracle_solver.add_constraint({names[n]: float(row_count[n]) for n in nation_ids}, "<=", 5.0, name="keep_cap")
    oracle_solver.set_objective({names[n]: weights[n] for n in nation_ids}, ObjSense.MINIMIZE)
    oracle = oracle_solver.solve()
    judge_against_oracle(*result, oracle, _BY_NATION)


def test_row_scoped_decision_inside_qualified_reducer_is_one_value_per_row(decidb_cli, duckdb_conn, oracle_solver):
    """A row-scoped decision is one instance per joined row, so each row of a nation is a
    variant of its own (D71) and `SUM(per n: ...)` reads what the unqualified form reads:
    one oracle, over every joined row, judges both."""
    query = (
        _REJECT_BASE.replace("keepN\n", "keepN, y\n").format(
            extra_decls=", y(INT)", constraint="y <= 5", objective="{objective}"
        )
        + "ORDER BY c.c_custkey"
    )
    qualified = decidb_cli.execute(query.format(objective="SUM(per n: n.n_nationkey * keepN - y)"))
    unqualified = decidb_cli.execute(query.format(objective="SUM(n.n_nationkey * keepN - y)"))

    nation_ids, row_count, _ = _nation_data(duckdb_conn)
    customers = [
        int(row[0])
        for row in duckdb_conn.execute(
            """
        SELECT c.c_custkey FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey WHERE n.n_regionkey = 0"""
        ).fetchall()
    ]
    names = _keep_model(oracle_solver, "qualified_row_scoped", nation_ids)
    for ck in customers:
        oracle_solver.add_variable(f"y_{ck}", VarType.INTEGER, 0.0, 5.0)
    objective = {names[n]: float(n * row_count[n]) for n in nation_ids}
    objective.update({f"y_{ck}": -1.0 for ck in customers})
    oracle_solver.set_objective(objective, ObjSense.MINIMIZE)
    oracle = oracle_solver.solve()
    align = by_template({"keepN": "keepN_{n_nationkey}", "y": "y_{c_custkey}"})
    judge_against_oracle(*qualified, oracle, align)
    judge_against_oracle(*unqualified, oracle, align)


def test_query_wide_decision_alone_inside_qualified_reducer_rejected(decidb_cli):
    """A query-wide (`per ()`) decision standing *alone* inside a qualified reducer is still
    rejected: the body is row-invariant, so there is nothing for the reducer to
    de-duplicate or sum over (batch D: "row-invariant", not "contains a scalar" --
    a scalar *combined with* the qualified relation's own data is legal instead,
    see test_qualified_reducer_scalar_times_entity_data_is_weighted_and_deduplicated)."""
    decidb_cli.assert_error_at(
        _REJECT_BASE.format(extra_decls=", per (): cap(INT)", constraint="cap <= 5", objective="SUM(per n: cap)"),
        kind="Binder Error",
        at="SUM(per n: cap)",
        word="query-wide decision",
    )


def test_unknown_relation_qualifier_rejected(decidb_cli):
    decidb_cli.assert_error_at(
        _REJECT_BASE.format(
            extra_decls="", constraint="SUM(keepN) <= 5", objective="SUM(per supplier: n.n_nationkey * keepN)"
        ),
        kind="Binder Error",
        at="supplier",
    )


# ---------------------------------------------------------------------------
# Test 9: Hard-direction MIN / MAX with a qualifier
#
# Test 4 covers the easy directions, which become per-row constraints with no
# auxiliaries. The hard directions add a global auxiliary plus one Big-M
# indicator per active row, so the de-duplication mask and the indicator rows
# meet for the first time here.
# ---------------------------------------------------------------------------


def test_qualified_hard_max_objective(decidb_cli, duckdb_conn, oracle_solver):
    """`MAXIMIZE MAX(per n: ...)` — the Big-M direction.

    `done.md` claims MIN/MAX are unaffected by de-duplication because every row
    of an identity carries the same value. That reasoning should survive the
    Big-M encoding too, which is what this checks: one oracle, the extremum over
    the nations, judges the qualified and unqualified forms.
    """
    template = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND n.n_nationkey > 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(per n: keepN) <= 2
        MAXIMIZE MAX({reducer})
    """
    qualified = decidb_cli.execute(template.format(reducer="per n: n.n_nationkey * keepN"))
    unqualified = decidb_cli.execute(template.format(reducer="n.n_nationkey * keepN"))

    nation_ids, _, _ = _nation_data(duckdb_conn, "n.n_regionkey = 0 AND n.n_nationkey > 0")
    names = _keep_model(oracle_solver, "qualified_hard_max", nation_ids)
    oracle_solver.add_constraint({names[n]: 1.0 for n in nation_ids}, "<=", 2.0, name="budget")
    rows = [{names[n]: float(n)} for n in nation_ids]
    extremum = emit_hard_inner_max(oracle_solver, "extremum", rows, float(max(nation_ids)))
    oracle_solver.set_objective({extremum: 1.0}, ObjSense.MAXIMIZE)
    oracle = oracle_solver.solve()
    judge_against_oracle(*qualified, oracle, _BY_NATION)
    judge_against_oracle(*unqualified, oracle, _BY_NATION)


def test_qualified_hard_min_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """`MIN(per n: ...) <= K` — the hard direction on the constraint side: some nation's value is at most 1."""
    sql = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND n.n_nationkey > 0
        DECIDE per n: keepN(BOOL)
        SUCH THAT MIN(per n: n.n_nationkey * keepN) <= 1 AND SUM(per n: keepN) >= 2
        MAXIMIZE SUM(per n: keepN)
    """
    result = decidb_cli.execute(sql)

    nation_ids, _, _ = _nation_data(duckdb_conn, "n.n_regionkey = 0 AND n.n_nationkey > 0")
    names = _keep_model(oracle_solver, "qualified_hard_min", nation_ids)
    for n in nation_ids:
        oracle_solver.add_variable(f"at_{n}", VarType.BINARY)
        oracle_solver.add_indicator_constraint(f"at_{n}", 1, {names[n]: float(n)}, "<=", 1.0, name=f"min_at_{n}")
    oracle_solver.add_constraint({f"at_{n}": 1.0 for n in nation_ids}, ">=", 1.0, name="min_somewhere")
    oracle_solver.add_constraint({names[n]: 1.0 for n in nation_ids}, ">=", 2.0, name="keep_floor")
    oracle_solver.set_objective({names[n]: 1.0 for n in nation_ids}, ObjSense.MAXIMIZE)
    oracle = oracle_solver.solve()
    judge_against_oracle(*result, oracle, _BY_NATION)


# ---------------------------------------------------------------------------
# Test 10: Qualifier composed with a reducer's own `when`
#
# The qualifier mask is ANDed into the same `TermFilterState` slot that
# a reducer's own `when` uses, so these two are the only masks that share a slot.
# ---------------------------------------------------------------------------


def test_qualified_reducer_with_aggregate_local_when_in_objective(decidb_cli, duckdb_conn, oracle_solver):
    """Both masks apply, and the qualifier survives the composition.

    Nations 5 (9 rows) and 14 (2 rows) are chosen so row-weighting inverts the
    ranking: identity weights are 5 and 14, row weights 45 and 28. With a budget
    of one nation, the qualified form must pick 14 and the unqualified 5 — so a
    dropped qualifier is visible in the answer, not just the objective.
    """
    template = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_nationkey IN (5, 14) AND c.c_custkey <= 200
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(per n: keepN) <= 1
        MAXIMIZE when (n.n_nationkey > 1): sum({reducer})
    """
    nation_ids, counts, _ = _nation_data(duckdb_conn, "n.n_nationkey IN (5, 14) AND c.c_custkey <= 200")
    assert 5 * counts[5] > 14 * counts[14], "fixture no longer inverts the ranking; pick different nations"

    qualified = decidb_cli.execute(template.format(reducer="per n: n.n_nationkey * keepN"))
    unqualified = decidb_cli.execute(template.format(reducer="n.n_nationkey * keepN"))

    for answer, weight, tag in ((qualified, lambda n: n, "qualified"), (unqualified, lambda n: n * counts[n], "rows")):
        names = _keep_model(oracle_solver, f"qualified_when_objective_{tag}", nation_ids)
        oracle_solver.add_constraint({names[n]: 1.0 for n in nation_ids}, "<=", 1.0, name="budget")
        oracle_solver.set_objective({names[n]: float(weight(n)) for n in nation_ids}, ObjSense.MAXIMIZE)
        judge_against_oracle(*answer, oracle_solver.solve(), _BY_NATION)


def test_aggregate_local_when_filters_inside_a_qualified_reducer(decidb_cli, oracle_solver):
    """The WHEN mask still excludes rows once the qualifier is in play.

    `n_nationkey < 10` drops nation 14 from the term entirely, so the only
    profitable choice left is nation 5 — the opposite of the previous test's
    answer, driven purely by the local filter.
    """
    result = decidb_cli.execute(
        """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_nationkey IN (5, 14) AND c.c_custkey <= 200
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(per n: keepN) <= 1
        MAXIMIZE when (n.n_nationkey < 10): sum(per n: n.n_nationkey * keepN)
    """
    )
    names = _keep_model(oracle_solver, "qualified_when_filter", [5, 14])
    oracle_solver.add_constraint({names[5]: 1.0, names[14]: 1.0}, "<=", 1.0, name="budget")
    oracle_solver.set_objective({names[5]: 5.0}, ObjSense.MAXIMIZE)
    judge_against_oracle(*result, oracle_solver.solve(), _BY_NATION)


def test_qualified_reducer_with_aggregate_local_when_in_constraint(decidb_cli, oracle_solver):
    """The same composition (WHEN before the comparison) now works on the
    *constraint* side too, matching the objective case above.

    Nation 5 sits outside the WHEN filter (`n_nationkey > 5`), so it never
    counts against the `<= 1` cap and is free to keep; nations 14/15/16 do
    count, and only one of them fits under the cap, so the value-maximizing
    choice (16) is the unique optimum. If the WHEN filter were silently
    dropped (folding back to the old bug, which swallowed it into a whole-
    constraint condition applied to nothing), nation 5 would compete for the
    same budget and get dropped in favor of 16 alone — so nation 5's keep
    value is what distinguishes a correctly scoped WHEN from a broken one.
    """
    result = decidb_cli.execute(
        """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_nationkey IN (5, 14, 15, 16)
        DECIDE per n: keepN(BOOL)
        SUCH THAT sum(when n.n_nationkey > 5 per n: keepN) <= 1
        MAXIMIZE SUM(per n: n.n_nationkey * keepN)
    """
    )
    nation_ids = [5, 14, 15, 16]
    names = _keep_model(oracle_solver, "qualified_when_constraint", nation_ids)
    oracle_solver.add_constraint({names[n]: 1.0 for n in nation_ids if n > 5}, "<=", 1.0, name="budget")
    oracle_solver.set_objective({names[n]: float(n) for n in nation_ids}, ObjSense.MAXIMIZE)
    judge_against_oracle(*result, oracle_solver.solve(), _BY_NATION)


# ---------------------------------------------------------------------------
# Test 11: Composed MIN/MAX keeps the qualifier
# ---------------------------------------------------------------------------


def test_composed_minmax_preserves_the_qualifier(decidb_cli, oracle_solver):
    """Adding `+ MAX(keepN)` to a qualified reducer must not change what the
    qualifier means.

    Same inverting fixture as the WHEN test: with a one-nation budget the
    qualified form picks 14 (identity weights 5 vs 14) and the unqualified form
    would pick 5 (row weights 45 vs 28).

    Regression for the dropped-qualifier bug: `ComposedMinMaxTerm` carried no
    `qualifier_scope_idx`, so the de-duplication mask never reached the composed
    path and the reducer silently reverted to row semantics — answering 5. The
    control is the same query without the composed term, which is what makes a
    failure here a dropped qualifier rather than a different problem.
    """
    template = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_nationkey IN (5, 14) AND c.c_custkey <= 200
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(per n: keepN) <= 1
        MAXIMIZE SUM(per n: n.n_nationkey * keepN){extra}
    """
    for extra in ("", " + MAX(keepN)"):
        result = decidb_cli.execute(template.format(extra=extra))
        names = _keep_model(oracle_solver, f"qualified_composed_objective{'_max' if extra else ''}", [5, 14])
        oracle_solver.add_constraint({names[5]: 1.0, names[14]: 1.0}, "<=", 1.0, name="budget")
        objective = {names[5]: 5.0, names[14]: 14.0}
        if extra:
            # MAX(keepN) pushed up: the hard direction.
            objective[emit_hard_inner_max(oracle_solver, "max", [{names[5]: 1.0}, {names[14]: 1.0}], 1.0)] = 1.0
        oracle_solver.set_objective(objective, ObjSense.MAXIMIZE)
        judge_against_oracle(*result, oracle_solver.solve(), _BY_NATION)


def test_composed_minmax_preserves_the_qualifier_in_a_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """The composed *constraint* path is separate code from the objective path,
    so it needs its own pin.

    Budget 20 against `SUM(per n: nationkey * keepN) + MAX(keepN)`. Under identity
    semantics both nations fit: 5 + 14 + 1 = 20. Under row semantics neither
    does on its own (45 + 1 and 28 + 1 both exceed 20), so a dropped qualifier
    collapses the answer to the empty selection.
    """
    template = """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_nationkey IN (5, 14) AND c.c_custkey <= 200
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM({reducer}) + MAX(keepN) <= 20
        MAXIMIZE SUM(per n: keepN)
    """
    nation_ids, counts, _ = _nation_data(duckdb_conn, "n.n_nationkey IN (5, 14) AND c.c_custkey <= 200")
    forms = (
        ("per n: n.n_nationkey * keepN", lambda n: float(n), "qualified"),
        ("n.n_nationkey * keepN", lambda n: float(n * counts[n]), "rows"),
    )
    for reducer, weight, tag in forms:
        result = decidb_cli.execute(template.format(reducer=reducer))
        names = _keep_model(oracle_solver, f"qualified_composed_constraint_{tag}", nation_ids)
        # MAX(keepN) on the side bounded above: the easy direction.
        extremum = emit_inner_max(oracle_solver, "max", [{names[n]: 1.0} for n in nation_ids], 1.0)
        budget = {names[n]: weight(n) for n in nation_ids}
        oracle_solver.add_constraint({**budget, extremum: 1.0}, "<=", 20.0, name="budget")
        oracle_solver.set_objective({names[n]: 1.0 for n in nation_ids}, ObjSense.MAXIMIZE)
        judge_against_oracle(*result, oracle_solver.solve(), _BY_NATION)


# ---------------------------------------------------------------------------
# Test 13: a qualified reducer as the BOUND, not the model side
# ---------------------------------------------------------------------------


def test_qualified_reducer_as_a_bound(decidb_cli, duckdb_conn, oracle_solver):
    """``SUM(per n: keepN) <= SUM(per n: n_nationkey) / 25`` — the qualifier de-duplicates the
    right-hand side too.

    The right side has always had the machinery (the physical layer runs the same
    ``BuildQualifierKeepMask`` for a right-hand reducer that the left side uses), but
    it was unreachable: the binder's RHS check validated the qualifier wrapper's second
    child — a relation alias — as if it were a value on the bound side, and rejected the
    whole constraint. Reachable since the canonicalization refactor.

    The de-duplication is the whole test. Four distinct nations sum to 50, so the bound
    is 2; the join repeats each nation once per customer, and the row-weighted sum is
    3057, which would make the bound 122 and let every nation be kept.
    """
    result, cols = decidb_cli.execute(
        """
        SELECT c.c_custkey, n.n_nationkey, keepN
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_nationkey IN (5, 14, 15, 16)
        DECIDE per n: keepN(BOOL)
        SUCH THAT SUM(per n: keepN) <= SUM(per n: n.n_nationkey) / 25
        MAXIMIZE SUM(per n: n.n_nationkey * keepN)
    """
    )

    nation_ids = [5, 14, 15, 16]
    distinct_sum, row_weighted = duckdb_conn.execute(
        """
        SELECT (SELECT SUM(n_nationkey) FROM
                  (SELECT DISTINCT n_nationkey FROM nation WHERE n_nationkey IN (5,14,15,16))),
               (SELECT SUM(n.n_nationkey) FROM customer c
                  JOIN nation n ON c.c_nationkey = n.n_nationkey
                  WHERE n.n_nationkey IN (5,14,15,16))
    """
    ).fetchone()
    assert (
        float(distinct_sum) / 25 < float(row_weighted) / 25
    ), "fixture must make de-duplicated and row-weighted bounds differ"

    oracle_solver.create_model("qualified_reducer_as_bound")
    names = {n: f"keepN_{n}" for n in nation_ids}
    for n in nation_ids:
        oracle_solver.add_variable(names[n], VarType.BINARY)
    # Both sides qualified: each nation is charged once, and the bound is the
    # de-duplicated sum.
    oracle_solver.add_constraint(
        {names[n]: 1.0 for n in nation_ids},
        "<=",
        float(distinct_sum) / 25,
        name="entity_cap",
    )
    oracle_solver.set_objective(
        {names[n]: float(n) for n in nation_ids},
        ObjSense.MAXIMIZE,
    )
    oracle = oracle_solver.solve()
    judge_against_oracle(result, cols, oracle, _BY_NATION)
