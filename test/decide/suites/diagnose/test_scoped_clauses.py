"""What EXPLAIN and DIAGNOSE print for scoped clauses (D27, D28, D32).

EXPLAIN shows a clause as written, its canonical reading when that differs, and what the
optimizer made of it: an auxiliary decision prints as the expression it stands for, and
each rewrite leaves one account line under its clause. Every clause prints lower-case,
`when c per K:` in front and a reducer's `by (G)` after it. DIAGNOSE, in the expanded
slack scope, reports a `by`-grouped clause once per class the group's row stands for: per
value of its `per` key, or per kept row when it has no `per` key (D28, ANR deck p. 16-17
and 110).
"""

import re

import pytest

from suites.diagnose import relation as _diagnose_relation
from suites.diagnose.elastic import Elastic, Rows, data, drop, edit
from testkit.harness.output import assert_no_internal_leak
from suites.language.scope_cases import from_clause, table, table_rows
from testkit.oracle.language import (
    GLOBAL,
    PER_ROW,
    Abs,
    AnrModel,
    Col,
    Decision,
    Objective,
    Var,
    clause,
    eq,
    ge,
    gt,
    le,
    ne,
    reduce,
)
from testkit.oracle.model import ObjSense, SolverStatus
from testkit.harness.config import DirectSolve, Mode

_BOX = re.compile(r"[│┌┐└┘├┤┬┴┼─\s]")


def _plan(cli, sql: str) -> str:
    """EXPLAIN's DECIDE node with every box glyph and all whitespace removed: the box
    wraps values mid-token, so nothing may depend on where a line breaks. Only the solver
    path plans a DECIDE node, so the plan is taken with direct solve off."""
    out = cli.under(Mode(direct=DirectSolve.OFF)).execute_raw(f"EXPLAIN {sql}")
    assert out.returncode == 0 and not out.stderr.strip(), out.stderr
    return _BOX.sub("", out.stdout)


def _ship_query(decide: str, clause: str, objective: str = "MAXIMIZE SUM(ship)") -> str:
    return f"""
        SELECT shipmentID, ship {from_clause()}
        DECIDE {decide}
        SUCH THAT ship <= S.demand AND {clause}
        {objective}"""


# ---------------------------------------------------------------------------
# EXPLAIN: auxiliaries by what they stand for, one account line per rewrite
# ---------------------------------------------------------------------------


# One case per rewrite (each leaves its own account line); `row` and `absent` pin the solver rows that rewrite emits.
@pytest.mark.parametrize(
    "decide, clause, account, row, absent",
    [
        pytest.param(
            "ship(INT)",
            "ship <= 0.5 * sum(ship) by (D.region)",
            "sum(ship)by(D.region)becomesahelperdecisionpergroup",
            None,
            "__value_",
            id="helper-per-group",
        ),
        pytest.param(
            "ship(INT)",
            "per row: ship <= 0.2 * sum(ship)",
            "sum(ship)becomesahelperdecision",
            None,
            "__value_",
            id="helper-query-wide",
        ),
        pytest.param(
            "ship(INT)",
            "when S.priority: abs(ship - 20) <= 3",
            "abs(ship-20)becomesahelperdecision",
            "whenS.priority:abs(ship-20)-ship>=-20",
            "__abs_aux",
            id="abs",
        ),
        pytest.param(
            "ship(INT), per D: open(BOOL)",
            "per (): sum(open * ship) by () <= 50",
            "(open*ship)becomesahelperdecision",
            "(open*ship)",
            "__bilinear",
            id="product",
        ),
        pytest.param(
            "ship(INT), per D: open(BOOL), per S: pick(BOOL)",
            "per (): sum(open * pick) by () <= 2",
            "(open*pick)becomesahelperdecision",
            None,
            "McCormick",
            id="product-of-booleans",
        ),
        pytest.param(
            "ship(INT)",
            "ship IN (0, 5, 10)",
            "shipIN(0,5,10)becomesahelperdecisionpervalue",
            "(ship=0)+(ship=5)+(ship=10)=1",
            "__in_ind",
            id="in",
        ),
        pytest.param(
            "ship(INT)",
            "per D.region: max(ship) by (D.region) >= 12",
            "max(ship)by(D.region)becomesahelperdecision",
            None,
            "sum(ship)by(D.region)>=12",
            id="hard-max",
        ),
        pytest.param(
            "ship(INT)",
            "per (): sum(ship) + max(ship) <= 40",
            "max(ship)becomesahelperdecision",
            None,
            "MAX(",
            id="composed",
        ),
        pytest.param(
            "ship(INT), per D: open(BOOL)",
            "per (): sum(open * abs(ship - 5)) <= 50",
            "(open*abs(ship-5))becomesahelperdecision",
            None,
            "__abs_aux",
            id="stacked-rewrites",
        ),
        pytest.param(
            "ship(INT)",
            "when S.priority: ship IN (0, 5, 10)",
            "whenS.priority:shipIN(0,5,10)",
            "whenS.priority:(ship=0)+(ship=5)+(ship=10)=1",
            None,
            id="scoped-in-keeps-its-when",
        ),
        pytest.param(
            "ship(INT)",
            "per row: ship <= 0.2 * sum(ship) by ()",
            "ship<=0.2*sum(ship)",
            None,
            "perrow:",
            id="per-row-prints-as-bare",
        ),
        pytest.param(
            "ship(INT)",
            "per D.region: avg(ship) by (D.region) >= 10",
            "avg(ship)by(D.region)becomesasumdividedbyitsrowcount",
            None,
            None,
            id="avg",
        ),
        pytest.param(
            "ship(INT)",
            "per D.region: max(ship) by (D.region) <= 12",
            "max(ship)by(D.region)becomesaboundoneachmember",
            None,
            None,
            id="easy-max",
        ),
        pytest.param(
            "ship(INT)",
            "per D.region: max(ship) by (D.region) = 12",
            "max(ship)by(D.region)becomesaboundoneachmember" "↳max(ship)by(D.region)becomesahelperdecisionpergroup",
            "perD.region:max(ship)by(D.region)>=12",
            None,
            id="max-equality",
        ),
        pytest.param(
            "ship(INT)",
            "per (): norm(ship - 5, 1) <= 9",
            "norm(ship-5,1)becomesasumofabsolutevalues",
            "per():sum(abs(ship-5))<=9",
            None,
            id="norm-1",
        ),
        pytest.param(
            "ship(INT)",
            "per (): norm(ship - 5, 'inf') <= 9",
            "norm(ship-5,'inf')becomesamaximumofabsolutevalues",
            "per():max(abs(ship-5))<=9",
            None,
            id="norm-inf",
        ),
        pytest.param(
            "ship(INT)",
            "when S.priority: norm(ship, 0) <= 2",
            "norm(ship,0)becomesahelperdecisionperrow",
            "whenS.priority:M*(ship<>0)-ship>=0",
            "1.0*",
            id="l0-bound-is-derived",
        ),
        pytest.param(
            "ship(INT)",
            "per D.region: sum(ship) by (D.region) <> 20",
            "sum(ship)by(D.region)<>20becomesahelperdecisionchoosingbetween<and>",
            None,
            None,
            id="not-equal",
        ),
    ],
)
def test_explain_accounts_for_each_rewrite(decidb_cli, decide, clause, account, row, absent):
    """Each rewrite leaves an account line under the clause it came from, and the rows
    the solver receives name an auxiliary by what it stands for, never by `__name__` --
    an auxiliary made by an earlier rewrite included. A row that repeats the clause
    (the hard MIN/MAX carrier, printed as its reducer) is not shown again. A scoped `IN`
    keeps its front; `per row:` and an empty `by ()`, the defaults, print as a bare clause
    (D32). An automatic L0 link's bound, which stage 06 derives from the box, prints as
    `M`."""
    text = _plan(decidb_cli, _ship_query(decide, clause))
    assert account in text, text
    if row:
        assert row in text, text
    if absent:
        assert absent not in text, text


