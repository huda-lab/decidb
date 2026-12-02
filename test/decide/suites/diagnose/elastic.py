"""The oracle of a DIAGNOSE repair: the elastic program of ``context/docs/diagnostics/infeasible/done.md`` § Elastic
engine, solved in gurobipy.

A test states its query once, as the language oracle reads it (``AnrModel``: its rows and decisions), and each clause
as written as a ``Knob``: the text DIAGNOSE quotes it by, its tier and its statement as a function of the slack that
loosens it (``x <= 5 + s``, ``x >= lo - s``, an ``=`` signed, ``x = 5 + s``). The tiers are ``edit``, a bound the
user can retype; ``data``, a bound whose written right side reads data (a virtual offset); and ``drop``, a source
group that is removed or kept whole (``<>``, ``IN``, ``norm(e, 0)``), whose statement takes no slack. A two-ended
clause (a ``BETWEEN``, or an ``=`` on MIN or MAX, which is a range) has one part per end, lower end first, each with
its own slack; an end whose bound reads data is a part of its own tier, ``(DATA, statement)``. A part the language oracle does not state (a product of decisions, ``IN``, ``norm(e, 0)``) is a
``Rows`` part: the recorder statements it adds.

The program, in the slack scope the query runs in:

    outer:     min |G|                       (omitted drop-only groups)
    stage 1D:  D* = min Σ s_data             for fixed G
    stage 1E:  E* = min Σ αᵢ s_edit          subject to D ≤ D*, fixed G

A slack is non-negative and uncapped; an ``=`` has two, and its amount is their signed difference. In the query
scope a part has one slack, shared by every row it emits; in the expanded scope it has one per class of the knob's
``key``. A decision's own domain (the default floor 0, a BOOLEAN's 0/1) is rigid; a written constant floor replaces
the default one (D41), so a case with one states the decision signed and the floor as a knob.

An editable slack is weighted ``ref / rms``, ``rms`` the root-mean-square coefficient of its row and ``ref`` the
least editable ``rms`` (the "Scale-normalized editable weights" paragraph). A MIN or MAX row reads as the docs
formulate it: in its easy direction one row per member, otherwise one row over the helper. Three rows are read one
way: a row with no nonzero coefficient weighs 1 (its slack is fixed by its constant whatever the decisions do); a
quadratic row counts its linear coefficients only; and a slack shared by several rows takes the ``rms`` of all their
coefficients pooled, so it does not depend on row order.

``Elastic.judge`` reads DeciDB's repair from the relation and holds it to the program's optimum: the drop count is
|G|*, the repair applied to this model (its drops omitted, every slack fixed at the amount its repair text states) is
feasible, its data offsets sum to D* and its weighted loosening to E*, each repair is its clause rendered with those
amounts (``render``), and each edit's ``kind`` says whether every moved end is a literal (``kind_of``). It does not ask for the oracle's
own repair: when several are least, each passes.
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass, field
from typing import Callable, Sequence

from suites.diagnose.relation import amounts as _amounts
from suites.diagnose.relation import edits as _edits
from testkit.judge.invariants import assert_edits_are_users_text
from testkit.oracle.language import (
    CONSTANT,
    GLOBAL,
    AnrModel,
    Col,
    Column,
    Decision,
    Extremum,
    Objective,
    Scope,
    Var,
    clause,
    eq,
    le,
    lift,
    reduce,
)
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import FLOAT, TWO_GAPS

EDIT, DATA, DROP = "edit", "data", "drop"

#: The kinds of an infeasible edit: an offset over a bound that is no literal, a literal retyped, a rule removed.
ADD_OFFSET, CHANGE_LITERAL, REMOVE_RULE = "add offset", "change literal", "remove rule"


@dataclass(frozen=True)
class Rows:
    """A part the language oracle does not state. ``statements(column, slack)`` lists what it adds, each a recorder
    method and its arguments: ``column(name, i)`` is decision ``name``'s column at row ``i``, and ``slack(i)`` the
    part's slack column there (None for a drop-only part), which the statement places itself."""

    statements: Callable


