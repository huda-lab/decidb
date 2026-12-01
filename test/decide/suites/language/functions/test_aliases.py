"""One spelling per function: a name DuckDB registers as an alias answers as its primary does.

DuckDB registers `pow`, `power` and `^` for `**`, `abs` for `@`, `add`, `subtract` and `multiply` for `+`, `-` and
`*`, and `mean` for `avg`. At the start of binding every call of a clause's algebra whose name resolves to such an alias
is renamed to its primary (`RespellDecideAliases`), so every check from then on matches one name per function, and it
keeps the name it was written under as a display tag, so a plan and a message read as the user wrote them.

Each test states the property: two spellings of one problem build one model, and each answer is judged against an
oracle (a gurobipy model or an enumeration); where the problem has more than one optimum, the two answers are also
compared with each other.

Cites: guide §3, guide §5.
"""

import pytest

from testkit.harness.config import Mode
from testkit.harness.output import DeciDBCliError
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle, judge_rows
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import QUADRATIC

from suites.direct.oracle_common import agree_with_oracle
from suites.direct.rules.test_o1_monge_assignment import _abs, _case, _check_assignment, _oracle_model, _sql

pytestmark = pytest.mark.usefixtures("unforced_solver")

_T = "(VALUES (1, 1.5, 3), (2, 2.5, 5), (3, 3.5, 4), (4, 4.5, 6)) t(id, v, w)"

_T_ROWS = [(1, 1.5, 3), (2, 2.5, 5), (3, 3.5, 4), (4, 4.5, 6)]  # (id, v, w): `_T`'s rows

_SOLVER_PATH = "SET decide_direct_solve='off'; "

_BY_ID = by_template({"x": "x_{id}"})


def _rows(cli, sql):
    rows, columns = cli.execute(sql)
    return [dict(zip(columns, row)) for row in rows]


def _judged(cli, sql, result, tolerance=None):
    """``sql``'s answer judged against the model whose solve returned ``result``; the oracle's ``x_i`` is row ``id``."""
    rows, columns = cli.execute(sql)
    if tolerance is None:
        judge_against_oracle(rows, columns, result, _BY_ID)
    else:
        judge_against_oracle(rows, columns, result, _BY_ID, tolerance=tolerance)


def _solved(oracle_solver):
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    return result


def _domains(values):
    """One whole-number domain per row of `_T`, for an enumeration in `id` order."""
    return {f"x{i}": values for i in range(len(_T_ROWS))}


def _xs(a):
    return [a[f"x{i}"] for i in range(len(_T_ROWS))]


def _model(cli, sql, tmp_path):
    return cli.dump_model(sql, tmp_path / "model.txt")


def _plan(cli, sql):
    out = cli.execute_raw(f"{_SOLVER_PATH}EXPLAIN {sql}").stdout
    box = "│┌┐└┘├┤┬┴┼─"
    return "".join(ch for ch in out if ch not in box and not ch.isspace())


def test_alias_o1_monge_reads_an_absolute_value_under_another_name(decidb_cli, oracle_solver):
    """O1 answers a cost written under another name of its function, on `require` as on the solver path. Its own suite
    writes POWER, an alias of `**`, and ABS; this one writes `@`."""
    case = _case("MINIMIZE SUM((@(l.lpos - r.rpos)) * x)", _abs)
    oracle = _oracle_model(oracle_solver, case)
    agree_with_oracle(
        decidb_cli,
        _sql(case),
        oracle,
        lambda rows, columns, mode: _check_assignment(case, oracle, rows, columns, mode),
        modes=("off", "require"),
    )