def test_explain_accounts_for_a_sum_of_squares(decidb_cli_gurobi):
    """`norm(e, 2)` lowers to a sum of squares, a quadratic row only Gurobi takes."""
    text = _plan(decidb_cli_gurobi, _ship_query("ship(INT)", "per (): norm(ship - 5, 2) <= 9"))
    assert "norm(ship-5,2)becomesasumofsquares↳per():sum(power(ship-5,2))<=9" in text, text


def test_explain_names_functions_as_the_scope_spellings_write_them(decidb_cli):
    """A function prints lower-case, as the docs write it; the
    written layer and the solver rows agree."""
    text = _plan(decidb_cli, _ship_query("ship(INT)", "when S.priority: abs(ship - 20) <= 3"))
    assert "whenS.priority:abs(ship-20)<=3" in text, text
    assert "ABS(" not in text, text


def test_explain_a_nested_objective_accounts_for_each_helper(decidb_cli):
    """A nested objective (D81) prints as written, with no upper-case `PER`, and each of its
    reducers has its account: the inner sum, a member of the MAX, is written into it, and the
    MAX is a helper the objective reads once; an inner MAX is a helper per `by` group."""
    text = _plan(
        decidb_cli, _ship_query("ship(INT)", "ship >= 1", "MINIMIZE max(per D.region: sum(ship) by (D.region))")
    )
    assert "MINIMIZEmax(perD.region:sum(ship)by(D.region))" in text, text
    assert "↳sum(ship)by(D.region)iswrittenwhereitisread,withnohelperdecision" in text, text
    assert "↳max(perD.region:sum(ship)by(D.region))becomesahelperdecision" in text, text
    assert "PER" not in text, text
    text = _plan(
        decidb_cli, _ship_query("ship(INT)", "ship >= 1", "MINIMIZE sum(per D.region: max(ship) by (D.region))")
    )
    assert "↳max(ship)by(D.region)becomesahelperdecisionpergroup" in text, text


def _analyze(cli, sql: str) -> str:
    """EXPLAIN ANALYZE's DECIDE node, as `_plan` prints it: the run adds what the data made of each clause."""
    out = cli.under(Mode(direct=DirectSolve.OFF)).execute_raw(f"EXPLAIN ANALYZE {sql}")
    assert out.returncode == 0 and not out.stderr.strip(), out.stderr
    return _BOX.sub("", out.stdout)


# Three classes of `g`, whose rows hold two, three and four values of `k` (and one `cap` each).
_CLASS_COLUMNS = ("id", "g", "h", "k", "v", "cap")
_CLASS_ROWS = (
    (1, "a", "p", 1, 3, 10),
    (2, "a", "p", 2, 4, 10),
    (3, "a", "q", 1, 5, 10),
    (4, "a", "q", 2, 2, 10),
    (5, "b", "p", 3, 6, 8),
    (6, "b", "p", 3, 1, 8),
    (7, "b", "q", 1, 7, 8),
    (8, "b", "q", 2, 3, 8),
    (9, "c", "p", 1, 2, 6),
    (10, "c", "q", 2, 5, 6),
    (11, "c", "q", 4, 4, 6),
    (12, "c", "p", 3, 6, 6),
)


def _classes_query(clause: str, objective: str = "MAXIMIZE sum(t.v * x)") -> str:
    return f"""SELECT id, x {table('t', _CLASS_COLUMNS, _CLASS_ROWS)}
        DECIDE x(INT) SUCH THAT x <= 10 AND {clause} {objective}"""


def test_explain_analyze_states_a_helper_written_where_it_is_read_once(decidb_cli):
    """A helper the run wrote where it is read has no column, so its line replaces the plan's, which says it becomes
    one; the variants line names the reducer as written, with its `by`."""
    reducer = "sum(pert.h:max(x)by(t.g,t.h))by(t.g)"
    text = _analyze(decidb_cli, _classes_query("per t.g: sum(per t.h: max(x) by (t.g, t.h)) by (t.g) <= t.cap / 2"))
    assert text.count(f"↳{reducer}iswrittenwhereitisread,withnohelperdecision") == 1, text
    assert f"↳{reducer}becomesahelperdecision" not in text, text
    assert f"↳{reducer}:6valuesfrom2classes,oneperdistinct(by(t.g,t.h))withinaclass" in text, text
    # The inner reducer keeps a column of its own, so its plan line stays.
    assert "↳max(x)by(t.g,t.h)becomesahelperdecisionpergroup" in text, text


@pytest.mark.parametrize(
    "clause, line",
    [
        # A bound that reads the data: class `a` holds two values of `k`, so the instances outnumber the classes.
        pytest.param(
            "per t.g: sum(x) <= t.k * 20",
            "↳pert.g:9constraintsfrom3classes,oneperdistinct(t.k)withinaclass",
            id="aggregate-bound-reads-data",
        ),
        pytest.param(
            "per t.g: x <= t.k + 3",
            "↳pert.g:12constraintsfrom3classes,oneperdistinct(x,t.k)withinaclass",
            id="per-row-bound-reads-data",
        ),
        # One value of `cap` in each class: one instance per class, nothing to say.
        pytest.param("per t.g: sum(x) <= t.cap", None, id="one-variant-per-class"),
        # A bound that reads no column holds no field, so its signature is empty.
        pytest.param("per t.g: sum(x) <= 20", None, id="no-field"),
    ],
)
def test_explain_analyze_counts_the_variants_of_every_per_clause(decidb_cli, clause, line):
    text = _analyze(decidb_cli, _classes_query(clause))
    if line:
        assert line in text, text
    else:
        assert "withinaclass" not in text, text


def test_explain_prints_a_frame_in_an_abs_row_as_its_selector(decidb_cli):
    """The rows of an ABS over a frame read the frame once, `else` included, not its indicator columns."""
    frame = "at(previous else 0: x) over (t.period within t.product)"
    sql = f"""SELECT id, x FROM (VALUES (1, 'A', 1), (2, 'A', 2), (3, 'B', 1)) t(id, product, period)
        DECIDE x(REAL) SUCH THAT x <= 9 AND x >= 0 MINIMIZE sum(abs(x - {frame}))"""
    text = _plan(decidb_cli, sql).replace(" ", "")
    frame = frame.replace(" ", "")
    assert f"abs(x-{frame})-x+{frame}>=0" in text, text
    assert f"abs(x-{frame})+x-{frame}>=0" in text, text
    assert ">=0.0" not in text, text