@dataclass(frozen=True)
class Knob:
    """A clause as written: its text as DIAGNOSE quotes it, its tier, its parts, and in the expanded scope the key
    of its slack and the key values a finding applies to at a row (``label``)."""

    text: str
    tier: str
    parts: tuple
    key: object = GLOBAL
    label: Callable | None = None


def listed(value) -> str:
    """A key value as `applies_to` lists it (guide §8.1): a NULL as ``NULL``, a number bare, a text bare unless its bare
    form would be misread (empty, surrounding spaces, a comma, a parenthesis or a quote, or the word ``all`` or
    ``NULL``), which is written as an SQL literal."""
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if text and text == text.strip() and not set(",()'") & set(text) and text.lower() not in ("all", "null"):
        return text
    return "'" + text.replace("'", "''") + "'"


def edit(text: str, *parts, key=GLOBAL, label=None) -> Knob:
    return Knob(text, EDIT, parts, key, label)


def data(text: str, *parts, key=GLOBAL, label=None) -> Knob:
    return Knob(text, DATA, parts, key, label)


def drop(text: str, *parts) -> Knob:
    return Knob(text, DROP, parts)


@dataclass
class Optimum:
    """The program's optima and one least repair: the dropped clauses, D*, E* (None when not asked for) and each
    slack column's value."""

    dropped: tuple
    data: float
    edit: float | None
    slacks: dict = field(default_factory=dict)
    #: The repair in the query scope, one ``(clause, amount)`` per dropped clause (amount None) and per moved part.
    edits: list = field(default_factory=list)


@dataclass
class _Part:
    knob: Knob
    statement: object
    slack: str | None  # the slack decision; None for a drop-only part
    minus: str | None  # the second slack of an `=`
    sense: str | None  # the comparison of a language part
    tier: str  # the knob's, or a two-ended clause's end of its own (``(DATA, statement)``)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

_OPERATOR = re.compile(r" (<=|>=|<>|<|>|=) ")
_LITERAL = re.compile(r"-?\d+(\.\d+)?(e[+-]?\d+)?")
#: A number in a rendered clause.
_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:e[+-]?\d+)?")


def _number(value: float) -> str:
    if value == round(value):
        return str(int(round(value)))
    return f"{value:.12g}"


def _moved(bound: str, delta: float) -> str:
    """``bound`` moved by ``delta``: a literal takes its new value, any other bound the offset as written."""
    if delta == 0:
        return bound
    if _LITERAL.fullmatch(bound):
        return _number(float(bound) + delta)
    return f"{bound} + {_number(delta)}" if delta > 0 else f"{bound} - {_number(-delta)}"


def _ends(text: str, parts: int) -> tuple[str, str, list[str]]:
    """``text`` as its left side, its operator and its written bounds, one per part: a two-ended clause (a ``BETWEEN``,
    or an ``=`` read as a range) has its low and high end."""
    if parts == 2 and " BETWEEN " in text:
        lhs, ends = text.rsplit(" BETWEEN ", 1)
        return lhs, "BETWEEN", ends.split(" AND ", 1)
    lhs, operator, bound = _split(text)
    assert parts == 1 or operator == "=", text
    return lhs, operator, [bound] * parts


def render(text: str, amounts: Sequence[float]) -> str:
    """The suggested change of ``text`` loosened by ``amounts``, one per part. A literal bound moves by the amount,
    outward; any other bound keeps its text and takes the amount as an offset (``x <= col + d``, ``x >= col - d``, an
    ``=`` by its sign); a two-ended clause spells the ``BETWEEN`` with each end moved (done.md, "Data bounds",
    "Reading the result", "A ``BETWEEN`` is one written clause", "An ``=`` on a MIN/MAX is a range")."""
    lhs, operator, ends = _ends(text, len(amounts))
    if len(amounts) == 2:
        return f"{lhs} BETWEEN {_moved(ends[0], -amounts[0])} AND {_moved(ends[1], amounts[1])}"
    (amount,) = amounts
    delta = -amount if operator in (">=", ">") else amount
    return f"{lhs} {operator} {_moved(ends[0], delta)}"


