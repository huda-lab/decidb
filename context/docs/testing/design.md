# How the suite is built

The Python suite in `test/decide/`: where a test goes, how it decides an answer is right, how it runs under each mode,
and how it checks its own coverage. How to run it is `test/decide/README.md`; what to touch for each kind of change is
[recipes.md](recipes.md); the oracle, fixtures and cache in detail are [oracle.md](oracle.md).

## Which tool for which test

| What is checked | Tool | Where |
|---|---|---|
| A spelling parses or does not; an exact parse error | sqllogic | `test/decidb/*.test` |
| An internal contract SQL cannot show (a plan field that survives serialization, a registry, the direct IR) | C++ | `test/common/test_decidb_*.cpp` |
| What a query means, a mode, a message, DIAGNOSE, anything that needs a process | Python | `test/decide/suites/` |

The rest of this page is the Python suite.

## Where a test goes

`suites/` holds one folder per kind of promise:

| Folder | Holds |
|---|---|
| `language/` | What a query means, judged by an oracle: `declarations/`, `constraints/`, `objectives/`, `reducers/`, `frames/`, `scopes/`, `variants_null_empty/`, `functions/`, `sql_context/` |
| `pipeline/sNN_*/` | How a stage of the pipeline keeps its contract, one folder per stage with tests (`s01_parser`, ..., `s08_execution`) |
| `direct/` | Direct solve: the conformance suite over every rule, and `rules/` with one module per rule |
| `messages/` | Errors, warnings, EXPLAIN, settings |
| `diagnose/` | DIAGNOSE |
| `robustness/` | Fuzz smoke, fixed fuzz defects, edge cases |
| `workloads/` | TPC-H end to end |
| `tooling/` | The kit's own tests |

`language/` and `pipeline/` hold two kinds of test. A language test exists because the guide promises something: it
cites a guide section or a decision, and it survives any rewrite of the engine. A pipeline test exists because the code
has a branch: it names the stage and the branch, as `pipeline/s05_optimizer/test_arms.py` does, and it goes when the
branch goes. The folder tells a reviewer which of the two a deleted test was. A stage folder is `s05_optimizer` rather
than `05_optimizer` because a Python package name cannot start with a digit.

A support module sits in the folder of the tests it serves (`direct/oracle_common.py`, `diagnose/relation.py`).
`inventory.md` lists every folder and module.

## The kit's layers

`test/decide/testkit/` is a layered architecture: each package imports only the layers below it.

| Package | Job | May import |
|---|---|---|
| `harness/` | Start DeciDB, apply a mode, read back rows, errors, warnings and model dumps | itself |
| `oracle/` | Say what the right answer is | itself |
| `judge/` | Compare what DeciDB printed with what is expected: answers, errors, DIAGNOSE invariants | `harness/`, `oracle/` |
| `cases/` | State a problem as data and render its SQL | the three above |
| `plugins/` | The pytest plugins `pytest.ini` loads with `-p` | the kit |
| `suites/` | The tests (outside the kit) | the kit |

`testkit/layers.py` holds the table and its rules, and `suites/tooling/test_testkit_layers.py` checks them by parsing
every module with `ast`, as import-linter does. Only `oracle/solvers/` imports gurobipy, inside a function, so the kit
imports on a host without it. The kit needs Python 3.11 or newer.

## The oracle ladder

A test uses the first rung that can state its problem. No rung reads SQL, and a hand-computed number is no rung.

1. **The language oracle** (`oracle/language.py`): the reference evaluator of the whole language, with reducers nested
   to any depth and frame selectors. The scope suites reach it through `oracle/scoped.py` and `cases/scoped.py`. It
   states no square and no count of nonzeros.
2. **Enumeration** (`oracle/brute_force.py`): every assignment over small whole-number domains, for products of
   decisions, `POWER`, an L0 count, `<>` over an `AVG`.
3. **A recorded model**: the test builds a gurobipy model through `RecordingSolver` (`oracle/recorder.py`), which
   records each call as plain data (`oracle/model.py`); `oracle/solvers/gurobi.py` replays the record.