def test_explain_parenthesizes_an_or_under_an_and_in_a_reducers_when(decidb_cli):
    """AND binds tighter than OR, so the canonical reading of a clause keeps the parentheses the OR was written in."""
    text = _plan(
        decidb_cli,
        _ship_query(
            "ship(INT)", "2 <= SUM(when (D.country = 'US' OR D.region = 'East') AND S.status = 'active': ship)"
        ),
    )
    assert "≡sum(when(D.country='US'ORD.region='East')ANDS.status='active':ship)>=2" in text, text


def test_explain_prints_a_unary_plus_as_a_call(decidb_cli):
    """A unary plus is the function `+` over one operand; its canonical reading drops it."""
    text = _plan(decidb_cli, _ship_query("ship(INT)", "+ship <= 8"))
    assert "+ship<=8≡ship<=8" in text, text


def test_explain_accounts_for_the_objectives_rewrites_too(decidb_cli):
    """An ABS, a product or an AVG in the objective gets its account under the objective,
    and the rows a rewrite added for it are printed there too, not as rows no clause owns."""
    text = _plan(decidb_cli, _ship_query("ship(INT)", "ship >= 1", "MINIMIZE when S.priority: sum(abs(ship - 10))"))
    assert (
        "Objective:MINIMIZEwhenS.priority:sum(abs(ship-10))↳abs(ship-10)becomesahelperdecision"
        "↳whenS.priority:abs(ship-10)-ship>=-10"
    ) in text, text
    assert "addedbyformulation" not in text, text
    text = _plan(decidb_cli, _ship_query("ship(INT), per D: open(BOOL)", "ship >= 1", "MAXIMIZE sum(open * ship)"))
    assert "↳(open*ship)becomesahelperdecision" in text, text
    text = _plan(decidb_cli, _ship_query("ship(INT)", "ship >= 1", "MAXIMIZE when S.priority: avg(ship)"))
    assert "↳avg(ship)becomesasumdividedbyitsrowcount" in text, text
    text = _plan(
        decidb_cli, _ship_query("ship(INT)", "ship >= 1", "MINIMIZE sum(per D.region: avg(ship) by (D.region))")
    )
    assert "↳avg(ship)by(D.region)becomesasumdividedbyitsrowcount" in text, text


def test_explain_prints_no_row_that_repeats_a_per_row_clause(decidb_cli):
    """A `per row:` kept in front of a clause that shows no scope word is on no wrapper of
    the tree, so the clause's own solver row reads without it -- and repeats the clause."""
    text = _plan(
        decidb_cli,
        f"""
        SELECT id, x {table('t', T_COLUMNS, T_ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= t.cap AND per row: x >= 3 AND per row: x <= t.cap - 1
        MAXIMIZE SUM(x)""",
    )
    assert "x>=3" in text and "x<=t.cap-1" in text and "perrow:" not in text, text
    assert "↳" not in text, text


@pytest.mark.parametrize("key", ["t.region, t.depot", "t"])
def test_explain_prints_a_nested_objective_key_as_written(decidb_cli, key):
    """A nested objective's key prints as written -- not its columns in binding order, nor a
    relation spelled out column by column."""
    text = _plan(
        decidb_cli,
        f"""
        SELECT id, x {table('t', T_COLUMNS, T_ROWS)}
        DECIDE x(INT)
        SUCH THAT x <= t.cap
        MINIMIZE max(per {key}: sum(x) by ({key}))""",
    )
    written = key.replace(" ", "")
    assert f"MINIMIZEmax(per{written}:sum(x)by({written}))" in text, text
    assert f"↳max(per{written}:sum(x)by({written}))becomesahelperdecision" in text, text


# ---------------------------------------------------------------------------
# DIAGNOSE: the `group` column holds the per key value, one finding per class
# ---------------------------------------------------------------------------

#: Depots D1 and D2 lie in region E, D3 in W; x <= cap per row.
T_COLUMNS = ("id", "depot", "region", "cap")
T_ROWS = ((1, "D1", "E", 10), (2, "D1", "E", 20), (3, "D2", "E", 30), (4, "D3", "W", 15))


def _sql(clause: str, rows=T_ROWS) -> str:
    return f"""
        SELECT id, x {table('t', T_COLUMNS, rows)}
        DECIDE x(INT)
        SUCH THAT x <= t.cap AND {clause}
        MAXIMIZE SUM(x)"""


def _diagnose(cli, clause: str, scope: str = "expanded", rows=T_ROWS):
    result = _diagnose_relation.run(cli, _sql(clause, rows), scope=scope)
    assert_no_internal_leak(result, clause)
    found = _diagnose_relation.rows(result)
    assert found and all(row["state"] == "infeasible" for row in found), result.stdout
    return [row for row in found if row["edit_source"] not in ("achievable_objective",)]


def _findings(rows):
    """(group, row, edit_source) per finding: the classes a repair names. Its amounts are the elastic oracle's."""
    return sorted((row["group"], row["row"], row["edit_source"]) for row in rows)


_X, _Y = Var("x"), Var("y")
_DEPOT, _REGION = ("depot",), ("region",)
#: `x <= t.cap`: its bound reads data, so it is a virtual offset, per row when expanded.
_CAP = data("x <= t.cap", lambda s: clause(le(_X, Col("cap") + s)), key=PER_ROW)
_SIGNED = Decision("x", lb=float("-inf"))


def _knob(text, statement, key=GLOBAL, tier=edit):
    """`text` as a knob whose classes are `key`'s values, each named `t.<column> = '<value>'` (D28)."""
    label = (lambda row, column=key[0]: f"t.{column} = '{row[column]}'") if key else None
    return tier(text, statement, key=key, label=label)


def _judged(cli, solver, clause, knobs, scope="expanded", rows=T_ROWS, decisions=(Decision("x"),)):
    """`_diagnose` of `clause`, its repair judged on the elastic program of `x <= t.cap AND <knobs>`. A query that
    writes a constant floor on `x` passes `_SIGNED` (D41)."""
    found = _diagnose(cli, clause, scope, rows)
    model = AnrModel(table_rows(T_COLUMNS, rows), list(decisions))
    Elastic(model, [_CAP, *knobs], scope=scope).judge(solver, _sql(clause, rows), found)
    return found


def _region_floor(text, kind="sum", bound=100, key=_DEPOT, when=None):
    """`text`: `[when] per <key>: <kind>(x) by (t.region) >= <bound>`."""
    return _knob(
        text,
        lambda s: clause(ge(reduce(kind, _X, by=_REGION), bound - s), when=when, per=key),
        key,
    )


def test_a_per_key_finer_than_the_by_key_reports_once_per_class(decidb_cli, oracle_solver):
    """`per t.depot: sum(x) by (t.region) >= 100`: region E (D1, D2) is 40 short, W (D3)
    85. The group's finding is reported once per depot, labelled with the depot."""
    text = "per t.depot: sum(x) by (t.region) >= 100"
    findings = _findings(_judged(decidb_cli, oracle_solver, text, [_region_floor(text)]))
    assert findings == [
        ("t.depot = 'D1'", "NULL", "expanded_group"),
        ("t.depot = 'D2'", "NULL", "expanded_group"),
        ("t.depot = 'D3'", "NULL", "expanded_group"),
    ]


