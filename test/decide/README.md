# DECIDE Test Framework

The pytest suite of DeciDB's DECIDE clause. A correctness test compares DeciDB's answer with an oracle that reads no
SQL: a gurobipy model written for the test, the reference evaluator of the language (`testkit/oracle/language.py`, which
the scope suites reach through the constructors of `testkit/oracle/scoped.py`) or enumeration
(`testkit/oracle/brute_force.py`). How the suite judges an answer, its fixtures and how to add a test:
[`context/docs/testing/oracle.md`](../../context/docs/testing/oracle.md). Which tests cover what:
[`context/docs/testing/inventory.md`](../../context/docs/testing/inventory.md). The redesign of the suite, its gates and
its phases: [`context/docs/testing/redesign.md`](../../context/docs/testing/redesign.md).

## Running Tests

Build first with `make release`: the suite runs `build/release/decidb` (`DECIDB_EXE_PATH` names another binary). From
the repository root:

```bash
make decide-test                                 # the golden model check, then the whole suite
make decide-smoke                                # the smoke tier, serially, in seconds
./test/decide/run_tests.sh                       # the suite alone
./test/decide/run_tests.sh -k bilinear           # tests whose name or file holds the text
./test/decide/run_tests.sh -k test_q01_knapsack_binary
./test/decide/run_tests.sh -m large_scale        # only the scale tests
./test/decide/run_tests.sh -m "not large_scale"  # every test but those
./test/decide/run_tests.sh -m "not timing"       # every test but those that wait on a real clock
./test/decide/run_tests.sh -m ci                 # the tier the CI workflow runs
./test/decide/run_tests.sh -m "not workloads"    # every test but those on the generated TPC-H copy
make decide-setup                                # create or refresh the virtualenv; runs no test
```

`run_tests.sh` creates `test/decide/.venv/` on first run, installs `requirements.txt` into it, stops unless gurobipy
can start a Gurobi environment, and runs pytest on `suites/`; its arguments go to pytest. Pass `-k` or `-m` to run part
of the suite.

Four tier marks select by what a test needs. `timing` is written on the tests that wait on a real clock, and `smoke` on
one case of each section of `context/docs/language/guide.md`, each direct-solve rule, each error phase of
`context/docs/language/errors.md` and each DIAGNOSE kind a test reaches; `make decide-smoke` runs them serially, and
needs a Gurobi licence as `make decide-test` does. The other two are set at collection by a rule over each test's
fixtures, parameters, folder and code (`testkit/plugins/tiers.py`, whose docstring holds the rule): `workloads` marks
the tests that read the generated TPC-H copy (`_oracle_db_path`) or live under `suites/workloads/`, and `ci` the tests
that run as the CI workflow runs them, with DeciDB on HiGHS, gurobipy's own licence, no network and no real clock. A
test that pins Gurobi, unsets the forced backend (`unforced_solver`), sets the backend in its own code or carries
`large_scale` stays out of `ci`. No mark leaves a test out of a run that does not ask for one.

`-k` matches text, ignoring case, in a test's name (its parameter id included), its file and folder, its class and the
names of the marks it carries. To run one file, name it: `-k test_min_max.py` selects the 57 tests of
`suites/language/reducers/test_min_max.py`. Folder names are `-k` words too: `-k s08_execution` selects the tests of
`suites/pipeline/s08_execution/`. So are tier names: `-k load` also selects every test marked `workloads`.

Measured on Phase 1's result (`ae0c55eb27`): at `42d142acb4` the tests also carried 37 feature labels as marks
(`var_boolean`, `cons_aggregate`, `correctness`, ...), which Phase 1 of the redesign removed. A `-k` word that is part
of one of those labels therefore selects fewer tests than it did there: `-k correctness` 7 tests instead of 6,330,
`-k error` 564 instead of 1,277, `-k quadratic` 147 instead of 340, `-k min_max` 104 instead of 322, and
`-k diagnostic`, which matched the label `query_diagnostics`, 483 instead of 678.

