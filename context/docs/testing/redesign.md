# Test suite redesign

The Python suite in `test/decide/` is reorganized in phases. Each phase ends with a complete, passing suite, changes
no product code (`src/`, `third_party/`), weakens or drops no test to make a check pass, and can merge into `master`
on its own. This page holds why, the design, the gates every phase passes, the phases and the rulings. The open
phases are tasks in [todo.md](todo.md); how to run the suite is in
[`test/decide/README.md`](../../../test/decide/README.md).

## Why

The redesign starts from `42d142acb4`, one commit above the `v1.0.0` tag. There the suite is healthy, measured on
24 November 2026 on an 8-core machine with 8 workers:

| Run | Result | Time |
|---|---|---|
| `make decide-test` | 8,512 passed, 0 skipped | 58 s |
| `DECIDB_TEST_DIRECT_SOLVE=off` | 8,512 passed | 57 s |
| `DECIDB_VERIFY_SERIALIZER=1` | 8,512 passed | 82 s |
| `DECIDB_FORCE_SOLVER=highs` | 8,512 passed | 57 s |
| golden model dumps | identical on Gurobi and HiGHS | inside each run |
| `build/release/test/unittest "[decidb]"` | 11,836 assertions in 126 test cases | 9 s |

The problems are of structure: where a test goes, how it is written, how it decides that an answer is right, and how
the suite grows with DeciDB.

- **Organized by history.** All 164 test files sit in one folder, named after the projects that added them (`anr`,
  `one_pass`, `scope`, `canonicalize`, `query_diagnostics`). The rest of the repository follows the pipeline's eight
  stages, the guide's numbered sections and one folder per direct-solve rule. A new test has no obvious home.
- **Several judges, the oldest the weakest.** `compare_solutions` (169 test functions in 35 files) checks DeciDB's
  objective against the oracle's, but not that DeciDB's answer obeys the constraints: for a knapsack with
  `SUM(x*w) <= 4`, an answer of weight 5 with the optimal value passes. Two reference evaluators state the same
  language: `_scope_oracle.py` (615 lines) and `_anr_oracle.py` (1,263 lines).
- **A case written two or three times.** The oldest families write the SQL, the same `FROM ... WHERE` again to fetch
  the oracle's data, the model call by call, and the objective once more as a `coeff_fn`. Each restatement can drift
  from the SQL. The table below gives the cost. Six functions turn a Python value into SQL text, each with its own
  spelling: three in helper modules (`_scope_cases.literal`, `_direct_oracle_common.sql_literal`,
  `fuzz/runner.literal`) and three inside test files (`test_bound_side_tables._literal`, `test_scope_declare._literal`
  and a nested `literal` in `test_signed_variables.py`).
- **Modes wired by hand.** A test sets a mode by hand only through `with_env` on a dict variable (15 calls) or for
  instrumentation (`DECIDB_DUMP_MODEL`, the time limit, the profile). The harness assumes Gurobi for a run with no
  forced backend (`warning_backend()`).
- **A cache pinned to names.** The oracle cache keys an entry by the test's node id, a hash of the test function's
  source and the size and modification time of `decidb.db`. A test that takes another name or file solves again, so
  the repository forbids renaming or moving an oracle test, and the cache holds on one machine only. This one coupling
  keeps the folder flat.
- **Dead weight.** 342 test functions take a `perf_tracker` and feed it stopwatch readings, and every run writes a
  `results/perf_<time>.json` that nothing reads; `benchmark/decide/` is the performance tool. `pytest.ini` registers
  37 feature labels, most from February, carried by 3,997 decorator lines. Only examples in the README and in
  `run_tests.sh` pass one to `-m`, `-k` also matches their names (see "`-k` and the labels" below), and no label
  exists for anything added since (frames, keyed decisions, direct solve, `norm`). `assert_optimal_match` has no caller. The README of `test/decide/` states run
  times measured on an 11-core host (`~25s` on 8 workers; one file at `~46%` of a serial run, against 10% of the
  summed test time measured on 24 November).
- **Not hermetic.** 409 test functions in 54 files read TPC-H tables. They need `decidb.db` and a second copy of the
  data for the oracle, their answers cannot be checked by hand, and their models are too big for a check without a
  solver.
- **None of it runs in CI.** Three of the four GitHub workflows build DeciDB and run one DECIDE query per platform; the
  fourth deploys the website. The oracle needs a Gurobi licence, so the Python, C++ and sqllogic tests run only on a
  developer's machine.
- **The suite cannot say what it covers.** `coverage.md` (1,234 lines) and `scope_suite.md` (387) are written by
  hand. Of the 63 decisions (D-numbers) in [`../language/decisions.md`](../language/decisions.md), 23 are named by no
  test; only reading every test tells whether they are tested.