def test_a_hard_min_or_max_reports_once_per_class_too(decidb_cli, oracle_solver):
    """The hard half of `per t.depot: max(x) by (t.region) >= 50` is an extremum column
    with the clause's own bound on it; that row carries the group's classes like a sum's."""
    text = "per t.depot: max(x) by (t.region) >= 50"
    findings = _findings(_judged(decidb_cli, oracle_solver, text, [_region_floor(text, "max", 50)]))
    assert findings == [
        ("t.depot = 'D1'", "NULL", "expanded_group"),
        ("t.depot = 'D2'", "NULL", "expanded_group"),
        ("t.depot = 'D3'", "NULL", "expanded_group"),
    ]


def _least_cap(row):
    """`min(t.cap) by (t.region)` at the row."""
    return min(cap for _, _, region, cap in T_ROWS if region == row["region"])


_GROUPED_KINDS = {
    "per t.depot: max(t.cap * x) by (t.region) <= -10": (
        lambda s: clause(le(reduce("max", Col("cap") * _X, by=_REGION), -10 + s), per=_DEPOT),
        _DEPOT,
        edit,
    ),
    "max(t.cap * x) by (t.region) <= -10": (
        lambda s: clause(le(reduce("max", Col("cap") * _X, by=_REGION), -10 + s)),
        _REGION,
        edit,
    ),
    # Its bound reads data, so it is a virtual offset.
    "per t.region: max(x) by (t.region) <= min(t.cap) by (t.region) - 30": (
        lambda s: clause(le(reduce("max", _X, by=_REGION), Col(_least_cap) - 30 + s), per=_REGION),
        _REGION,
        data,
    ),
    "per t.depot: sum(x) + max(x) <= -5": (
        lambda s: clause(le(reduce("sum", _X) + reduce("max", _X), -5 + s), per=_DEPOT),
        _DEPOT,
        edit,
    ),
    "when t.id > 0: sum(x) + max(x) <= -5": (
        lambda s: clause(le(reduce("sum", _X) + reduce("max", _X), -5 + s), when=lambda row: row["id"] > 0),
        GLOBAL,
        edit,
    ),
}


@pytest.mark.parametrize(
    "clause_text, expected",
    [
        pytest.param(
            "per t.depot: max(t.cap * x) by (t.region) <= -10",
            [
                ("t.depot = 'D1'", "NULL", "expanded_group"),
                ("t.depot = 'D2'", "NULL", "expanded_group"),
                ("t.depot = 'D3'", "NULL", "expanded_group"),
            ],
            id="easy-max-per-key",
        ),
        pytest.param(
            "max(t.cap * x) by (t.region) <= -10",
            [("t.region = 'E'", "NULL", "expanded_group"), ("t.region = 'W'", "NULL", "expanded_group")],
            id="easy-max-no-per",
        ),
        pytest.param(
            "per t.region: max(x) by (t.region) <= min(t.cap) by (t.region) - 30",
            [("t.region = 'E'", "NULL", "expanded_group"), ("t.region = 'W'", "NULL", "expanded_group")],
            id="easy-max-group-bound",
        ),
        pytest.param(
            "per t.depot: sum(x) + max(x) <= -5",
            [
                ("t.depot = 'D1'", "NULL", "expanded_group"),
                ("t.depot = 'D2'", "NULL", "expanded_group"),
                ("t.depot = 'D3'", "NULL", "expanded_group"),
            ],
            id="composed-per-key",
        ),
        pytest.param(
            "when t.id > 0: sum(x) + max(x) <= -5",
            [("NULL", "NULL", "source_literal")],
            id="composed-no-per",
        ),
    ],
)
def test_every_grouped_clause_kind_reports_once_per_class(decidb_cli, oracle_solver, clause_text, expected):
    """An easy MIN/MAX (a bound on each member, its group's bound moving once) and a
    composed clause (one row) report like a sum: once per class of the `per` key, or per
    kept row with none, each class its own least amount (the elastic oracle). (The easy MAX scales
    its body by data: under a constant factor it is a column bound, D41.)"""
    statement, key, tier = _GROUPED_KINDS[clause_text]
    knobs = [_knob(clause_text, statement, key, tier)]
    assert _findings(_judged(decidb_cli, oracle_solver, clause_text, knobs)) == sorted(expected)
    # The query scope still folds each clause into one edit.
    folded = _findings(_judged(decidb_cli, oracle_solver, clause_text, knobs, scope="query"))
    assert len(folded) == 1 and folded[0][0] == "NULL" and folded[0][1] == "NULL", folded


def test_an_infinity_norm_echo_pastes_back(decidb_cli, oracle_solver):
    """`norm(e, 'inf')` echoes with its order quoted -- `inf` alone names a column -- so
    the suggested change binds when pasted back. The written floor makes `x` signed (D41); the norm's bound holds
    `x - 5` and `5 - x` on every row, one slack shared."""
    text = "per (): norm(x - 5, 'inf') <= 3"
    norm = Rows(
        lambda column, slack: [
            ("add_constraint", {column("x", i): sign, slack(0): -1.0}, "<=", 3.0 + 5.0 * sign)
            for i in range(len(T_ROWS))
            for sign in (1.0, -1.0)
        ]
    )
    knobs = [edit("x >= 12", lambda s: clause(ge(_X, 12 - s))), edit(text, norm)]
    rows = _judged(decidb_cli, oracle_solver, f"x >= 12 AND {text}", knobs, "query", decisions=[_SIGNED])
    change = {row["clause"]: row["suggested_change"] for row in rows}[text]
    _plan(decidb_cli, _sql(change))


@pytest.mark.smoke
def test_a_per_key_equal_to_the_by_key_reports_once_per_group(decidb_cli, oracle_solver):
    """`per t.region: ... by (t.region)`: the class is the group."""
    text = "per t.region: sum(x) by (t.region) >= 100"
    findings = _findings(_judged(decidb_cli, oracle_solver, text, [_region_floor(text, key=_REGION)]))
    assert findings == [("t.region = 'E'", "NULL", "expanded_group"), ("t.region = 'W'", "NULL", "expanded_group")]


def test_no_per_key_reports_once_per_group(decidb_cli, oracle_solver):
    """`sum(x) by (t.region) >= 100` with no `per` states one constraint on every kept row of a region, so the
    region's shortfall is reported once, named by the region (D28), not once on each of its rows."""
    text = "sum(x) by (t.region) >= 100"
    knob = _knob(text, lambda s: clause(ge(reduce("sum", _X, by=_REGION), 100 - s)), _REGION)
    findings = _findings(_judged(decidb_cli, oracle_solver, text, [knob]))
    assert findings == [("t.region = 'E'", "NULL", "expanded_group"), ("t.region = 'W'", "NULL", "expanded_group")]


def test_a_when_in_front_limits_the_classes_to_the_kept_rows(decidb_cli, oracle_solver):
    """`when t.id <> 2 per t.depot: ...`: row 2 is dropped, D1 still stands for region E
    through row 1; the shortfall counts the kept rows only."""
    text = "when t.id <> 2 per t.depot: sum(x) by (t.region) >= 100"
    knob = _region_floor(text, when=lambda row: row["id"] != 2)
    findings = _findings(_judged(decidb_cli, oracle_solver, text, [knob]))
    assert findings == [
        ("t.depot = 'D1'", "NULL", "expanded_group"),
        ("t.depot = 'D2'", "NULL", "expanded_group"),
        ("t.depot = 'D3'", "NULL", "expanded_group"),
    ]


