"""The DECIDE cast boundary and DOUBLE solver ingress.

DuckDB inserts bound casts while reconciling ordinary SQL types. Those internal
wrappers are transparent when they contain decision algebra; the solver model
has one numeric domain, DOUBLE. User-authored ``CAST``, ``TRY_CAST`` and ``::``
over a decision expression are rejected earlier, from the parsed tree, even when
their target is DOUBLE.

Data-only casts remain ordinary DuckDB computations. They are evaluated with
DuckDB semantics before their resulting coefficient or bound is converted once
to DOUBLE for the solver. The oracle cases below cover both sides of that split,
including the documented precision limit beyond ``2^53``.

Covers:
  - test_cast_lid_mixed_placement: reducer (LEFT) beside a scalar subquery
    (RIGHT) under a cast lid -- the shape where descent changes the pass's
    decision, not merely its reach
  - test_cast_lid_negated_reducer: two reducers with their own ``when``, one
    negated, under a cast lid
  - test_bigint_to_double_cast_lid_preserves_sql_semantics: the exactness cliff
    immediately around 2^53
  - explicit decision-cast rejection in constraints and objectives
  - data-cast preservation in bounds and objective coefficients
  - SELECT projection casts, which are ordinary post-solve SQL
"""

import csv
import io

import pytest

from testkit.oracle.model import VarType, ObjSense, SolverStatus
from testkit.judge.alignment import by_data, by_template
from testkit.judge.answer import judge_against_oracle, judge_rows


def _solve_cast_lid_case(decidb_cli, duckdb_conn, value_sql, limit_sql):
    """Return DeciDB's maximum and DuckDB's direct-expression maximum.

    ``x + value <= limit`` binds a cast over the whole additive LHS whenever
    ``value`` and ``limit`` require different comparison types.  The vanilla
    DuckDB query evaluates that written expression for each candidate without
    DECIDE canonicalization, so it is an independent semantic oracle.
    """
    sql = f"""
        SELECT id, value, lim, x
        FROM (VALUES (1, {value_sql}, {limit_sql})) t(id, value, lim)
        DECIDE x(INT)
        SUCH THAT x <= 3 AND x + value <= lim
        MAXIMIZE SUM(x)
    """
    rows, cols = decidb_cli.execute(sql)
    actual = int(rows[0][cols.index("x")])

    expected = duckdb_conn.execute(
        f"""
        SELECT MAX(candidate)
        FROM range(0, 4) candidates(candidate),
             (VALUES ({value_sql}, {limit_sql})) t(value, lim)
        WHERE candidate + value <= lim
    """
    ).fetchone()[0]
    return actual, int(expected)


def _solve_cast_relation_case(decidb_cli, duckdb_conn, value_sql, relation, limit_sql, lo=-6, hi=6):
    sql = f"""
        SELECT id, value, lim, x
        FROM (VALUES (1, {value_sql}, {limit_sql})) t(id, value, lim)
        DECIDE x(INT)
        SUCH THAT x >= {lo} AND x <= {hi} AND x + value {relation} lim
        MAXIMIZE SUM(x)
    """
    rows, cols = decidb_cli.execute(sql)
    actual = int(rows[0][cols.index("x")])
    expected = duckdb_conn.execute(
        f"""
        SELECT MAX(candidate)
        FROM range({lo}, {hi + 1}) candidates(candidate),
             (VALUES ({value_sql}, {limit_sql})) t(value, lim)
        WHERE candidate + value {relation} lim
    """
    ).fetchone()[0]
    assert expected is not None
    return actual, int(expected)