By default the tests run on 8 xdist workers. On 24 November 2026 the default run took 58 s for 8,512 tests on an 8-core
machine. `suites/pipeline/s08_execution/test_slow_solves.py`, whose tests wait on solver time limits, is about 10% of
the summed test time. Its tests, those of `suites/pipeline/s07_solver/test_time_limit.py` and the interrupt test of
`suites/pipeline/s08_execution/test_tree_evaluator.py` carry the `timing` mark, so `-m "not timing"` leaves out every
test that waits on a real clock.

```bash
DECIDE_TEST_JOBS=4 ./test/decide/run_tests.sh   # 4 workers
DECIDE_TEST_JOBS=0 ./test/decide/run_tests.sh   # serial, for readable output
./test/decide/run_tests.sh -n 2                 # an explicit -n always wins
```

Run serially to read one test's output uninterleaved, or to bisect an order-dependent failure.

## Modes

The suite runs under four modes, each set by one environment variable:

| Mode | Variable | Effect |
|---|---|---|
| auto | none | DeciDB picks its backend (Gurobi when available); direct solve is on |
| off | `DECIDB_TEST_DIRECT_SOLVE=off` | direct solve is off, so the solver answers |
| serializer | `DECIDB_VERIFY_SERIALIZER=1` | DuckDB serializes each bound plan, reads it back and runs the copy |
| highs | `DECIDB_FORCE_SOLVER=highs` | DeciDB solves with HiGHS |

DeciDB reads `DECIDB_FORCE_SOLVER` from its environment, so it reaches every query except those of a test that pins its
own backend (`decidb_cli_gurobi`, `decidb_cli_highs`). The wrapper (`testkit/harness/cli.py`) hands the other two to the
DeciDB process that runs each query, as startup commands (`SET decide_direct_solve`, `PRAGMA verify_serializer`), and
does the same for `DECIDB_TEST_DECIDE_DEBUG` (`SET decide_debug`; `chunk=1` makes the descent read one row at a time).
Three helpers are exceptions: `execute_interactive` and `execute_interrupted` start DeciDB without these settings and
without the serializer, and `execute_counting_cpu` skips the serializer. `dump_model` always runs with direct solve off,
since only the solver path builds a model.

A test that runs on more than one backend takes the CLI its parametrization names through the fixture `mode_cli`:
`@pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi", "decidb_cli_highs"], indirect=["mode_cli"])` gives it
each fixture's wrapper in turn, with that fixture's skip, and the fixture's name as the id
(`context/docs/testing/oracle.md` §3.3).

A test that runs some queries under a mode of its own names it with `Mode` (`testkit/harness/config.py`):
`decidb_cli.under(Mode(native=Native.OFF))` is a copy of the wrapper whose queries run with that mode's variable set,
and the variables the mode does not name as the wrapper has them. A module whose tests need DeciDB to pick its own
backend, whatever the run forces, declares `pytestmark = pytest.mark.usefixtures("unforced_solver")`.

`test/decide/modes.sh` is the one list of the four modes, each a label and its switch; `run_direct_matrix.sh` and
`capture_suite_log.sh` source it. `test/decide/run_direct_matrix.sh` runs the four modes, each as `make decide-test`,
and `build/release/test/unittest "[decidb]"`, and prints one line each; its logs go to `results/matrix_<time>/`.
`make decide-test-debug` runs the suite against `build/debug/decidb` with the timing tests' budgets multiplied by
`DECIDE_DEBUG_TIME_SCALE` (default 8).

## The Oracle and Its Licence

The oracle solves with gurobipy, so the suite needs a Gurobi licence (check it with `grbprobe`, or point
`GRB_LICENSE_FILE` at it). `run_tests.sh` stops when gurobipy cannot start an environment. On a host with no licence
file, gurobipy starts on the size-limited licence its wheel bundles, so `run_tests.sh` goes on, and a model past that
licence's limits fails at its solve. DeciDB runs every query on `decidb.db`, the TPC-H database committed
at the repository root (`DECIDB_DB_PATH` names another). The oracle reads the same data from `_tpch_oracle.duckdb`,
which the suite generates on first use with vanilla DuckDB (`CALL dbgen(sf=0.01)`); no test imports DeciDB's Python
package.

## CI

