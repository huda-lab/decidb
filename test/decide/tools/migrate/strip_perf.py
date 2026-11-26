"""Remove the per-test timing (``perf_tracker``) from the DECIDE Python test suite.

Tests take the session fixture ``perf_tracker``, time DeciDB and the oracle with ``time.perf_counter()`` and
pass the times to ``perf_tracker.record(...)``, which feeds ``results/perf_<time>.json`` files that nothing
reads. Phase 1 of the test-suite redesign deletes all of it. This codemod rewrites every Python file under ROOT
from its syntax tree. The fixture's definition in ``conftest.py`` and the ``performance/`` package are deleted
by hand in the same step.

Rules, applied to each file:

1. Remove every parameter named ``perf_tracker``. It must be positional and have no default value.
2. Remove every statement that calls a method of ``perf_tracker``, and every argument that passes
   ``perf_tracker`` to a function of the same module whose matching parameter rule 1 removes. Every argument
   of a removed statement must be free of side effects (see below); the run stops at one that is not.
3. Then, to a fixed point, take each assignment whose targets are local names that nothing reads now and that
   something read before. A name that only its own augmented assignments read counts as unread. Remove the
   assignment when its value is free of side effects. An assignment of timing that nothing read even before
   (a value free of side effects that calls one of ``CLOCKS``, left behind when an earlier edit deleted its
   ``record`` call) is removed too.
4. Otherwise keep the value as a bare expression statement when it is a call or an awaited call, so no call
   that could assert or print is lost; any other value stops the run. An augmented assignment goes only when
   its value is free of side effects and every other binding of its name assigns a constant, so that it cannot
   change an object another name holds; otherwise the run stops.
5. Timing that something else still reads stays; the summary lists every clock call left in a changed file.
6. Remove the imports that were used before and are unused after. An import whose name is also a parameter
   name in the module counts as used: pytest finds a fixture through the module's names. The summary lists
   the imports that were unused already.
7. Remove a comment block that sat directly above removed code and now heads nothing. The summary lists every
   comment removed, with its line or above it, and every comment kept directly above removed code.

Free of side effects means built only from names, constants, attribute and item reads, operators, conditional
expressions, displays, f-strings and comprehensions of these, and calls of ``PURE_CALLS`` and ``PURE_METHODS``.
A callee is resolved through the module's imports, once per module and not per scope, so a call through a name
that the module binds both by an import and in another way stops the run, as does one through a name that only a
star import could bind.

The run also stops when a scanned file still mentions ``perf_tracker`` after the rewrite, except as the name of
a function definition (the fixture itself): a request by name such as ``usefixtures("perf_tracker")`` or
``getfixturevalue("perf_tracker")``, any other string, or a comment. The codemod's own folder is not scanned
when it lies under ROOT.

The text is edited by ranges taken from the tree, so every untouched line stays byte-identical. A changed file
that was Black-clean before is then formatted with Black, with the repository's options; one that was not is
left as edited and listed. Before anything is written, every changed file must pass a self-check: the new text
parses to exactly the old tree with the planned deletions applied in memory, Black changed only blank lines and
the logical lines the edits touched, and planning it again finds nothing to do.

Usage, with the test environment's Python, which has Black:

    test/decide/.venv/bin/python3 -B strip_perf.py ROOT           # dry run: print the diffs and a summary
    test/decide/.venv/bin/python3 -B strip_perf.py ROOT --write   # rewrite the files, print the summary
    test/decide/.venv/bin/python3 -B strip_perf.py --self-test    # run the probes in probes/strip_perf/

ROOT is a ``test/decide`` folder. ``--write`` runs only when git reports no unstaged change and no untracked
file under ROOT outside the codemod's own folder, so that ``git diff`` shows exactly this run's edits; staged
changes, such as an earlier step's, may be present. Exit status: 0 when nothing would change (dry run) or the
files were written (``--write``); 1 when a dry run found changes; 2 when a file does not parse, cannot be
rewritten safely or fails its self-check, or ``--write`` finds an unstaged change; nothing is written then.
``--self-test [DIR]`` runs every probe folder in DIR (input files ``*.before``, expected results ``*.after`` and
``expect.json``), a check of a file with carriage returns (built in code, since such a probe file would fail
``git diff --check``) and three checks in throwaway git repositories; it exits 0 when all pass, else 1.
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
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeGuard, cast

import black

TRACKER = "perf_tracker"
MENTION = re.compile(rf"\b{TRACKER}\b")
SKIPPED_DIRECTORIES = frozenset({".pytest_cache", ".venv", "__pycache__", "results"})
OWN_FOLDER = Path(__file__).resolve().parent
CLOCKS = frozenset({"time.monotonic", "time.perf_counter", "time.process_time", "time.time"})
PURE_CALLS = CLOCKS | {f"builtins.{name}" for name in ("abs", "float", "int", "len", "round", "set", "sum")}
PURE_METHODS = {"replace": 2, "solver_name": 0}
"""Methods free of side effects when called on a value the module does not import, with exactly this many
arguments, all string constants, and no keyword: ``str.replace(old, new)`` (``Path.replace`` takes one argument)
and the oracle's ``solver_name()``, which only returned a name (the oracle's solvers had it until Phase 2 removed it).
A receiver resolved to an import never qualifies, so ``os.replace(a, b)`` is not free of side effects."""
PURE_NODES = (
    ast.Attribute,
    ast.BinOp,
    ast.BoolOp,
    ast.Compare,
    ast.Constant,
    ast.Dict,
    ast.DictComp,
    ast.FormattedValue,
    ast.GeneratorExp,
    ast.IfExp,
    ast.JoinedStr,
    ast.List,
    ast.ListComp,
    ast.Name,
    ast.Set,
    ast.SetComp,
    ast.Slice,
    ast.Subscript,
    ast.Tuple,
    ast.UnaryOp,
)
GRAMMAR_NODES = (ast.boolop, ast.cmpop, ast.expr_context, ast.operator, ast.unaryop)
SCOPE_INTROSPECTION = frozenset({"eval", "exec", "locals", "vars"})
BLACK_MODE = black.Mode(line_length=120, string_normalization=False)
LAYOUT_TOKENS = frozenset(
    {tokenize.COMMENT, tokenize.DEDENT, tokenize.ENDMARKER, tokenize.INDENT, tokenize.NEWLINE, tokenize.NL}
)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
SELF_CHECK_DIFF_LINES = 40
COUNT_COLUMNS = ("params", "args", "calls", "assigns", "unwrapped", "imports")
COUNT_LEGEND = (
    "params, args: perf_tracker parameters and arguments removed; calls: statements calling perf_tracker removed; "
    "assigns: dead assignments removed; unwrapped: assignments kept as a bare call; imports: imported names removed"
)

Function = ast.FunctionDef | ast.AsyncFunctionDef
Pos = tuple[int, int]
"""A position in a text: 1-based line, 0-based column counted in characters."""


class PlanError(Exception):
    """A file cannot be rewritten safely; the message names the file and line."""


class SelfCheckError(Exception):
    """A rewritten file failed its self-check; the message names the file."""


def split_lines(text: str) -> list[str]:
    """Split ``text`` at '\\n' only, as the tokenizer counts lines, keeping the line ends."""
    return io.StringIO(text, newline="\n").readlines()


# ---------------------------------------------------------------------------------------------------------------
# The source text and the parsed module
# ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Source:
    """A file's text, its lines and tokens, and the position lookups the edits need."""

    rel: str
    text: str
    lines: tuple[str, ...]
    line_starts: tuple[int, ...]
    tokens: tuple[tokenize.TokenInfo, ...]
    comments: tuple[tokenize.TokenInfo, ...]
    code_at_start: dict[Pos, int]
    code_at_end: dict[Pos, int]
    comment_lines: frozenset[int]

    @classmethod
    def of(cls, rel: str, text: str) -> Source:
        """Split and tokenize ``text``, the content of the file ``rel``."""
        lines = tuple(split_lines(text))
        tokens = tuple(tokenize.generate_tokens(io.StringIO(text).readline))
        code = [(index, token) for index, token in enumerate(tokens) if token.type not in LAYOUT_TOKENS]
        comments = tuple(token for token in tokens if token.type == tokenize.COMMENT)
        return cls(
            rel=rel,
            text=text,
            lines=lines,
            line_starts=tuple(itertools.accumulate((len(line) for line in lines), initial=0)),
            tokens=tokens,
            comments=comments,
            code_at_start={token.start: index for index, token in code},
            code_at_end={token.end: index for index, token in code},
            comment_lines=frozenset(token.start[0] for token in comments if not token.line[: token.start[1]].strip()),
        )

    def position(self, line: int, utf8_column: int) -> Pos:
        """The character position of an AST position, whose column counts UTF-8 bytes."""
        return line, len(self.lines[line - 1].encode("utf-8")[:utf8_column].decode("utf-8"))

    def start(self, node: ast.expr | ast.stmt | ast.arg | ast.keyword | ast.alias) -> Pos:
        """Where ``node`` starts."""
        return self.position(node.lineno, node.col_offset)

    def end(self, node: ast.expr | ast.stmt | ast.arg | ast.keyword | ast.alias) -> Pos:
        """Where ``node`` ends (exclusive)."""
        return self.position(node.end_lineno, node.end_col_offset)  # type: ignore[arg-type]  # set by ast.parse

    def offset(self, position: Pos) -> int:
        """The index in ``text`` of a position."""
        return self.line_starts[position[0] - 1] + position[1]

    def where(self, line: int) -> str:
        """``file:line`` for messages and the summary."""
        return f"{self.rel}:{line}"

    def is_blank(self, line: int) -> bool:
        """Whether a line holds only whitespace."""
        return not self.lines[line - 1].strip()

    def indent(self, line: int) -> int:
        """The width of a line's indentation."""
        text = self.lines[line - 1]
        return len(text) - len(text.lstrip())

    def next_code_token(self, index: int, step: int) -> tokenize.TokenInfo:
        """The nearest token before (``step`` -1) or after (+1) token ``index`` that is not a comment or an NL."""
        index += step
        while self.tokens[index].type in (tokenize.NL, tokenize.COMMENT):
            index += step
        return self.tokens[index]

    def comments_in(self, start: Pos, end: Pos) -> list[tokenize.TokenInfo]:
        """The comments that start in ``[start, end)``."""
        return [token for token in self.comments if start <= token.start < end]