def test_a_row_with_a_null_class_key_stands_for_no_class(decidb_cli, oracle_solver):
    """Row 2's depot is NULL: it is in no class of `per t.depot`, though its region still bounds the group. The group's
    classes are the depots of the rows that have one."""
    rows = (T_ROWS[0], (2, None, "E", 20), T_ROWS[2], T_ROWS[3])
    text = "per t.depot: sum(x) by (t.region) >= 100"
    found = _judged(decidb_cli, oracle_solver, text, [_region_floor(text)], rows=rows)
    assert _findings([row for row in found if row["edit_source"] == "expanded_group"]) == [
        ("t.depot = 'D1'", "NULL", "expanded_group"),
        ("t.depot = 'D2'", "NULL", "expanded_group"),
        ("t.depot = 'D3'", "NULL", "expanded_group"),
    ]


def test_a_per_key_that_is_null_on_every_kept_row_has_no_instance_to_diagnose(decidb_cli):
    """With every depot NULL there is no class, so the clause holds for none and the query is feasible."""
    rows = tuple((row[0], None) + row[2:] for row in T_ROWS)
    result = _diagnose_relation.run(
        decidb_cli, _sql("per t.depot: sum(x) by (t.region) >= 100", rows), scope="expanded"
    )
    found = _diagnose_relation.rows(result)
    assert [row["state"] for row in found] == ["feasible"], found


def test_a_group_keeps_its_name_when_a_later_clause_reads_its_key_on_more_rows(decidb_cli, oracle_solver):
    """The first clause reads t.region on row 4 alone, where W is its first group; the second reads it on every row,
    which renumbers the key's groups and puts E first. The first clause's finding still names W: a name holds a row of
    its group and is resolved against the key's final grouping (ResolveGroupNames)."""
    floor = "when t.region = 'W' per t.region: sum(x) by (t.region) >= 100"
    cap = "per t.region: sum(x) by (t.region) <= 1000"
    knobs = [
        _region_floor(floor, key=_REGION, when=lambda row: row["region"] == "W"),
        _knob(cap, lambda s: clause(le(reduce("sum", _X, by=_REGION), 1000 + s), per=_REGION), _REGION),
    ]
    findings = _findings(_judged(decidb_cli, oracle_solver, f"{floor} AND {cap}", knobs))
    assert findings == [("t.region = 'W'", "NULL", "expanded_group")]


@pytest.mark.smoke
def test_the_query_scope_still_folds_a_clause_into_one_edit(decidb_cli):
    """The default scope reports one clause-level edit with no group, as before."""
    findings = _findings(_diagnose(decidb_cli, "per t.depot: sum(x) by (t.region) >= 100", scope="query"))
    assert findings == [("NULL", "NULL", "source_literal")], findings


def test_per_global_is_one_class(decidb_cli, oracle_solver):
    """`per (): sum(x) by () >= 100` has one class and no key value: one finding, no group.
    The echo is the clause as written, `by ()` included."""
    text = "per (): sum(x) by () >= 100"
    knob = edit(text, lambda s: clause(ge(reduce("sum", _X), 100 - s), per=GLOBAL))
    findings = _judged(decidb_cli, oracle_solver, text, [knob])
    assert [(row["clause"], row["group"], row["row"], row["edit_source"]) for row in findings] == [
        (text, "NULL", "NULL", "source_literal")
    ]


def test_per_global_equality_reports_once(decidb_cli, oracle_solver):
    """`per (): max(t.cap * x) = -10`: its `<=` half bounds every member, and `per ()` is one
    class with no key value, so it reports once with no group or row, as `<= -10` alone
    does. An `=` on a MAX is a range, its ends moving apart (done.md)."""
    text = "per (): max(t.cap * x) = -10"
    peak = lambda: reduce("max", Col("cap") * _X)
    knob = edit(
        text,
        lambda s: clause(ge(peak(), -10 - s), per=GLOBAL),
        lambda s: clause(le(peak(), -10 + s), per=GLOBAL),
    )
    findings = _judged(decidb_cli, oracle_solver, text, [knob])
    assert _findings(findings) == [("NULL", "NULL", "source_literal")], findings


@pytest.mark.parametrize(
    "clause_text, expected",
    [
        pytest.param(
            "per t.region: abs(sum(x) by (t.region) - 100) <= 5",
            [("t.region = 'E'", "NULL", "expanded_group"), ("t.region = 'W'", "NULL", "expanded_group")],
            id="per-key",
        ),
        pytest.param(
            "per row: x >= 18",
            [("NULL", "1", "expanded_row"), ("NULL", "4", "expanded_row")],
            id="per-row",
        ),
    ],
)
def test_a_bound_folded_into_a_column_box_reports_per_class(decidb_cli, oracle_solver, clause_text, expected):
    """The optimizer folds a constant bound on a bare decision into its column box -- the
    ABS pin over a helper, a `per row:` bound -- yet the clause still reports once per
    class: E reaches 60, W 15; rows 1 and 4 fall short of 18. The `per row:` floor is written, so `x` is signed
    (D41), and it echoes bare (D32)."""
    if clause_text == "per row: x >= 18":
        knob, decisions = edit("x >= 18", lambda s: clause(ge(_X, 18 - s)), key=PER_ROW), [_SIGNED]
    else:
        gap = lambda: Abs(reduce("sum", _X, by=_REGION) - 100)
        knob = _knob(clause_text, lambda s: clause(le(gap(), 5 + s), per=_REGION), _REGION)
        decisions = [Decision("x")]
    found = _judged(decidb_cli, oracle_solver, clause_text, [knob], decisions=decisions)
    assert _findings(found) == sorted(expected)
    folded = _findings(_judged(decidb_cli, oracle_solver, clause_text, [knob], "query", decisions=decisions))
    assert len(folded) == 1 and folded[0][0] == "NULL" and folded[0][1] == "NULL", folded


def _region_caps(row):
    """`sum(t.cap) by (t.region)` at the row."""
    return sum(cap for _, _, region, cap in T_ROWS if region == row["region"])


@pytest.mark.smoke
def test_a_keyed_decision_bound_reports_per_class(decidb_cli, oracle_solver):
    """`per t.region: y >= 0` on `y` declared per region is folded into y's column box too;
    its classes are still the regions, each held below its caps' sum less 100. The written floor makes `y` signed
    (D41); the cap reads data."""
    sql = f"""
        SELECT id, x {table('t', T_COLUMNS, T_ROWS)}
        DECIDE x(INT), per t.region: y(INT)
        SUCH THAT x <= t.cap AND per t.region: y <= sum(t.cap) by (t.region) - 100
              AND per t.region: y >= 0
        MAXIMIZE SUM(x)"""
    result = _diagnose_relation.run(decidb_cli, sql, scope="expanded")
    assert_no_internal_leak(result, "keyed y")
    rows = [row for row in _diagnose_relation.rows(result) if row["edit_source"] != "achievable_objective"]
    model = AnrModel(table_rows(T_COLUMNS, T_ROWS), [Decision("x"), Decision("y", key=_REGION, lb=float("-inf"))])
    knobs = [
        _CAP,
        _knob(
            "per t.region: y <= sum(t.cap) by (t.region) - 100",
            lambda s: clause(le(_Y, Col(_region_caps) - 100 + s), per=_REGION),
            _REGION,
            data,
        ),
        _knob("per t.region: y >= 0", lambda s: clause(ge(_Y, 0 - s), per=_REGION), _REGION),
    ]
    Elastic(model, knobs, scope="expanded").judge(oracle_solver, sql, rows)
    assert _findings(rows) == [
        ("t.region = 'E'", "NULL", "expanded_group"),
        ("t.region = 'W'", "NULL", "expanded_group"),
    ]


