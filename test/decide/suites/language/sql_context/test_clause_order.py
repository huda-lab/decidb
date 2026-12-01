"""Tests for the two accepted DECIDE clause orders.

The declaration may sit between ``SELECT`` and ``FROM`` — the paper's order,
Figure 1 — with the constraints and objective after the joins, or the whole
clause may sit in one block after ``WHERE``. Both parse to the same
``PGDecideClause``, so nothing downstream of the parser distinguishes them
(see ``language/functions.md`` → "Two clause orders").

Covers:
  - Split order solves correctly, oracle verified
  - The two orders return the same rows and the same physical plan
  - All three declaration scopes are accepted in the split slot
  - The ``in_decide_clause`` lexer flag is cleared between the slots, so
    ``CASE WHEN`` in an intervening ``JOIN ... ON`` or ``WHERE`` still lexes
    as ordinary SQL
  - Errors: declaring in both slots, a declaration with no ``SUCH THAT``, and
    a ``SUCH THAT`` with no declaration

Cites: guide §1.
"""

import re

from testkit.judge.answer import judge_against_oracle
from testkit.oracle.encodings import group_indices
from testkit.oracle.model import VarType, ObjSense, SolverStatus
from testkit.judge.alignment import by_data, by_template


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalize_plan(text: str) -> str:
    """Strip the echoed query and box-drawing padding from EXPLAIN output.

    Leaves only the operator/attribute words, so two plans that differ solely
    in how the source text wrapped still compare equal.
    """
    body = text[text.find("Physical Plan") :] if "Physical Plan" in text else text
    return " ".join(re.findall(r"[A-Za-z_][A-Za-z_0-9.]*|[<>=+*/-]|\d+", body))


