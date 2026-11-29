"""`when` condition grammar coverage.

A `when` condition runs to its colon -- inside a reducer (`sum(when c: e)`) and in
front of the objective (`MAXIMIZE when c: ...`) -- so `NOT`, arithmetic and
comparisons need no parentheses there.

This file pins:
  - Parenthesized forms work everywhere (oracle-verified positives).
  - A simple unparenthesized comparison works on objectives and matches its
    parenthesized spelling.

See `context/docs/language/guide.md` §6.
"""

from testkit.oracle.model import VarType, ObjSense
from testkit.judge.answer import compare_solutions
import pytest
from testkit.cases.case import RawCase
from testkit.cases.engine import run


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _run_oracle_test(
    decidb_cli,
    duckdb_conn,
    oracle_solver,
    *,
    test_id,
    decide_sql,
    data_sql,
    build_oracle,
    decidb_obj_fn,
):
    """Boilerplate: execute DeciDB, build oracle, compare.

    Mirrors `suites.language.reducers.test_inner_when._run_constraint_test`. Inlined here
    rather than imported to avoid cross-test-file coupling.
    """
    rows, cols = decidb_cli.execute(decide_sql)

    data = duckdb_conn.execute(data_sql).fetchall()

    oracle_solver.create_model(test_id)
    build_oracle(oracle_solver, data, cols, rows)
    result = oracle_solver.solve()

    compare_solutions(
        rows,
        cols,
        result,
        data,
        ["x"],
        decidb_objective_fn=decidb_obj_fn,
    )


# ===========================================================================
# Positive: parenthesized WHEN conditions on CONSTRAINTS
# ===========================================================================


def test_when_paren_not_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """`sum(when (NOT w): ...)` — parenthesized NOT in a constraint.

    Picks `val` only on rows where `w` is false. With val=[10,5,7] and
    w=[T,F,F], constraint `5 x_1 + 7 x_2 <= 8` admits {x_1, x_2} but not
    both. Maximizer picks x_0=1 (unconstrained) and x_2=1 → obj=17.
    """
    data_sql = """
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE), CAST(w AS BOOLEAN)
        FROM (VALUES (1, 10.0, true),
                     (2,  5.0, false),
                     (3,  7.0, false)) t(id, val, w)
    """
    decide_sql = """
        SELECT id, val, w, x FROM (
            VALUES (1, 10.0, true),
                   (2,  5.0, false),
                   (3,  7.0, false)
        ) t(id, val, w)
        DECIDE x(BOOL)
        SUCH THAT sum(when (NOT w): x * val) <= 8
        MAXIMIZE SUM(x * val)
    """

    def build(oracle, data, cols, rows):
        n = len(data)
        vnames = [f"x_{i}" for i in range(n)]
        for v in vnames:
            oracle.add_variable(v, VarType.BINARY)
        coeffs = {vnames[i]: data[i][1] for i in range(n) if not data[i][2]}
        oracle.add_constraint(coeffs, "<=", 8.0, name="when_not")
        oracle.set_objective(
            {vnames[i]: data[i][1] for i in range(n)},
            ObjSense.MAXIMIZE,
        )

    def decidb_obj(rs, cs):
        xi = cs.index("x")
        vi = cs.index("val")
        return sum(float(r[xi]) * float(r[vi]) for r in rs)

    _run_oracle_test(
        decidb_cli,
        duckdb_conn,
        oracle_solver,
        test_id="when_paren_not_constraint",
        decide_sql=decide_sql,
        data_sql=data_sql,
        build_oracle=build,
        decidb_obj_fn=decidb_obj,
    )


