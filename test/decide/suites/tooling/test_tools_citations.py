"""The suite's citations: each rule of tools/citations.py on a small tree, and on this suite, every citation naming a
ref that exists and a Cites: paragraph in each test module of suites/language/.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path, PurePosixPath

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "citations.py"
SPEC = importlib.util.spec_from_file_location("citations_under_test", TOOL)
CITATIONS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CITATIONS)

GUIDE = "# Guide\n\n## 1. One\n\n### 1.1 One one\n\n## Not numbered\n\n#### 1.1.1 Too deep\n\n## 2. Two\n"
DECISIONS = "| # | Decision |\n|---|---|\n| D3 | Three |\n| S1 | One |\n\nD9 is mentioned, not a row.\n"
STAGES = ("pipeline/01_parser/README.md", "pipeline/02_binder/README.md", "pipeline/03_notes.md", "pipeline/x_y/a.md")
PAGE = "suites/test_a.py"


def write_tree(root: Path, files: dict[str, str]) -> Path:
    """Write each file, named by its path under ``root``, with its text; return ``root``."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def docs_tree(root: Path) -> Path:
    """Docs with guide sections 1, 1.1 and 2, decisions D3 and S1, and stages 01 and 02."""
    files = {"language/guide.md": GUIDE, "language/decisions.md": DECISIONS, **dict.fromkeys(STAGES, "")}
    return write_tree(root / "docs", files)


def cited(tmp_path: Path, files: dict[str, str]) -> dict[str, list[str]]:
    """Each ref the suite of ``files`` cites against the small docs, and its citers."""
    suite = write_tree(tmp_path / "suite", files)
    kinds = CITATIONS.citations(suite, docs_tree(tmp_path))
    return {ref: citers for refs in kinds.values() for ref, citers in refs.items() if citers}


def errors(tmp_path: Path, files: dict[str, str]) -> str:
    """The message citations raises on the suite of ``files``."""
    with pytest.raises(CITATIONS.CitationError) as raised:
        cited(tmp_path, files)
    return str(raised.value)


def test_the_docs_give_the_refs_in_doc_order(tmp_path):
    # Branches: a `## N.` and a `### N.M` heading are sections, others are not; a decision is a `| D<n> |` or
    # `| S<n> |` row; a stage is a folder named NN_*, a file of that name is not.
    kinds = CITATIONS.citations(write_tree(tmp_path / "suite", {}), docs_tree(tmp_path))
    assert {kind: list(refs) for kind, refs in kinds.items()} == {
        "Guide sections": ["guide §1", "guide §1.1", "guide §2"],
        "Decisions": ["D3", "S1"],
        "Stages": ["stage 01", "stage 02"],
    }


def test_a_module_a_test_class_and_a_test_function_cite_in_their_docstrings(tmp_path):
    # Branches: the module's docstring, a `Test*` class's and a `test*` function's are read; a helper function's, a
    # class not named `Test*` and a module, function or class without a docstring are not.
    source = '''"""What the file tests.

Cites: guide §1.
"""


def helper():
    """Help.

    Cites: guide §2.
    """


class Helper:
    """Help.

    Cites: guide §2.
    """

    def test_x(self):
        """X.

        Cites: guide §2.
        """


class TestA:
    """A.

    Cites: D3.
    """


class TestUndocumented:
    def test_y(self):
        pass


def test_b():
    """B.

    Cites: S1.
    """


def test_c():
    pass
'''
    assert cited(tmp_path, {PAGE: source, "suites/helper.py": "X = 1\n"}) == {
        "guide §1": [PAGE],
        "D3": [f"{PAGE}::TestA"],
        "S1": [f"{PAGE}::test_b"],
    }


