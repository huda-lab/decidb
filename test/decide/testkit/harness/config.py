"""The run's switches: the names of the variables the kit reads, the one lookup of a mode variable at the call, the one
strict parse of the switches at configure time, and the mode a test names for its own queries.

A wrapper reads a mode variable where it uses it, at the call (``mode_value``): its overlay when the overlay names the
variable, else the environment. So a test that unsets a switch for itself (``monkeypatch.delenv``) runs the way it
asks. ``RunConfig`` reads the run's switches once, when pytest configures (``testkit/plugins/run_config.py``): a
misspelled switch stops the run there with one line. A test that runs some queries under a mode of its own names it
with ``Mode``, whose overlay ``DeciDBCli.under`` lays on a wrapper.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Self, TypeVar

#: Environment variable that sets ``decide_solver`` for every query this wrapper runs (``gurobi`` or ``highs``), so
#: ``DECIDB_TEST_SOLVER=highs`` runs the whole suite on one backend. Unset, DeciDB picks its own, Gurobi when it is
#: available.
SOLVER_ENV: Final = "DECIDB_TEST_SOLVER"

#: Environment variable that turns DuckDB's plan round-trip self-check on for every
#: query this wrapper runs. See ``_VERIFY_SERIALIZER_ARGS`` in ``cli.py``.
VERIFY_SERIALIZER_ENV: Final = "DECIDB_VERIFY_SERIALIZER"

#: Environment variable that sets ``decide_direct_solve`` for every query this wrapper runs
#: (``off``, ``auto`` or ``require``). Direct solve is on by default, so
#: ``DECIDB_TEST_DIRECT_SOLVE=off`` is how the whole suite is run against the solver alone,
#: as ``DECIDB_TEST_SOLVER`` runs it against one backend. A test that sets the mode itself wins.
DIRECT_SOLVE_ENV: Final = "DECIDB_TEST_DIRECT_SOLVE"

#: Environment variable that sets ``decide_debug`` for every query this wrapper runs, its value the setting (a comma
#: list, ``decide_debug.cpp``): ``DECIDB_TEST_DECIDE_DEBUG=chunk=1`` runs the whole suite with the descent reading
#: one row at a time. A test that sets ``decide_debug`` itself wins.
DECIDE_DEBUG_ENV: Final = "DECIDB_TEST_DECIDE_DEBUG"

#: Environment variable that sets ``decide_time_limit``, in seconds, for every query this wrapper runs.
TIME_LIMIT_ENV: Final = "DECIDB_TEST_TIME_LIMIT"

#: The variables that set a DeciDB setting for every query of a wrapper, each with its setting. The wrapper sets them in
#: SQL when the process starts (``DeciDBCli._setting_args``); DeciDB reads none of the variables.
SETTING_ENVS: Final = (
    (SOLVER_ENV, "decide_solver"),
    (DIRECT_SOLVE_ENV, "decide_direct_solve"),
    (DECIDE_DEBUG_ENV, "decide_debug"),
    (TIME_LIMIT_ENV, "decide_time_limit"),
)

#: Environment variable that says where DeciDB states a construct natively rather than lowering it (``Native``). DeciDB
#: reads it itself, once per process (``src/decidb/solver/solver_registry.cpp``); unset, it is ``on``.
NATIVE_CONSTRUCTS_ENV: Final = "DECIDB_NATIVE_CONSTRUCTS"

#: Multiplies the time budgets of the tests (``scaled``), for a binary that runs slower than a release build, such as a
#: debug one: every subprocess timeout of this wrapper, and the time limits, delays and bounds the timing tests write
#: through ``scaled``. A positive number; unset, every budget is the one written.
TIME_SCALE_ENV: Final = "DECIDB_TEST_TIME_SCALE"

#: Set to ``0`` to start a new process for every query, as the wrapper did before sessions.
REUSE_ENV: Final = "DECIDB_TEST_REUSE_PROCESS"

#: Variables pytest changes on every test, which DeciDB never reads: left out of a session's key.
PER_TEST_ENV: Final = ("PYTEST_CURRENT_TEST",)


class Solver(StrEnum):
    """A backend ``DECIDB_TEST_SOLVER`` may name."""

    GUROBI = "gurobi"
    HIGHS = "highs"


class DirectSolve(StrEnum):
    """A mode ``DECIDB_TEST_DIRECT_SOLVE`` may set."""

    OFF = "off"
    AUTO = "auto"
    REQUIRE = "require"


class Native(StrEnum):
    """A value of ``DECIDB_NATIVE_CONSTRUCTS``: every construct lowered (``off``), every construct the backend declares
    stated natively (``force``), or the shipping policy, native only where the lowering has no Big-M (``on``)."""

    OFF = "off"
    FORCE = "force"
    ON = "on"


@dataclass(frozen=True, slots=True, kw_only=True)
class Mode:
    """The mode a test names for some of its queries: a forced backend, a direct-solve mode, a native-constructs
    value, the serializer round trip. A field left ``None`` names nothing, so the wrapper keeps that setting as it has
    it."""

    solver: Solver | None = None
    direct: DirectSolve | None = None
    native: Native | None = None
    #: Round-trip every bound plan through serialization (``PRAGMA verify_serializer``) whatever the run's switch says:
    #: ``True`` for a test that a plan field survives the round trip, ``False`` for a script the round trip cannot
    #: replay, such as a ``CREATE TEMP MACRO``, which it re-runs against the read-only database. The wrapper reads it,
    #: not DeciDB, so ``to_env`` leaves it out.
    serializer: bool | None = None

    def to_env(self) -> dict[str, str]:
        """The overlay that sets the fields this mode names: each field's variable, spelled as its member's value."""
        fields = (
            (SOLVER_ENV, self.solver),
            (DIRECT_SOLVE_ENV, self.direct),
            (NATIVE_CONSTRUCTS_ENV, self.native),
        )
        return {name: member.value for name, member in fields if member is not None}


class RunConfigError(ValueError):
    """A switch of the run holds a value the kit does not accept."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunConfig:
    """The run's switches, checked once at configure time (plan §5.3).

    ``direct_solve`` is None when the variable is unset, which is not ``auto``: only a set value becomes a ``SET``.
    """

    forced_solver: Solver | None = None
    direct_solve: DirectSolve | None = None
    verify_serializer: bool = False
    time_scale: float = 1.0

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Self:
        """The one strict parse of the environment. Unset and empty mean the default."""
        return cls(
            forced_solver=_choice(environ, SOLVER_ENV, Solver),
            direct_solve=_choice(environ, DIRECT_SOLVE_ENV, DirectSolve),
            verify_serializer=_flag(environ, VERIFY_SERIALIZER_ENV),
            time_scale=_positive(environ, TIME_SCALE_ENV),
        )


