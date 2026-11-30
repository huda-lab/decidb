"""Write the suite's citations, context/docs/testing/citations.md: for each guide section, decision and stage, the
tests that cite it, and the ones nothing cites.

Usage, from the repository root:

  test/decide/.venv/bin/python test/decide/tools/citations.py           write the page
  test/decide/.venv/bin/python test/decide/tools/citations.py --check   exit 1, naming this command, when it is stale

Everything comes from the tree, read with ``ast`` and importing nothing, by these rules:

- A ref is ``guide §N`` or ``guide §N.M``, a numbered heading of ``context/docs/language/guide.md`` (``## N.`` or
  ``### N.M``); ``D<n>`` or ``S<n>``, a row ``| D<n> |`` of ``context/docs/language/decisions.md``; or ``stage NN``,
  a folder ``context/docs/pipeline/NN_*/``.
- A docstring cites in a paragraph whose first line starts ``Cites:``: refs separated by commas, wrapped at will, with
  an optional final period. The docstrings read are a module's, a class's named ``Test*`` and a function's named
  ``test*`` (a method of such a class too); a module's first paragraph is its inventory line and cannot cite.
- A call cites with a keyword ``cites=`` holding a tuple or a list of string literals. It is labelled by its string
  ``name=`` keyword, else its string ``id=``, else the name a simple assignment binds the call to.
- A test module under ``suites/pipeline/sNN_*/`` cites ``stage NN`` without writing it.
- A citer is written ``path``, ``path::Class``, ``path::test_fn``, ``path::Class::test_fn`` or ``path[label]``, with
  ``path`` relative to ``test/decide``.
- The page has a table per kind of ref, every ref in doc order with its citers sorted, then the gaps: the refs nothing
  cites, in the same order. Nothing but this tool reads a citation, so none changes what a test checks.

A ref that names nothing, a ``Cites:`` first paragraph, and a ``cites=`` without a label or with a value that is not
literal each print ``path:line: ...``, and the tool exits 2 with or without ``--check``.
``suites/tooling/test_tools_citations.py`` fails when the committed page is not what ``render`` gives; ``--check``
fails the same way, and when the page is missing.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[3]
SUITE = REPO / "test" / "decide"
DOCS = REPO / "context" / "docs"
OUT = DOCS / "testing" / "citations.md"
COMMAND = "test/decide/.venv/bin/python test/decide/tools/citations.py"
PREFIX = "Cites:"
GUIDE_HEADING = re.compile(r"^(?:## (\d+)\.|### (\d+\.\d+)) ", re.MULTILINE)
DECISION_ROW = re.compile(r"^\| ([DS]\d+) \|", re.MULTILINE)
STAGE_FOLDER = re.compile(r"s(\d\d)_")


class CitationError(ValueError):
    """The tree holds citations the tool cannot read: one ``path:line: ...`` line per citation."""


def guide_sections(docs: Path) -> list[str]:
    """The guide's numbered headings, as refs, in doc order."""
    text = (docs / "language" / "guide.md").read_text(encoding="utf-8")
    return [f"guide §{match.group(1) or match.group(2)}" for match in GUIDE_HEADING.finditer(text)]


def decisions(docs: Path) -> list[str]:
    """The decisions' row names, ``D<n>`` and ``S<n>``, in doc order."""
    text = (docs / "language" / "decisions.md").read_text(encoding="utf-8")
    return DECISION_ROW.findall(text)


def stages(docs: Path) -> list[str]:
    """The pipeline's stage folders, as refs, in number order."""
    folders = (path for path in (docs / "pipeline").glob("[0-9][0-9]_*") if path.is_dir())
    return sorted(f"stage {folder.name[:2]}" for folder in folders)


def paragraphs(text: str) -> list[tuple[int, str]]:
    """Each paragraph of ``text``: the index of its first line, and its lines stripped and joined by one space."""
    found: list[tuple[int, str]] = []
    lines: list[str] = []
    for index, line in enumerate([*text.splitlines(), ""]):
        if line.strip():
            lines.append(line.strip())
        elif lines:
            found.append((index - len(lines), " ".join(lines)))
            lines = []
    return found


def implied_stage(rel: PurePosixPath) -> str | None:
    """The stage a test module under ``suites/pipeline/sNN_*/`` cites without writing it."""
    is_test = rel.match("test_*.py") or rel.match("*_test.py")
    match = STAGE_FOLDER.match(rel.parts[2]) if rel.parts[:2] == ("suites", "pipeline") and len(rel.parts) > 3 else None
    return f"stage {match.group(1)}" if is_test and match else None


def _literal(node: ast.expr | None) -> str | None:
    """The string a node holds when it is a string literal, else None."""
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


