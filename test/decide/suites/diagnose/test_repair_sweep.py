"""Does the repair a diagnosis hands the user actually repair the query?

One invariant, swept across scales and clause shapes rather than argued case by case:
an infeasible query under `DIAGNOSE` must come back with either a repair that makes it
solve, or an explicit statement that it could not be analysed. Never a third thing —
not a crash, not silence, and not a repair that leaves the query infeasible. The repair
is held to the elastic program (`suites.diagnose.elastic`): it is least, and at its
printed amounts it makes the model feasible.

The sweep exists because hand-picked cases kept missing whole classes. Every failure it
has caught was in the arithmetic *around* the repair rather than in the repair itself: a
noise floor that erased a small edit beside a large-coefficient row, another that erased
the small half of a repair spanning four orders of magnitude, and a rounding step that
reported `x <= 3.33333` for a bound that had to reach `10/3`. All three produced advice
that looked reasonable and did not work.
"""

import itertools

import pytest

from suites.diagnose.elastic import Elastic, Rows, drop, edit
from suites.diagnose.test_infeasible_findings import _clause_edits, _diagnose, _errors, _flat, _member, _rows
from testkit.oracle.language import GLOBAL, Abs, AnrModel, Col, Decision, Var, clause, eq, ge, le, ne, reduce
from testkit.oracle.model import VarType
from testkit.oracle.number_range import writes_number_out_of_range

_BACKENDS = ["decidb_cli_highs", "decidb_cli_gurobi"]


def _warns(sql):
    """The one data column of these queries (`w` of the heavy row) is a coefficient; the other literals stand where
    they are written."""
    return writes_number_out_of_range(sql, data="coefficient")


#: Where the user's numbers stay under the thresholds and DeciDB derives one: at scale 1e6 the box is 5e6 and the floor
#: 3e7 (right-hand sides and bounds, which warn from about 4.5e9), and the Big-M or McCormick constant that closes the
#: construct is a coefficient of that size (a warning from 1e6). Backends that state the construct natively have none:
#: Gurobi states `abs` and `<>` itself. name -> the backends whose lowered model holds the constant.
_DERIVED_COEFFICIENT_AT_1E6 = {
    "abs": {"highs"},
    "bilinear": {"highs", "gurobi"},
    "minmax": {"highs", "gurobi"},
    "ne": {"highs"},
    "norm": {"highs", "gurobi"},
}


def _warns_on(name, backend):
    """Does the query of case `name` warn on `backend`, as a function of the SQL it is asked about?"""
    kind, _, scale = name.partition("@")
    derived = scale == "1000000" and backend in _DERIVED_COEFFICIENT_AT_1E6.get(kind, ())
    return lambda sql: derived or _warns(sql)


#: Magnitudes a user's own numbers might live at. The point is not any single one — it is
#: that the machinery must not care, and every bug this file caught was a scale coupling.
_SCALES = [0.001, 1, 1000, 1000000]


_X, _Y, _B = Var("x"), Var("y"), Var("b")
_ROWS3 = [{"id": i} for i in (1, 2, 3)]


def _signed(name, var_type=VarType.CONTINUOUS):
    """A decision whose floor the query writes: the written floor replaces the default 0 (D41), so it is signed."""
    return Decision(name, var_type=var_type, lb=float("-inf"))


def _box(lo, hi, v=_X):
    """`<v> >= <lo> AND <v> <= <hi>`, as written."""
    return [
        edit(f"{v.name} >= {lo}", lambda s: clause(ge(v, lo - s))),
        edit(f"{v.name} <= {hi}", lambda s: clause(le(v, hi + s))),
    ]


def _sum(text, sense, bound, term=_X, when=None):
    """`<text>`, a SUM of `term` over the rows held at `bound`."""
    side = {">=": lambda s: ge(reduce("sum", term), bound - s), "<=": lambda s: le(reduce("sum", term), bound + s)}
    return edit(text, lambda s: clause(side[sense](s), when=when, per=GLOBAL))


def _program(rows, decisions, knobs):
    """The case's elastic program, built when its test runs."""
    return lambda: Elastic(AnrModel(rows, decisions), knobs)


def _l0(n):
    """`norm(x, 0) <= 2` over `n` rows: a nonzero `x` turns its row's flag on, and at most two flags are on."""
    flags = [f"__nonzero_{i}" for i in range(n)]
    return Rows(
        lambda column, slack: [("add_variable", f, VarType.BINARY) for f in flags]
        + [("add_indicator_constraint", f, 0, {column("x", i): 1.0}, "=", 0.0) for i, f in enumerate(flags)]
        + [("add_constraint", {f: 1.0 for f in flags}, "<=", 2.0)]
    )


