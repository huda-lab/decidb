"""The solver consumes the bottom-up E/G/O values, including an altered child value."""

import json
import math
import os
import re
import subprocess

import pytest

from suites.language.scope_cases import answer, scope_solver  # noqa: F401 -- fixture
from testkit.harness.config import scaled
from testkit.judge.answer import judge_language, judge_rows
from testkit.judge.errors import assert_error_text
from testkit.oracle.language import GLOBAL, AnrModel, At, Col, Decision, Objective, Over, Range, Var, clause, le
from testkit.oracle.language import lift, ne, next_, previous, reduce
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import ORACLE_GAP

X = Var("x")
#: An INT decision on each row.
X_INT = [Decision("x")]
MAXIMIZE_X = Objective(ObjSense.MAXIMIZE, reduce("sum", X))


def _judged(cli, solver, sql, rows, decisions, clauses, objective, warnings=()):
    """DeciDB's answer to `sql`, read by `id`, judged by the language oracle over `rows`: every generated instance
    holds and the objective reaches the oracle's optimum."""
    model = AnrModel(rows, decisions)
    found = sorted(answer(cli, sql, warnings), key=lambda row: row["id"])
    expected = model.solve(solver, clauses, objective)
    assert expected.status == SolverStatus.OPTIMAL
    assert judge_language(model, found, clauses, objective) == pytest.approx(expected.objective, abs=ORACLE_GAP)


SUM_QUERY = """SELECT id,x FROM (VALUES (1,2),(2,3)) t(id,d)
    DECIDE per (): x(REAL) SUCH THAT x <= sum(t.d) MAXIMIZE x ORDER BY id"""


