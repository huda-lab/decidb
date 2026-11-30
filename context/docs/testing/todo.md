# Testing — open work

Open work on the test suites. Coverage that exists is in [coverage.md](coverage.md) and
[scope_suite.md](scope_suite.md). How to work and the checks:
[`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any task in these todo files.

The INT tasks take in the redesign of the Python suite on `origin/Sami-Test`, built from base `42d142acb4`: one
folder per kind of promise under `test/decide/suites/`, a layered `test/decide/testkit/`, an oracle cache keyed by
model content, one answer judge with strict twins, tiers, and self-checking lists. Its own account is
`context/docs/testing/redesign.md` and `design.md` on that branch. Nothing of it is trusted unchecked: INT-2 to INT-7
prove, against its base, that it keeps every test, check, query and branch arm the base has. Work happens on
detached HEADs or a local branch deleted afterwards; only INT-18 pushes, on the owner's word.

## INT-2 — Every base test exists on the branch with its outcome

- **Problem.** The branch relocates 168 test files and deletes some tests; a test lost in the relocation would go
  unnoticed.
- **Change.** Collect `42d142acb4` and `origin/Sami-Test` in the four modes (`test/decide/modes.sh`), translate base
  node ids through `test/decide/tools/rehome_map.json` and the Phase 6 id rule (`F::N` to `F::test_case[N]`), and
  compare ids and outcomes. Each tree is collected by the command its `make decide-test` runs, so a test its default
  run deselects counts as lost, and so does a pass that becomes a skip or an xfail. The map is checked as a claim:
  one-to-one, every target collected, the same parameter count per function. Account for every base id with no
  counterpart: each must be a deletion the branch's
  `redesign.md` names (the 15 kit cases, the scope-oracle comparison tests, the when/var/obj tests restated as cases),
  and each restated test is read beside its case.
- **Done when.** A script in the scratchpad prints zero unaccounted base ids and zero changed outcomes per mode, and
  the list of deletions with their justification is reported.

## INT-3 — Every moved test checks what it checked

- **Problem.** The codemods (`strip_perf`, `strip_markers`, the import rewrites, `p4_*`) edit test bodies; an edit
  beyond their stated scope could weaken an assertion, a tolerance, a query or its data.
- **Change.** An `ast` comparison of each base test function with its counterpart, after normalizing only the
  documented edits: the perf tracker and its readings, the feature labels, import paths, `with_env` to `under(Mode)`,
  the CLI fixture parameter, and a tolerance literal to its named constant of equal value. Every other difference is
  listed and read.
- **Needs.** INT-2 (the id map).
- **Done when.** The comparison script reports no difference outside the normalized edits, or each one listed is read
  and shown to check the same thing.

## INT-4 — The same queries reach DeciDB

- **Problem.** A test can keep its name and assertions yet send DeciDB another query.
- **Change.** Both suites run against one binary built at `42d142acb4`, behind a wrapper at `DECIDB_EXE_PATH` that
  records every invocation and its input before it runs the binary; the log is written outside both harnesses. The
  multisets of queries per mode are compared. The same wrapper serves INT-12.
- **Done when.** The compare exits 0, or each difference is a query of the branch's list of queries known to vary or
  another optimum of the same query, read and shown.

## INT-5 — No branch arm lost

- **Problem.** A deleted or restated test may have been the only one to reach a branch of the product.
- **Change.** `make decide-coverage` on both trees with every DECIDE source instrumented (the source list in the
  branch's `redesign.md` § Gates), then `test/decide/coverage_report.py compare`.
- **Done when.** The compare exits 0 or each lost arm is shown reached by another test.

## INT-6 — The branch's suite catches every planted product bug the base catches

- **Problem.** `compare_solutions`, `judge_rows`, `judge_assignment` and `judge_language` hand their checks to one new
  judge; a fault in it would pass wrong answers in every test while INT-2 to INT-5 still pass.
- **Change.** About 12 single-edit mutants of `src/` (a flipped comparison in a rewrite, an off-by-one Big-M, a
  dropped `when`, a wrong sign on a coefficient, a skipped row check), each built once and run under both suites in
  `auto` mode. Estimate the run before starting it.
  Mutants that return a feasible answer that is wrong or slightly off are preferred over ones that crash.
- **Done when.** For each mutant, every base test that fails has its mapped counterpart fail on the branch; the table
  of mutants and failing tests is reported.

## INT-7 — Independent review of the test kit

- **Problem.** The kit replaces the harness, oracle cache and judges; a wrong cache key returns a stale oracle answer,
  and a plugin that deselects tests shrinks a default run silently.
- **Change.** Two read-only reviewers, given the code and not our conclusions: one on `testkit/judge/` (the adapters
  against the base's judges, `strict.py`, the mutants), one on `testkit/oracle/cache.py` (does the key cover the
  solver version, parameters and settings), `testkit/plugins/tiers.py` and `twins.py` (does a default run collect
  every test), and `testkit/harness/`.
- **Done when.** Each finding is confirmed or refuted against the code and reported.

## INT-8 — Take the branch in or send it back

- **Decision needed.** Whether INT-2 to INT-7 show the branch keeps the base's testing power.
- **Options.** 1. Take it in (INT-9 on). 2. Send the findings to its author for fixes, then rerun the failed checks.
  3. Take it in with named fixes made by us in INT-10.
- **Recommendation.** Set by the evidence of INT-2 to INT-7.

## INT-9 — Merge master into the branch

- **Problem.** `master` has 48 commits since `42d142acb4` that touch 15 test files and add 6 under
  `test/decide/tests/`, a folder the branch does not have.
- **Change.** On a copy of `origin/Sami-Test`, `git merge master`; rename detection carries the edits of the 9
  modified files into their relocated copies. Bring the 6 new files into the layout with the branch's own tools
  (`tools/migrate/strip_markers.py`, `tools/rehome.py` with new map entries) and rewrite their imports.
- **Needs.** INT-8.
- **Done when.** `test/decide/tests/` does not exist, the combined tree builds, and
  `./test/decide/run_tests.sh -k "direct or square_lift or bound_side or scope_explain"` passes.

## INT-10 — Our new tests join the branch's checks

- **Problem.** The branch's self-checking lists and twins do not know `master`'s new work: `RULE_FIXTURES` lacks O2,
  S4 and A3, and the new modules that call `compare_solutions` have no strict twin.
- **Change.** Add O2, S4 and A3 to `suites/direct/rule_fixtures.py`; write the strict twins with the branch's
  `p4_twins` tool; add `Cites:` paragraphs where a new module sits under `suites/language/`; regenerate
  `inventory.md` and `citations.md`.
- **Needs.** INT-9.
- **Done when.** `suites/direct/test_rule_list.py`, the tooling tests and the new twins pass:
  `./test/decide/run_tests.sh -k "rule_list or tooling or strict"`.

## INT-11 — HiGHS and a square of shared decisions in the capability table

- **Problem.** The branch's capability table (`../pipeline/07_solver/done.md` § Capabilities) and
  `suites/pipeline/s07_solver/test_backend_conformance.py` state that HiGHS refuses `singular_quadratic`. On `master`
  the square lift (`../pipeline/05_optimizer/done.md` § The square lift) answers a square of decisions shared by rows
  on HiGHS and refuses one that reads a row decision.
- **Change.** The table and the conformance cell state both: the cell's query is a square of a row decision (refused),
  and a second cell or case states a square of shared decisions (solved and judged).
- **Needs.** INT-9.
- **Done when.** `DECIDB_FORCE_SOLVER=highs ./test/decide/run_tests.sh -k backend_conformance` and
  `./test/decide/run_tests.sh -k backend_conformance` pass.

## INT-12 — The combined tree keeps master's tests

- **Problem.** The merge could drop or change a test of `master`.
- **Change.** INT-2's id-and-outcome comparison and INT-4's suite-log compare, between `master` and the combined tree.
- **Needs.** INT-10, INT-11.
- **Done when.** Every `master` test exists with its outcome in the four modes, and the suite-log compare exits 0 or
  each difference is read and shown.

## INT-13 — Testing docs hold the current suite only

- **Problem.** The branch's testing folder mixes the suite's design with the history of its redesign:
  `redesign.md` (phases, gates, dated rulings), phase tasks in `todo.md`, measured run times of one day.
- **Change.** `design.md`, `recipes.md` and `oracle.md` describe the suite as it is; the reasons of `redesign.md`
  that still hold join `design.md`, and `redesign.md` goes. The README is an index. Phase tasks leave `todo.md`.
  `inventory.md` and `citations.md` stay generated. The suite's run time is measured on the combined tree and stated
  once.
- **Needs.** INT-12.
- **Done when.** No testing doc names a phase, a gate run or a dated ruling, every link resolves, and the inventory
  and citations tests pass: `./test/decide/run_tests.sh -k "inventory or citations"`.

## INT-14 — The branch's edits to product docs match the code

- **Problem.** The branch edits product docs (`../pipeline/07_solver/done.md`, `../pipeline/08_execution/done.md`
  and others); some edits change claims, such as dropping `bilinear` from `SolverConstructSupport`.
- **Change.** Read each product-doc hunk of the branch against `src/`; keep a path update, verify a changed claim, and
  revert a wrong one.
- **Needs.** INT-9.
- **Done when.** Each changed claim is listed with the code that confirms or refutes it.

## INT-15 — The branch's follow-ups filed or dropped

- **Problem.** The branch's `redesign.md` § Known follow-ups lists open items that must not be lost when it goes.
- **Change.** Website items are dropped (the website is out of scope). The stale comment at
  `src/execution/operator/decide/physical_decide.cpp` naming `decidb_cli.py` is corrected. The three product ideas
  (a line naming what answered a query, a JSON model dump, a SQL listing of backends, rules and settings) become tasks
  in their owning stage's `todo.md`.
- **Needs.** INT-9.
- **Done when.** No follow-up is left unfiled, and `git grep -n decidb_cli.py -- src` finds nothing.

## INT-16 — The migration tooling goes

- **Problem.** `test/decide/tools/migrate/` (316 files, mostly codemod fixtures) serves only the relocation and INT-9.
- **Change.** Delete it with the tests that reach only it; keep `tools/inventory.py`, `tools/citations.py` and
  whatever a kept test or doc reads.
- **Needs.** INT-10.
- **Done when.** `git grep -n "tools/migrate" -- test context .claude` finds nothing, and
  `./test/decide/run_tests.sh -k tooling` passes.

## INT-17 — Working rules follow the new suite

- **Problem.** `.claude/CLAUDE.md`, the skills and the session memory state rules the new suite retires: never rename
  an oracle test, a file-only run prunes the cache, tests under `test/decide/tests/`.
- **Change.** Edit `.claude/CLAUDE.md`, `AGENTS.md`, `.claude/skills/*` and the memory files to the new layout, cache
  and tiers.
- **Needs.** INT-12.
- **Done when.** `git grep -n "test/decide/tests" -- .claude AGENTS.md context` finds nothing, and no memory file
  states a retired rule.

## INT-18 — Land on master

- **Problem.** The combined tree is ready only once INT-13 to INT-17 hold on it.
- **Change.** The full gate on the combined tree (`test/decide/run_direct_matrix.sh`), then fast-forward `master` to
  it and push on the owner's word.
- **Needs.** INT-13, INT-14, INT-15, INT-16, INT-17.
- **Done when.** The matrix passes in the four modes with the C++ tests, `master` points at the combined tree, and
  `origin/master` matches it.