def test_alias_abs_over_a_decision_builds_the_model_of_abs(decidb_cli, oracle_solver, tmp_path):
    """`@(x - w)` is accepted over a decision and builds what `ABS(x - w)` builds."""
    sql = f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 4 MINIMIZE SUM(@(x - w))"
    reference = f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 4 MINIMIZE SUM(ABS(x - w))"
    assert _model(decidb_cli, sql, tmp_path) == _model(decidb_cli, reference, tmp_path)
    oracle_solver.create_model("alias_abs")
    for i, _, w in _T_ROWS:
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=4.0)
        oracle_solver.add_variable(f"d_{i}", VarType.CONTINUOUS, lb=0.0)
        oracle_solver.add_constraint({f"d_{i}": 1.0, f"x_{i}": -1.0}, ">=", -float(w), name=f"above_{i}")
        oracle_solver.add_constraint({f"d_{i}": 1.0, f"x_{i}": 1.0}, ">=", float(w), name=f"below_{i}")
    oracle_solver.set_objective({f"d_{i}": 1.0 for i, _, _ in _T_ROWS}, ObjSense.MINIMIZE)
    result = _solved(oracle_solver)
    for query in (sql, reference):
        _judged(decidb_cli, query, result)


def test_alias_arithmetic_over_a_decision_builds_the_model_of_its_operator(decidb_cli, oracle_solver, tmp_path):
    written, primary = "multiply(x, w)", "x * w"
    sql = "SELECT id, x FROM {t} DECIDE x(BOOL) SUCH THAT SUM({e}) <= 7 MAXIMIZE SUM(x * v)"
    assert _model(decidb_cli, sql.format(t=_T, e=written), tmp_path) == _model(
        decidb_cli, sql.format(t=_T, e=primary), tmp_path
    )
    oracle_solver.create_model("alias_multiply")
    for i, _, _ in _T_ROWS:
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
    oracle_solver.add_constraint({f"x_{i}": float(w) for i, _, w in _T_ROWS}, "<=", 7.0, name="weight")
    oracle_solver.set_objective({f"x_{i}": v for i, v, _ in _T_ROWS}, ObjSense.MAXIMIZE)
    result = _solved(oracle_solver)
    for e in (written, primary):
        _judged(decidb_cli, sql.format(t=_T, e=e), result)


def test_alias_pow_and_power_in_one_product_are_a_square(decidb_cli_highs, oracle_solver, tmp_path):
    """`pow(v, 2)` and `power(v, 2)` are one function, so their product of two equal factors is a square."""
    mixed = f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 30 MINIMIZE SUM((x - pow(v, 2)) * (x - power(v, 2)))"
    twice = f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 30 MINIMIZE SUM((x - pow(v, 2)) * (x - pow(v, 2)))"
    assert _model(decidb_cli_highs, mixed, tmp_path) == _model(decidb_cli_highs, twice, tmp_path)
    # (x - c)^2 = x^2 - 2 c x + c^2, with c = v^2
    oracle_solver.create_model("alias_pow_square")
    for i, _, _ in _T_ROWS:
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=30.0)
    oracle_solver.set_quadratic_objective(
        {f"x_{i}": -2.0 * v**2 for i, v, _ in _T_ROWS},
        {(f"x_{i}", f"x_{i}"): 1.0 for i, _, _ in _T_ROWS},
        ObjSense.MINIMIZE,
        constant=sum(v**4 for _, v, _ in _T_ROWS),
    )
    result = _solved(oracle_solver)
    for query in (mixed, twice):
        _judged(decidb_cli_highs, query, result, tolerance=QUADRATIC)


@pytest.mark.parametrize(
    "written,primary,holds",
    [("add(x, 0.5) < 3", "x + 0.5 < 3", lambda x: x + 0.5 < 3), ("pow(x, 2) < 10", "x ** 2 < 10", lambda x: x**2 < 10)],
    ids=["add", "pow"],
)
def test_alias_whole_number_check_of_a_strict_comparison_reads_the_primary(decidb_cli, written, primary, holds):
    """The binder's whole-number check for `<` and `>` reads `add(x, 0.5)` as `x + 0.5`."""
    sql = "SELECT id, x FROM {t} DECIDE x(INT) SUCH THAT {c} AND x <= 9 MAXIMIZE SUM(x) ORDER BY id"
    for c in (written, primary):
        judge_rows(
            _rows(decidb_cli, sql.format(t=_T, c=c)),
            _domains(range(10)),
            lambda a: all(map(holds, _xs(a))),
            lambda a: sum(_xs(a)),
        )