class Module:
    """The citations of one module: ``cites`` holds (citer, line, ref) triples, ``errors`` the lines it cannot read."""

    def __init__(self, rel: PurePosixPath, tree: ast.Module):
        self.rel = rel.as_posix()
        self.cites: list[tuple[str, int, str]] = []
        self.errors: list[str] = []
        stage = implied_stage(rel)
        if stage:
            self.cites.append((self.rel, 1, stage))
        self.docstring(tree, self.rel, module=True)
        self.definitions(tree.body, self.rel)
        self.calls(tree)

    def error(self, line: int, message: str) -> None:
        self.errors.append(f"{self.rel}:{line}: {message}")

    def add(self, citer: str, line: int, refs: list[str]) -> None:
        self.cites += [(citer, line, ref.strip()) for ref in refs]

    def docstring(self, node: ast.Module | ast.ClassDef | ast.FunctionDef, citer: str, module: bool = False) -> None:
        """The ``Cites:`` paragraphs of the node's docstring."""
        text = ast.get_docstring(node, clean=False)
        if text is None:
            return
        for number, (index, paragraph) in enumerate(paragraphs(text)):
            if not paragraph.startswith(PREFIX):
                continue
            line = node.body[0].lineno + index
            if module and number == 0:
                self.error(line, "the module's first paragraph is its inventory line, and cannot be a Cites: paragraph")
                continue
            self.add(citer, line, paragraph[len(PREFIX) :].strip().removesuffix(".").split(","))

    def definitions(self, body: list[ast.stmt], prefix: str) -> None:
        """The docstrings of the ``test*`` functions and ``Test*`` classes of ``body``, and of what those classes hold."""
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                self.docstring(node, f"{prefix}::{node.name}")
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                self.docstring(node, f"{prefix}::{node.name}")
                self.definitions(node.body, f"{prefix}::{node.name}")

    def calls(self, tree: ast.Module) -> None:
        """The ``cites=`` keywords of the module's calls."""
        nodes = list(ast.walk(tree))
        bound = {
            id(node.value): node.targets[0].id
            for node in nodes
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
        }
        for node in filter(lambda node: isinstance(node, ast.Call), nodes):
            keywords = {keyword.arg: keyword.value for keyword in node.keywords}
            if "cites" in keywords:
                self.call(node, keywords, bound.get(id(node)))

    def call(self, node: ast.Call, keywords: dict[str | None, ast.expr], bound: str | None) -> None:
        label = _literal(keywords.get("name")) or _literal(keywords.get("id")) or bound
        value = keywords["cites"]
        refs = [_literal(item) for item in value.elts] if isinstance(value, (ast.Tuple, ast.List)) else [None]
        if label is None:
            self.error(node.lineno, "a cites= needs a string name= or id=, or a name the call is assigned to")
        elif None in refs:
            self.error(node.lineno, "a cites= holds a tuple or a list of string literals")
        else:
            self.add(f"{self.rel}[{label}]", node.lineno, refs)


def citations(suite: Path = SUITE, docs: Path = DOCS) -> dict[str, dict[str, list[str]]]:
    """For each kind of ref, each ref in doc order and the sorted citers of it; raises CitationError on a bad one."""
    kinds = {"Guide sections": guide_sections(docs), "Decisions": decisions(docs), "Stages": stages(docs)}
    citers: dict[str, set[str]] = {ref: set() for refs in kinds.values() for ref in refs}
    errors: list[str] = []
    for path in sorted((suite / "suites").rglob("*.py")):
        module = Module(PurePosixPath(path.relative_to(suite).as_posix()), ast.parse(path.read_bytes()))
        errors += module.errors
        for citer, line, ref in module.cites:
            if ref in citers:
                citers[ref].add(citer)
            else:
                errors.append(f"{module.rel}:{line}: {ref!r} names no guide section, decision or stage")
    if errors:
        raise CitationError("\n".join(errors))
    return {kind: {ref: sorted(citers[ref]) for ref in refs} for kind, refs in kinds.items()}


def render(suite: Path = SUITE, docs: Path = DOCS) -> str:
    """The citations page of the suite under ``suite`` against the docs under ``docs``, as ``main`` writes it."""
    kinds = citations(suite, docs)
    head = [
        "# Test citations",
        "",
        f"Generated by `{COMMAND}` from the `Cites:` paragraphs and the `cites=` arguments of `test/decide/suites/`;"
        " do not edit it by hand.",
        "`suites/tooling/test_tools_citations.py` fails when this file is stale. How a test cites is in the docstring of"
        " `test/decide/tools/citations.py`.",
    ]
    sections = ["\n".join(head)]
    for kind, refs in kinds.items():
        rows = [f"| {ref} | {', '.join(f'`{citer}`' for citer in citers)} |" for ref, citers in refs.items()]
        sections.append("\n".join([f"## {kind}", "", "| Ref | Cited by |", "|---|---|", *rows]))
    gaps = [f"- {ref}" for refs in kinds.values() for ref, citers in refs.items() if not citers]
    sections.append("\n".join(["## Gaps", "", "The refs nothing cites, in the order of the tables.", "", *gaps]))
    return "\n\n".join(sections) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Write the page; with ``--check``, write nothing and return 1, naming the command, when it is stale; return 2,
    printing each, when a citation cannot be read."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="exit 1, naming this command, when the file is stale")
    parser.add_argument("--suite", type=Path, default=SUITE, help=argparse.SUPPRESS)
    parser.add_argument("--docs", type=Path, default=DOCS, help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path, default=OUT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        text = render(args.suite, args.docs)
    except CitationError as error:
        print(error, file=sys.stderr)
        return 2
    if not args.check:
        args.out.write_text(text, encoding="utf-8")
        return 0
    if args.out.exists() and args.out.read_text(encoding="utf-8") == text:
        return 0
    print(f"{args.out} is stale: run {COMMAND}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