def _judged_selection(oracle_solver, name, data, answers, value, cap, weight=lambda row: 1.0, group=lambda row: 0):
    """Each of ``answers`` (DeciDB's rows and columns) against max SUM(value(row) * x) over a BOOL ``x_i`` per row of
    ``data``, with SUM(weight(row) * x) <= ``cap`` in each class of ``group(row)`` (one class by default). Each data
    row starts with the columns the answers print beside ``x``."""
    oracle_solver.create_model(name)
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    for key, idxs in group_indices(data, group).items():
        oracle_solver.add_constraint({f"x_{i}": float(weight(data[i])) for i in idxs}, "<=", cap, name=f"cap_{key}")
    oracle_solver.set_objective({f"x_{i}": float(value(row)) for i, row in enumerate(data)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    for rows, cols in answers:
        judge_against_oracle(rows, cols, result, by_data(data, ["x"]))


#: The customers of the split-order tests below, as their answers print them, with the balance the objective reads.
_CUSTOMERS = """
    SELECT CAST(c_custkey AS BIGINT), CAST(c_acctbal AS DOUBLE)
    FROM customer WHERE c_custkey <= 60 ORDER BY c_custkey
"""


# ---------------------------------------------------------------------------
# Test 1: The split order solves correctly, oracle verified
# ---------------------------------------------------------------------------


def test_split_order_oracle(decidb_cli, duckdb_conn, oracle_solver):
    """The paper's clause order on a join — declaration before FROM, constraints
    and objective after the join — is verified against an independent model.

    The split order is not merely parsed: it has to reassemble into the same
    clause the single-block order builds, so an oracle on this shape is what
    rules out the declaration reaching the binder detached from its constraints.
    """
    sql = """
        SELECT c.c_custkey, keep
        DECIDE keep(BOOL)
        FROM customer c
        JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND c.c_custkey <= 300
        SUCH THAT SUM(keep) <= 20
        MAXIMIZE SUM(c.c_acctbal * keep)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(c.c_custkey AS BIGINT), CAST(c.c_acctbal AS DOUBLE)
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND c.c_custkey <= 300
        ORDER BY c.c_custkey
    """
    ).fetchall()
    assert len(data) > 20, "fixture must exceed the cardinality cap to bind"

    oracle_solver.create_model("split_clause_order")
    obj = {}
    budget = {}
    for custkey, acctbal in data:
        name = f"keep_{custkey}"
        oracle_solver.add_variable(name, VarType.BINARY)
        obj[name] = acctbal
        budget[name] = 1.0
    oracle_solver.add_constraint(budget, "<=", 20.0, name="count_cap")
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()

    judge_against_oracle(decidb_result, decidb_cols, oracle_result, by_template({"keep": "keep_{c_custkey}"}))


# ---------------------------------------------------------------------------
# Test 2: The two orders agree, row for row
# ---------------------------------------------------------------------------


def test_orders_return_the_same_rows(decidb_cli, duckdb_conn, oracle_solver):
    """One problem written both ways produces one answer.

    The objective is strictly ordered by ``l_extendedprice`` under a quantity
    budget, so the optimum is unique and any difference in how the two orders
    reassembled would show up as a different selection, not an alternate optimum:
    both are judged against one model.
    """
    split = """
        SELECT l_orderkey, l_linenumber, x
        DECIDE x(BOOL)
        FROM lineitem
        WHERE l_orderkey < 200
        SUCH THAT SUM(x * l_quantity) <= 150
        MAXIMIZE SUM(x * l_extendedprice)
    """
    single_block = """
        SELECT l_orderkey, l_linenumber, x
        FROM lineitem
        WHERE l_orderkey < 200
        DECIDE x(BOOL)
        SUCH THAT SUM(x * l_quantity) <= 150
        MAXIMIZE SUM(x * l_extendedprice)
    """
    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT), CAST(l_linenumber AS BIGINT),
               CAST(l_quantity AS DOUBLE), CAST(l_extendedprice AS DOUBLE)
        FROM lineitem WHERE l_orderkey < 200
    """
    ).fetchall()
    answers = [decidb_cli.execute(split), decidb_cli.execute(single_block)]
    _judged_selection(oracle_solver, "orders_same_rows", data, answers, lambda r: r[3], 150.0, weight=lambda r: r[2])


# ---------------------------------------------------------------------------
# Test 3: The two orders produce the same physical plan
# ---------------------------------------------------------------------------


def test_orders_produce_the_same_plan(decidb_cli):
    """Nothing downstream of the parser distinguishes the orders, so the plans
    must match — the strongest available statement of "same clause"."""
    split = """
        SELECT c_custkey, x
        DECIDE x(BOOL)
        FROM customer
        WHERE c_custkey <= 50
        SUCH THAT SUM(x) <= 5 AND x <= 1
        MAXIMIZE SUM(x * c_acctbal)
    """
    single_block = """
        SELECT c_custkey, x
        FROM customer
        WHERE c_custkey <= 50
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 5 AND x <= 1
        MAXIMIZE SUM(x * c_acctbal)
    """
    split_plan = _normalize_plan(decidb_cli.execute_raw(f"EXPLAIN {split}").stdout)
    single_plan = _normalize_plan(decidb_cli.execute_raw(f"EXPLAIN {single_block}").stdout)

    # The plan answers the DECIDE: the solver's DECIDE operator, or a direct solve rule.
    assert "DECIDE" in split_plan or "Direct solve rule" in split_plan
    assert split_plan == single_plan


# ---------------------------------------------------------------------------
# Test 4: All three declaration scopes are accepted in the split slot
# ---------------------------------------------------------------------------


def test_scalar_declaration_in_split_slot(decidb_cli, duckdb_conn, oracle_solver):
    """A query-wide declaration parses in the pre-FROM slot and still yields one
    shared column."""
    rows, cols = decidb_cli.execute(
        """
        SELECT c_custkey, ship, cap
        DECIDE ship(INT), per (): cap(INT)
        FROM customer
        WHERE c_custkey <= 20
        SUCH THAT ship <= cap AND cap <= 4
        MAXIMIZE SUM(ship) - 2 * cap
    """
    )

    # The query-wide cap as one copy per row, every copy equal to the first; the objective reads the first.
    data = duckdb_conn.execute("SELECT CAST(c_custkey AS BIGINT) FROM customer WHERE c_custkey <= 20").fetchall()
    oracle_solver.create_model("scalar_declaration_in_split_slot")
    for i in range(len(data)):
        oracle_solver.add_variable(f"ship_{i}", VarType.INTEGER)
        oracle_solver.add_variable(f"cap_{i}", VarType.INTEGER, ub=4.0)
        oracle_solver.add_constraint({f"ship_{i}": 1.0, f"cap_{i}": -1.0}, "<=", 0.0, name=f"ship_le_cap_{i}")
        if i:
            oracle_solver.add_constraint({f"cap_{i}": 1.0, "cap_0": -1.0}, "=", 0.0, name=f"one_cap_{i}")
    objective = {f"ship_{i}": 1.0 for i in range(len(data))}
    objective["cap_0"] = -2.0
    oracle_solver.set_objective(objective, ObjSense.MAXIMIZE)

    judge_against_oracle(rows, cols, oracle_solver.solve(), by_data(data, ["ship", "cap"]))


def test_keyed_declaration_in_split_slot(decidb_cli, duckdb_conn, oracle_solver):
    """A keyed declaration (`per n:`) parses in the pre-FROM slot and still shares one
    variable per entity across the join's repeated rows."""
    rows, cols = decidb_cli.execute(
        """
        SELECT n.n_nationkey, keep
        DECIDE per n: keep(BOOL)
        FROM customer c
        JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND c.c_custkey <= 200
        SUCH THAT SUM(per n: keep) <= 2
        MAXIMIZE SUM(per n: n.n_nationkey * keep)
    """
    )

    # The keyed `keep` as one copy per row, every copy equal to its nation's first; the nation's reducers read that one.
    data = duckdb_conn.execute(
        """
        SELECT CAST(n.n_nationkey AS BIGINT)
        FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey
        WHERE n.n_regionkey = 0 AND c.c_custkey <= 200
    """
    ).fetchall()
    first = {}
    oracle_solver.create_model("keyed_declaration_in_split_slot")
    for i, (nkey,) in enumerate(data):
        oracle_solver.add_variable(f"keep_{i}", VarType.BINARY)
        if nkey in first:
            oracle_solver.add_constraint(
                {f"keep_{i}": 1.0, f"keep_{first[nkey]}": -1.0}, "=", 0.0, name=f"one_keep_{i}"
            )
        else:
            first[nkey] = i
    oracle_solver.add_constraint({f"keep_{i}": 1.0 for i in first.values()}, "<=", 2.0, name="sum_per_n")
    oracle_solver.set_objective({f"keep_{i}": float(nkey) for nkey, i in first.items()}, ObjSense.MAXIMIZE)

    judge_against_oracle(rows, cols, oracle_solver.solve(), by_data(data, ["keep"]))