@dataclass(frozen=True)
class Module:
    """A parsed file and the facts about its tree that the rules use."""

    source: Source
    tree: ast.Module
    parents: dict[int, ast.AST]
    blocks: dict[int, list[ast.stmt]]
    bindings: dict[str, dict[str, int]]

    @classmethod
    def parse(cls, rel: str, text: str) -> Module:
        """Parse ``text``, the content of the file ``rel``."""
        try:
            tree = ast.parse(text)
        except SyntaxError as error:
            raise PlanError(f"{rel}:{error.lineno}: does not parse: {error.msg}") from None
        parents: dict[int, ast.AST] = {}
        blocks: dict[int, list[ast.stmt]] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[id(child)] = node
            for value in vars(node).values():
                if isinstance(value, list) and value and isinstance(value[0], ast.stmt):
                    blocks.update((id(statement), value) for statement in value)
        return cls(Source.of(rel, text), tree, parents, blocks, binding_lines(tree))

    def parent(self, node: ast.AST) -> ast.AST:
        """The node that holds ``node``."""
        return self.parents[id(node)]

    def where(self, node: ast.expr | ast.stmt | ast.arg | ast.keyword | ast.alias) -> str:
        """``file:line`` of a node."""
        return self.source.where(node.lineno)


def binding_lines(tree: ast.Module) -> dict[str, dict[str, int]]:
    """For each name the module binds, where its values come from, each with the first line that binds it that
    way: the dotted name an import gives it, or '' for any other binding (an assignment, a definition, a
    parameter and so on)."""
    found: dict[str, dict[str, int]] = defaultdict(dict)
    for node in ast.walk(tree):
        for name, origin in bindings_of(node):
            found[name].setdefault(origin, node.lineno)  # type: ignore[attr-defined]  # every binding node has one
    return dict(found)


def bindings_of(node: ast.AST) -> list[tuple[str, str]]:
    """The names ``node`` binds, each with its origin as ``binding_lines`` describes it."""
    if isinstance(node, ast.Import):
        return [(bound_name(alias), alias.name if alias.asname else bound_name(alias)) for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        return [(bound_name(alias), f"{node.module}.{alias.name}" if node.level == 0 else "") for alias in node.names]
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [(node.id, "")]
    if isinstance(node, SCOPES):
        return [(node.name, "")]
    if isinstance(node, ast.arg):
        return [(node.arg, "")]
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        return [(node.name, "")]
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [(node.rest, "")]
    return []


def bound_name(alias: ast.alias) -> str:
    """The name an import binds: ``import a.b`` binds ``a``, ``import a.b as c`` and ``from a import b as c``
    bind ``c``."""
    return alias.asname or alias.name.partition(".")[0]


def qualified_name(node: ast.expr, module: Module) -> str | None:
    """The dotted name a callee refers to through the module's imports (``builtins.len`` for a name the module
    never binds), or None when it names a value the module binds otherwise (a parameter, a local). A name the
    module binds both by an import and in another way stops the run: telling the two apart needs scopes. So does
    a name the module does not bind when it has a star import, which may bind it."""
    if isinstance(node, ast.Name):
        found = module.bindings.get(node.id)
        if found is None and "*" in module.bindings:
            raise PlanError(
                f"{module.where(node)}: {node.id} may be bound by the star import on line "
                f"{min(module.bindings['*'].values())}; this codemod cannot resolve it"
            )
        if found is None:
            return f"builtins.{node.id}"
        imported = [origin for origin in found if origin]
        if imported and len(found) > 1:
            lines = ", ".join(str(line) for line in sorted(found.values()))
            raise PlanError(
                f"{module.where(node)}: {node.id} is bound by an import and in another way (lines {lines}); "
                "this codemod resolves names per module, not per scope"
            )
        return imported[0] if imported else None
    if isinstance(node, ast.Attribute):
        base = qualified_name(node.value, module)
        return f"{base}.{node.attr}" if base else None
    return None


def walk_kept(node: ast.AST, removed: set[int]) -> Iterator[ast.AST]:
    """Every node under ``node``, itself included, except the subtrees of the nodes whose id is in ``removed``."""
    pending = [node]
    while pending:
        current = pending.pop()
        if id(current) not in removed:
            yield current
            pending.extend(ast.iter_child_nodes(current))


def names_read(scope: ast.AST, removed: set[int]) -> set[str]:
    """The names read anywhere under ``scope``, nested scopes included, outside the removed subtrees. A ``del``
    counts as a read. The target of an augmented assignment does not, so a name that only its own augmented
    assignments read counts as unread."""
    return {
        node.id
        for node in walk_kept(scope, removed)
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Store)
    }


# ---------------------------------------------------------------------------------------------------------------
# Side effects
# ---------------------------------------------------------------------------------------------------------------


def impure_part(node: ast.AST, module: Module) -> ast.AST | None:
    """The first part of an expression whose evaluation may have a side effect, or None when it has none, by the
    allow-list of the module docstring."""
    if isinstance(node, ast.Call):
        if not is_pure_callee(node, module):
            return node
        children: list[ast.AST] = [node.func, *node.args, *node.keywords]
    elif isinstance(node, ast.keyword):
        if node.arg is None:
            return node
        children = [node.value]
    elif isinstance(node, ast.comprehension):
        if node.is_async:
            return node
        children = [node.target, node.iter, *node.ifs]
    elif isinstance(node, ast.Dict) and None in node.keys:
        return node
    elif isinstance(node, PURE_NODES):
        children = list(ast.iter_child_nodes(node))
    elif isinstance(node, GRAMMAR_NODES):
        return None
    else:
        return node
    return next((part for child in children if (part := impure_part(child, module)) is not None), None)


