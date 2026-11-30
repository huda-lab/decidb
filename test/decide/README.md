# DECIDE test suite

The pytest suite of DeciDB's DECIDE clause. A correctness test judges DeciDB's answer against an oracle that reads no
SQL. How the suite is built: [`context/docs/testing/design.md`](../../context/docs/testing/design.md). What to touch
for each kind of change: [`recipes.md`](../../context/docs/testing/recipes.md). The oracle, fixtures and adding a test
step by step: [`oracle.md`](../../context/docs/testing/oracle.md). Which tests cover what:
[`inventory.md`](../../context/docs/testing/inventory.md).

## Running tests

Build first with `make release`: the suite runs `build/release/decidb` (`DECIDB_EXE_PATH` names another binary). From
the repository root:

```bash
make decide-test                                 # the golden model check, then the whole suite
make decide-smoke                                # the smoke tier, serially, in seconds
./test/decide/run_tests.sh -k bilinear           # tests whose name, file or folder holds the text
./test/decide/run_tests.sh -k s08_execution      # a folder of the suite
./test/decide/run_tests.sh -m "not timing"       # every test but those that wait on a real clock
./test/decide/run_tests.sh -m ci                 # DeciDB on HiGHS, gurobipy's bundled licence
./test/decide/run_tests.sh -m large_scale        # only the scale tests
make decide-setup                                # create or refresh the virtualenv; runs no test
```

`run_tests.sh` creates `test/decide/.venv/` on first run with Python 3.11 or newer (the newest of 3.13, 3.12 and 3.11
on the PATH, or `DECIDE_PYTHON`), installs `requirements.txt`, stops unless gurobipy can start a Gurobi environment,
and runs pytest on `suites/`; its arguments go to pytest. A virtualenv made with an older Python is rebuilt.

`-k` matches text, ignoring case, in a test's name and parameter id, its file, folder and class, and the names of its
marks. The tier marks are listed in `design.md` § Tiers.

Tests run on 8 xdist workers by default:

```bash
DECIDE_TEST_JOBS=4 ./test/decide/run_tests.sh   # 4 workers
DECIDE_TEST_JOBS=0 ./test/decide/run_tests.sh   # serial, for readable output or an order-dependent failure
```

## Modes

| Mode | Variable | Effect |
|---|---|---|
| auto | none | DeciDB picks its backend (Gurobi when available); direct solve is on |
| off | `DECIDB_TEST_DIRECT_SOLVE=off` | direct solve is off, so the solver answers |
| serializer | `DECIDB_VERIFY_SERIALIZER=1` | DuckDB serializes each bound plan, reads it back and runs the copy |
| highs | `DECIDB_FORCE_SOLVER=highs` | DeciDB solves with HiGHS |

DeciDB reads `DECIDB_FORCE_SOLVER` from its environment, so it reaches every query except those of a test that pins
its own backend (`decidb_cli_gurobi`, `decidb_cli_highs`). The harness (`testkit/harness/cli.py`) hands the other two
to each DeciDB process as startup commands (`SET decide_direct_solve`, `PRAGMA verify_serializer`), and does the same
for `DECIDB_TEST_DECIDE_DEBUG` (`SET decide_debug`). `execute_interactive` and `execute_interrupted` start DeciDB
without these settings, `execute_counting_cpu` skips the serializer, and `dump_model` always runs with direct solve off,
since only the solver path builds a model.

`test/decide/modes.sh` is the one list of the four modes. `test/decide/run_direct_matrix.sh` runs `make decide-test`
in each mode and `build/release/test/unittest "[decidb]"`, prints one line each, and writes its logs to
`results/matrix_<time>/`. `make decide-test-debug` runs the suite against `build/debug/decidb` with the timing tests'
budgets multiplied by `DECIDE_DEBUG_TIME_SCALE` (default 8).

## The oracle and its licence

The oracle solves with gurobipy, so the suite needs a Gurobi licence (check it with `grbprobe`, or point
`GRB_LICENSE_FILE` at it). Without a licence file, gurobipy starts on the size-limited licence its wheel bundles, and a
model past its limits fails at its solve. DeciDB runs every query on `decidb.db`, the TPC-H database at the repository
root (`DECIDB_DB_PATH` names another). The oracle reads the same data from `_tpch_oracle.duckdb`, which the suite
generates on first use with plain DuckDB (`CALL dbgen(sf=0.01)`).

## Oracle cache

Oracle results are cached in `results/oracle_cache.v2.json`, keyed by the model a test builds: the sha256 of the
recorded model, its solve settings and the replay file (`testkit/oracle/solvers/gurobi.py`). Tests that build one model
share its entry, a renamed or moved test keeps its entries, and a changed model solves again. `run_tests.sh` sets
`PYTHONHASHSEED=0`, because a few tests build their model in the order of a set; another seed only costs solves. The
key holds no gurobipy version: after upgrading gurobipy, delete the file once.

Only `make decide-test` prunes, by passing `--oracle-prune`: when its run of the whole suite passes, it drops the
entries the run did not use. Every other run keeps every entry. Each run ends with one line of counts (lookups, hits,
misses, stored, pruned, conflicts). The format and the merge of the workers' entries are in `oracle.md` §3.4.