def test_when_paren_eq_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """`sum(when (tier = 'high'): ...)` — parenthesized comparison in a constraint.

    val=[10,5,7], tier=[high,low,high]. Constraint `10 x_0 + 7 x_2 <= 8`:
    x_0 must be 0 (10>8); x_2 may be 1 (7<=8). x_1 unconstrained →
    optimum picks x_1=1, x_2=1 → obj = 12.
    """
    data_sql = """
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE), CAST(tier AS VARCHAR)
        FROM (VALUES (1, 10.0, 'high'),
                     (2,  5.0, 'low'),
                     (3,  7.0, 'high')) t(id, val, tier)
    """
    decide_sql = """
        SELECT id, val, tier, x FROM (
            VALUES (1, 10.0, 'high'),
                   (2,  5.0, 'low'),
                   (3,  7.0, 'high')
        ) t(id, val, tier)
        DECIDE x(BOOL)
        SUCH THAT sum(when (tier = 'high'): x * val) <= 8
        MAXIMIZE SUM(x * val)
    """

    def build(oracle, data, cols, rows):
        n = len(data)
        vnames = [f"x_{i}" for i in range(n)]
        for v in vnames:
            oracle.add_variable(v, VarType.BINARY)
        coeffs = {vnames[i]: data[i][1] for i in range(n) if data[i][2] == "high"}
        oracle.add_constraint(coeffs, "<=", 8.0, name="when_eq")
        oracle.set_objective(
            {vnames[i]: data[i][1] for i in range(n)},
            ObjSense.MAXIMIZE,
        )

    def decidb_obj(rs, cs):
        xi = cs.index("x")
        vi = cs.index("val")
        return sum(float(r[xi]) * float(r[vi]) for r in rs)

    _run_oracle_test(
        decidb_cli,
        duckdb_conn,
        oracle_solver,
        test_id="when_paren_eq_constraint",
        decide_sql=decide_sql,
        data_sql=data_sql,
        build_oracle=build,
        decidb_obj_fn=decidb_obj,
    )


def test_when_paren_arith_constraint(decidb_cli, duckdb_conn, oracle_solver):
    """`sum(when (a + b > 5): ...)` — parenthesized arithmetic+comparison in a constraint.

    val=[10,5,7], (a+b)=[6,2,6]. Same shape as the eq test: rows 0,2 enter
    the constraint, row 1 is free. Optimum: x=[0,1,1] → obj=12.
    """
    data_sql = """
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE),
               CAST(a AS BIGINT), CAST(b AS BIGINT)
        FROM (VALUES (1, 10.0, 2, 4),
                     (2,  5.0, 1, 1),
                     (3,  7.0, 3, 3)) t(id, val, a, b)
    """
    decide_sql = """
        SELECT id, val, a, b, x FROM (
            VALUES (1, 10.0, 2, 4),
                   (2,  5.0, 1, 1),
                   (3,  7.0, 3, 3)
        ) t(id, val, a, b)
        DECIDE x(BOOL)
        SUCH THAT sum(when (a + b > 5): x * val) <= 8
        MAXIMIZE SUM(x * val)
    """

    def build(oracle, data, cols, rows):
        n = len(data)
        vnames = [f"x_{i}" for i in range(n)]
        for v in vnames:
            oracle.add_variable(v, VarType.BINARY)
        coeffs = {vnames[i]: data[i][1] for i in range(n) if (data[i][2] + data[i][3]) > 5}
        oracle.add_constraint(coeffs, "<=", 8.0, name="when_arith")
        oracle.set_objective(
            {vnames[i]: data[i][1] for i in range(n)},
            ObjSense.MAXIMIZE,
        )

    def decidb_obj(rs, cs):
        xi = cs.index("x")
        vi = cs.index("val")
        return sum(float(r[xi]) * float(r[vi]) for r in rs)

    _run_oracle_test(
        decidb_cli,
        duckdb_conn,
        oracle_solver,
        test_id="when_paren_arith_constraint",
        decide_sql=decide_sql,
        data_sql=data_sql,
        build_oracle=build,
        decidb_obj_fn=decidb_obj,
    )


# ===========================================================================
# Positive: parenthesized WHEN conditions on OBJECTIVES
# ===========================================================================


