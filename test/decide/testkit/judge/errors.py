"""Error checks over what a query printed: that it failed, of which class, and where its message points.

They run nothing: ``testkit/cases/checked_cli.py`` runs a query and hands its output to them. ``assert_error_text``
checks an error by its kind and the place it points, not by its wording, which lives in ``language/errors.md``.
"""

from __future__ import annotations

import re
import subprocess

from testkit.harness.output import error_message


def assert_error_output(result: subprocess.CompletedProcess[str], *, match: str | None = None) -> None:
    """The check of ``CheckedCli.assert_error``: ``result``'s stderr holds something, and with ``match``, its stderr
    and stdout together match that pattern."""
    stderr = result.stderr.strip()
    assert stderr, f"Expected error but stderr was empty.\n" f"stdout: {result.stdout[:500]}"
    if match:
        combined = result.stderr + result.stdout
        assert re.search(match, combined), (
            f"Error output did not match '{match}'.\n"
            f"stdout: {result.stdout[:500]}\n"
            f"stderr: {result.stderr[:500]}"
        )


#: The whole line of the error a solve's verdict raises (``language/errors.md`` rule 7: a verdict is the query's answer,
#: so a test pins its line). Patterns, for ``assert_error(match=)``, ``pytest.raises(match=)`` and ``re.search``; each
#: ends at the line's end, so ``the DECIDE query is infeasible or unbounded`` matches neither.
INFEASIBLE = r"(?m)Invalid Input Error: the DECIDE query is infeasible$"
UNBOUNDED = r"(?m)Invalid Input Error: the DECIDE query is unbounded$"


#: The end of every refusal of a model class the installation cannot solve (``language/errors.md``).
INSTALLATION_GAP = r"is not supported on this installation"


def assert_installation_gap(backend: str, message: str, *, pattern: str = INSTALLATION_GAP) -> None:
    """``message`` refuses a model class this installation cannot solve, and the query ran on HiGHS. On Gurobi such a
    query gets an answer (``language/errors.md`` § The causes of a solver gap), so a refusal there fails."""
    assert re.search(pattern, message, re.IGNORECASE), f"Unexpected error: {message}"
    assert backend == "highs", f"{backend} refused a model class it solves: {message}"


def assert_error_text(
    stderr: str, *, kind: str, at: str | None = None, word: str | None = None, stdout: str = ""
) -> None:
    """The check of `CheckedCli.assert_error_at` on the stderr of a statement some other process ran (a CLI built to
    run without a solver, for one)."""
    message = error_message(stderr)
    assert (
        message is not None
    ), f"Expected an error but stderr had none.\nstdout: {stdout[:500]}\nstderr: {stderr[:500]}"
    header = message.splitlines()[0]
    assert header.startswith(f"{kind}:"), f"Expected a {kind}, the error is:\n{message[:500]}"
    if word is not None:
        assert word in message, f"The error does not contain {word!r}:\n{message[:500]}"
    _assert_error_location(message, at)


#: The line of a caret block that quotes the query, and the caret line under it.
_CARET_SOURCE_LINE = re.compile(r"^LINE \d+: ")
_CARET_LINE = re.compile(r"^ *\^$")

#: A quoted fragment of a message: single or double quotes, not an apostrophe inside a word.
_QUOTED_FRAGMENT = re.compile(r"""(?<!\w)'([^'\n]*)'(?!\w)|(?<!\w)"([^"\n]*)"(?!\w)""")


def _caret_location(message: str) -> tuple[str, int] | None:
    """The query line a message quotes under ``LINE n:`` as the CLI prints it, and the column of the caret in it, or
    None when the message has no caret. The line may be clipped, with ``...`` at the clip, when the query line is long.
    """
    lines = message.splitlines()
    for source, caret in zip(lines, lines[1:]):
        prefix = _CARET_SOURCE_LINE.match(source)
        if prefix and _CARET_LINE.match(caret):
            return source[prefix.end() :], caret.index("^") - prefix.end()
    return None


def _assert_error_location(message: str, at: str | None) -> None:
    """Check ``at`` against where ``message`` points into the query: the caret's column falls inside an occurrence of
    ``at`` on the quoted query line; with no caret, ``at`` lies inside a quoted fragment of the message. A message
    that points somewhere needs ``at``, so a test cannot drop the location; ``at`` needs a message that points."""
    caret = _caret_location(message)
    if caret is not None:
        line, column = caret
        if at is None:
            raise AssertionError(f"The error points into the query; say where with at=.\n{message[:500]}")
        starts = [i for i in range(len(line)) if line.startswith(at, i)]
        assert any(
            start <= column < start + len(at) for start in starts
        ), f"The error points at column {column} of\n{line}\nwhich is not inside {at!r}.\n{message[:500]}"
        return
    fragments = [quoted for pair in _QUOTED_FRAGMENT.findall(message) for quoted in pair if quoted]
    if at is None:
        assert not fragments, f"The error quotes {fragments}; say where with at=.\n{message[:500]}"
        return
    assert any(
        at in fragment for fragment in fragments
    ), f"The error neither points into the query nor quotes {at!r}.\n{message[:500]}"
