# Testing — open work

Open work on the test suite: the phases of its redesign, one task each, and coverage gaps, one section each. Coverage
that exists is in [coverage.md](coverage.md) and [scope_suite.md](scope_suite.md); the redesign's design, gates and
rulings are in [redesign.md](redesign.md). How to work and the checks:
[`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any task in these todo files.

Each phase task is larger than a day: when its phase starts, it is split into day-sized tasks with their own ids. A
**Done when** names gates of [redesign.md](redesign.md) § Gates. They run where the phase's work is combined, against
START, the commit the phase starts from.

## TEST-18 — Phase 2: build the test kit under the existing tests

- **Problem.** The harness has no layers. `decidb_cli.py` (921 lines) starts processes, keeps sessions, parses
  output, enforces the warning rules, asserts errors, dumps models and writes the suite log; it imports from the
  `tests` package it serves, and `conftest.py` makes everything importable by editing `sys.path`. Six functions turn
  a Python value into SQL text, each with its own spelling: three in helper modules (`_scope_cases.literal`,
  `_direct_oracle_common.sql_literal`, `fuzz/runner.literal`) and three inside test files
  (`test_bound_side_tables._literal`, `test_scope_declare._literal`, a nested `literal` in `test_signed_variables.py`).
  The oracle cache keys an entry by the test's node id, the source of the test function and the size and modification
  time of `decidb.db`. A test that takes another name or file solves again, which is why every oracle test keeps
  both, and the cache holds on one machine only.
- **Change.** Larger than a day: split into day-sized tasks with their own ids when the phase starts. The shared code
  goes into a package, `test/decide/testkit/`, and no test file changes but one: each old import path keeps working
  through a small forwarding module. `harness/` (process, config, cli, output, ledger, suite log) splits
  `decidb_cli.py`, takes the leak guard of `_output_helpers.py` and holds `RunConfig`, the one value that names a mode.
  `oracle/` takes `solver/`, the cache, `_anr_oracle.py` and `_brute_force.py`; its facade records each model as plain
  data, and the cache key is a hash of that record and the solve settings. The one test file that changes is
  `test_direct_o1_monge_assignment.py`, by two lines: its oracle model adds its rows in first-seen order instead of a
  set's, so that the model's key is the same in every process. `judge/` takes `compare.py`, `_diagnostic_invariants.py`
  and the error-location code. `cases/sqltext.py` is the one value-to-SQL renderer. The three helper-module copies
  forward to it, each keeping its spelling, so every query keeps its SQL text; the three copies inside test files go
  with the import rewrite of TEST-19. `plugins/` takes the skip audit and the session hooks of `conftest.py`.
  `pytest.ini` sets `pythonpath`, and the `sys.path` edit goes.
- **Done when.** The gates Matrix, Goldens, Same queries and No product change, with START's outcome total.
  `git diff --stat START HEAD -- 'test/decide/tests/test_*.py' ':!test/decide/tests/test_testkit_*.py'` lists only
  `test_direct_o1_monge_assignment.py`, with 2 lines changed. A run with no `results/oracle_cache.v2.json` and a second
  run on the cache it wrote give the same outcomes, and their suite logs compare as the gate Same queries accepts.

## TEST-19 — Phase 3: the move reaches `master`

- **Problem.** The tests live in the folders of [redesign.md](redesign.md) § Target layout, moved by the one scripted
  commit of § Phases, Phase 3, which `master` does not have yet. The map the move was made from,
  `test/decide/tools/rehome_map.json`, has not been reviewed with the owner.
- **Change.** The owner reviews the map. A row they change is changed in the map, and `test/decide/tools/rehome.py`
  makes the move again. On a day agreed with the other developer, the move merges into `master`; if `master` has gained
  test files or citations by then, the script runs again on it in place of resolving conflicts by hand. What the move
  makes stale on the website is in [redesign.md](redesign.md) § Known follow-ups, for the website's own branch.
- **Needs.** The owner's review of the map; the day of the move, agreed with the other developer.
- **Done when.** `master` has the move, and the gates Matrix, Goldens, Same queries and No product change pass on the
  merged commit.

## TEST-20 — Phase 4: the scope suites on the language oracle, and the coverage runs

- **Problem.** Phase 4's one judge, twins, mode fixtures and tolerance names are in (`redesign.md` § Phases), and two
  parts wait for the owner. The scope suites (28 test files and `suites/language/scope_cases.py`) judge with
  `suites/language/scope_oracle.py`, so two evaluators state the scope language. Its statements, rebuilt as
  constructors over the language oracle, agree with it on every real answer in the four modes, but not on answers
  placed at the 1e-6 edge of a clause: the scope oracle tests `lhs <= rhs + 1e-6` and the language oracle
  `lhs - rhs <= 1e-6`, each summing an instance's terms in its own order, and 24 such verdicts (27 with HiGHS forced)
  round apart. Switching the suites would change which answer at that edge passes, which the ruling of 2026-11-26 does
  not allow without the owner. The gate No arm lost has not run: its two coverage runs take about 2.5 h each.
- **Change.** The owner chooses: the switch with the edge difference accepted (the constructors,
  `testkit/oracle/scoped.py` and `testkit/cases/scoped.py`, and the codemod `p4_scope_imports.py` are written and
  proved apart from the edge), the language oracle comparing as the scope oracle does (which changes the verdicts of
  the 27 `judge_language` sites at that edge instead), or both evaluators kept. Then the coverage runs on the commit
  before Phase 4 and on its last, compared with `test/decide/coverage_report.py compare`.
- **Needs.** The owner.
- **Done when.** The owner's choice is made and, for a switch, its gates pass; the coverage compare shows no arm lost.

## TEST-21 — Phase 5: the first run on GitHub and the C++ tests with no Gurobi

- **Problem.** Phase 5's tiers, `make decide-smoke`, `modes.sh`, `make decide-extended` and the workflow
  `.github/workflows/decide-tests.yml` are in (`redesign.md` § Phases), and three parts wait for the owner.
  - The workflow has never run: it runs on a push, which only the owner makes. Its first run decides what a local
    stand-in cannot, such as a failure that shows only on Linux or a cache entry whose key differs there.
  - With no Gurobi, 9 of the 126 C++ cases of `unittest "[decidb]"` fail, so the workflow's first step fails as it
    stands. Eight are the direct-solve cases of `test/common/test_decidb_direct_decline.cpp` that plan quadratic
    shapes (the A1, A2, N1, R1 and R4 "declines each shape" and "applies to the forms" cases, and "Every rule and
    every other rule never apply to the same query"): HiGHS refuses a quadratic constraint, so the query fails before
    the rule is offered. The ninth is `test/decidb/test_frame_parser.test:60`, whose query has two optimal answers,
    (6, 0, 7) and (0, 6, 7), and whose expected result is the one Gurobi picks.
  - `make decide-extended` has no nightly host.
- **Change.** The owner chooses how the C++ step runs with no Gurobi: a Catch2 tag on the cases that need Gurobi,
  which the workflow leaves out (`"[decidb]~[gurobi]"`), with the frame test's query given one optimum; or the step
  runs on a host with a licence. Then the owner's push, the first run's junit read with the owner, and a nightly host
  for `make decide-extended`.
- **Left by Phase 5.** The 3,504 tests that take `unforced_solver` stay out of `ci`, since DeciDB picks Gurobi
  wherever it is licensed; the tier rule can read a mode the test declares in place of that clause once the direct
  suites name the backend they need. The harness assumes Gurobi for a run with no forced backend
  (`DeciDBCli.warning_backend`, `testkit/harness/cli.py`), and `fuzz/runner.py`'s `solver_of` picks a backend the
  same way. The language oracle orders a model's rows by the order it builds them, so a scope test's solve has no
  stable key and is not cached.
- **Needs.** The owner.
- **Done when.** A push runs the workflow green on Linux with no licence, and a nightly `make decide-extended` is set
  up.

## TEST-22 — Phase 6: cases as data

- **Problem.** In the oldest families a test states its problem two or three times by hand: the SQL, the same
  `FROM ... WHERE` again to fetch the oracle's data, the model call by call, and the objective once more as a
  `coeff_fn`. That takes 29 to 57 lines per case (57 in the `when`, `var` and `obj` files) against 5 to 6 in the
  table-driven families, and each restatement can drift from the SQL. 409 test functions in 54 files read TPC-H
  tables: they need `decidb.db` and a second copy of the data for the oracle, no one can check their answers by hand,
  and their models are too big for a check without a solver.
- **Change.** Larger than a day: split into day-sized tasks with their own ids when the phase starts, one or more per
  family. `testkit/cases/` holds a builder (from `fuzz/runner.Text` and the language oracle's constructors), a `Case`
  record, an engine and named datasets; the fuzzers use the same builder. Families convert one at a time, worst lines
  per case first: `when`, `var` and `obj` (57), `per` (46), `quadratic` and `min_max` (35), `cons` (29), then `abs`,
  `bilinear`, `avg`, `norm`, keyed and query-wide decisions. Per family: a case table, a map from each old test to its
  case, old and new side by side, the arms each reaches compared, then the old file deleted. Before an old test goes,
  its hand-built gurobipy model and the language oracle give the same optimum on the same data; one hand-built model
  per construct stays in `suites/tooling/` as a lasting cross-check. About 40 TPC-H tests stay in
  `suites/workloads/`; the rest are restated on small named datasets. The first family is the trial that decides how
  far the phase goes. The value-to-SQL renderers still written inside test files give way to `cases/sqltext.py` as
  their families convert.
- **Twins left unjudged.** The `UNJUDGED` entries of the twin modules (`testkit/plugins/twins.py`), each a case to
  state with its alignment, after which its entry goes:
  - `suites/language/declarations/test_signed_variables.py`: `test_signed_default_preserved`, `test_signed_integer`,
    `test_signed_linear`, `test_signed_lower_bound_only`, `test_signed_mccormick`, `test_signed_mccormick_asymmetric`,
    `test_signed_strict_integer`. Their `oracle_data` holds `l_extendedprice` (and `l_quantity`) alone while the
    answer's rows also show `l_orderkey` and `l_linenumber`, so the rank pairing lines the rows up wrongly; lined up by
    position, each answer meets the whole model.
  - `suites/language/reducers/test_inner_when.py::test_when_with_parallel_sum_and_offset`: it names `x` alone among the
    decisions it passes `compare_solutions`, and the query decides `y` too.
  - The 42 cases of `suites/direct/rules/test_s1_uniform_matroid.py` (30) and `test_s2_laminar_matroid.py` (12) whose
    oracle finds them infeasible: `agree_with_oracle` checks DeciDB's error and calls no `compare_solutions`, so their
    twins run them as they are. A case that states its expected status needs no twin.
- **Left by Phase 5.** The respellings of built cases join `make decide-extended`, and a TPC-H test that moves to
  `suites/workloads/` takes `workloads` from its folder.
- **Left by Phase 4.** The constraint check reaches only the tests that call `compare_solutions`, through their twins.
  The tests that judge a raw model inline (337 functions) or through `agree_with_oracle` (61) get it as cases, whose
  alignment of rows to the oracle's variables a case states. Expectations that depend on the mode, direct-solve
  modes written in SQL, the 15 `with_env` calls on a dict variable and a column printed rounded (`rounded=`, which
  twins read from the SQL) become case data the same way.
- **Needs.** One judge and one evaluator (TEST-20).
- **Done when.** Per family: the gates Matrix, No arm lost, Broken on purpose and No product change, and the map from
  old tests to cases reviewed with the owner.

## TEST-23 — Phase 7: completeness and recipes

- **Problem.** The suite cannot say what it covers. `coverage.md` and `scope_suite.md` are written by hand (1,234 and
  387 lines). Of the 63 decisions in `../language/decisions.md`, 23 are named by no test; only reading every test
  tells whether they are tested. Of the lists the product keeps, only the direct-solve rules have a matching list in
  the tests (`RULE_FIXTURES`), and no test checks that the two agree.
- **Change.** Larger than a day: split into day-sized tasks with their own ids when the phase starts. For each list
  DeciDB keeps, a test fails when the suite's matching list disagrees: the direct-solve rules (`direct_registry.cpp`
  against `RULE_FIXTURES`); the solver backends and what each can solve (a conformance suite, one case per model class,
  its expectation read from the capability table); reducers and the places a reducer may stand (the scope grid, made
  general so a reducer is one entry); the documented errors (`../language/errors.md`, one case per row); the settings
  (`decide_*`, `diagnose_decide_*`, one case each). Cases carry `cites=` (guide sections, decisions), and
  `test/decide/tools/inventory.py`, which writes `inventory.md` in this folder since Phase 3, adds per guide section,
  decision and stage the cases that cite it, and a gap list of what nothing cites. `coverage.md` keeps its prose. This
  folder gets a design page (the layers, the oracle ladder, the judge, the tiers) and a recipes page (how to add a
  construct, a rewrite, a rule, a backend, a mode, an error, a DIAGNOSE finding, a reducer); `.claude/CLAUDE.md` §
  Testing and the skills point to them.
- **Left by Phase 5.** No test reaches DIAGNOSE's `rigid_conflict` kind (`suites/diagnose/relation.py` reads it), so
  the smoke tier has no case for it. `.claude/CLAUDE.md` § Testing points to the tiers once the recipes page exists.
- **Left by Phase 4.** Three readings that only the language oracle states, and that DeciDB follows, have no test that
  pins them: a NULL in the objective's signature stops the query, a sum with no contributing row skips its clause, and
  an objective over zero rows gives an empty result. And `suites/language/scope_oracle.py` stays as long as the tests of
  `suites/tooling/test_language_oracle.py` compare it with the language oracle; deleting those tests is the owner's
  call.
- **Needs.** One evaluator (TEST-20).
- **Done when.** Adding a rule, a backend, an error or a setting without a test fails a test. The gates Matrix and No
  product change. With the redesign merged into `master`, the scripts that ran once and their tests are deleted, with
  their lines in the layouts of `test/decide/README.md` and `oracle.md`:
  `git ls-files test/decide/tools/migrate 'test/decide/tools/rehome*' 'test/decide/*/test_tools_rehome.py'` prints
  nothing.