@pytest.mark.parametrize(
    "decide_first",
    [
        pytest.param(False, id="declared_after_from"),
        pytest.param(True, id="declared_before_from"),
    ],
)
def test_a_declaration_key_is_quoted_as_written_in_a_group(decidb_cli, decide_first):
    """`per "D"."region": y(INT)` is the only place the query writes the key (the clauses write
    `region`), and a key is named where it is first written, so the group quotes the
    declaration's text. Without the declaration's span the key reprints as `D.region`. The
    split clause order (`DECIDE` before `FROM`) keeps the FROM text between the declaration
    and SUCH THAT out of every cut."""
    declaration = 'DECIDE ship(INT), per "D"."region": y(INT)'
    tail = "SUCH THAT ship <= S.demand AND per region: y >= 8 AND per region: y <= 5 MAXIMIZE SUM(ship)"
    select = "SELECT shipmentID, ship, y"
    order = (declaration, from_clause()) if decide_first else (from_clause(), declaration)
    sql = f"{select} {order[0]} {order[1]} {tail}"
    result = _diagnose_relation.run(decidb_cli, sql, scope="expanded")
    assert_no_internal_leak(result, "declaration key")
    rows = [row for row in _diagnose_relation.rows(result) if row["edit_source"] != "achievable_objective"]
    assert sorted(row["group"] for row in rows) == [
        f'"D"."region" = {region}' for region in ("'East'", "'West'")
    ], result.stdout


def test_a_kept_row_finding_offsets_the_bound_as_written(decidb_cli, oracle_solver):
    """`x >= 0.5 * sum(x) by (t.region) + 20` is canonicalized with its reducer on the
    left, so a row's own bound (20) is not in the query: each kept row's finding offsets
    the bound the user wrote."""
    text = "x >= 0.5 * sum(x) by (t.region) + 20"
    knob = data(text, lambda s: clause(ge(_X, 0.5 * reduce("sum", _X, by=_REGION) + 20 - s)), key=PER_ROW)
    rows = _judged(decidb_cli, oracle_solver, text, [knob])
    assert sorted((row["row"], row["clause"], row["edit_source"]) for row in rows) == [
        (str(i), text, "expanded_row") for i in range(1, 5)
    ]


@pytest.mark.parametrize(
    "clause, query, expanded",
    [
        pytest.param(
            "per t.depot: sum(x) by (t.region) >= 'inf'::DOUBLE",
            [("t.depot = 'D1'", "NULL"), ("t.depot = 'D2'", "NULL"), ("t.depot = 'D3'", "NULL")],
            [("t.depot = 'D1'", "NULL"), ("t.depot = 'D2'", "NULL"), ("t.depot = 'D3'", "NULL")],
            id="per-key",
        ),
        pytest.param(
            "sum(x) by (t.region) >= 'inf'::DOUBLE",
            [("NULL", "NULL")],
            [("t.region = 'E'", "NULL"), ("t.region = 'W'", "NULL")],
            id="no-per",
        ),
        pytest.param("per (): sum(x) >= 'inf'::DOUBLE", [("NULL", "NULL")], [("NULL", "NULL")], id="per-global"),
    ],
)
def test_an_unreachable_bound_names_its_classes(decidb_cli_gurobi, decidb_cli_highs, clause, query, expanded):
    """An unreachable bound names the values of its `per` key in either scope -- never the
    `by` groups (E, W) -- and the kept rows of a clause with no `per` key in the expanded
    scope only. The model is answered before any backend, so both give the same names."""
    for cli in (decidb_cli_gurobi, decidb_cli_highs):
        for scope, expected in (("query", query), ("expanded", expanded)):
            rows = _diagnose(cli, clause, scope=scope)
            assert all(row["edit_source"] == "unreachable_bound" for row in rows), rows
            assert sorted((row["group"], row["row"]) for row in rows) == expected, (scope, rows)


def test_an_absorbed_bound_shares_no_slack_with_a_composed_clause(decidb_cli, oracle_solver):
    """`per row: w <= 5` is folded into w's column box and reaches the repair model as its
    own rows, numbered among the clauses; the composed clause's row is numbered after all
    of them. Moving the `<>` clauses into indicator rows used to land the composed row on
    the bound's id, and the bound -- no part of the conflict -- was named in its place."""
    sql = """
        SELECT k, x, y, z FROM (VALUES (1), (2)) t(k)
        DECIDE x(INT), y(INT), z(INT), w(INT)
        SUCH THAT x <= 10 AND y <= 10 AND z <= 10 AND x <> 3 AND y <> 3 AND z <> 3
              AND SUM(z) >= 10 AND SUM(z) >= 9 AND per row: w <= 5 AND MAX(y) + SUM(z) <= 4
        MAXIMIZE SUM(x)"""
    result = _diagnose_relation.run(decidb_cli, sql)
    assert_no_internal_leak(result, "composed and absorbed")
    rows = [row for row in _diagnose_relation.rows(result) if row["edit_source"] != "achievable_objective"]
    x, y, z, w = (Var(name) for name in "xyzw")
    model = AnrModel([{"k": 1}, {"k": 2}], [Decision(name) for name in "xyzw"])
    knobs = [
        *(edit(f"{v.name} <= 10", lambda s, v=v: clause(le(v, 10 + s))) for v in (x, y, z)),
        *(drop(f"{v.name} <> 3", lambda s, v=v: clause(ne(v, 3))) for v in (x, y, z)),
        edit("SUM(z) >= 10", lambda s: clause(ge(reduce("sum", z), 10 - s), per=GLOBAL)),
        edit("SUM(z) >= 9", lambda s: clause(ge(reduce("sum", z), 9 - s), per=GLOBAL)),
        edit("w <= 5", lambda s: clause(le(w, 5 + s))),
        edit("MAX(y) + SUM(z) <= 4", lambda s: clause(le(reduce("max", y) + reduce("sum", z), 4 + s), per=GLOBAL)),
    ]
    Elastic(model, knobs).judge(oracle_solver, sql, rows)
    assert sorted(row["clause"] for row in rows) == ["MAX(y) + SUM(z) <= 4", "SUM(z) >= 10"], rows


