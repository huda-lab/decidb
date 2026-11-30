"""The direct-solve rules the binary holds are the rules the suite has fixtures for, and the classes the direct-solve
README says work are those rules.

Each rule names itself by a ``RULE_NAME`` constant of its source file (``S1_UNIFORM_MATROID``,
``src/optimizer/decide/direct/s1_uniform_matroid_rule.cpp``), and the registry (``direct_registry.cpp``) holds every
rule; the binary keeps each name as a string of its own, between two NUL bytes. So the list is read from the binary
the suite runs, and a rule added without a ``RuleFixture`` in ``suites/direct/rule_fixtures.py``, or without its row in
``context/docs/direct_solve/README.md`` § Status by class, fails a test here.

Cites: guide §10.
"""

from __future__ import annotations

import re
from pathlib import Path

from testkit.cases.doc_tables import tables
from suites.direct.rule_fixtures import RULE_FIXTURES

README = Path(__file__).resolve().parents[4] / "context" / "docs" / "direct_solve" / "README.md"

#: A rule's name as the binary keeps it: a class id (a capital and one or two digits), an underscore, a capital and at
#: least two more capitals, digits or underscores, standing whole between two NUL bytes.
_RULE_NAME = re.compile(rb"(?<=\x00)[A-Z][0-9]{1,2}_[A-Z][A-Z0-9_]{2,}(?=\x00)")

#: The class id a row of the README's status table links to: ``[S1](rules/s1_uniform_matroid/)``.
_CLASS_ID = re.compile(r"\[([A-Z][0-9]+)\]")


def rule_names(blob: bytes) -> frozenset[str]:
    """The rule names a binary holds."""
    return frozenset(match.group().decode("ascii") for match in _RULE_NAME.finditer(blob))


def works_ids(text: str) -> frozenset[str]:
    """The class ids of the README's § Status by class whose ``Direct solve`` cell starts ``**Works**``."""
    (status,) = tables(text, "## Status by class")
    return frozenset(
        _CLASS_ID.match(row.cells["Class"]).group(1)
        for row in status.rows
        if row.cells["Direct solve"].startswith("**Works**")
    )


def test_the_binary_holds_the_rules_the_fixtures_name(decidb_exe_path):
    assert rule_names(Path(decidb_exe_path).read_bytes()) == {fixture.rule for fixture in RULE_FIXTURES}


def test_the_readme_works_rows_are_the_fixtures_rules():
    # A rule's class id is its name's first part: S1 of S1_UNIFORM_MATROID.
    fixture_ids = {fixture.rule.partition("_")[0] for fixture in RULE_FIXTURES}
    assert works_ids(README.read_text(encoding="utf-8")) == fixture_ids


def test_a_rule_name_stands_whole_between_two_nuls():
    # The names are compared whole: xS2_LAMINAR has no NUL before it, R4_FAIRx none after its name, S3_X a tail of one
    # character, and the one NUL between S1 and A1 ends one name and starts the next.
    blob = b"\0S1_UNIFORM_MATROID\0A1_SEPARABLE_BOX\0xS2_LAMINAR\0S3_X\0R4_FAIRx\0"
    assert rule_names(blob) == {"S1_UNIFORM_MATROID", "A1_SEPARABLE_BOX"}


def test_a_class_works_only_when_its_cell_says_so():
    # Branch: the Direct solve cell starts **Works**, or it does not.
    text = (
        "## Status by class\n\n"
        "| Class | Name | Catalogue status | Direct solve |\n"
        "|---|---|---|---|\n"
        "| [A1](rules/a1_separable_box/) | Separable box | Exact | **Works**, on by default |\n"
        "| [A3](rules/a3_multilinear_box/) | Multilinear box | Exact | Not started |\n"
    )
    assert works_ids(text) == {"A1"}