def test_cast_lid_mixed_placement(decidb_cli, duckdb_conn, oracle_solver):
    """``(sum(when q > 25: x)) + (scalar subquery) <= 60``.

    The LHS binds to ``CAST(CAST(sum(x) FILTER ... AS DECIMAL) + CAST(sub AS
    DECIMAL) AS DOUBLE)`` -- one cast lid over a two-term spine whose terms want
    opposite sides. A numeric literal would not exercise this: the parsed-level
    simplifier peels a numeric offset before binding, so it never arrives
    sealed. A subquery survives to the canonicalizer intact.
    """
    sql = """
        SELECT l_orderkey, l_linenumber, l_quantity, x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(INT)
        SUCH THAT x <= 4
          AND (sum(when l_quantity > 25: x))
              + (SELECT MAX(l_quantity) FROM lineitem WHERE l_orderkey = 1) <= 60
        MAXIMIZE SUM(x)
    """
    decidb_rows, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT), CAST(l_linenumber AS BIGINT), CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """
    ).fetchall()
    bound = duckdb_conn.execute(
        """
        SELECT CAST(MAX(l_quantity) AS DOUBLE) FROM lineitem WHERE l_orderkey = 1
    """
    ).fetchone()[0]
    n = len(data)
    assert n > 0
    # The shape is only meaningful if the WHEN filter actually excludes rows.
    assert 0 < sum(1 for row in data if row[2] > 25.0) < n

    oracle_solver.create_model("cast_lid_mixed_placement")
    agg = {}
    obj = {}
    for i in range(n):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=4.0)
        obj[f"x_{i}"] = 1.0
        if data[i][2] > 25.0:
            agg[f"x_{i}"] = 1.0
    oracle_solver.add_constraint(agg, "<=", 60.0 - bound, name="agg")
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL

    judge_against_oracle(decidb_rows, decidb_cols, result, by_data(data, ["x"]))


def test_cast_lid_negated_reducer(decidb_cli, duckdb_conn, oracle_solver):
    """``(sum(when c: x)) - (sum(when c: x * q)) + 2 <= 8`` under a cast lid.

    Every term is decision-bearing here, so placement does not change -- what is
    pinned is that the spine is reached at all, with the subtraction's sign
    carried through to the negated reducer.
    """
    sql = """
        SELECT l_orderkey, l_linenumber, l_quantity, x
        FROM lineitem
        WHERE l_orderkey <= 5
        DECIDE x(INT)
        SUCH THAT x <= 4
          AND (sum(when l_quantity > 25: x))
              - (sum(when l_quantity > 25: x * l_quantity)) + 2 <= 8
        MAXIMIZE SUM(x)
    """
    decidb_rows, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(l_orderkey AS BIGINT), CAST(l_linenumber AS BIGINT), CAST(l_quantity AS DOUBLE)
        FROM lineitem WHERE l_orderkey <= 5
    """
    ).fetchall()
    n = len(data)
    assert n > 0

    oracle_solver.create_model("cast_lid_negated_reducer")
    agg = {}
    obj = {}
    for i in range(n):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=4.0)
        obj[f"x_{i}"] = 1.0
        if data[i][2] > 25.0:
            agg[f"x_{i}"] = 1.0 - data[i][2]
    oracle_solver.add_constraint(agg, "<=", 6.0, name="agg")
    oracle_solver.set_objective(obj, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL

    judge_against_oracle(decidb_rows, decidb_cols, result, by_data(data, ["x"]))


@pytest.mark.parametrize(
    ("value_sql", "limit_sql"),
    [
        pytest.param("1000000::BIGINT", "1000002::DOUBLE", id="small_magnitude"),
        pytest.param(
            "4503599627370495::BIGINT",
            "4503599627370497::DOUBLE",
            id="just_inside_double_domain",
        ),
    ],
)
def test_bigint_to_double_cast_lid_preserves_sql_semantics(decidb_cli, duckdb_conn, value_sql, limit_sql):
    """Implicit ``BIGINT -> DOUBLE`` must agree with SQL inside the model domain.

    DECIDE carries one numeric domain, DOUBLE (see ``language/guide.md`` ->
    Numeric precision), so binder-generated wrappers over decision algebra are
    transparent. Wherever the values involved are representable there -- which is
    everything below ``2^53`` -- the model and direct SQL evaluation must give the
    same answer. The behaviour past
    that boundary is pinned separately by
    ``test_magnitudes_beyond_double_domain_are_a_documented_limit``.
    """
    actual, expected = _solve_cast_lid_case(decidb_cli, duckdb_conn, value_sql, limit_sql)
    assert actual == expected, (
        f"canonicalization changed SQL cast semantics: DeciDB={actual}, " f"direct DuckDB={expected}"
    )


@pytest.mark.parametrize(
    ("value_sql", "limit_sql"),
    [
        pytest.param(
            "2.25::DECIMAL(6,2)",
            "3.25::DECIMAL(8,2)",
            id="exact_decimal_widening",
        ),
        pytest.param(
            "1000003::DECIMAL(18,0)",
            "1000005::DOUBLE",
            id="decimal_to_double_in_domain",
        ),
    ],
)
def test_decimal_mixed_types_match_sql_in_domain(decidb_cli, duckdb_conn, value_sql, limit_sql):
    """DECIMAL widening and DECIMAL -> DOUBLE both agree with SQL in-domain.

    The two cases share the same structural shape, so a divergence points at the
    cast policy rather than at additive placement.
    """
    actual, expected = _solve_cast_lid_case(decidb_cli, duckdb_conn, value_sql, limit_sql)
    assert actual == expected, (
        f"canonicalization changed SQL cast semantics: DeciDB={actual}, " f"direct DuckDB={expected}"
    )


@pytest.mark.parametrize("relation", ["<", "<=", ">", ">=", "=", "<>"])
@pytest.mark.parametrize(
    ("value_sql", "limit_sql"),
    [
        pytest.param("1000000::BIGINT", "1000002::DOUBLE", id="positive"),
        pytest.param("-1000003::BIGINT", "-1000002::DOUBLE", id="negative"),
        pytest.param("1000003.50::DECIMAL(20,2)", "1000005.50::DOUBLE", id="decimal_scale"),
    ],
)
def test_cast_agrees_with_sql_for_every_relation(decidb_cli, duckdb_conn, value_sql, limit_sql, relation):
    """Every relation agrees after internal casts enter the DOUBLE model domain."""
    actual, expected = _solve_cast_relation_case(decidb_cli, duckdb_conn, value_sql, relation, limit_sql)
    assert actual == expected, f"wrong {relation} result for {value_sql}: " f"DeciDB={actual}, direct DuckDB={expected}"


def test_cast_row_varying_bounds(decidb_cli, duckdb_conn):
    rows, cols = decidb_cli.execute(
        """
        SELECT id, value, lim, x
        FROM (VALUES
            (1, 1000000::BIGINT, 1000002::DOUBLE),
            (2, 1000003::BIGINT, 1000005::DOUBLE)
        ) t(id, value, lim)
        DECIDE x(INT)
        SUCH THAT x >= -2 AND x <= 4 AND x + value <= lim
        MAXIMIZE SUM(x)
    """
    )
    ci = {name: i for i, name in enumerate(cols)}
    actual = {int(row[ci["id"]]): int(row[ci["x"]]) for row in rows}
    expected_rows = duckdb_conn.execute(
        """
        SELECT id, MAX(candidate)
        FROM range(-2, 5) c(candidate), (VALUES
            (1, 1000000::BIGINT, 1000002::DOUBLE),
            (2, 1000003::BIGINT, 1000005::DOUBLE)
        ) t(id, value, lim)
        WHERE candidate + value <= lim
        GROUP BY id
    """
    ).fetchall()
    assert actual == dict(expected_rows)


def test_cast_aggregate_per_bounds(decidb_cli, duckdb_conn):
    rows, cols = decidb_cli.execute(
        """
        SELECT id, grp, value, lim, x
        FROM (VALUES
            (1, 'a', 1000000::BIGINT, 2000004::DOUBLE),
            (2, 'a', 1000000::BIGINT, 2000004::DOUBLE),
            (3, 'b', 1000001::BIGINT, 2000007::DOUBLE),
            (4, 'b', 1000001::BIGINT, 2000007::DOUBLE)
        ) t(id, grp, value, lim)
        DECIDE x(INT)
        SUCH THAT x >= 0 AND x <= 3 AND per grp: sum(x + value) by (grp) <= min(lim) by (grp)
        MAXIMIZE SUM(x)
    """
    )
    # The pairs of each group's two rows that DuckDB evaluates the written clause true for.
    feasible = {}
    for grp, value, lim in [
        ("a", 1000000, 2000004.0),
        ("b", 1000001, 2000007.0),
    ]:
        feasible[grp] = {
            (x1, x2)
            for x1 in range(4)
            for x2 in range(4)
            if duckdb_conn.execute(
                "SELECT CAST(?::BIGINT + ?::BIGINT + ?::BIGINT + ?::BIGINT AS DOUBLE) <= ?",
                [x1, value, x2, value, lim],
            ).fetchone()[0]
        }
    judge_rows(
        sorted((dict(zip(cols, row)) for row in rows), key=lambda row: row["id"]),
        {f"x{i}": range(4) for i in range(4)},
        lambda a: (a["x0"], a["x1"]) in feasible["a"] and (a["x2"], a["x3"]) in feasible["b"],
        lambda a: sum(a.values()),
    )


def test_explicit_decision_cast_is_rejected_before_model_build(decidb_cli):
    """A cast around any decision-bearing subtree is unsupported solver algebra."""
    decidb_cli.assert_error_at(
        """
        SELECT id, value, lim, x
        FROM (VALUES (1, 2147483646::BIGINT, 2147483647::INTEGER))
             t(id, value, lim)
        DECIDE x(INT)
        SUCH THAT x >= 0 AND x <= 3
          AND CAST(x + value AS INTEGER) <= lim
        MAXIMIZE SUM(x)
    """,
        kind="Binder Error",
        at="CAST(x + value AS INTEGER)",
    )


def test_decision_free_lossy_cast_uses_duckdb_evaluation(decidb_cli, duckdb_conn, oracle_solver):
    sql_bound = "CAST(1.6 AS INTEGER)"
    rows, cols = decidb_cli.execute(
        f"""
        SELECT x
        FROM (VALUES (1)) t(id)
        DECIDE x(INT)
        SUCH THAT x <= {sql_bound}
        MAXIMIZE SUM(x)
    """
    )
    oracle_solver.create_model("lossy_cast_bound")
    oracle_solver.add_variable(
        "x", VarType.INTEGER, lb=0.0, ub=float(duckdb_conn.execute(f"SELECT {sql_bound}").fetchone()[0])
    )
    oracle_solver.set_objective({"x": 1.0}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_template({"x": "x"}))


@pytest.mark.parametrize("mode_cli", ["decidb_cli_highs", "decidb_cli_gurobi"], indirect=["mode_cli"])
def test_mixed_numeric_equality_keeps_one_diagnostic_clause(mode_cli):
    """A mixed-numeric equality remains one editable user clause."""
    cli = mode_cli
    result = cli.execute_script(
        ".mode csv\n"
        "DIAGNOSE SELECT id, value, lim, x "
        "FROM (VALUES "
        "(1, 9007199254740992::BIGINT, 9007199254740994::DOUBLE)"
        ") t(id, value, lim) "
        "DECIDE x(BOOL) "
        "SUCH THAT x + value = lim "
        "MAXIMIZE SUM(x);\n"
    )
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert rows and {row["state"] for row in rows} == {"infeasible"}
    edits = [row for row in rows if row["suggested_change"] not in ("", "NULL")]
    assert len(edits) == 1, rows
    # Rigid cast-defined-domain rows must never become diagnostic edit subjects.
    assert all("structural" not in row["clause"].lower() for row in rows)


def test_mixed_numeric_highs_and_gurobi_match(decidb_cli_highs, decidb_cli_gurobi, duckdb_conn):
    sql = """
        SELECT id, value, lim, x
        FROM (VALUES
            (1, 1000000::BIGINT, 1000002::DOUBLE),
            (2, 1000003::BIGINT, 1000005::DOUBLE)
        ) t(id, value, lim)
        DECIDE x(INT)
        SUCH THAT x >= -2 AND x <= 4 AND x + value <> lim
        MAXIMIZE SUM(x)
    """
    highs_rows, highs_cols = decidb_cli_highs.execute(sql)
    gurobi_rows, gurobi_cols = decidb_cli_gurobi.execute(sql)

    def decisions(rows, cols):
        ci = {name: i for i, name in enumerate(cols)}
        return sorted((int(row[ci["id"]]), int(row[ci["x"]])) for row in rows)

    expected = duckdb_conn.execute(
        """
        SELECT id, MAX(candidate)
        FROM range(-2, 5) c(candidate), (VALUES
            (1, 1000000::BIGINT, 1000002::DOUBLE),
            (2, 1000003::BIGINT, 1000005::DOUBLE)
        ) t(id, value, lim)
        WHERE candidate + value <> lim
        GROUP BY id ORDER BY id
    """
    ).fetchall()
    assert decisions(highs_rows, highs_cols) == expected
    assert decisions(gurobi_rows, gurobi_cols) == expected


def test_magnitudes_beyond_double_domain_are_a_documented_limit(decidb_cli, duckdb_conn, oracle_solver):
    """Past 2^53 a DECIDE model and row-wise SQL may disagree, by design.

    A solver model is built in DOUBLE -- `solver_input.hpp` hands the backend
    `vector<double>` for every bound and coefficient -- so it carries about 15
    significant digits and nothing finer survives to the solver either way.  Inside
    that domain DECIDE and SQL agree exactly, which every other test in this file
    pins.  Outside it they can differ, because SQL rounds each side of the written
    comparison independently while DECIDE folds the whole bound once.

    This test exists so that limit is a *recorded* property rather than an accident
    nobody notices: it asserts the divergence, not agreement.  If a future change
    makes these match, that is a real improvement -- update this test deliberately,
    do not delete it.  See `language/guide.md` -> Numeric precision.
    """
    sql = """
        SELECT id, x
        FROM (VALUES (1, 9007199254740990::BIGINT)) t(id, value)
        DECIDE x(INT)
        SUCH THAT x >= 0 AND x <= 6 AND x + value <= 9007199254740992::DOUBLE
        MAXIMIZE SUM(x)
    """
    rows, cols = decidb_cli.execute(sql)
    decidb = int(rows[0][cols.index("x")])

    row_wise_sql = duckdb_conn.execute(
        """
        SELECT MAX(candidate)
        FROM range(0, 7) c(candidate)
        WHERE candidate + 9007199254740990::BIGINT <= 9007199254740992::DOUBLE
    """
    ).fetchone()[0]

    # The folded bound in exact arithmetic: 9007199254740992 - 9007199254740990.
    oracle_solver.create_model("folded_bound")
    oracle_solver.add_variable("x_0", VarType.INTEGER, lb=0.0, ub=6.0)
    oracle_solver.add_constraint({"x_0": 1.0}, "<=", float(9007199254740992 - 9007199254740990))
    oracle_solver.set_objective({"x_0": 1.0}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_data([(1,)], ["x"]))
    # Row-wise SQL admits more, because 9007199254740993 rounds down to the limit.
    assert int(row_wise_sql) == 3
    assert decidb != row_wise_sql, (
        "DECIDE and row-wise SQL now agree past 2^53 -- if that is intentional, "
        "update this test and language/guide.md together"
    )


# ValidateDecideNoExplicitDecisionCasts is called once on the constraints and once on the objective, and the three
# spellings are one CastExpression stamped with its location by the parser, whichever clause holds it. So each spelling
# runs once, in a constraint, and the objective call runs once.
@pytest.mark.parametrize(
    ("cast_expression", "location"),
    [
        pytest.param("CAST(x AS DOUBLE)", "constraint", id="cast_constraint"),
        pytest.param("TRY_CAST(x AS DOUBLE)", "constraint", id="try_cast_constraint"),
        pytest.param("x::DOUBLE", "constraint", id="colon_cast_constraint"),
        pytest.param("CAST(x AS DOUBLE)", "objective", id="cast_objective"),
    ],
)
def test_all_explicit_decision_cast_syntax_is_rejected(decidb_cli, cast_expression, location):
    constraint = f"{cast_expression} <= 4" if location == "constraint" else "x <= 4"
    objective = f"SUM({cast_expression})" if location == "objective" else "SUM(x)"
    decidb_cli.assert_error_at(
        f"""
        SELECT id, x
        FROM (VALUES (1)) t(id)
        DECIDE x(INT)
        SUCH THAT x >= 0 AND {constraint}
        MAXIMIZE {objective}
    """,
        kind="Binder Error",
        at=cast_expression,
    )


def test_data_cast_in_objective_is_evaluated_before_double_ingress(decidb_cli, duckdb_conn, oracle_solver):
    """Erasing the INTEGER cast would choose id=2; preserving it chooses id=1."""
    rows, cols = decidb_cli.execute(
        """
        SELECT id, w, penalty, x
        FROM (VALUES (1, 1.6, 10.0), (2, 2.4, 8.0)) t(id, w, penalty)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 1
        MAXIMIZE SUM(x * CAST(w AS INTEGER) * penalty)
    """
    )
    weights = duckdb_conn.execute(
        "SELECT id, CAST(w AS INTEGER) * penalty FROM (VALUES (1, 1.6, 10.0), (2, 2.4, 8.0)) t(id, w, penalty)"
    ).fetchall()
    oracle_solver.create_model("data_cast_in_objective")
    for i, _ in weights:
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    oracle_solver.add_constraint({f"x_{i}": 1.0 for i, _ in weights}, "<=", 1.0)
    oracle_solver.set_objective({f"x_{i}": float(weight) for i, weight in weights}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}))


