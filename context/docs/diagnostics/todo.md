# Query Diagnostics — open work

Current behavior is in each area's `done.md`. How to work and the checks are in
`../direct_solve/framework/todo.md` § How to work any task.

## DG-2 — A table-alias key names its instances briefly

- **Problem.** Under `per <table alias>`, `applies_to` lists every column of the table for each instance, so one
  row's key can run to dozens of values.
- **Decision needed.** What names an instance of a table-alias key in `applies_to`: the table's declared key, the
  kept row counted from 1, or every column as today.
- **Done when.** A `per <table alias>` test pins the chosen form and is judged by the elastic oracle;
  `./test/decide/run_tests.sh -k diagnose` passes.

## DG-3 — A key value with a comma reads as two values

- **Problem.** `applies_to` joins key values with `, ` and prints them bare, so the value `a, b` reads as two values.
- **Decision needed.** How `applies_to` keeps values apart: quote text values as SQL literals, or a `LIST` type.
- **Done when.** A test with a comma inside a key value pins the chosen form; `./test/decide/run_tests.sh -k
  diagnose` passes.
