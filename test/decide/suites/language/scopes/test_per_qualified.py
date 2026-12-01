"""Qualified column references in a `per` key.

A `per` key may name a column with its relation (`per t.col:`), as every other
SQL clause (`SELECT`, `GROUP BY`, `ORDER BY`, `WHERE`) allows. The natural place
to want a qualifier is a JOIN-based DECIDE query, where the user disambiguates
the key column.

The grammar reads a key as an expression list and `makeDecideScope` accepts each
element that is a column or relation name, qualified or not; the binder resolves
it. The same scope rule serves a constraint, a reducer and the objective.

These tests pin down both:
  - Parse acceptance: each qualified form is recognized by the parser.
  - Semantic correctness: the qualifier resolves to the right column,
    so qualified and unqualified keys produce identical solutions for
    equivalent queries.

Cites: guide §6.2.
"""

from testkit.oracle.model import VarType, ObjSense
from testkit.judge.answer import compare_solutions
from testkit.judge.errors import assert_error_output
from testkit.oracle.encodings import group_indices
from testkit.oracle.tolerance import BIG_M, SOLVER

_SUPPLIERS = """
    SELECT CAST(s.s_suppkey AS BIGINT), CAST(s.s_acctbal AS DOUBLE), CAST(s.s_nationkey AS BIGINT)
    FROM supplier s {}
"""


def _judge_nation_capped(decidb_rows, decidb_cols, oracle_solver, data, name, cap, kept=lambda row: True):
    """`when kept per s_nationkey: sum(x) by (s_nationkey) <= cap`, MAXIMIZE SUM(x * s_acctbal), over ``data`` rows
    ``(s_suppkey, s_acctbal, s_nationkey)``: DeciDB's answer against it."""
    oracle_solver.create_model(name)
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    for key, idxs in group_indices(data, lambda r: r[2]).items():
        kept_idxs = [i for i in idxs if kept(data[i])]
        if kept_idxs:
            oracle_solver.add_constraint({f"x_{i}": 1.0 for i in kept_idxs}, "<=", cap, name=f"per_{key}")
    oracle_solver.set_objective({f"x_{i}": data[i][1] for i in range(len(data))}, ObjSense.MAXIMIZE)
    compare_solutions(
        decidb_rows,
        decidb_cols,
        oracle_solver.solve(),
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("s_acctbal")])},
    )


def test_per_single_qualified_column_in_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """`per s.s_nationkey:` in a JOIN-based SUCH THAT constraint.

    Joins supplier × nation and groups by the supplier-side nationkey via
    the table alias. Confirms both parse acceptance and that the qualifier
    resolves to the supplier column (not nation's — they happen to share
    a name across the join key).
    """
    sql = """
        SELECT s.s_suppkey, s.s_acctbal, s.s_nationkey, n.n_name, x
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
        DECIDE x(BOOL)
        SUCH THAT per s.s_nationkey: sum(x) by (s.s_nationkey) <= 3
        MAXIMIZE SUM(x * s_acctbal)
    """
    decidb_rows, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(s.s_suppkey AS BIGINT),
               CAST(s.s_acctbal AS DOUBLE),
               CAST(s.s_nationkey AS BIGINT),
               n.n_name
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
    """
    ).fetchall()
    n = len(data)

    oracle_solver.create_model("per_qualified_constraint")
    for i in range(n):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    for key, idxs in group_indices(data, lambda r: r[2]).items():
        oracle_solver.add_constraint(
            {f"x_{i}": 1.0 for i in idxs},
            "<=",
            3.0,
            name=f"per_{key}",
        )
    oracle_solver.set_objective(
        {f"x_{i}": data[i][1] for i in range(n)},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_rows,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("s_acctbal")])},
    )


def test_per_multi_column_all_qualified(decidb_cli, duckdb_conn, oracle_solver):
    """`per s.s_nationkey, n.n_regionkey:` — qualified composite key.

    A key of several qualified columns must parse and bind like a key of
    one: a regression that handles only the single-column key fails here.
    """
    sql = """
        SELECT s.s_suppkey, s.s_acctbal, s.s_nationkey, n.n_regionkey, x
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
        DECIDE x(BOOL)
        SUCH THAT per s.s_nationkey, n.n_regionkey: sum(x) by (s.s_nationkey, n.n_regionkey) <= 2
        MAXIMIZE SUM(x * s_acctbal)
    """
    decidb_rows, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(s.s_suppkey AS BIGINT),
               CAST(s.s_acctbal AS DOUBLE),
               CAST(s.s_nationkey AS BIGINT),
               CAST(n.n_regionkey AS BIGINT)
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
    """
    ).fetchall()
    n = len(data)

    oracle_solver.create_model("per_qualified_multi")
    for i in range(n):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    for key, idxs in group_indices(data, lambda r: (r[2], r[3])).items():
        oracle_solver.add_constraint(
            {f"x_{i}": 1.0 for i in idxs},
            "<=",
            2.0,
            name=f"per_{key[0]}_{key[1]}",
        )
    oracle_solver.set_objective(
        {f"x_{i}": data[i][1] for i in range(n)},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    compare_solutions(
        decidb_rows,
        decidb_cols,
        result,
        data,
        ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("s_acctbal")])},
    )


