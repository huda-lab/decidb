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

## TEST-19 — Phase 3: re-home the tests

- **Problem.** All 164 test files sit in one folder, `test/decide/tests/`, named after the projects that wrote them
  (`anr`, `one_pass`, `scope`, `canonicalize`, `query_diagnostics`). The rest of the repository follows the pipeline's
  eight stages, the guide's numbered sections and one folder per direct-solve rule, so a new test has no obvious home.
  The docs cite test files by name 432 times, in 42 files of `context/docs`.
- **Change.** Larger than a day: split into day-sized tasks with their own ids when the phase starts. A script,
  `test/decide/tools/rehome.py`, reads a map of every file of `test/decide/tests/` and of each forwarding module to
  its home or to nothing (`test/decide/tools/rehome_map.json`), runs `git mv`, rewrites the imports, applies the
  reviewed hand edits of `test/decide/tools/rehome_edits.patch`, and rewrites the test paths and file names that
  `context/docs`, `test/decide` and `test/decidb` cite; it lists those that `.claude` and `AGENTS.md` cite, which are
  edited by hand in the same commit. The map is reviewed with the owner before the move. The folders are those of
  [redesign.md](redesign.md) § Target layout, each a Python package. A file loses its project word:
  `test_anr_frames.py` becomes `language/frames/test_frames.py`. Test function names stay. The forwarding modules of
  TEST-18 go, and so do the kit tests that reached only them. The script runs again on a newer `master` in place of
  resolving conflicts by hand. The move is one commit, on a day agreed with the other developer, merged the same day.
  What the move makes stale on the website is a follow-up for the website's own branch ([redesign.md](redesign.md)
  § Known follow-ups).
- **Needs.** The content-keyed cache and the forwarding modules (TEST-18); the day of the move, agreed with the other
  developer.
- **Done when.** The gates Matrix, Goldens, Same queries and No product change. Each mode's outcome total is START's
  less the 15 node ids that `removed_tests` of `test/decide/tools/rehome_map.json` names, plus the tests of
  `test_tools_*.py`; every other START test keeps its outcome under its new name. The sorted test function names are
  START's less the 6 functions of those ids, plus the tools' tests. Outside this file and the scripts of
  `test/decide/tools/`, no file under `context/docs`, `.claude`, `AGENTS.md` or `test` names the old folder; this
  finds nothing:

  ```bash
  git grep -e 'test/decide/tests/' -- context/docs .claude AGENTS.md test \
      ':!context/docs/testing/todo.md' ':!test/decide/tools'
  ```

  Every test file name cited under those paths that names a file at START names one after the move, and each `-k`
  pattern written there selects the same test functions as at START, collected on both commits, except in the
  passages that the map's `history` lists, each dated or naming its commit.

## TEST-20 — Phase 4: one judge, one evaluator, one way to pick a mode

- **Problem.** The suite decides that an answer is right in several ways, and the oldest is the weakest:
  `compare_solutions` (169 test functions in 35 files) checks DeciDB's objective against the oracle's but not that
  DeciDB's answer obeys the constraints, so a knapsack answer of weight 5 under `SUM(x*w) <= 4` with the optimal value
  passes. Two reference evaluators state the same language (`suites/language/scope_oracle.py`, 615 lines; `testkit/oracle/language.py`, 1,263
  lines). A test picks its mode by hand: one of three CLI fixtures, `getfixturevalue` on a fixture's name (276 uses
  in 31 files), an import of the autouse `_allow_direct_path` (24 files) or `with_env({...})` (88 uses). An
  expectation that depends on the mode is a dictionary inside a call, and the harness assumes Gurobi for a run with no
  forced backend. Tolerances sit in four places (`1e-4`, `1e-5`, `1e-6`, `5e-2`).
- **Change.** Larger than a day: split into day-sized tasks with their own ids when the phase starts. One judge
  decides every answer: the rows line up with the data by a key the case names; a keyed or query-wide decision shows
  one value per class; each value is in its domain; every constraint of the oracle's model holds on DeciDB's values;
  DeciDB's objective equals the oracle's optimum. Raw-model tests go through it, so `coeff_fn` and
  `decidb_objective_fn` go. `suites/language/scope_oracle.py`'s statements become constructors over the language oracle; both judge
  every scope test until they agree everywhere, and then `suites/language/scope_oracle.py` goes. A test declares the modes it needs
  (both solvers, Gurobi only, direct solve off and required) and the framework parametrizes; an expectation that
  depends on the mode is data on the case. Tolerances follow one policy. Each defect the stricter judge finds goes to
  `../issues/bugs.md`, its test becomes a strict expected failure naming it, and another branch repairs the product.
- **Needs.** The layout of TEST-19.
- **Done when.** The gates Matrix, No arm lost, Broken on purpose and No product change. No test fetches a CLI fixture
  by name or imports `_allow_direct_path`, and `suites/language/scope_oracle.py` does not exist. Each failure the stricter judge
  finds is triaged with the owner.

## TEST-21 — Phase 5: tiers and CI

- **Problem.** No test runs in CI. Three of the four GitHub workflows build DeciDB and run one DECIDE query per
  platform; the fourth deploys the website. The Python suite, the C++ tests and the sqllogic tests run only on a
  developer's machine, because the oracle needs a Gurobi licence (`run_tests.sh` stops without one). The suite has no
  fast subset for a sanity check, and a run cannot leave out the tests that wait on a real clock, which fail on a
  loaded machine.
- **Change.** Larger than a day: split into day-sized tasks with their own ids when the phase starts. Tier markers:
  `smoke` (one case per guide section, direct rule, error phase and DIAGNOSE kind), `timing` (the tests that wait on
  a real clock), `workloads` (TPC-H), `extended` (many fuzz seeds, respellings of built cases, the debug build,
  coverage; for nightly and release runs) and `ci` (the hermetic part, on HiGHS). `test/decide/pytest.ini` registers
  each one with the first test that carries it, since a registration that no test uses is dead configuration.
  `make decide-smoke` runs the smoke tier. The matrix reads its modes from one file. A workflow on every push builds
  on Linux, runs the C++ and sqllogic tests, then the hermetic Python tests with DeciDB forced onto HiGHS. The oracle
  side takes the cheapest source that works on GitHub's runners: brute force, the content-keyed cache committed, or
  the size-limited licence that ships with the `gurobipy` package, once its limits are confirmed to cover the hermetic
  models.
- **Needs.** The content-keyed cache (TEST-18) and the layout of TEST-19.
- **Done when.** A push runs the `ci` tier green on Linux with no licence; `make decide-smoke` takes under 10 s; each
  marker `pytest.ini` registers selects at least one test (from `test/decide`,
  `.venv/bin/python -m pytest --collect-only -q -m <marker>`). The gates Matrix and No product change.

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
- **Needs.** One evaluator (TEST-20).
- **Done when.** Adding a rule, a backend, an error or a setting without a test fails a test. The gates Matrix and No
  product change. With the redesign merged into `master`, the scripts that ran once and their tests are deleted, with
  their lines in the layouts of `test/decide/README.md` and `oracle.md`:
  `git ls-files test/decide/tools/migrate 'test/decide/tools/rehome*' 'test/decide/*/test_tools_rehome.py'` prints
  nothing.