def is_pure_callee(call: ast.Call, module: Module) -> bool:
    """Whether ``call`` calls one of ``PURE_CALLS``, or one of ``PURE_METHODS`` in the shape that entry allows."""
    name = qualified_name(call.func, module)
    if name is not None:
        return name in PURE_CALLS
    return (
        isinstance(call.func, ast.Attribute)
        and PURE_METHODS.get(call.func.attr) == len(call.args)
        and not call.keywords
        and all(isinstance(argument, ast.Constant) and isinstance(argument.value, str) for argument in call.args)
    )


def is_pure(node: ast.AST, module: Module) -> bool:
    """Whether evaluating ``node`` cannot have a side effect."""
    return impure_part(node, module) is None


def is_clock_call(node: ast.AST, module: Module) -> TypeGuard[ast.Call]:
    """Whether ``node`` calls one of the ``CLOCKS``."""
    return isinstance(node, ast.Call) and qualified_name(node.func, module) in CLOCKS


def is_call(value: ast.expr) -> bool:
    """Whether ``value`` is a call or an awaited call, which rule 4 keeps as a statement."""
    return isinstance(value, ast.Call) or (isinstance(value, ast.Await) and isinstance(value.value, ast.Call))


def describe(node: ast.AST) -> str:
    """A short source text of ``node`` for a message."""
    text = " ".join(ast.unparse(node).split())
    return text if len(text) <= 80 else f"{text[:77]}..."


# ---------------------------------------------------------------------------------------------------------------
# Planning: which nodes go
# ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Assignment:
    """An assignment of plain local names: the statement, the names it binds and the value it computes."""

    statement: ast.Assign | ast.AnnAssign | ast.AugAssign
    names: frozenset[str]
    value: ast.expr


@dataclass
class Plan:
    """The deletions planned for one module, as nodes of its tree."""

    params: list[ast.arg] = field(default_factory=list)
    arguments: list[ast.expr | ast.keyword] = field(default_factory=list)
    statements: list[ast.stmt] = field(default_factory=list)
    unwrapped: list[Assignment] = field(default_factory=list)
    aliases: list[ast.alias] = field(default_factory=list)

    def __bool__(self) -> bool:
        return any((self.params, self.arguments, self.statements, self.unwrapped, self.aliases))

    def removed(self) -> set[int]:
        """The ids of the nodes whose subtrees disappear."""
        return {id(node) for node in itertools.chain(self.params, self.arguments, self.statements, self.aliases)}


def plan_module(module: Module) -> tuple[Plan, list[ast.alias]]:
    """Plan every rule for one module. Return the plan and the imports that were unused before it."""
    plan = Plan()
    plan_tracker(module, plan)
    check_tracker_covered(module, plan)
    check_calls_consistent(module, plan)
    plan_dead_assignments(module, plan)
    already_unused = plan_imports(module, plan)
    check_no_empty_block(module, plan)
    return plan, already_unused


def is_tracker(node: ast.AST) -> bool:
    """Whether ``node`` is the name ``perf_tracker``."""
    return isinstance(node, ast.Name) and node.id == TRACKER


def is_tracker_call(node: ast.AST) -> TypeGuard[ast.Call]:
    """Whether ``node`` calls a method of the tracker, as ``perf_tracker.record(...)`` does."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    receiver: ast.expr = node.func
    while isinstance(receiver, ast.Attribute):
        receiver = receiver.value
    return is_tracker(receiver)


def plan_tracker(module: Module, plan: Plan) -> None:
    """Rules 1 and 2: the tracker's parameters, the statements that call it, and the arguments that pass it
    outside those statements."""
    for node in ast.walk(module.tree):
        if isinstance(node, (*FUNCTIONS, ast.Lambda)):
            plan.params.extend(tracker_params(module, node))
        elif isinstance(node, ast.Expr) and is_tracker_call(node.value):
            check_tracker_arguments_pure(module, node, node.value)
            plan.statements.append(node)
    for node in walk_kept(module.tree, plan.removed()):
        if isinstance(node, ast.Call):
            plan.arguments.extend(argument for argument in node.args if is_tracker(argument))
            plan.arguments.extend(keyword for keyword in node.keywords if is_tracker(keyword.value))


def check_tracker_arguments_pure(module: Module, statement: ast.Expr, call: ast.Call) -> None:
    """Rule 2: stop the run when removing a tracker statement would also remove a part of its arguments that may
    have a side effect, such as a check or an oracle solve."""
    for argument in [*call.args, *call.keywords]:
        part = impure_part(argument, module)
        if part is not None:
            line = getattr(part, "lineno", statement.lineno)
            raise PlanError(
                f"{module.source.where(line)}: removing this {TRACKER} call would also remove `{describe(part)}`, "
                "which may have a side effect; edit it by hand"
            )


def tracker_params(module: Module, function: Function | ast.Lambda) -> list[ast.arg]:
    """The parameters named ``perf_tracker`` of a function, which must be positional and have no default."""
    arguments = function.args
    positional = [*arguments.posonlyargs, *arguments.args]
    found = [param for param in positional if param.arg == TRACKER]
    others = [param for param in (arguments.vararg, arguments.kwarg, *arguments.kwonlyargs) if param is not None]
    defaulted = positional[len(positional) - len(arguments.defaults) :]
    if found and (isinstance(function, ast.Lambda) or any(param in defaulted for param in found)):
        raise PlanError(f"{module.where(function)}: {TRACKER} is a lambda's parameter or has a default value")
    if any(param.arg == TRACKER for param in others):
        raise PlanError(f"{module.where(function)}: {TRACKER} is a keyword-only or variadic parameter")
    return found


def check_tracker_covered(module: Module, plan: Plan) -> None:
    """Fail on any use of the tracker that rules 1 and 2 do not remove."""
    for node in walk_kept(module.tree, plan.removed()):
        if isinstance(node, ast.Name) and node.id == TRACKER:
            raise PlanError(f"{module.where(node)}: {TRACKER} is used in a way this codemod does not rewrite")


def matching_param(call: ast.Call, argument: ast.expr | ast.keyword, function: Function) -> ast.arg | None:
    """The parameter of ``function`` that receives ``argument`` in ``call``, or None when it cannot be told."""
    params = [*function.args.posonlyargs, *function.args.args]
    if isinstance(argument, ast.keyword):
        return next((param for param in [*params, *function.args.kwonlyargs] if param.arg == argument.arg), None)
    index = next(position for position, item in enumerate(call.args) if item is argument)
    if any(isinstance(item, ast.Starred) for item in call.args[: index + 1]) or index >= len(params):
        return None
    return params[index]


def check_calls_consistent(module: Module, plan: Plan) -> None:
    """Rule 2's bookkeeping, in both directions, so that positional calls stay consistent."""
    definitions: dict[str, list[Function]] = defaultdict(list)
    references: dict[str, list[ast.Name | ast.Attribute]] = defaultdict(list)
    for node in ast.walk(module.tree):
        if isinstance(node, FUNCTIONS):
            definitions[node.name].append(node)
        elif isinstance(node, ast.Name):
            references[node.id].append(node)
        elif isinstance(node, ast.Attribute):
            references[node.attr].append(node)
    check_arguments_reach_params(module, plan, definitions)
    check_losers_always_called(module, plan, definitions, references)