def test_alias_whole_number_check_refuses_a_fractional_factor_under_an_alias(decidb_cli):
    """`multiply(x, v)` is refused as `x * v` is, at the comparison as written."""
    refused = "SELECT id, x FROM {t} DECIDE x(INT) SUCH THAT {c} < 3 MAXIMIZE SUM(x)"
    for written in ("x * v", "multiply(x, v)"):
        decidb_cli.assert_error_at(
            refused.format(t=_T, c=written),
            kind="Not implemented Error",
            at=f"{written} < 3",
            word="'<' compares 'v'",
        )


@pytest.mark.parametrize(
    "written,primary,objective",
    [
        ("multiply(SUM(x), 2)", "SUM(x) * 2", lambda total: total * 2),
        ("add(SUM(x), 3)", "SUM(x) + 3", lambda total: total + 3),
    ],
    ids=["multiply", "add"],
)
def test_alias_objective_composition_of_a_reducer_reads_the_primary(decidb_cli, written, primary, objective):
    """The objective binder lets a reducer sit under `+`, `-` and `*`, and `multiply`, `add` and `subtract` are those.

    The problem has many optima, so the two spellings' answers are compared with each other as well as judged."""
    sql = "SELECT id, x FROM {t} DECIDE x(INT) SUCH THAT x >= 1 AND x <= 4 AND SUM(x) >= 6 MINIMIZE {o} ORDER BY id"
    answers = [_rows(decidb_cli, sql.format(t=_T, o=o)) for o in (written, primary)]
    for rows in answers:
        judge_rows(
            rows, _domains(range(1, 5)), lambda a: sum(_xs(a)) >= 6, lambda a: objective(sum(_xs(a))), maximize=False
        )
    assert answers[0] == answers[1]


def test_alias_data_aggregate_factor_reads_the_primary(decidb_cli):
    """`multiply(avg(v), SUM(x))` is `avg(v) * SUM(x)`: a data aggregate is one value that scales a reducer."""
    sql = "SELECT id, x FROM {t} DECIDE x(INT) SUCH THAT x <= 4 MAXIMIZE {e} ORDER BY id"
    avg_v = sum(v for _, v, _ in _T_ROWS) / len(_T_ROWS)
    for e in ("multiply(avg(v), SUM(x))", "avg(v) * SUM(x)"):
        judge_rows(
            _rows(decidb_cli, sql.format(t=_T, e=e)), _domains(range(5)), lambda a: True, lambda a: avg_v * sum(_xs(a))
        )


def test_alias_mean_answers_as_avg(decidb_cli, tmp_path):
    """Both problems have many optima, so the two spellings' answers are compared with each other as well as judged."""
    constraint = "SELECT id, x FROM {t} DECIDE x(INT) SUCH THAT x <= 6 AND {r}(x) >= 3 MINIMIZE SUM(x)"
    objective = "SELECT id, x FROM {t} DECIDE x(INT) SUCH THAT x <= 6 AND SUM(x) <= 9 MAXIMIZE {r}(x)"
    n = len(_T_ROWS)
    oracles = {
        constraint: (lambda a: sum(_xs(a)) / n >= 3, lambda a: sum(_xs(a)), False),
        objective: (lambda a: sum(_xs(a)) <= 9, lambda a: sum(_xs(a)) / n, True),
    }
    for sql in (constraint, objective):
        feasible, value, maximize = oracles[sql]
        answers = [_rows(decidb_cli, sql.format(t=_T, r=r) + " ORDER BY id") for r in ("mean", "avg")]
        for rows in answers:
            judge_rows(rows, _domains(range(7)), feasible, value, maximize=maximize)
        assert answers[0] == answers[1]
        assert _model(decidb_cli, sql.format(t=_T, r="mean"), tmp_path) == _model(
            decidb_cli, sql.format(t=_T, r="avg"), tmp_path
        )