def debugged(cli, items, query=SUM_QUERY, *flags):
    """The query in a process of its own with `decide_debug` set to `items`: the dumps print internal names, which the
    wrapper's user-output guard refuses."""
    return subprocess.run(
        [cli.exe, *flags, "-c", f"SET decide_direct_solve='off'; SET decide_debug = '{items}'; {query}"],
        env={**os.environ, **(cli.env or {})},
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_changing_a_data_child_changes_the_answer(decidb_cli, scope_solver):
    """L7: changing the computed SUM to 8 must flow through the parent and into the solver's bound (`inject`)."""
    original = debugged(decidb_cli, "tree", SUM_QUERY, "-json")
    assert original.returncode == 0, original.stderr
    # Find the data G through the actual graph, instead of relying on a fixed planner node number.
    node = re.search(r"(?m)^\s*(\d+) G .*", original.stderr)
    assert node, original.stderr
    changed = debugged(decidb_cli, f"tree,inject={node[1]}:data:8", SUM_QUERY, "-json")
    assert changed.returncode == 0, changed.stderr
    # The original answer against `x <= sum(t.d)`, the changed one against the bound the injection gives the G: 8.
    x = Var("x")
    model = AnrModel([{"id": 1, "d": 2}, {"id": 2, "d": 3}], [Decision("x", GLOBAL, VarType.CONTINUOUS)])
    maximize = Objective(ObjSense.MAXIMIZE, x)
    for out, bound in ((original, reduce("sum", Col("d"))), (changed, 8)):
        clauses = [clause(le(x, bound))]
        expected = model.solve(scope_solver, clauses, maximize)
        assert expected.status == SolverStatus.OPTIMAL
        reached = judge_language(model, json.loads(out.stdout), clauses, maximize)
        assert reached == pytest.approx(expected.objective, abs=ORACLE_GAP)
    # A node that computes no data value, the clause's root, takes no stand-in, so the change above reached the G.
    root = re.search(r"(?m)^\s*(\d+) E root .*", original.stderr)
    refused = debugged(decidb_cli, f"inject={root[1]}:data:8", SUM_QUERY, "-json")
    assert_error_text(refused.stderr, kind="Invalid Input Error", word="computes no data value")


def test_an_injection_names_a_node_of_the_tree(decidb_cli):
    """The tree has four nodes: `inject` of a fifth is refused where the tree is read."""
    refused = debugged(decidb_cli, "inject=99:data:8")
    assert_error_text(refused.stderr, kind="Invalid Input Error", word="outside this tree")


@pytest.mark.parametrize(
    "items, at, word",
    [
        pytest.param("bogus", "bogus", "unknown item", id="an-item-no-one-knows"),
        pytest.param("bogus=1", "bogus=1", "unknown item", id="a-setting-no-one-knows"),
        pytest.param("chunk=x", None, "chunk must be", id="a-chunk-that-is-no-number"),
        pytest.param("chunk=", None, "chunk must be", id="a-chunk-with-no-digits"),
        pytest.param("chunk=-1", None, "chunk must be", id="a-chunk-with-a-sign"),
        pytest.param("chunk=0", None, "chunk must be", id="a-chunk-of-no-rows"),
        pytest.param("chunk=2049", None, "chunk must be", id="a-chunk-past-a-vector"),
        pytest.param("inject=1:data", None, "inject must be", id="an-injection-without-a-value"),
        pytest.param("inject=1:text:5", None, "inject must be", id="an-injection-of-no-data"),
        pytest.param("inject=x:data:5", None, "inject must be", id="an-injection-at-no-node"),
    ],
)
def test_a_bad_debug_item_is_refused_when_the_option_is_set(decidb_cli, items, at, word):
    """Like `decide_direct_solve`, `decide_debug` refuses what it cannot read at SET, not when a query reads it."""
    refused = subprocess.run(
        [decidb_cli.exe, "-c", f"SET decide_debug = '{items}'"],
        env={**os.environ, **(decidb_cli.env or {})},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert_error_text(refused.stderr, kind="Invalid Input Error", at=at, word=word)


def test_the_debug_items_are_a_comma_list_read_as_written(decidb_cli):
    """Blanks around an item and an empty item are ignored, and an item's name is read in either case."""
    result = debugged(decidb_cli, " TREE , ,chunk=7,")
    assert result.returncode == 0 and "DECIDB_TREE_BEGIN" in result.stderr, result.stderr


def test_values_prints_what_each_node_computes_on_its_entries(decidb_cli):
    """`values` (DecideTreeColumns::Dump): the operand holds the two demands, and the clause's row reads the sum
    (5) the G above them folds."""
    result = debugged(decidb_cli, "values")
    assert result.returncode == 0, result.stderr
    values = result.stderr.split("DECIDB_VALUES_BEGIN\n", 1)[1].split("DECIDB_VALUES_END", 1)[0]
    operand = re.search(
        r"(?m)^node \d+ sum\(t\.d\) operand\n  row 0 -> 2 instance 0\n  row 1 -> 3 instance 1\n", values
    )
    assert operand, values
    clause = re.search(r"(?m)^node \d+ x <= sum\(t\.d\)\n  row 0 -> [^\n]*\b5\.0\b", values)
    assert clause, values


def test_each_dump_asked_for_is_printed_once(decidb_cli):
    """The four dumps of one query, asked for together: each prints once, and the values show the clause's row."""
    result = debugged(decidb_cli, "tree,bodies,containers,values")
    assert result.returncode == 0, result.stderr
    for dump in ("TREE", "BODIES", "CONTAINERS", "VALUES"):
        assert result.stderr.count(f"DECIDB_{dump}_BEGIN") == 1, result.stderr
    assert " x <= sum(t.d)\n  row 0 -> " in result.stderr, result.stderr


DUMP_ROWS = (
    "(VALUES (1, 'a', 3.0::DOUBLE, 2.0, true), (2, 'a', 5.0, 1.0, false), (3, 'b', 1.0, 4.0, true)) t(id, g, c, w, p)"
)

#: One query per shape of node or program the dumps print differently, each naming the printer arm no other case
#: reaches (decide_tree.cpp ToString, decide_tree_compile.cpp BodiesToString and its helpers, decide_descent.cpp Step).
DUMP_SHAPES = {
    # An O node: ToString's FRAME arm, Step's FRAME arms (a row's `@position`), a hole reading the frame's column.
    "a-frame": ("DECIDE x(REAL)", "x <= 9 AND x <= at(previous else t.w: t.c) over (t.id)"),
    # A range's `else`: BodiesToString's fallback.
    "a-range-else": ("DECIDE x(REAL)", "x <= 9 AND x <= sum(from previous to next else t.w: x) over (t.id)"),
    # A bound that reads a frame and may differ within a group: RoleName's TIGHTEST_BOUND.
    "a-tightest-bound": (
        "DECIDE x(REAL)",
        "x <= 9 AND sum(x) by (t.g) <= at(previous else 10: t.c) over (t.id within t.g)",
    ),
    # An F node of an ABS that needs no Big-M: ToString's FUNCTION and ABS arms, no indicator.
    "an-abs": ("DECIDE x(REAL), y(REAL)", "x <= 9 AND x >= abs(y)"),
    # An F node of a Boolean product: ToString's BOOLEAN_PRODUCT arm; the helper of a sum under it, Head's
    # members.
    "a-boolean-product": ("DECIDE x(INT), b(BOOL)", "x <= 9 AND x + b * sum(when t.p: x) by (t.g) <= 5"),
    # A query-wide scale, read as a program column of its operand: ProgramLines' columns.
    "a-program-column": ("DECIDE x(REAL)", "x <= 9 AND (SELECT 2.0) * sum(t.c * x) by (t.g) <= 5"),
    # A key of two columns: the containers' and Step's keys printed with a value after the first.
    "a-key-of-two-columns": ("DECIDE x(INT)", "x <= 9 AND per t.g, t.p: sum(x) <= 3"),
    # A G whose key extends its parent's: Step's `parent/key` arm.
    "a-key-under-its-parent": (
        "DECIDE x(INT)",
        "x <= 9 AND per t.g: sum(when t.p per t.id: max(x) by (t.id)) by (t.g) <= 5",
    ),
}


_DUMP_RECORDS = [
    {"id": 1, "g": "a", "c": 3.0, "lnc": math.log(3.0), "w": 2.0, "p": True},
    {"id": 2, "g": "a", "c": 5.0, "lnc": math.log(5.0), "w": 1.0, "p": False},
    {"id": 3, "g": "b", "c": 1.0, "lnc": math.log(1.0), "w": 4.0, "p": True},
]
_REAL_X = [Decision("x", var_type=VarType.CONTINUOUS)]
#: The shapes the language oracle states, as their decisions and clauses over `_DUMP_RECORDS`. The ABS shape and the
#: Boolean product print a decision the answer leaves out, and the key under its parent nests a `per` the oracle's
#: reducer does not take, so their answers are compared between the two runs only.
DUMP_ORACLES = {
    "a-frame": (_REAL_X, [clause(le(X, 9)), clause(le(X, At(previous(), Col("c"), Over("id"), Col("w"))))]),
    "a-range-else": (
        _REAL_X,
        [clause(le(X, 9)), clause(le(X, Range("sum", previous(), next_(), X, Over("id"), fallback=Col("w"))))],
    ),
    "a-tightest-bound": (
        _REAL_X,
        [
            clause(le(X, 9)),
            clause(le(reduce("sum", X, by=("g",)), At(previous(), Col("c"), Over("id", within=("g",)), lift(10)))),
        ],
    ),
    "a-program-column": (_REAL_X, [clause(le(X, 9)), clause(le(2.0 * reduce("sum", Col("c") * X, by=("g",)), 5))]),
    "a-key-of-two-columns": (X_INT, [clause(le(X, 9)), clause(le(reduce("sum", X), 3), per=("g", "p"))]),
}


@pytest.mark.parametrize("shape", list(DUMP_SHAPES))
def test_every_dump_on_leaves_the_answer_as_it_was(decidb_cli, scope_solver, shape):
    """The dumps read the tree and its containers and change nothing: with every one on, the query answers what it
    answers with `decide_debug` empty, and each dump is printed. No printed text is pinned. The answer with the dumps
    off is judged by the language oracle where it states the shape."""
    decide, written = DUMP_SHAPES[shape]
    query = f"SELECT id, x FROM {DUMP_ROWS} {decide} SUCH THAT {written} MAXIMIZE sum(x) ORDER BY id"
    plain = debugged(decidb_cli, "", query, "-json")
    dumped = debugged(decidb_cli, "tree,bodies,containers,values,steps", query, "-json")
    assert plain.returncode == 0 and dumped.returncode == 0, (plain.stderr, dumped.stderr)
    assert json.loads(dumped.stdout) == json.loads(plain.stdout)
    if shape in DUMP_ORACLES:
        decisions, clauses = DUMP_ORACLES[shape]
        model = AnrModel(_DUMP_RECORDS, decisions)
        expected = model.solve(scope_solver, clauses, MAXIMIZE_X)
        assert expected.status == SolverStatus.OPTIMAL
        reached = judge_language(model, json.loads(plain.stdout), clauses, MAXIMIZE_X)
        assert reached == pytest.approx(expected.objective, abs=ORACLE_GAP)
    for dump in ("TREE", "BODIES", "CONTAINERS", "VALUES", "STEP"):
        assert f"DECIDB_{dump}_BEGIN" in dumped.stderr, dumped.stderr


def test_steps_print_the_containers_after_each_piece_the_descent_reads(decidb_cli):
    """`steps` at `chunk=1` is the deck's animation: after row 1 the sum's group holds row 0, after row 2 both."""
    result = debugged(decidb_cli, "steps,chunk=1")
    assert result.returncode == 0, result.stderr
    steps = re.findall(r"DECIDB_STEP_BEGIN (\d+)\n(.*?)DECIDB_STEP_END", result.stderr, re.DOTALL)
    assert [int(rows) for rows, _ in steps] == [1, 2], result.stderr
    assert [re.search(r"(?m)^node \d+ G: \(\) -> (\{[^}]*\})$", step)[1] for _, step in steps] == ["{0}", "{0, 1}"]


#: Each query reaches one arm of the descent's nesting rule (decide_descent.cpp, Visit: an E's classes lie within the
#: group it feeds, a G's or O's groups within none), with its rows, clauses and objective for the language oracle.
#: The default suite runs flat.
NESTING_CASES = {
    # The G arm. `max(t.v) by (t.r)` is p: 30, q: 6, so the row bounds are 30, 6, 30, 6, and S3's hidden min over
    # each class of t.g bounds a and b by 6. Grouped within that min's slot, a read only its own rows (10, 4) and
    # got 4.
    "a-generated-bound-opens-no-level": (
        """SELECT id, x FROM (VALUES (1, 'a', 'p', 10), (2, 'a', 'q', 4), (3, 'b', 'p', 30), (4, 'b', 'q', 6))
        t(id, g, r, v) DECIDE x(INT) SUCH THAT x <= 100 AND per t.g: sum(x) by (t.g) <= max(t.v) by (t.r)
        MAXIMIZE SUM(t.id * x) ORDER BY id""",
        [
            {"id": 1, "g": "a", "r": "p", "v": 10},
            {"id": 2, "g": "a", "r": "q", "v": 4},
            {"id": 3, "g": "b", "r": "p", "v": 30},
            {"id": 4, "g": "b", "r": "q", "v": 6},
        ],
        [
            clause(le(X, 100)),
            clause(le(reduce("sum", X, by=("g",)), reduce("max", Col("v"), by=("r",))), per=("g",)),
        ],
        Objective(ObjSense.MAXIMIZE, reduce("sum", Col("id") * X)),
    ),
    # The E arm. Group a counts its one class k1 once (5); b counts k1 and k2 (5 + 7 = 12). With b's k1 class in a's,
    # b would read 7.
    "a-class-lies-in-the-group-it-feeds": (
        """SELECT id, x FROM (VALUES (1, 'a', 'k1', 5), (2, 'a', 'k1', 5), (3, 'b', 'k1', 5), (4, 'b', 'k2', 7))
        t(id, g, k, v) DECIDE x(INT) SUCH THAT x <= sum(per t.k: t.v) by (t.g) MAXIMIZE SUM(x) ORDER BY id""",
        [
            {"id": 1, "g": "a", "k": "k1", "v": 5},
            {"id": 2, "g": "a", "k": "k1", "v": 5},
            {"id": 3, "g": "b", "k": "k1", "v": 5},
            {"id": 4, "g": "b", "k": "k2", "v": 7},
        ],
        [clause(le(X, reduce("sum", Col("v"), per=("k",), by=("g",))))],
        MAXIMIZE_X,
    ),
}


@pytest.mark.parametrize("case", list(NESTING_CASES))
def test_the_tree_nesting_rule(decidb_cli, scope_solver, case):
    sql, rows, clauses, objective = NESTING_CASES[case]
    _judged(decidb_cli, scope_solver, "SET decide_direct_solve='off'; " + sql, rows, X_INT, clauses, objective)


Y = Var("y")
#: Each query reaches a rule of the tree builder's sigma (decide_tree.cpp, Lower's `carried`) that no other case
#: reaches, with its rows, decisions, clauses and objective for the language oracle: the columns a generated NULL test
#: reads are carried, never fields (D83).
SIGNATURE_CASES = {
    # A member test reads a NOCASE key's raw spelling: y has the classes {a, A} and {b}, so y_a + y_b <= 12. The
    # oracle's rows hold the key as NOCASE compares it. Reading g as a field counted y_a once per spelling.
    "a-member-test-is-no-field": (
        """SELECT id, y FROM (SELECT id, g COLLATE NOCASE AS g, p FROM (VALUES (1, 'a', 5.0), (2, 'A', 4.0),
        (3, 'b', 3.0)) v(id, g, p)) t DECIDE per t.g: y(INT) SUCH THAT y <= 10 AND sum(per t.g: y) <= 12
        MAXIMIZE sum(t.p * y) ORDER BY id""",
        [{"id": 1, "g": "a", "p": 5.0}, {"id": 2, "g": "a", "p": 4.0}, {"id": 3, "g": "b", "p": 3.0}],
        [Decision("y", ("g",))],
        [clause(le(Y, 10)), clause(le(reduce("sum", Y, per=("g",)), 12))],
        Objective(ObjSense.MAXIMIZE, reduce("sum", Col("p") * Y)),
    ),
}


@pytest.mark.parametrize("case", list(SIGNATURE_CASES))
def test_the_tree_signature_carries_null_tests(decidb_cli, scope_solver, case):
    sql, rows, decisions, clauses, objective = SIGNATURE_CASES[case]
    _judged(decidb_cli, scope_solver, "SET decide_direct_solve='off'; " + sql, rows, decisions, clauses, objective)


def test_a_root_records_the_classes_of_a_helper_it_reads(decidb_cli):
    """The product b * SUM(x) by (t.g) is a helper keyed on its group, with no defining node: its classes come from
    the nodes that read it (decide_descent.cpp, Visit), not from a field of the reader's sigma, which here is the
    binder's (t.cap). Class a holds b * (x1 + x2) <= 4 and <= 5, class b b * x3 <= 2. Judged against every
    assignment: the language oracle states no product of decisions."""
    sql = """SELECT id, x, b FROM (VALUES (1, 'a', 4), (2, 'a', 5), (3, 'b', 2)) t(id, g, cap)
        DECIDE x(INT), per (): b(BOOL) SUCH THAT x <= 3 AND per t.g: b * SUM(x) by (t.g) <= t.cap
        MAXIMIZE SUM(id * x) + 9 * b ORDER BY id"""
    cli = decidb_cli
    judge_rows(
        answer(cli, "SET decide_direct_solve='off'; " + sql),
        {"x0": range(4), "x1": range(4), "x2": range(4), "b": range(2)},
        lambda a: a["b"] * (a["x0"] + a["x1"]) <= 4 and a["b"] * (a["x0"] + a["x1"]) <= 5 and a["b"] * a["x2"] <= 2,
        lambda a: a["x0"] + 2 * a["x1"] + 3 * a["x2"] + 9 * a["b"],
    )


def test_a_root_per_row_keeps_the_window_of_the_helper_it_defines(decidb_cli):
    """The ABS of a range over decisions is a helper per window, defined by rows per row whose reads (the window)
    key its instances (decide_descent.cpp, DecisionClasses). The windows are x1 + x2, x1 + x2 + x3, x2 + x3 + x4 and
    x3 + x4, with x1 = 2, x2 in [2, 3], x3 in [0, 3] and x4 in [1, 2]. At x2 = 2 the sum of |w - 4| is
    x3 + |x3 + x4 - 2| + |x3 + x4 - 4| >= 2, met only at x3 = 0 and x4 = 2. With the definitions' sigma cleared, one
    auxiliary stood for every window and was charged 4 * max |w - 4|, which takes x3 = 1. Judged against every
    assignment of the boxes."""
    rows = ((1, 2, 2), (2, 2, 3), (3, 0, 3), (4, 1, 2))
    sql = """SELECT id, x FROM (VALUES (1, 2, 2), (2, 2, 3), (3, 0, 3), (4, 1, 2)) t(id, lo, hi)
        DECIDE x(INT) SUCH THAT x >= lo AND x <= hi
        MINIMIZE SUM(abs(sum(from previous to next: x) over (t.id) - 4)) ORDER BY id"""
    cli = decidb_cli

    def windows_off_4(a):
        xs = [a[f"x{i}"] for i in range(len(rows))]
        return sum(abs(sum(xs[max(i - 1, 0) : i + 2]) - 4) for i in range(len(xs)))

    judge_rows(
        answer(cli, "SET decide_direct_solve='off'; " + sql),
        {f"x{i}": range(lo, hi + 1) for i, (_, lo, hi) in enumerate(rows)},
        lambda a: True,
        windows_off_4,
        maximize=False,
    )


def test_a_product_has_no_value_where_a_factor_has_none(decidb_cli):
    """D88 through a product (BilinearLinkSpec): group b keeps no row for `sum(when t.c: x)`, so the factor has no value
    on row 2, nor has `b * sum(...)`, and row 2's comparison is skipped. Row 1 reads x1 + b1 * x1 <= 5. Reached: the
    factor check of DecisionRead, which answered x2 = 5 without it, and the dependency of a product's reader on its
    factor's G in the tree builder's Sources, without which that G is read before it is computed. Judged against every
    assignment: the language oracle states no product of decisions."""
    sql = """SET decide_direct_solve='off';
        SELECT id, x, b FROM (VALUES (1, 'a', true), (2, 'b', false)) t(id, g, c) DECIDE x(INT), b(BOOL)
        SUCH THAT x <= 9 AND x + b * sum(when t.c: x) by (t.g) <= 5 MAXIMIZE sum(x) + sum(b) ORDER BY id"""
    cli = decidb_cli
    judge_rows(
        answer(cli, sql),
        {"x0": range(10), "x1": range(10), "b0": range(2), "b1": range(2)},
        lambda a: a["x0"] + a["b0"] * a["x0"] <= 5,
        lambda a: sum(a.values()),
    )


#: A clause in the grouped shape is one model row per group of its `by` key (language/guide.md §6.4), so a root no `per`
#: makes a class root is a class of that key (decide_tree.cpp, GroupClass), not one instance per row. Each case reaches
#: an arm no other case reaches. Groups a and b keep no row for the reducer's `when`, so each of their 2 instances has
#: no value (D90) and every x keeps its cap of 10. One instance per row counted 5.
GROUP_CLASS_CASES = {
    # GroupClass from Root, through the aggregate shape.
    "an-aggregate-by-a-key": "sum(when t.c > 100: x) by (t.g) <= 5",
    # Through an easy extremum, which is not the aggregate shape (ReadDecideClauseFacts).
    "an-easy-extremum-by-a-key": "max(when t.c > 100: x) by (t.g) <= 5",
}


@pytest.mark.parametrize("case", list(GROUP_CLASS_CASES))
def test_a_grouped_root_is_one_instance_per_group(decidb_cli, scope_solver, case):
    sql = f"""SET decide_direct_solve='off';
        SELECT id, x FROM (VALUES (1, 'a', 3), (2, 'a', 4), (3, 'a', 9), (4, 'b', 2), (5, 'b', 6)) t(id, g, c)
        DECIDE x(INT) SUCH THAT x <= 10 AND {GROUP_CLASS_CASES[case]} MAXIMIZE SUM(x) ORDER BY id"""
    rows = [
        dict(zip(("id", "g", "c"), row)) for row in ((1, "a", 3), (2, "a", 4), (3, "a", 9), (4, "b", 2), (5, "b", 6))
    ]
    kind = "max" if case == "an-easy-extremum-by-a-key" else "sum"
    clauses = [clause(le(X, 10)), clause(le(reduce(kind, X, when=lambda r: r["c"] > 100, by=("g",)), 5))]
    warnings = ["each of its 2 instances has no value"]
    _judged(decidb_cli, scope_solver, sql, rows, X_INT, clauses, MAXIMIZE_X, warnings)


@pytest.mark.timing
def test_an_interrupt_stops_the_bottom_up_evaluation(decidb_cli):
    """Twenty-four frames over data, each read at 5,000 anchors over windows of about 4,000 positions: listing their
    windows holds the tree's evaluation for about 2.5 s. The listing (SelectDecideFramePeers, ListRangeWindows) polls
    the query's interrupt at each timeline and position, so a Ctrl-C 1 s in stops the query with DuckDB's interrupt;
    one the listing missed would be read by the solve, which words it differently."""
    frames = " AND ".join(f"x <= sum(from {k} previous to {k} next: t.v) over (t.i)" for k in range(2000, 2024))
    sql = f"""SET threads=1; SET decide_direct_solve='off';
        SELECT count(*) FROM (SELECT i, x FROM (SELECT i, (i * 7919) % 100 AS v FROM range(5000) r(i)) t
        DECIDE x(REAL) SUCH THAT {frames} MAXIMIZE sum(x))"""
    result, _ = decidb_cli.execute_interrupted(sql, after=1.0, timeout=60)
    assert "Interrupted!" in result.stderr, result.stderr[:800]


@pytest.mark.timing
def test_an_interrupt_stops_a_range_as_its_values_are_reduced(decidb_cli):
    """A cyclic range over data that reads each of three positions over a billion times: its lists hold three values,
    and its aggregate runs for minutes. The fold polls the query's interrupt at each batch (AggregateFold::Flush)."""
    sql = """SET threads=1; SELECT id, x FROM range(3) t(id) DECIDE x(REAL)
        SUCH THAT x <= sum(from 2000000000 previous to 2000000000 next: t.id) over (t.id cyclic) MAXIMIZE sum(x)"""
    result, latency = decidb_cli.execute_interrupted(sql, after=scaled(1.0), timeout=60)
    assert "Interrupted!" in result.stderr, result.stderr[:800]
    assert latency < scaled(5.0), latency


#: A clause in the grouped shape is one instance per group of its `by` key, whatever else tells its entries apart
#: (language/guide.md §6.4, §7.4; DecideModelEmitter::Groups), so D90 counts groups, as flat does: a and b, whose
#: rows the reducer's `when` leaves empty. Each case reaches an arm no other case reaches. Counting entries said 4, and
#: 5 with row 6.
GROUPED_COUNT_ROWS = ((1, "a", 3, 1), (2, "a", 4, 2), (3, "a", 9, 3), (4, "b", 2, 1), (5, "b", 6, 1))
_SUM_X_OVER_100 = reduce("sum", X, when=lambda r: r["c"] > 100, by=("g",))
GROUPED_COUNT_CASES = {
    # A `per` class across groups: the root's slot is the class (1, 2, 3), its instance the group a child keyed by
    # `by` holds.
    "a-class-across-groups": (
        "per t.k: sum(when t.c > 100: x) by (t.g) <= 5",
        clause(le(_SUM_X_OVER_100, 5), per=("k",)),
        GROUPED_COUNT_ROWS,
    ),
    # A bound that varies in a group: its value, a field of sigma, tells entries apart, not instances.
    "a-bound-that-varies-in-a-group": (
        "sum(when t.c > 100: x) by (t.g) <> t.k",
        clause(ne(_SUM_X_OVER_100, Col("k"))),
        GROUPED_COUNT_ROWS,
    ),
    # A row whose `by` key is NULL is in no group (D5), so row 6's entry in class 1 is no instance.
    "a-row-in-no-group": (
        "per t.k: sum(when t.c > 100: x) by (t.g) <= 5",
        clause(le(_SUM_X_OVER_100, 5), per=("k",)),
        GROUPED_COUNT_ROWS + ((6, None, 7, 1),),
    ),
}


@pytest.mark.parametrize("case", list(GROUPED_COUNT_CASES))
def test_a_grouped_clause_counts_its_groups(decidb_cli, scope_solver, case):
    written, grouped, rows = GROUPED_COUNT_CASES[case]
    values = ", ".join(f"({i}, {'NULL' if g is None else repr(g)}, {c}, {k})" for i, g, c, k in rows)
    sql = f"""SET decide_direct_solve='off';
        SELECT id, x FROM (VALUES {values}) t(id, g, c, k)
        DECIDE x(INT) SUCH THAT x <= 10 AND {written} MAXIMIZE SUM(x) ORDER BY id"""
    records = [dict(zip(("id", "g", "c", "k"), row)) for row in rows]
    clauses = [clause(le(X, 10)), grouped]
    _judged(
        decidb_cli, scope_solver, sql, records, X_INT, clauses, MAXIMIZE_X, ["each of its 2 instances has no value"]
    )


def _fallback_split(second):
    return f"""SELECT id, x FROM (VALUES (1, 'A', 1, 4, 5), (2, 'A', 1, 4, {second}), (3, 'A', 2, 6, 1),
            (4, 'B', 1, 7, NULL), (5, 'C', 1, 7, NULL)) t(id, product, period, v, w)
        DECIDE per t.product: x(INT) SUCH THAT x <= 9
            AND per t.product: x <= at(previous else t.w: t.v) over (t.period within t.product)
        MAXIMIZE sum(x) ORDER BY id"""


#: D90 counts each instance once, with a value or not (language/guide.md §7.4; DecideModelEmitter::Variants), as flat
#: counts. Each case reaches an arm no other case reaches.
INSTANCE_COUNT_CASES = {
    # Under `per t.product`, a variant per fallback its anchors reach (D82). A's first period falls back to its rows'
    # `t.w`, 5 and 2, two instances with a value; its second period reads 4; B and C fall back to a NULL, none.
    # Counting the variants the descent held, A's first period once, said 2 of 4.
    "a-fallback-of-two-values": (_fallback_split("2"), "2of5"),
    # 5 and NULL: one instance with a value and one with none. Counting only the variants the descent held with no
    # value at all said 2 of 4.
    "a-fallback-of-a-value-and-none": (_fallback_split("NULL"), "3of5"),
    # The grouped shape counts a group once however many variants it holds: a has three classes of t.k reading row
    # 3's x, and b no row the `when` keeps. One instance per variant of a said 1 of 4.
    "a-group-of-several-variants": (
        """SELECT id, x FROM (VALUES (1, 'a', 3, 1), (2, 'a', 4, 2), (3, 'a', 9, 3), (4, 'b', 2, 1), (5, 'b', 6, 1))
            t(id, g, c, k)
        DECIDE x(INT) SUCH THAT x <= 10 AND per t.k: sum(when t.c > 6: x) by (t.g) <= 5 MAXIMIZE SUM(x) ORDER BY id""",
        "1of2",
    ),
}


@pytest.mark.parametrize("case", list(INSTANCE_COUNT_CASES))
def test_explain_counts_each_instance_once(decidb_cli, case):
    sql, skipped = INSTANCE_COUNT_CASES[case]
    cli = decidb_cli
    result = cli.execute_raw("SET decide_direct_solve='off'; EXPLAIN ANALYZE " + sql)
    assert result.returncode == 0, result.stderr
    text = "".join(line.strip().strip("│").strip() for line in result.stdout.splitlines()).replace(" ", "")
    assert f"↳{skipped}instanceshavenovalueandareskipped" in text, text


_GROUP_SUM_NE_B = clause(ne(reduce("sum", X, by=("k",)), Col("b")))
#: Each a `<>` reading a NULL bound, by the branch it reaches: its rows and their `b`, the clause as written and for the
#: language oracle, and whether a warning says the clause constrains nothing.
NULL_NOT_EQUAL_CASES = {
    # Row 2's bound is NULL: it excludes no value, and x2 stays in the group's sum, which must avoid row 1's 0.
    "a-null-bound-excludes-nothing": (
        "(VALUES (1, 'w', 0), (2, 'w', NULL))",
        (0, None),
        "sum(x) by (t.k) <> t.b",
        _GROUP_SUM_NE_B,
        False,
    ),
    # Row 1 excludes 1 alone: the NULL bound adds no value to exclude, so the sum may be 0.
    "a-null-bound-adds-no-value": (
        "(VALUES (1, 'w', 1), (2, 'w', NULL))",
        (1, None),
        "sum(x) by (t.k) <> t.b",
        _GROUP_SUM_NE_B,
        False,
    ),
    # Every bound of the group is NULL: it excludes nothing, so its instance has no value and is skipped.
    "a-group-of-null-bounds-holds-nothing": (
        "(VALUES (1, 'w', NULL::INT), (2, 'w', NULL))",
        (None, None),
        "sum(x) by (t.k) <> t.b",
        _GROUP_SUM_NE_B,
        True,
    ),
    # A row's own `<>` with a NULL bound has no value there, and that instance is skipped: x2 is free, x1 avoids 0.
    "a-row-with-a-null-bound-is-skipped": (
        "(VALUES (1, 'w', 0), (2, 'w', NULL))",
        (0, None),
        "x <> t.b",
        clause(ne(X, Col("b"))),
        False,
    ),
}


@pytest.mark.parametrize("case", list(NULL_NOT_EQUAL_CASES))
def test_a_null_bound_of_a_not_equal(decidb_cli, scope_solver, case):
    source, bounds, written, not_equal, warned = NULL_NOT_EQUAL_CASES[case]
    sql = f"""SELECT id, x FROM {source} t(id, k, b) DECIDE x(INT)
        SUCH THAT x <= 3 AND {written} MINIMIZE sum(x) ORDER BY id"""
    result = decidb_cli.execute_raw(sql)
    assert ("constrains nothing" in result.stderr) == warned, result.stderr
    values = [int(cell) for cell in re.findall(r"│\s+\d+\s+│\s+(\d+)\s+│", result.stdout)]
    assert len(values) == 2, result.stdout
    model = AnrModel([{"id": i, "k": "w", "b": b} for i, b in enumerate(bounds, 1)], X_INT)
    clauses = [clause(le(X, 3)), not_equal]
    minimize = Objective(ObjSense.MINIMIZE, reduce("sum", X))
    expected = model.solve(scope_solver, clauses, minimize)
    assert expected.status == SolverStatus.OPTIMAL
    found = [{"id": i, "x": x} for i, x in enumerate(values, 1)]
    assert judge_language(model, found, clauses, minimize) == pytest.approx(expected.objective, abs=ORACLE_GAP)
