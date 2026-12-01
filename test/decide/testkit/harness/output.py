"""Read what the DeciDB CLI printed: quote-mode rows and their header, the status marker, the error header and message,
model dumps; and the leak guard, the check every query's output passes.

The leak guard holds what DeciDB's user-facing output must never contain. A rejection, a diagnostic and an EXPLAIN are
all read by a SQL user, so none of them may expose the machinery underneath: a C++ trace, an assertion, one of the
internal tags the pipeline stamps into an expression's alias, or ``decide_variables``, the one relation name the binder
gives the decisions.

The internal-tag check is deliberately a *pattern* rather than a list of known
symbol names. A named-symbol list only pins the leaks someone already found, and
goes stale the moment the symbol is renamed or deleted — the previous version of
this check still forbade ``ToSymbolicRecursive`` long after that function was
removed with the SymbolicC++ layer, so it protected nothing. Every helper's name
opens and closes with ``__`` by construction (the name prefixes in
``duckdb/common/enums/decide.hpp``), so matching that shape catches names that do
not exist yet.
"""

from __future__ import annotations

import math
import re
import subprocess
from typing import Final

#: The shell mode ``execute`` reads results in. JSON would do, but it writes a NaN as ``null``, the same as a
#: NULL. Quote mode writes a NULL as ``NULL``, a NaN as ``nan``, a string in single quotes (``''`` for a quote
#: inside), and a number or boolean bare.
RESULT_MODE: Final = "quote"

#: One field of a quote-mode row: a quoted string, or a bare token up to the next separator.
_QUOTE_FIELD = re.compile(r"'((?:[^']|'')*)'|([^,\n']*)")

_QUOTE_BARE = {"NULL": None, "true": True, "false": False, "nan": math.nan, "-nan": math.nan}

#: Prefix of the machine-readable terminal marker DeciDB emits on stderr when
#: ``DECIDB_STATUS_MARKERS`` is set (see the SUBOPTIMAL arm of ``physical_decide.cpp``).
#: The marker exists so tests never have to match user-facing prose, which is reworded
#: freely for voice and has silently broken a suite before.
STATUS_MARKER_PREFIX: Final = "DECIDB_STATUS:"

#: The header DuckDB's shell prints in front of every error (``Parser Error:``,
#: ``Invalid Input Error:``). A query whose stderr shows one failed: the session and ``run`` both report 1 for it.
ERROR_HEADER: Final = re.compile(r"^[A-Za-z ]*Error:", re.MULTILINE)

_MODEL_DUMP_BEGIN = "=== DECIDB MODEL DUMP ==="
_MODEL_DUMP_END = "=== END MODEL DUMP ==="

#: Names the user never wrote: a tag is ``__name__`` with no internal ``__``, and a helper's name carries digits
#: (``__value_0__``), so the character class has to allow them; ``decide_variables`` is the relation a query's
#: decisions bind to (``BindContext::AddDecideBinding``).
INTERNAL_NAME_RE = re.compile(r"__[A-Za-z0-9_]+__|\bdecide_variables\b")

#: Markers that mean the user was shown an internal failure instead of an error.
INTERNAL_ERROR_MARKERS = (
    "INTERNAL Error",
    "Stack Trace",
    "assertion failure",
    # A bound column printed by its binding (`#[0.1]`) rather than by its name.
    "#[",
)


def _quote_value(token: str) -> object:
    """A bare quote-mode token as the Python value the JSON mode gave: NULL as None, NaN as ``nan``."""
    if token in _QUOTE_BARE:
        return _QUOTE_BARE[token]
    try:
        return int(token)
    except ValueError:
        return float(token)  # also reads inf and -inf


def parse_quote_rows(text: str) -> list[list[object]]:
    """Split quote-mode output into rows of values. A separator or newline inside a quoted string is data."""
    rows, row, pos = [], [], 0
    while pos < len(text):
        field = _QUOTE_FIELD.match(text, pos)
        quoted, bare = field.groups()
        row.append(quoted.replace("''", "'") if quoted is not None else _quote_value(bare))
        pos = field.end() + 1
        if text[field.end() : pos] != ",":
            rows.append(row)
            row = []
    return rows


