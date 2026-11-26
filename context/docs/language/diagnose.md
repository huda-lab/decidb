# The DIAGNOSE prefix

`DIAGNOSE <query>` runs a DECIDE query and returns a relation describing the run instead of the query's rows. The
output schema and settings are in [guide.md §8](guide.md#8-diagnose). This file covers the semantics and where the
prefix is implemented. The engines that compute the findings are in `../diagnostics/`.

## Semantics

- **The prefix is the only trigger.** There is no automatic diagnosis, so an unprefixed query never pays for a
  diagnostic solve.
- **A bare failed query reports its state and stops**: `the DECIDE query is infeasible` or `… is unbounded`, with no
  suggestion. Naming the clause takes the diagnostic (elastic) solve, which runs only when asked.
- **The result is a relation**: one row per finding, real columns and types, like `EXPLAIN`, `DESCRIBE` and
  `SUMMARIZE`. It composes: `SELECT clause FROM (DIAGNOSE …) WHERE amount > 1000`.
- **A feasible query returns one row**, `state = 'feasible'`, all else NULL, so there is no second output path.
- **The query must contain exactly one DECIDE**, possibly inside a subquery. No DECIDE (*"DIAGNOSE needs a query with a DECIDE clause"*), a nested DECIDE, or sibling DECIDE subqueries (*"DIAGNOSE on
  more than one DECIDE clause is not supported"*) are refused at bind time, at the query: one relation cannot say which
  solve it describes.
- **There is no options syntax** (`DIAGNOSE (VERBOSE) …`).
- **Scoped clauses.** `clause` and `suggested_change` quote clauses in the EXPLAIN style
  ([explain.md](explain.md#rendering)). `group` holds the `per` key value of an expanded finding, one row per class
  (`edit_source = expanded_group`); a NULL key value prints as `NULL`. `scope` is `row`, or `keyed` for a keyed
  decision's escape count; a query-wide decision has one instance and reports no count.
- **Data checks still raise.** An objective that would be produced more than once fails before solving, under DIAGNOSE
  as without it ([guide.md §7.3](guide.md#73-data-checks)). An empty set skips its instance (D68). A variant is a
  finding of its own: its `group` is its class's key value and, where its class holds more than one, its own values
  (`a, 2`), and the row it is read at where two variants of a class differ only by the decision instance they read
  (`a, -2, row 1`).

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