def test_when_paren_not_objective(decidb_cli, duckdb_conn, oracle_solver):
    """`MAXIMIZE when (NOT w): ...` — parenthesized NOT on the objective.

    SUCH THAT SUM(x) <= 1 forces a single pick. Objective sums val on
    rows where w is false. Optimum: x_2=1 → obj=7 (vs 5 for x_1, 0 for x_0).
    """
    data_sql = """
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE), CAST(w AS BOOLEAN)
        FROM (VALUES (1, 10.0, true),
                     (2,  5.0, false),
                     (3,  7.0, false)) t(id, val, w)
    """
    decide_sql = """
        SELECT id, val, w, x FROM (
            VALUES (1, 10.0, true),
                   (2,  5.0, false),
                   (3,  7.0, false)
        ) t(id, val, w)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 1
        MAXIMIZE when (NOT w): sum(x * val)
    """

    def build(oracle, data, cols, rows):
        n = len(data)
        vnames = [f"x_{i}" for i in range(n)]
        for v in vnames:
            oracle.add_variable(v, VarType.BINARY)
        oracle.add_constraint(
            {v: 1.0 for v in vnames},
            "<=",
            1.0,
            name="pick_one",
        )
        obj = {vnames[i]: data[i][1] for i in range(n) if not data[i][2]}
        oracle.set_objective(obj, ObjSense.MAXIMIZE)

    def decidb_obj(rs, cs):
        xi = cs.index("x")
        vi = cs.index("val")
        wi = cs.index("w")
        return sum(float(r[xi]) * float(r[vi]) for r in rs if not r[wi])

    _run_oracle_test(
        decidb_cli,
        duckdb_conn,
        oracle_solver,
        test_id="when_paren_not_objective",
        decide_sql=decide_sql,
        data_sql=data_sql,
        build_oracle=build,
        decidb_obj_fn=decidb_obj,
    )


def test_when_paren_eq_objective(decidb_cli, duckdb_conn, oracle_solver):
    """`MAXIMIZE when (tier = 'high'): ...` — parenthesized comparison on the objective.

    The unparenthesized equivalent is checked separately so this grammar path
    cannot silently regress to a parsed-tree reassociator.
    """
    data_sql = """
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE), CAST(tier AS VARCHAR)
        FROM (VALUES (1, 10.0, 'high'),
                     (2,  5.0, 'low'),
                     (3,  7.0, 'high')) t(id, val, tier)
    """
    decide_sql = """
        SELECT id, val, tier, x FROM (
            VALUES (1, 10.0, 'high'),
                   (2,  5.0, 'low'),
                   (3,  7.0, 'high')
        ) t(id, val, tier)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 1
        MAXIMIZE when (tier = 'high'): sum(x * val)
    """

    def build(oracle, data, cols, rows):
        n = len(data)
        vnames = [f"x_{i}" for i in range(n)]
        for v in vnames:
            oracle.add_variable(v, VarType.BINARY)
        oracle.add_constraint(
            {v: 1.0 for v in vnames},
            "<=",
            1.0,
            name="pick_one",
        )
        obj = {vnames[i]: data[i][1] for i in range(n) if data[i][2] == "high"}
        oracle.set_objective(obj, ObjSense.MAXIMIZE)

    def decidb_obj(rs, cs):
        xi = cs.index("x")
        vi = cs.index("val")
        ti = cs.index("tier")
        return sum(float(r[xi]) * float(r[vi]) for r in rs if r[ti] == "high")

    _run_oracle_test(
        decidb_cli,
        duckdb_conn,
        oracle_solver,
        test_id="when_paren_eq_objective",
        decide_sql=decide_sql,
        data_sql=data_sql,
        build_oracle=build,
        decidb_obj_fn=decidb_obj,
    )


def test_when_unparen_eq_objective_matches_parenthesized(decidb_cli):
    """A simple objective comparison belongs inside WHEN without a repair pass."""
    template = """
        SELECT id, val, tier, x FROM (
            VALUES (1, 10.0, 'high'),
                   (2,  5.0, 'low'),
                   (3,  7.0, 'high')
        ) t(id, val, tier)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 1
        MAXIMIZE when {condition}: sum(x * val)
    """
    unparenthesized = decidb_cli.execute(template.format(condition="tier = 'high'"))
    parenthesized = decidb_cli.execute(template.format(condition="(tier = 'high')"))
    assert unparenthesized == parenthesized


