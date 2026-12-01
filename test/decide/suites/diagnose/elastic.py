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
formulate it: in its easy direction one row per member, otherwise one row over the helper. The docs leave three rows
open. A row with no coefficient is weighted 1: its slack is fixed by its constant whatever the decisions do, so its
weight adds the same cost to every repair and changes no choice. Two readings are open, and only matter beside another
editable slack: a slack shared by rows of different ``rms``, and a quadratic row, whose quadratic coefficients may or
may not count. ``judge`` holds the repair to every end of each open range (``vertices``): a repair least at every end
is least between them; one least at some ends only is ``Undefined``, the docs not saying which reading holds.

``Elastic.judge`` reads DeciDB's repair from the relation and holds it to the program's optimum: the drop count is
|G|*, the repair applied to this model (its drops omitted, every slack fixed at the amount reported for it) is
feasible, its data offsets sum to D* and its weighted loosening to E*, and each suggested change is its clause
rendered with the reported amount (``render``); in the expanded scope a per-row finding quotes its clause at its row's
values (``x >= 5`` for ``x >= hi``, guide §8.1). It does not ask for the oracle's own repair: when several are least,
each passes.
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass, field
from typing import Callable, Sequence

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

#: The relation's rows that report the repaired query's objective, not an edit.
_OBJECTIVE_ROWS = ("achievable_objective", "unbounded_after_fix")
#: What a removal suggests (done.md, "Reading + reporting"); it has no amount.
_REMOVE = "remove this clause"
#: The `edit_source` of a loosening.
_LOOSEN = ("source_literal", "virtual_offset", "expanded_row", "expanded_group")


class Undefined(Exception):
    """The docs do not define a weight this model's least repair depends on."""


@dataclass(frozen=True)
class Rows:
    """A part the language oracle does not state. ``statements(column, slack)`` lists what it adds, each a recorder
    method and its arguments: ``column(name, i)`` is decision ``name``'s column at row ``i``, and ``slack(i)`` the
    part's slack column there (None for a drop-only part), which the statement places itself."""

    statements: Callable


@dataclass(frozen=True)
class Knob:
    """A clause as written: its text as DIAGNOSE quotes it, its tier, its parts, and in the expanded scope the key
    of its slack and the group a finding names at a row (``label``)."""

    text: str
    tier: str
    parts: tuple
    key: object = GLOBAL
    label: Callable | None = None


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
    #: The repair as the relation's edits read it, in the query scope: each dropped clause and each moved part.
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


