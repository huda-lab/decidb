# The DIAGNOSE prefix

`DIAGNOSE <query>` runs a DECIDE query and returns a relation describing the run instead of the query's rows. The
output schema and settings are in [guide.md §8](guide.md#8-diagnose). This file covers the semantics and where the
prefix is implemented. The engines that compute the findings are in `../diagnostics/`.

## Semantics

- **The prefix is the only trigger.** There is no automatic diagnosis, so an unprefixed query never pays for a
  diagnostic solve.
- **A bare failed query reports its outcome and stops**: `the DECIDE query is infeasible` or `… is unbounded`, with
  no suggestion. Naming the clause takes the diagnostic (elastic) solve, which runs only when asked.
- **The result is a relation**: one row per finding, real columns and types, like `EXPLAIN`, `DESCRIBE` and
  `SUMMARIZE`. It composes: `SELECT clause, repair FROM (DIAGNOSE …) WHERE kind = 'add offset'`. Its columns, the
  `kind` values and how `applies_to` names instances are in [guide.md §8.1](guide.md#81-what-it-returns).
- **An edit's number is in its repair text**, as the user would retype it (`x <= 5` → `x <= 12`, `x >= hi` →
  `x >= hi - 4`). The repair is the edit; a reader that wants the number reads it against the clause, as the tests do
  (`suites/diagnose/relation.py`, `amounts`).
- **A feasible query returns one row**, `outcome = 'feasible'`, all else NULL, so there is no second output path. A
  failure no engine traces to a written rule returns one row the same way, with its outcome and no reason text.
- **The query must contain exactly one DECIDE**, possibly inside a subquery. No DECIDE (*"DIAGNOSE needs a query with a DECIDE clause"*), a nested DECIDE, or sibling DECIDE subqueries (*"DIAGNOSE on
  more than one DECIDE clause is not supported"*) are refused at bind time, at the query: one relation cannot say which
  solve it describes.
- **There is no options syntax** (`DIAGNOSE (VERBOSE) …`).
- **Scoped clauses.** `clause` and `repair` quote clauses in the EXPLAIN style ([explain.md](explain.md#rendering)).
  Under the `expanded` slack scope a clause reports once per class, kept row or variant it stands for, each named in
  `applies_to` (guide §8.1).
- **Data checks still raise.** An objective that would be produced more than once fails before solving, under DIAGNOSE
  as without it ([guide.md §7.3](guide.md#73-data-checks)). An empty set skips its instance (D68).

## Implementation

The prefix follows `SUMMARIZE` (one grammar alternative and a flag) rather than `EXPLAIN` (its own statement node and
an options syntax DIAGNOSE does not need).

| Layer | What it does |
|---|---|
| Grammar | `DIAGNOSE SelectStmt` on `VariableShowStmt` (`variable_show.y`), `is_diagnose` on `PGVariableShowSelectStmt`, `DIAGNOSE` in `reserved_keywords.list` |
| Parser | `TransformShowSelect` makes a `ShowRef` with `ShowType::DIAGNOSE`; the existing `'(' VariableShowStmt ')'` production gives `FROM (DIAGNOSE …)` |
| Binder | `Binder::BindDiagnose` (`bind_showref.cpp`) binds the inner query, requires exactly one `LogicalDecide`, sets `diagnose`, wraps the plan in `LogicalDecideDiagnose` |
| Logical plan | `LogicalDecide::diagnose` is a property of the statement, never read from a session setting; `LogicalDecideDiagnose` owns the schema |
| Execution | The tree's `diagnose` flag arms the engines and reports findings instead of raising; `PhysicalDecideDiagnose` emits them |

Tests: `suites/diagnose/test_trigger.py`, `suites/diagnose/test_infeasible_findings.py::TestDiagnoseRelationShape`.