def _products(floor):
    """`SUM(b * x) >= <floor>` over three rows: a quadratic row with its slack."""
    return Rows(
        lambda column, slack: [
            (
                "add_quadratic_constraint",
                {slack(0): 1.0},
                {(column("b", i), column("x", i)): 1.0 for i in range(3)},
                ">=",
                float(floor),
            )
        ]
    )


def _cases():
    """Infeasible queries: `name -> (sql, its elastic program)`."""
    out = {}
    rows3 = "(VALUES (1),(2),(3)) t(id)"
    for s in _SCALES:
        cap, floor = 5 * s, 30 * s
        floor_x = _sum(f"SUM(x) >= {floor}", ">=", floor)
        out[f"box-vs-floor@{s}"] = (
            f"SELECT id, x AS contrib FROM {rows3} DECIDE x(REAL) "
            f"SUCH THAT x >= 0 AND x <= {cap} AND SUM(x) >= {floor} MAXIMIZE SUM(x)",
            _program(_ROWS3, [_signed("x")], [*_box(0, cap), floor_x]),
        )
        out[f"norm@{s}"] = (
            f"SELECT id, x AS contrib FROM {rows3} DECIDE x(REAL) "
            f"SUCH THAT x >= 0 AND x <= {cap} AND norm(x, 0) <= 2 AND SUM(x) >= {floor} "
            f"MAXIMIZE SUM(x)",
            _program(_ROWS3, [_signed("x")], [*_box(0, cap), drop("norm(x, 0) <= 2", _l0(3)), floor_x]),
        )
        out[f"bilinear@{s}"] = (
            f"SELECT id, b * x AS contrib FROM {rows3} DECIDE b(BOOL), x(REAL) "
            f"SUCH THAT x >= 0 AND x <= {cap} AND SUM(b * x) >= {floor} "
            f"MAXIMIZE SUM(b * x)",
            _program(
                _ROWS3,
                [Decision("b", var_type=VarType.BINARY), _signed("x")],
                [*_box(0, cap), edit(f"SUM(b * x) >= {floor}", _products(floor))],
            ),
        )
        out[f"abs@{s}"] = (
            f"SELECT id, x AS contrib FROM (VALUES (1)) t(id) DECIDE x(REAL) "
            f"SUCH THAT x >= -{cap} AND x <= {cap} AND ABS(x) >= {floor} "
            f"MAXIMIZE SUM(x)",
            _program(
                [{"id": 1}],
                [_signed("x")],
                [*_box(-cap, cap), edit(f"ABS(x) >= {floor}", lambda d, f=floor: clause(ge(Abs(_X), f - d)))],
            ),
        )
        out[f"minmax@{s}"] = (
            f"SELECT id, x AS contrib FROM {rows3} DECIDE x(REAL) "
            f"SUCH THAT x >= 0 AND x <= {cap} AND MAX(x) >= {floor} MAXIMIZE SUM(x)",
            _program(
                _ROWS3,
                [_signed("x")],
                [*_box(0, cap), edit(f"MAX(x) >= {floor}", lambda d, f=floor: clause(ge(reduce("max", _X), f - d)))],
            ),
        )
        # One row whose coefficients dwarf every other number in the query. This is what
        # a noise floor taken from the model's scale gets wrong.
        out[f"heavy-row@{s}"] = (
            f"SELECT id, x AS contrib FROM (VALUES (1,{1e6 * s}),(2,{1e6 * s}),"
            f"(3,{1e6 * s})) t(id,w) DECIDE x(REAL) SUCH THAT x >= 0 AND x <= {cap} "
            f"AND SUM(w * x) <= {1e12 * s} AND SUM(x) >= {floor} MAXIMIZE SUM(x)",
            _program(
                [{"id": i, "w": 1e6 * s} for i in (1, 2, 3)],
                [_signed("x")],
                [*_box(0, cap), _sum(f"SUM(w * x) <= {1e12 * s}", "<=", 1e12 * s, Col("w") * _X), floor_x],
            ),
        )
        if float(s).is_integer():  # `<>` is INT-only by design
            out[f"ne@{s}"] = (
                f"SELECT id, x AS contrib FROM {rows3} DECIDE x(INT) SUCH THAT x >= 0 "
                f"AND x <= {int(cap)} AND x <> {int(cap)} AND SUM(x) >= {int(floor)} "
                f"MAXIMIZE SUM(x)",
                _program(
                    _ROWS3,
                    [_signed("x", VarType.INTEGER)],
                    [
                        *_box(0, int(cap)),
                        drop(f"x <> {int(cap)}", lambda d, c=int(cap): clause(ne(_X, c))),
                        _sum(f"SUM(x) >= {int(floor)}", ">=", int(floor)),
                    ],
                ),
            )

    # Two unrelated conflicts in one query, at every ordered pair of scales. This is what
    # a noise floor taken from the largest edit in the same repair gets wrong.
    for a, b in itertools.permutations(_SCALES, 2):
        out[f"two-conflicts@{a}/{b}"] = (
            f"SELECT id, x, y FROM (VALUES (1)) t(id) DECIDE x(REAL), y(REAL) "
            f"SUCH THAT x <= {a} AND x >= {2 * a} AND y <= {b} AND y >= {2 * b} "
            f"MAXIMIZE SUM(x + y)",
            _program([{"id": 1}], [_signed("x"), _signed("y")], [*_box(2 * a, a), *_box(2 * b, b, _Y)]),
        )

    # Clause shapes, at one scale each. Repairs here land on thirds and other
    # non-terminating decimals, which is what one-directional rounding is for.
    out["equality-conflict"] = (
        f"SELECT id, x AS contrib FROM {rows3} DECIDE x(REAL) "
        f"SUCH THAT x >= 0 AND x <= 5 AND SUM(x) = 40 MAXIMIZE SUM(x)",
        _program(
            _ROWS3,
            [_signed("x")],
            [*_box(0, 5), edit("SUM(x) = 40", lambda s: clause(eq(reduce("sum", _X), 40 + s), per=GLOBAL))],
        ),
    )
    out["negative-box"] = (
        f"SELECT id, x AS contrib FROM {rows3} DECIDE x(REAL) "
        f"SUCH THAT x >= -5 AND x <= -1 AND SUM(x) >= 10 MAXIMIZE SUM(x)",
        _program(_ROWS3, [_signed("x")], [*_box(-5, -1), _sum("SUM(x) >= 10", ">=", 10)]),
    )
    out["two-vars-coupled"] = (
        f"SELECT id, x + y AS contrib FROM {rows3} DECIDE x(REAL), y(REAL) "
        f"SUCH THAT x >= 0 AND x <= 2 AND y >= 0 AND y <= 3 AND SUM(x + y) >= 40 "
        f"MAXIMIZE SUM(x + y)",
        _program(
            _ROWS3,
            [_signed("x"), _signed("y")],
            [*_box(0, 2), *_box(0, 3, _Y), _sum("SUM(x + y) >= 40", ">=", 40, _X + _Y)],
        ),
    )
    out["per-group"] = (
        "SELECT g, x AS contrib FROM (VALUES (1,'a'),(2,'a'),(3,'b')) t(id,g) "
        "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 5 AND per g: sum(x) by (g) >= 20 "
        "MAXIMIZE SUM(x)",
        _program(
            [{"id": 1, "g": "a"}, {"id": 2, "g": "a"}, {"id": 3, "g": "b"}],
            [_signed("x")],
            [
                *_box(0, 5),
                edit(
                    "per g: sum(x) by (g) >= 20",
                    lambda s: clause(ge(reduce("sum", _X, by=("g",)), 20 - s), per=("g",)),
                    key=("g",),
                ),
            ],
        ),
    )
    out["int-box"] = (
        f"SELECT id, x AS contrib FROM {rows3} DECIDE x(INT) "
        f"SUCH THAT x >= 0 AND x <= 5 AND SUM(x) >= 31 MAXIMIZE SUM(x)",
        _program(_ROWS3, [_signed("x", VarType.INTEGER)], [*_box(0, 5), _sum("SUM(x) >= 31", ">=", 31)]),
    )
    # A BOOLEAN's 0/1 domain is rigid, so `b <= 0` is the only bound on `b` a repair moves.
    out["bool-pin"] = (
        f"SELECT id, b AS contrib FROM {rows3} DECIDE b(BOOL) " f"SUCH THAT b <= 0 AND SUM(b) >= 2 MAXIMIZE SUM(b)",
        _program(
            _ROWS3,
            [Decision("b", var_type=VarType.BINARY)],
            [edit("b <= 0", lambda s: clause(le(_B, 0 + s))), _sum("SUM(b) >= 2", ">=", 2, _B)],
        ),
    )
    # An `IN` states the decision's domain, so `x` is signed.
    out["in-domain"] = (
        f"SELECT id, x AS contrib FROM {rows3} DECIDE x(INT) "
        f"SUCH THAT x IN (1, 2) AND SUM(x) >= 20 MAXIMIZE SUM(x)",
        _program(
            _ROWS3,
            [_signed("x", VarType.INTEGER)],
            [drop("x IN (1, 2)", _member("x", [1, 2], 3)), _sum("SUM(x) >= 20", ">=", 20)],
        ),
    )
    out["minmax-objective"] = (
        f"SELECT id, x AS contrib FROM {rows3} DECIDE x(REAL) "
        f"SUCH THAT x >= 0 AND x <= 5 AND SUM(x) >= 40 MAXIMIZE MIN(x)",
        _program(_ROWS3, [_signed("x")], [*_box(0, 5), _sum("SUM(x) >= 40", ">=", 40)]),
    )
    out["abs-in-constraint"] = (
        f"SELECT id, x AS contrib FROM {rows3} DECIDE x(REAL) "
        f"SUCH THAT x >= -5 AND x <= 5 AND SUM(ABS(x)) >= 40 MAXIMIZE SUM(x)",
        _program(_ROWS3, [_signed("x")], [*_box(-5, 5), _sum("SUM(ABS(x)) >= 40", ">=", 40, Abs(_X))]),
    )
    out["when-filtered"] = (
        "SELECT id, x AS contrib FROM (VALUES (1,1),(2,0),(3,1)) t(id,k) "
        "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 5 AND when k = 1: sum(x) >= 20 "
        "MAXIMIZE SUM(x)",
        _program(
            [{"id": 1, "k": 1}, {"id": 2, "k": 0}, {"id": 3, "k": 1}],
            [_signed("x")],
            [*_box(0, 5), _sum("when k = 1: sum(x) >= 20", ">=", 20, when=lambda row: row["k"] == 1)],
        ),
    )
    # `y <= cap` reads a decision, not data, so its bound is an editable shared scalar (done.md, "Slack-scope
    # policy"). `cap`'s floor is not written: it keeps the default 0.
    out["scalar-scope"] = (
        f"SELECT id, y AS contrib FROM {rows3} DECIDE y(REAL), per (): cap(REAL) "
        f"SUCH THAT y >= 0 AND y <= cap AND cap <= 2 AND SUM(y) >= 30 MAXIMIZE SUM(y)",
        _program(
            _ROWS3,
            [_signed("y"), Decision("cap", key=GLOBAL, var_type=VarType.CONTINUOUS)],
            [
                edit("y >= 0", lambda s: clause(ge(_Y, 0 - s))),
                edit("y <= cap", lambda s: clause(le(_Y, Var("cap") + s))),
                edit("cap <= 2", lambda s: clause(le(Var("cap"), 2 + s))),
                _sum("SUM(y) >= 30", ">=", 30, _Y),
            ],
        ),
    )
    return out


