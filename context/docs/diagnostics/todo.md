# Query Diagnostics — open work

Current behavior is in each area's `done.md`. How to work and the checks are in
`../direct_solve/framework/todo.md` § How to work any task.

## DG-1 — The diagnosis relation matches the paper's Table 2

- **Problem.** DIAGNOSE returns `state, clause, suggested_change, amount, total, scope, edit_source, group, row`
  (`GetDecideDiagnoseSchema`, `decide_diagnostic.cpp`). The paper (CIDR 2027, §5, Table 2, Figures 7 and 8) defines
  `outcome, clause, repair, kind, applies_to, objective`. An `=` repair's `amount` has no sign (BUG-58).
- **Ruling (owner, 2026-12-01).** DeciDB matches the paper:
  - `outcome` VARCHAR, `clause` VARCHAR, `repair` VARCHAR, `kind` VARCHAR, `applies_to` VARCHAR, `objective` DOUBLE.
    `amount`, `total`, `scope`, `edit_source`, `group` and `row` go; the number of an edit is in its repair text.
  - Infeasible edit row: `clause` as written; `repair` the rule after the edit; `kind` `add offset` for a data-derived
    bound, `change literal` for a constant in the query, whatever the scope.
  - `applies_to`: `all` in the default `query` scope. Under `expanded`, the class's constraint-key values (`D1`;
    `(D1, R2)` for a composite key), or the kept row counted from 1 for a row-wise clause.
  - A clause that can only be deleted (`<>`, `IN`): `kind` `remove rule`, `repair` NULL.
  - A bound no assignment can reach (`sum(x) >= inf`): `kind` `change literal`, `repair` the clause with that bound
    as a `<bound>` placeholder.
  - Final row of an infeasible diagnosis: `outcome` and `objective` only, `objective` the optimum once every edit
    applies; `+inf` or `-inf` when the edited query is unbounded.
  - Unbounded: one row per unbounded decision. `clause` the declaration as written (`per routeID: ship(INT)`);
    `repair` the rule to add (`per routeID: ship <= <cap>`); `kind` `add bound`; `applies_to` the unbounded
    instances' decision-key values, `all` when every instance is unbounded, row numbers counted from 1 for a
    decision with no `per` key; no final row. The escape-rate slices and the settings
    `diagnose_decide_escape_rate`, `diagnose_decide_categorical_ratio` and `diagnose_decide_min_categories` go.
  - Feasible, undiagnosed, and "loosening cannot restore feasibility": one row, `outcome` only.
  - `diagnose_decide_infeasible_slack_scope` stays.
- **Done when.** Figures 7 and 8 print as the paper shows them; the elastic oracle reads each edit's number from
  its repair text and judges one weight reading (`infeasible/done.md` § Scale-normalized editable weights); the
  BUG-58 xfail passes without its mark; `./test/decide/run_tests.sh -k diagnose` and
  `build/release/test/unittest "[decidb]"` pass.