@pytest.mark.parametrize("clause_text", ["min(x) <= 12", "per (): min(x) <= 12"])
def test_a_min_bound_over_a_keyed_decision_is_diagnosed(decidb_cli, oracle_solver, clause_text):
    """`x >= 15` floors every keyed `x`, so `min(x) <= 12` must rise; it once went undiagnosed. Moving the floor
    instead costs the same; stage 2 picks the bound, which leaves the objective higher. The written floor makes `x`
    signed (D41)."""
    sql = f"""
        SELECT id, x {table('t', T_COLUMNS, T_ROWS)}
        DECIDE per t.depot: x(INT) SUCH THAT x >= 15 AND x <= 20 AND {clause_text}
        MAXIMIZE SUM(x)"""
    result = _diagnose_relation.run(decidb_cli, sql)
    assert_no_internal_leak(result, clause_text)
    rows = [row for row in _diagnose_relation.rows(result) if row["edit_source"] != "achievable_objective"]
    model = AnrModel(table_rows(T_COLUMNS, T_ROWS), [Decision("x", key=_DEPOT, lb=float("-inf"))])
    per = GLOBAL if clause_text.startswith("per ()") else PER_ROW
    knobs = [
        edit("x >= 15", lambda s: clause(ge(_X, 15 - s))),
        edit("x <= 20", lambda s: clause(le(_X, 20 + s))),
        edit(clause_text, lambda s: clause(le(reduce("min", _X), 12 + s), per=per)),
    ]
    Elastic(model, knobs).judge(oracle_solver, sql, rows)
    assert [row["clause"] for row in rows] == [clause_text], rows


_COMPOSED = "per (): sum(x) + max(x) <= -5"
_NOT_NEGATIVE = "x <> -1 AND x <> -2 AND x <> -3 AND x <> -4 AND x <> -5"


def _composed_knobs():
    """`_NOT_NEGATIVE AND _COMPOSED AND per row: x >= 18`: the `<>` are drop-only, the floor echoes bare (D32)."""
    return [
        *(drop(f"x <> -{k}", lambda s, k=k: clause(ne(_X, -k))) for k in range(1, 6)),
        edit(_COMPOSED, lambda s: clause(le(reduce("sum", _X) + reduce("max", _X), -5 + s), per=GLOBAL)),
        edit("x >= 18", lambda s: clause(ge(_X, 18 - s)), key=PER_ROW),
    ]


def test_a_dropped_ne_leaves_the_composed_clause_its_own_slack(decidb_cli, oracle_solver):
    """The five `x <> -k` hold for every x >= 0, so formulation drops them without a row;
    the composed clause's repair id used to land on `per row: x >= 18`'s then, and the bound
    was reported alone with a repair that left the composed clause broken. The written floor makes `x` signed
    (D41)."""
    text = f"{_NOT_NEGATIVE} AND {_COMPOSED} AND per row: x >= 18"
    rows = _judged(decidb_cli, oracle_solver, text, _composed_knobs(), "query", decisions=[_SIGNED])
    assert sorted(row["clause"] for row in rows) == [_COMPOSED, "x >= 18"], rows


def test_a_slack_a_hair_above_a_whole_number_reads_as_it(decidb_cli, oracle_solver):
    """BUG-11: HiGHS returns the composed clause's slack as 5.0000000000000853, and rounding it up a tick
    reported `<= 1e-05` (amount 5.00001). Noise within the solver's feasibility tolerance is the clean number: the
    least amount is whole (the elastic oracle), and so is the one reported."""
    text = f"{_NOT_NEGATIVE} AND {_COMPOSED} AND per row: x >= 18"
    rows = _judged(decidb_cli, oracle_solver, text, _composed_knobs(), decisions=[_SIGNED])
    composed = [row for row in rows if row["clause"] == _COMPOSED]
    assert len(composed) == 1 and float(composed[0]["amount"]).is_integer(), rows


#: A written bound that is neither a constant nor a query-wide value is a virtual offset (done.md, "Slack-scope
#: policy"), per row when expanded.
_OFFSET_BOUNDS = {
    "x > sum(x) by (t.region) + 3": lambda s: clause(gt(_X, reduce("sum", _X, by=_REGION) + 3 - s)),
    "x = 0.5 * sum(x) by (t.region) + 20": lambda s: clause(eq(_X, 0.5 * reduce("sum", _X, by=_REGION) + 20 + s)),
}


@pytest.mark.parametrize(
    "clause_text",
    [
        pytest.param("x > sum(x) by (t.region) + 3", id="strict"),
        pytest.param(
            "x = 0.5 * sum(x) by (t.region) + 20",
            id="equal",
            marks=pytest.mark.xfail(
                strict=True,
                reason="BUG-?: an `=` clause's amount is its magnitude, not the signed net s+ - s- (done.md)",
            ),
        ),
    ],
)
def test_an_offset_bound_keeps_its_operator_and_moves_the_right_way(decidb_cli, oracle_solver, clause_text):
    """An offset over the written bound echoes the clause as written: a strict `>` stays
    strict -- its row was stepped onto the lattice, and the written bound moves by the same
    amount -- and an `=` moves by its signed slack, down here, since `0.5 * sum + 20` must
    fall to meet each row. The query scope's edit binds when pasted back."""
    knob = data(clause_text, _OFFSET_BOUNDS[clause_text], key=PER_ROW)
    rows = _judged(decidb_cli, oracle_solver, clause_text, [knob])
    assert [row["clause"] for row in rows] == [clause_text] * len(T_ROWS), rows
    folded = _judged(decidb_cli, oracle_solver, clause_text, [knob], "query")
    assert [row["clause"] for row in folded] == [clause_text], folded
    _plan(decidb_cli, _sql(folded[0]["suggested_change"]))


def test_the_unbounded_remedy_names_a_key_column_as_written(decidb_cli, oracle_solver):
    """The cap DIAGNOSE prescribes for an unbounded slice names the column as the clause
    does -- `t.depot`, a key column, already SQL -- so it pastes back and binds, and with any cap in its place the
    query is bounded (the language oracle)."""
    sql = f"""
        SELECT id, x {table('t', T_COLUMNS, T_ROWS)}
        DECIDE x(INT)
        SUCH THAT when t.region = 'E': x <= t.cap AND per t.depot: sum(x) by (t.depot) >= 1
        MAXIMIZE SUM(x)"""
    result = _diagnose_relation.run(decidb_cli, sql)
    assert_no_internal_leak(result, "unbounded remedy")
    assert [(row["state"], row["suggested_change"]) for row in _diagnose_relation.rows(result)] == [
        ("unbounded", "when t.depot = 'D3': x <= <cap>")
    ], result.stdout
    _plan(decidb_cli, sql.replace("MAXIMIZE", "AND when t.depot = 'D3': x <= 7 MAXIMIZE"))
    model = AnrModel(table_rows(T_COLUMNS, T_ROWS), [Decision("x")])
    clauses = [
        clause(le(_X, Col("cap")), when=lambda row: row["region"] == "E"),
        clause(ge(reduce("sum", _X, by=_DEPOT), 1), per=_DEPOT),
        clause(le(_X, 7), when=lambda row: row["depot"] == "D3"),
    ]
    capped = model.solve(oracle_solver, clauses, Objective(ObjSense.MAXIMIZE, reduce("sum", _X)))
    assert capped.status == SolverStatus.OPTIMAL, capped


