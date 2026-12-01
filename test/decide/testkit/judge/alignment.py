"""How a test lines DeciDB's answer up with the reference's variables: its statement of the row key (Strategy).

An ``Alignment`` places each cell of its decision columns on a variable of the reference (``Placed``), says which of
the reference's names it owns, and the value of an owned name no cell gives. The judge's step 1 is its ``place``: a
cell on a name the reference does not have, a NULL where the reference has a variable, a value where it has none, and
an owned name no cell gives are each an ``ALIGN`` finding.

- ``by_template({"x": "x_{row}"})`` names a cell's variable by ``str.format`` over the row's cells and ``{row}``, its
  position; a template with no placeholder names one variable for every row (a query-wide decision). It owns the
  names that match its template with each placeholder read as ``[^_]+``; with ``missing``, an owned name no cell
  gives takes that value.
- ``by_data(oracle_data, decisions)`` pairs DeciDB's rows with the rows the oracle was built from by rank: DeciDB's
  sorted by their other columns, the oracle's by all their fields (``compare_solutions``' rule). It owns
  ``{d}_{i}`` for each row ``i`` of the data and checks the row count. Each data row starts with the answer's other
  columns, in the order the answer prints them; any further fields are inputs of the model the answer does not print.
  Each pair is checked over the printed columns (``FLOAT``), which also shows a tie paired wrongly. A data row with
  fewer fields than the answer's other columns cannot be paired: a finding.
- ``unaligned(reason)`` places nothing, for an answer that prints no decision value. With
  ``decisions_printed=True`` it says the answer prints decisions it cannot line up, which turns the recorded
  reference's prefix guard off.
- ``combine(...)`` joins alignments of different decisions; ``mapped(...)`` is one a test writes as a function.
"""

from __future__ import annotations

import math
import re
import string
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Hashable, Protocol

from testkit.judge.answer import Answer, Cell, Check, Finding
from testkit.oracle.tolerance import FLOAT


@dataclass(frozen=True, slots=True, kw_only=True)
class Placed:
    """One cell on its variable: ``variable`` None where the reference has none for it, ``value`` None for NULL."""

    variable: Hashable | None
    value: Cell
    row: int
    column: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Placement:
    """What step 1 found: the placed cells in reading order and its findings."""

    placed: tuple[Placed, ...]
    findings: tuple[Finding, ...] = ()


class Alignment(Protocol):
    """A test's statement of how the answer's cells name the reference's variables."""

    decisions: frozenset[str]  # the answer columns it places
    reason: str | None  # why the answer cannot be lined up: unaligned's reason, else None

    def place(self, answer: Answer, variables: Mapping[Hashable, object]) -> Placement:
        """The cells of ``decisions`` on the names of ``variables``, with step 1's findings."""

    def owns(self, name: Hashable) -> bool:
        """Whether ``name`` is a decision the answer gives (the namespace rule); every other name is a helper."""

    def missing(self, name: Hashable) -> float | None:
        """The value of an owned name no cell gives; None: a finding."""


def by_template(templates: Mapping[str, str], *, missing: float | None = None) -> Alignment:
    """Each column of ``templates`` names its variable by ``str.format`` over the row's cells and ``{row}``."""
    return _Templates(templates=dict(templates), default=missing)


def by_data(oracle_data: Sequence[Sequence[Cell]], decisions: Sequence[str], *, template: str = "{d}_{i}") -> Alignment:
    """DeciDB's rows paired with ``oracle_data``'s by rank, each decision ``d`` of partner ``i`` named ``template``."""
    return _ByData(data=tuple(tuple(row) for row in oracle_data), names=tuple(decisions), template=template)


def unaligned(reason: str, *, decisions_printed: bool = False) -> Alignment:
    """No cell is placed: the answer holds no decision value, for ``reason``."""
    return _Unaligned(reason=reason, decisions_printed=decisions_printed)


def combine(*alignments: Alignment) -> Alignment:
    """The alignments together, each placing its own decisions."""
    return _Combined(parts=tuple(alignments))


