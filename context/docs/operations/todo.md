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

## PAP-12 — Correct the paper where it claims more than the code does

- **For the owner.** Only he edits the paper, and only if its text can still change. The full comparison is
  `../pipeline/architecture.md` §5; the sentences that claim more than master does, or something else:
  1. §5, twice: "DeciDB logs and raises an exception". It raises, and writes no log.
  2. §4.4.3: data conditions "are checked using database metadata", and a query that fails one keeps `decide`. Most are
     checked on the rows, inside the relational plan.
  3. §4.4.3 and §4.4.4: Q3's rewrite is one projection "without sorting, grouping, or aggregation". It also runs one
     aggregate, which checks that every row has an answer.
  4. Figure 6 and §4.4.4: medians "of three runs". Gurobi ran once on Q1A and Q2A at 204.8M rows, and Q2A is the 342×.
  5. §4.4.1: "The optimizer may move `decide` below a join". It does not; the move is future work
     (`../pipeline/05_optimizer/todo.md` § OPT-1), as §4.5.4 says of a related one.
- **Done when.** Each line is corrected in the paper or the owner leaves it.

## PAP-9 — Put the paper's queries in the test suite as printed

- **Problem.** Figure 1's query is a test in master's spelling, not the paper's. Nothing runs Figures 2, 10 and 11,
  the benchmark queries of Appendix A or the 22 queries of `conciseness/` as printed, so the paper and master can part
  again unseen.
- **Change.** One module runs the text as printed: the four figures over their own data, judged by the oracle and, for
  `DIAGNOSE`, against the printed relation; the five benchmark queries over a small `partsupp`; the 22 comparison
  queries over small tables built for them, read from `conciseness/`. Figure 1
  prints `open` as `true` and `false` where DeciDB returns 1 and 0 (D93). Figure 2 has several best answers, so its
  objective is judged and not its rows.
- **Done when.** The module passes on both solvers, and a query that fails for a reason no task covers is a strict
  xfail with a bug of its own.

## PAP-11 — Bring the docs to the final paper

- **Problem.** The docs call the paper's figures and tables by an earlier draft's numbers (the unbounded `DIAGNOSE`
  example is Figure 11, and `../diagnostics/unbounded/done.md` calls it Figure 8), and the language guide describes
  the language of before PAP-1, PAP-2, PAP-3, PAP-5 and PAP-6.
- **Change.** Figure, table and section numbers across `context/docs/` and the test docstrings; the guide, errors and
  decisions pages for each language task that ships; every query in `context/docs/`, `README.md` and
  `tools/pythonpkg/README.md` in the `x BOOL` spelling; `README.md`'s list of papers, which lacks this one.
- **Done when.** `grep -rnE "paper's|Figure [0-9]+|Table [0-9]+" context/docs test/decide/suites` names nothing the
  final paper does not hold, and every example in `README.md` runs.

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
- **Done when.** Every form the guide shows is in a block the build runs.

## WEB-4 — Bring the developer page to the release

- **Problem.** The page describes 1.0.0, and its testing section describes the suite before its redesign. The server
  sweep it quotes, 7 to 277 times, is not the paper's.
- **Change.** The testing section from `../testing/README.md`, the benchmark section with the paper's run
  (`benchmark/decide/results/direct_solve/README.md`), and the pipeline as `../pipeline/` describes it now. Wording that says "1.0" names the release the page describes. The
  page names no source file.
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
  lists the test switches. The names and defaults are in the guide (`../language/guide.md` §11). The usage text of
  `build.py` shows `DECIDB_FORCE_SOLVER=highs` as its example of `env=`; no variable chooses a solver now.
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