def test_when_paren_arith_objective(decidb_cli, duckdb_conn, oracle_solver):
    """`MAXIMIZE when (a + b > 5): ...` — parenthesized arithmetic+comparison on the objective."""
    data_sql = """
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE),
               CAST(a AS BIGINT), CAST(b AS BIGINT)
        FROM (VALUES (1, 10.0, 2, 4),
                     (2,  5.0, 1, 1),
                     (3,  7.0, 3, 3)) t(id, val, a, b)
    """
    decide_sql = """
        SELECT id, val, a, b, x FROM (
            VALUES (1, 10.0, 2, 4),
                   (2,  5.0, 1, 1),
                   (3,  7.0, 3, 3)
        ) t(id, val, a, b)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 1
        MAXIMIZE when (a + b > 5): sum(x * val)
    """

    def build(oracle, data, cols, rows):
        n = len(data)
        vnames = [f"x_{i}" for i in range(n)]
        for v in vnames:
            oracle.add_variable(v, VarType.BINARY)
        oracle.add_constraint(
            {v: 1.0 for v in vnames},
            "<=",
            1.0,
            name="pick_one",
        )
        obj = {vnames[i]: data[i][1] for i in range(n) if (data[i][2] + data[i][3]) > 5}
        oracle.set_objective(obj, ObjSense.MAXIMIZE)

    def decidb_obj(rs, cs):
        xi = cs.index("x")
        vi = cs.index("val")
        ai = cs.index("a")
        bi = cs.index("b")
        return sum(float(r[xi]) * float(r[vi]) for r in rs if (int(r[ai]) + int(r[bi])) > 5)

    _run_oracle_test(
        decidb_cli,
        duckdb_conn,
        oracle_solver,
        test_id="when_paren_arith_objective",
        decide_sql=decide_sql,
        data_sql=data_sql,
        build_oracle=build,
        decidb_obj_fn=decidb_obj,
    )


def _model_when_paren_not_constraint(oracle, data):
    n = len(data)
    vnames = [f"x_{i}" for i in range(n)]
    for v in vnames:
        oracle.add_variable(v, VarType.BINARY)
    coeffs = {vnames[i]: data[i][1] for i in range(n) if not data[i][2]}
    oracle.add_constraint(coeffs, "<=", 8.0, name="when_not")
    oracle.set_objective(
        {vnames[i]: data[i][1] for i in range(n)},
        ObjSense.MAXIMIZE,
    )


def _total_when_paren_not_constraint(rs, cs):
    xi = cs.index("x")
    vi = cs.index("val")
    return sum(float(r[xi]) * float(r[vi]) for r in rs)


def _model_when_paren_eq_constraint(oracle, data):
    n = len(data)
    vnames = [f"x_{i}" for i in range(n)]
    for v in vnames:
        oracle.add_variable(v, VarType.BINARY)
    coeffs = {vnames[i]: data[i][1] for i in range(n) if data[i][2] == "high"}
    oracle.add_constraint(coeffs, "<=", 8.0, name="when_eq")
    oracle.set_objective(
        {vnames[i]: data[i][1] for i in range(n)},
        ObjSense.MAXIMIZE,
    )


def _total_when_paren_eq_constraint(rs, cs):
    xi = cs.index("x")
    vi = cs.index("val")
    return sum(float(r[xi]) * float(r[vi]) for r in rs)


def _model_when_paren_arith_constraint(oracle, data):
    n = len(data)
    vnames = [f"x_{i}" for i in range(n)]
    for v in vnames:
        oracle.add_variable(v, VarType.BINARY)
    coeffs = {vnames[i]: data[i][1] for i in range(n) if (data[i][2] + data[i][3]) > 5}
    oracle.add_constraint(coeffs, "<=", 8.0, name="when_arith")
    oracle.set_objective(
        {vnames[i]: data[i][1] for i in range(n)},
        ObjSense.MAXIMIZE,
    )


def _total_when_paren_arith_constraint(rs, cs):
    xi = cs.index("x")
    vi = cs.index("val")
    return sum(float(r[xi]) * float(r[vi]) for r in rs)


def _model_when_paren_not_objective(oracle, data):
    n = len(data)
    vnames = [f"x_{i}" for i in range(n)]
    for v in vnames:
        oracle.add_variable(v, VarType.BINARY)
    oracle.add_constraint(
        {v: 1.0 for v in vnames},
        "<=",
        1.0,
        name="pick_one",
    )
    obj = {vnames[i]: data[i][1] for i in range(n) if not data[i][2]}
    oracle.set_objective(obj, ObjSense.MAXIMIZE)