`.github/workflows/decide-tests.yml` runs on every push, on Ubuntu 24.04 with Python 3.14. It builds DeciDB (`make
release`), runs `build/release/test/unittest "[decidb]"`, the C++ and sqllogic tests, and then the `ci` tier with
DeciDB forced onto HiGHS: `run_tests.sh -m ci` with `DECIDB_FORCE_SOLVER=highs`. A step after the run fails it when
a test of the tier was skipped, since the skip audit accepts a skip for a missing licence: only an xfail stands for a
pass. On a failure the run keeps the junit report for 7 days.

The runner has no Gurobi licence, so `ci` leaves out every test that needs one or that the mode does not place on
HiGHS: a test that pins Gurobi, one that unsets the forced backend (`unforced_solver`, after which DeciDB picks
Gurobi where it is licensed), and one that sets or unsets the backend in its own code. It also leaves out the tests
that wait on a real clock (`timing`), which a shared runner does not keep, and the `workloads`, whose TPC-H copy is
generated with DuckDB's `tpch` extension, a download, and the `large_scale` tests, whose live oracle models are past
the bundled licence's limits. The rule is `testkit/plugins/tiers.py`.

The oracle answers from two sources. gurobipy's bundled licence solves the models that are built live, which are a few
rows each. The recorded models are answered from `ci/oracle_cache.v2.json`, a content-keyed cache (§ Oracle Cache)
committed beside the workflow: that licence solves at most 2,000 variables and 2,000 linear constraints (200 variables
when quadratic), and some of the models are larger. `make decide-ci-cache` writes the file from an empty one, so it
holds exactly the entries `-m ci` looks up. Run it on a host with a full licence after a change to an oracle model or
to `testkit/oracle/solvers/gurobi.py`, and commit the file; a stale entry is solved live, and fails only past the
limits.

`ci/constraints.txt` pins every package of the virtualenv (`pip freeze --exclude-editable`); the workflow hands it to
pip as `PIP_CONSTRAINT`, which both installs of `run_tests.sh` read. The bundled licence of gurobipy 13.0.3 expires on
2027-11-29; a newer pin in `ci/constraints.txt` renews it.

To run the tier as CI does, with an empty HOME and no licence file, on a copy of the committed cache (a run stores
its new entries in the file it is given):

```bash
T=$(mktemp -d); cp test/decide/ci/oracle_cache.v2.json "$T/"
env -u GRB_LICENSE_FILE -u GUROBI_HOME HOME="$T" DECIDB_FORCE_SOLVER=highs \
    test/decide/run_tests.sh -m ci "--oracle-cache=$T/oracle_cache.v2.json"
```

## Oracle Cache

The oracle's results are cached in `results/oracle_cache.v2.json`, keyed by the model each test builds: the sha256 of
the recorded model, its solve settings and the replay that solves it. Tests that build one model share its entry, a
renamed or moved test keeps its entries, and a changed model, or a change to the replay's file
(`testkit/oracle/solvers/gurobi.py`), solves again. `run_tests.sh` sets `PYTHONHASHSEED=0` unless the variable is set
already, because a few tests build their model in the order of a set, and so their key. The format, the merge of the
xdist workers' entries and the pruning rules: `context/docs/testing/oracle.md` §3.4. The cache of older commits,
`results/oracle_cache.json`, keyed by node id, is no longer read or written. The CI workflow reads a second cache of
the same format, `ci/oracle_cache.v2.json`, which is committed (§ CI).

Only `make decide-test` prunes the cache, by passing `--oracle-prune`: when its run of the whole suite passes, it drops
the entries no test of the run used. `run_direct_matrix.sh` runs `make decide-test` in each mode, so each mode prunes
the models that only the other modes reach, and the next run that reaches one solves it again. Every other run keeps
every entry: a focused run, a plain `run_tests.sh` and a capture. Each run ends with one line of counts, `DECIDE oracle
cache: N lookups, N hits, N misses, N stored, N pruned, N conflicts (results/oracle_cache.v2.json)`, followed by
`pruning done` or `pruning off: ` and the reason. `--oracle-cache=PATH` names another file. To force a full re-solve:

```bash
rm test/decide/results/oracle_cache.v2.json
```

