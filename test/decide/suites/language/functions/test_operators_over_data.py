"""Data-only unsupported operators fold to per-row coefficients; only
variable-bearing uses of an unsupported operator are rejected.

The symbolic translator models a fixed set of arithmetic operators (`+ - * /
^ **`). An operator outside that set (`%`, bitwise ops, …) used inside a DECIDE
SUM body used to be rejected unconditionally — even when its operands were pure
data. But a subexpression that references no DECIDE variable is a per-row
*constant coefficient*: `(id * 7) % 97` is data the moment the row is known.
Those are now just atoms nothing opens, evaluated by DuckDB as coefficients, and are
evaluated as ordinary data by the physical layer, exactly like `id * 7`.

Contract pinned here:
  - A data-only unsupported operator inside a SUM body succeeds and produces the
    correct optimum (verified against an independent oracle solver).
  - An unsupported operator that *does* touch a DECIDE variable is still rejected
    with a single-line, actionable error — never a C++ stack trace / INTERNAL.

Cites: guide §3, guide §5.
"""

from testkit.oracle.model import VarType, ObjSense
from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle

from testkit.harness.output import assert_no_internal_leak


def test_modulo_data_coefficient_matches_oracle(decidb_cli, duckdb_conn, oracle_solver):
    """`((id * 7) % 97)` is a data-only coefficient. Maximizing over it with a
    cardinality cap must match an oracle fed the same per-row coefficients."""
    sql = """
        SELECT id, x FROM range(1, 5) t(id)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 2
        MAXIMIZE SUM(((id * 7) % 97) * x)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    # Per-row objective coefficient computed independently (model input, not the answer).
    data = duckdb_conn.execute(
        """
        SELECT CAST(id AS BIGINT), CAST(((id * 7) % 97) AS DOUBLE)
        FROM range(1, 5) t(id)
    """
    ).fetchall()

    oracle_solver.create_model("modulo_data_coeff")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)
    # Constraint: SUM(x) <= 2
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        2.0,
        name="cap",
    )
    # Objective: MAXIMIZE SUM(((id*7)%97) * x)
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    judge_against_oracle(decidb_result, decidb_cols, result, by_data(data, ["x"]))


def test_modulo_data_coefficient_in_constraint_runs(decidb_cli, duckdb_conn, oracle_solver):
    """A data-only `%` coefficient in a constraint LHS binds cleanly (no crash).
    Every coefficient `((id*7)%97)` exceeds the RHS of 3, so the constraint
    forces all rows off — a valid, checkable feasibility outcome."""
    rows, cols = decidb_cli.execute(
        """
        SELECT id, x FROM range(1, 5) t(id)
        DECIDE x(BOOL)
        SUCH THAT SUM(((id * 7) % 97) * x) <= 3
        MAXIMIZE SUM(x)
    """
    )
    data = duckdb_conn.execute(
        "SELECT CAST(id AS BIGINT), CAST(((id * 7) % 97) AS DOUBLE) FROM range(1, 5) t(id)"
    ).fetchall()
    oracle_solver.create_model("modulo_data_coeff_constraint")
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    oracle_solver.add_constraint({f"x_{i}": row[1] for i, row in enumerate(data)}, "<=", 3.0, name="weighted")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(data))}, ObjSense.MAXIMIZE)
    judge_against_oracle(rows, cols, oracle_solver.solve(), by_data(data, ["x"]))


def test_mod_function_data_coefficient_matches_oracle(decidb_cli, duckdb_conn, oracle_solver):
    """`mod(id, 5)` is a data-only coefficient in *function* form (not the `%`
    operator). Same contract as the operator case: it folds to a per-row
    coefficient and the optimum matches an independent oracle.

    Regression pin for the data-only scalar-function fold — before it, a named
    data-only function raised INTERNAL instead of folding to a coefficient."""
    sql = """
        SELECT id, x FROM range(1, 6) t(id)
        DECIDE x(BOOL)
        SUCH THAT SUM(x) <= 2
        MAXIMIZE SUM(mod(id, 5) * x)
    """
    decidb_result, decidb_cols = decidb_cli.execute(sql)

    data = duckdb_conn.execute(
        """
        SELECT CAST(id AS BIGINT), CAST(mod(id, 5) AS DOUBLE)
        FROM range(1, 6) t(id)
    """
    ).fetchall()

    oracle_solver.create_model("mod_fn_data_coeff")
    vnames = [f"x_{i}" for i in range(len(data))]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)
    oracle_solver.add_constraint(
        {vnames[i]: 1.0 for i in range(len(data))},
        "<=",
        2.0,
        name="cap",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(len(data))},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    judge_against_oracle(decidb_result, decidb_cols, result, by_data(data, ["x"]))


def test_floor_function_data_coefficient_in_constraint(decidb_cli, oracle_solver):
    """`floor(v)` (data-only named function) as a constraint coefficient binds
    cleanly and the returned assignment satisfies the stated bound."""
    rows, cols = decidb_cli.execute(
        """
        SELECT id, v, x FROM (VALUES (1, 10.7), (2, 20.3), (3, 5.9)) t(id, v)
        DECIDE x(BOOL)
        SUCH THAT SUM(floor(v) * x) <= 16
        MAXIMIZE SUM(x)
    """
    )
    data = [(1, 10.7, 10.0), (2, 20.3, 20.0), (3, 5.9, 5.0)]  # (id, v, floor(v))
    oracle_solver.create_model("floor_data_coeff_constraint")
    for i in range(len(data)):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    oracle_solver.add_constraint({f"x_{i}": row[2] for i, row in enumerate(data)}, "<=", 16.0, name="weighted")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(data))}, ObjSense.MAXIMIZE)
    judge_against_oracle(rows, cols, oracle_solver.solve(), by_data(data, ["x"]))


class TestUnsupportedOperatorOverVariableRejection:
    """An unsupported operator that touches a DECIDE variable is still rejected
    with a friendly, single-line error — never a crash."""

    def test_modulo_over_decide_variable_is_rejected(self, decidb_cli):
        """`x % 97` genuinely applies `%` to a decision variable → not foldable."""
        decidb_cli.assert_error_at(
            """
            SELECT id, x FROM range(1, 5) t(id)
            DECIDE x(INT)
            SUCH THAT SUM((x % 97)) <= 3
            MAXIMIZE SUM(x)
        """,
            kind="Not implemented Error",
            at="%",
            word="'%'",
        )

    def test_scalar_function_over_decide_variable_is_rejected(self, decidb_cli):
        """A named scalar function wrapping a decision variable (`mod(x, 5)`) is
        non-linear → rejected with an error that names the function and points at the call (the data-only
        fold must NOT swallow variable-bearing functions)."""
        decidb_cli.assert_error_at(
            """
            SELECT id, x FROM range(1, 5) t(id)
            DECIDE x(INT)
            SUCH THAT SUM(mod(x, 5)) <= 3
            MAXIMIZE SUM(x)
        """,
            kind="Not implemented Error",
            at="mod(x, 5)",
            word="function 'mod' over a decision is not supported",
        )

    def test_variable_bearing_modulo_does_not_emit_stack_trace(self, decidb_cli):
        """The load-bearing symptom: the rejection path stays a friendly error,
        never a C++ trace / INTERNAL Error."""
        sql = """
            SELECT id, x FROM range(1, 5) t(id)
            DECIDE x(INT)
            SUCH THAT SUM(((id * 7) % x)) <= 3
            MAXIMIZE SUM(x)
        """
        assert_no_internal_leak(decidb_cli.execute_raw(sql), "operator rejection")