def _total_when_paren_not_objective(rs, cs):
    xi = cs.index("x")
    vi = cs.index("val")
    wi = cs.index("w")
    return sum(float(r[xi]) * float(r[vi]) for r in rs if not r[wi])


def _model_when_paren_eq_objective(oracle, data):
    n = len(data)
    vnames = [f"x_{i}" for i in range(n)]
    for v in vnames:
        oracle.add_variable(v, VarType.BINARY)
    oracle.add_constraint(
        {v: 1.0 for v in vnames},
        "<=",
        1.0,
        name="pick_one",
    )
    obj = {vnames[i]: data[i][1] for i in range(n) if data[i][2] == "high"}
    oracle.set_objective(obj, ObjSense.MAXIMIZE)


def _total_when_paren_eq_objective(rs, cs):
    xi = cs.index("x")
    vi = cs.index("val")
    ti = cs.index("tier")
    return sum(float(r[xi]) * float(r[vi]) for r in rs if r[ti] == "high")


def _model_when_paren_arith_objective(oracle, data):
    n = len(data)
    vnames = [f"x_{i}" for i in range(n)]
    for v in vnames:
        oracle.add_variable(v, VarType.BINARY)
    oracle.add_constraint(
        {v: 1.0 for v in vnames},
        "<=",
        1.0,
        name="pick_one",
    )
    obj = {vnames[i]: data[i][1] for i in range(n) if (data[i][2] + data[i][3]) > 5}
    oracle.set_objective(obj, ObjSense.MAXIMIZE)


def _total_when_paren_arith_objective(rs, cs):
    xi = cs.index("x")
    vi = cs.index("val")
    ai = cs.index("a")
    bi = cs.index("b")
    return sum(float(r[xi]) * float(r[vi]) for r in rs if (int(r[ai]) + int(r[bi])) > 5)


