"""The wrapper the suite's fixtures return: the harness's ``DeciDBCli`` and two methods that run a query and check its
error.

Running a query is the harness's job and checking an error the judge's; a method that does both composes the two, which
is this layer's job (plan §5.7).
"""

from __future__ import annotations

from testkit.harness.cli import DeciDBCli
from testkit.judge.errors import assert_error_output, assert_error_text


class CheckedCli(DeciDBCli):
    """``DeciDBCli`` with ``assert_error`` and ``assert_error_at``. Its copies (``with_env``, ``under``,
    ``with_verify_serializer``, ``without_verify_serializer``) are ``CheckedCli`` too."""

    def assert_error(
        self,
        sql: str,
        *,
        match: str | None = None,
        timeout: float = 120,
        expect_number_range: bool | dict[str, bool] = False,
    ) -> None:
        """Assert that *sql* produces an error on stderr.

        Both stdout and stderr are searched for the *match* pattern so that
        the test works regardless of where the CLI prints diagnostics. The number-range warning is not the
        error: the test declares it with ``expect_number_range`` (see ``execute``).
        """
        result = self.execute_raw(sql, timeout=timeout, expect_number_range=expect_number_range)
        assert_error_output(result, match=match)

    def assert_error_at(
        self,
        sql: str,
        *,
        kind: str,
        at: str | None = None,
        word: str | None = None,
        timeout: float = 120,
        expect_number_range: bool | dict[str, bool] = False,
    ) -> None:
        """Assert that *sql* fails with an error of class *kind* that points at *at*, and nothing else.

        The kind is the DuckDB error class that opens the message (``Parser Error``, ``Binder Error``, ...).
        The location is what the message quotes from the query (``_assert_error_location``): the caret line, or a quoted
        fragment where there is no caret. The wording of a message lives in ``language/errors.md``; a test of it
        does not repeat it here. *word* is one more word the message must contain, for two errors of one kind at
        one place. Runs the query as ``execute_raw`` does.
        """
        result = self.execute_raw(sql, timeout=timeout, expect_number_range=expect_number_range)
        assert_error_text(result.stderr, kind=kind, at=at, word=word, stdout=result.stdout)