```bash
rm test/decide/results/oracle_cache.v2.json    # force a full re-solve
make decide-clean-results                      # delete the matrix logs; ORACLE_CACHE=1 and SUITE_LOGS=1 add those
```

## Golden model dumps

`make decide-test` first diffs the model DeciDB builds for each query of `golden/corpus.sql` against the committed
baselines, one per backend, and fails on any difference: two models can share every optimum, so only this check sees a
change to a model that keeps every answer. `make decide-golden` runs it alone. When a change is meant to move a model,
read the diff, then regenerate and commit the baselines with the change:

```bash
test/decide/golden/capture.sh --solver gurobi
```

```bash
test/decide/golden/capture.sh --solver highs
```

More in `oracle.md` §9.

## Suite log

A log of what every query of the suite prints, in each mode, so a change can be measured against the output from
before it.

```bash
test/decide/capture_suite_log.sh capture                       # four modes into results/suite_log_<short hash>/
test/decide/capture_suite_log.sh capture --modes auto -k avg   # one mode, part of the suite
test/decide/capture_suite_log.sh compare OLD NEW [--again OLD_AGAIN] [--limit N]
```

A capture sets `DECIDB_SUITE_LOG=<dir>`, and the harness appends one JSON line per query (mode, test, environment, SQL,
exit code, stdout, stderr). The compare pairs queries by SQL and environment, never by test; what a run may vary
(numbers past 6 places, row order, timings, temporary paths) is in the docstring of `testkit/harness/suite_log.py`. A
query with several optimal answers can print another in a second run of the same binary: `--again` names a second log
of OLD's commit, and an output either run printed counts as seen. Exit code 0 means no difference, 1 some, 2 a log
with no mode. `golden/capture.sh` and the fuzz runner call the binary themselves and are not logged.

## Coverage

`make decide-coverage` (8 minutes or more) builds an instrumented DeciDB in `build/coverage`, runs the suite with one
profile per test (`run_coverage.sh`) and `unittest "[decidb]"`, and reports which branch arms each test reaches and
every arm no test reaches. `COVERAGE_SOURCES` names the instrumented files (default: the direct-solve code and
`decide_rewrite_rhs_bounds.cpp`). The report is `build/coverage/run/report.json` (`COVERAGE_RUN_DIR` names another
folder); `test/decide/coverage_report.py compare OLD_DIR NEW_DIR` lists the arms one run reaches and the other does
not.

## Fuzzers

`fuzz/` generates a query from each seed with its reading in `testkit/oracle/language.py`, runs it and judges the answer
against that reading. `make decide-test` runs a few seeds of each module (`suites/robustness/test_fuzz_smoke.py`). From
`test/decide`:

```bash
.venv/bin/python -m fuzz nests --seed 1 --count 200
.venv/bin/python -m fuzz all --count 300 --solver highs
```

`make decide-fuzz` runs `FUZZ_COUNT` seeds of each module (default 1000) on DeciDB's own backend, then
`FUZZ_HIGHS_COUNT` (default 400) under HiGHS, inside the seed ranges `fuzz/known.py` records its failures from, so only
a new failure fails. `make decide-extended`, for nightly and release runs, is `decide-fuzz` then `decide-test-debug`
(run `make debug` first). The rest is in the docstring of `fuzz/__init__.py`.

## Writing a test

The steps, with a worked example, are `oracle.md` §7; write DECIDE in the current syntax
(`context/docs/language/guide.md`). Assert an error by its kind and place with `assert_error_at`, never by its wording.
Read a solver's terminal status from `DeciDBCliError.status`, never from the message: only `execute` asks DeciDB for
its `DECIDB_STATUS:` marker line, keeps it out of the error it raises, and puts the status in `DeciDBCliError.status`.

## Layout

```
test/decide/
├── run_tests.sh            # virtualenv, licence check, pytest
├── modes.sh                # the four modes, each a label and its switch
├── run_direct_matrix.sh    # the four modes and the C++ tests, one line each
├── capture_suite_log.sh    # capture the suite log in each mode; compare two logs
├── run_coverage.sh         # the suite with one coverage profile per test
├── conftest.py             # fixtures
├── pytest.ini              # registered marks, --strict-markers, pythonpath, the kit's plugins
├── coverage_plugin.py      # per-test coverage profiles, inert unless DECIDB_COVERAGE_DIR is set
├── coverage_report.py      # coverage report and comparison
├── testkit/                # the kit: harness/, oracle/, judge/, cases/, plugins/ (design.md § The kit's layers)
├── suites/                 # the tests, one folder per kind of promise (design.md § Where a test goes)
├── golden/                 # golden model dumps: corpus, baselines, check and capture
├── fuzz/                   # differential fuzzers
├── tools/                  # inventory.py and citations.py write the generated pages; twins.py the twin modules
├── _tpch_oracle.duckdb     # the oracle's TPC-H data (generated, gitignored)
└── results/                # oracle_cache.v2.json and run logs (gitignored)
```