CASES = [
    # ===========================================================================
    # Positive: parenthesized WHEN conditions on CONSTRAINTS
    # ===========================================================================
    # `sum(when (NOT w): ...)` — parenthesized NOT in a constraint.
    #
    # Picks `val` only on rows where `w` is false. With val=[10,5,7] and
    # w=[T,F,F], constraint `5 x_1 + 7 x_2 <= 8` admits {x_1, x_2} but not
    # both. Maximizer picks x_0=1 (unconstrained) and x_2=1 → obj=17.
    RawCase(
        "test_when_paren_not_constraint",
        sql="""
        SELECT id, val, w, x FROM (
            VALUES (1, 10.0, true),
                   (2,  5.0, false),
                   (3,  7.0, false)
        ) t(id, val, w)
        DECIDE x(BOOL)
        SUCH THAT sum(when (NOT w): x * val) <= 8
        MAXIMIZE SUM(x * val)
    """,
        data_sql="""
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE), CAST(w AS BOOLEAN)
        FROM (VALUES (1, 10.0, true),
                     (2,  5.0, false),
                     (3,  7.0, false)) t(id, val, w)
    """,
        label="when_paren_not_constraint",
        model=_model_when_paren_not_constraint,
        total=_total_when_paren_not_constraint,
    ),
    # `sum(when (tier = 'high'): ...)` — parenthesized comparison in a constraint.
    #
    # val=[10,5,7], tier=[high,low,high]. Constraint `10 x_0 + 7 x_2 <= 8`:
    # x_0 must be 0 (10>8); x_2 may be 1 (7<=8). x_1 unconstrained →
    # optimum picks x_1=1, x_2=1 → obj = 12.
    RawCase(
        "test_when_paren_eq_constraint",
        sql="""
        SELECT id, val, tier, x FROM (
            VALUES (1, 10.0, 'high'),
                   (2,  5.0, 'low'),
                   (3,  7.0, 'high')
        ) t(id, val, tier)
        DECIDE x(BOOL)
        SUCH THAT sum(when (tier = 'high'): x * val) <= 8
        MAXIMIZE SUM(x * val)
    """,
        data_sql="""
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE), CAST(tier AS VARCHAR)
        FROM (VALUES (1, 10.0, 'high'),
                     (2,  5.0, 'low'),
                     (3,  7.0, 'high')) t(id, val, tier)
    """,
        label="when_paren_eq_constraint",
        model=_model_when_paren_eq_constraint,
        total=_total_when_paren_eq_constraint,
    ),
    # `sum(when (a + b > 5): ...)` — parenthesized arithmetic+comparison in a constraint.
    #
    # val=[10,5,7], (a+b)=[6,2,6]. Same shape as the eq test: rows 0,2 enter
    # the constraint, row 1 is free. Optimum: x=[0,1,1] → obj=12.
    RawCase(
        "test_when_paren_arith_constraint",
        sql="""
        SELECT id, val, a, b, x FROM (
            VALUES (1, 10.0, 2, 4),
                   (2,  5.0, 1, 1),
                   (3,  7.0, 3, 3)
        ) t(id, val, a, b)
        DECIDE x(BOOL)
        SUCH THAT sum(when (a + b > 5): x * val) <= 8
        MAXIMIZE SUM(x * val)
    """,
        data_sql="""
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE),
               CAST(a AS BIGINT), CAST(b AS BIGINT)
        FROM (VALUES (1, 10.0, 2, 4),
                     (2,  5.0, 1, 1),
                     (3,  7.0, 3, 3)) t(id, val, a, b)
    """,
        label="when_paren_arith_constraint",
        model=_model_when_paren_arith_constraint,
        total=_total_when_paren_arith_constraint,
    ),
    # ===========================================================================
    # Positive: parenthesized WHEN conditions on OBJECTIVES
    # ===========================================================================
    # `MAXIMIZE when (NOT w): ...` — parenthesized NOT on the objective.
    #
    # SUCH THAT SUM(x) <= 1 forces a single pick. Objective sums val on
    # rows where w is false. Optimum: x_2=1 → obj=7 (vs 5 for x_1, 0 for x_0).
    RawCase(
        "test_when_paren_not_objective",
        sql="""
        SELECT id, val, w, x FROM (
            VALUES (1, 10.0, true),
                   (2,  5.0, false),
                   (3,  7.0, false)
        ) t(id, val, w)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 1
        MAXIMIZE when (NOT w): sum(x * val)
    """,
        data_sql="""
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE), CAST(w AS BOOLEAN)
        FROM (VALUES (1, 10.0, true),
                     (2,  5.0, false),
                     (3,  7.0, false)) t(id, val, w)
    """,
        label="when_paren_not_objective",
        model=_model_when_paren_not_objective,
        total=_total_when_paren_not_objective,
    ),
    # `MAXIMIZE when (tier = 'high'): ...` — parenthesized comparison on the objective.
    #
    # The unparenthesized equivalent is checked separately so this grammar path
    # cannot silently regress to a parsed-tree reassociator.
    RawCase(
        "test_when_paren_eq_objective",
        sql="""
        SELECT id, val, tier, x FROM (
            VALUES (1, 10.0, 'high'),
                   (2,  5.0, 'low'),
                   (3,  7.0, 'high')
        ) t(id, val, tier)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 1
        MAXIMIZE when (tier = 'high'): sum(x * val)
    """,
        data_sql="""
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE), CAST(tier AS VARCHAR)
        FROM (VALUES (1, 10.0, 'high'),
                     (2,  5.0, 'low'),
                     (3,  7.0, 'high')) t(id, val, tier)
    """,
        label="when_paren_eq_objective",
        model=_model_when_paren_eq_objective,
        total=_total_when_paren_eq_objective,
    ),
    # `MAXIMIZE when (a + b > 5): ...` — parenthesized arithmetic+comparison on the objective.
    RawCase(
        "test_when_paren_arith_objective",
        sql="""
        SELECT id, val, a, b, x FROM (
            VALUES (1, 10.0, 2, 4),
                   (2,  5.0, 1, 1),
                   (3,  7.0, 3, 3)
        ) t(id, val, a, b)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 1
        MAXIMIZE when (a + b > 5): sum(x * val)
    """,
        data_sql="""
        SELECT CAST(id AS BIGINT), CAST(val AS DOUBLE),
               CAST(a AS BIGINT), CAST(b AS BIGINT)
        FROM (VALUES (1, 10.0, 2, 4),
                     (2,  5.0, 1, 1),
                     (3,  7.0, 3, 3)) t(id, val, a, b)
    """,
        label="when_paren_arith_objective",
        model=_model_when_paren_arith_objective,
        total=_total_when_paren_arith_objective,
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