def test_a_method_of_a_test_class_is_labelled_by_its_class(tmp_path):
    # Branch: definitions recurses into a `Test*` class, so its methods and the classes it holds are read.
    source = 'class TestA:\n    def test_m(self):\n        """M.\n\n        Cites: D3.\n        """\n\n'
    source += '    class TestInner:\n        """Inner.\n\n        Cites: S1.\n        """\n'
    assert cited(tmp_path, {PAGE: source}) == {"D3": [f"{PAGE}::TestA::test_m"], "S1": [f"{PAGE}::TestA::TestInner"]}


def test_a_cites_paragraph_wraps_and_its_final_period_is_dropped(tmp_path):
    # Branches: a paragraph's lines are joined before its refs are split; a final period is dropped, so `guide §2.`
    # cites guide §2. A paragraph whose first line does not start `Cites:` cites nothing.
    source = '"""What the file tests.\n\nCites: guide §1,\n    guide §1.1,\n    guide §2.\n\nSee Cites: D3.\n"""\n'
    assert cited(tmp_path, {PAGE: source}) == {"guide §1": [PAGE], "guide §1.1": [PAGE], "guide §2": [PAGE]}


def test_cites_is_a_tuple_or_a_list_of_strings(tmp_path):
    # Branch: isinstance(value, (ast.Tuple, ast.List)).
    assert cited(tmp_path, {PAGE: 'CASE = Case(name="a", cites=("D3", "S1"))\n'}) == {
        "D3": [f"{PAGE}[a]"],
        "S1": [f"{PAGE}[a]"],
    }


@pytest.mark.parametrize(
    ("source", "label"),
    [
        ('X = Case(name="by_name", id="by_id", cites=("D3",))\n', "by_name"),
        ('X = Case(name=NAME, id="by_id", cites=("D3",))\n', "by_id"),
        ('BOUND = Case(name=NAME, cites=("D3",))\n', "BOUND"),
    ],
)
def test_a_cites_call_is_labelled_by_name_then_id_then_its_assignment(tmp_path, source, label):
    # Branches: the string `name=`, else the string `id=`, else the name a simple assignment binds the call to.
    assert cited(tmp_path, {PAGE: source}) == {"D3": [f"{PAGE}[{label}]"]}


def test_a_cites_call_without_a_label_fails(tmp_path):
    # Branch: label is None.
    assert errors(tmp_path, {PAGE: 'CASES = [Case(cites=("D3",))]\n'}) == (
        f"{PAGE}:1: a cites= needs a string name= or id=, or a name the call is assigned to"
    )


@pytest.mark.parametrize("value", ["REFS", '("D3", REF)'])
def test_a_cites_value_that_is_not_literal_fails(tmp_path, value):
    # Branches: a value that is no tuple or list; an element that is no string literal.
    assert errors(tmp_path, {PAGE: f'\n\nCASE = Case(name="a", cites={value})\n'}) == (
        f"{PAGE}:3: a cites= holds a tuple or a list of string literals"
    )


def test_a_ref_that_names_nothing_fails(tmp_path):
    # Branch: a ref that is not in the docs. The line is the paragraph's first, so a wrapped paragraph is reported
    # where it starts.
    source = '"""What the file tests.\n\nCites: D3,\n    D4.\n"""\n'
    assert errors(tmp_path, {PAGE: source}) == f"{PAGE}:3: 'D4' names no guide section, decision or stage"


def test_a_cites_first_paragraph_of_a_module_fails_and_of_a_test_does_not(tmp_path):
    # Branch: `module and number == 0`, for the module; a function's first paragraph may cite.
    source = '\n"""Cites: D3.\n\nWhat the file tests.\n"""\n\n\ndef test_x():\n    """Cites: S1."""\n'
    assert errors(tmp_path, {PAGE: source}) == (
        f"{PAGE}:2: the module's first paragraph is its inventory line, and cannot be a Cites: paragraph"
    )
    assert cited(tmp_path / "other", {PAGE: source.replace("Cites: D3.", "What.\n\nCites: D3.")}) == {
        "D3": [PAGE],
        "S1": [f"{PAGE}::test_x"],
    }


