"""Each error of context/docs/language/errors.md §1 and §2 has one case here, and DeciDB raises it: its kind, at its
place, with a word of its row.

``CASES`` holds one ``ErrorCase`` per row, keyed by the row's key, the first backticked span of its message
(``suites/messages/documented_errors.py``). A row added to errors.md without a case, or a case whose row is gone, fails
``test_every_row_has_one_entry_and_every_entry_a_row``. A case's query has one problem (errors.md rule 4), and the test
checks the kind, the place and one word of the row, never the full text (rule 7). No row of §1 or §2 depends on the
mode: each case runs in the run's mode.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from suites.messages import documented_errors

ERRORS_MD = Path(__file__).resolve().parents[4] / "context" / "docs" / "language" / "errors.md"

#: The sections of errors.md whose rows have a case here.
SECTIONS = ("1. Parse time", "2. Bind time")


@dataclass(frozen=True)
class ErrorCase:
    """A query that raises one row: where the message points (``at``, the text the caret falls in, or a fragment it
    quotes), a word of the row the message holds, and the kind for a row of a table with no ``Kind`` column."""

    sql: str
    at: str | None
    word: str
    kind: str | None = None


#: Two rows: a key, a group, a value and a flag.
_T = "FROM (VALUES (1, 'a', 2.0, true), (2, 'b', 3.0, false)) t(id, g, v, c)"


def _query(clause: str) -> str:
    """A query over ``_T`` with one INT decision, its bound, ``clause`` and the objective."""
    return f"SELECT t.id, x {_T} DECIDE x(INT) SUCH THAT x <= 3 AND {clause} MAXIMIZE SUM(x)"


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
    # A declaration with nothing after it. With an objective where its constraints belong, the caret is on the objective.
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
}

#: A row an existing test reaches with a process trick or a long solve: its key, and the id of that test.
REACHED_BY: dict[str, str] = {}

#: A row no plain query reaches: its key, and why, naming the source that raises it.
NO_QUERY_REACHES: dict[str, str] = {}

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
    case, row = CASES[key], ROWS[key]
    decidb_cli.assert_error_at(case.sql, kind=row.kind or case.kind, at=case.at, word=case.word)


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