# ---------------------------------------------------------------------------
# Test 5: The lexer flag is cleared between the two slots
# ---------------------------------------------------------------------------


def test_case_when_in_join_on_between_slots(decidb_cli, duckdb_conn, oracle_solver):
    """``CASE WHEN`` in a ``JOIN ... ON`` that sits between the two slots must
    lex as ordinary SQL, not as the DECIDE ``when``.

    This is the hazard the split order introduced: the declaration arms the
    DECIDE lexer context, and everything between it and ``SUCH THAT`` is
    plain SQL that must not see it.
    """
    answer = decidb_cli.execute(
        """
        SELECT c.c_custkey, x
        DECIDE x(BOOL)
        FROM customer c
        JOIN nation n
          ON (CASE WHEN c.c_acctbal > 0 THEN c.c_nationkey ELSE -1 END) = n.n_nationkey
        WHERE c.c_custkey <= 100
        SUCH THAT SUM(x) <= 3
        MAXIMIZE SUM(x * c.c_acctbal)
    """
    )
    data = duckdb_conn.execute(
        """
        SELECT CAST(c.c_custkey AS BIGINT), CAST(c.c_acctbal AS DOUBLE)
        FROM customer c
        JOIN nation n ON (CASE WHEN c.c_acctbal > 0 THEN c.c_nationkey ELSE -1 END) = n.n_nationkey
        WHERE c.c_custkey <= 100
    """
    ).fetchall()
    _judged_selection(oracle_solver, "case_when_in_join_on", data, [answer], lambda r: r[1], 3.0)