def kind_of(text: str, amounts: Sequence[float]) -> str:
    """The kind of the edit ``render`` spells: a literal change when every end it moves is a literal as written, an
    offset when any moved end is not (a bound read from data, or one with a decision in it)."""
    _, _, ends = _ends(text, len(amounts))
    offset = any(a != 0.0 and not _LITERAL.fullmatch(end) for end, a in zip(ends, amounts))
    return ADD_OFFSET if offset else CHANGE_LITERAL


def _reads_as(suggested: str, rendering: str) -> bool:
    """Whether ``suggested`` is ``rendering``: the same text, its numbers equal by value within ``FLOAT``. The docs do
    not say how a number prints (``1.5e+19`` or ``15000000000000000000``), only which number it is."""
    if _NUMBER.split(suggested) != _NUMBER.split(rendering):
        return False
    pairs = zip(_NUMBER.findall(suggested), _NUMBER.findall(rendering))
    return all(math.isclose(float(a), float(b), rel_tol=FLOAT, abs_tol=FLOAT) for a, b in pairs)


def _split(text: str) -> tuple[str, str, str]:
    """``text`` at its comparison: the last spaced operator, after any ``when``/``per`` in front."""
    matches = list(_OPERATOR.finditer(text))
    assert matches, f"no comparison in {text!r}"
    last = matches[-1]
    return text[: last.start()], last.group(1), text[last.end() :]


# ---------------------------------------------------------------------------
# The program
# ---------------------------------------------------------------------------


