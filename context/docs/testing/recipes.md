# Recipes: what to touch for each kind of change

For each kind of change to DeciDB: the files to touch, the test that fails until the change is complete, and the command
to run. How to write a test function, with a worked example, is [oracle.md](oracle.md) §7; the kit those tests use is
[design.md](design.md). Paths under `suites/`, `testkit/` and `tools/` are in `test/decide/`. Commands run from the
repository root after `make release`; the four modes of `test/decide/modes.sh` are no switch,
`DECIDB_TEST_DIRECT_SOLVE=off`, `DECIDB_VERIFY_SERIALIZER=1` and `DECIDB_FORCE_SOLVER=highs`.

After adding or moving a test module, rerun both generators and commit their pages, or `suites/tooling/` fails:

```bash
test/decide/.venv/bin/python test/decide/tools/inventory.py
test/decide/.venv/bin/python test/decide/tools/citations.py
```

## A language construct

- **Touch.** The layer that owns it in `src/` (parser, binder, canonicalizer, optimizer); its section of
  `context/docs/language/guide.md`, and `functions.md` or `scopes.md` for its semantics; a test module under the folder
  of `suites/language/` its promise belongs to; a row of `errors.md` for each refusal it adds; an entry of
  `test/decide/golden/corpus.sql` when it changes the model a query builds.
- **The test.** Each case judged by the first oracle rung that states it (design.md § The oracle ladder): the language
  oracle when it can, else enumeration, else a recorded model. The module's docstring ends with a `Cites:` paragraph
  naming the guide sections and decisions it pins; `test_every_language_module_cites_what_it_pins`
  (`suites/tooling/test_tools_citations.py`) fails until it does, and `test_the_citations_page_is_current` until the
  page is regenerated. A clause position a reducer can stand in also gets a place in the reducer grid (below).
- **Run.** `./test/decide/run_tests.sh -k <module>` in the four modes; `make decide-golden` and read any diff before
  regenerating (oracle.md §9).

## A rewrite or formulation branch

- **Touch.** The stage in `src/` and its `context/docs/pipeline/NN_*/done.md`; a test under `suites/pipeline/sNN_*/`
  that reaches the branch and fails when the branch is removed, naming the branch in its docstring, as
  `suites/pipeline/s05_optimizer/test_arms.py` and `s06_formulation/test_arms.py` do. The module cites its stage
  without writing it.
- **The test.** No list holds the branches: hand-remove the branch and see the test fail (CLAUDE.md § Testing). Its
  answer is judged against an oracle; the golden dumps show the model moved, never that it is right.
- **Run.** The focused tests in the four modes, `make decide-golden`, and lizard over the changed C++
  (`test/decide/.venv/bin/python -m lizard -l cpp <files>`).

## A direct-solve rule

- **Touch.** Follow `context/docs/direct_solve/architecture/rules.md`: the rule's `<id>_<slug>_rule.cpp` with its
  `RULE_NAME` constant, its entry in `direct_registry.cpp`, `context/docs/direct_solve/rules/<id>_<slug>/`, the class's
  row of `context/docs/direct_solve/README.md` § Status by class (its `Direct solve` cell starting `**Works**`), and a
  `RuleFixture` in `suites/direct/rule_fixtures.py`, whose `RULE_FIXTURES` drives the conformance suite.
- **The test.** `suites/direct/test_rule_list.py::test_the_binary_holds_the_rules_the_fixtures_name` fails while the
  binary holds a rule with no fixture, and `::test_the_readme_works_rows_are_the_fixtures_rules` while the README's
  **Works** rows and the fixtures differ.
- **Run.** `DECIDB_TEST_DIRECT_SOLVE=off make decide-test`, or `test/decide/run_direct_matrix.sh`.

## A solver backend or a model class

