"""Phase 2 forwarder for the CLI wrapper's old import path: Phase 3 rewrites its importers and deletes it.

The code lives in ``testkit.harness``, ``testkit.judge.errors`` and ``testkit.cases.checked_cli``. ``DeciDBCli`` here
is ``CheckedCli``: the harness wrapper plus ``assert_error`` and ``assert_error_at``. Reads, writes and deletes of
``_SESSIONS`` reach ``testkit.harness.process``, the pool's one home, so a test that patches the pool here, with
``monkeypatch`` or ``unittest.mock``, patches the pool in use. Every other name is a re-export that no caller reads from
this module, so a patch of it here changes nothing the harness runs.
"""

from __future__ import annotations

import sys
import types

from testkit.cases.checked_cli import CheckedCli as DeciDBCli
from testkit.harness import process as _process
from testkit.harness.config import REUSE_ENV as _REUSE_ENV, scaled
from testkit.harness.output import (
    RESULT_MODE as _RESULT_MODE,
    DeciDBCliError,
    error_kind,
    last_complete_model_dump as _last_complete_model_dump,
    parse_quote_rows as _parse_quote_rows,
)
from testkit.harness.process import run as _run, run_in_session as _run_in_session
from testkit.judge.errors import _assert_error_location, assert_error_text

__all__ = [
    "DeciDBCli",
    "DeciDBCliError",
    "_RESULT_MODE",
    "_REUSE_ENV",
    "_assert_error_location",
    "_last_complete_model_dump",
    "_parse_quote_rows",
    "_run",
    "_run_in_session",
    "assert_error_text",
    "error_kind",
    "scaled",
]

_FORWARDED = frozenset({"_SESSIONS"})


class _Forwarder(types.ModuleType):
    """Passes reads, writes and deletes of the names in ``_FORWARDED`` to ``testkit.harness.process``.

    ``unittest.mock.patch`` undoes a patch of a name the module's own dict lacks by deleting the name and, when it is
    then gone, writing the original back; both steps reach ``process``.
    """

    def __getattr__(self, name: str) -> object:
        if name in _FORWARDED:
            return getattr(_process, name)
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name: str, value: object) -> None:
        if name in _FORWARDED:
            setattr(_process, name, value)
        else:
            super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name in _FORWARDED:
            delattr(_process, name)
        else:
            super().__delattr__(name)


sys.modules[__name__].__class__ = _Forwarder