- **No layers in the harness.** `decidb_cli.py` (921 lines) starts processes, keeps sessions, parses output,
  enforces the warning rules, asserts errors, dumps models and writes the suite log. It imports from the `tests`
  package it serves, and `conftest.py` makes everything importable by editing `sys.path`.

Lines of test code per collected case, by family. The last column counts after Phase 1, which removes the timing and
the labels from these files (measured with its codemods):

| Family | Files | Cases | Lines per case at `42d142acb4` | After Phase 1 |
|---|---|---|---|---|
| `test_when_*`, `test_var_*`, `test_obj_*` | 11 | 50 | 77.7 | 57.2 |
| `test_per_*` | 7 | 73 | 57.9 | 46.0 |
| `test_quadratic*` | 2 | 101 | 44.6 | 35.2 |
| `test_min_max*` | 3 | 77 | 42.4 | 35.1 |
| `test_cons_*` | 11 | 140 | 37.6 | 28.9 |
| `test_canonicalize_*` | 6 | 191 | 18.8 | 16.8 |
| `test_error_*` | 7 | 236 | 12.2 | 11.8 |
| `test_query_diagnostics_*` | 6 | 461 | 10.8 | 10.7 |
| `test_direct_*` | 15 | 2,431 | 6.4 | 6.1 |
| `test_anr_*` | 10 | 1,268 | 5.8 | 5.7 |
| `test_scope_*` | 13 | 1,364 | 5.5 | 5.3 |
| the other files | 73 | 2,120 | 16.0 | 14.6 |

## What stays

The redesign keeps each of these and builds on them: the oracle reads no SQL; a hand-computed number is not an
oracle; the skip audit, which fails a run on an undeclared skip; the leak guard on every query's output; declared
warnings; errors asserted by kind and place, not by wording (`assert_error_at`); the golden model dumps; the suite
log; per-test branch coverage; the fuzzers, with seeds, broken oracles and a list of known defects; the conformance
suite of the direct-solve rules; the long-lived CLI sessions that keep a run under a minute; and the matrix of four
modes. The conformance suite and the skip audit are the model: a list in the product, a matching list in the tests,
and a check that fails when they disagree.

## Goals and non-goals

Goals:

1. One obvious home and one obvious way to add a test, for each kind of change.
2. One definition of a right answer, at least as strict as the strictest judge at the start.
3. A case is stated once; modes and standard checks are applied to it, not written into it.
4. A test can take another name, file or folder, or merge with another, freely.
5. The suite lists what it covers and what it does not, by itself.
6. A useful part of the suite runs in CI without a Gurobi licence.
7. The default run stays under about a minute per mode.

Non-goals: a change to product code (the golden baselines stay byte for byte throughout); a test weakened or dropped
to make a step pass; one big rewrite.

## Design

### Five layers

A layer may use the contract of the layer below it, but does not take over its job, as in the product.

| Layer | Job | Knows nothing about |
|---|---|---|
| 0. harness | start DeciDB, apply a mode, read back rows, errors, warnings and dumps | oracles, pytest |
| 1. oracle | say what the right answer is: the language's reference evaluator, a raw solver model, brute force | DeciDB's process |
| 2. judge | compare an observation with an expectation: answers, errors, invariants, model shape | where the case came from |
| 3. cases | state a problem as data (rows, query, oracle statement, expectations) and render its SQL | pytest |
| 4. suites | group cases by the promise they pin, beside the few hand-written tests that need a process trick | — |

### Target layout

```
test/decide/
├── README.md          how to run and how to add; the rest is generated
├── pytest.ini         strict markers; pythonpath, so no sys.path edit
├── testkit/           the framework, an ordinary package
│   ├── harness/       process, config, cli, output, ledger, suite_log
│   ├── oracle/        language, model, cache, brute_force, solvers/
│   ├── judge/         answer, errors, invariants, model_shape, plans
│   ├── cases/         sqltext, build, case, engine, datasets/
│   └── plugins/       skip audit, cache session, coverage, inventory, tiers
├── suites/
│   ├── language/      what a query means, judged by an oracle, citing the guide
│   │   ├── declarations/  constraints/  objectives/  reducers/  frames/
│   │   └── scopes/  variants_null_empty/  functions/  sql_context/
│   ├── pipeline/      how each stage keeps its contract, each test naming the branch it reaches
│   │   └── s01_parser/ s02_binder/ s03_logical_plan/ s04_canonicalizer/
│   │       s05_optimizer/ s06_formulation/ s07_solver/ s08_execution/
│   ├── direct/        the conformance suite, rules/<id> and the shared engine
│   ├── messages/      errors by phase, warnings, EXPLAIN, source spans
│   ├── diagnose/      DIAGNOSE
│   ├── robustness/    fuzz smoke, fixed fuzz defects, edge cases
│   ├── workloads/     TPC-H end to end
│   └── tooling/       the framework's own tests
├── golden/  fuzz/     as at the start
├── run_tests.sh  run_direct_matrix.sh  run_coverage.sh  capture_suite_log.sh
└── tools/             scripts of the redesign: migrate/ (Phase 1), rehome and inventory (Phase 3; citations, Phase 7)
```