def check_arguments_reach_params(module: Module, plan: Plan, definitions: dict[str, list[Function]]) -> None:
    """A call that loses a tracker argument must call a function of this module that loses the matching
    parameter."""
    params = {id(param) for param in plan.params}
    for argument in plan.arguments:
        call = cast(ast.Call, module.parent(argument))  # rule 2 takes arguments from calls only
        callees = definitions.get(call.func.id, []) if isinstance(call.func, ast.Name) else []
        if len(callees) != 1 or id(matching_param(call, argument, callees[0])) not in params:
            raise PlanError(f"{module.where(call)}: cannot tell which parameter receives {TRACKER} in this call")


def check_losers_always_called(
    module: Module,
    plan: Plan,
    definitions: dict[str, list[Function]],
    references: dict[str, list[ast.Name | ast.Attribute]],
) -> None:
    """Every use of a function that loses a parameter must be a call that loses the matching argument."""
    arguments = {id(argument) for argument in plan.arguments}
    losers: dict[int, tuple[Function, list[ast.arg]]] = {}
    for param in plan.params:
        function = cast(Function, module.parent(module.parent(param)))  # tracker_params refuses a lambda's
        losers.setdefault(id(function), (function, []))[1].append(param)
    for function, lost in losers.values():
        for reference in references.get(function.name, []):
            call = module.parents.get(id(reference))
            passed = set()
            if isinstance(call, ast.Call) and call.func is reference and len(definitions[function.name]) == 1:
                items: list[ast.expr | ast.keyword] = [*call.args, *call.keywords]
                passed = {id(matching_param(call, item, function)) for item in items if id(item) in arguments}
            if any(id(param) not in passed for param in lost):
                raise PlanError(f"{module.where(reference)}: {function.name} is used without passing {TRACKER}")


def own_statements(function: Function) -> Iterator[ast.stmt]:
    """The statements of a function's own scope: its body and the bodies of its compound statements, without
    the bodies of nested functions and classes."""
    pending = list(function.body)
    while pending:
        statement = pending.pop()
        yield statement
        if not isinstance(statement, SCOPES):
            pending.extend(nested_statements(statement))


