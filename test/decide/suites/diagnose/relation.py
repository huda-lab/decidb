"""Shared driver for the `DIAGNOSE <query>` relation.

`DIAGNOSE` is the only thing that starts the diagnostics engine, and it returns its
findings directly as a flat relation:

    outcome | clause | repair | kind | applies_to | objective

`run` drives it through the CLI and `rows` hands back the parsed rows. An edit's number
lives in its repair text: `amounts` reads it back against the clause as written, the
way a user reads `x <= 5` -> `x <= 12` as a loosening by 7.
"""

import csv
import io
import re

#: A literal bound, as a repair spells a moved constant.
_LITERAL = re.compile(r"-?\d+(\.\d+)?(e[+-]?\d+)?")
#: The comparison a clause is read at: the last spaced operator, after any `when`/`per` in front.
_OPERATOR = re.compile(r" (<=|>=|<>|<|>|=) ")


def run(cli, decide_sql, *, setup="", pragmas="", scope=None, timeout=120, expect_number_range=False):
    """Run `DIAGNOSE <decide_sql>` and return the CompletedProcess.

    A single statement: the prefix runs the query and returns the diagnosis, so there is
    no failing statement to recover from and no second read-back. `scope` sets the
    infeasible slack-scope tuning pragma (query | expanded) when given. `expect_number_range`
    declares the number-range warning, as `DeciDBCli.execute` takes it.
    """
    scope_pragma = f"PRAGMA diagnose_decide_infeasible_slack_scope='{scope}';\n" if scope else ""
    script = ".mode csv\n" f"{setup}" f"{scope_pragma}" f"{pragmas}" f"DIAGNOSE {decide_sql};\n"
    return cli.execute_script(script, timeout=timeout, expect_number_range=expect_number_range)


def rows(result):
    """The findings, as one dict per row of the flat relation. `.mode csv` renders a SQL NULL
    as the literal `NULL`."""
    return list(csv.DictReader(io.StringIO(result.stdout)))


def edits(flat_rows):
    """The rows that name a clause or a decision: every row but an infeasible diagnosis's final one."""
    return [r for r in flat_rows if r["clause"] != "NULL"]


def final(flat_rows):
    """The final row of an infeasible diagnosis, which holds only the objective once every edit applies; None when
    there is none."""
    finals = [r for r in flat_rows if r["clause"] == "NULL" and r["objective"] != "NULL"]
    assert len(finals) <= 1, flat_rows
    return finals[0] if finals else None


def _delta(written, moved):
    """How far a bound moved: a literal to its new value, any other bound by the offset written after it."""
    if moved == written:
        return 0.0
    if _LITERAL.fullmatch(written) and _LITERAL.fullmatch(moved):
        return float(moved) - float(written)
    for sign, op in ((1.0, " + "), (-1.0, " - ")):
        if moved.startswith(written + op) and _LITERAL.fullmatch(moved[len(written) + len(op) :]):
            return sign * float(moved[len(written) + len(op) :])
    raise AssertionError(f"{moved!r} is not {written!r} moved by a number")


def amounts(clause, repair):
    """How far `repair` loosens `clause`, one signed amount per end it reads: outward is positive (`x <= 5` ->
    `x <= 12` is 7, `x >= 5` -> `x >= 3` is 2), an `=` signed by the way it moves. A range (`BETWEEN`, or an `=`
    spelled back as a `BETWEEN`) reads its lower end, then its upper. None for a repair that leaves its number to the
    user (`<bound>`)."""
    if repair in (None, "", "NULL") or "<bound>" in repair:
        return None
    if " BETWEEN " in repair:
        lhs, ends = repair.rsplit(" BETWEEN ", 1)
        low, high = ends.split(" AND ", 1)
        if " BETWEEN " in clause:
            written_lhs, written_ends = clause.rsplit(" BETWEEN ", 1)
            written_low, written_high = written_ends.split(" AND ", 1)
        else:
            written_lhs, operator, written_low = _split(clause)
            assert operator == "=", (clause, repair)
            written_high = written_low
        assert lhs == written_lhs, (clause, repair)
        return [-_delta(written_low, low), _delta(written_high, high)]
    prefix, operator, bound = _split(clause)
    head = f"{prefix} {operator} "
    assert repair.startswith(head), f"{repair!r} is not {clause!r} with its bound moved"
    delta = _delta(bound, repair[len(head) :])
    return [-delta if operator in (">=", ">") else delta]


def amount(row):
    """The total loosening a finding's repair makes (`amounts` summed), None when it states no number."""
    moved = amounts(row["clause"], row["repair"])
    return None if moved is None else sum(moved)


def _split(text):
    matches = list(_OPERATOR.finditer(text))
    assert matches, f"no comparison in {text!r}"
    last = matches[-1]
    return text[: last.start()], last.group(1), text[last.end() :]