4. **A second path of DeciDB** (direct solve against the solver, one backend against the other): it shows that two
   paths agree, never that either is right.
5. **A stored baseline**, the golden model dumps of `golden/`: they show that a model changed, never that it is right.

## The cache

`oracle/cache.py` keys an oracle result by content: the recorded model, its solve settings and the text of the replay
file. Two tests that build one model share an entry, a test can move or take another name without solving again, and
any change to a model solves it again. Only definite results (optimal, infeasible, unbounded) are stored. xdist workers
report their entries to the controller, which merges and writes the file once. `make decide-test` passes
`--oracle-prune`, which drops the entries a passing run of the whole suite did not use; no other run prunes.

The key holds neither the gurobipy version nor host-level Gurobi parameters. After a gurobipy upgrade, delete
`results/oracle_cache.v2.json` once.

## The judge

`judge/answer.py` judges an answer in five steps against a `Reference` (`judge/reference.py`: a recorded model, the
language oracle, an enumeration), through an `Alignment` (`judge/alignment.py`) that pairs DeciDB's cells with the
reference's variables:

1. align the cells with the reference's variables;
2. one value per variable (a keyed or query-wide decision shows one value across its class);
3. each value in its domain and bounds;
4. every constraint holds;
5. the objective reaches the optimum.

`judge` raises the checks its caller names, and fails a check it names but cannot decide (a completion with no
backend, a reference with no model): a judgment that cannot decide never passes. `compare_solutions`, `judge_rows`,
`judge_assignment` and `judge_language` are Adapters over it, each raising what its comparison raises.

`judge_against_oracle` judges DeciDB's rows, lined up by the test's alignment (`judge/alignment.py`), against the
whole model the oracle solved, every check enforced. A test that builds a gurobipy model of its query calls it, or
`compare_solutions`, which checks the objective and then calls it with `by_data`. Every test runs inside `strictly()`
(`judge/strict.py`, an autouse fixture in `conftest.py`), which records the model of each oracle solve so the judgment
can read it. `by_data` pairs the rows with the oracle's data by rank: each data row starts with the columns the answer prints beside its decisions, in
the order it prints them, and further fields are model inputs the answer does not print. A pair is checked over the
printed columns; a data row narrower than them is a finding.

A test never sees a known bug and passes. A test that reproduces one asserts the correct behavior and carries
`@pytest.mark.xfail(strict=True, reason="BUG-<n>: ...")`, naming an open entry of `../issues/bugs.md`; once the bug is
fixed the xfail passes and fails the run.

`judge/mutants.py` breaks each kind of reference in one stated way, and `plugins/judge_mutants.py` (loaded with `-p`)
checks that the judge rejects every mutant (mutation analysis of the judge itself).

Tolerances are named by the source of error they allow for, in `oracle/tolerance.py` (`SOLVER`, `ORACLE_GAP`,
`FLOAT`, ...). A check takes a name; a constant measured on one rule's cases sits in the file's register with its
value.

Errors are judged by kind, caret and one word with `assert_error_at`, never by their whole text
(`../language/errors.md`). `judge/invariants.py` holds what every DIAGNOSE finding must satisfy.

## Cases as data

A case states a problem once. `cases/case.py`'s `RawCase` is a hand-written query beside the function that fills its
recorded model; `cases/engine.py` runs it, and a file of raw cases holds a `CASES` table and one parametrized
`test_case`. `cases/build.py` writes an expression twice, as SQL and as the language oracle's node (the fuzzers'
builder). `cases/sqltext.py` is the one renderer of a Python value as SQL, and `cases/doc_tables.py` the one reader of a
Markdown table of the docs. A test may state its cases with any of these or by hand.

## Modes

The run's switches are one value, `RunConfig` (`harness/config.py`), parsed once at configure time by
`plugins/run_config.py`, which refuses an unknown value. `test/decide/modes.sh` is the one list of the four modes:

| Mode | Switch |
|---|---|
| auto | none |
| off | `DECIDB_TEST_DIRECT_SOLVE=off` |
| serializer | `DECIDB_VERIFY_SERIALIZER=1` |
| highs | `DECIDB_FORCE_SOLVER=highs` |