def nested_statements(node: ast.AST) -> Iterator[ast.stmt]:
    """The statements directly inside a compound statement, through its except handlers and match cases."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.stmt):
            yield child
        elif isinstance(child, (ast.excepthandler, ast.match_case)):
            yield from nested_statements(child)


def own_nodes(function: Function) -> Iterator[ast.AST]:
    """Every node of a function's own scope: its body, without the insides of nested functions, classes and
    lambdas (a nested definition itself is included, since it binds its name here)."""
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, (*SCOPES, ast.Lambda)):
            pending.extend(ast.iter_child_nodes(node))


def as_assignment(statement: ast.stmt) -> Assignment | None:
    """The statement as an assignment of plain names, or None when it is not one."""
    if isinstance(statement, ast.AugAssign):
        target = statement.target
        return Assignment(statement, frozenset({target.id}), statement.value) if isinstance(target, ast.Name) else None
    targets: list[ast.expr]
    if isinstance(statement, ast.Assign):
        targets, value = statement.targets, statement.value
    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
        targets, value = [statement.target], statement.value
    else:
        return None
    names = plain_names(targets)
    return None if names is None else Assignment(statement, names, value)


def plain_names(targets: list[ast.expr]) -> frozenset[str] | None:
    """The names that assignment targets bind when each is a plain name or a tuple or list of them, else None."""
    names: set[str] = set()
    for target in targets:
        for element in target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]:
            if not isinstance(element, ast.Name):
                return None
            names.add(element.id)
    return frozenset(names)


def declared_outside(function: Function) -> set[str]:
    """The names a ``global`` or ``nonlocal`` statement declares anywhere in the function."""
    return {name for node in ast.walk(function) if isinstance(node, (ast.Global, ast.Nonlocal)) for name in node.names}


def introspects_scope(function: Function) -> bool:
    """Whether the function may read its locals by name (``locals()``, ``eval`` and the like)."""
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in SCOPE_INTROSPECTION
        for node in ast.walk(function)
    )


def plan_dead_assignments(module: Module, plan: Plan) -> None:
    """Rules 3 and 4, to a fixed point over the whole module: an assignment nothing reads is settled when the plan
    made it dead, or when it is timing that was dead already."""
    functions = [node for node in ast.walk(module.tree) if isinstance(node, FUNCTIONS) and not introspects_scope(node)]
    read_before = {id(function): names_read(function, set()) for function in functions}
    progress = True
    while progress:
        progress = False
        removed = plan.removed()
        decided = removed | {id(assignment.statement) for assignment in plan.unwrapped}
        for function in functions:
            read_now = names_read(function, removed) | declared_outside(function)
            for statement in own_statements(function):
                assignment = as_assignment(statement)
                if assignment is None or id(statement) in decided or assignment.names & read_now:
                    continue
                if assignment.names <= read_before[id(function)] or is_dead_timing(module, assignment):
                    settle_dead_assignment(module, function, assignment, plan)
                    progress = True


def is_dead_timing(module: Module, assignment: Assignment) -> bool:
    """Whether an assignment is timing: a value free of side effects that calls one of the ``CLOCKS``."""
    return is_pure(assignment.value, module) and any(is_clock_call(node, module) for node in ast.walk(assignment.value))


def settle_dead_assignment(module: Module, function: Function, assignment: Assignment, plan: Plan) -> None:
    """Rules 3 and 4 for an assignment that nothing reads: remove it, keep its call, or stop the run."""
    statement = assignment.statement
    if isinstance(statement, ast.AugAssign):
        check_augmented_removable(module, function, statement, assignment)
        plan.statements.append(statement)
    elif is_pure(assignment.value, module):
        plan.statements.append(statement)
    elif is_call(assignment.value):
        plan.unwrapped.append(assignment)
    else:
        raise PlanError(
            f"{module.where(statement)}: nothing reads {', '.join(sorted(assignment.names))} now, and its value "
            f"`{describe(assignment.value)}` is neither a call nor free of side effects; edit it by hand"
        )


def check_augmented_removable(
    module: Module, function: Function, statement: ast.AugAssign, assignment: Assignment
) -> None:
    """Rule 4 for an augmented assignment: its value must be free of side effects, and every other binding of the
    name must assign a constant, so that the in-place operation cannot change an object another name holds."""
    (name,) = assignment.names
    part = impure_part(assignment.value, module)
    if part is not None:
        raise PlanError(
            f"{module.where(statement)}: nothing reads {name} now, but its augmented assignment computes "
            f"`{describe(part)}`, which may have a side effect; edit it by hand"
        )
    params = function.args
    unsafe = [
        param.lineno
        for param in (*params.posonlyargs, *params.args, *params.kwonlyargs, params.vararg, params.kwarg)
        if param is not None and param.arg == name
    ]
    unsafe += [line for node in own_nodes(function) if (line := unsafe_binding(module, node, name)) is not None]
    if unsafe:
        raise PlanError(
            f"{module.where(statement)}: nothing reads {name} now, but its augmented assignment may change an "
            f"object that its binding at line {min(unsafe)} shares; edit it by hand"
        )


def unsafe_binding(module: Module, node: ast.AST, name: str) -> int | None:
    """The line where ``node`` binds ``name`` other than by an augmented assignment or a plain assignment of a
    constant, or None."""
    if not isinstance(node, ast.Name):
        binders = (ast.Import, ast.ImportFrom, *SCOPES, ast.ExceptHandler, ast.MatchAs, ast.MatchStar, ast.MatchMapping)
        return node.lineno if isinstance(node, binders) and name in bindings_names(node) else None
    if node.id != name or isinstance(node.ctx, ast.Load):
        return None
    statement = module.parent(node)
    return None if isinstance(statement, ast.AugAssign) or is_constant_assignment(statement, node) else node.lineno


def is_constant_assignment(statement: ast.AST, target: ast.Name) -> bool:
    """Whether ``statement`` assigns a constant to ``target`` alone."""
    if isinstance(statement, ast.Assign):
        return statement.targets == [target] and isinstance(statement.value, ast.Constant)
    return (
        isinstance(statement, ast.AnnAssign)
        and statement.target is target
        and isinstance(statement.value, ast.Constant)
    )


def bindings_names(node: ast.AST) -> set[str]:
    """The names ``node`` binds, by ``bindings_of``."""
    return {name for name, _ in bindings_of(node)}


def enclosing_scope(module: Module, node: ast.AST) -> ast.AST:
    """The function, class or module whose scope ``node`` is in."""
    scope = module.parent(node)
    while not isinstance(scope, (*SCOPES, ast.Module)):
        scope = module.parent(scope)
    return scope


def parameter_names(tree: ast.Module) -> set[str]:
    """The names of every parameter of every function and lambda in the module."""
    return {node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)}


def unused_imports(module: Module, removed: set[int]) -> list[ast.alias]:
    """The imported names that nothing reads in the scope of their import, outside the removed subtrees. A name
    that is also a parameter name in the module counts as read: pytest resolves a fixture through it."""
    parameters = parameter_names(module.tree)
    read: dict[int, set[str]] = {}
    unused: list[ast.alias] = []
    for node in walk_kept(module.tree, removed):
        if isinstance(node, ast.Import) or (isinstance(node, ast.ImportFrom) and node.module != "__future__"):
            scope = enclosing_scope(module, node)
            if id(scope) not in read:
                read[id(scope)] = names_read(scope, removed) | parameters
            unused.extend(
                alias for alias in node.names if alias.name != "*" and bound_name(alias) not in read[id(scope)]
            )
    return sorted(unused, key=lambda alias: (alias.lineno, alias.col_offset))


def plan_imports(module: Module, plan: Plan) -> list[ast.alias]:
    """Rule 6: remove the imports the plan leaves unused. Return those that were unused already."""
    before = unused_imports(module, set())
    already = {id(alias) for alias in before}
    newly: dict[int, list[ast.alias]] = defaultdict(list)
    for alias in unused_imports(module, plan.removed()):
        if id(alias) not in already:
            newly[id(module.parent(alias))].append(alias)
    for aliases in newly.values():
        statement = cast(ast.Import | ast.ImportFrom, module.parent(aliases[0]))
        if len(aliases) == len(statement.names):
            plan.statements.append(statement)
        else:
            plan.aliases.extend(aliases)
    return before


def check_no_empty_block(module: Module, plan: Plan) -> None:
    """Fail when the plan would remove every statement of a block."""
    removed = {id(statement) for statement in plan.statements}
    for statement in plan.statements:
        if all(id(sibling) in removed for sibling in module.blocks[id(statement)]):
            raise PlanError(f"{module.where(statement)}: the rewrite would leave this block with no statement")


# ---------------------------------------------------------------------------------------------------------------
# Rewriting: the plan as text edits
# ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rewrite:
    """The edited text of one module and the comments the edits removed or kept."""

    text: str
    removed_comments: list[str]
    kept_comments: list[str]


class Rewriter:
    """Turn a plan into text edits: whole lines for statements, ranges for parameters, arguments, imported names
    and the targets of unwrapped assignments."""

    def __init__(self, module: Module, plan: Plan) -> None:
        self.module = module
        self.source = module.source
        self.plan = plan
        self.removed_statements = {id(statement) for statement in plan.statements}
        self.lines_out: set[int] = set()
        self.spans: list[tuple[Pos, Pos]] = []
        self.removed_comments: list[str] = []
        self.kept_comments: list[str] = []

    def run(self) -> Rewrite:
        """Plan every edit, then cut them out of the text."""
        statements = sorted(self.plan.statements, key=lambda statement: statement.lineno)
        for statement in statements:
            self.delete_statement(statement)
        for statement in statements:
            self.settle_comment_above(statement)
        for statement in statements:
            self.settle_blank_lines(statement)
        for node in itertools.chain(self.plan.params, self.plan.arguments, self.plan.aliases):
            self.delete_element(node)
        for assignment in self.plan.unwrapped:
            self.unwrap(assignment)
        return Rewrite(self.apply(), sorted(self.removed_comments), sorted(self.kept_comments))

    def note_comments(self, start: Pos, end: Pos, into: list[str]) -> None:
        """Record the comments in ``[start, end)`` as ``file:line: text``."""
        into.extend(
            f"{self.source.where(token.start[0])}: {token.string}" for token in self.source.comments_in(start, end)
        )

    def delete_lines(self, first: int, last: int) -> None:
        """Delete lines ``first`` to ``last``, recording the comments on them."""
        self.lines_out.update(range(first, last + 1))
        self.note_comments((first, 0), (last + 1, 0), self.removed_comments)

    def delete_span(self, start: Pos, end: Pos) -> None:
        """Delete the text in ``[start, end)``, which must hold no comment."""
        if self.source.comments_in(start, end):
            raise PlanError(f"{self.source.where(start[0])}: an edit would delete a comment inside a line")
        self.spans.append((start, end))

    def delete_statement(self, statement: ast.stmt) -> None:
        """Delete the lines of a statement, which it must not share with other code."""
        source = self.source
        start, end = source.start(statement), source.end(statement)
        following = source.tokens[source.code_at_end[end] + 1]
        if following.type == tokenize.COMMENT:
            following = source.tokens[source.code_at_end[end] + 2]
        if source.lines[start[0] - 1][: start[1]].strip() or following.type != tokenize.NEWLINE:
            raise PlanError(f"{source.where(start[0])}: the statement shares a line with other code")
        self.delete_lines(start[0], end[0])

    def kept_line(self, line: int, step: int) -> int | None:
        """The nearest line before (``step`` -1) or after (+1) ``line`` that is not deleted, or None."""
        line += step
        while 1 <= line <= len(self.source.lines):
            if line not in self.lines_out:
                return line
            line += step
        return None

    def kept_siblings(self, statement: ast.stmt) -> tuple[bool, bool]:
        """Whether statements that stay come before and after ``statement`` in its block."""
        block = self.module.blocks[id(statement)]
        index = next(position for position, sibling in enumerate(block) if sibling is statement)
        kept = [id(sibling) not in self.removed_statements for sibling in block]
        return any(kept[:index]), any(kept[index + 1 :])

    def settle_comment_above(self, statement: ast.stmt) -> None:
        """Rule 7: delete the comment block directly above a removed statement when, once the removed lines are
        gone, it heads nothing (a blank line, a dedent or the end of the file follows it)."""
        source = self.source
        indent = source.indent(statement.lineno)
        block = []
        line = statement.lineno - 1
        while line in source.comment_lines and source.indent(line) == indent:
            block.append(line)
            line -= 1
        if not block:
            return
        following = self.kept_line(statement.end_lineno, +1)  # type: ignore[arg-type]  # set by ast.parse
        heads_nothing = following is None or source.is_blank(following) or source.indent(following) < indent
        if heads_nothing:
            self.delete_lines(min(block), max(block))
        else:
            self.note_comments((min(block), 0), (max(block) + 1, 0), self.kept_comments)

    def settle_blank_lines(self, statement: ast.stmt) -> None:
        """Where a removed statement was a paragraph of its own, keep one separation: delete the blank lines
        below it, or the ones above it when it ended its block."""
        source = self.source
        above = self.kept_line(statement.lineno, -1)
        below = self.kept_line(statement.end_lineno, +1)  # type: ignore[arg-type]  # set by ast.parse
        before, after = self.kept_siblings(statement)
        header_above = above is not None and not before and above not in source.comment_lines
        if not (above is None or source.is_blank(above) or header_above):
            return
        if after:
            if below is not None and source.is_blank(below):
                self.delete_blank_run(below, +1)
            return
        block_goes_on = below in source.comment_lines and source.indent(below) >= source.indent(statement.lineno)
        if not block_goes_on and above is not None and source.is_blank(above):
            self.delete_blank_run(above, -1)

    def delete_blank_run(self, line: int, step: int) -> None:
        """Delete the blank lines from ``line`` on, in the direction of ``step``, across deleted lines."""
        while 1 <= line <= len(self.source.lines) and (line in self.lines_out or self.source.is_blank(line)):
            self.lines_out.add(line)
            line += step

    def delete_element(self, node: ast.arg | ast.expr | ast.keyword | ast.alias) -> None:
        """Delete one element of a comma-separated list (a parameter, an argument or an imported name) with the
        comma that separates it from its neighbours. An element alone on its line goes with its line."""
        source = self.source
        start, end = source.start(node), source.end(node)
        before = source.next_code_token(source.code_at_start[start], -1)
        after = source.next_code_token(source.code_at_end[end], +1)
        if after.string != ",":
            self.delete_span(before.start if before.string == "," else start, end)
            return
        beyond = source.tokens[source.code_at_start[after.start] + 1]
        if beyond.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT):
            self.delete_span(start, beyond.start)
        elif not source.lines[start[0] - 1][: start[1]].strip():
            self.delete_lines(start[0], after.end[0])
        else:
            self.delete_span(before.end if before.string == "," else start, after.end)

    def unwrap(self, assignment: Assignment) -> None:
        """Rule 4: delete an assignment's targets and its last '=', keeping the value as an expression."""
        source = self.source
        start, value = source.start(assignment.statement), source.start(assignment.value)
        index = source.code_at_start[start]
        equals = []
        while source.tokens[index].start < value:
            if source.tokens[index].exact_type == tokenize.EQUAL:
                equals.append(index)
            index += 1
        self.delete_span(start, source.next_code_token(equals[-1], +1).start)

    def apply(self) -> str:
        """The text with every deleted line and span cut out."""
        source = self.source
        cuts = [(source.line_starts[line - 1], source.line_starts[line]) for line in self.lines_out]
        cuts += [(source.offset(start), source.offset(end)) for start, end in self.spans]
        pieces, cursor = [], 0
        for start, end in sorted(cuts, key=lambda cut: (cut[0], -cut[1])):
            if start < cursor:
                if end > cursor:
                    raise PlanError(f"{source.rel}: two edits overlap")
                continue
            pieces.append(source.text[cursor:start])
            cursor = end
        pieces.append(source.text[cursor:])
        return "".join(pieces)


