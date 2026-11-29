# Testing — open work

Open work on the test suite: the phases of its redesign, one task each, and coverage gaps, one section each. Coverage
that exists is in [inventory.md](inventory.md) (the tests of each folder) and [citations.md](citations.md) (what they
pin, and the gaps), and why it is tested as it is in [coverage.md](coverage.md) and [scope_suite.md](scope_suite.md);
the redesign's design, gates and rulings are in [redesign.md](redesign.md). How to work and the checks:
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

## TEST-20 — Phase 4: the coverage runs

- **Problem.** Phase 4 is in (`redesign.md` § Phases), with the scope suites on the language oracle by the ruling of
  2026-11-29. Its gate No arm lost has not run: its two coverage runs take about 2.5 h each, and a long CPU-bound run
  waits for the owner.
- **Change.** The coverage runs on the commit before Phase 4 and on its last, compared with
  `test/decide/coverage_report.py compare`.
- **Needs.** The owner.
- **Done when.** The coverage compare shows no arm lost.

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
  `coeff_fn`. That takes 29 to 46 lines per case outside the trial family, against 5 to 6 in the table-driven
  families, and each restatement can drift from the SQL. In the trial family (`when`, `var` and `obj`) a case takes 50.9
  lines, and the old function it restates 57.3.
- **Change, done.** The trial family: `RawCase` and its engine in `testkit/cases/`, 43 tests as cases in 9 files
  (`tools/migrate/to_cases.py`), the language oracle checked against each case's hand-built model
  (`suites/tooling/test_language_oracle_cross_check.py`), and the fuzzers' builder in `testkit/cases/build.py`. The
  lines fall by 11.6%, under the quarter that would carry the phase on to the next family, so it stops after the trial
  ([`redesign.md`](redesign.md) § Phases).
- **Change, still open.**
  - The families after the trial: `per` (46), `quadratic` and `min_max` (35), `cons` (29), then `abs`, `bilinear`,
    `avg`, `norm`, keyed and query-wide decisions, each repeating the trial's steps when its measurement allows.
  - The language oracle as the oracle of a case whose optimum it matches bit for bit, with one hand-built model per
    construct kept in `suites/tooling/`.
  - Named datasets; the Built kind, for new tests; the value-to-SQL renderers still written inside test files, which
    give way to `cases/sqltext.py` as their families convert; any hand-built model the cross-check finds wrong.
  - TPC-H tests keep their data ([`redesign.md`](redesign.md) § Rulings of 2026-11-26), so the 409 test functions
    that read TPC-H tables only move: about 40 stay in `suites/workloads/`.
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
- **Needs.** The owner's review of the trial's map from old tests to cases, and the No arm lost run (TEST-20).
- **Done when.** Per family: the gates Matrix, No arm lost, Broken on purpose and No product change, and the map from
  old tests to cases reviewed with the owner.

## TEST-23 — Phase 7: completeness and recipes

- **Problem.** The case tables of the old tests carry no `cites=`, so [citations.md](citations.md) knows them only
  through their modules' docstrings, and 39 guide sections, decisions and stages are cited by no test (its § Gaps).
  The scripts that ran once before the redesign stay in the tree, with their test, until the redesign reaches
  `master`.
- **Change, done.** Five lists DeciDB keeps are checked against the suite's: the direct-solve rules, the settings, the
  documented errors, the solver backends with the model classes each takes, and the reducers with the places each may
  stand. Citations attach by `Cites:` paragraphs and `cites=`, and `tools/citations.py` writes citations.md;
  coverage.md keeps its prose; [design.md](design.md) and [recipes.md](recipes.md) join this folder
  ([`redesign.md`](redesign.md) § Phases).
- **Change, still open.**
  - Per-case `cites=` on the old tables (`Case` of `suites/language/cases.py`, the case records of
    `suites/direct/rules/`, the `RawCase` tables of Phase 6): a field there changes old test code, so it waits for
    those tables to be stated as Phase 6's cases (TEST-22). `tools/citations.py` reads any call's `cites=` and needs no
    change then.
  - The `norm(e, 2)` and `norm(e, 0)` entries of the reducer grid, once the language oracle states a square and a count
    of nonzeros.
  - The 39 refs of citations.md § Gaps. Most are pinned by tests outside `suites/language/` (DIAGNOSE, EXPLAIN, the
    parser), whose modules cite in their docstrings as the language modules do.
  - Docstrings whose references are stale, each a docstring fix: `test_variant_instances.py` cites D77 for data terms
    "summed into one" (D77 is the frame rule, and D83 says the opposite); `test_scoped_constraints.py` calls a `when`
    that keeps no row an error (D4, retired; D68 says no constraint); `test_deck_examples.py` cites D8 and D18, both
    retired; `test_per_clause.py` says NULL keys form "a class of their own" where its test asserts no class;
    `test_correlated_subquery.py` cites "B.5 / D3", and D3 is the clause-shapes ruling; "paper §3.2.1" in
    `test_column_as_bound.py` and `test_correlated_subquery.py` is the paper's numbering, and the "§10.2" of
    `test_by.py` and `test_bare_clauses.py` and the "§10.1" of `test_variant_signatures.py` name no guide section;
    the table of `guide.md` §7.2 gives D81 for "a row in no class … raises nothing", and D81 is the two-level
    objective. The folder line of `suites/pipeline/s07_solver/__init__.py` does not name the backend conformance
    suite.
  - The CI oracle cache: 74 lookups (66 models) of the reducer grid and the 3 HiGHS "solves" models of the conformance
    suite miss `test/decide/ci/oracle_cache.v2.json`, so a `ci` run solves them live, inside the bundled licence's
    limits. `make decide-ci-cache` on a host with a full licence adds them.
  - The Gurobi cells of the conformance suite skip as "Gurobi not available" only where gurobipy is missing: with
    gurobipy and no licence, `decidb_cli_gurobi` does not skip, and they fail as every test on that fixture does.
    They are outside `ci`.
  - `.claude/CLAUDE.md` § Testing, `AGENTS.md` § Testing and the orchestrate and phase skills point to recipes.md and
    design.md.
- **Left by Phase 5.** No test reaches DIAGNOSE's `rigid_conflict` kind (`suites/diagnose/relation.py` reads it), so
  the smoke tier has no case for it. `.claude/CLAUDE.md` § Testing points to the tiers, which design.md § Tiers
  describes.
- **Left by Phase 4.** Three readings that only the language oracle states, and that DeciDB follows, have no test that
  pins them: a NULL in the objective's signature stops the query, a sum with no contributing row skips its clause, and
  an objective over zero rows gives an empty result.
- **Needs.** The redesign merged into `master` (TEST-19), for the deletion; Phase 6's cases on the old tables (TEST-22),
  for their `cites=`.
- **Done when.** The gates Matrix and No product change. With the redesign merged into `master`, the scripts that ran
  once and their tests are deleted, with their lines in the layouts of `test/decide/README.md` and `oracle.md`:
  `git ls-files test/decide/tools/migrate 'test/decide/tools/rehome*' 'test/decide/*/test_tools_rehome.py'` prints
  nothing.