The entry scripts and the `make` targets keep their names and paths. `test/decidb/*.test` (sqllogic) and
`test/common/test_decidb_*.cpp` (C++) stay where DuckDB's conventions put them. A stage folder is `s01_parser` rather
than `01_parser`, as in `context/docs/pipeline/`, because a Python package name cannot start with a digit.

`language/` and `pipeline/` hold two kinds of test. A language test exists because the guide promises something: it
cites a guide section or a decision, and it survives any rewrite of the engine. A pipeline test exists because the code
has a branch: it names the stage and the branch, as `suites/pipeline/s06_formulation/test_arms.py` and
`suites/pipeline/s05_optimizer/test_arms.py` do, and it goes when the branch goes. The folders show a reviewer which of
the two a deleted test was.

### The parts

- **One way to choose a mode.** One value, `RunConfig`, holds the mode: solver, direct solve (auto, off, require),
  serializer round trip, native constructs, `decide_debug`, threads, time scale. The session reads it from the
  environment in one place. A test that needs more declares it ("both solvers", "Gurobi only", "direct solve off and
  required"), and the framework parametrizes. The matrix reads its modes from one file.
- **One judge.** The rows line up with the data by a key the case names; a keyed or query-wide decision shows one
  value across its class; each value is in its domain; every constraint of the oracle's model holds on DeciDB's
  values; DeciDB's objective equals the oracle's optimum. `judge_scoped` and `AnrModel.judge` already check one value
  per class, every clause and the optimum. For a raw-model test the oracle records the model as plain data, so one
  record is solved, evaluated on DeciDB's answer and hashed. Tolerances follow one policy; at the start they are
  `1e-4` (`compare_solutions`), `1e-6` (both reference evaluators), `1e-5` (the fuzzers) and `5e-2` (one quadratic
  helper).
- **One oracle ladder.** A test uses the first rung that can state its problem: the language oracle (the reference
  evaluator); brute force over small whole-number domains; a recorded raw model solved by gurobipy; a second path of
  DeciDB, which says two paths agree and never that one is right; a stored baseline, which says something changed
  and never that it is right. There is one reference evaluator.
- **A cache keyed by content.** The key is a hash of the recorded model and the solve settings. A test can take
  another name or file without solving again, the rule against renaming an oracle test retires, and the cache is the
  same on every machine.
- **A case is data.** A built case states the SQL and the oracle's reading in one statement (the idea of `Text` in
  `testkit/cases/build.py`, the fuzzers' builder); a written case types the SQL by hand beside its oracle statement,
  for every test about a spelling; a raw case pairs hand-written SQL with a recorded model or a brute-force
  statement. An engine runs each case, applies the always-on checks and judges the answer. Named datasets render to
  `VALUES`, to `CREATE TABLE` and to the oracle's rows.
- **Which tool for which test.** A spelling that parses or does not, or an exact parse error: sqllogic. An internal
  contract SQL cannot show (a plan field that survives serialization, a registry): C++ in `test/common/`. What a
  query means, a mode, a message, DIAGNOSE, anything with a process: Python in `test/decide/suites/`.
- **Tiers.** `smoke` (one case per guide section, direct rule, error phase and DIAGNOSE kind, under 10 s); the default
  run; `timing` (the tests that wait on a real clock) and `workloads` (TPC-H) inside it; `extended` (many fuzz seeds,
  respellings, the debug build, coverage; nightly and before a release); `ci` (the hermetic part, on HiGHS). The
  folder, not a marker, says which feature a test covers.
- **Lists that check themselves.** For each list DeciDB keeps (direct-solve rules, solver backends and what each can
  solve, reducers and where a reducer may stand, documented errors, settings), the suite keeps a matching list and a
  test fails when the two disagree. A case carries `cites=` (guide sections, decisions), and a tool writes the
  inventory of what cites what and a gap list of what nothing cites.

## Gates

START is the commit a phase starts from: the last commit before its first change. A gate that diffs the tree diffs
against START, not against `origin/master`, so the earlier phases of the series stay out of a later phase's diff.

| Gate | Command | Proves |
|---|---|---|
| Matrix | `test/decide/run_direct_matrix.sh` | the four pytest modes and the C++ tests pass, and every mode reports the same outcome total (START's, plus the tests of new code and less the tests deleted with the code they reached, in a phase that only moves code) |
| Goldens | the golden check that opens each `make decide-test`; `git diff --stat START HEAD -- test/decide/golden` prints nothing | the built models did not move, so the product did not |
| Same queries | the suite log, below | the result runs the queries START ran, with the same output; queries pair by SQL and environment, not by test |
| No arm lost | `make decide-coverage` on START and on the result, below | every branch arm START's tests reach, the result's tests reach |
| No product change | `git diff --stat START HEAD -- src third_party` prints nothing | the phase changed only tests and docs |
| Broken on purpose | a deliberately wrong variant of each judge (a wrong oracle, a flipped sense) and a test that expects it to fail | a judge that cannot fail is not a judge, as the fuzzers' `--broken` shows |

The phases that only move code (1 to 3) use Matrix, Goldens, Same queries and No product change. The phases that
rewrite tests (4 and 6) add No arm lost and Broken on purpose. Phases 5 and 7 use Matrix and No product change.

**Same queries.** Two suite logs of START and one of the result, each in the four modes, from the repository root:

```bash
logs=test/decide/results
test/decide/capture_suite_log.sh capture --out $logs/suite_log_start          # on START
test/decide/capture_suite_log.sh capture --out $logs/suite_log_start_again    # on START, a second time
test/decide/capture_suite_log.sh capture --out $logs/suite_log_result         # on the result
test/decide/capture_suite_log.sh compare $logs/suite_log_start $logs/suite_log_result \
    --again $logs/suite_log_start_again
```

The gate passes when the compare exits 0, or when each difference it prints is read and shown to be another optimum
of the same query, or a query known to vary. Two captures of `42d142acb4` differ in 27 queries across the four modes
(7 in auto, 7 off, 8 serializer, 5 highs), from 15 tests:

- `suites/pipeline/s08_execution/test_parallel_sink.py::test_descents_merged_from_real_threads_reach_the_optimum`, its
  three cases: 11 queries, in every mode. The queries read their rows on several threads, and the runs reach different
  optimal answers.
- `suites/language/functions/test_bilinear.py`: `test_bool_times_integer_objective` and `test_bool_times_real_objective`
  (serializer), `test_bool_bilinear_constraint` (off, highs).
- `suites/robustness/test_edge_cases.py`: `test_feasibility_no_objective` (auto), `test_feasibility_per` (auto,
  serializer).
- `suites/pipeline/s06_formulation/test_implied_bounds.py::test_propagation_enables_mccormick_bilinear` (auto).
- `suites/language/scopes/test_per_interactions.py`: `test_per_abs_aggregate` (highs), `test_per_multi_variable` (off,
  serializer).
- `suites/language/functions/test_quadratic_constraints.py`: `test_data_dependent_coefficients` (auto, serializer),
  `test_scaled_power` (off), `test_qcqp_quadratic_objective_and_constraint` (serializer).
- `suites/language/declarations/test_real_type.py::test_real_fractional_readback` (off).

The capture of Phase 1's result saw several of these tests vary in other modes too, and three more tests vary, all under
`highs`: `suites/language/functions/test_abs.py::test_abs_constraint_aggregate_hard_ge_with_per` (45 against 44.999999,
within the solver's tolerance), `suites/language/scopes/test_per_interactions.py::test_when_per_multi_variable` (another
optimum, of the same objective), and
`suites/pipeline/s01_parser/test_grammar_confinement.py::TestNoGlobalGrammarPollution::test_catalog_views_parse_and_run`
(`duckdb_views()` prints catalog ids, which count the objects that the worker's long-lived session created before). The
capture of Phase 2's first commit saw one more, under `highs`: in
`suites/language/functions/test_bilinear.py::test_bool_times_bool_constrained` any two of the three rows reach the
optimum, and which two the binary picks follows the order in which its threads deliver the rows (with `SET threads=1` it
picks the same two every time). So a query known to vary is any query of these 17 test functions, in any mode.

When a phase renames tests, the compare's waiver for a solve every run stopped needs each test that ran the query to
pass in both logs, by name: Phase 3 reads START's logs translated to the new names with its map. Phase 4 renames no
test; its compare reads the records of START's test files alone, after checking that each query of a twin is one a
START log holds.

**No arm lost.** Both runs instrument every DECIDE source, not only the default `COVERAGE_SOURCES`, and keep their
reports in folders of their own:

```bash
src='decidb/* optimizer/decide/* planner/decide/* planner/expression_binder/decide/* planner/operator/decide/*'
src+=' parser/decide/* execution/operator/decide/* common/decide_* function/scalar/generic/decide_*'
src+=' execution/physical_plan/plan_decide* optimizer/statistics/operator/propagate_decide.cpp'
src+=' parser/expression/decide_* parser/transform/expression/transform_decide_* planner/expression/bound_decide_*'
src+=' planner/binder/query_node/plan_decide.cpp'
make decide-coverage COVERAGE_SOURCES="$src" COVERAGE_RUN_DIR=build/coverage/start    # on START
make decide-coverage COVERAGE_SOURCES="$src" COVERAGE_RUN_DIR=build/coverage/result   # on the result
test/decide/coverage_report.py compare build/coverage/start build/coverage/result      # exits 0
```

## Phases

Sizes are rough estimates in working days. Phases 0 to 3 give the structure and unblock the rest; Phase 4 gives the
stricter judge. Phases 5 and 7 do not depend on Phase 6 and can come before it. Phase 6 can stop after any family:
the suite is then partly tables, as at the start, but inside the new structure.

- **Phase 0: baseline and rulings** (half a day). The baseline above; two suite-log captures of `42d142acb4`, which
  give the 27 queries known to vary; one coverage run with every DECIDE source instrumented; the rulings below; the
  phases filed as tasks in [todo.md](todo.md).
- **Phase 1: remove the dead weight** (1 to 2 days). Two syntax-tree scripts, kept in `test/decide/tools/migrate/`
  so the step can run again on a newer `master`: `strip_perf.py` removes `perf_tracker`, the stopwatch readings that
  feed it and its `record(...)` calls, and keeps a timing a test asserts on; `strip_markers.py` removes the 37
  feature labels. `pytest.ini` keeps `large_scale` and turns on `--strict-markers`. `assert_optimal_match` and the
  `performance/` package go. The README of `test/decide/` gives measured run times and the change to `-k`, and
  `make decide-clean-results` deletes the run logs of `results/` (the suite logs only with `SUITE_LOGS=1`, since they
  are the gates' baselines). The test files lose
  about 9,000 of their 96,784 lines, and no test changes what it checks. Gates: Matrix, Goldens, Same queries and No
  product change. Outside the codemods' own folder no file under `test/` names the removed code:
  `git grep -n -e perf_tracker -e PerfTracker -e assert_optimal_match -- test ':!test/decide/tools/migrate'` finds
  nothing. The plan's step "register the tier markers" moved to Phase 5 (see the rulings).
- **Phase 2: the test kit under the existing tests** (3 to 5 days; TEST-18). The shared code moves into the layers of
  `testkit/` without touching a test file but one: each old import path keeps working through a forwarding module. The
  cache becomes keyed by content, `cases/sqltext.py` becomes the one value-to-SQL renderer, and `pytest.ini` sets
  `pythonpath`. Tests can then take another name or folder. The one test file that changes is
  `test_direct_o1_monge_assignment.py`, by two lines: its oracle model adds its rows in first-seen order instead of a
  set's, so that the model's key is the same in every process.
- **Phase 3: re-home the tests** (2 to 3 days; TEST-19). One scripted commit moves the 168 test files and 7 support
  modules into the folders of the target layout, each a Python package, and deletes the 11 forwarding modules, with the
  packages that held them, and the 15 kit-test cases (6 test functions) that reached only them. Test function names
  stay. `test/decide/tools/rehome.py` makes the move from a map, `test/decide/tools/rehome_map.json`, and the hand edits
  of `rehome_edits.patch` beside it; it rewrites the imports and the citations, so outside [todo.md](todo.md) and the
  scripts of `test/decide/tools/` no file under `context/docs`, `.claude`, `AGENTS.md` or `test` names the old test
  folder. The suite log's reader joins its writer in `testkit/harness/suite_log.py`, `OracleSolver` folds into
  `RecordingSolver`, and `test/decide/tools/inventory.py` writes [inventory.md](inventory.md), which a test keeps
  current. Gates: Matrix, Goldens, Same queries and No product change; each mode's outcome total is START's less those
  15 cases plus the tools' own tests, and every other test keeps its outcome under its new name.
- **Phase 4: one judge, one way to pick a mode, named tolerances** (TEST-20). `testkit/judge/` judges an answer in
  five steps against a recorded model, the language oracle or an enumeration (`answer.py`, `alignment.py`,
  `reference.py`), and raises only the checks its caller asks for. `compare_solutions`, `judge_rows`,
  `judge_assignment` and `judge_language` ask it for what each checked before, with the same messages, so no existing
  test checks more or less. The stricter check runs in twins: a `test_<name>_strict.py` beside each of the 36 modules
  whose tests reach `compare_solutions` runs those tests again inside `strictly()` (`testkit/judge/strict.py`,
  `testkit/plugins/twins.py`), where every row of the model the oracle solved must hold on DeciDB's values; 823 twin
  items, none naming a defect of DeciDB. A test takes its CLI from its parametrization (`mode_cli`, indirect), a
  direct-solve suite declares `usefixtures("unforced_solver")`, and a `with_env` call that sets one mode reads
  `under(Mode(...))` (`testkit/harness/config.py`). Each tolerance literal whose value and reason match a name of
  `testkit/oracle/tolerance.py` takes that name, with the same value. The codemods are in `test/decide/tools/migrate/`.
  The scope suites state their cases with constructors over the language oracle (`testkit/oracle/scoped.py`,
  `testkit/cases/scoped.py`) and judge with it, and `suites/language/scope_oracle.py` does not exist, by the ruling of
  2026-11-29. Gates: Matrix, Goldens, Same queries and No product change; every START test keeps its id, its
  order and its outcome in the four modes; the side-by-side run gives the adapters and START's judges equal results on
  the suite's answers and on broken copies of them, the mutants of every reference are caught, and each query reaches
  DeciDB with START's command line and environment.
- **Phase 5: tiers and CI** (TEST-21). Five marks select parts of the suite, and none leaves a test out of a run
  that does not ask for it. `timing` (43 tests) and `smoke` (63 picks, one case per guide section, direct-solve rule,
  error phase and tested DIAGNOSE kind, and the strict twin of one of them: 64) are written on the tests;
  `large_scale` (10) marks the oracle-checked tests on thousands of rows. `workloads` (712) and `ci` (5,119 of 10,282)
  come from a rule over each test's fixtures, parameters, folder and code (`testkit/plugins/tiers.py`): `ci` leaves
  out a test that pins Gurobi, unsets the forced backend (`unforced_solver`), sets the backend in its own code, waits
  on a real clock, is `large_scale` or is a workload. `make decide-smoke` runs the smoke tier serially in about 4 s.
  `test/decide/modes.sh` is the one list of the four modes, which the matrix and the suite log's capture read. The
  workflow `.github/workflows/decide-tests.yml` builds on Linux on every push and runs the C++ and sqllogic tests and
  the `ci` tier with DeciDB on HiGHS; the oracle answers from gurobipy's bundled licence for the models built live
  and from `test/decide/ci/oracle_cache.v2.json` (191 entries, written by `make decide-ci-cache`) for the recorded
  ones. `make decide-extended` runs many fuzz seeds and the suite on the debug build. Gates: Matrix, Goldens, Same
  queries and No product change; every test keeps its id and outcome in the four modes; each changed test file
  differs only by its marks; every `-k` pattern of the repository selects the same tests; and a local stand-in for
  the runner (a fresh clone, no licence file, a new venv under the workflow's pins, only the committed cache) passes
  the `ci` tier with no skip and no cache miss. In that stand-in 9 of the 126 C++ cases fail with no Gurobi, so the
  workflow's C++ step waits for the owner (TEST-21).
- **Phase 6: cases as data** (TEST-22). The trial is the `when`, `var` and `obj` family.
  `testkit/cases/case.py` holds `RawCase`, a hand-written query with the function that fills its recorded model.
  `testkit/cases/engine.py` runs a case in its old test's order: execute, fetch, `create_model`, model, `solve()`, and
  `compare_solutions` with the same two keywords. `testkit/cases/build.py` holds the fuzzers' query builder (`Text`,
  `number`, `column`), and `cases/sqltext.py` their row renderers; the fuzzers generate byte-identical queries from
  them. Each of the family's 9 files holds a `CASES` table and one parametrized `test_case`, which
  `tools/migrate/to_cases.py` writes. 43 tests are cases, and an old id `F::N` is `F::test_case[N]`, twins alike. 7
  of the family's 50 tests stay functions: 5 in the 9 files (other parameters, or a fetch of another shape) and the
  tests of `test_mandatory_type.py` and `test_knapsack.py`. The 9 files go from 2,774 lines to 2,452 (11.6%; over
  the family, 57.3 lines per case to 50.9). `suites/tooling/test_language_oracle_cross_check.py` states each case's
  query in the language oracle: all 43 optima agree with the hand-built models within 1e-4, 42 bit for bit, and the
  43rd is `test_objective_with_constant_offset`, whose model leaves out the query's constant 100 on purpose. No
  `bugs.md` entry. Gates: Matrix, Goldens, Same queries, No product change, the fuzz identity, a static proof per
  case, and the old tests beside their cases under 9 mutants in the four modes. No arm lost waits for the owner, with
  the same queries on the same binary as its substitute. The lines fall by less than a quarter, so no further family
  converts (decision D10 of the phase): TEST-22 keeps the families open, and a new test may use `RawCase`.
- **Phase 7: completeness and recipes** (TEST-23). For five lists DeciDB keeps, a test fails when the suite's
  matching list disagrees: the direct-solve rules, read from the binary's `RULE_NAME` strings and the **Works** rows of
  `../direct_solve/README.md`, against `RULE_FIXTURES` (`suites/direct/test_rule_list.py`); the settings of
  `duckdb_settings()` against `SETTINGS` (`suites/messages/test_settings.py`); each row of `../language/errors.md`
  §1-§4 against a case that raises it, the test that reaches it or why no query does
  (`suites/messages/test_documented_errors.py`); the solver backends and model classes of the source text against
  the capability table of `../pipeline/07_solver/done.md` § Capabilities, each cell solved and judged or refused
  with its cause (`suites/pipeline/s07_solver/test_backend_conformance.py`); and the one-parameter aggregates of
  `duckdb_functions()` against a grid of 8 reducers at 20 places, each cell judged by the language oracle or raising
  its documented refusal (`suites/language/reducers/test_reducer_grid.py`). `testkit/cases/doc_tables.py` is the one
  reader of their doc tables. A test cites in a `Cites:` paragraph of a docstring or with `cites=` on a case record,
  and `tools/citations.py` writes [citations.md](citations.md), per guide section, decision and stage the tests that
  cite it and the gaps; the 82 language modules cite in their docstrings, and a test fails on one that does not.
  [coverage.md](coverage.md) keeps its prose and names no test; [design.md](design.md) and [recipes.md](recipes.md)
  join this folder. Its 7 test files hold 480 tests in each mode, all in `ci` but the 7 Gurobi cells. No existing
  test changes but by a docstring paragraph. Gates: Matrix and No product change; for the old tests, Same queries over
  START's files, every START id and `-k` selection kept, and the proof that the 82 edited modules equal START's once
  docstrings are dropped (their syntax trees compared). Adding a rule, a backend, a model class, an error, a setting
  or a reducer without its entry fails a named test, each tried by an edit in a clone.

## Rulings of 2026-11-24

The owner asked for the redesign to follow its plan, so each open decision took the plan's recommendation. The base
was settled the same day: `master`, `origin/master` and the redesign's branch all stood at `42d142acb4`.

- **Per-test timing.** It goes; `benchmark/decide/` owns performance.
- **TPC-H tests.** About 40 stay as workloads, for realistic data and sizes; the rest are restated on small datasets.
- **How far.** Phases 0 to 5 and 7 go ahead; Phase 6 starts with one family as a trial, and the trial decides the
  rest.
- **Built cases.** By default a meaning test states its case once, for the SQL and the oracle; a spelling test keeps
  its hand-written SQL.
- **One evaluator.** `_scope_oracle` retires behind the language oracle once both judge every scope test alike.
- **CI.** A workflow that needs no Gurobi licence runs the hermetic tests on every push.
- **The big move.** Phase 3 is one scripted commit, on a day agreed with the other developer, merged the same day.
- **Defects.** Each defect the stricter judge finds goes to [`../issues/bugs.md`](../issues/bugs.md), its test
  becomes a strict expected failure naming it, and the product is fixed on another branch.
- **Names.** `testkit/`, `suites/`, `language/`, `pipeline/s01_parser` to `s08_execution` and the rest, as in the
  target layout.

Two consequences, recorded with the rulings:

- **`-k` and the labels.** pytest's `-k` also matches the names of a test's marks, so removing the labels shrinks what
  a word from a label selects: `-k quadratic` 340 tests to 147, `-k error` 1,277 to 564, `-k correctness` 6,330 to
  7. The labels still go: from Phase 3 on, the folder says which feature a test covers, and folder names are `-k`
  keywords. Every `-k` pattern written in the repository (docs, skills, `CLAUDE.md`, scripts, the Makefile) selects
  the same tests before and after Phase 1, checked by collecting each on both trees. The README of `test/decide/`
  gives the numbers (§ Running Tests).
- **Tier markers.** Phase 1 registers no tier marker. Phase 5 registers each one with the first test that carries it,
  since a registration that no test uses is dead configuration.

## Rulings of 2026-11-26

The owner ruled that the redesign goes on as planned while no existing test changes its behaviour: every test keeps
its queries, data, assertions, tolerances, modes and outcome in the four modes. A move, a rename, a shared-code move,
an import rewrite or an equivalent mechanism is allowed when a gate proves it; a stricter check goes into a new test
beside the old one, never into an edit of it. Under this ruling Phase 4 keeps `compare_solutions` and its keywords,
puts the constraint check in twins, keeps the oracle's tolerances and the language oracle's strict-bound rule, and
tightens no tolerance; Phase 6 deletes an old test only for a case shown to check exactly what it checked.

It narrows two rulings of 2026-11-24, and sets one rule of Phase 6:

- **TPC-H tests.** They keep their data: a restatement on a small dataset changes a test's data, so none is made.
- **Built cases.** They are for new tests; an old test becomes a raw case, its hand-written SQL beside its own model.
- **The language oracle as a case's oracle.** It replaces a hand-built model only where the two optima are
  bit-identical.

## Rulings of 2026-11-29

- **One evaluator.** The scope suites move to the language oracle and `suites/language/scope_oracle.py` goes, with
  the tests that only compared it with the language oracle. The two evaluators agree on every answer DeciDB gives,
  in the four modes; an answer within float rounding of a clause's 1e-6 edge may be judged differently, because the
  scope oracle tested `lhs <= rhs + 1e-6` and the language oracle tests `lhs - rhs <= 1e-6`, each summing an
  instance's terms in its own order. The owner accepted that difference as the one exception to the ruling of
  2026-11-26.

## Known follow-ups

- The website's testing page quotes `test_var_boolean.py` with a stopwatch line that Phase 1 removes from the file
  (`build_time = time.perf_counter() - t_build`, in `context/website_src/pages/docs/testing.html` and the built
  `context/website/docs/testing.html`). It is left for the website's own branch; the file is now
  `suites/workloads/test_knapsack.py`.
- The website's testing page still puts the skip audit in `conftest.py`: the line "`test/decide/conftest.py`:
  `_DECLARED_SKIPS`, the skip audit" of `context/website_src/pages/docs/testing.html:278` and of the built
  `context/website/docs/testing.html:351`. Phase 2 moved the audit to `test/decide/testkit/plugins/skip_audit.py`,
  where the list is `DECLARED_SKIPS`. It is left for the website's own branch.
- The website's testing page still names the oracle's Gurobi wrapper by its old file: the line
  "`test/decide/solver/gurobi_backend.py`: the oracle's Gurobi wrapper" of
  `context/website_src/pages/docs/testing.html:122` and of the built `context/website/docs/testing.html:195`. Phase 2
  moved that file to `test/decide/testkit/oracle/solvers/gurobi.py`, and no file is left at the old path. It is left
  for the website's own branch.
- The website's testing page still describes the oracle cache of node ids, in the section "The oracle cache"
  (`context/website_src/pages/docs/testing.html:112-117`, built `context/website/docs/testing.html:185-190`). Phase 2
  keys an entry by the model a test builds (`test/decide/testkit/oracle/cache.py`), so these statements are false:
  an entry is keyed by the test's id and a hash of its source and the database file; a change to a test's body
  invalidates its entry; on a hit the model-building calls do nothing (they are recorded and checked as on a miss); a
  passing run of the whole suite removes the unused entries (only `make decide-test`, which passes `--oracle-prune`,
  does); a focused run passes `-k` or `-m` to keep them (no run without `--oracle-prune` prunes). It is left for the
  website's own branch.
- The website's testing page still names the oracle cache's old file and class: the line
  "`test/decide/oracle_cache.py`: `CachedOracleSolver`" of `context/website_src/pages/docs/testing.html:127` and of
  the built `context/website/docs/testing.html:200`. Phase 2 deleted that file: the cache is
  `test/decide/testkit/oracle/cache.py`, and the solver that consults it is `RecordingSolver` in
  `test/decide/testkit/oracle/recorder.py`. The line above it (`testing.html:125-126`, built 198-199) names
  `oracle_solver` among the fixtures of `test/decide/conftest.py`; it is now a fixture of
  `test/decide/testkit/plugins/oracle_session.py`. It is left for the website's own branch.
- The website's testing page still names `assert_infeasible`, which Phase 2 deleted, having no caller: the sentence
  "`assert_infeasible` checks that DeciDB reports the query infeasible or unbounded" of
  `context/website_src/pages/docs/testing.html:85` (built `context/website/docs/testing.html:158`), and the source
  line "`test/decide/comparison/compare.py`: `compare_solutions`, `assert_infeasible`" of `testing.html:120-121`
  (built 193-194). `compare_solutions` lives in `test/decide/testkit/judge/answer.py`. It is left for the website's
  own branch.
- The website's pages name files of the old test folder, which Phase 3 renames or deletes: 46 names in 8 pages of
  `context/website_src/pages/docs/` and in their built copies in `context/website/docs/` (counted on 2026-11-26). 36
  name files the move renames, whose new paths are in `test/decide/tools/rehome_map.json`, and 5 name forwarding modules
  it deletes, whose code is in `test/decide/testkit/` since Phase 2. `link_sources` in `context/website_src/build.py`
  links each name to the branch that `SOURCE_REF` names and fails the build on a full path that names nothing there, so
  a build from a branch that has the move fails on them. It is left for the website's own branch.
- `src/execution/operator/decide/physical_decide.cpp:629` says that `decidb_cli.py` strips the `DECIDB_STATUS` lines
  before stderr is classified. Phase 3 deletes that file: the harness lifts the marker out in
  `test/decide/testkit/harness/cli.py:239`, with `extract_status` of `test/decide/testkit/harness/output.py`. It is left
  for a product branch, since the redesign changes no file under `src/`.
- Three product changes would make the tests simpler. They touch `src/`, so they are outside the redesign: a
  machine-readable line naming what answered a query (Gurobi, HiGHS or a direct rule), as the `DECIDB_STATUS` marker
  does for the terminal status; a structured (JSON) model dump beside the text one; a listing of backends, rules and
  settings that SQL can read.
- The website's testing page still puts the brute-force judge in a file of the old folder: the line
  "`test/decide/tests/_brute_force.py`: `optimum`, `judge`" of `context/website_src/pages/docs/testing.html:176`.
  Phase 4 moved `judge` and `judge_rows` to `test/decide/testkit/judge/answer.py` (`judge` as `judge_assignment`);
  `optimum` stays in `test/decide/testkit/oracle/brute_force.py`. The page also describes `compare_solutions` as the
  check of an answer (lines 46, 76 and 120) without the twins that also check each answer against the oracle's whole
  model. It is left for the website's own branch.