# ---------------------------------------------------------------------------------------------------------------
# Self-check
# ---------------------------------------------------------------------------------------------------------------


def planned_tree(node: ast.AST, plan: Plan) -> ast.AST:
    """A copy of the tree with the plan applied in memory: removed nodes dropped from their lists, unwrapped
    assignments replaced by an expression statement of their value."""
    removed = plan.removed()
    unwrapped = {id(assignment.statement): assignment.value for assignment in plan.unwrapped}

    def copy(current: ast.AST) -> ast.AST:
        if id(current) in unwrapped:
            return ast.Expr(value=cast(ast.expr, copy(unwrapped[id(current)])))
        fields = {}
        for name, value in ast.iter_fields(current):
            if isinstance(value, list):
                value = [copy(item) if isinstance(item, ast.AST) else item for item in value if id(item) not in removed]
            elif isinstance(value, ast.AST):
                value = copy(value)
            fields[name] = value
        return type(current)(**fields)

    return copy(node)


def logical_lines(text: str) -> list[range]:
    """The 0-based line ranges of the logical lines of ``text`` (a bracketed statement head counts as one)."""
    spans: list[range] = []
    first = None
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in LAYOUT_TOKENS - {tokenize.NEWLINE}:
            continue
        first = token.start[0] if first is None else first
        if token.type == tokenize.NEWLINE:
            spans.append(range(first - 1, token.start[0]))
            first = None
    return spans


def edited_lines(original: str, edited: str) -> set[int]:
    """The 0-based lines of ``edited`` inside the logical lines that the edits touched (an edit that removed
    lines touches the lines on both sides of the gap)."""
    touched: set[int] = set()
    matcher = difflib.SequenceMatcher(None, split_lines(original), split_lines(edited), autojunk=False)
    for tag, _, _, first, last in matcher.get_opcodes():
        if tag != "equal":
            touched.update(range(first, last) if last > first else (first - 1, first))
    return {line for span in logical_lines(edited) if touched.intersection(span) for line in span}


def check_black_confined(rel: str, original: str, edited: str, formatted: str) -> None:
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
            raise SelfCheckError(f"{rel}:{first + 1}: Black reformatted code the edits did not touch")


def is_black_clean(rel: str, text: str) -> bool:
    """Whether Black, with the repository's options, leaves ``text`` as it is; fail when Black cannot parse it."""
    try:
        return black.format_str(text, mode=BLACK_MODE) == text
    except black.InvalidInput as error:
        raise PlanError(f"{rel}: Black cannot parse this file: {error}") from None


def check_rewrite(rel: str, text: str, expected: str) -> None:
    """The self-check: fail unless ``text`` parses to exactly the planned tree and gives a second run nothing to
    change."""
    try:
        actual = ast.dump(ast.parse(text), indent=1)
    except SyntaxError as error:
        raise SelfCheckError(f"{rel}: the rewritten text does not parse: {error}") from error
    if actual != expected:
        diff = difflib.unified_diff(split_lines(expected), split_lines(actual), "planned tree", "rewritten tree")
        raise SelfCheckError(
            f"{rel}: the rewritten tree is not the planned one:\n"
            + "".join(itertools.islice(diff, SELF_CHECK_DIFF_LINES))
        )
    if plan_module(Module.parse(rel, text))[0]:
        raise SelfCheckError(f"{rel}: a second run would change the file again")


def check_no_mention(rel: str, text: str) -> None:
    """Stop the run when ``text`` still mentions the tracker as a whole word anywhere but as the name of a function
    definition (the fixture itself, which the hand edit deletes)."""
    tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    definitions = {
        token.start
        for previous, token in itertools.pairwise(tokens)
        if previous.string == "def" and token.string == TRACKER
    }
    lines = []
    for match in MENTION.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        position = (text.count("\n", 0, match.start()) + 1, match.start() - line_start)
        if position not in definitions:
            lines.append(position[0])
    if lines:
        raise PlanError(
            f"{rel}:{lines[0]}: {TRACKER} is still mentioned on line(s) {', '.join(map(str, sorted(set(lines))))}, "
            "by a fixture request by name, a string or a comment; edit it by hand"
        )


# ---------------------------------------------------------------------------------------------------------------
# One file, start to finish
# ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FileResult:
    """A changed file: its old and new text, and what the summary reports about it."""

    rel: str
    old: str
    new: str
    formatted: bool
    counts: tuple[int, ...]
    removed_comments: list[str]
    kept_comments: list[str]
    timing_sites: list[str]
    already_unused: list[str]

    def matcher(self) -> difflib.SequenceMatcher[str]:
        """A line matcher of the change. difflib's junk heuristic is off: it misaligns the many identical blank
        and bracket lines of a long file, which makes unchanged lines look removed and added again."""
        return difflib.SequenceMatcher(None, split_lines(self.old), split_lines(self.new), autojunk=False)

    def line_counts(self) -> tuple[int, int]:
        """The numbers of lines the change removes and adds, as its unified diff counts them."""
        removed = added = 0
        for tag, first, last, new_first, new_last in self.matcher().get_opcodes():
            if tag != "equal":
                removed += last - first
                added += new_last - new_first
        return removed, added

    def diff(self) -> Iterator[str]:
        """The unified diff of the change, with three lines of context."""
        old, new = split_lines(self.old), split_lines(self.new)
        yield f"--- a/{self.rel}\n+++ b/{self.rel}\n"
        for group in self.matcher().get_grouped_opcodes(3):
            (_, first, _, new_first, _), (_, _, last, _, new_last) = group[0], group[-1]
            yield f"@@ -{hunk_range(first, last)} +{hunk_range(new_first, new_last)} @@\n"
            for tag, start, stop, new_start, new_stop in group:
                if tag == "equal":
                    yield from (f" {line}" for line in old[start:stop])
                else:
                    yield from (f"-{line}" for line in old[start:stop])
                    yield from (f"+{line}" for line in new[new_start:new_stop])


