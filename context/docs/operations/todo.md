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

## WEB-5 — Rebuild the browser engine from the release

- **Problem.** The engine in `context/website/engine/` is version 1.0.1-dev1, so Run would answer as an older DeciDB
  than the page describes.
- **Change.** `DECIDB_REF=<the release's commit> context/website_src/wasm/build.sh`. Its first run downloads Emscripten,
  so ask the owner.
- **Needs.** REL-3.
- **Done when.** `PRAGMA version` in the browser names the release, and every runnable query on the site succeeds there
  with the recorded objective; a tie may give other rows. On the impossible query of the `DIAGNOSE` example, the
  browser offers the repair, applies it and gets an answer.

## WEB-6 — Build and review the site on the release

- **Problem.** The pages record what a binary printed, so the published site must be built by the one being released.
  Until then `context/website/` holds the pages, the engine and the `run.js` of 1.0, which work together, and
  `context/website_src/` holds the sources for the release. A build for review goes elsewhere: `SITE_OUT=<folder> python3
  context/website_src/build.py`.
- **Change.** Build with `DECIDB_BIN` set to the draft release's binary. Check links, 390 to 1920 pixels, the dark
  theme, the keyboard menu, and Safari and Firefox, where the runnable queries are untested.
- **Needs.** WEB-5 and WEB-8.
- **Done when.** The build has no failure, each check passes, and the owner has read the pages.

## WEB-8 — Lead the home page with decision-making

- **Decision needed.** The example that opens the page. The page presents DeciDB at CIDR (24 to 27 January 2027), so the
  owner checks the example and the draft with Azza, who presents it, before the page is final.
- **Problem.** The page opens with a knapsack, which is abstract, and then explains three clauses. A visitor does not
  learn that DeciDB is a database for making decisions, or which kinds of decision it supports. The goal is shown as
  `MAXIMIZE` alone, so `MINIMIZE` looks missing.
- **Recommendation.** Shift coverage: every shift gets the staff it needs, nobody works too many, and the cost is
  smallest. Anyone understands it, and its goal is a `MINIMIZE`. The example page of that name has no cost, so the
  query needs a cost column. This one is ready: the cheapest nurse of every shift would give Alice two shifts, so the
  best roster, 630 against 640 for the only other one, is not the obvious one, and asking for `= 2` instead makes the same query the
  `DIAGNOSE` example, whose repair is `= 1`.

  ```sql
  CREATE TABLE Availability (nurse VARCHAR, shift VARCHAR, cost INT);
  INSERT INTO Availability VALUES
      ('Alice', 'Saturday', 180), ('Alice', 'Sunday', 200), ('Bob', 'Saturday', 210),
      ('Bob', 'Monday', 190), ('Carol', 'Sunday', 270), ('Carol', 'Monday', 220);

  SELECT nurse, shift, cost, works
  FROM Availability
  DECIDE works BOOL
  SUCH THAT per shift: SUM(works) by (shift) = 1
        AND per nurse: SUM(works) by (nurse) <= 1
  MINIMIZE SUM(cost * works);
  ```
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
