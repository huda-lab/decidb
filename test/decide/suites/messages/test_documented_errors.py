"""Each error of context/docs/language/errors.md §1 to §4 has one entry here: a case DeciDB raises, its kind, at its
place, with a word of its row; the test that reaches it; or why no query does.

``CASES`` holds one ``ErrorCase`` per row a query raises, keyed by the row's key, the first backticked span of its
message or cause (``suites/messages/documented_errors.py``). ``REACHED_BY`` names the existing test that reaches a row
with a process trick or a long solve, and ``NO_QUERY_REACHES`` says why no query reaches a row, naming its source. A row
added to errors.md without an entry, or an entry whose row is gone, fails
``test_every_row_has_one_entry_and_every_entry_a_row``. A case's query has one problem (errors.md rule 4), and the test
checks the kind, the place and one word of the row, never the full text (rule 7). A case runs in the run's mode unless
its row depends on one; then its ``mode`` (``Mode``, ``testkit/harness/config.py``) pins it, with the reason.

§5 holds the settings' messages, which ``test_settings.py`` checks, and two pointers to §3 and §4.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

from suites.messages import documented_errors
from testkit.harness.config import Mode, Solver
from testkit.judge.errors import assert_error_text

ERRORS_MD = Path(__file__).resolve().parents[4] / "context" / "docs" / "language" / "errors.md"

#: test/decide, the directory the test ids of ``REACHED_BY`` start from.
TEST_DIR = Path(__file__).resolve().parents[2]

#: The sections of errors.md whose rows have an entry here.
SECTIONS = ("1. Parse time", "2. Bind time", "3. Plan time", "4. Run time")


@dataclass(frozen=True)
class ErrorCase:
    """A query that raises one row: where the message points (``at``, the text the caret falls in, or a fragment it
    quotes), a word of the row the message holds, the kind for a row of a table with no ``Kind`` column, the mode
    that pins a row which depends on one, and whether the query also prints the number-range warning
    (``expect_number_range`` of ``assert_error_at``)."""

    sql: str
    at: str | None
    word: str
    kind: str | None = None
    mode: Mode = Mode()
    expect_number_range: bool = False


#: Two rows: a key, a group, a value and a flag.
_T = "FROM (VALUES (1, 'a', 2.0, true), (2, 'b', 3.0, false)) t(id, g, v, c)"


def _query(clause: str) -> str:
    """A query over ``_T`` with one INT decision, its bound, ``clause`` and the objective."""
    return f"SELECT t.id, x {_T} DECIDE x(INT) SUCH THAT x <= 3 AND {clause} MAXIMIZE SUM(x)"


def _model(declarations: str, body: str) -> str:
    """A query over ``_T`` that declares ``declarations`` and states ``body``: its constraints and its objective."""
    return f"SELECT t.id {_T} DECIDE {declarations} SUCH THAT {body}"


#: Two rows, the first with a NaN value.
_NAN = "FROM (VALUES (1, 'NaN'::DOUBLE), (2, 1.0)) t(id, v)"

#: The pin of a refusal only HiGHS gives: Gurobi takes the model.
_HIGHS = Mode(solver=Solver.HIGHS)


def _gap(sql: str, at: str, cause: str) -> ErrorCase:
    """A cause of a solver gap: a refusal only HiGHS gives, of the kind of its §3 row, which the causes' table does
    not state."""
    return ErrorCase(sql, at=at, word=cause, kind="Not implemented Error", mode=_HIGHS)


CASES: dict[str, ErrorCase] = {
    # 1. Parse time
    "an objective cannot have a per key": ErrorCase(
        f"SELECT t.id, x {_T} DECIDE x(INT) SUCH THAT x <= 3 MAXIMIZE per t.g: SUM(x)",
        at="per",
        word="an objective cannot have a per key",
    ),
    "'q' in a per key is not a column or a relation": ErrorCase(
        _query("per upper(t.g): x <= 2"), at="upper(t.g)", word="in a per key is not a column or a relation"
    ),
    "'q' in within is not a column or a relation": ErrorCase(
        _query("x <= at(previous else 0: t.v) over (t.id within t.id + 1)"),
        at="t.id + 1",
        word="in within is not a column or a relation",
    ),
    "decision 'x' has no type": ErrorCase(
        f"SELECT t.id, x {_T} DECIDE x SUCH THAT x <= 3 MAXIMIZE SUM(x)", at="x SUCH", word="has no type"
    ),
    # A declaration with nothing after it. With an objective where its constraints belong, the caret is on the
    # objective.
    "DECIDE has no SUCH THAT clause": ErrorCase(
        f"SELECT t.id, x {_T} DECIDE x(INT)", at="DECIDE", word="DECIDE has no SUCH THAT clause"
    ),
    "SUCH THAT has no DECIDE clause": ErrorCase(
        f"SELECT t.id {_T} SUCH THAT t.id <= 3", at="SUCH THAT", word="SUCH THAT has no DECIDE clause"
    ),
    "DECIDE appears twice": ErrorCase(
        f"SELECT t.id, x DECIDE x(INT) {_T} DECIDE y(INT) SUCH THAT x <= 3 MAXIMIZE SUM(x)",
        at="DECIDE y",
        word="DECIDE appears twice",
    ),
    "'0' in a frame is not a positive whole number": ErrorCase(
        _query("x <= at(0 previous else 0: t.v) over (t.id)"),
        at="at(0 previous",
        word="in a frame is not a positive whole number",
    ),
    "'prev' is not a frame position": ErrorCase(
        _query("x <= at(prev else 0: t.v) over (t.id)"), at="prev", word="is not a frame position"
    ),
    "'cyclc' is not a frame keyword": ErrorCase(
        _query("x <= at(previous else 0: t.v) over (t.id cyclc)"), at="cyclc", word="is not a frame keyword"
    ),
    "a range frame reduces one expression, 'sum' has 2": ErrorCase(
        _query("x <= sum(from previous to next: t.v, t.v) over (t.id)"),
        at="sum(from",
        word="a range frame reduces one expression",
    ),
    "an expression in a frame cannot have a name": ErrorCase(
        _query("x <= sum(from previous to next: a := t.v) over (t.id)"),
        at="sum(from",
        word="an expression in a frame cannot have a name",
    ),
    # Two declarations with no comma between them.
    'syntax error at or near "…"': ErrorCase(
        f"SELECT t.id, x {_T} DECIDE x(INT) y(INT) SUCH THAT x <= 3 MAXIMIZE SUM(x)",
        at="y(INT)",
        word="syntax error at or near",
    ),
    # 2. Bind time: constraints and the objective
    "OR between SUCH THAT constraints is not supported": ErrorCase(
        _query("x <= 1 OR x >= 2"), at="OR", word="OR between SUCH THAT constraints is not supported"
    ),
    "'q' is a comparison used as a number": ErrorCase(
        _query("x <= (x > 1)"), at="x > 1", word="is a comparison used as a number"
    ),
    "'x IS NULL' is not supported": ErrorCase(_query("x IS NULL"), at="x IS NULL", word="'x IS NULL' is not supported"),
    "'q' is not a comparison": ErrorCase(
        f"SELECT t.id, x {_T} DECIDE x(BOOL) SUCH THAT x MAXIMIZE SUM(x)", at="x MAXIMIZE", word="is not a comparison"
    ),
    "IN on 'q' is not supported": ErrorCase(_query("SUM(x) IN (1, 2)"), at="IN", word="IN on"),
    "an IN list reads a decision": ErrorCase(_query("x IN (1, x)"), at="IN", word="an IN list reads a decision"),
    "'q' is not supported in a DECIDE clause": ErrorCase(
        _query("median(x) <= 2"), at="median(x)", word="is not supported in a DECIDE clause"
    ),
    "COUNT over a decision is not supported": ErrorCase(
        _query("COUNT(x) <= 2"), at="COUNT(x)", word="COUNT over a decision is not supported"
    ),
    "'sum()' has 0 arguments": ErrorCase(_query("x <= max(t.v, 2)"), at="max(t.v, 2)", word="has 2 arguments"),
    "a window function is not allowed in a DECIDE clause": ErrorCase(
        _query("x <= row_number() OVER ()"),
        at="row_number()",
        word="a window function is not allowed in a DECIDE clause",
    ),
    "'q' is not a number": ErrorCase(_query("norm(t.g, 1) <= 2"), at="t.g", word="is not a number"),
    "the order of 'q' is not a constant": ErrorCase(_query("norm(x, t.id) <= 2"), at="t.id", word="the order of"),
    "norm order '3' is not supported": ErrorCase(_query("norm(x, 3) <= 2"), at="3", word="norm order"),
    "only norm order 0 takes a bound": ErrorCase(
        _query("norm(x, 1, 5) <= 2"), at="5", word="only norm order 0 takes a bound"
    ),
    "a subquery in a DECIDE clause is not scalar": ErrorCase(
        _query("x <= (EXISTS (SELECT 1))"), at="EXISTS (SELECT 1)", word="a subquery in a DECIDE clause is not scalar"
    ),
    "'cap' is a query-wide decision, so 'sum(cap)' has no rows to reduce": ErrorCase(
        f"SELECT t.id, y {_T} DECIDE per (): y(INT) SUCH THAT y <= 3 AND sum(y) <= 2 MAXIMIZE y",
        at="sum(y)",
        word="is a query-wide decision",
    ),
    "'x::DOUBLE' casts a decision": ErrorCase(_query("x::DOUBLE <= 2"), at="::DOUBLE", word="casts a decision"),
    "'x + NULL' is NULL whatever the decisions are": ErrorCase(
        _query("x + NULL <= 2"), at="x + NULL", word="is NULL whatever the decisions are"
    ),
    "decision 'x' has the name of a column": ErrorCase(
        f"SELECT t.id, v {_T} DECIDE v(INT) SUCH THAT v <= 3 MAXIMIZE SUM(v)",
        at="v(INT)",
        word="has the name of a column",
    ),
    # 2. Bind time: scopes, keys and relations
    "'o.k' refers to an outer query": ErrorCase(
        f"SELECT o.k, s.x FROM (VALUES (1)) o(k), LATERAL (SELECT t.id, x {_T} DECIDE x(INT) SUCH THAT x <= o.k "
        "MAXIMIZE SUM(x)) s",
        at="o.k MAXIMIZE",
        word="refers to an outer query",
    ),
    "by (...) does not follow a reducer": ErrorCase(
        _query("abs(x) by (t.g) <= 2"), at="by (t.g)", word="by (...) does not follow a reducer"
    ),
    "when or per inside 'q', which is not a reducer": ErrorCase(
        _query("abs(when t.c: x) <= 2"), at="abs(when", word="which is not a reducer"
    ),
    "'x' is a decision, which when, per and by cannot read": ErrorCase(
        _query("when x > 1: x <= 2"), at="x > 1", word="which when, per and by cannot read"
    ),
    "a window function is not allowed in when, per, by or a frame's order key": ErrorCase(
        _query("when row_number() OVER () > 1: x <= 2"),
        at="row_number()",
        word="a window function is not allowed in when, per, by or a frame's order key",
    ),
    "a reducer is not allowed in when, per, by or a frame's order key": ErrorCase(
        _query("when sum(t.v) > 1: x <= 2"),
        at="sum(t.v)",
        word="a reducer is not allowed in when, per, by or a frame's order key",
    ),
    "a volatile function is not allowed in a DECIDE clause": ErrorCase(
        _query("x <= random()"), at="random()", word="a volatile function is not allowed in a DECIDE clause"
    ),
    "'depot' is not a column or a relation of the FROM clause": ErrorCase(
        _query("per depot: x <= 2"), at="depot", word="is not a column or a relation of the FROM clause"
    ),
    # A table of the session's own: a VALUES list has no rowid to read.
    "'g.b' is not a stored column": ErrorCase(
        "CREATE TEMP TABLE n AS SELECT * FROM (VALUES (1), (2)) v(k); "
        "SELECT n.k, x FROM n DECIDE x(INT) SUCH THAT x <= 3 AND per n.rowid: x <= 2 MAXIMIZE SUM(x)",
        at="n.rowid",
        word="is not a stored column",
    ),
    "'depotID' is merged by FULL OUTER JOIN USING": ErrorCase(
        "SELECT k, x FROM (VALUES (1, 2.0)) a(k, v) FULL OUTER JOIN (VALUES (1, 3.0)) b(k, w) USING (k) "
        "DECIDE x(INT) SUCH THAT x <= 3 AND per k: SUM(x) <= 2 MAXIMIZE SUM(x)",
        at="k:",
        word="is merged by FULL OUTER JOIN USING",
    ),
    "'q' inside a subquery is not supported": ErrorCase(
        _query("x <= (SELECT sum(when s.c: s.v) FROM (VALUES (1.0, true)) s(v, c))"),
        at="when s.c",
        word="inside a subquery is not supported",
    ),
    "norm inside a reducer is not allowed": ErrorCase(
        _query("sum(norm(x, 1)) <= 2"), at="norm(x, 1)", word="norm inside a reducer is not allowed"
    ),
    # 2. Bind time: frames
    "a frame selector is not allowed in when, per, by, within or an order key": ErrorCase(
        _query("when at(previous else 0: t.v) over (t.id) > 1: x <= 2"),
        at="at(previous",
        word="a frame selector is not allowed",
    ),
    "a reducer inside 'q' is not allowed": ErrorCase(
        _query("x <= at(previous else 0: sum(x)) over (t.id) + 1"), at="sum(x)", word="a reducer inside"
    ),
    "else 'x' reads a decision while the payload reads none, which is not supported": ErrorCase(
        _query("x <= at(previous else x: t.v) over (t.id)"),
        at="x: t.v",
        word="reads a decision while the payload reads none",
    ),
    "else ''a'' is not a number": ErrorCase(
        _query("x <= at(previous else 'a': t.v) over (t.id)"), at="'a'", word="else ''a'' is not a number"
    ),
    "else '0' stands in a collated text payload": ErrorCase(
        "SELECT t.id, x FROM (VALUES (1, 'a'), (2, 'b')) t(id, s) DECIDE x(INT) SUCH THAT x <= 3 "
        "AND x <= length(max(from previous to next else 0: t.s COLLATE nocase) over (t.id)) MAXIMIZE SUM(x)",
        at="0: t.s",
        word="stands in a collated text payload",
    ),
    "a range frame reducing with 'median' is not supported": ErrorCase(
        _query("median(from previous to next: x) over (t.id) <= 2"),
        at="median(from",
        word="a range frame reducing with",
    ),
    # 2. Bind time: DIAGNOSE
    "DIAGNOSE needs a query with a DECIDE clause": ErrorCase(
        "DIAGNOSE SELECT 1", at="SELECT 1", word="DIAGNOSE needs a query with a DECIDE clause"
    ),
    # A scalar subquery holds the second DECIDE clause.
    "DIAGNOSE on more than one DECIDE clause is not supported": ErrorCase(
        f"DIAGNOSE SELECT t.id, x, (SELECT max(y) FROM (SELECT y {_T} DECIDE y(INT) SUCH THAT y <= 1 "
        f"MAXIMIZE SUM(y))) {_T} DECIDE x(INT) SUCH THAT x <= 3 MAXIMIZE SUM(x)",
        at="SELECT t.id",
        word="DIAGNOSE on more than one DECIDE clause is not supported",
    ),
    # 3. Plan time
    "'s' is an INT decision, which cannot scale a reducer": ErrorCase(
        _model("x(INT), per (): s(INT)", "x <= 3 AND s <= 2 AND s * SUM(x) <= 4 MAXIMIZE SUM(x)"),
        at="s *",
        word="is an INT decision, which cannot scale a reducer",
    ),
    "'weight' varies per row, which cannot scale a reducer in the objective": ErrorCase(
        _model("x(INT)", "x <= 3 MAXIMIZE t.v * SUM(x)"),
        at="t.v",
        word="varies per row, which cannot scale a reducer in the objective",
    ),
    "the bound 'q' is NULL": ErrorCase(_query("SUM(x) <= NULL"), at="NULL", word="the bound"),
    "'v <= 5' reads no decision": ErrorCase(_query("t.v <= 5"), at="t.v <= 5", word="reads no decision"),
    "AVG in a <> constraint beside another term, or with its own when or per, is not supported": ErrorCase(
        _query("avg(x) + x <> 1"), at="avg(x) + x <> 1", word="AVG in a <> constraint"
    ),
    "<> over a product or a power of decisions is not supported": ErrorCase(
        _model("x(INT), y(INT)", "x <= 3 AND y <= 3 AND x * y <> 1 MAXIMIZE SUM(x)"),
        at="x * y <> 1",
        word="<> over a product or a power of decisions",
    ),
    "ABS over a product or a power of decisions is not supported": ErrorCase(
        _model("x(INT), y(INT)", "x <= 3 AND y <= 3 AND abs(x * y) <= 4 MAXIMIZE SUM(x)"),
        at="abs(x * y)",
        word="ABS over a product or a power of decisions",
    ),
    "'q' squares or multiplies decisions inside nested reducers, which is not allowed": ErrorCase(
        _model("x(INT), y(INT)", "x <= 3 AND y <= 3 MAXIMIZE avg(sum(x * y) by (t.g))"),
        at="sum(x * y) by (t.g)",
        word="squares or multiplies decisions inside nested reducers",
    ),
    "'x * y' multiplies decisions outside a reducer, which is not supported": ErrorCase(
        _model("x(INT)", "x <= 3 MAXIMIZE sum(x) * max(x)"),
        at="sum(x) * max(x)",
        word="multiplies decisions outside a reducer",
    ),
    "'x * x' squares or multiplies decisions inside a frame, which is not allowed": ErrorCase(
        _query("x <= at(previous else 0: x * x) over (t.id) + 1"),
        at="x * x",
        word="squares or multiplies decisions inside a frame",
    ),
    "'abs(x - 3)' inside a frame is not linear in the decisions, which is not supported": ErrorCase(
        _query("x <= at(previous else 0: abs(x - 3)) over (t.id) + 1"),
        at="abs(x - 3)",
        word="inside a frame is not linear in the decisions",
    ),
    "'<' compares 'x', which can take fractional values": ErrorCase(
        _model("x(REAL)", "x <= 3 AND x < 2 MAXIMIZE SUM(x)"), at="x < 2", word="which can take fractional values"
    ),
    "CASE over a decision is not supported": ErrorCase(
        _query("CASE WHEN t.c THEN x ELSE 2 * x END <= 2"), at="CASE WHEN", word="CASE over a decision is not supported"
    ),
    "function 'sqrt' over a decision is not supported": ErrorCase(
        _query("sqrt(x) <= 2"), at="sqrt(x)", word="function 'sqrt' over a decision"
    ),
    "operator '%' over a decision is not supported": ErrorCase(
        _query("x % 2 <= 1"), at="x % 2", word="operator '%' over a decision"
    ),
    "the exponent '0.5' of POWER over a decision is not a constant whole number": ErrorCase(
        _query("POWER(x, 0.5) <= 2"),
        at="POWER(x, 0.5)",
        word="of POWER over a decision is not a constant whole number",
    ),
    "division by a decision is not supported": ErrorCase(
        _query("1 / x <= 2"), at="1 / x", word="division by a decision is not supported"
    ),
    "a term of degree 3 is not supported": ErrorCase(
        _query("POWER(x, 3) <= 2"), at="POWER(x, 3)", word="a term of degree 3"
    ),
    # The second cause of its row in the causes' table below, which keys the row by the first.
    "is not supported on this installation": ErrorCase(
        _model("x(REAL)", "x <= 3 MINIMIZE SUM(-POWER(x, 2))"),
        at="SUM(-POWER(x, 2))",
        word="is not supported on this installation",
        mode=_HIGHS,
    ),
    "the constraint cannot hold: 'x' is a BOOL decision": ErrorCase(
        _model("x(BOOL)", "x >= 2 MAXIMIZE SUM(x)"), at="x >= 2", word="the constraint cannot hold"
    ),
    "decide_direct_solve is 'require' and the query is DIAGNOSE": ErrorCase(
        "SET decide_direct_solve='require'; DIAGNOSE " + _query("x >= 1"),
        at="require",
        word="the query is DIAGNOSE",
    ),
    "DECIDE needs the optimizer 'decide_optimizer', which is disabled": ErrorCase(
        "SET disabled_optimizers='decide_optimizer'; " + _query("x >= 1"),
        at="decide_optimizer",
        word="which is disabled",
    ),
    # 3. Plan time: the causes of a solver gap
    "squaring or multiplying decisions in a constraint": _gap(
        _model("x(REAL)", "x <= 3 AND SUM(POWER(x, 2)) <= 4 MAXIMIZE SUM(x)"),
        "SUM(POWER(x, 2)) <= 4",
        "squaring or multiplying decisions in a constraint",
    ),
    "multiplying two decisions in the objective": _gap(
        _model("x(REAL), y(REAL)", "x <= 3 AND y <= 2 MINIMIZE SUM(x * y)"),
        "SUM(x * y)",
        "multiplying two decisions in the objective",
    ),
    "maximizing a squared decision": _gap(
        _model("x(REAL)", "x <= 3 MAXIMIZE SUM(POWER(x, 2))"), "SUM(POWER(x, 2))", "maximizing a squared decision"
    ),
    "a squared objective beside a whole-number value": _gap(
        _model("x(INT)", "x <= 3 MINIMIZE SUM(POWER(x - t.v, 2))"),
        "SUM(POWER(x - t.v, 2))",
        "a squared objective beside a whole-number value",
    ),
    "squaring an expression of more than one decision": _gap(
        _model("x(REAL), y(REAL)", "x <= 3 AND y <= 3 MINIMIZE SUM(POWER(x + y - t.v, 2))"),
        "SUM(POWER(x + y - t.v, 2))",
        "squaring an expression of more than one decision",
    ),
    "a square scaled by a value whose sign is known only when the query runs": _gap(
        _model("x(REAL)", "x <= 3 MINIMIZE SUM(t.v * POWER(x, 2) - x)"),
        "SUM(t.v * POWER(x, 2) - x)",
        "a square scaled by a value whose sign is known only when the query runs",
    ),
    "MIN or MAX over a squared or multiplied expression": _gap(
        _model("x(REAL)", "x <= 3 MINIMIZE min(power(x, 2))"),
        "min(power(x, 2))",
        "MIN or MAX over a squared or multiplied expression",
    ),
    # 4. Run time
    "'v' is NaN or infinite on some rows": ErrorCase(
        f"SELECT t.id, x {_NAN} DECIDE x(INT) SUCH THAT x <= 3 AND SUM(t.v * x) <= 2 MAXIMIZE SUM(x)",
        at="t.v",
        word="is NaN or infinite on some rows",
    ),
    "the bound 'v' is NaN on some rows": ErrorCase(
        f"SELECT t.id, x {_NAN} DECIDE x(INT) SUCH THAT x <= t.v MAXIMIZE SUM(x)", at="t.v", word="is NaN on some rows"
    ),
    "'1 / 0' is NaN or infinite": ErrorCase(_query("x * (1 / 0) <= 2"), at="1 / 0", word="is NaN or infinite"),
    # One decision read by two rows, each with a coefficient near the largest DOUBLE: their sum is past it.
    "the constraint computes a number too large for a DOUBLE": ErrorCase(
        "SELECT t.id FROM (VALUES (1, 1e308), (2, 1e308)) t(id, b) DECIDE per (): x(REAL) "
        "SUCH THAT x <= 3 AND SUM(t.b * x) <= 2 MAXIMIZE x",
        at="SUM(t.b * x) <= 2",
        word="computes a number too large for a DOUBLE",
    ),
    "the = bound 'cap' takes two values (5.0 and 7.0) in the group category = 'Food'": ErrorCase(
        "SELECT t.id, x FROM (VALUES (1, 'a', 5.0), (2, 'a', 7.0)) t(id, g, cap) DECIDE x(INT) "
        "SUCH THAT x <= 9 AND SUM(x) by (t.g) = t.cap MAXIMIZE SUM(x)",
        at="t.cap",
        word="takes two values",
    ),
    (
        "'D.capacity' takes more than one value over the kept rows (20, 40), so the objective would be produced more "
        "than once"
    ): ErrorCase(
        _model("x(INT)", "x <= 3 MAXIMIZE SUM(x) + t.v"),
        at="t.v",
        word="so the objective would be produced more than once",
    ),
    "the frame reads more than 4 values over its ranges, above decide_frame_limit (4)": ErrorCase(
        "SET decide_frame_limit = 4; SELECT t.id, x FROM range(5) t(id) DECIDE x(INT) "
        "SUCH THAT x <= 3 AND x <= sum(from first to last: t.id) over (t.id) MAXIMIZE SUM(x)",
        at="sum(from first",
        word="above decide_frame_limit",
    ),
    # Rows 1 and 2 share the position t.p = 1 and read two values there.
    "the frame finds 2 rows at t.product = 'A', t.period = 1": ErrorCase(
        "SELECT t.id, x FROM (VALUES (1, 1, 4.0), (2, 1, 3.0), (3, 2, 6.0)) t(id, p, v) DECIDE x(INT) "
        "SUCH THAT x <= 9 AND x <= at(previous: t.v) over (t.p) MAXIMIZE SUM(x)",
        at="at(previous: t.v)",
        word="the frame finds 2 rows at",
    ),
    "per t.category does not determine the timeline t.product: t.category = 'Food' spans t.product = 'A', 'B'": (
        ErrorCase(
            "SELECT t.id, x FROM (VALUES (1, 1, 'A', 1, 4.0), (2, 1, 'B', 1, 6.0)) t(id, k, product, period, v) "
            "DECIDE x(INT) SUCH THAT x <= 9 AND per t.k: x >= at(first: t.v) over (t.period within t.product) "
            "MAXIMIZE SUM(x)",
            at="at(first: t.v)",
            word="does not determine the timeline",
        )
    ),
    # HiGHS only: Gurobi states ABS natively and needs no bound. A bound of 1e30 or more is no bound.
    "'x' has no finite bound, which ABS needs": ErrorCase(
        _model("x(REAL)", "x >= -1e30 AND x <= 3 AND ABS(x) >= 1 MAXIMIZE SUM(x)"),
        at="ABS(x) >= 1",
        word="has no finite bound, which ABS needs",
        mode=_HIGHS,
    ),
    "'q' has no finite upper bound, which its product with a BOOL decision needs": ErrorCase(
        _model("x(INT), b(BOOL)", "x * b <= 2 MAXIMIZE SUM(b)"),
        at="x * b <= 2",
        word="has no finite upper bound, which its product with a BOOL decision needs",
    ),
    # The model holds the bound past 2^53, which the number-range warning names
    # (suites/language/declarations/test_int_result_range.py).
    "decision 'x' takes the value 100000000000000000, past 2^53, the largest whole number DECIDE returns exactly": (
        ErrorCase(
            "SELECT id, x FROM (VALUES (1)) t(id) DECIDE x(INT) SUCH THAT SUM(x) <= 90071992547409920 MAXIMIZE SUM(x)",
            at="x(INT)",
            word="past 2^53",
            expect_number_range=True,
        )
    ),
    # HiGHS only: Gurobi loads the row, whose coefficients 1e-20 and 1e5 lie further apart than HiGHS loads.
    "the constraint holds numbers too far apart in size, which is not supported on this installation": ErrorCase(
        _model("x(REAL), y(REAL)", "x <= 1 AND y <= 1 AND 1e-20 * x + 100000 * y <= 1 MAXIMIZE SUM(x + y)"),
        at="1e-20 * x + 100000 * y <= 1",
        word="holds numbers too far apart in size",
        mode=_HIGHS,
    ),
    "the DECIDE query is infeasible": ErrorCase(_query("x >= 5"), at=None, word="the DECIDE query is infeasible"),
    "the DECIDE query is unbounded": ErrorCase(
        _model("x(INT)", "x >= 1 MAXIMIZE SUM(x)"), at=None, word="the DECIDE query is unbounded"
    ),
}

#: A row an existing test reaches with a process trick or a long solve: its key, and the id of that test.
REACHED_BY: dict[str, str] = {
    # The process's DECIDB_FORCE_SOLVER names no backend, which no Mode holds.
    "DECIDB_FORCE_SOLVER names no solver: 'x'": (
        "suites/direct/test_user_facing.py::test_invalid_forced_solver_and_disabled_optimizer_policy"
    ),
    # A one-second limit on a solve that needs more.
    "the DECIDE query reached the time limit": (
        "suites/pipeline/s07_solver/test_time_limit.py::TestTimeLimit::test_env_var_surfaces_friendly_error"
    ),
    # A HiGHS QP over 9,000 rows that HiGHS gives up on.
    "the DECIDE query could not be solved: <status>": (
        "suites/language/functions/test_quadratic_objectives.py::test_highs_qp_it_cannot_finish_is_an_ordinary_error"
    ),
    # An interrupt a second into a HiGHS solve that has found nothing yet.
    "DECIDE stopped at your request before finding a solution.": (
        "suites/pipeline/s08_execution/test_slow_solves.py::TestSlowFirstSolveInterrupt::"
        "test_first_solve_interrupt_without_an_incumbent_errors_highs"
    ),
}

#: A row no plain query reaches: its key, and why, naming the source that raises it.
NO_QUERY_REACHES: dict[str, str] = {
    "the DECIDE query is infeasible or unbounded": (
        "the zero-objective probe that tells the two apart must stop early, which depends on the clock, or fail "
        "(DisambiguateInfOrUnbd, src/decidb/solver/ilp_solver.cpp)"
    ),
    "the Gurobi environment could not start: <reason>": (
        "an environment must fail to start in GurobiSession::Load after GurobiSolver::IsAvailable started one in the "
        "same process (src/decidb/gurobi/gurobi_solver.cpp)"
    ),
}

ROWS = {row.key: row for row in documented_errors.rows(ERRORS_MD.read_text(encoding="utf-8"), SECTIONS)}

_EACH_CASE = pytest.mark.parametrize("key", list(CASES))


def test_every_row_has_one_entry_and_every_entry_a_row():
    entries = [set(CASES), set(REACHED_BY), set(NO_QUERY_REACHES)]
    assert sum(map(len, entries)) == len(set().union(*entries)), "a row has more than one entry"
    assert set().union(*entries) == set(ROWS)


@_EACH_CASE
def test_a_case_states_a_word_of_its_row(key):
    case, row = CASES[key], ROWS[key]
    assert case.word in row.cell
    assert (case.kind is None) is (row.kind is not None), "a case names the kind exactly when its row has none"


@_EACH_CASE
def test_the_row_is_raised(decidb_cli, key):
    """The case raises its row, and not a row whose message holds its word and more (`the DECIDE query is infeasible`
    is not reached by `the DECIDE query is infeasible or unbounded`)."""
    case, row = CASES[key], ROWS[key]
    result = decidb_cli.under(case.mode).execute_raw(case.sql, expect_number_range=case.expect_number_range)
    assert_error_text(result.stderr, kind=row.kind or case.kind, at=case.at, word=case.word, stdout=result.stdout)
    longer = [other for other in ROWS if other != key and case.word in other and other in result.stderr]
    assert not longer, f"the case raises {longer[0]!r}, not {key!r}:\n{result.stderr[:500]}"


@pytest.mark.parametrize("key", list(REACHED_BY))
def test_a_test_named_as_reaching_a_row_exists(key):
    path, *names = REACHED_BY[key].split("::")
    tree = ast.parse((TEST_DIR / path).read_text(encoding="utf-8"))
    assert _defines(tree.body, names), f"{path} defines no {'::'.join(names)}"


def _defines(body: list[ast.stmt], names: list[str]) -> bool:
    """Whether ``body`` defines a class or function named ``names[0]`` whose own body defines ``names[1:]``."""
    if not names:
        return True
    first, *rest = names
    return any(
        isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name == first and _defines(node.body, rest)
        for node in body
    )


def test_a_name_the_file_does_not_define_is_not_found():
    # Branch: a class or function of another name, at the first level and at the second.
    body = ast.parse("class A:\n    def f(self):\n        pass\n").body
    assert _defines(body, ["A", "f"])
    assert not _defines(body, ["B", "f"])
    assert not _defines(body, ["A", "g"])


# ---------------------------------------------------------------------------
# The reader of errors.md, on small texts
# ---------------------------------------------------------------------------


def _section(*lines: str) -> str:
    return "\n".join(["## 9. Test time", "", *lines]) + "\n"


def test_the_key_is_the_first_span_of_its_cell():
    text = _section(
        "| Situation | Kind | Message | Caret at |",
        "|---|---|---|---|",
        "| A thing | Binder | `'q' is wrong` · `'q' is worse` (`a word`) | the thing |",
    )
    (row,) = documented_errors.rows(text, ["9. Test time"])
    assert (row.key, row.kind, row.caret, row.line) == ("'q' is wrong", "Binder Error", "the thing", 5)


def test_a_table_without_a_kind_column_gives_no_kind():
    # Branch: no Kind cell, as in the causes of a solver gap, which a Cause column holds.
    text = _section("| Cause | Caret at |", "|---|---|", "| `a cause` | the objective |")
    (row,) = documented_errors.rows(text, ["9. Test time"])
    assert (row.key, row.kind) == ("a cause", None)


def test_an_unknown_kind_is_an_error():
    # Branch: a Kind cell KINDS does not hold.
    text = _section("| Situation | Kind | Message |", "|---|---|---|", "| A thing | Planner | `'q' is wrong` |")
    with pytest.raises(ValueError, match="line 5: the kind 'Planner'"):
        documented_errors.rows(text, ["9. Test time"])


def test_a_cell_without_a_span_is_an_error():
    # Branch: a message with no backticked span names no row.
    text = _section("| Situation | Kind | Message |", "|---|---|---|", "| A thing | Binder | plain words |")
    with pytest.raises(ValueError, match="line 5: the Message cell has no backticked span"):
        documented_errors.rows(text, ["9. Test time"])


def test_a_table_without_a_message_or_cause_is_an_error():
    # Branch: a table whose rows are no errors.
    text = _section("| Situation | Kind |", "|---|---|", "| A thing | Binder |")
    with pytest.raises(ValueError, match="no Message or Cause column"):
        documented_errors.rows(text, ["9. Test time"])