def _squares(instances):
    """`sum(power(x - 20, 2)) <= 4` as quadratic rows, one per `(members, anchor)` of `instances`: the rows it sums
    and the row whose class's slack it takes. Expanded, sum(x²) - 40 sum(x) - s <= 4 - 400 n."""
    return Rows(
        lambda column, slack: [
            (
                "add_quadratic_constraint",
                {**{column("x", i): -40.0 for i in members}, slack(anchor): -1.0},
                {(column("x", i),) * 2: 1.0 for i in members},
                "<=",
                4.0 - 400.0 * len(members),
            )
            for members, anchor in instances
        ]
    )


_EAST, _WEST = [0, 1, 2], [3]
#: Each quadratic clause: the text it echoes, its rows as `(members, anchor)`, and the key of its classes. A
#: `per t.depot` row stands at each depot (D1 at row 1, D2 at row 3) and sums its region; `per row:` echoes bare (D32).
_QUADRATICS = {
    "per t.depot: sum(power(x - 20, 2)) by (t.region) <= 4": (
        "per t.depot: sum(power(x - 20, 2)) by (t.region) <= 4",
        [(_EAST, 0), (_EAST, 2), (_WEST, 3)],
        _DEPOT,
    ),
    "sum(power(x - 20, 2)) by (t.region) <= 4": (
        "sum(power(x - 20, 2)) by (t.region) <= 4",
        [(_EAST, 0), (_WEST, 3)],
        _REGION,
    ),
    "per row: power(x - 20, 2) <= 4": ("power(x - 20, 2) <= 4", [([i], i) for i in range(4)], PER_ROW),
}


def _quadratic(text):
    echo, instances, key = _QUADRATICS[text]
    return _knob(echo, _squares(instances), key)


@pytest.mark.parametrize(
    "clause_text, expected",
    [
        pytest.param(
            "per t.depot: sum(power(x - 20, 2)) by (t.region) <= 4",
            [
                ("t.depot = 'D1'", "NULL", "expanded_group"),
                ("t.depot = 'D2'", "NULL", "expanded_group"),
                ("t.depot = 'D3'", "NULL", "expanded_group"),
            ],
            id="per-key",
        ),
        pytest.param(
            "sum(power(x - 20, 2)) by (t.region) <= 4",
            [("t.region = 'E'", "NULL", "expanded_group"), ("t.region = 'W'", "NULL", "expanded_group")],
            id="no-per",
        ),
        pytest.param(
            "per row: power(x - 20, 2) <= 4",
            [("NULL", "1", "expanded_row"), ("NULL", "4", "expanded_row")],
            id="per-row",
        ),
    ],
)
def test_a_quadratic_clause_reports_per_class(decidb_cli_gurobi, oracle_solver, clause_text, expected):
    """A quadratic row keeps its own slack (I2.d) and, in the expanded scope, reports the
    classes it stands for like any other row, each its own least amount (the elastic oracle). Gurobi only: a
    quadratic row."""
    rows = _judged(decidb_cli_gurobi, oracle_solver, clause_text, [_quadratic(clause_text)])
    assert _findings(rows) == sorted(expected), rows


def test_a_quadratic_edit_over_every_group_names_none(decidb_cli_gurobi, oracle_solver):
    """In the query scope `sum(power(x - 20, 2)) by (t.region) <= 4` is one edit over regions E and W, so it names no
    group, as a linear clause's edit does (ReadElasticEdits, the quadratic query-scope branch)."""
    text = "sum(power(x - 20, 2)) by (t.region) <= 4"
    findings = _findings(_judged(decidb_cli_gurobi, oracle_solver, text, [_quadratic(text)], "query"))
    assert findings == [("NULL", "NULL", "source_literal")], findings


def test_a_per_row_quadratic_clause_names_each_class(decidb_cli_gurobi):
    """`per t.depot: power(y - 20, 2) <= 4` over a decision keyed by depot is one quadratic row per depot (the
    per-row quadratic site of SolverModel::Build). In the expanded scope D1 (y <= 10) and D3 (y <= 15) each fall
    short and each finding names its depot."""
    sql = f"""
        SELECT id, y {table('t', T_COLUMNS, T_ROWS)}
        DECIDE per t.depot: y(INT)
        SUCH THAT y <= t.cap AND per t.depot: power(y - 20, 2) <= 4
        MAXIMIZE SUM(y)"""
    rows = _diagnose_relation.rows(_diagnose_relation.run(decidb_cli_gurobi, sql, scope="expanded"))
    groups = sorted((row["group"], row["edit_source"]) for row in rows if row["clause"] != "NULL")
    assert groups == [("t.depot = 'D1'", "expanded_group"), ("t.depot = 'D3'", "expanded_group")], rows


def test_diagnose_echo_of_a_decision_beside_its_reducer_pastes_back(decidb_cli, oracle_solver):
    """`per row: x >= 0.5 * sum(x) by () + 1` echoes as the bare clause it means (D32),
    and the suggested change binds when pasted back: a bare clause follows the scope rules (D30)."""
    echo = "x >= 0.5 * sum(x) + 1"
    knob = data(echo, lambda s: clause(ge(_X, 0.5 * reduce("sum", _X) + 1 - s)), key=PER_ROW)
    rows = _judged(decidb_cli, oracle_solver, "per row: x >= 0.5 * sum(x) by () + 1", [knob], "query")
    assert [row["clause"] for row in rows] == [echo], rows
    _plan(decidb_cli, _sql(rows[0]["suggested_change"]))


def test_diagnose_names_functions_as_the_scope_spellings_write_them(decidb_cli, oracle_solver):
    """A clause's echo prints its functions lower-case."""
    text = "when t.id = 1: abs(x - 50) <= 3"
    knob = edit(text, lambda s: clause(le(Abs(_X - 50), 3 + s), when=lambda row: row["id"] == 1))
    rows = _judged(decidb_cli, oracle_solver, text, [knob], "query")
    assert [row["clause"] for row in rows] == [text], rows


@pytest.mark.parametrize(
    "clause, quoted",
    [
        pytest.param("per row: x >= 'inf'::DOUBLE", "x >= inf", id="per-row"),
        pytest.param("when t.id > 1: x >= 'inf'::DOUBLE", "when t.id > 1: x >= inf", id="when"),
    ],
)
def test_an_unreachable_bound_quotes_the_scope_in_front(decidb_cli_highs, clause, quoted):
    """A bound no value can reach is named as it is written: the scope in front, not
    trailing after it with its colon. HiGHS cannot load such a row, so this is the
    verdict reached before any backend reads the model."""
    rows = _diagnose(decidb_cli_highs, clause, scope="query")
    assert [(row["clause"], row["edit_source"]) for row in rows] == [(quoted, "unreachable_bound")], rows


def test_a_finding_names_a_class_by_its_value_wherever_its_row_lies(decidb_cli):
    """2500 classes of two rows each, past the first chunk of the data: every class is named by its own value, so a
    value read at the wrong row of the data names the wrong class."""
    sql = """
        SELECT id, x FROM (SELECT id, id // 2 AS k FROM range(5000) r(id)) t
        DECIDE x(BOOL) SUCH THAT per t.k: sum(x) by (t.k) >= 3 MAXIMIZE SUM(x)"""
    rows = _diagnose_relation.rows(_diagnose_relation.run(decidb_cli, sql, scope="expanded"))
    named = sorted(row["group"] for row in rows if row["edit_source"] == "expanded_group")
    assert named == sorted(f"t.k = {k}" for k in range(2500)), named[:20]
