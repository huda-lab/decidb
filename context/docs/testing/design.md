# The suite's design

How the Python suite of `test/decide/` is built: its layers, which oracle and judge a case takes, how a test names a
mode, the tiers, the lists that check themselves and the generated pages. Why the suite is built this way, its gates
and its phases are in [redesign.md](redesign.md); how a test is written, the fixtures and the cache in
[oracle.md](oracle.md); the scoping language's suite in [scope_suite.md](scope_suite.md); what to touch for each kind
of change in [recipes.md](recipes.md).

## Layers

The kit, `test/decide/testkit/`, is a layered architecture: each layer is a package that imports only the layers it
may use and never takes over their job, as in the product. The two bottom layers know nothing of each other.

| Package | Job | May use |
|---|---|---|
| `harness/` | start DeciDB, apply a mode, read back the rows, errors, warnings and dumps it printed | itself only |
| `oracle/` | say what the right answer is | itself only |
| `judge/` | compare what DeciDB printed with what is expected: answers, errors, invariants | `harness/`, `oracle/` |
| `cases/` | state a problem as data and render its SQL | the three above |
| `plugins/` | the pytest plugins `pytest.ini` loads with `-p` | every package of the kit |
| `suites/` | the tests, one folder per kind of promise; outside the kit | the kit |

The source of the contract is `testkit/layers.py`: its `LAYERS` table and six rules (layer, third-party, old path,
sys, init, cycle), checked by `python -m testkit.layers` from `test/decide` and by
`suites/tooling/test_testkit_layers.py`. It parses with `ast` and imports nothing, as import-linter does. Only
`oracle/solvers/` imports gurobipy, and only inside a function, so the kit imports where gurobipy is missing.

## The oracle ladder

A test uses the first rung that can state its problem. Each rung reads no SQL.

1. **The language oracle**, `oracle/language.py`: the reference evaluator of the whole language (variant signatures,
   reducers nested to any depth, frame selectors). The scope suites reach it through the constructors of
   `oracle/scoped.py` and the model of `cases/scoped.py`. It states no square and no count of nonzeros.
2. **Enumeration**, `oracle/brute_force.py`: every assignment of small whole-number domains, for products of
   decisions, `POWER`, an L0 count and `<>` over an `AVG`.
3. **A recorded model**: the test builds a solver model through `RecordingSolver` (`oracle/recorder.py`), which
   records each call as plain data (`oracle/model.py`); `oracle/solvers/gurobi.py` replays the record in gurobipy.
   `oracle/cache.py` keys a result by the record's content and the solve settings, so a test can move or take another
   name without solving again (oracle.md §3.4).
4. **A second path of DeciDB** (direct solve against the solver, one backend against the other), which says two paths
   agree and never that one is right.
5. **A stored baseline**, the golden model dumps of `golden/` (oracle.md §9), which say that the model changed and
   never that it is right.

A hand-computed answer is no rung (oracle.md §1).

## The judges

- **Answers**: `judge/answer.py` judges an answer in five steps (align the cells with the reference's variables, one
  value per variable, each value in its domain and bounds, every constraint, the optimum) against a `Reference`
  (`judge/reference.py`: `recorded`, `language`, `enumerated`) through an `Alignment` (`judge/alignment.py`). Both are
  Strategies. `judge` raises only the checks its caller names; `compare_solutions`, `judge_rows`, `judge_assignment`
  and `judge_language` are Adapters over it, each raising by its own fixed comparison. A twin, `test_<name>_strict.py`
  beside a module that calls `compare_solutions`, runs that module's tests again inside `strictly()`
  (`judge/strict.py`, `plugins/twins.py`), where every row of the oracle's model must hold too. `judge/mutants.py`
  breaks each reference in one stated way, so a judge that passes an answer against a mutant is caught (mutation
  analysis).
- **Tolerances**: `oracle/tolerance.py` names each one by the source of error it allows for (`SOLVER`, `ORACLE_GAP`,
  `TWO_GAPS`, …); a check takes a name, not a literal.
- **Errors**: `assert_error_at` (`cases/checked_cli.py`, over `judge/errors.py`) checks the kind, the place of the caret
  and one word, never the whole text (`../language/errors.md` rule 7).
- **Diagnoses**: `judge/invariants.py` holds what every DIAGNOSE finding must satisfy, whatever construct produced it.

## Cases

A case states a problem as data. `cases/case.py`'s `RawCase` is a hand-written query beside the function that fills its
recorded model, and `cases/engine.py` runs it in the steps of the test it states (oracle.md §3.10); a file of raw
cases holds a `CASES` table and one parametrized `test_case`. `cases/build.py` writes an expression twice, as SQL and as
the language oracle's node (the fuzzers' builder); `cases/sqltext.py` is the one renderer of a value as SQL;
`cases/doc_tables.py` is the one reader of a Markdown table of the docs. Old tests keep their hand-written form; any
other test may state its cases with any of these.

