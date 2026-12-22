# Operations — open work

Upkeep of the repository as a whole: releases, packaging and the docs across areas. The open work is one release that
does two things: master answers what the final paper shows, and the website describes that master. Its version is 1.1.0.

**The paper** is `context/website/assets/DeciDB_Paper.pdf` (CIDR 2027); sections, figures and tables below are its own.
"Master" is a build of local `master`, `build/release/decidb`.

How to work and the checks: [`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any
task in these todo files. The release steps are in [release_workflow.md](release_workflow.md). Publishing a release or
pushing to `master` is the owner's: a push that touches `context/website/**` publishes the site.

A **Decision needed** below is open until its task starts: the owner reviews the options and the recommendation then,
and nothing is built before the ruling. The website does not advertise the repository; it still offers the release
binaries and the build from source ([release_workflow.md](release_workflow.md) § Website download links).

## PAP-1 — Accept a decision's type without parentheses

- **Problem.** The paper writes `decide per depotID: open BOOL` in every query and in its grammar (§3.1). Master
  accepts only `open(BOOL)` and raises a syntax error. The queries of Figures 1, 2 and 11 and all 22 in `conciseness/`
  fail for this reason. With `(TYPE)` written in, the three figures run and the 22 parse.
- **Ruling (owner).** `x BOOL` is the spelling of the language, and in the end the only one. 1.1.0 also accepts
  `x(BOOL)`, so queries written for 1.0 run; SYN-1 in `../pipeline/01_parser/todo.md` takes it out in a later release.
- **Change.** The declarator in `third_party/libpg_query/grammar/statements/select.y`, rebuilt with
  `make grammar-build`. Both clause orders, every `per` form and several declarators in one list take it. Both
  spellings build the same parse node, so nothing after the parser knows which was written. Messages, `EXPLAIN` and
  `DIAGNOSE` quote the user's text; text DeciDB composes itself uses `x BOOL`. The ruling goes into
  `../language/decisions.md`.
- **Done when.** A test runs each spelling in both clause orders and under each key form, and ordinary SQL that
  aliases a column in those places is unaffected: `./test/decide/run_tests.sh -n 2 -k "clause_order or declarations"`.

## PAP-2 — Accept the paper's key spellings

- **Decision needed.** It reverses ruling S6, and adds a spelling beside ruling S1 (`../language/decisions.md`).
- **Problem.** The paper's grammar (§3.1) gives a key as a list, a list in parentheses, `*` or `()`. Master refuses two:
  `per *:` (*"'\*' in a per key is not a column or a relation"*) and `per (depotID):` (a syntax error). `per row` is
  master's written-out default, and the paper uses `per *` for it.
- **Options.**
  1. Accept `per *` as `per row`, and `per (a, b)` as `per a, b`.
  2. Accept only `per *`, which the paper explains and uses in running text; parentheses appear only in its grammar.
- **Recommendation.** Option 1: both name a key master already has, so each is one grammar alternative.
- **Change.** The `per` key of a declaration, a constraint and a reducer's argument, all three.
- **Needs.** PAP-1, which edits the same grammar rules.
- **Done when.** Each spelling gives the same model as the one it stands for, at all three places, and S1 and S6 state
  the ruling: `./test/decide/run_tests.sh -n 2 -k "declarations or scopes"`.

## PAP-3 — Say how many constraint instances a NULL omitted

- **Decision needed.** It widens ruling D90 (`../language/decisions.md`).
- **Problem.** The paper says DeciDB warns with a count of the instances omitted for missing data (§3.3). Master warns
  only when a clause loses all of them. With the capacity of `T3` set to NULL in Figure 1's data, `ship <= capacity`
  drops one of three instances and prints nothing; only `EXPLAIN ANALYZE` counts it.
- **Options.**
  1. One line per clause that skips any instance, with the count. Data with ordinary NULLs then warns on most queries.
  2. One line per query, with the total and a pointer to `EXPLAIN ANALYZE` for the clauses.
- **Recommendation.** Option 2. It is what the paper promises, and it stays one line whatever the query.
- **Change.** The solver path, which counts skipped instances for `EXPLAIN ANALYZE`. A rewritten query prints no
  warning (`../language/guide.md` § 7.4); the task states whether that stands.
- **Done when.** Tests cover a clause that skips some, all and no instances:
  `./test/decide/run_tests.sh -n 2 -k "variants_null_empty or messages"`.

## PAP-5 — Accept an expression as a frame's offset and stride

- **Decision needed.** Whether a column is accepted, or only a constant expression.
- **Problem.** The paper gives an offset and a stride as a data expression, over constants and stored columns
  (§3.3.2). Master takes one literal: `at(1+1 previous: x)` and `every 1+1` are syntax errors, and
  `at(lag previous: x)` with a column `lag` is refused as *"not a frame position"*.
- **Options.**
  1. Constant expressions only. The value is known when the query is bound, so the frame code stays as it is.
  2. Columns too. An offset differs by row, so where a range starts and ends is read per row at execution.
- **Recommendation.** Option 2 for a point (`at`) and a range's ends, as the paper states; a stride stays one constant
  expression for a range. If it does not fit one sitting, split the range's ends into a task of their own.
- **Change.** The frame grammar, its binder and `physical_decide_frames.cpp`. A NULL, negative or fractional offset has
  one ruling each, recorded in `../language/decisions.md`.
- **Needs.** PAP-1, which rebuilds the same grammar.
- **Done when.** The language oracle judges each form, with open and cyclic orders:
  `./test/decide/run_tests.sh -n 2 -k frames`.

## PAP-6 — Accept COUNT over decisions

- **Decision needed.** What `COUNT` of a decision means.
- **Problem.** The paper lists `count` with `sum`, `avg`, `min` and `max`, over a group and over a range (§3.3.1,
  §3.3.2). Master refuses it: *"COUNT over a decision is not supported"*, and *"which is not a reducer"* for
  `count(per K: x)`.
- **Options.**
  1. SQL's meaning: the number of rows where the argument is not NULL. A decision always has a value, so it is a count
     of the rows that hold one, known before the solve.
  2. Keep the refusal and record it in `../language/roadmap.md`.
- **Recommendation.** Option 1. DECIDE functions follow SQL, and it needs no solver variable. A reader who wants the
  number of chosen rows writes `SUM(x)`, and the guide says so.
- **Done when.** `COUNT` agrees with the language oracle per group, over a range and with `when` and `per` inside it:
  `./test/decide/run_tests.sh -n 2 -k "reducers or frames"`.

## PAP-7 — Move DECIDE below a join, or record that master does not

- **Decision needed.**
- **Problem.** The paper says the optimizer may move `decide` below a join when the query reads one side and the join
  neither filters nor duplicates its rows (§4.4.1). On master a DECIDE that reads only `Routes`, joined to `Regions`,
  stays above the join, also with the primary key, the foreign key and `NOT NULL` declared. Join ordering treats
  `DECIDE` as one relation (`../pipeline/05_optimizer/done.md`).
- **Options.**
  1. Build it as one transformation rule, proved from the declared keys, never from statistics.
  2. Leave the plan as it is, file the gap in `../pipeline/05_optimizer/todo.md`, and release without it.
- **Recommendation.** Option 2 for this release. It changes plans, not answers, and no measurement says what it saves.
- **Done when.** For option 2, the gap is a task in the optimizer's todo. For option 1, plan tests cover the move and
  each condition that makes it decline.

## PAP-8 — Check the paper's architecture and DIAGNOSE sections against the code

- **Problem.** The tasks above come from running the paper's queries and grammar. Sections 4.1 to 4.5 and 5 also
  describe how the system works, and no one has read them against master. Known to agree: `DIAGNOSE` on Figure 10's
  data suggests the paper's edit and its objective, 24,425, and on Figure 11 it returns the paper's columns and row.
- **Change.** Read each statement of sections 4 and 5 against the stage docs and the code. Each difference becomes a
  task in the todo of the area that owns it, or a line for the owner where the paper is the one that is wrong.
- **Done when.** Every paragraph of both sections has a verdict, and each difference is filed.

## PAP-9 — Put the paper's queries in the test suite as printed

- **Problem.** Figure 1's query is a test in master's spelling, not the paper's. Nothing runs Figures 2, 10 and 11,
  the benchmark queries of Appendix A or the 22 queries of `conciseness/` as printed, so the paper and master can part
  again unseen.
- **Change.** One module runs the text as printed: the four figures over their own data, judged by the oracle and, for
  `DIAGNOSE`, against the printed relation; the five benchmark queries over a small `partsupp`; the 22 comparison
  queries over small tables built for them, read from `conciseness/`. Figure 1
  prints `open` as `true` and `false` where DeciDB returns 1 and 0 (D93). Figure 2 has several best answers, so its
  objective is judged and not its rows.
- **Needs.** PAP-1.
- **Done when.** The module passes on both solvers, and a query that fails for a reason no task covers is a strict
  xfail with a bug of its own.

## PAP-10 — Commit the results behind the paper's speed figures

- **Problem.** The paper reports rewrites 19 to 342 times as fast as Gurobi at 204.8M rows, with 32 threads on both
  sides (§4.4.4). Its run, `direct_solve_20261111T053437Z.csv`, and the figure's data, `rewrite_benchmark.csv`, are in
  `context/reference/paper/direct_solve_figure/`, which git ignores, so they exist on one machine. The committed sweep,
  `direct_solve_20261102T124429Z.csv`, gives 7 to 277 times with 160 threads for DeciDB, and its README calls it the
  paper's.
- **For the owner.** Figure 6 says medians of three runs. In that file Gurobi has one run at 204.8M rows for `r1` and
  `s1`, and `s1` is the 342.
- **Change.** Copy both files to `benchmark/decide/results/direct_solve/`, with the run's manifest if the server still
  has it, and correct that folder's README. No new sweep is run for this.
- **Done when.** Each number of §4.4.4 can be computed from a committed file, and the README states the number of runs.

## PAP-11 — Bring the docs to the final paper

- **Problem.** The docs call the paper's figures and tables by an earlier draft's numbers (the unbounded `DIAGNOSE`
  example is Figure 11, and `../diagnostics/unbounded/done.md` calls it Figure 8), and the language guide describes
  the spellings of before PAP-1, PAP-2, PAP-3, PAP-5 and PAP-6.
- **Change.** Figure, table and section numbers across `context/docs/` and the test docstrings; the guide, errors and
  decisions pages for each language task that ships; every query in `context/docs/`, `README.md` and
  `tools/pythonpkg/README.md` in the `x BOOL` spelling; `README.md`'s list of papers, which lacks this one.
- **Needs.** PAP-1, PAP-2, PAP-3, PAP-5, PAP-6 and PAP-7 decided and shipped.
- **Done when.** `grep -rnE "paper's|Figure [0-9]+|Table [0-9]+" context/docs test/decide/suites` names nothing the
  final paper does not hold, and every example in `README.md` runs.

## SET-1 — Keep four settings, and name them for the user

- **Problem.** A user meets five settings and an environment variable. Their names come from the solver and the code
  (`decide_mip_gap`, `decide_l0_tolerance`, `diagnose_decide_infeasible_slack_scope`), two of them guard an internal
  limit, and the one most users need, the time limit, cannot be set from SQL. The final paper names none of them.
- **Ruling (owner, 2026-12-16).** A setting stays only where the right value depends on what the user wants, not on how
  DeciDB works. Four stay, under these names, and two go:

  | Today | Default | From 1.1.0 |
  |---|---|---|
  | `DECIDB_TIME_LIMIT` (environment) | 300 | `decide_time_limit`: seconds one solve may run, 300 |
  | `decide_mip_gap` | 0 | `decide_optimality_gap`: how far from the best an answer may be, 0 |
  | `diagnose_decide_infeasible_slack_scope` | `query` | `diagnose_detail`: `summary`, one repair per clause, or `full`, one per row or group |
  | `DECIDB_FORCE_SOLVER` (environment), `decide_direct_solve` | `auto` | `decide_solver`, SET-2 |
  | `decide_l0_tolerance` | 1e-4 | no setting: fixed at 1e-4; for smaller numbers a user writes `norm(1000 * e, 0)` |
  | `decide_frame_limit` | 10,000,000 | no setting: the memory limit, SET-3 |

- **Change.** This task does the first three rows and `decide_l0_tolerance`, in `decide_diagnostic.cpp`,
  `solver_config.hpp` and their callers. `DECIDB_TIME_LIMIT` goes, so the limit has one source, and the test fixtures
  set it in SQL. An old name is an unknown setting, with no alias. `context/docs/language/guide.md` gets one table of
  the settings, and the ruling goes into `../language/decisions.md`.
- **Done when.** `duckdb_settings()` lists the new names and none of the old, each setting's test covers its default, a
  value and a refused value, and no file outside the release notes holds an old name:
  `./test/decide/run_tests.sh -n 2 -k "settings or time_limit or mip_gap or slow_solves or trigger or norm"`.

## SET-2 — One setting for how a query is answered

- **Problem.** Two controls decide it. `decide_direct_solve` turns query rewriting off or makes it compulsory, and the
  environment variable `DECIDB_FORCE_SOLVER` names a solver and turns rewriting off too. A user who wants HiGHS for one
  query has to restart DeciDB.
- **Ruling (owner, 2026-12-16).** `decide_solver`: `auto` (default) rewrites the query where a rule applies and
  otherwise uses Gurobi if it is installed, else HiGHS; `gurobi` or `highs` always uses that solver. A solver that is
  not installed is refused when the value is set. `decide_direct_solve` stays as a switch for the tests, as
  `decide_debug` is, and no user page names it: `require` is how a test proves that a rule ran.
- **Change.** `SelectSolverBackend` and `decide_answer_choice.cpp` read the setting; `DECIDB_FORCE_SOLVER` goes, and the
  test fixtures and scripts that set it use the setting.
- **Needs.** SET-1.
- **Done when.** Each value is tested for the backend it runs and for rewriting, and
  `DECIDB_FORCE_SOLVER` is in no source file.

## SET-3 — Bound a frame by memory, not by a count

- **Problem.** A range frame is refused above 10,000,000 values. The cap protects memory, but it also refuses ordinary
  work: a rolling total over 50 rows of a table of 1,000,000 reads 50,000,000
  (`../performance/benchmarking/anr_scaling.md` raises the setting for this).
- **Ruling (owner, 2026-12-16).** `decide_frame_limit` goes. The frame's lists are reserved from DuckDB's buffer
  manager, so `memory_limit`, a setting a DuckDB user already has, bounds them, and its error reports a frame that
  does not fit.
- **Change.** `ListRangeWindows` in `physical_decide_frames.cpp`. The reservation is made before the work it covers, as
  the count is checked today, and released with the frame.
- **Done when.** The 50-row frame over 1,000,000 rows runs with no setting, a frame too large for a small `memory_limit`
  is refused before it is listed, and `decide_frame_limit` is gone: `./test/decide/run_tests.sh -n 2 -k frames`.

## WEB-1 — Show the DIAGNOSE relation of the release

- **Problem.** The site's build stops on master, because its pages and examples read 1.0.0's columns. The Apply button
  of the runnable queries looks for `suggested_change` too, so it would never appear.
- **Change.** `home.py`, `examples.py`, `docs_fixtures/diagnose.py`, the DIAGNOSE parts of `pages/docs/sql-users.html`
  and the `suggestions` method and `diagnosed` of `context/website/engine/run.js`. The text says what each column means
  as the paper's Table 3 does. A page runs `DIAGNOSE` by itself and discusses the relation it returns; the outer
  `SELECT state, clause, suggested_change ... WHERE clause IS NOT NULL`, which hid 1.0's other columns, goes. On master
  those three columns are `outcome, clause, repair`.
- **Done when.** The build on master runs every `DIAGNOSE` block, and on an impossible query the browser offers the
  edit, applies it and gets an answer. WEB-5 supplies the engine for that last check.

## WEB-2 — Describe the fourteen problem classes

- **Problem.** The site says nine classes need no solver. Master answers fourteen: A3, O2, R2, R3 and S4 are the others.
- **Change.** In `pages/docs/sql-users.html` a plain definition and a small query for each of the five. In
  `pages/docs/developers.html` a section each (shape, algorithm, why it is exact, cost), the rule
  table, the three plan shapes, and "Not built yet" with A4, A6 and D1. Every count of nine, the home page's too. Each
  rule's `definition.md` and `done.md` in `../direct_solve/rules/` is the source.
- **Done when.** Every class has a query whose `direct="RULE"` the build checks, and no page says nine.

## WEB-3 — Show the language of the release

- **Problem.** The SQL docs describe 1.0's spellings and limits.
- **Change.** Each language task that ships (PAP-1, PAP-2, PAP-3, PAP-5 and PAP-6) in the section of
  `pages/docs/sql-users.html` that owns it, with one query the build runs. The upgrading section of
  `pages/getting-started.html` says what differs from 1.0, and that `x(BOOL)` still runs and will go. Every query on the
  site, the runnable ones included, writes `x BOOL`.
- **Needs.** PAP-1, PAP-2, PAP-3, PAP-5 and PAP-6.
- **Done when.** Every form the guide shows is in a block the build runs.

## WEB-4 — Bring the developer page to the release

- **Problem.** The page describes 1.0.0, and its testing section describes the suite before its redesign. The server
  sweep it quotes, 7 to 277 times, is not the paper's.
- **Change.** The testing section from `../testing/README.md`, the benchmark section with the run of PAP-10, and what
  EXE-1 to EXE-5 change in the pipeline it describes. Wording that says "1.0" names the release the page describes. The
  page names no source file.
- **Needs.** PAP-10 and the EXE tasks.
- **Done when.** Each number on the page is in a committed result, and the page holds no path into the repository.

## WEB-5 — Rebuild the browser engine from the release

- **Problem.** The engine in `context/website/engine/` is version 1.0.1-dev1, so Run would answer as an older DeciDB
  than the page describes.
- **Change.** `DECIDB_REF=<the release's commit> context/website_src/wasm/build.sh`. Its first run downloads Emscripten,
  so ask the owner.
- **Needs.** REL-3.
- **Done when.** `PRAGMA version` in the browser names the release, and every runnable query on the site succeeds there
  with the recorded objective; a tie may give other rows.

## WEB-7 — Document the settings of the release

- **Problem.** The SQL docs have no section on settings. "A long solve" and "Problems that need no solver" name
  `DECIDB_TIME_LIMIT`, `decide_mip_gap` and `decide_direct_solve`, and the developer page names those and
  `DECIDB_FORCE_SOLVER`.
- **Change.** One short section in `pages/docs/sql-users.html`: each setting a user has, its default and when to change
  it, with one `SET` statement. The two sections above and the developer page use the new names, and the developer page
  lists the test switches.
- **Needs.** SET-1, SET-2 and SET-3.
- **Done when.** Every setting a page names exists in the release, which the build checks by running each `SET`.

## WEB-6 — Build and review the site on the release

- **Problem.** The pages record what a binary printed, so the published site must be built by the one being released.
- **Change.** Build with `DECIDB_BIN` set to the draft release's binary. Check links, 390 to 1920 pixels, the dark
  theme, the keyboard menu, and Safari and Firefox, where the runnable queries are untested.
- **Needs.** WEB-1 to WEB-5, WEB-7 and WEB-8.
- **Done when.** The build has no failure, each check passes, and the owner has read the pages.

## WEB-8 — Lead the home page with decision-making

- **Decision needed.** The example that opens the page. The page presents DeciDB at CIDR (24 to 27 January 2027), so the
  owner checks the example and the draft with Azza, who presents it, before the page is final.
- **Problem.** The page opens with a knapsack, which is abstract, and then explains three clauses. A visitor does not
  learn that DeciDB is a database for making decisions, or which kinds of decision it supports. The goal is shown as
  `MAXIMIZE` alone, so `MINIMIZE` looks missing.
- **Recommendation.** Shift coverage: every shift gets the staff it needs, nobody works too many, and the cost is
  smallest. Anyone understands it, and its goal is a `MINIMIZE`. The example page of that name has no cost, so the
  query needs a cost column.
- **Change.** `home.py`, in this order: what DeciDB is for, with the opening example; the kinds of decision problem it
  supports, each with a one-line case and a link to its example; one section on DeciQL with the three clauses, its goal
  card naming `MAXIMIZE` or `MINIMIZE`; problems that need no solver; `DIAGNOSE`, on the opening example too. The title
  and description of the page say the same thing. Copy is for the visitor.
- **Done when.** Azza agrees with the example and the draft, the build runs every query of the page, and the page reads
  well at 390 and 1920 pixels.

## WEB-9 — Publish the site without links to the code

- **Problem.** The published site advertises the repository: the menu, the footer and the developer page link to it.
  Local `master` names it only on the install page, in the three binary downloads and the `git clone` command
  (`release_workflow.md` § Website download links).
- **Change.** The owner pushes `master`, which publishes the pages.
- **Done when.** `grep -ro "github.com/huda-lab/decidb" context/website` finds those four and no other, and
  https://decidb.com/ shows the pages.

## REL-3 — Build the draft release

- **Problem.** A release needs a commit that passes everything, and Windows compiles only during a release.
- **Change.** On the chosen commit: the full gate and its modes, `build/release/test/unittest "[decidb]"`, and `python3
  scripts/check_portability.py`. Write the release notes: `x BOOL` as the spelling to write, with `x(BOOL)` going in a
  later release, the other spellings of the paper, the five problem classes, the `DIAGNOSE` columns and the settings by
  old and new name, and the fixes since 1.0.0. The owner then runs **DeciDB Release Build** with the version, which
  makes a draft; the wheels go to TestPyPI only.
- **Needs.** Every PAP, EXE and SOL task the owner keeps in this release.
- **Done when.** The draft holds three binaries that each solve a DECIDE query, and a wheel from TestPyPI installs and
  runs Figure 1 as printed.

## REL-4 — Publish the release, then the site

- **Problem.** `pip install decidb` serves the latest published release, and a site pushed first describes a DeciDB no
  one can install.
- **Change.** The owner publishes the draft, which sends the wheels to PyPI, and then pushes the site.
- **Needs.** REL-3 and WEB-6.
- **Done when.** `pip install decidb` gives the release, and https://decidb.com/ shows the pages of WEB-6.

## REL-5 — Update the Python formatter

- **Problem.** GitHub reports two high-severity alerts on `black==24.10.0` in `test/decide/requirements.txt`. Version
  26.10.1 closes both. The package formats the tests and is in no release.
- **Change.** Pin 26.10.1, and reformat only the files its newer style changes, in a commit of its own.
- **Done when.** `make format-check` reports what it reported before, and GitHub shows no open alert after the owner's
  push.