def render(text: str, amounts: Sequence[float]) -> str:
    """The suggested change of ``text`` loosened by ``amounts``, one per part. A literal bound moves by the amount,
    outward; any other bound keeps its text and takes the amount as an offset (``x <= col + d``, ``x >= col - d``, an
    ``=`` by its sign); a two-ended clause spells the ``BETWEEN`` with each end moved (done.md, "Data bounds",
    "Reading the result", "A ``BETWEEN`` is one written clause", "An ``=`` on a MIN/MAX is a range")."""
    if len(amounts) == 2:
        if " BETWEEN " in text:
            lhs, ends = text.rsplit(" BETWEEN ", 1)
            low, high = ends.split(" AND ", 1)
        else:
            lhs, operator, low = _split(text)
            assert operator == "=", text
            high = low
        return f"{lhs} BETWEEN {_moved(low, -amounts[0])} AND {_moved(high, amounts[1])}"
    (amount,) = amounts
    lhs, operator, bound = _split(text)
    delta = -amount if operator in (">=", ">") else amount
    return f"{lhs} {operator} {_moved(bound, delta)}"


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
        self._vertices: list | None = None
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

    def _rows_of(self, part: _Part) -> list[tuple[str, tuple[float, ...]]]:
        """Each row of a part: its slack column and the readings of its rms coefficient, its slack aside. A row over a
        MIN or MAX in its easy direction bounds each member (guide §6, done.md "per-member"), so it reads each
        member's; any other reads the helper as a column with its factor ("one clause row over the helper"). A
        quadratic row reads two ways, the docs leaving open whether its quadratic coefficients count."""
        slack_names = {part.slack, part.minus}
        out = []
        if isinstance(part.statement, Rows):
            statements = part.statement.statements(self._column, lambda i: self._column(part.slack, i))
            for method, *arguments in statements:
                coefficients = arguments[0]
                columns = [c for c in coefficients if c.split("#")[0] in slack_names]
                assert len(columns) == 1, f"a row of {part.knob.text!r} places no slack, or two: {coefficients}"
                rest = [v for c, v in coefficients.items() if c not in columns]
                readings = (_rms(rest),)
                if method == "add_quadratic_constraint":
                    readings += (_rms(rest + list(arguments[1].values())),)
                out.append((columns[0], readings))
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
            if isinstance(atom, Extremum) and _easy(atom.kind, factor, instance.sense):
                members = [[factor * c for a, c in member if a != CONSTANT] for member in atom.members]
                readings = tuple(_rms(member) for member in members)
            else:
                readings = (_rms(list(rest.values())),)
            out.append((f"{part.slack}#{atoms[0].instance}", readings))
        return out

    def vertices(self) -> list[dict[str, float]]:
        """The editable slack columns' weights ``ref / rms`` at each end of the readings the docs leave open: one
        dict when every rms is given. A column's readings are its rows' (a slack shared by rows of different rms, a
        quadratic row's two); a repair least at every end is least between them, since the least cost is concave in
        the weights and a repair's cost linear."""
        if self._vertices is not None:
            return self._vertices
        ranges: dict[str, tuple] = {}
        for part in self.parts:
            if part.tier == EDIT:
                for column, readings in self._rows_of(part):
                    lo, hi = ranges.get(column, (min(readings), max(readings)))
                    ranges[column] = (min(lo, *readings), max(hi, *readings))
        # A sole editable slack weighs 1 whatever its rms.
        open_ = [c for c, (lo, hi) in ranges.items() if hi - lo > FLOAT * hi] if len(ranges) > 1 else []
        self._vertices = []
        for ends in itertools.product((0, 1), repeat=len(open_)):
            norms = {column: lo for column, (lo, _) in ranges.items()}
            norms.update({column: ranges[column][end] for column, end in zip(open_, ends)})
            positive = [norm for norm in norms.values() if norm > 0]
            ref = min(positive) if positive else 1.0
            weights = {column: ref / norm if norm > 0 else 1.0 for column, norm in norms.items()}
            if weights not in self._vertices:
                self._vertices.append(weights)
        return self._vertices

    def weights(self) -> dict[str, float]:
        """Each editable slack column's weight ``ref / rms``; ``Undefined`` when the docs leave an rms open (a
        quadratic row's, a slack's shared by rows of different rms) beside another editable slack."""
        vertices = self.vertices()
        if len(vertices) > 1:
            raise Undefined("an rms the docs leave open (a quadratic row's, or a shared slack's) beside another slack")
        return vertices[0]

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

    def optimum(self, solver, *, edit_budget: bool = True) -> Optimum:
        """|G|*, D* and E*, and one least repair. ``edit_budget=False`` stops at D*, for a model whose weights are
        ``Undefined``."""
        if self._optimum is not None and (self._optimum.edit is not None or not edit_budget):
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
            if edit_budget:
                solution = self._solve(solver, dropped, tier=EDIT, budget=solution.objective)
                assert solution.status == SolverStatus.OPTIMAL, solution
            if best is None or (edit_budget and solution.objective < best[1].objective):
                best = (dropped, solution)
        dropped, solution = best
        slacks = {f"{c.name}#{c.instance}": v for c, v in solution.values.items() if c.name.startswith("__slack")}
        edits = [{"subject": text, "edit_kind": "drop"} for text in dropped]
        if self.scope == "query":
            for part in self.parts:
                amount = slacks.get(f"{part.slack}#0", 0.0) - slacks.get(f"{part.minus}#0", 0.0)
                if part.slack and not TWO_GAPS.holds(amount, 0.0):
                    edits.append({"subject": part.knob.text, "edit_kind": "loosen", "amount": amount})
        self._optimum = Optimum(dropped, least, solution.objective if edit_budget else None, slacks, edits)
        return self._optimum

    # -- judging ---------------------------------------------------------------

    def judge(self, solver, sql: str, rows: Sequence[dict], *, edit_budget: bool = True) -> None:
        """Hold the repair in ``rows`` (the relation, one dict per row) to the program's optimum. ``edit_budget=False``
        leaves E unjudged, for a model whose weights are ``Undefined``."""
        assert {r["state"] for r in rows} == {"infeasible"}, f"not an infeasible query's relation:\n{rows}"
        findings = [r for r in rows if r["edit_source"] not in _OBJECTIVE_ROWS]
        assert findings, f"no repair:\n{rows}"
        assert all(r["edit_source"] in (*_LOOSEN, "remove_only") for r in findings), f"not a repair:\n{rows}"
        assert_edits_are_users_text(
            sql,
            [
                {"subject": r["clause"], "suggested_change": r["suggested_change"]}
                for r in findings
                if r["amount"] != "NULL"
            ],
            "reported repair",
        )
        dropped, pins, named = [], {}, []
        for finding in findings:
            knob, text = self._knob_of(finding)
            named.append(knob.text)
            if finding["edit_source"] == "remove_only":
                assert knob.tier == DROP, f"{knob.text!r} is removed, but it is not a drop-only group"
                assert (finding["suggested_change"], finding["amount"]) == (_REMOVE, "NULL"), finding
                dropped.append(knob.text)
                continue
            assert knob.tier != DROP, f"{knob.text!r} is loosened, but it can only be removed"
            amount = float(finding["amount"])
            part = self._part_of(knob, text, finding["suggested_change"], amount)
            for column in self._columns_of(part, finding):
                prior = pins.setdefault(column, amount)
                assert TWO_GAPS.holds(amount, prior), f"one slack of {knob.text!r} reads {prior} and {amount}"
        if self.scope == "query":
            assert len(set(named)) == len(named), f"a clause is named twice:\n{findings}"
        vertices = self.vertices() if edit_budget else []
        optimum = self.optimum(solver, edit_budget=False)
        assert len(dropped) == len(
            optimum.dropped
        ), f"the repair drops {dropped}; the least repair drops {len(optimum.dropped)}, e.g. {optimum.dropped}"
        feasible = self._solve(solver, tuple(dropped), pins=pins)
        assert feasible.status == SolverStatus.OPTIMAL, f"the repair leaves the query infeasible: {pins}"
        tiers = {p.slack: p.tier for p in self.parts if p.slack}
        offsets = sum(abs(a) for c, a in pins.items() if tiers[c.split("#")[0]] == DATA)
        assert TWO_GAPS.holds(offsets, optimum.data), f"data offsets {offsets}, least {optimum.data}"
        loosened = {c: a for c, a in pins.items() if tiers[c.split("#")[0]] == EDIT and a != 0.0}
        misses = []
        for weights in vertices:
            spent = sum(abs(a) * weights.get(c, 1.0) for c, a in loosened.items())
            least = min(
                self._solve(solver, d, tier=EDIT, weight=lambda c: weights.get(c, 1.0), budget=optimum.data).objective
                for d in self._layer
            )
            if not TWO_GAPS.holds(spent, least):
                misses.append(f"loosening {spent}, least {least} under the weights {weights}")
        assert not vertices or len(misses) < len(vertices), "; ".join(misses)
        if misses:
            raise Undefined(f"the repair is least under one reading of an open rms, not another: {misses}")

    def _knob_of(self, finding: dict) -> tuple[Knob, str]:
        """The knob a finding names and the text it quotes: the clause as written, or in the expanded scope a kept
        row's clause at that row's values (guide §8.1, "at its own row's values")."""
        for knob in self.knobs:
            if knob.text == finding["clause"]:
                return knob, knob.text
        if self.scope == "expanded" and finding["edit_source"] == "expanded_row":
            r = int(finding["row"]) - 1
            matches = []
            for knob in self.knobs:
                kept = self._kept(next(p for p in self.parts if p.knob is knob))
                if (
                    knob.tier != DROP
                    and r < len(kept)
                    and _at(knob.text, self.model.rows[kept[r]]) == finding["clause"]
                ):
                    matches.append(knob)
            assert len(matches) <= 1, f"{finding['clause']!r} reads as {len(matches)} clauses at row {r + 1}"
            if matches:
                return matches[0], finding["clause"]
        raise AssertionError(f"the repair names a clause the model has not: {finding['clause']!r}")

    def _part_of(self, knob: Knob, text: str, suggested: str, amount: float) -> _Part:
        """The part a finding moved: the one whose rendering of ``text`` with ``amount`` is the suggested change."""
        parts = [p for p in self.parts if p.knob is knob]
        renderings = []
        for j, part in enumerate(parts):
            amounts = [0.0] * len(parts)
            amounts[j] = amount
            renderings.append(render(text, amounts))
            if _reads_as(suggested, renderings[-1]):
                return part
        raise AssertionError(f"{text!r} loosened by {amount} reads {renderings}, not {suggested!r}")

    def _columns_of(self, part: _Part, finding: dict) -> list[str]:
        """The slack column a finding reports: the part's one in the query scope; in the expanded scope the one at
        its kept row, at the rows of its group, or the part's only one."""
        if self.scope == "query":
            return [f"{part.slack}#0"]
        if finding["row"] not in ("", "NULL"):
            rows = [self._kept(part)[int(finding["row"]) - 1]]
        elif finding["group"] not in ("", "NULL"):
            assert part.knob.label, f"{part.knob.text!r} names groups but states no label"
            rows = [i for i, row in enumerate(self.model.rows) if part.knob.label(row) == finding["group"]]
        else:
            rows = self._kept(part)
        columns = {self._column(part.slack, i) for i in rows} - {None}
        assert len(columns) == 1, f"{finding} names {len(columns)} slacks of {part.knob.text!r}"
        return list(columns)


def _at(text: str, row: dict) -> str:
    """``text`` at a row's values: each column the row has, spelled as its number."""

    def value(match):
        v = row.get(match.group(0))
        return _number(float(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else match.group(0)

    return re.sub(r"\b[A-Za-z_]\w*\b", value, text)


def _easy(kind: str, factor: float, sense: str) -> bool:
    """Does ``factor * kind(...) sense 0`` face its easy direction: a MAX held down, a MIN held up (a negative factor
    reverses the relation)?"""
    below = sense in ("<=", "<")
    return (kind == "max") == (below == (factor > 0))


def _rms(values: Sequence[float]) -> float:
    values = [v for v in values if v != 0.0]
    return math.sqrt(sum(v * v for v in values) / len(values)) if values else 0.0