def test_case_when_in_where_between_slots(decidb_cli, duckdb_conn, oracle_solver):
    """Same hazard, in a ``WHERE`` between the two slots."""
    answer = decidb_cli.execute(
        """
        SELECT c_custkey, x
        DECIDE x(BOOL)
        FROM customer
        WHERE (CASE WHEN c_acctbal > 0 THEN 1 ELSE 0 END) = 1 AND c_custkey <= 100
        SUCH THAT SUM(x) <= 3
        MAXIMIZE SUM(x * c_acctbal)
    """
    )
    data = duckdb_conn.execute(
        """
        SELECT CAST(c_custkey AS BIGINT), CAST(c_acctbal AS DOUBLE)
        FROM customer WHERE (CASE WHEN c_acctbal > 0 THEN 1 ELSE 0 END) = 1 AND c_custkey <= 100
    """
    ).fetchall()
    _judged_selection(oracle_solver, "case_when_in_where", data, [answer], lambda r: r[1], 3.0)


# ---------------------------------------------------------------------------
# Test 6: Malformed splits are parser errors
# ---------------------------------------------------------------------------


class TestClauseOrderErrors:
    """A declaration belongs in one slot or the other, never both or neither."""

    def test_declaration_in_both_slots_rejected(self, decidb_cli):
        """Declaring in both slots is rejected.

        The parser names the duplicate declaration and tells the user to choose
        either the pre-FROM or the trailing slot. This test pins the rejection;
        the parser unit test pins the exact message.
        """
        decidb_cli.assert_error_at(
            """
                SELECT c_custkey, x
                DECIDE x(BOOL)
                FROM customer
                DECIDE x(BOOL)
                SUCH THAT SUM(x) <= 3
                MAXIMIZE SUM(x * c_acctbal)
            """,
            kind="Parser Error",
            at="DECIDE x(BOOL)",
            word="twice",
        )

    def test_split_declaration_without_such_that_rejected(self, decidb_cli):
        """A pre-FROM declaration with no constraints is refused at its DECIDE."""
        decidb_cli.assert_error_at(
            """
                SELECT c_custkey, x
                DECIDE x(BOOL)
                FROM customer WHERE c_custkey <= 10
            """,
            kind="Parser Error",
            at="DECIDE",
        )

    def test_such_that_without_declaration_rejected(self, decidb_cli):
        """Constraints with nothing declared are refused at their SUCH THAT."""
        decidb_cli.assert_error_at(
            """
                SELECT c_custkey
                FROM customer WHERE c_custkey <= 10
                SUCH THAT SUM(c_acctbal) <= 3
                MAXIMIZE SUM(c_acctbal)
            """,
            kind="Parser Error",
            at="SUCH THAT",
        )


# ---------------------------------------------------------------------------
# Test 7: The split order over the remaining source shapes
# ---------------------------------------------------------------------------


def test_split_order_over_subquery_source(decidb_cli, duckdb_conn, oracle_solver):
    """`FROM (SELECT ...) t` with the declaration in the pre-FROM slot.

    The declaration names a source that the parser has not read yet — it sits
    textually before the subquery it scopes over. Entity scoping over a subquery
    regressed once before (`testing/coverage.md#keyed-decisions`), so the
    keyed (`per t:`) form is what is exercised here.
    """
    answer = decidb_cli.execute(
        """
        SELECT t.c_custkey, x
        DECIDE per t: x(BOOL)
        FROM (SELECT c_custkey, c_acctbal FROM customer WHERE c_custkey <= 60) t
        SUCH THAT SUM(x) <= 5
        MAXIMIZE SUM(t.c_acctbal * x)
    """
    )
    # Each row of `t` is one customer, so the keyed x is one decision per row.
    data = duckdb_conn.execute(_CUSTOMERS).fetchall()
    _judged_selection(oracle_solver, "split_order_subquery", data, [answer], lambda r: r[1], 5.0)


