"""The statements of the scope suites, each a constructor over the language oracle (``testkit/oracle/language.py``).

A scope test states its clauses as these dataclasses, in the form ``suites/language/scope_oracle.py`` reads them:
frozen and positional, with the same fields in the same order and the same defaults. Each gives the language oracle's
statement through one method, ``expr()`` for a part of a side and ``statement()`` for a clause or an objective:

  Reduce            ``factor * agg([when c] [per K]: body) by (key)``  ->  ``Mul(Col(factor), Agg(...))``
  Nested            ``outer(per key: inner(body) by (key))``           ->  ``Agg(outer, Scope(Agg(inner), per=key))``
  Scoped            ``[when c] [per K]: lhs sense rhs``                ->  ``Scope(Cmp(lhs, sense, rhs), when, per)``
  ScopedObjective   ``MAXIMIZE|MINIMIZE [when c]: parts``              ->  ``Objective(sense, parts, when)``
  RowClause         ``terms(row) sense rhs(row)``, once per row        ->  a clause per row
  SumClause         ``SUM(terms(row)) sense rhs``, one clause          ->  a clause ``per ()`` over a sum
  Objective         ``SUM(rows(row)) + once``                          ->  ``Objective(sense, sum + once)``

A side is a tuple of parts: a ``Reduce``, a ``Nested``, or a tuple term, a function of the row that returns its
linear terms (decision name to coefficient, the constant under ``CONSTANT``). The reading is the one
``suites/tooling/test_language_oracle.py`` checks the scope oracle against. ``testkit/cases/scoped.py`` solves and
judges these statements.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence

from testkit.oracle import language as lang
from testkit.oracle.language import GLOBAL, PER_ROW
from testkit.oracle.model import ObjSense

Row = Mapping[str, object]
#: One row's linear terms: decision name -> coefficient, the constant under ``CONSTANT``.
Terms = dict[str, float]
#: A part of a side: a tuple term (a function of the row returning ``Terms``), a ``Reduce`` or a ``Nested``.
Part = object


@dataclass(frozen=True)
class Reduce:
    """``factor * agg([when c] [per K]: body) by (key)``.

    ``body`` gives one row's value (decisions and a ``CONSTANT``); ``when`` keeps a row
    when it returns True (False and None, SQL's NULL, drop it); ``per`` is ``PER_ROW``,
    ``GLOBAL`` or key columns; ``by`` is key columns or a function of the row returning
    a tuple. ``factor`` is a tuple term, read on the row the class is generated from."""

    agg: str
    body: Callable[[Row], Terms]
    when: Callable[[Row], object] | None = None
    per: tuple[str, ...] | None = PER_ROW
    by: tuple[str, ...] | Callable[[Row], tuple] = ()
    factor: Callable[[Row], float] = lambda row: 1.0

    def expr(self) -> lang.Expr:
        operand = lang.Scope(lang.Terms(self.body), self.when, self.per)
        return lang.Mul(lang.Col(self.factor), lang.Agg(self.agg, operand, self.by))


@dataclass(frozen=True)
class Nested:
    """``outer(per key: inner(body) by (key))``: the two-level objective."""

    outer: str
    key: tuple[str, ...]
    inner: str
    body: Callable[[Row], Terms]

    def expr(self) -> lang.Expr:
        inner = lang.Agg(self.inner, lang.Scope(lang.Terms(self.body)), self.key)
        return lang.Agg(self.outer, lang.Scope(inner, per=self.key))


def side(parts: Sequence[Part]) -> lang.Expr:
    """The sum of ``parts``; 0 when there is none."""
    if not parts:
        return lang.Const(0.0)
    return lang.Add(tuple(part.expr() if isinstance(part, (Reduce, Nested)) else lang.Terms(part) for part in parts))


@dataclass(frozen=True)
class Scoped:
    """``[when c] [per K]: lhs sense rhs``, each side the sum of its parts. ``sense`` is
    one of ``<=``, ``>=``, ``=``, ``<``, ``>``, ``<>``; ``<``, ``>`` and ``<>`` step onto the
    whole numbers (``< K`` is ``<= ceil(K) - 1``, ``> K`` is ``>= floor(K) + 1``), which is
    exact only for whole-numbered decision sides (not an AVG)."""

    lhs: tuple
    sense: str
    rhs: tuple = ()
    when: Callable[[Row], object] | None = None
    per: tuple[str, ...] | None = PER_ROW

    def statement(self) -> lang.Scope:
        return lang.Scope(lang.Cmp(side(self.lhs), self.sense, side(self.rhs)), self.when, self.per)


@dataclass(frozen=True)
class ScopedObjective:
    """``MAXIMIZE|MINIMIZE [when c]: sum of parts``, generated once (``per ()``)."""

    sense: ObjSense
    parts: tuple
    when: Callable[[Row], object] | None = None

    def statement(self) -> lang.Objective:
        return lang.Objective(self.sense, side(self.parts), self.when)


@dataclass(frozen=True)
class RowClause:
    """``terms(row) sense rhs(row)``, generated once per row."""

    terms: Callable[[Row], Terms]
    sense: str
    rhs: Callable[[Row], float]

    def statement(self) -> lang.Scope:
        return lang.clause(lang.Cmp(lang.Terms(self.terms), self.sense, lang.Col(self.rhs)))


@dataclass(frozen=True)
class SumClause:
    """``SUM(terms(row)) sense rhs``, one clause over all rows."""

    terms: Callable[[Row], Terms]
    sense: str
    rhs: float

    def statement(self) -> lang.Scope:
        total = lang.reduce("sum", lang.Terms(self.terms))
        return lang.clause(lang.Cmp(total, self.sense, lang.Const(float(self.rhs))), per=GLOBAL)


@dataclass(frozen=True)
class Objective:
    """``SUM(rows(row)) + once``: a reducer over the rows plus bare query-wide decisions,
    whose coefficients count once rather than once per row."""

    sense: ObjSense
    rows: Callable[[Row], Terms] = lambda row: {}
    once: Terms = field(default_factory=dict)

    def statement(self) -> lang.Objective:
        once = dict(self.once)
        return lang.Objective(self.sense, lang.reduce("sum", lang.Terms(self.rows)) + lang.Terms(lambda row: once))