`test/decide/results/` also holds what runs leave there: the `matrix_<time>/` folders of `run_direct_matrix.sh`, the
`suite_log_<hash>/` folders of `capture_suite_log.sh`, and the `perf_*.json` files of older runs.
`make decide-clean-results` deletes the `perf_*.json` files and the `matrix_*` folders. It keeps the oracle cache,
which spares the next run its solves, and the suite logs, since a suite log can be the baseline of a comparison;
`make decide-clean-results ORACLE_CACHE=1` deletes the oracle cache too, and `SUITE_LOGS=1` the suite logs.

## Golden Model Dumps

`make decide-test` first diffs the model DeciDB builds for each query of `golden/corpus.sql` against the committed
baselines, one per backend, and fails on any difference: two models can share every optimum, so only this check sees
a change to the model that keeps every answer. `make decide-golden` runs it alone. When a change is meant to move the
model, read the diff, then regenerate the baselines and commit them with the change:

```bash
test/decide/golden/capture.sh --solver gurobi
test/decide/golden/capture.sh --solver highs
```

More in `context/docs/testing/oracle.md` §9.

## Suite Log

A log of what every query of the suite prints, in each mode, so that a change can be measured against the output from
before it: each query must print what it printed then.

```bash
test/decide/capture_suite_log.sh capture                       # four modes into results/suite_log_<short hash>/
test/decide/capture_suite_log.sh capture --modes auto -k avg   # one mode, part of the suite
test/decide/capture_suite_log.sh capture --out DIR             # into DIR, for a second log of one commit
test/decide/capture_suite_log.sh compare OLD NEW [--again OLD_AGAIN] [--limit N]
```

**Capture.** `DECIDB_SUITE_LOG=<dir>` appends one JSON line per query the wrapper runs to its xdist worker's file
(`SuiteLog` in `testkit/harness/suite_log.py`, a query listener `testkit/plugins/run_config.py` registers): the mode,
the test, the environment the wrapper added, the SQL, the exit code, stdout and stderr. Each mode's folder also holds
`junit.xml`, `pytest.log` and a manifest of the commit and the binary. Only queries that go through the wrapper are
logged: `golden/capture.sh` and the fuzz runner call the binary themselves.

**Compare.** The compare (`testkit/harness/suite_log.py`, run by `capture_suite_log.sh compare`) pairs queries by SQL
and wrapper environment, never by test, and compares a query's runs as a set. What a run may vary (numbers past 6
places, row order, timings, temporary paths, and the values of a solve that every run stopped before proving an answer)
is listed in its docstring; any other change is a difference. No output states the objective, so a person reads each
difference. A query with several optimal answers can print another one in a second run of the same binary: `--again`
names a second log of OLD's commit, and an output either of OLD's runs printed counts as seen. The queries of
`test_descents_merged_from_real_threads_reach_the_optimum` are such queries: they read their rows on several threads,
and two captures of one commit print different optimal answers for them in every mode. The exit code is 0 with no
difference, 1 with some (a query or a mode only one log holds counts), and 2 when a log holds no mode.

## Coverage

`make decide-coverage` (8 minutes or more) builds an instrumented copy of DeciDB in `build/coverage`, runs the suite
with one profile per test (`run_coverage.sh`) and `unittest "[decidb]"` with one profile, and prints which branch
arms each test reaches and every arm no test reaches. `COVERAGE_SOURCES` names the instrumented files: by default the
direct-solve code and `decide_rewrite_rhs_bounds.cpp`. The report is `build/coverage/run/report.json`, and each run
replaces that folder (`COVERAGE_RUN_DIR` names another); `test/decide/coverage_report.py compare OLD_DIR NEW_DIR`
lists the arms one run reaches and the other does not.

## Fuzzers

`fuzz/` generates a query from each seed together with its reading in `testkit/oracle/language.py`, runs it on the CLI
and judges the answer against that reading. `make decide-test` runs a few seeds of each module
(`suites/robustness/test_fuzz_smoke.py`). For more, from `test/decide`:

```bash
.venv/bin/python -m fuzz nests --seed 1 --count 200
.venv/bin/python -m fuzz all --count 300 --solver highs
.venv/bin/python -m fuzz frames --count 20 --broken cyclic-ignored   # a wrong oracle: it must report mismatches
```