@pytest.mark.smoke
def test_data_cast_in_constraint_coefficient_is_preserved(decidb_cli, duckdb_conn, oracle_solver):
    """Erasing the INTEGER cast would admit both rows instead of only id=2."""
    rows, cols = decidb_cli.execute(
        """
        SELECT id, w, x
        FROM (VALUES (1, 1.6), (2, 1.4)) t(id, w)
        DECIDE x(BOOL)
        SUCH THAT x * CAST(w AS INTEGER) <= 1.8
        MAXIMIZE SUM(x)
    """
    )
    coefficients = duckdb_conn.execute(
        "SELECT id, CAST(w AS INTEGER) FROM (VALUES (1, 1.6), (2, 1.4)) t(id, w)"
    ).fetchall()
    oracle_solver.create_model("data_cast_in_coefficient")
    for i, coefficient in coefficients:
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
        oracle_solver.add_constraint({f"x_{i}": float(coefficient)}, "<=", 1.8)
    oracle_solver.set_objective({f"x_{i}": 1.0 for i, _ in coefficients}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}))


def test_select_projection_cast_over_solved_decision_is_allowed(decidb_cli, duckdb_conn, oracle_solver):
    """SELECT is post-solve SQL and is intentionally outside the algebra rule."""
    rows, cols = decidb_cli.execute(
        """
        SELECT id, CAST(x AS INTEGER) AS rounded_x
        FROM (VALUES (1)) t(id)
        DECIDE x(REAL)
        SUCH THAT x >= 0 AND x <= 1.5
        MAXIMIZE SUM(x)
    """
    )
    assert cols == ["id", "rounded_x"]
    oracle_solver.create_model("projection_cast")
    oracle_solver.add_variable("x", VarType.CONTINUOUS, lb=0.0, ub=1.5)
    oracle_solver.set_objective({"x": 1.0}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    # The optimum is unique, so the projection is DuckDB's cast of it.
    expected = duckdb_conn.execute("SELECT CAST(?::DOUBLE AS INTEGER)", [result.variable_values["x"]]).fetchone()[0]
    assert int(rows[0][1]) == expected


def test_try_cast_of_data_leaves_a_decision_free_gap_for_a_row_it_cannot_cast(decidb_cli, duckdb_conn, oracle_solver):
    """`TRY_CAST('x' AS INTEGER)` is NULL, and a coefficient that is NULL on a row leaves that row's decision out of the
    reducer: it is bounded by nothing but its box. The coefficients are what DuckDB evaluates them to."""
    data = [(1, "2"), (2, "x"), (3, "4")]
    values = ", ".join(f"({i}, '{w}')" for i, w in data)
    coefficients = dict(
        duckdb_conn.execute(f"SELECT id, TRY_CAST(w AS INTEGER) FROM (VALUES {values}) t(id, w)").fetchall()
    )
    assert coefficients == {1: 2, 2: None, 3: 4}
    rows, cols = decidb_cli.execute(
        f"""
        SELECT id, x FROM (VALUES {values}) t(id, w)
        DECIDE x(INT)
        SUCH THAT x <= 5 AND SUM(TRY_CAST(w AS INTEGER) * x) <= 14
        MAXIMIZE SUM(x)
        ORDER BY id
    """
    )
    oracle_solver.create_model("try_cast_gap")
    for i in coefficients:
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=5.0)
    oracle_solver.add_constraint({f"x_{i}": float(c) for i, c in coefficients.items() if c is not None}, "<=", 14.0)
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in coefficients}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}))


def test_a_bound_that_cannot_be_evaluated_reports_the_conversion(decidb_cli):
    """The bound is not NULL and not a number: its own error is the one the query reports."""
    decidb_cli.assert_error_at(
        """
        SELECT id, x FROM (VALUES (1), (2)) t(id)
        DECIDE x(INT)
        SUCH THAT x <= CAST('abc' AS INTEGER)
        MAXIMIZE SUM(x)
    """,
        kind="Conversion Error",
        at="CAST('abc' AS INTEGER)",
    )