def read_rows(stdout: str) -> tuple[list[tuple], list[str]]:
    """The rows and the column names of a quote-mode result, ``([], [])`` when stdout holds no header."""
    # The header row is the first line that starts with a quote; solver preamble comes before it.
    header = re.search(r"^'", stdout, re.MULTILINE)
    if header is None:
        return [], []
    table = parse_quote_rows(stdout[header.start() :])
    # A repeated column name keeps its last value, as the JSON reader did.
    last = {name: i for i, name in enumerate(table[0])}
    return [tuple(values[i] for i in last.values()) for values in table[1:]], list(last)


def extract_status(stderr: str) -> str | None:
    """Return the terminal named by a DECIDB_STATUS marker line, if stderr has one."""
    for line in stderr.splitlines():
        if line.startswith(STATUS_MARKER_PREFIX):
            return line[len(STATUS_MARKER_PREFIX) :].strip()
    return None


def error_kind(stderr: str) -> str | None:
    """The class of the error in ``stderr`` (``Invalid Input Error``), or None when it holds none: what two runs of one
    query are held to agree on (``errors.md`` rule 7)."""
    message = error_message(stderr)
    return message.split(":", 1)[0] if message else None


def error_message(stderr: str) -> str | None:
    """The error in ``stderr``, from its first line on, or None when stderr holds no error. Lines the CLI prints in
    front of it (a warning, a solver preamble) are not part of it."""
    found = ERROR_HEADER.search(stderr)
    return stderr[found.start() :].strip() if found else None


def last_complete_model_dump(text: str) -> str:
    """Return one model when DuckDB verification builds the query repeatedly.

    Verification paths may append complete, equivalent models to
    ``DECIDB_DUMP_MODEL``. Model-shape tests inspect one build, not the verifier's
    copies.
    """
    end = text.rfind(_MODEL_DUMP_END)
    if end == -1:
        return text
    begin = text.rfind(_MODEL_DUMP_BEGIN, 0, end)
    if begin == -1:
        return text
    end += len(_MODEL_DUMP_END)
    return text[begin:end] + ("\n" if text.endswith("\n") else "")


class DeciDBCliError(Exception):
    """Raised when the DeciDB CLI reports an error via stderr.

    ``status`` carries the machine-readable terminal from a ``DECIDB_STATUS:`` marker
    line when the CLI emitted one (currently only ``"SUBOPTIMAL"``), else ``None``.
    Tests branch on it instead of grepping the user-facing message, whose wording is
    deliberately owned by the user-facing-output principle and changes over time.

    ``rows`` and ``columns`` are what stdout held beside it, as ``read_rows`` reads them: a SUBOPTIMAL answer prints its
    rows and its caveat together.
    """

    def __init__(
        self, message: str, status: str | None = None, rows: list[tuple] = (), columns: list[str] = ()
    ) -> None:
        self.message = message
        self.status = status
        self.rows = list(rows)
        self.columns = list(columns)
        super().__init__(f"DeciDB CLI error: {message}")


def assert_no_internal_leak(result: subprocess.CompletedProcess[str], context: str, written: str = "") -> None:
    """Fail if the CLI's combined output leaks internals to the user.

    ``result`` is a completed ``DeciDBCli.execute_raw`` result; ``context``
    names the behaviour under test, so a failure says which path regressed.
    ``written`` is the SQL that was run: an internal name it contains is the
    user's own text (a value, an alias, the query echoed by an error).
    """
    combined = result.stderr + result.stdout

    for marker in INTERNAL_ERROR_MARKERS:
        assert marker not in combined, (
            f"Found {marker!r} in output — {context} regressed to the "
            f"internal-error path.\n"
            f"stdout: {result.stdout[:500]}\n"
            f"stderr: {result.stderr[:500]}"
        )

    leaked = next((m for m in INTERNAL_NAME_RE.finditer(combined) if m.group(0) not in written), None)
    assert leaked is None, (
        f"Found internal name {leaked.group(0)!r} in user-facing output — "
        f"{context} is showing pipeline metadata instead of the user's SQL.\n"
        f"stdout: {result.stdout[:500]}\n"
        f"stderr: {result.stderr[:500]}"
    )
