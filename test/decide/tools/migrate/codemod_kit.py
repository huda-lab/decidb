"""What the Phase 4 codemods (``p4_*.py`` beside this file) share: the run over ROOT/suites, the self-check of every
edited file, the clean-tree check of ``--write``, the command line and the self-test on probes.

A codemod is a rule over one file's bytes, ``plan(data)``, which returns a ``Plan``: the byte edits that apply the rule,
the tree the edited file must parse to (the rule applied to the old tree node by node, a second statement of it), one
line per change, and the shapes the rule cannot prove safe, each with its line. ``main`` runs a ``Codemod`` as
tools/migrate/README.md describes: a dry run prints the diffs and a summary, ``--write`` writes them, and a shape left
for a person stops the run with exit 2 and nothing written.

Every changed file is checked before anything is written: the edited bytes parse to the planned tree, and a second plan
of them changes nothing and stops at nothing. A file that was Black-clean before is then formatted with Black, with the
repository's options; Black may change only blank lines and the logical lines the edits touched, and the formatted file
passes the same checks. A file that was not Black-clean is left as edited and listed. An edit replaces the bytes of the
nodes it changes, so a line the plan does not touch stays byte for byte.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import difflib
import functools
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tokenize
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest import mock

import black

OWN_FOLDER = Path(__file__).resolve().parent
BLACK_MODE = black.Mode(line_length=120, string_normalization=False)
SKIPPED_TOKENS = frozenset({tokenize.COMMENT, tokenize.DEDENT, tokenize.ENDMARKER, tokenize.INDENT, tokenize.NL})

#: The folder under ROOT whose Python files a codemod reads: the tests, not the kit that defines what they use.
SCANNED = "suites"

Edit = tuple[int, int, bytes]
"""The bytes that replace a half-open byte range [start, end) of a file: empty for a deletion, an empty range for an
insertion."""

Check = tuple[str, Callable[[], "str | None"]]
"""A named check of a self-test, which returns what went wrong, or None."""


class CodemodError(Exception):
    """A file the codemod cannot edit safely; the run fails and writes nothing."""


class Source:
    """A file's bytes, addressed as the AST addresses them: 1-based lines and UTF-8 byte columns."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.starts = [0]
        for line in data.splitlines(keepends=True):
            self.starts.append(self.starts[-1] + len(line))

    def start(self, node: Any) -> int:
        """The offset of the node's first byte."""
        return self.starts[node.lineno - 1] + node.col_offset

    def end(self, node: Any) -> int:
        """The offset just past the node's last byte."""
        return self.starts[node.end_lineno - 1] + node.end_col_offset

    def text(self, node: Any) -> str:
        """The node's source text."""
        return self.data[self.start(node) : self.end(node)].decode()


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    """What a codemod does to one file: the ``edits``, the tree the edited file must parse to (``expected``), one line
    per change (``changes``) and the shapes it leaves for a person (``problems``), each as (line, text)."""

    edits: tuple[Edit, ...] = ()
    expected: ast.Module | None = None
    changes: tuple[tuple[int, str], ...] = ()
    problems: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Codemod:
    """A codemod: its ``name`` (its file's stem), its rule (``plan``), its own file (``script``) and docstring (``doc``,
    the command line's help), a test file the rule changes and that file changed (``sample``, the input of the git
    checks), and the checks of its own that its self-test runs after the probes."""

    name: str
    plan: Callable[[bytes], Plan]
    script: Path
    doc: str
    sample: tuple[str, str]
    checks: tuple[Check, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Change:
    """A changed file: its path under ROOT, its plan, its old and new bytes, and whether Black formatted it."""

    name: str
    plan: Plan
    old: bytes
    new: bytes
    formatted: bool


# ---------------------------------------------------------------------------------------------------------------
# Applying a plan, and its self-check
# ---------------------------------------------------------------------------------------------------------------


def applied(data: bytes, edits: Sequence[Edit]) -> bytes:
    """``data`` with the ``edits`` applied, which must not overlap."""
    pieces = []
    cursor = 0
    for start, end, replacement in sorted(edits, key=lambda edit: (edit[0], edit[1])):
        if start < cursor or end < start:
            raise CodemodError(f"two planned edits overlap at byte {start}")
        pieces += [data[cursor:start], replacement]
        cursor = end
    pieces.append(data[cursor:])
    return b"".join(pieces)


def first_difference(expected: Any, actual: Any, line: int) -> int | None:
    """The line, in the old file, of the first node where two trees differ, or None when they are equal."""
    if not isinstance(expected, ast.AST) or not isinstance(actual, ast.AST):
        return None if expected == actual else line
    line = getattr(expected, "lineno", line)
    if type(expected) is not type(actual):
        return line
    differences = (
        field_difference(value, getattr(actual, name, None), line) for name, value in ast.iter_fields(expected)
    )
    return next((hit for hit in differences if hit is not None), None)


def field_difference(value: Any, other: Any, line: int) -> int | None:
    """The line of the first difference between two values of one field: two lists item by item, anything else as
    ``first_difference`` compares it."""
    if not isinstance(value, list) or not isinstance(other, list):
        return first_difference(value, other, line)
    pairs = itertools.zip_longest(value, other)
    return next((hit for a, b in pairs if (hit := first_difference(a, b, line)) is not None), None)


def checked(codemod: Codemod, data: bytes, plan: Plan) -> None:
    """The self-check of one candidate text: it parses to the planned tree, and a second plan of it changes nothing and
    stops at nothing."""
    try:
        actual = ast.parse(data)
    except SyntaxError as error:
        raise CodemodError(f"self-check: the edited file does not parse (line {error.lineno}: {error.msg})") from None
    if ast.dump(actual) != ast.dump(plan.expected):
        line = first_difference(plan.expected, actual, 1)
        raise CodemodError(f"self-check: line {line}: the edited file's tree is not the planned tree")
    again = codemod.plan(data)
    if again.edits or again.problems:
        raise CodemodError("self-check: planning the edited file again still finds something to change")


def finished(codemod: Codemod, name: str, data: bytes, plan: Plan) -> Change:
    """The file with the plan applied and, when it was Black-clean before, formatted; checked before and after
    Black."""
    if b"\r" in data:
        raise CodemodError("has carriage returns, which this codemod does not keep byte for byte through Black")
    edited = applied(data, plan.edits)
    checked(codemod, edited, plan)
    old_text, edited_text = data.decode(), edited.decode()
    if not is_black_clean(old_text):
        return Change(name=name, plan=plan, old=data, new=edited, formatted=False)
    formatted = black.format_str(edited_text, mode=BLACK_MODE)
    check_black_confined(old_text, edited_text, formatted)
    checked(codemod, formatted.encode(), plan)
    return Change(name=name, plan=plan, old=data, new=formatted.encode(), formatted=True)


def is_black_clean(text: str) -> bool:
    """Whether Black, with the repository's options, leaves ``text`` as it is; fail when Black cannot parse it."""
    try:
        return black.format_str(text, mode=BLACK_MODE) == text
    except black.InvalidInput as error:
        raise CodemodError(f"Black cannot parse this file: {error}") from None


def split_lines(text: str) -> list[str]:
    """Split ``text`` at '\\n' only, as the tokenizer counts lines, keeping the line ends."""
    return io.StringIO(text, newline="\n").readlines()


def logical_lines(text: str) -> list[range]:
    """The 0-based line ranges of the logical lines of ``text`` (a bracketed statement head counts as one)."""
    spans: list[range] = []
    first = None
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in SKIPPED_TOKENS:
            continue
        first = token.start[0] if first is None else first
        if token.type == tokenize.NEWLINE:
            spans.append(range(first - 1, token.start[0]))
            first = None
    return spans


def edited_lines(original: str, edited: str) -> set[int]:
    """The 0-based lines of ``edited`` inside the logical lines that the edits touched (an edit that removed lines
    touches the lines on both sides of the gap)."""
    touched: set[int] = set()
    matcher = difflib.SequenceMatcher(None, split_lines(original), split_lines(edited), autojunk=False)
    for tag, _, _, first, last in matcher.get_opcodes():
        if tag != "equal":
            touched.update(range(first, last) if last > first else (first - 1, first))
    return {line for span in logical_lines(edited) if touched.intersection(span) for line in span}


def check_black_confined(original: str, edited: str, formatted: str) -> None:
    """Fail unless Black changed only blank lines and the logical lines the edits touched."""
    middle, after = split_lines(edited), split_lines(formatted)
    allowed = edited_lines(original, edited)
    matcher = difflib.SequenceMatcher(None, middle, after, autojunk=False)
    for tag, first, last, new_first, new_last in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            stray = any(line.strip() for line in after[new_first:new_last]) and not {first - 1, first} & allowed
        else:
            stray = any(middle[line].strip() and line not in allowed for line in range(first, last))
        if stray:
            raise CodemodError(f"self-check: line {first + 1}: Black reformatted code the edits did not touch")


# ---------------------------------------------------------------------------------------------------------------
# A run over ROOT
# ---------------------------------------------------------------------------------------------------------------


def python_files(folder: Path) -> list[Path]:
    """The Python files under ``folder`` in sorted order, hidden folders skipped."""
    found: list[Path] = []
    for parent, subfolders, files in os.walk(folder):
        subfolders[:] = [name for name in subfolders if not name.startswith(".")]
        found.extend(Path(parent, name) for name in files if name.endswith(".py"))
    return sorted(found)


def diff(change: Change) -> Iterator[str]:
    """The unified diff of a change, with three lines of context. difflib's junk heuristic is off: it misaligns the
    many identical blank and bracket lines of a long file."""
    old, new = split_lines(change.old.decode()), split_lines(change.new.decode())
    yield f"--- a/{change.name}\n+++ b/{change.name}\n"
    for group in difflib.SequenceMatcher(None, old, new, autojunk=False).get_grouped_opcodes(3):
        (_, first, _, new_first, _), (_, _, last, _, new_last) = group[0], group[-1]
        yield f"@@ -{hunk_range(first, last)} +{hunk_range(new_first, new_last)} @@\n"
        for tag, start, stop, new_start, new_stop in group:
            if tag == "equal":
                yield from (f" {line}" for line in old[start:stop])
            else:
                yield from (f"-{line}" for line in old[start:stop])
                yield from (f"+{line}" for line in new[new_start:new_stop])


def hunk_range(start: int, stop: int) -> str:
    """A unified-diff range of the 0-based lines ``[start, stop)``: 1-based start and length, where an empty range
    names the line before it."""
    length = stop - start
    return f"{start + 1 if length else start},{length}"


def summary(changes: list[Change], file_count: int) -> list[str]:
    """One line per change under its file's name, the total, and the changed files Black did not format."""
    unformatted = [change.name for change in changes if not change.formatted]
    return [
        *(line for change in changes for line in [f"{change.name}:", *changed_lines(change.plan)]),
        f"Total: {sum(len(change.plan.changes) for change in changes)} changes in {len(changes)} of {file_count} files",
        f"Changed files left as edited (not Black-clean before): {len(unformatted)}",
        *(f"  {name}" for name in unformatted),
    ]


def changed_lines(plan: Plan) -> list[str]:
    """The plan's changes, one line each."""
    return [f"  line {line}: {text}" for line, text in plan.changes]


def plan_all(codemod: Codemod, root: Path, files: list[Path]) -> tuple[list[Change], list[str]]:
    """Plan and check every file; return the changes and the problems that stop the run."""
    changes: list[Change] = []
    problems: list[str] = []
    for path in files:
        name = path.relative_to(root).as_posix()
        try:
            data = path.read_bytes()
            plan = codemod.plan(data)
            problems.extend(f"{name}:{line}: {text}" for line, text in plan.problems)
            if plan.edits and not plan.problems:
                changes.append(finished(codemod, name, data, plan))
        except (SyntaxError, UnicodeDecodeError, CodemodError) as error:
            problems.append(f"{name}: {error}")
    return changes, problems


def run(codemod: Codemod, root: Path, write: bool) -> int:
    """Plan every file under ROOT/suites, check every edit, print the diffs (dry run) and the summary, and write the
    changes when asked and when nothing failed. Return the exit status."""
    folder = root / SCANNED
    if not folder.is_dir():
        print(f"{codemod.name}: {folder} not found; ROOT must be the folder that holds {SCANNED}/", file=sys.stderr)
        return 2
    files = python_files(folder)
    changes, problems = plan_all(codemod, root, files)
    if not write:
        for change in changes:
            sys.stdout.writelines(diff(change))
    print("\n".join(summary(changes, len(files))))
    sys.stdout.flush()
    if problems:
        print("\n".join([f"{codemod.name}: FAILED, nothing written:", *problems]), file=sys.stderr)
        return 2
    return written(root, changes, write)


def written(root: Path, changes: list[Change], write: bool) -> int:
    """Write the checked changes when ``write``; return the exit status of a run that found no problem."""
    if not changes:
        print("Nothing to change.")
        return 0
    if not write:
        print(f"Dry run: {len(changes)} files would change. Run again with --write to apply.")
        return 1
    for change in changes:
        (root / change.name).write_bytes(change.new)
    print(f"Wrote {len(changes)} files.")
    return 0


def dirty_tree(root: Path) -> str | None:
    """Why ``--write`` must not run on ``root``, or None. git must report no unstaged change and no untracked file
    under ``root`` outside this file's own folder, so that ``git diff`` shows exactly this run's edits; staged changes
    are fine."""
    pathspec = ["."]
    if OWN_FOLDER.is_relative_to(root):
        pathspec.append(f":(exclude){OWN_FOLDER.relative_to(root).as_posix()}")
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", *pathspec],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )
    if status.returncode != 0:
        return f"--write needs ROOT inside a git work tree: {status.stderr.strip()}"
    unstaged = [line for line in status.stdout.splitlines() if line[1] != " "]
    if unstaged:
        return "--write needs every change under ROOT staged or committed; git status shows:\n" + "\n".join(unstaged)
    return None


# ---------------------------------------------------------------------------------------------------------------
# Self-test
# ---------------------------------------------------------------------------------------------------------------


def captured(function: Callable[..., int], *arguments: object) -> tuple[int, str, str]:
    """Call ``function`` with its output captured; return its exit status, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = function(*arguments)
    return status, out.getvalue(), err.getvalue()


def materialize(case: Path, root: Path) -> dict[str, bytes]:
    """Copy a probe's input files, each ``X.before``, into ``root`` as ``X`` at its path in the probe; return each
    file's bytes by its path under ``root``."""
    files = {}
    for path in sorted(case.rglob("*.before")):
        name = path.relative_to(case).as_posix().removesuffix(".before")
        files[name] = path.read_bytes()
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(files[name])
    return files


def missing_text(output: str, expected: Sequence[str], stream: str) -> str | None:
    """The first expected text that ``output`` lacks, as a problem, or None."""
    absent = next((text for text in expected if text not in output), None)
    return None if absent is None else f"{stream} lacks {absent!r}; it was:\n{output}"


def probe_problem(codemod: Codemod, case: Path) -> str | None:
    """Run one probe folder and compare with its expectation (``expect.json``: the exit status, and texts stdout and
    stderr must hold); return what went wrong, or None."""
    expect = json.loads((case / "expect.json").read_text())
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        files = materialize(case, root)
        status, out, err = captured(run, codemod, root, False)
        problem = expectation_problem(expect, status, out, err)
        if problem is None and status == 1:
            problem = written_problem(codemod, case, root, files)
        return problem or unchanged_problem(case, root, files)


def expectation_problem(expect: dict[str, Any], status: int, out: str, err: str) -> str | None:
    """How a dry run's exit status and output miss the probe's expectation, or None."""
    if status != expect["exit"]:
        return f"dry run exited {status}, expected {expect['exit']}:\n{err or out}"
    return missing_text(out, expect.get("stdout", []), "stdout") or missing_text(
        err, expect.get("stderr", []), "stderr"
    )


def unchanged_problem(case: Path, root: Path, files: dict[str, bytes]) -> str | None:
    """The probe's files with no ``X.after`` that the run changed, as a problem, or None."""
    unchanged = {name for name in files if not (case / f"{name}.after").exists()}
    changed = sorted(name for name in unchanged if (root / name).read_bytes() != files[name])
    return f"files changed that should not: {', '.join(changed)}" if changed else None


def written_problem(codemod: Codemod, case: Path, root: Path, files: dict[str, bytes]) -> str | None:
    """After a dry run with changes: a write must give every ``X.after``. (A second run finds nothing to do: the
    self-check plans every edited file again.)"""
    captured(run, codemod, root, True)
    for name in files:
        after = case / f"{name}.after"
        if after.exists() and (root / name).read_bytes() != after.read_bytes():
            return f"{name} differs from {after.name}:\n{(root / name).read_text()}"
    return None


def git(root: Path, *arguments: str) -> None:
    """Run git in ``root`` with no user or system configuration, failing loudly."""
    configuration = ["-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *configuration, *arguments], cwd=root, check=True, capture_output=True, env=git_env())


def git_env() -> dict[str, str]:
    """The environment of the self-test's git commands: no user or system configuration."""
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def committed_repository(codemod: Codemod, folder: Path, root: Path) -> Path:
    """Make ``folder`` a git repository whose one commit holds ROOT/suites/test_g.py, the codemod's sample before;
    return that file's path."""
    sample = root / SCANNED / "test_g.py"
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_text(codemod.sample[0])
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "probe")
    return sample


def first_difference_problem() -> str | None:
    """The self-check's message must name the first line where the edited tree differs from the planned one, also
    where two nodes of different types have the same fields (``+`` and ``-``)."""
    planned, edited, operator = (ast.parse(f"a = 1\nb = 2\nc = {text}\n") for text in ("3", "4", "1 - 2"))
    found = tuple(first_difference(planned, other, 1) for other in (edited, planned))
    found += (first_difference(ast.parse("a = 1\nb = 2\nc = 1 + 2\n"), operator, 1),)
    return None if found == (3, None, 3) else f"expected lines (3, None, 3), got {found}"


def overlap_problem() -> str | None:
    """Two edits of one range must stop the file, not apply one over the other."""
    try:
        applied(b"abcdef", [(1, 4, b"x"), (2, 3, b"y")])
    except CodemodError as error:
        return None if "overlap at byte 2" in str(error) else f"unexpected message: {error}"
    return "overlapping edits were applied"


def self_check_problems(codemod: Codemod) -> str | None:
    """The self-check must stop a plan whose edits break the file's syntax, a plan whose edits do not give its tree,
    and a rule that would change its own output again."""
    before = codemod.sample[0].encode()
    plan = codemod.plan(before)
    broken = replace(plan, edits=(*plan.edits, (0, 0, b"(\n")))
    wrong = replace(plan, expected=ast.parse(before))
    restless = replace(codemod, plan=lambda data: plan)
    found = []
    candidates = ((broken, codemod, "does not parse"), (wrong, codemod, "is not the planned tree"))
    for candidate, rule, text in (*candidates, (plan, restless, "again still finds")):
        try:
            finished(rule, "suites/test_g.py", before, candidate)
            found.append(f"no stop for {text!r}")
        except CodemodError as error:
            found += [] if text in str(error) else [f"unexpected message: {error}"]
    return "; ".join(found) or None


def confined_problem() -> str | None:
    """Black may change blank lines and the logical lines the edits touched, a removed line touching both its
    neighbours, and nothing else."""
    original, edited = "a = 1\nb = 2\nc = 3\n", "a = 1\nb = (2)\nc = 3\n"
    cases = [
        (original, edited, "a = 1\nb = 2\nc = 3\n", None),
        (original, edited, "a = 1\nb = (2)\n\nc = 3\n", None),
        (original, "a = 1\nc = 3\n", "a = 1\nc = (3)\n", None),
        (original, edited, "a = (1)\nb = (2)\nc = 3\n", "line 1:"),
        (original, edited, "a = 1\nb = (2)\nc = 3\nd = 4\n", "line 4:"),
    ]
    found = []
    for old, new, formatted, expected in cases:
        try:
            check_black_confined(old, new, formatted)
            outcome = None
        except CodemodError as error:
            outcome = str(error)
        if (outcome is None) != (expected is None) or (expected is not None and expected not in outcome):
            found.append(f"{formatted!r}: expected {expected or 'no stop'}, got {outcome or 'no stop'}")
    return "; ".join(found) or None


def hunk_problem() -> str | None:
    """A hunk's range is its first line and its length, and an empty range names the line before it."""
    found = hunk_range(3, 5), hunk_range(3, 3)
    return None if found == ("4,2", "3,0") else f"expected ('4,2', '3,0'), got {found}"


def mixed_plan_problem(codemod: Codemod) -> str | None:
    """A plan with a problem stops its file though it also holds edits: the run lists the problem and finishes,
    checks and writes nothing."""
    plan = replace(codemod.plan(codemod.sample[0].encode()), problems=((1, "a shape left for a person"),))
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        (root / SCANNED).mkdir()
        (root / SCANNED / "test_g.py").write_text(codemod.sample[0])
        status, out, err = captured(run, replace(codemod, plan=lambda data: plan), root, False)
    stopped = status == 2 and f"{SCANNED}/test_g.py:1: a shape left for a person" in err and "self-check" not in err
    return None if stopped and "in 0 of 1 files" in out else f"expected the problem alone, got {status}:\n{err}{out}"


def failing_probes_problem(codemod: Codemod) -> str | None:
    """A probe whose expectation a run misses must fail, naming what it missed: the exit status, a text of stdout or
    of stderr, an ``X.after``, or a file with no ``X.after`` that the run changed."""
    before, after = codemod.sample
    pair = {f"{SCANNED}/test_g.py.before": before, f"{SCANNED}/test_g.py.after": after}
    cases = [
        ({"exit": 0}, pair, "dry run exited 1, expected 0"),
        ({"exit": 1, "stdout": ["no such text"]}, pair, "stdout lacks 'no such text'"),
        ({"exit": 1, "stderr": ["no such text"]}, pair, "stderr lacks 'no such text'"),
        ({"exit": 1}, {**pair, f"{SCANNED}/test_g.py.after": before}, "test_g.py differs from test_g.py.after"),
        ({"exit": 1}, {f"{SCANNED}/test_g.py.before": before}, f"files changed that should not: {SCANNED}/test_g.py"),
    ]
    found = []
    with tempfile.TemporaryDirectory() as temporary:
        for index, (expect, files, text) in enumerate(cases):
            case = Path(temporary) / str(index)
            for name, content in {**files, "expect.json": json.dumps(expect)}.items():
                (case / name).parent.mkdir(parents=True, exist_ok=True)
                (case / name).write_text(content)
            problem = probe_problem(codemod, case) or ""
            found += [] if text in problem else [f"{expect}: expected {text!r}, got {problem!r}"]
    return "; ".join(found) or None


def command_line_problem(codemod: Codemod) -> str | None:
    """The command line refuses ``--self-test`` with ROOT or ``--write``, and a run without ROOT; the self-test
    refuses a probe folder that does not exist."""
    found = []
    for argv, text in (([".", "--self-test"], "takes no ROOT"), (["--write"], "ROOT is required")):
        try:
            captured(main, codemod, argv)
            found.append(f"{argv} ran")
        except SystemExit as stop:
            found += [] if stop.code == 2 else [f"{argv} exited {stop.code}, expected 2 ({text})"]
    status, out, err = captured(self_test, codemod, OWN_FOLDER / "probes" / "no such folder")
    found += [] if status == 1 and "does not exist" in err else [f"a missing probe folder gave {status}: {err or out}"]
    return "; ".join(found) or None


def failing_check_problem(codemod: Codemod) -> str | None:
    """The self-test fails when one of its checks fails, and says which."""
    status, out, _ = captured(run_checks, codemod, [("passes", lambda: None), ("fails", lambda: "on purpose")])
    failing = status == 1 and "ok    passes" in out and "FAIL  fails: on purpose" in out and "1 of 2 passed" in out
    return None if failing else f"a failing check gave {status}: {out}"


def carriage_return_problem(codemod: Codemod) -> str | None:
    """A file with carriage returns that the plan would change must stop the run."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        (root / SCANNED).mkdir()
        (root / SCANNED / "test_g.py").write_bytes(codemod.sample[0].replace("\n", "\r\n").encode())
        status, out, err = captured(run, codemod, root, False)
        if status == 2 and f"{SCANNED}/test_g.py: has carriage returns" in err:
            return None
        return f"expected exit 2 for carriage returns, got {status}:\n{err or out}"


def dirty_tree_problem(codemod: Codemod) -> str | None:
    """--write must refuse a tree with an untracked file and write nothing; a dry run of that tree runs."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        sample = committed_repository(codemod, root, root)
        (root / "notes.txt").write_text("untracked\n")
        status, out, err = captured(main, codemod, [str(root), "--write"])
        if status != 2 or "staged or committed" not in err:
            return f"expected exit 2 for an untracked file, got {status}:\n{err or out}"
        if sample.read_text() != codemod.sample[0]:
            return "a dirty tree was written"
        status, out, err = captured(main, codemod, [str(root)])
        return None if status == 1 else f"expected exit 1 for a dry run of a dirty tree, got {status}:\n{err or out}"


def outside_git_problem(codemod: Codemod) -> str | None:
    """--write must refuse a ROOT that is not in a git work tree."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        (root / SCANNED).mkdir()
        (root / SCANNED / "test_g.py").write_text(codemod.sample[0])
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(root.parent)}):
            status, out, err = captured(main, codemod, [str(root), "--write"])
        if status == 2 and "inside a git work tree" in err:
            return None
        return f"expected exit 2 outside git, got {status}:\n{err or out}"


def staged_tree_problem(codemod: Codemod) -> str | None:
    """--write must accept a tree whose only change is staged, as an earlier step leaves it, and rewrite it."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        sample = committed_repository(codemod, root, root)
        (root / "notes.txt").write_text("staged\n")
        git(root, "add", "notes.txt")
        status, out, err = captured(main, codemod, [str(root), "--write"])
        if status != 0:
            return f"expected exit 0 with a staged change, got {status}:\n{err or out}"
        return None if sample.read_text() == codemod.sample[1] else f"{sample.name} was not rewritten"


def installed_problem(codemod: Codemod) -> str | None:
    """Run from ROOT/tools/migrate as untracked files, the codemod must leave its own folder out of the clean-tree
    check and rewrite ROOT/suites."""
    with tempfile.TemporaryDirectory() as temporary:
        repository = Path(temporary).resolve()
        root = repository / "test" / "decide"
        sample = committed_repository(codemod, repository, root)
        folder = root / "tools" / "migrate"
        folder.mkdir(parents=True)
        for script in (codemod.script, Path(__file__)):
            shutil.copyfile(script, folder / script.name)
        command = [sys.executable, "-B", str(folder / codemod.script.name), str(root), "--write"]
        completed = subprocess.run(command, capture_output=True, text=True, check=False, env=git_env())
        if completed.returncode != 0:
            return f"the installed copy exited {completed.returncode}:\n{completed.stderr or completed.stdout}"
        if sample.read_text() != codemod.sample[1]:
            return f"{sample.name} was not rewritten as expected:\n{sample.read_text()}"
        quiet = "--- a/" not in completed.stdout and "in 1 of 1 files" in completed.stdout
        return None if quiet else f"a write must print the summary of one file and no diff:\n{completed.stdout}"


def self_test(codemod: Codemod, folder: Path) -> int:
    """Run every probe in ``folder``, the checks of the self-check, of the run and of the command line, the
    carriage-return check, the four git checks and the codemod's own checks; return 0 when all pass."""
    if not folder.is_dir():
        print(f"{codemod.name}: the probe folder {folder} does not exist", file=sys.stderr)
        return 1
    checks: list[Check] = [
        (case.name, functools.partial(probe_problem, codemod, case))
        for case in sorted(folder.iterdir())
        if case.is_dir()
    ]
    checks += [
        ("self-check: names the first line that differs", first_difference_problem),
        ("self-check: overlapping edits stop the file", overlap_problem),
        ("self-check: a wrong tree and a second change stop the file", functools.partial(self_check_problems, codemod)),
        ("self-check: Black changes only what the edits touched", confined_problem),
        ("run: a plan with a problem stops its file", functools.partial(mixed_plan_problem, codemod)),
        ("run: a diff's hunk ranges", hunk_problem),
        ("self-test: a probe the run misses fails", functools.partial(failing_probes_problem, codemod)),
        ("self-test: a failing check fails it", functools.partial(failing_check_problem, codemod)),
        ("command line: the refused combinations", functools.partial(command_line_problem, codemod)),
        ("carriage returns stop the run", functools.partial(carriage_return_problem, codemod)),
        ("git: --write refuses an untracked file, a dry run does not", functools.partial(dirty_tree_problem, codemod)),
        ("git: --write refuses a ROOT outside git", functools.partial(outside_git_problem, codemod)),
        ("git: --write accepts a staged change", functools.partial(staged_tree_problem, codemod)),
        ("git: run from ROOT/tools/migrate", functools.partial(installed_problem, codemod)),
        *codemod.checks,
    ]
    return run_checks(codemod, checks)


def run_checks(codemod: Codemod, checks: Sequence[Check]) -> int:
    """Run each check, print one line for it, then the count; return 0 when all pass."""
    failed = 0
    for name, check in checks:
        problem = check()
        failed += problem is not None
        print(f"ok    {name}" if problem is None else f"FAIL  {name}: {problem}")
    print(f"{codemod.name} self-test: {len(checks) - failed} of {len(checks)} passed")
    return 1 if failed else 0


# ---------------------------------------------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------------------------------------------


def parse_args(codemod: Codemod, argv: Sequence[str] | None) -> argparse.Namespace:
    """The command line: ROOT and --write, or --self-test."""
    parser = argparse.ArgumentParser(
        prog=codemod.script.name, description=codemod.doc, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("root", metavar="ROOT", type=Path, nargs="?", help=f"the folder that holds {SCANNED}/")
    parser.add_argument("--write", action="store_true", help="edit the files (default: print the diffs and the plan)")
    parser.add_argument(
        "--self-test",
        type=Path,
        nargs="?",
        const=OWN_FOLDER / "probes" / codemod.name,
        metavar="DIR",
        help=f"run the probes in DIR (default: probes/{codemod.name} beside this file)",
    )
    args = parser.parse_args(argv)
    if args.self_test is not None and (args.root is not None or args.write):
        parser.error("--self-test takes no ROOT and no --write")
    if args.self_test is None and args.root is None:
        parser.error("ROOT is required")
    return args


def main(codemod: Codemod, argv: Sequence[str] | None = None) -> int:
    """Run the codemod or its self-test; return the exit status."""
    args = parse_args(codemod, argv)
    if args.self_test is not None:
        return self_test(codemod, args.self_test.resolve())
    root = args.root.resolve()
    problem = dirty_tree(root) if args.write else None
    if problem is not None:
        print(f"{codemod.name}: {problem}\n{codemod.name}: nothing was written", file=sys.stderr)
        return 2
    return run(codemod, root, args.write)