A test that runs some queries under a mode of its own names it: `decidb_cli.under(Mode(...))`. A test on several
backends takes `mode_cli` by indirect parametrization. A direct-solve module declares
`pytestmark = pytest.mark.usefixtures("unforced_solver")`, so DeciDB picks its own backend whatever the run forces.

## Tiers

Five marks select parts of the suite; none leaves a test out of a run that does not ask for it.

| Mark | Set by | Selects |
|---|---|---|
| `smoke` | written on the test | one case per guide section, direct-solve rule, error phase and DIAGNOSE kind (`make decide-smoke`) |
| `timing` | written on the test | tests that wait on a real clock |
| `large_scale` | written on the test | oracle-checked tests on hundreds to thousands of rows |
| `workloads` | `plugins/tiers.py` | tests on the generated TPC-H copy, or under `suites/workloads/` |
| `ci` | `plugins/tiers.py` | tests that run on HiGHS with gurobipy's bundled licence, no network and no real clock |

`pytest.ini` passes `--strict-markers`, so a mark it does not register fails collection. Which feature a test covers is
said by its folder and its citations, not by a mark.

## Lists that check themselves

For each list DeciDB keeps, the suite keeps the matching list, and a test fails when the two disagree:

| DeciDB's list | Read from | The suite's list | Test |
|---|---|---|---|
| direct-solve rules | the binary (each `RULE_NAME` between two NULs) and `../direct_solve/README.md` § Status by class | `RULE_FIXTURES` in `suites/direct/rule_fixtures.py` | `suites/direct/test_rule_list.py` |
| settings | `duckdb_settings()`, names holding `decide` or `decidb` | `SETTINGS` | `suites/messages/test_settings.py` |
| documented errors | `../language/errors.md` §1–§4 | `CASES`, `REACHED_BY`, `NO_QUERY_REACHES` | `suites/messages/test_documented_errors.py` |
| backends and model classes | `REGISTERED_BACKENDS` and the fields of `SolverModelClass` and `SolverConstructSupport` in the source | the capability table of `../pipeline/07_solver/done.md` § Capabilities | `suites/pipeline/s07_solver/test_backend_conformance.py` |
| reducers | `duckdb_functions()`: each one-parameter aggregate, tried as a reducer | the grid's entries | `suites/language/reducers/test_reducer_grid.py` |

Neither SQL nor the binary lists a backend or a model class, so those are read from the source text; an empty read is
an error. The errors test runs from the doc to the binary, never from `src/`'s throw sites, which would be a list that
grows with each message.

The reducer grid departs from `.claude/CLAUDE.md` § Testing, which asks that a grid case reach a branch no other case
reaches. It is a category-partition grid (Ostrand and Balcer): 8 reducers × 20 places, one cell per (reducer, place)
promise of guide §5, so a new reducer is one entry and a new place one row, and an aggregate DeciDB starts to accept
fails the catalog test until it has its entry.

## Citations and the generated pages

A test names what it pins: a `Cites:` paragraph in the docstring of a module, class or function, or `cites=` on a case
record. A citation is `guide §N[.M]`, a decision `D<n>` or `S<n>` of `../language/decisions.md`, or `stage NN`, which a
module under `suites/pipeline/sNN_*/` cites by its folder. Every module under `suites/language/` cites.
Two tools write the pages from the tree, parsing with `ast`:

- [inventory.md](inventory.md): every folder of the suite, what it tests and its files (`tools/inventory.py`);
- [citations.md](citations.md): per guide section, decision and stage, the tests that cite it, and what nothing cites
  (`tools/citations.py`).

`suites/tooling/` fails when either page is stale.

## Always-on checks

Every query the harness runs fails its test on an internal error or an internal name in the output (the leak guard). A
warning a test does not declare fails it. The skip audit (`plugins/skip_audit.py`) fails a run on a skip whose reason
`DECLARED_SKIPS` does not list, and lists every xfail with its reason, so an open bug stays in view in every run.