def mapped(
    place: Callable[[Answer], Iterable[Placed]],
    owns: Callable[[Hashable], bool],
    *,
    decisions: Iterable[str],
    missing: float | None = None,
) -> Alignment:
    """An alignment a test writes: ``place`` names each cell's variable, ``owns`` the decision namespace."""
    return _Mapped(placer=place, owner=owns, decisions=frozenset(decisions), default=missing)


def printed_decisions(align: Alignment) -> bool:
    """Whether the answer prints decisions the alignment does not line up: unaligned's ``decisions_printed``."""
    return bool(getattr(align, "decisions_printed", False))


def checked(
    placed: Sequence[Placed], variables: Mapping[Hashable, object], align: Alignment, *, extra: Iterable[Finding] = ()
) -> Placement:
    """Step 1's rules over placed cells: each value on a name ``variables`` has, each NULL on none, and each owned name
    given, by a cell or by the alignment's ``missing``."""
    findings = list(extra)
    given = set()
    for cell in placed:
        findings.extend(_cell_findings(cell, variables))
        given.add(cell.variable)
    found = list(placed)
    for name in variables:
        if name in given or not align.owns(name):
            continue
        value = align.missing(name)
        if value is None:
            findings.append(_finding(name, f"the oracle has a variable {name} that no row of the answer gives"))
        else:
            found.append(Placed(variable=name, value=value, row=-1, column=""))
    return Placement(placed=tuple(found), findings=tuple(findings))


def _cell_findings(cell: Placed, variables: Mapping[Hashable, object]) -> list[Finding]:
    """A value on a name the reference does not have, or a NULL where it has one."""
    where = f"{cell.column} on row {cell.row}"
    if cell.variable is None or cell.variable not in variables:
        if cell.value is None:
            return []
        return [_finding(cell.column, f"{where} shows {cell.value}, and the oracle has no variable for it")]
    if cell.value is None:
        return [_finding(cell.variable, f"{where} is NULL, and the oracle has the variable {cell.variable}")]
    return []


def _finding(label: Hashable, message: str) -> Finding:
    return Finding(check=Check.ALIGN, label=str(label), message=message)


def _owned_pattern(template: str) -> re.Pattern[str]:
    """The names a template owns: its text, with each placeholder read as ``[^_]+``."""
    parts = []
    for text, placeholder, _spec, _conversion in string.Formatter().parse(template):
        parts.append(re.escape(text))
        if placeholder is not None:
            parts.append("[^_]+")
    return re.compile("".join(parts))


@dataclass(frozen=True, slots=True, kw_only=True)
class _Templates:
    templates: dict[str, str]
    default: float | None
    reason: None = None
    patterns: tuple[re.Pattern[str], ...] = field(init=False, default=())

    def __post_init__(self) -> None:
        object.__setattr__(self, "patterns", tuple(_owned_pattern(t) for t in self.templates.values()))

    @property
    def decisions(self) -> frozenset[str]:
        return frozenset(self.templates)

    def place(self, answer: Answer, variables: Mapping[Hashable, object]) -> Placement:
        placed = []
        for row, cells in enumerate(answer.as_dicts()):
            names = {column: "" if value is None else value for column, value in cells.items()}
            names["row"] = row
            for column, template in self.templates.items():
                name = template.format_map(names)
                placed.append(Placed(variable=name, value=answer.cell(row, column), row=row, column=column))
        return checked(placed, variables, self)

    def owns(self, name: Hashable) -> bool:
        return isinstance(name, str) and any(pattern.fullmatch(name) for pattern in self.patterns)

    def missing(self, name: Hashable) -> float | None:
        return self.default