def hunk_range(start: int, stop: int) -> str:
    """A unified-diff range of the 0-based lines ``[start, stop)``: 1-based start and length, where an empty
    range names the line before it."""
    length = stop - start
    return f"{start + 1 if length else start},{length}"


def plan_counts(plan: Plan) -> tuple[int, ...]:
    """How many of each kind of deletion a plan makes, in the order of ``COUNT_COLUMNS``."""
    imports = [statement for statement in plan.statements if isinstance(statement, (ast.Import, ast.ImportFrom))]
    return (
        len(plan.params),
        len(plan.arguments),
        sum(isinstance(statement, ast.Expr) for statement in plan.statements),
        sum(isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)) for statement in plan.statements),
        len(plan.unwrapped),
        sum(len(statement.names) for statement in imports) + len(plan.aliases),
    )


def timing_sites(module: Module, plan: Plan) -> list[str]:
    """Rule 5: the clock calls the plan keeps, as ``file:line: source line``."""
    lines = {node.lineno for node in walk_kept(module.tree, plan.removed()) if is_clock_call(node, module)}
    return [f"{module.source.where(line)}: {module.source.lines[line - 1].strip()}" for line in sorted(lines)]


def checked_text(rel: str, old: str, edited: str, expected: str) -> tuple[str, bool]:
    """The new text of a file and whether Black formatted it, after the self-checks: the edited text must parse to
    the planned tree, so must the formatted one, Black must stay within the edits, and no mention may remain."""
    check_rewrite(rel, edited, expected)
    formatted = is_black_clean(rel, old)
    new = black.format_str(edited, mode=BLACK_MODE) if formatted else edited
    if formatted:
        check_rewrite(rel, new, expected)
        check_black_confined(rel, old, edited, new)
    check_no_mention(rel, new)
    return new, formatted


def process(path: Path, root: Path) -> FileResult | None:
    """Plan, rewrite, format and self-check one file. Return None when it does not change."""
    rel = path.relative_to(root).as_posix()
    try:
        old = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise PlanError(f"{rel}: is not UTF-8 ({error.reason} at byte {error.start})") from None
    module = Module.parse(rel, old)
    plan, already_unused = plan_module(module)
    if not plan:
        check_no_mention(rel, old)
        return None
    if "\r" in old:
        raise PlanError(f"{rel}: has carriage returns, which this codemod does not keep byte-identical")
    rewrite = Rewriter(module, plan).run()
    new, formatted = checked_text(rel, old, rewrite.text, ast.dump(planned_tree(module.tree, plan), indent=1))
    return FileResult(
        rel=rel,
        old=old,
        new=new,
        formatted=formatted,
        counts=plan_counts(plan),
        removed_comments=rewrite.removed_comments,
        kept_comments=rewrite.kept_comments,
        timing_sites=timing_sites(module, plan),
        already_unused=[f"{module.source.where(alias.lineno)}: {bound_name(alias)}" for alias in already_unused],
    )


# ---------------------------------------------------------------------------------------------------------------
# A run over ROOT
# ---------------------------------------------------------------------------------------------------------------


def own_folder_under(root: Path) -> Path | None:
    """This codemod's folder when it lies strictly under ``root``, as it does once installed in tools/migrate."""
    return OWN_FOLDER if OWN_FOLDER != root and OWN_FOLDER.is_relative_to(root) else None


def python_files(root: Path) -> list[Path]:
    """Every .py file under ``root`` outside ``SKIPPED_DIRECTORIES`` and this codemod's folder, in sorted order."""
    own = own_folder_under(root)
    return sorted(
        path
        for path in root.rglob("*.py")
        if not SKIPPED_DIRECTORIES.intersection(path.relative_to(root).parts)
        and not (own is not None and path.is_relative_to(own))
    )


def summary(results: Sequence[FileResult], scanned: int, written: bool) -> list[str]:
    """The summary printed after a run, one line per entry: the table of counts, then the listed sites."""
    return [*count_table(results, scanned, written), *listed_sites(results)]


def count_table(results: Sequence[FileResult], scanned: int, written: bool) -> list[str]:
    """The summary's headline and its table of counts per changed file."""
    columns = ["removed", "added", *COUNT_COLUMNS]
    rows = [(result.rel, [*result.line_counts(), *result.counts]) for result in results]
    totals = [sum(values[index] for _, values in rows) for index in range(len(columns))]
    width = max([len("total"), *(len(rel) for rel, _ in rows)])
    verb = "changed" if written else "would change"
    out = [
        f"strip_perf: {len(results)} of {scanned} files {verb}: {totals[0]} lines removed, {totals[1]} added",
        "",
        f"{'file':<{width}}  " + "  ".join(f"{name:>9}" for name in columns),
    ]
    out += [f"{rel:<{width}}  " + "  ".join(f"{value:>9}" for value in values) for rel, values in rows]
    return out + [f"{'total':<{width}}  " + "  ".join(f"{value:>9}" for value in totals), f"({COUNT_LEGEND})"]


def listed_sites(results: Sequence[FileResult]) -> list[str]:
    """The summary's lists: clock calls kept, comments removed and kept, imports already unused, and the changed
    files left unformatted."""
    out: list[str] = []
    sections = [
        (
            "Clock calls left in changed files (rule 5: something other than the removed code reads them)",
            "timing_sites",
        ),
        ("Removed comments", "removed_comments"),
        ("Comments directly above removed code, kept (they head code that stays)", "kept_comments"),
        ("Imports that were unused before the change, left in place (rule 6)", "already_unused"),
    ]
    for title, attribute in sections:
        entries = [entry for result in results for entry in getattr(result, attribute)]
        out += ["", f"{title}: {len(entries)}", *(f"  {entry}" for entry in entries)]
    unformatted = [result.rel for result in results if not result.formatted]
    out += ["", f"Changed files left as edited (not Black-clean before): {len(unformatted)}"]
    out += [f"  {rel}" for rel in unformatted]
    return out


def run(root: Path, write: bool) -> int:
    """Plan and check every file under ``root``; print the diffs (dry run) and the summary; write when asked and
    when nothing failed. Return the exit status."""
    files = python_files(root)
    try:
        results = [result for path in files if (result := process(path, root)) is not None]
    except (PlanError, SelfCheckError) as error:
        print(f"strip_perf: {error}\nstrip_perf: nothing was written", file=sys.stderr)
        return 2
    if not write:
        for result in results:
            sys.stdout.writelines(result.diff())
    print("\n".join(summary(results, len(files), write)))
    if write:
        for result in results:
            (root / result.rel).write_bytes(result.new.encode("utf-8"))
        return 0
    return 1 if results else 0


def dirty_tree(root: Path) -> str | None:
    """Why ``--write`` must not run on ``root``, or None. git must report no unstaged change and no untracked file
    under ``root`` outside this codemod's own folder, so that ``git diff`` shows exactly this run's edits; staged
    changes are fine."""
    pathspec = ["."]
    own = own_folder_under(root)
    if own is not None:
        pathspec.append(f":(exclude){own.relative_to(root).as_posix()}")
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

GIT_PROBE = 'def test_g(decidb_cli, perf_tracker):\n    perf_tracker.record("g", 0.0)\n    assert decidb_cli\n'
GIT_PROBE_AFTER = "def test_g(decidb_cli):\n    assert decidb_cli\n"