## Modes

The run's switches are one value, `RunConfig` (`harness/config.py`), parsed strictly once at configure time
(`plugins/run_config.py`). `test/decide/modes.sh` is the one list of the four modes (auto, off, serializer, highs);
`run_direct_matrix.sh` runs `make decide-test` in each and the C++ tests, and `capture_suite_log.sh` captures each. A
test that runs some queries under a mode of its own names it with `Mode` and `decidb_cli.under(Mode(...))`; a test on
several backends takes `mode_cli` by indirect parametrization; a direct-solve suite declares
`usefixtures("unforced_solver")`, so DeciDB picks its own backend whatever the run forces.

## Tiers

Five marks select parts of the suite, and none leaves a test out of a run that does not ask for it. `timing` (a test
that waits on a real clock), `smoke` (one case per guide section, direct-solve rule, error phase and tested DIAGNOSE
kind; `make decide-smoke`) and `large_scale` are written on the tests. `workloads` (the TPC-H copy, or
`suites/workloads/`) and `ci` come from a rule over each test's fixtures, parameters, folder and code,
`plugins/tiers.py`, whose docstring holds the rule: `ci` is every test that runs as the CI workflow runs it (DeciDB on
HiGHS, gurobipy's bundled licence, no network, no real clock). A test that pins Gurobi, unsets the forced backend or
names `DECIDB_FORCE_SOLVER` in its code is outside `ci`. `.github/workflows/decide-tests.yml` runs the tier on every
push (`test/decide/README.md` § CI).

## Lists that check themselves

For five lists DeciDB keeps, the suite keeps the matching list, and a test fails when the two disagree (a consistency
check between a registry and its documentation). Each reads DeciDB's list from the most direct source there is:

| DeciDB's list | Read from | The suite's list | Test |
|---|---|---|---|
| direct-solve rules | the binary: each `RULE_NAME` string between two NULs; `../direct_solve/README.md` § Status by class | `RULE_FIXTURES` (`suites/direct/rule_fixtures.py`) | `suites/direct/test_rule_list.py` |
| settings | `duckdb_settings()`, names holding `decide` or `decidb` | `SETTINGS` | `suites/messages/test_settings.py` |
| documented errors | `../language/errors.md` §1-§4, one row per message or cause | `CASES`, `REACHED_BY`, `NO_QUERY_REACHES` | `suites/messages/test_documented_errors.py` |
| backends and model classes | source text: `REGISTERED_BACKENDS` (`solver_registry.cpp`), the fields of `SolverModelClass` and `SolverConstructSupport` | the capability table of `../pipeline/07_solver/done.md` § Capabilities, `Solver`, `CLASSES` | `suites/pipeline/s07_solver/test_backend_conformance.py` |
| reducers | `duckdb_functions()`: each one-parameter aggregate, tried as a reducer | the grid's entries | `suites/language/reducers/test_reducer_grid.py` |

Neither SQL nor the binary lists a backend or a model class, so those are read from the source text, and an empty read
is an error that names the block it looked for. The errors test runs from the doc to the binary, never from `src/`'s
throw sites, which would be a list that grows with each message. The tables are read by `cases/doc_tables.py`.

The reducer grid departs from CLAUDE.md § Testing, which asks that a grid case reach a branch no other case reaches.
It is a category-partition grid (Ostrand and Balcer): 8 reducers × 20 places, one cell per (reducer, place) promise of
guide §5, so that a reducer is one entry and a place one row, and an aggregate of the catalog that DeciDB starts to
take fails the catalog test until it has its entry. Which cells reach a branch of their own is known only from a
coverage run, which is the owner's; until one shows a cell reaching no branch of its own, every cell stays.

## Citations and the generated pages

A test names what it pins: a `Cites:` paragraph in the docstring of a module, a `Test*` class or a `test*` function
(never a module's first paragraph), or `cites=` on a case record, labelled by its `name=`. A ref is `guide §N[.M]`, a
decision `D<n>` or `S<n>` of `../language/decisions.md`, or `stage NN`, which a module under `suites/pipeline/sNN_*/`
cites without writing it. Every test module under `suites/language/` cites, a twin aside. This is a requirements
traceability matrix, written from the tree:

- [inventory.md](inventory.md): every folder of the suite, what it tests and its files, from the folders' and modules'
  first docstring paragraphs (`tools/inventory.py`).
- [citations.md](citations.md): per guide section, decision and stage, the tests that cite it, and the gaps
  (`tools/citations.py`).

Both tools parse with `ast` and import nothing; a test in `suites/tooling/` fails when either page is stale, and each
tool's `--check` says so. Nothing reads a citation but the tool, so a citation changes no check.