def _sortable(value: Cell) -> Cell:
    """A cell as a float when it reads as one, for the rank order ``compare_solutions`` sorts by."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


@dataclass(frozen=True, slots=True, kw_only=True)
class _ByData:
    data: tuple[tuple[Cell, ...], ...]
    names: tuple[str, ...]
    template: str
    reason: None = None
    owned: frozenset[str] = field(init=False, default=frozenset())

    def __post_init__(self) -> None:
        names = (self.template.format(d=d, i=i) for d in self.names for i in range(len(self.data)))
        object.__setattr__(self, "owned", frozenset(names))

    @property
    def decisions(self) -> frozenset[str]:
        return frozenset(self.names)

    def place(self, answer: Answer, variables: Mapping[Hashable, object]) -> Placement:
        others = [column for column in answer.columns if column not in self.decisions]
        rows = sorted(range(len(answer.rows)), key=lambda i: tuple(_sortable(answer.cell(i, c)) for c in others))
        partners = sorted(range(len(self.data)), key=lambda i: tuple(_sortable(v) for v in self.data[i]))
        findings = []
        if len(rows) != len(partners):
            findings.append(_finding("rows", f"the answer has {len(rows)} rows, and the oracle's data {len(partners)}"))
        widths = sorted(w for w in {len(self.data[i]) for i in partners} if w < len(others))
        if widths:
            text = (
                f"the answer shows {len(others)} columns beside its decisions, and the oracle's data rows {widths[0]}"
            )
            findings.append(_finding("rows", text))
        placed = []
        for row, partner in zip(rows, partners):
            if not widths:
                findings.extend(self._data_findings(answer, row, others, partner))
            for name in self.names:
                variable = self.template.format(d=name, i=partner)
                placed.append(Placed(variable=variable, value=answer.cell(row, name), row=row, column=name))
        placement = checked(placed, variables, self, extra=findings)
        return Placement(placed=placement.placed, findings=placement.findings)

    def _data_findings(self, answer: Answer, row: int, others: Sequence[str], partner: int) -> list[Finding]:
        """A field of the paired data row that the answer's row does not show (``FLOAT`` for numbers)."""
        for column, expected in zip(others, self.data[partner]):
            shown = answer.cell(row, column)
            if not _same(shown, expected):
                text = f"row {row} of the answer shows {column} = {shown}, and its partner in the data {expected}"
                return [_finding("rows", text)]
        return []

    def owns(self, name: Hashable) -> bool:
        return name in self.owned

    def missing(self, name: Hashable) -> float | None:
        return None


def _same(shown: Cell, expected: Cell) -> bool:
    """Two cells agree: numbers within ``FLOAT`` of each other's scale, anything else equal."""
    a, b = _sortable(shown), _sortable(expected)
    if isinstance(a, float) and isinstance(b, float):
        return a == b or abs(a - b) <= FLOAT * max(1.0, abs(b)) or (math.isnan(a) and math.isnan(b))
    return shown == expected


@dataclass(frozen=True, slots=True, kw_only=True)
class _Unaligned:
    reason: str
    decisions_printed: bool
    decisions: frozenset[str] = frozenset()

    def place(self, answer: Answer, variables: Mapping[Hashable, object]) -> Placement:
        return Placement(placed=())

    def owns(self, name: Hashable) -> bool:
        return False

    def missing(self, name: Hashable) -> float | None:
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Combined:
    parts: tuple[Alignment, ...]
    reason: None = None

    @property
    def decisions(self) -> frozenset[str]:
        return frozenset().union(*(part.decisions for part in self.parts))

    def place(self, answer: Answer, variables: Mapping[Hashable, object]) -> Placement:
        placements = [part.place(answer, variables) for part in self.parts]
        return Placement(
            placed=tuple(cell for placement in placements for cell in placement.placed),
            findings=tuple(finding for placement in placements for finding in placement.findings),
        )

    def owns(self, name: Hashable) -> bool:
        return any(part.owns(name) for part in self.parts)

    def missing(self, name: Hashable) -> float | None:
        return next((part.missing(name) for part in self.parts if part.owns(name)), None)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Mapped:
    placer: Callable[[Answer], Iterable[Placed]]
    owner: Callable[[Hashable], bool]
    decisions: frozenset[str]
    default: float | None
    reason: None = None

    def place(self, answer: Answer, variables: Mapping[Hashable, object]) -> Placement:
        return checked(list(self.placer(answer)), variables, self)

    def owns(self, name: Hashable) -> bool:
        return bool(self.owner(name))

    def missing(self, name: Hashable) -> float | None:
        return self.default