@pytest.mark.parametrize(
    ("path", "refs"),
    [
        ("suites/pipeline/s01_parser/test_x.py", {"stage 01": ["suites/pipeline/s01_parser/test_x.py"]}),
        ("suites/pipeline/s01_parser/helper.py", {}),
        ("suites/language/s01_parser/test_x.py", {}),
    ],
)
def test_a_test_module_under_a_stage_folder_cites_its_stage(tmp_path, path, refs):
    # Branches of implied_stage: a test file under suites/pipeline/sNN_*/ cites its stage; a support module there and a
    # test file of another tree cite nothing.
    assert cited(tmp_path, {path: ""}) == refs


def test_the_report_lists_every_ref_with_its_citers_and_the_gaps(tmp_path):
    # Not a branch: the whole text, so the layout is pinned; refs in doc order, citers sorted, uncited refs in the gaps.
    files = {
        "suites/test_b.py": '"""B.\n\nCites: guide §1, D3.\n"""\n\n\ndef test_z():\n    """Z.\n\n    Cites: D3.\n    """\n',
        PAGE: 'X = Case(name="k", cites=("guide §1",))\n',
    }
    suite = write_tree(tmp_path / "suite", files)
    assert CITATIONS.render(suite, docs_tree(tmp_path)) == (
        "# Test citations\n"
        "\n"
        "## Guide sections\n"
        "\n"
        "| Ref | Cited by |\n"
        "|---|---|\n"
        "| guide §1 | `suites/test_a.py[k]`, `suites/test_b.py` |\n"
        "| guide §1.1 |  |\n"
        "| guide §2 |  |\n"
        "\n"
        "## Decisions\n"
        "\n"
        "| Ref | Cited by |\n"
        "|---|---|\n"
        "| D3 | `suites/test_b.py`, `suites/test_b.py::test_z` |\n"
        "| S1 |  |\n"
        "\n"
        "## Stages\n"
        "\n"
        "| Ref | Cited by |\n"
        "|---|---|\n"
        "| stage 01 |  |\n"
        "| stage 02 |  |\n"
        "\n"
        "## Gaps\n"
        "\n"
        "The refs nothing cites, in the order of the tables.\n"
        "\n"
        "- guide §1.1\n"
        "- guide §2\n"
        "- S1\n"
        "- stage 01\n"
        "- stage 02\n"
    )


def uncited_language_modules(suite: Path) -> list[str]:
    """The test modules under ``suite``/suites/language/ whose own docstring cites nothing."""
    found = []
    for path in sorted((suite / "suites" / "language").rglob("test_*.py")):
        tree = ast.parse(path.read_bytes())
        rel = PurePosixPath(path.relative_to(suite).as_posix())
        if rel.as_posix() not in {citer for citer, _, _ in CITATIONS.Module(rel, tree).cites}:
            found.append(rel.as_posix())
    return found


def test_a_language_module_that_cites_nothing_itself_is_named(tmp_path):
    # Branch: a module counts only by its own docstring, not by a test function's.
    cites = '"""A.\n\nCites: guide §1.\n"""\n'
    function_only = '"""A."""\n\n\ndef test_a():\n    """A.\n\n    Cites: guide §1.\n    """\n'
    files = {"test_cites.py": cites, "test_function_only.py": function_only}
    files |= {"test_bare.py": '"""A."""\n', "support.py": '"""A."""\n'}
    suite = write_tree(tmp_path, {f"suites/language/a/{name}": text for name, text in files.items()})
    assert uncited_language_modules(suite) == [
        "suites/language/a/test_bare.py",
        "suites/language/a/test_function_only.py",
    ]


def test_every_language_module_cites_refs_that_exist():
    CITATIONS.citations()  # raises CitationError on a ref that names nothing
    uncited = uncited_language_modules(CITATIONS.SUITE)
    assert uncited == [], f"add a Cites: paragraph to each module docstring: {uncited}"