- **Touch.** `REGISTERED_BACKENDS` in `src/decidb/solver/solver_registry.cpp` and the backend's `ModelClasses()`; a row
  of the capability table in `context/docs/pipeline/07_solver/done.md` § Capabilities, each cell `solves` or `refuses`;
  `Solver` in `testkit/harness/config.py`, its CLI fixture in `conftest.py`, and `BACKENDS_WITH_CELLS` with a cell test
  in `suites/pipeline/s07_solver/test_backend_conformance.py`. A model class is a `bool <name> = false;` field of
  `SolverModelClass` (`src/include/duckdb/common/decide_solver_capabilities.hpp`), a column of the table, an entry of
  `CLASSES` (its query and the oracle's model) and, for a refusal, a cause of `errors.md` §3. A construct flag is a
  field of `SolverConstructSupport` and a line of the table "Construct flags declared today".
- **The test.** `test_the_registry_the_table_and_the_harness_name_the_same_backends` fails until the registry, the
  table, `Solver` and `BACKENDS_WITH_CELLS` agree; `test_the_table_has_a_column_for_each_model_class` until the
  field has its column; `test_the_construct_table_names_each_construct` until the flag is listed. Each cell then passes
  only when the backend solves or refuses as its cell says.
- **Run.** The conformance file, then `make decide-test` with the backend forced (`DECIDB_FORCE_SOLVER=<name>`); the
  golden check keeps one baseline per backend (oracle.md §9).

## A mode or a switch

- **Touch.** `testkit/harness/config.py`: the variable's name, its field of `RunConfig` and its strict parse, and a
  field of `Mode` when a test names it for its own queries; `testkit/harness/cli.py`, which hands it to DeciDB; a line
  of `test/decide/modes.sh` when the matrix runs it as a fifth mode; the rule of `testkit/plugins/tiers.py` when it
  chooses the backend; `test/decide/README.md` § Modes.
- **The test.** `suites/tooling/test_matrix_modes.py` fails when a switch of `modes.sh` is not one the kit reads, and
  `suites/tooling/test_testkit_modes.py` checks `Mode` and `under`. A test that needs a mode names it with
  `decidb_cli.under(Mode(...))`, never by setting the variable.
- **Run.** The tooling tests, then `test/decide/run_direct_matrix.sh`: every mode's total is the same.

## An error

- **Touch.** Raise it where the problem is found, with the exception class its cause names and one plain statement
  (`context/docs/language/errors.md` § How DECIDE throws an error); add its row to the table of its section, its key the
  message's first backticked span.
- **The test.** `suites/messages/test_documented_errors.py::test_every_row_has_one_entry_and_every_entry_a_row` fails
  until the row has one entry: an `ErrorCase` in `CASES` (a query with that one problem, its caret's text and a word of
  the row, and a `Mode` with its reason when only one mode raises it); else the existing test that reaches it in
  `REACHED_BY`; else, in `NO_QUERY_REACHES`, why no query does, naming its source. A message of a setting goes in §5 and
  is checked by the settings test.
- **Run.** `./test/decide/run_tests.sh -k test_documented_errors` in the four modes; a change to error paths alone runs
  only the error tests it touches (errors.md rule 7).

## A setting

- **Touch.** `config.AddExtensionOption` (most are in `src/decidb/diagnostics/decide_diagnostic.cpp`), with a name
  holding `decide` and a callback that refuses a value out of range; its refusal in `errors.md` §5; the guide section
  that documents it; a `Setting` in `SETTINGS` of `suites/messages/test_settings.py` (its default, a value it reads
  back, a value it refuses, and `cites=`).
- **The test.** `test_the_binary_and_the_list_name_the_same_settings` fails until the setting has its entry; each entry
  then starts at its default, reads back its value and refuses its out-of-range value.
- **Run.** `./test/decide/run_tests.sh -k test_settings`.

## A DIAGNOSE finding

- **Touch.** The diagnostics engine in `src/decidb/diagnostics/`; `context/docs/language/diagnose.md`; a test under
  `suites/diagnose/` that reads the finding through `suites/diagnose/relation.py`, and the reading of the finding's
  source kind there; a case of the kind marked `smoke`.
- **The test.** No list holds the kinds. A diagnosis a test reads is checked by `testkit/judge/invariants.py`, so the
  finding must blame a clause of the query as written, and `suites/diagnose/test_repair_sweep.py` requires an
  infeasible query to come back with a repair that makes it solve or a statement that it could not be analysed.
- **Run.** `./test/decide/run_tests.sh -k diagnose` and `make decide-smoke`.

## A reducer, or a place a reducer stands

- **Touch.** The binder and the rewrites that read it; `guide.md` §5; an `Entry` in
  `suites/language/reducers/test_reducer_grid.py` (its SQL over `{operand}`, the language oracle's statement, the
  places it refuses with their `errors.md` rows, and `cites=`). A position is a `Place`: a DECIDE body over `{r}`,
  its oracle statement, and the refusal every reducer gets there, if any.
- **The test.** `test_the_catalog_and_the_grid_name_the_same_reducers` fails while an aggregate of the catalog answers,
  or is refused by name, with no entry. A reducer that is syntax, as `norm` is, has `catalog=False` and no list behind
  it. Each cell answers as the language oracle says or raises its documented refusal, and
  `test_every_refusal_is_a_documented_row` ties each refusal to a row of errors.md.
- **Run.** `./test/decide/run_tests.sh -k test_reducer_grid` in the four modes.