def test_per_multi_column_mixed_qualified_and_bare(decidb_cli, duckdb_conn, oracle_solver):
    """`per col, t.col:` and `per t.col, col:` both parse and run.

    Confirms the rule doesn't accidentally require all-or-nothing on the
    qualifier. Uses a simpler same-result-as-bare check instead of a full
    oracle comparison — the semantic correctness is already covered by
    the all-qualified case above; this test guards parse acceptance and
    consistent results across mixed forms.
    """
    bare_sql = """
        SELECT s.s_suppkey, s.s_acctbal, s_nationkey, n_regionkey, x
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
        DECIDE x(BOOL)
        SUCH THAT per s_nationkey, n_regionkey: sum(x) by (s_nationkey, n_regionkey) <= 2
        MAXIMIZE SUM(x * s_acctbal)
    """
    mixed1_sql = bare_sql.replace(
        "per s_nationkey, n_regionkey: sum(x) by (s_nationkey, n_regionkey)",
        "per s.s_nationkey, n_regionkey: sum(x) by (s.s_nationkey, n_regionkey)",
    )
    mixed2_sql = bare_sql.replace(
        "per s_nationkey, n_regionkey: sum(x) by (s_nationkey, n_regionkey)",
        "per s_nationkey, n.n_regionkey: sum(x) by (s_nationkey, n.n_regionkey)",
    )

    bare_rows, bare_cols = decidb_cli.execute(bare_sql)
    mixed1_rows, mixed1_cols = decidb_cli.execute(mixed1_sql)
    mixed2_rows, mixed2_cols = decidb_cli.execute(mixed2_sql)

    # Adding a qualifier to one or both columns is a purely syntactic change;
    # the same selection should fall out of the solver (within the equivalent
    # optimal set — compare objective values, not row-by-row identity, since
    # multiple optima may exist).
    def obj_value(rows):
        # Reconstruct objective from the decision vector and the source data.
        return sum(float(r[1]) for r in rows if r[-1] == 1)

    assert (
        abs(obj_value(bare_rows) - obj_value(mixed1_rows)) < SOLVER
    ), "Mixed-qualifier PER produced a different objective than bare PER"
    assert abs(obj_value(bare_rows) - obj_value(mixed2_rows)) < SOLVER, (
        "Mixed-qualifier PER (other order) produced a different objective " "than bare PER"
    )

    data = duckdb_conn.execute(
        """
        SELECT CAST(s.s_suppkey AS BIGINT), CAST(s.s_acctbal AS DOUBLE),
               CAST(s.s_nationkey AS BIGINT), CAST(n.n_regionkey AS BIGINT)
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
    """
    ).fetchall()
    n = len(data)
    oracle_solver.create_model("per_mixed_qualified")
    for i in range(n):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    for key, idxs in group_indices(data, lambda r: (r[2], r[3])).items():
        oracle_solver.add_constraint({f"x_{i}": 1.0 for i in idxs}, "<=", 2.0, name=f"per_{key[0]}_{key[1]}")
    oracle_solver.set_objective({f"x_{i}": data[i][1] for i in range(n)}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    for rows, cols in ((bare_rows, bare_cols), (mixed1_rows, mixed1_cols), (mixed2_rows, mixed2_cols)):
        compare_solutions(
            rows, cols, result, data, ["x"], coeff_fn=lambda row, c=cols: {"x": float(row[c.index("s_acctbal")])}
        )


def test_per_qualified_equivalent_to_unqualified(decidb_cli, duckdb_conn, oracle_solver):
    """Adding a qualifier to a `per` key must not change semantics — pure syntax.

    Runs the same DECIDE problem twice, differing only in whether the key
    column carries a table qualifier, and compares the resulting objective
    values. Direct regression check that the qualifier propagates through
    the parse → bind → symbolic pipeline as a pure rename, not a different
    column resolution.
    """
    base_sql = """
        SELECT s.s_suppkey, s.s_acctbal, s_nationkey, x
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
        DECIDE x(BOOL)
        SUCH THAT per {per_col}: sum(x) by ({per_col}) <= 3
        MAXIMIZE SUM(x * s_acctbal)
    """
    bare_rows, bare_cols = decidb_cli.execute(base_sql.format(per_col="s_nationkey"))
    qual_rows, qual_cols = decidb_cli.execute(base_sql.format(per_col="s.s_nationkey"))

    obj_bare = sum(float(r[1]) for r in bare_rows if r[-1] == 1)
    obj_qual = sum(float(r[1]) for r in qual_rows if r[-1] == 1)
    assert abs(obj_bare - obj_qual) < SOLVER, (
        f"Qualified PER changed the objective: bare={obj_bare}, " f"qualified={obj_qual}"
    )

    data = duckdb_conn.execute(_SUPPLIERS.format("JOIN nation n ON s.s_nationkey = n.n_nationkey")).fetchall()
    _judge_nation_capped(bare_rows, bare_cols, oracle_solver, data, "per_unqualified_equivalent", 3.0)
    _judge_nation_capped(qual_rows, qual_cols, oracle_solver, data, "per_unqualified_equivalent", 3.0)


def test_per_qualified_with_table_alias(decidb_cli, duckdb_conn, oracle_solver):
    """`FROM supplier AS s` + `per s.s_nationkey:` (alias form).

    The bug-report repro used aliased tables and a qualified key, so this
    test reproduces that exact shape and asserts it both parses and
    returns a result with the right structure.
    """
    sql = """
        SELECT s.s_suppkey, s.s_acctbal, s.s_nationkey, x
        FROM supplier AS s
        DECIDE x(BOOL)
        SUCH THAT per s.s_nationkey: sum(x) by (s.s_nationkey) <= 2
        MAXIMIZE SUM(x * s.s_acctbal)
    """
    rows, cols = decidb_cli.execute(sql)
    assert rows, "Expected at least one result row from qualified-PER alias query"
    assert "x" in cols, f"Expected 'x' in result columns, got {cols}"

    data = duckdb_conn.execute(_SUPPLIERS.format("")).fetchall()
    _judge_nation_capped(rows, cols, oracle_solver, data, "per_qualified_alias", 2.0)


def test_per_with_when_qualified_column(decidb_cli, duckdb_conn, oracle_solver):
    """Combined `when cond per t.col: expr` — a qualified key after a `when`.

    The scope in front reads `when` and `per` together; this pins that a
    qualified key still parses and binds when a condition precedes it.
    """
    sql = """
        SELECT s.s_suppkey, s.s_acctbal, s.s_nationkey, x
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
        DECIDE x(BOOL)
        SUCH THAT when s.s_acctbal > 0 per s.s_nationkey: sum(x) by (s.s_nationkey) <= 3
        MAXIMIZE SUM(x * s.s_acctbal)
    """
    rows, cols = decidb_cli.execute(sql)
    assert rows, "Expected result rows from WHEN+PER+qualifier query"

    data = duckdb_conn.execute(_SUPPLIERS.format("JOIN nation n ON s.s_nationkey = n.n_nationkey")).fetchall()
    _judge_nation_capped(rows, cols, oracle_solver, data, "per_qualified_when", 3.0, kept=lambda r: r[1] > 0)


def test_per_qualified_in_objective(decidb_cli, duckdb_conn, oracle_solver):
    """`per s.s_nationkey:` on the objective side (the two-level form).

    The objective's key sits inside its outer reducer, so it goes through
    the reducer's scope rather than a constraint's. This test confirms that
    path also accepts a qualified column.
    """
    sql = """
        SELECT s.s_suppkey, s.s_acctbal, s.s_nationkey, x
        FROM supplier s JOIN nation n ON s.s_nationkey = n.n_nationkey
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 5
        MAXIMIZE sum(per s.s_nationkey: max(x * s.s_acctbal) by (s.s_nationkey))
    """
    rows, cols = decidb_cli.execute(sql)
    assert rows, "Expected result rows from objective-side qualified PER"

    # Each nation's `max(x * s_acctbal)` is a helper m: at least every member's value, and at most the value of the
    # one member its selector w picks (an indicator, no Big-M).
    data = duckdb_conn.execute(_SUPPLIERS.format("JOIN nation n ON s.s_nationkey = n.n_nationkey")).fetchall()
    n = len(data)
    floor, ceiling = min([0.0] + [r[1] for r in data]), max([0.0] + [r[1] for r in data])
    oracle_solver.create_model("per_qualified_objective")
    for i in range(n):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
        oracle_solver.add_variable(f"w_{i}", VarType.BINARY)
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i in range(n)}, "<=", 5.0, name="sum_x")
    nations = group_indices(data, lambda r: r[2])
    for key, idxs in nations.items():
        m = f"m_{key}"
        oracle_solver.add_variable(m, VarType.CONTINUOUS, lb=floor, ub=ceiling)
        oracle_solver.add_constraint({f"w_{i}": 1.0 for i in idxs}, "=", 1.0, name=f"pick_{key}")
        for i in idxs:
            oracle_solver.add_constraint({m: 1.0, f"x_{i}": -data[i][1]}, ">=", 0.0, name=f"max_ge_{i}")
            oracle_solver.add_indicator_constraint(f"w_{i}", 1, {m: 1.0, f"x_{i}": -data[i][1]}, "<=", 0.0)
    oracle_solver.set_objective({f"m_{key}": 1.0 for key in nations}, ObjSense.MAXIMIZE)

    def objective(decidb_rows, decidb_cols):
        best = {}
        for row in decidb_rows:
            value = float(row[decidb_cols.index("x")]) * float(row[decidb_cols.index("s_acctbal")])
            key = row[decidb_cols.index("s_nationkey")]
            best[key] = max(best.get(key, value), value)
        return sum(best.values())

    # The oracle's integrality tolerance on `x` reaches the objective through TPC-H's money: BIG_M.
    compare_solutions(rows, cols, oracle_solver.solve(), data, ["x"], decidb_objective_fn=objective, tolerance=BIG_M)


def test_per_unknown_qualifier_gives_clean_error(decidb_cli):
    """`per unknown_table.col:` and `by (unknown_table.col)` are refused at bind time with a binder error that names
    the unknown table and offers the query's own relation, `s`, never the DECIDE binding (errors.md: no internal names
    in an error)."""
    sql = """
        SELECT s.s_suppkey, s.s_acctbal, x
        FROM supplier s
        DECIDE x(BOOL)
        SUCH THAT per unknown_table.s_nationkey: sum(x) by (unknown_table.s_nationkey) <= 3
        MAXIMIZE SUM(x * s.s_acctbal)
    """
    result = decidb_cli.execute_raw(sql)
    assert_error_output(
        result, match=r'Binder Error: Referenced table "unknown_table" not found!\nCandidate tables: "s"'
    )
    assert "decide_variables" not in result.stderr + result.stdout
