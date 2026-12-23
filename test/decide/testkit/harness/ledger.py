"""The warning rules: which DECIDE and number-range warnings a query may print, and how often.

A warning is part of the output. A test declares the warnings it expects, and a query must print each declared one once
per run of the query, and no other. The harness runs a query twice under ``DECIDB_VERIFY_SERIALIZER`` (the second run is
the plan's deserialized copy), so every rule takes the number of runs.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

#: The prefix of a line DECIDE prints on stderr about a query it still answers: a clause left with no instance, an
#: objective that is 0 whatever the decisions, constraint instances skipped for missing data (language/guide.md §7.4).
#: Only the solver path prints one, but for the last, which both paths print.
DECIDE_WARNING_PREFIX: Final = "DECIDE warning: "

#: The warning of the instances skipped for missing data (D96): how many, then each clause's own count.
_MISSING_DATA: Final = re.compile(
    r"(\d+) constraint instances? (?:is|are) skipped because data (?:it reads|they read) is"
)

#: The stderr line DeciDB prints once per query when a number may make the answer unstable (DECIDE_NUMBER_RANGE_WARNING).
NUMBER_RANGE_WARNING: Final = "DECIDE: a very large or very small number may make this answer inaccurate."


def missing_data(count: int) -> str:
    """The text that declares the warning of ``count`` constraint instances skipped for missing data."""
    if count == 1:
        return "1 constraint instance is skipped because data it reads is missing (NULL): "
    return f"{count} constraint instances are skipped because data they read is missing (NULL): "


@dataclass(frozen=True)
class CountedWarnings:
    """The warnings an oracle counts: how many lines say a clause constrains nothing or the objective is 0, and how many
    instances are skipped for missing data, which one line says when there are any."""

    lines: int = 0
    missing: int = 0


class DecideWarningMismatch(Exception):
    """A DECIDE warning the test did not declare, or a declared one not printed once per query run. Not a
    ``DeciDBCliError`` or an ``AssertionError``, for the reason ``NumberRangeWarningMismatch`` is not."""


class NumberRangeWarningMismatch(Exception):
    """The number-range warning was printed when the test did not declare it, or not printed (exactly once per query
    run) when it did. Deliberately not a ``DeciDBCliError`` or an ``AssertionError``: a test that expects a query to
    fail, or a helper that compares two queries' outcomes, catches those, and would pass over the mismatch."""


def settle_number_range_warning(stderr: str, expected: bool, runs: int) -> str:
    """``stderr`` without the number-range warning line, after checking the test declared it.

    The warning is part of the output: a test that does not declare it did not expect it, and fails here
    rather than passing over it. A declared warning must be printed exactly once per run of the query, ``runs``
    times, so a declaration cannot outlive the behavior it names and a repeated warning cannot pass.
    """
    lines = stderr.splitlines(keepends=True)
    printed = sum(1 for line in lines if line.strip() == NUMBER_RANGE_WARNING)
    if expected and printed != runs:
        raise NumberRangeWarningMismatch(
            f"expected the number-range warning {runs} time(s), printed {printed}\nstderr: {stderr[:500]}"
        )
    if not expected and printed:
        raise NumberRangeWarningMismatch(
            "undeclared number-range warning (pass expect_number_range=True if the test expects it):\n"
            f"{stderr[:500]}"
        )
    return "".join(line for line in lines if line.strip() != NUMBER_RANGE_WARNING)


def split_warnings(stderr: str, runs: int) -> tuple[list[str], str]:
    """The DECIDE warnings ``stderr`` holds, each once and without its prefix, and the rest of ``stderr``. Each of the
    ``runs`` runs of a query prints its warnings."""
    lines = stderr.splitlines(keepends=True)
    printed = [line.strip()[len(DECIDE_WARNING_PREFIX) :] for line in lines if line.startswith(DECIDE_WARNING_PREFIX)]
    once = printed[: len(printed) // runs]
    if once * runs != printed:
        raise DecideWarningMismatch(f"the {runs} runs of the query printed other warnings: {printed}")
    return once, "".join(line for line in lines if not line.startswith(DECIDE_WARNING_PREFIX))


def settle_warnings(stderr: str, expected: Sequence[str] | CountedWarnings, runs: int) -> str:
    """``stderr`` without its DECIDE warnings, after checking each is one the test declared -- a text it holds --
    and each declared one is printed once; ``expected`` may instead be what a test's oracle counts. The warning is part
    of the output, as the number-range one is."""
    warnings, rest = split_warnings(stderr, runs)
    if isinstance(expected, CountedWarnings):
        missing = [int(match.group(1)) for warning in warnings if (match := _MISSING_DATA.match(warning))]
        lines = len(warnings) - len(missing)
        if lines != expected.lines or missing != ([expected.missing] if expected.missing else []):
            raise DecideWarningMismatch(f"expected {expected}, printed {warnings}\nstderr: {stderr[:500]}")
        return rest
    undeclared = [warning for warning in warnings if not any(text in warning for text in expected)]
    missing = [text for text in expected if sum(text in warning for warning in warnings) != 1]
    if undeclared or missing:
        raise DecideWarningMismatch(
            f"undeclared DECIDE warnings {undeclared}, declared ones not printed once {missing}\n"
            f"stderr: {stderr[:500]}"
        )
    return rest