CASES = _cases()


@pytest.mark.parametrize(
    "cli_fixture, mode_cli", [(fixture, fixture) for fixture in _BACKENDS], ids=_BACKENDS, indirect=["mode_cli"]
)
@pytest.mark.parametrize("name", sorted(CASES))
def test_the_reported_repair_repairs_the_query(name, cli_fixture, mode_cli, oracle_solver):
    """Every case gets a repair, and the repair works: it is least, and at its printed amounts it restores the model
    (the elastic oracle). A repair that does not restore feasibility is the worst outcome available: it reads as a
    confident answer and wastes the edit the user makes on its say-so."""
    sql, program = CASES[name]
    cli = mode_cli

    backend = cli_fixture.rsplit("_", 1)[1]
    large = _warns_on(name, backend)(sql)
    assert _errors(
        cli.execute_script(".mode csv\n" + sql + ";\n", expect_number_range=large)
    ), f"{name}: the sweep needs an infeasible query, but this one solved"

    result = _diagnose(cli, sql, expect_number_range=large)
    assert not _errors(result), f"{name}: DIAGNOSE raised instead of reporting: {result.stderr}"
    program().judge(oracle_solver, sql, _flat(result))


@pytest.mark.parametrize("name", sorted(CASES))
def test_both_backends_blame_the_same_clauses(request, name, decidb_cli_gurobi, decidb_cli_highs):
    """Rule 2 across the whole sweep: a user moving hosts must not be told to edit a
    different line of their own query."""
    sql, _ = CASES[name]
    reported = {}
    for label, cli in (("gurobi", decidb_cli_gurobi), ("highs", decidb_cli_highs)):
        rows = _rows(_diagnose(cli, sql, expect_number_range=_warns_on(name, label)(sql)))
        reported[label] = sorted(e["subject"] for e in _clause_edits(rows))
    assert reported["gurobi"] and reported["highs"], f"{name}: {reported}"
    assert reported["gurobi"] == reported["highs"], f"{name}: {reported}"