@pytest.mark.parametrize(
    "written,reprinted",
    [("abs(x - v)", "↳abs(x-v)becomes"), ("@(x - v)", "↳@(x-v)becomes")],
)
def test_alias_explain_shows_the_name_as_written(decidb_cli, written, reprinted):
    """The plan reprints the decision structure of `abs(x - v)` from the bound tree, under the name written."""
    plan = _plan(decidb_cli, f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 10 MINIMIZE SUM({written})")
    assert reprinted in plan, plan
    assert ("@" in plan) == (written.startswith("@")), plan


def test_alias_explain_canonical_form_reprints_a_call_as_written(decidb_cli):
    """The canonical objective moves the coefficient left and reprints the call from the bound tree."""
    plan = _plan(decidb_cli, f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 10 MINIMIZE SUM(abs(x - v) * w)")
    assert "≡sum(w*abs(x-v))" in plan and "@" not in plan, plan


@pytest.mark.parametrize("written", ["pow(x - v, 2)", "(x - v) ** 2"])
def test_alias_explain_shows_a_power_as_written(decidb_cli, written):
    plan = _plan(decidb_cli, f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 10 MINIMIZE SUM({written} * w)")
    assert "MINIMIZESUM(" + "".join(written.split()) + "*w)" in plan, plan
    # The canonical product spelling is `power`, as it is for a square the user wrote as a product.
    assert "sum(w*power(x-v,2))" in plan, plan


def test_alias_explain_shows_a_name_in_data_and_a_reducer_as_written(decidb_cli):
    """DuckDB prints a call in data, under a cast, and a reducer, by their names: those read as written too."""
    plan = _plan(
        decidb_cli,
        f"SELECT id, x FROM {_T} DECIDE x(INT) SUCH THAT x <= 6 AND mean(x) >= 2 MINIMIZE SUM(x * abs(v - 3))",
    )
    assert "abs(v-3)" in plan and "mean(x)>=2" in plan, plan
    assert "@" not in plan and "avg(" not in plan and "__" not in plan, plan


def test_alias_a_refusal_names_the_function_as_written(decidb_cli):
    """`mod` is an alias of `%`: the refusal names the call as written."""
    decidb_cli.assert_error_at(
        f"SELECT id, x FROM {_T} DECIDE x(INT) SUCH THAT mod(x, 2) <= 1 MAXIMIZE SUM(x)",
        kind="Not implemented Error",
        at="mod(x, 2)",
        word="function 'mod' over a decision is not supported",
    )


def test_alias_a_reducer_refusal_names_the_reducer_as_written(decidb_cli):
    decidb_cli.assert_error_at(
        f"SELECT id, x FROM {_T} DECIDE x(INT) SUCH THAT x <= 4 MAXIMIZE mean(x, 2)",
        kind="Binder Error",
        at="mean(x, 2)",
        word="'mean(x, 2)'",
    )


def _capped_total(oracle_solver, name, coefficient):
    """max SUM(x) over REAL x_i in [0, 10] with SUM(x_i * coefficient(w_i)) <= 30: the OPTIMAL result."""
    oracle_solver.create_model(name)
    for i, _, _ in _T_ROWS:
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=10.0)
    oracle_solver.add_constraint({f"x_{i}": float(coefficient(w)) for i, _, w in _T_ROWS}, "<=", 30.0, name="budget")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i, _, _ in _T_ROWS}, ObjSense.MAXIMIZE)
    return _solved(oracle_solver)


def test_alias_a_name_that_resolves_to_a_user_function_is_not_respelled(decidb_cli, oracle_solver):
    """A user's macro of the name of an alias is the function the binder calls, and is left as written: the macro's
    `pow(w, 2)` answers as `w + 2`, not as `power(w, 2)`. Each problem has one optimum, and the two differ."""
    query = (
        f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 10 AND SUM(x * {{e}}) <= 30 MAXIMIZE SUM(x) ORDER BY id"
    )
    plus_two = _capped_total(oracle_solver, "alias_user_macro", lambda w: w + 2)
    # The serializer's round trip replays the CREATE against the read-only database, so this script runs without it.
    macro = "CREATE OR REPLACE TEMP MACRO pow(a, b) AS a + b; " + query.format(e="pow(w, 2)")
    _judged(decidb_cli.under(Mode(serializer=False)), macro, plus_two)
    _judged(decidb_cli, query.format(e="(w + 2)"), plus_two)
    squared = _capped_total(oracle_solver, "alias_builtin_power", lambda w: w**2)
    _judged(decidb_cli, query.format(e="power(w, 2)"), squared)