def captured(function: Callable[..., int], *arguments: object) -> tuple[int, str, str]:
    """Call ``function`` with its output captured; return its exit status, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = function(*arguments)
    return status, out.getvalue(), err.getvalue()


def materialize(case: Path, root: Path) -> dict[str, bytes]:
    """Copy a probe's input files into ``root``, ``X.before`` as ``X``; return each file's bytes by name."""
    files = {}
    for path in sorted(case.iterdir()):
        if path.name == "expect.json" or path.suffix == ".after":
            continue
        name = path.name.removesuffix(".before")
        files[name] = path.read_bytes()
        (root / name).write_bytes(files[name])
    return files


def missing_text(output: str, expected: Sequence[str], stream: str) -> str | None:
    """The first expected text that ``output`` lacks, as a problem, or None."""
    absent = next((text for text in expected if text not in output), None)
    return None if absent is None else f"{stream} lacks {absent!r}; it was:\n{output}"


def probe_problem(case: Path) -> str | None:
    """Run one probe folder and compare with its expectation; return what went wrong, or None."""
    expect = json.loads((case / "expect.json").read_text())
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        files = materialize(case, root)
        status, out, err = captured(run, root, False)
        if status != expect["exit"]:
            return f"dry run exited {status}, expected {expect['exit']}:\n{err or out}"
        problem = missing_text(out, expect.get("stdout", []), "stdout") or missing_text(
            err, expect.get("stderr", []), "stderr"
        )
        if problem:
            return problem
        if status == 1:
            problem = written_problem(case, root, files)
        unchanged = {name for name in files if not (case / f"{name}.after").exists()}
        changed = sorted(name for name in unchanged if (root / name).read_bytes() != files[name])
        return problem or (f"files changed that should not: {', '.join(changed)}" if changed else None)


def written_problem(case: Path, root: Path, files: dict[str, bytes]) -> str | None:
    """After a dry run with changes: --write must give every ``X.after``, and a second run nothing to do."""
    status, out, err = captured(run, root, True)
    if status != 0:
        return f"--write exited {status}:\n{err or out}"
    for name in files:
        after = case / f"{name}.after"
        if after.exists() and (root / name).read_bytes() != after.read_bytes():
            return f"{name} differs from {after.name}:\n{(root / name).read_text()}"
    status, out, err = captured(run, root, False)
    return None if status == 0 else f"a second run exited {status}:\n{err or out}"


def carriage_return_problem() -> str | None:
    """A file with carriage returns that the plan would change must stop the run."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        (root / "test_g.py").write_bytes(GIT_PROBE.replace("\n", "\r\n").encode())
        status, out, err = captured(run, root, False)
        if status == 2 and "test_g.py: has carriage returns" in err:
            return None
        return f"expected exit 2 for carriage returns, got {status}:\n{err or out}"


def git(root: Path, *arguments: str) -> None:
    """Run git in ``root`` with no user or system configuration, failing loudly."""
    configuration = ["-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *configuration, *arguments], cwd=root, check=True, capture_output=True, env=git_env())


def git_env() -> dict[str, str]:
    """The environment of the self-test's git commands: no user or system configuration."""
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def committed_repository(folder: Path, root: Path) -> None:
    """Make ``folder`` a git repository whose one commit holds ``root``/test_g.py with ``GIT_PROBE``."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "test_g.py").write_text(GIT_PROBE)
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "probe")


def dirty_tree_problem() -> str | None:
    """--write must refuse a tree with an untracked file and write nothing."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        committed_repository(root, root)
        (root / "notes.txt").write_text("untracked\n")
        status, out, err = captured(main, [str(root), "--write"])
        if status != 2 or "staged or committed" not in err:
            return f"expected exit 2 for an untracked file, got {status}:\n{err or out}"
        return None if (root / "test_g.py").read_text() == GIT_PROBE else "a dirty tree was written"


def staged_tree_problem() -> str | None:
    """--write must accept a tree whose only change is staged, as an earlier step leaves it, and rewrite it."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        committed_repository(root, root)
        (root / "notes.txt").write_text("staged\n")
        git(root, "add", "notes.txt")
        status, out, err = captured(main, [str(root), "--write"])
        if status != 0:
            return f"expected exit 0 with a staged change, got {status}:\n{err or out}"
        return None if (root / "test_g.py").read_text() == GIT_PROBE_AFTER else "test_g.py was not rewritten"


def installed_problem() -> str | None:
    """Run from ROOT/tools/migrate as an untracked file, beside an untracked test that uses the tracker, the
    codemod must skip its own folder, in the scan and in the clean-tree check, and rewrite the rest."""
    with tempfile.TemporaryDirectory() as temporary:
        repository = Path(temporary).resolve()
        root = repository / "test" / "decide"
        committed_repository(repository, root)
        installed = root / "tools" / "migrate" / Path(__file__).name
        installed.parent.mkdir(parents=True)
        shutil.copyfile(__file__, installed)
        (installed.parent / "test_in_own_folder.py").write_text(GIT_PROBE)
        command = [sys.executable, "-B", str(installed), str(root), "--write"]
        completed = subprocess.run(command, capture_output=True, text=True, check=False, env=git_env())
        if completed.returncode != 0:
            return f"the installed copy exited {completed.returncode}:\n{completed.stderr or completed.stdout}"
        if (root / "test_g.py").read_text() != GIT_PROBE_AFTER:
            return f"test_g.py was not rewritten as expected:\n{(root / 'test_g.py').read_text()}"
        return None if "1 of 1 files changed" in completed.stdout else f"unexpected scan:\n{completed.stdout}"


def self_test(folder: Path) -> int:
    """Run every probe in ``folder``, the carriage-return check and the three git checks; print one line each;
    return 0 when all pass."""
    if not folder.is_dir():
        print(f"strip_perf: the probe folder {folder} does not exist", file=sys.stderr)
        return 1
    checks: list[tuple[str, Callable[[], str | None]]] = [
        (case.name, functools.partial(probe_problem, case)) for case in sorted(folder.iterdir()) if case.is_dir()
    ]
    checks += [("carriage returns stop the run", carriage_return_problem)]
    checks += [("git: --write refuses an untracked file", dirty_tree_problem)]
    checks += [("git: --write accepts a staged change", staged_tree_problem)]
    checks += [("git: run from ROOT/tools/migrate", installed_problem)]
    failed = 0
    for name, check in checks:
        problem = check()
        failed += problem is not None
        print(f"ok    {name}" if problem is None else f"FAIL  {name}: {problem}")
    print(f"strip_perf self-test: {len(checks) - failed} of {len(checks)} passed")
    return 1 if failed else 0


# ---------------------------------------------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------------------------------------------


def parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    """Read the command line: ROOT and --write, or --self-test."""
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], epilog="See the module docstring for the rules and the self-check."
    )
    parser.add_argument("root", type=Path, nargs="?", help="a test/decide folder")
    parser.add_argument("--write", action="store_true", help="rewrite the files (default: dry run)")
    parser.add_argument(
        "--self-test",
        type=Path,
        nargs="?",
        const=OWN_FOLDER / "probes" / "strip_perf",
        metavar="DIR",
        help="run the probes in DIR (default: probes/strip_perf beside this file)",
    )
    arguments = parser.parse_args(argv)
    if arguments.self_test is not None and (arguments.root is not None or arguments.write):
        parser.error("--self-test takes no ROOT and no --write")
    if arguments.self_test is None and (arguments.root is None or not arguments.root.is_dir()):
        parser.error(f"{arguments.root} is not a folder" if arguments.root else "ROOT is required")
    return arguments


def main(argv: Sequence[str] | None = None) -> int:
    """Run the codemod or its self-test; return the exit status."""
    arguments = parse_arguments(argv)
    if arguments.self_test is not None:
        return self_test(arguments.self_test.resolve())
    root = arguments.root.resolve()
    problem = dirty_tree(root) if arguments.write else None
    if problem is not None:
        print(f"strip_perf: {problem}\nstrip_perf: nothing was written", file=sys.stderr)
        return 2
    return run(root, arguments.write)


if __name__ == "__main__":
    sys.exit(main())