class Elastic:
    """The elastic program of one query, in the ``query`` or ``expanded`` slack scope."""

    def __init__(self, model: AnrModel, knobs: Sequence[Knob], *, scope: str = "query"):
        assert scope in ("query", "expanded"), scope
        texts = [knob.text for knob in knobs]
        assert len(set(texts)) == len(texts), f"two knobs quote one text: {texts}"
        self.knobs = list(knobs)
        self.scope = scope
        self.parts: list[_Part] = []
        slacks = []
        for k, knob in enumerate(knobs):
            for j, statement in enumerate(knob.parts):
                tier, statement = statement if isinstance(statement, tuple) else (knob.tier, statement)
                sense = None if isinstance(statement, Rows) else statement(lift(0.0)).body.sense
                if tier == DROP:
                    self.parts.append(_Part(knob, statement, None, None, sense, tier))
                    continue
                key = knob.key if scope == "expanded" else GLOBAL
                # A strict comparison steps onto the whole numbers (D60), so its slack is whole too: the side it
                # loosens is whole-numbered, and its least slack with it.
                whole = VarType.INTEGER if sense in ("<", ">") else VarType.CONTINUOUS
                name = f"__slack{k}_{j}"
                minus = f"{name}_minus" if sense == "=" else None
                slacks += [Decision(n, key=key, var_type=whole, lb=0.0) for n in (name, minus) if n]
                self.parts.append(_Part(knob, statement, name, minus, sense, tier))
        self.model = AnrModel(model.rows, [*model.decisions.values(), *slacks])
        self._index = {id(row): i for i, row in enumerate(self.model.rows)}
        self._weights: dict | None = None
        self._layer: list[tuple] = []
        self._optimum: Optimum | None = None

    # -- columns ---------------------------------------------------------------

    def _column(self, name: str, i: int) -> str | None:
        """Decision ``name``'s solver column at row ``i``, as the language oracle names it."""
        instance = self.model.classes[name][i]
        return None if instance is None else f"{name}#{instance}"

    def _slack(self, part: _Part) -> object:
        """The slack a part's statement takes: one slack, or the signed pair of an ``=``."""
        if part.slack is None:
            return lift(0.0)
        return Var(part.slack) - Var(part.minus) if part.minus else Var(part.slack)

    def _scope(self, part: _Part) -> Scope:
        return part.statement(self._slack(part))

    def _kept(self, part: _Part) -> list[int]:
        """The rows a part keeps: its ``when``'s."""
        when = None if isinstance(part.statement, Rows) else self._scope(part).when
        return [i for i, row in enumerate(self.model.rows) if when is None or when(row) is True]

    # -- weights ---------------------------------------------------------------

    def _rows_of(self, part: _Part) -> list[tuple[str, list[float]]]:
        """Each row of a part: its slack column and its coefficients, its slack aside. A row over a MIN or MAX in
        its easy direction bounds each member (guide §6, done.md "per-member"), so it reads each member's, the first
        member first; any other reads the helper as a column with its factor ("one clause row over the helper"). A
        quadratic row reads its linear coefficients only."""
        slack_names = {part.slack, part.minus}
        out = []
        if isinstance(part.statement, Rows):
            statements = part.statement.statements(self._column, lambda i: self._column(part.slack, i))
            for method, *arguments in statements:
                coefficients = arguments[0]
                columns = [c for c in coefficients if c.split("#")[0] in slack_names]
                assert len(columns) == 1, f"a row of {part.knob.text!r} places no slack, or two: {coefficients}"
                out.append((columns[0], [v for c, v in coefficients.items() if c not in columns]))
            return out
        for instance in self.model.instances(self._scope(part)):
            atoms = [a for a in instance.form if isinstance(a, Column) and a.name == part.slack]
            assert len(atoms) == 1, f"a row of {part.knob.text!r} reads no slack: {instance.form}"
            rest = {
                a: v
                for a, v in instance.form.items()
                if a != CONSTANT and not (isinstance(a, Column) and a.name in slack_names)
            }
            ((atom, factor),) = rest.items() if len(rest) == 1 else ((None, 0.0),)
            column = f"{part.slack}#{atoms[0].instance}"
            if isinstance(atom, Extremum) and _easy(atom.kind, factor, instance.sense):
                for member in atom.members:
                    out.append((column, [factor * c for a, c in member if a != CONSTANT]))
            else:
                out.append((column, list(rest.values())))
        return out

    def weights(self) -> dict[str, float]:
        """Each editable slack column's weight ``ref / rms``, its rms pooled over every coefficient of every row it
        enters; 1 for a column with no nonzero coefficient."""
        if self._weights is not None:
            return self._weights
        pooled: dict[str, list[float]] = {}
        for part in self.parts:
            if part.tier == EDIT:
                for column, coefficients in self._rows_of(part):
                    pooled.setdefault(column, []).extend(coefficients)
        norms = {column: _rms(coefficients) for column, coefficients in pooled.items()}
        positive = [norm for norm in norms.values() if norm > 0]
        ref = min(positive) if positive else 1.0
        self._weights = {column: ref / norm if norm > 0 else 1.0 for column, norm in norms.items()}
        return self._weights

    # -- solving ---------------------------------------------------------------

    def _cost(self, tier: str, weight: Callable[[str], float] | None = None) -> object:
        """Σ weighted slack of a tier's parts, each slack column once and an ``=``'s two slacks both; ``weight`` maps
        a slack column to its weight, by default ``weights()`` for the editable tier and 1 for the data tier."""
        if weight is None:
            weights = self.weights() if tier == EDIT else {}
            weight = lambda column: weights.get(column, 1.0)
        index = self._index
        total = lift(0.0)
        for part in self.parts:
            if part.tier != tier:
                continue
            factor = Col(lambda row, p=part: weight(self._column(p.slack, index[id(row)])))
            body = Var(part.slack) + Var(part.minus) if part.minus else Var(part.slack)
            key = part.knob.key if self.scope == "expanded" else GLOBAL
            total = total + reduce("sum", factor * body, per=key)
        return total

    def _has(self, tier: str) -> bool:
        return any(part.tier == tier for part in self.parts)

    def _solve(self, solver, dropped, *, tier=None, weight=None, budget=None, pins=None):
        """The program with ``dropped`` omitted: minimizing ``tier``'s slack (weighted by ``weight``), under
        ``D <= budget``, or with each slack pinned to ``pins`` (a slack column to its signed value; an absent one
        is 0)."""
        clauses, rows = [], []
        for part in self.parts:
            if part.knob.text in dropped:
                continue
            if isinstance(part.statement, Rows):
                rows.append(part)
            else:
                clauses.append(self._scope(part))
            if pins is not None and part.slack is not None:
                index = self._index
                value = Col(lambda row, p=part: pins.get(self._column(p.slack, index[id(row)]), 0.0))
                key = part.knob.key if self.scope == "expanded" else GLOBAL
                clauses.append(clause(eq(self._slack(part), value), per=key))
        if budget is not None and self._has(DATA):
            clauses.append(clause(le(self._cost(DATA), budget), per=GLOBAL))

        def state(recorder, column):
            for part in rows:
                slack = (lambda i, p=part: column(p.slack, i)) if part.slack else (lambda i: None)
                for method, *arguments in part.statement.statements(column, slack):
                    getattr(recorder, method)(*arguments)

        objective = None if tier is None else Objective(ObjSense.MINIMIZE, self._cost(tier, weight))
        return self.model.solve(solver, clauses, objective, state if rows else None)

    def optimum(self, solver) -> Optimum:
        """|G|*, D* and E*, and one least repair."""
        if self._optimum is not None:
            return self._optimum
        groups = [knob.text for knob in self.knobs if knob.tier == DROP]
        for size in range(len(groups) + 1):
            layer = []
            for dropped in itertools.combinations(groups, size):
                solution = self._solve(solver, dropped, tier=DATA)
                assert solution.status in (SolverStatus.OPTIMAL, SolverStatus.INFEASIBLE), solution
                if solution.status == SolverStatus.OPTIMAL:
                    layer.append((dropped, solution))
            if layer:
                break
        else:
            raise AssertionError("no drop set restores feasibility: the elastic program is infeasible")
        least = min(solution.objective for _, solution in layer)
        layer = [(d, s) for d, s in layer if TWO_GAPS.holds(s.objective, least)]
        self._layer = [dropped for dropped, _ in layer]
        best = None
        for dropped, solution in layer:
            solution = self._solve(solver, dropped, tier=EDIT, budget=solution.objective)
            assert solution.status == SolverStatus.OPTIMAL, solution
            if best is None or solution.objective < best[1].objective:
                best = (dropped, solution)
        dropped, solution = best
        slacks = {f"{c.name}#{c.instance}": v for c, v in solution.values.items() if c.name.startswith("__slack")}
        edits = [(text, None) for text in dropped]
        if self.scope == "query":
            for part in self.parts:
                amount = slacks.get(f"{part.slack}#0", 0.0) - slacks.get(f"{part.minus}#0", 0.0)
                if part.slack and not TWO_GAPS.holds(amount, 0.0):
                    edits.append((part.knob.text, amount))
        self._optimum = Optimum(dropped, least, solution.objective, slacks, edits)
        return self._optimum

    # -- judging ---------------------------------------------------------------

    def judge(self, solver, sql: str, rows: Sequence[dict]) -> None:
        """Hold the repair in ``rows`` (the relation, one dict per row) to the program's optimum."""
        assert {r["outcome"] for r in rows} == {"infeasible"}, f"not an infeasible query's relation:\n{rows}"
        findings = _edits(rows)
        assert findings, f"no repair:\n{rows}"
        assert len(rows) - len(findings) <= 1, f"more than one final row:\n{rows}"
        assert all(r["kind"] in (ADD_OFFSET, CHANGE_LITERAL, REMOVE_RULE) for r in findings), f"not a repair:\n{rows}"
        assert_edits_are_users_text(sql, [r for r in findings if r["repair"] != "NULL"], "reported repair")
        dropped, pins, named = [], {}, []
        for finding in findings:
            knob = self._knob_of(finding)
            named.append(knob.text)
            if finding["kind"] == REMOVE_RULE:
                assert knob.tier == DROP, f"{knob.text!r} is removed, but it is not a drop-only group"
                assert finding["repair"] == "NULL", finding
                dropped.append(knob.text)
                continue
            assert knob.tier != DROP, f"{knob.text!r} is loosened, but it can only be removed"
            parts = [p for p in self.parts if p.knob is knob]
            moved = _amounts(finding["clause"], finding["repair"])
            assert len(moved) == len(parts), f"{finding['repair']!r} moves {len(moved)} ends of {knob.text!r}"
            rendering = render(knob.text, moved)
            assert _reads_as(finding["repair"], rendering), f"{finding['repair']!r} reads {rendering!r}"
            assert finding["kind"] == kind_of(knob.text, moved), finding
            for part, amount in zip(parts, moved):
                if amount == 0.0:
                    continue
                for column in self._columns_of(part, finding):
                    prior = pins.setdefault(column, amount)
                    assert TWO_GAPS.holds(amount, prior), f"one slack of {knob.text!r} reads {prior} and {amount}"
        if self.scope == "query":
            assert len(set(named)) == len(named), f"a clause is named twice:\n{findings}"
        optimum = self.optimum(solver)
        assert len(dropped) == len(
            optimum.dropped
        ), f"the repair drops {dropped}; the least repair drops {len(optimum.dropped)}, e.g. {optimum.dropped}"
        feasible = self._solve(solver, tuple(dropped), pins=pins)
        assert feasible.status == SolverStatus.OPTIMAL, f"the repair leaves the query infeasible: {pins}"
        tiers = {p.slack: p.tier for p in self.parts if p.slack}
        offsets = sum(abs(a) for c, a in pins.items() if tiers[c.split("#")[0]] == DATA)
        assert TWO_GAPS.holds(offsets, optimum.data), f"data offsets {offsets}, least {optimum.data}"
        weights = self.weights()
        spent = sum(abs(a) * weights.get(c, 1.0) for c, a in pins.items() if tiers[c.split("#")[0]] == EDIT)
        least = min(self._solve(solver, d, tier=EDIT, budget=optimum.data).objective for d in self._layer)
        assert TWO_GAPS.holds(spent, least), f"loosening {spent}, least {least} under the weights {weights}"

    def _knob_of(self, finding: dict) -> Knob:
        """The knob a finding names: the clause as written."""
        for knob in self.knobs:
            if knob.text == finding["clause"]:
                return knob
        raise AssertionError(f"the repair names a clause the model has not: {finding['clause']!r}")

    def _columns_of(self, part: _Part, finding: dict) -> list[str]:
        """The slack column a finding reports: the part's one in the query scope; in the expanded scope the one at
        the kept row it applies to (counted from 1), at the rows whose key values it lists, or the part's only one
        (``all``)."""
        if self.scope == "query":
            assert finding["applies_to"] == "all", finding
            return [f"{part.slack}#0"]
        applies_to = finding["applies_to"]
        if applies_to.isdigit():
            rows = [self._kept(part)[int(applies_to) - 1]]
        elif applies_to != "all":
            assert part.knob.label, f"{part.knob.text!r} names key values but states no label"
            rows = [i for i, row in enumerate(self.model.rows) if part.knob.label(row) == applies_to]
        else:
            rows = self._kept(part)
        columns = {self._column(part.slack, i) for i in rows} - {None}
        assert len(columns) == 1, f"{finding} names {len(columns)} slacks of {part.knob.text!r}"
        return list(columns)


def _easy(kind: str, factor: float, sense: str) -> bool:
    """Does ``factor * kind(...) sense 0`` face its easy direction: a MAX held down, a MIN held up (a negative factor
    reverses the relation)?"""
    below = sense in ("<=", "<")
    return (kind == "max") == (below == (factor > 0))


def _rms(values: Sequence[float]) -> float:
    values = [v for v in values if v != 0.0]
    return math.sqrt(sum(v * v for v in values) / len(values)) if values else 0.0