def test_split_order_over_cte_source(decidb_cli, duckdb_conn, oracle_solver):
    """Same shape via a `WITH` CTE, where the declaration also precedes its source."""
    answer = decidb_cli.execute(
        """
        WITH cust AS (SELECT c_custkey, c_acctbal FROM customer WHERE c_custkey <= 60)
        SELECT cust.c_custkey, x
        DECIDE x(BOOL)
        FROM cust
        SUCH THAT SUM(x) <= 5
        MAXIMIZE SUM(cust.c_acctbal * x)
    """
    )
    data = duckdb_conn.execute(_CUSTOMERS).fetchall()
    _judged_selection(oracle_solver, "split_order_cte", data, [answer], lambda r: r[1], 5.0)


def test_split_order_three_table_fanout_join(decidb_cli, duckdb_conn, oracle_solver):
    """A three-table fan-out join with the declaration before the whole join list,
    oracle-verified.

    The declaration slot closes before the first `JOIN` is even parsed, so this
    is the widest gap the reassembly has to span.
    """
    sql = """
        SELECT o.o_orderkey, l.l_linenumber, x
        DECIDE x(BOOL)
        FROM customer c
        JOIN orders o ON c.c_custkey = o.o_custkey
        JOIN lineitem l ON o.o_orderkey = l.l_orderkey
        WHERE o.o_orderkey < 200
        SUCH THAT SUM(x * l.l_quantity) <= 100
        MAXIMIZE SUM(x * l.l_extendedprice)
    """
    rows, cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(o.o_orderkey AS BIGINT), CAST(l.l_linenumber AS BIGINT),
               CAST(l.l_quantity AS DOUBLE), CAST(l.l_extendedprice AS DOUBLE)
        FROM customer c
        JOIN orders o ON c.c_custkey = o.o_custkey
        JOIN lineitem l ON o.o_orderkey = l.l_orderkey
        WHERE o.o_orderkey < 200
        ORDER BY o.o_orderkey, l.l_linenumber
    """
    ).fetchall()

    oracle_solver.create_model("split_three_table")
    obj, budget = {}, {}
    for i, (_, _, qty, price) in enumerate(data):
        name = f"x_{i}"
        oracle_solver.add_variable(name, VarType.BINARY)
        obj[name] = price
        budget[name] = qty
    oracle_solver.add_constraint(budget, "<=", 100.0, name="qty_budget")
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    oracle_result = oracle_solver.solve()

    judge_against_oracle(rows, cols, oracle_result, by_data(data, ["x"]))


# ---------------------------------------------------------------------------
# Test 8: The split order composed with `when` and `per`
# ---------------------------------------------------------------------------


def test_split_order_with_when(decidb_cli, duckdb_conn, oracle_solver):
    """`WHEN` lives in the constraints slot, which the split order shares with
    the single-block order — so it should behave identically: both spellings are
    judged against one model."""
    split = """
        SELECT c_custkey, x
        DECIDE x(BOOL)
        FROM customer
        WHERE c_custkey <= 60
        SUCH THAT when (c_acctbal > 0): sum(x) <= 5
        MAXIMIZE SUM(x * c_acctbal)
    """
    single_block = """
        SELECT c_custkey, x
        FROM customer
        WHERE c_custkey <= 60
        DECIDE x(BOOL)
        SUCH THAT when (c_acctbal > 0): sum(x) <= 5
        MAXIMIZE SUM(x * c_acctbal)
    """
    answers = [decidb_cli.execute(split), decidb_cli.execute(single_block)]
    data = duckdb_conn.execute(_CUSTOMERS).fetchall()
    positive = lambda r: 1.0 if r[1] > 0 else 0.0  # noqa: E731
    _judged_selection(oracle_solver, "split_order_when", data, answers, lambda r: r[1], 5.0, weight=positive)


def test_split_order_with_per(decidb_cli, duckdb_conn, oracle_solver):
    """`per` in the split order and in the single-block spelling, both judged against one model."""
    split = """
        SELECT c_custkey, c_nationkey, x
        DECIDE x(BOOL)
        FROM customer
        WHERE c_custkey <= 60
        SUCH THAT per c_nationkey: sum(x) by (c_nationkey) <= 2
        MAXIMIZE SUM(x * c_acctbal)
    """
    single_block = """
        SELECT c_custkey, c_nationkey, x
        FROM customer
        WHERE c_custkey <= 60
        DECIDE x(BOOL)
        SUCH THAT per c_nationkey: sum(x) by (c_nationkey) <= 2
        MAXIMIZE SUM(x * c_acctbal)
    """
    answers = [decidb_cli.execute(split), decidb_cli.execute(single_block)]
    data = duckdb_conn.execute(
        """
        SELECT CAST(c_custkey AS BIGINT), CAST(c_nationkey AS BIGINT), CAST(c_acctbal AS DOUBLE)
        FROM customer WHERE c_custkey <= 60
    """
    ).fetchall()
    _judged_selection(oracle_solver, "split_order_per", data, answers, lambda r: r[2], 2.0, group=lambda r: r[1])


def test_split_order_with_nested_per_objective(decidb_cli, duckdb_conn, oracle_solver):
    """A two-level `per` objective in the split order, judged against a model whose helper `t` is at most every
    nation's total; the single-block spelling must give the same rows."""
    split = """
        SELECT c_custkey, c_nationkey, x
        DECIDE x(BOOL)
        FROM customer
        WHERE c_custkey <= 60
        SUCH THAT SUM(x) <= 6
        MAXIMIZE min(per c_nationkey: sum(x * c_acctbal) by (c_nationkey))
    """
    single_block = """
        SELECT c_custkey, c_nationkey, x
        FROM customer
        WHERE c_custkey <= 60
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 6
        MAXIMIZE min(per c_nationkey: sum(x * c_acctbal) by (c_nationkey))
    """
    split_rows, split_cols = decidb_cli.execute(split)
    single_rows, _ = decidb_cli.execute(single_block)
    assert sorted(split_rows) == sorted(single_rows)

    data = duckdb_conn.execute(
        """
        SELECT CAST(c_custkey AS BIGINT), CAST(c_nationkey AS BIGINT), CAST(c_acctbal AS DOUBLE)
        FROM customer WHERE c_custkey <= 60
    """
    ).fetchall()
    oracle_solver.create_model("split_order_nested_per_objective")
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    oracle_solver.add_variable("t", VarType.CONTINUOUS, lb=float("-inf"))
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i in range(len(data))}, "<=", 6.0, name="count")
    for nation, idxs in group_indices(data, lambda r: r[1]).items():
        total = {f"x_{i}": -data[i][2] for i in idxs}
        oracle_solver.add_constraint({"t": 1.0, **total}, "<=", 0.0, name=f"min_{nation}")
    oracle_solver.set_objective({"t": 1.0}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(split_rows, split_cols, result, by_data(data, ["x"]))


# ---------------------------------------------------------------------------
# Test 9: There are exactly two slots — not three
# ---------------------------------------------------------------------------


def test_declaration_between_from_and_where_rejected(decidb_cli):
    """`FROM ... DECIDE ... WHERE ...` is neither slot and is a parser error.

    The two accepted positions are before `FROM` and after `WHERE`; the gap
    between them is not a third one. Worth pinning because the split order makes
    "somewhere in the middle" a plausible guess.
    """
    decidb_cli.assert_error_at(
        """
            SELECT c_custkey, x
            FROM customer
            DECIDE x(BOOL)
            WHERE c_custkey <= 20
            SUCH THAT SUM(x) <= 3
            MAXIMIZE SUM(x * c_acctbal)
        """,
        kind="Parser Error",
        at="WHERE",
        word="syntax error",
    )