def mode_value(name: str, overlay: Mapping[str, str] | None) -> str:
    """A mode variable as a wrapper sees it at the call: the overlay's value when the overlay names the variable, even
    ``""``; else the environment's; else ``""``."""
    return (overlay or {}).get(name, os.environ.get(name, ""))


def scaled(seconds: float) -> float:
    """A time budget of a test (a time limit, a delay before an interrupt, a subprocess timeout, a latency or CPU
    bound) times the suite's time scale, read at the call. Unscaled, it is returned as it was written."""
    factor = _positive(os.environ, TIME_SCALE_ENV)
    return seconds if factor == 1 else seconds * factor


_Choice = TypeVar("_Choice", bound=StrEnum)


def _choice(environ: Mapping[str, str], name: str, kind: type[_Choice]) -> _Choice | None:
    """The member of ``kind`` the variable ``name`` spells, or None when it is unset or empty."""
    raw = environ.get(name, "")
    if not raw:
        return None
    try:
        return kind(raw)
    except ValueError:
        *rest, last = [member.value for member in kind]
        raise RunConfigError(f"{name} must be {', '.join(rest)} or {last}, got {raw!r}") from None


def _flag(environ: Mapping[str, str], name: str) -> bool:
    """Whether the variable ``name`` is ``1``; unset or empty is False."""
    raw = environ.get(name, "")
    if raw not in ("", "1"):
        raise RunConfigError(f"{name} must be 1 or unset, got {raw!r}")
    return raw == "1"


def _positive(environ: Mapping[str, str], name: str) -> float:
    """The positive finite number the variable ``name`` holds, 1 when it is unset or empty."""
    raw = environ.get(name, "")
    if not raw:
        return 1.0
    try:
        factor = float(raw)
    except ValueError:
        factor = math.nan
    if not 0 < factor < math.inf:
        raise RunConfigError(f"{name} must be a positive number, got {raw!r}")
    return factor