`make decide-fuzz` runs `FUZZ_COUNT` seeds of each module (default 1000) on DeciDB's own backend, then
`FUZZ_HIGHS_COUNT` (default 400) under HiGHS. Both fall inside the seed ranges `fuzz/known.py` records its failures
from, so only a new failure fails the run. `make decide-extended`, the extended tier for nightly and release runs, is
`decide-fuzz` and then `decide-test-debug`, the suite on the debug build (run `make debug` first); coverage stays
`make decide-coverage`.

The rest is in the docstring of `fuzz/__init__.py`.

## Adding a New Test

The steps, with a worked example: `context/docs/testing/oracle.md` §7. Write DECIDE in the current syntax
(`context/docs/language/guide.md`). Every query the wrapper runs fails its test on an internal error or an internal
name in the output.

Never assert on the wording of a message: it is reworded whenever it can be made clearer, and a test that matches the
old text stops checking anything. Assert an error by its kind and place with `assert_error_at`
(`context/docs/testing/oracle.md` §3.6). Read a solver's terminal status from `DeciDBCliError.status`, never from the
message. Only `execute` asks DeciDB for its `DECIDB_STATUS:` marker line: it keeps the line out of the error it raises
and puts the status in `DeciDBCliError.status`. The other `execute_*` methods ask for no marker: `execute_raw` and
`execute_script` check the number-range warning against the test's `expect_number_range` and take it out of stderr,
and the rest hand back stderr as DeciDB printed it.

## Layout

```
test/decide/
├── run_tests.sh            # virtualenv, licence check, pytest
├── modes.sh                # the four modes, each a label and its switch; sourced by the two scripts below
├── run_direct_matrix.sh    # the four modes and the C++ tests, one line each
├── capture_suite_log.sh    # capture the suite log in each mode; compare two logs
├── run_coverage.sh         # the suite with one coverage profile per test
├── conftest.py             # fixtures
├── pytest.ini              # registered markers, --strict-markers, pythonpath, the testkit plugins
├── coverage_plugin.py      # per-test coverage profiles, inert unless DECIDB_COVERAGE_DIR is set
├── coverage_report.py      # coverage report and comparison
├── testkit/                # the test kit: its layers, their import check (layers.py) and its plugins,
│                           # among them plugins/tiers.py, which marks the workloads and ci tiers;
│                           # the oracle cache is oracle/cache.py, and its session plugins/oracle_session.py;
│                           # the suite's named tolerances are oracle/tolerance.py, and oracle/evaluate.py
│                           # reads a recorded model at an answer; judge/answer.py is the one judge of an answer,
│                           # with judge/alignment.py and judge/reference.py, and judge/mutants.py the mutants of
│                           # its references, which plugins/judge_mutants.py runs when loaded with -p;
│                           # plugins/twins.py builds the twin modules, whose strict judgment is judge/strict.py;
│                           # the suite log's writer and compare are harness/suite_log.py; cases/ states a test
│                           # as data: cases/case.py's RawCase, run by cases/engine.py (oracle.md §3.10)
├── golden/                 # golden model dumps: corpus, baselines, check and capture
├── fuzz/                   # differential fuzzers
├── suites/                 # the tests, one folder per kind of promise (language/, pipeline/, direct/,
│                           # messages/, diagnose/, robustness/, workloads/, tooling/), with their support modules;
│                           # test_<name>_strict.py beside a module that calls compare_solutions is its twin, which
│                           # runs those tests again judged against the oracle's whole model (oracle.md §3.2)
├── ci/                     # the CI workflow's oracle cache and package pins (§ CI)
├── tools/                  # scripts of the suite's redesign; migrate/ holds the codemods of its Phases 1 and 4,
│                           # rehome.py the move of its Phase 3; inventory.py and citations.py write
│                           # context/docs/testing/inventory.md and context/docs/testing/citations.md
├── _tpch_oracle.duckdb     # the oracle's TPC-H data (generated, gitignored)
└── results/                # oracle_cache.v2.json and run logs (gitignored)
```
