"""The suite's tolerances, each named by the source of error it allows for; the three forms a check applies one in;
and ``holds``, the rule that decides a row with room.

A name is a number, and its reason is one source of error: the oracle's gap, DeciDB's solver tolerances, a float sum
taken in another order. A check keeps its form (``Abs``, ``Scaled``, ``Rel``, a row's slack, a zero threshold) and
takes its number by name, so checks with one reason read one number. ``context/docs/testing/oracle.md`` §3.2 says
which name fits a check.

Beside the nine names the module holds ``L0``, a mirror of a DeciDB setting, and a register of constants measured on
one direct-solve rule's cases, kept at their measured values.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Final, TypeAlias

# The nine names, smallest first. "The oracle" is the Gurobi replay (testkit/oracle/solvers/gurobi.py), which sets no
# tolerance and so runs at Gurobi's defaults.

#: A direct-path closed form against the same formula in Python: a few units in the last place.
ULP: Final = 1e-12
#: The same numbers summed or evaluated in another order (SQL against Python, two plans). It is DeciDB's own allowance
#: for float noise, ``DECIDE_ROUNDED_BOX_RELATIVE_TOLERANCE`` (src/include/duckdb/common/decide_numeric_policy.hpp).
FLOAT: Final = 1e-9
#: DeciDB's feasibility and integrality tolerances, ``DECIDE_FEASIBILITY_TOLERANCE`` and
#: ``DECIDE_INTEGRALITY_TOLERANCE`` (decide_numeric_policy.hpp), and HiGHS's default ``mip_abs_gap``: a DeciDB solve
#: against a literal, brute force, or another of DeciDB's paths or backends.
SOLVER: Final = 1e-6
#: The oracle's integrality tolerance, Gurobi's default ``IntFeasTol``.
ORACLE_INTEGRALITY: Final = 1e-5
#: The oracle's MIP gap, Gurobi's default ``MIPGap``: relative in Gurobi, an absolute room where the suite applies it.
ORACLE_GAP: Final = 1e-4
#: Gurobi's barrier stop on a quadratic constraint, where an exact 0 comes back as 0.001.
QUADRATIC: Final = 1e-3
#: A square held at zero (``POWER(expr, 2) <= 0``): it holds to the square root of the feasibility tolerance per term,
#: which reaches the objective.
SQUARE: Final = 5e-2
#: A whole-number objective against the oracle's value, which can sit off a whole number by the oracle's integrality
#: tolerance.
WHOLE: Final = 0.5
#: The oracle's integrality tolerance times a big-M near 1e5, which TPC-H's money brings to MIN/MAX and bilinear rows.
BIG_M: Final = 1.0

#: The default of ``decide_l0_tolerance`` (``DECIDE_L0_TOLERANCE_DEFAULT``, src/decidb/diagnostics/
#: decide_diagnostic.cpp): ``norm(e, 0)`` counts a row when ``|e| >= L0`` (context/docs/language/guide.md). A mirror of
#: DeciDB's setting, which suites/tooling/test_testkit_judge.py checks against the binary.
L0: Final = 1e-4

# The register: constants measured on one rule's cases (context/docs/direct_solve/rules/), kept at their values.

#: N1's ball constraint on the solver path's answer, relative to the limit (n1_euclidean_ball/done.md).
N1_BALL: Final = 1e-7
#: N1's ball constraint on the direct path's answer, relative to the limit (n1_euclidean_ball/done.md).
N1_DIRECT_BALL: Final = 1e-14
#: N1's objective, relative (n1_euclidean_ball/done.md).
N1_OBJECTIVE: Final = 5e-6
#: R4's objective, relative; no reason is recorded for its size.
R4_OBJECTIVE: Final = 5e-6
#: A2's objective in the subnormal range, where the division holds its precision.
A2_SUBNORMAL: Final = 1e-215
#: N1 on the solver path: twice Gurobi's barrier stop on its quadratic limit.
N1_SOLVER: Final = 2 * QUADRATIC


class _Form(ABC):
    """A check of an actual value against an expected one: ``|actual - expected| <= room(expected)``. Each form says
    how its room grows with the expected value (Template Method)."""

    __slots__ = ()

    @abstractmethod
    def room(self, expected: float) -> float:
        """How far the actual value may lie from ``expected``."""

    def holds(self, actual: float, expected: float) -> bool:
        """Whether ``actual`` lies within the room of ``expected``."""
        return abs(actual - expected) <= self.room(expected)


@dataclass(frozen=True, slots=True)
class Abs(_Form):
    """A room that does not grow: ``value``."""

    value: float

    def room(self, expected: float) -> float:
        return self.value


@dataclass(frozen=True, slots=True)
class Scaled(_Form):
    """``value`` times the expected value's magnitude, at least 1: an absolute room near 0, a relative one beyond 1."""

    value: float

    def room(self, expected: float) -> float:
        return self.value * max(1.0, abs(expected))


@dataclass(frozen=True, slots=True)
class Rel(_Form):
    """``value`` times the expected value's magnitude, at least ``floor``: ``pytest.approx``'s rule, with ``value`` as
    its ``rel`` and ``floor`` as its ``abs``."""

    value: float
    floor: float = 0.0

    def room(self, expected: float) -> float:
        return max(self.value * abs(expected), self.floor)


#: A form with its number.
Tolerance: TypeAlias = Abs | Scaled | Rel

#: An objective against the oracle where DeciDB and the oracle each stop within the oracle's gap of the optimum, so
#: their incumbents differ by up to twice the gap, with ``QUADRATIC`` as the floor.
TWO_GAPS: Final = Rel(2 * ORACLE_GAP, QUADRATIC)


def holds(difference: float, sense: str, room: float) -> bool:
    """Whether ``difference sense 0`` holds with ``room`` of slack, ``difference`` being a row's left side minus its
    right side.

    ``<=``, ``>=`` and ``=`` hold within ``room``. ``<``, ``>`` and ``<>`` must clear 0 by more than ``room``: a
    whole-numbered side misses a strict bound by at least its distance to the next whole number. With ``room`` =
    ``SOLVER`` this is the language oracle's rule (``AnrModel.holds``, testkit/oracle/language.py).
    """
    match sense:
        case "<=":
            return difference <= room
        case ">=":
            return difference >= -room
        case "=":
            return abs(difference) <= room
        case "<":
            return difference < -room
        case ">":
            return difference > room
        case "<>":
            return abs(difference) > room
    raise ValueError(f"unknown sense: {sense!r}")