def test_alias_mean_and_avg_of_one_body_share_a_helper(decidb_cli, tmp_path):
    """Two clauses that read `AVG(POWER(x, 2))`, one written `mean`, hold the body in one helper decision.

    The name a reducer was written under is display only, so it is not part of the reducer's identity."""
    sql = (
        f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 5 AND x >= 0 AND "
        "MAX(POWER(x, 2)) + AVG(POWER(x, 2)) <= 30 AND MAX(POWER(x, 2)) + {r}(POWER(x, 2)) <= 40 MAXIMIZE SUM(x)"
    )
    columns = []
    for reducer in ("avg", "mean"):
        dump = decidb_cli.dump_model(sql.format(r=reducer), tmp_path / f"{reducer}.txt")
        columns.append(next(line for line in dump.splitlines() if line.startswith("num_vars:")))
    assert columns[0] == columns[1]


def test_alias_two_names_of_one_call_over_a_decision_are_one_square(decidb_cli):
    """`abs(x - v) * @(x - v)` is the square of one factor: the names the two calls were written under are display."""
    plan = _plan(
        decidb_cli, f"SELECT id, x FROM {_T} DECIDE x(REAL) SUCH THAT x <= 10 MINIMIZE SUM(abs(x - v) * @(x - v))"
    )
    assert "≡sum(power(abs(x-v),2))" in plan, plan


def test_alias_a_when_condition_is_respelled_and_shares_its_helper(decidb_cli, oracle_solver, tmp_path):
    """A `when` condition is respelled like the rest of the clause.

    Two reducers whose conditions are `pow(b, 2) > 1` and `power(b, 2) > 1` are one reducer to the helper sharing, so
    the pair builds the model of two `pow`s and answers as it does."""
    data = "(VALUES (1, 2.5, 1), (2, 3.5, 2), (3, 4.5, 3)) t(id, w, b)"
    sql = (
        f"SELECT id, x FROM {data} DECIDE x(REAL) SUCH THAT x <= 5 AND x <= 0.5 * SUM(when {{a}}(b, 2) > 1: x) "
        "AND x >= 0.1 * SUM(when {b}(b, 2) > 1: x) MAXIMIZE SUM(x)"
    )
    # Each row's x lies between 0.1 and 0.5 of the sum of x over the rows with b^2 > 1 (ids 2 and 3).
    oracle_solver.create_model("alias_when_condition")
    kept = {f"x_{i}": 1.0 for i in (2, 3)}
    for i in (1, 2, 3):
        oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=5.0)
    for i in (1, 2, 3):
        upper = {name: -0.5 for name in kept}
        upper[f"x_{i}"] = upper.get(f"x_{i}", 0.0) + 1.0
        lower = {name: -0.1 for name in kept}
        lower[f"x_{i}"] = lower.get(f"x_{i}", 0.0) + 1.0
        oracle_solver.add_constraint(upper, "<=", 0.0, name=f"upper_{i}")
        oracle_solver.add_constraint(lower, ">=", 0.0, name=f"lower_{i}")
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in (1, 2, 3)}, ObjSense.MAXIMIZE)
    result = _solved(oracle_solver)
    columns = {}
    for second in ("pow", "power"):
        query = sql.format(a="pow", b=second)
        _judged(decidb_cli, query, result)
        dump = decidb_cli.dump_model(query, tmp_path / f"{second}.txt")
        columns[second] = int(next(line for line in dump.splitlines() if line.startswith("num_vars:")).split(":")[1])
    assert columns["power"] == columns["pow"]
