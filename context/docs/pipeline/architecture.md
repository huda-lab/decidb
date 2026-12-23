# System architecture

How DeciDB attaches to DuckDB, and the shape of the whole DECIDE path. For the
stage-by-stage detail see each stage's `done.md` (the stage table is in
[`../README.md`](../README.md));
for the file map see [`code_structure.md`](code_structure.md); for one query
walked end to end see [`trace_life_of_a_query.md`](trace_life_of_a_query.md).

---

## 1. Integration with DuckDB

DeciDB extends DuckDB's parser and planner to inject a new operator. It registers:

- **Reserved keywords** — `DECIDE`, `SUCH` (as in `SUCH THAT`), `MAXIMIZE`, `MINIMIZE`.
- **Gated tokens** — `WHEN_DECIDE`, `PER_DECIDE`, `PER_DECIDE_PAREN`, `PER_DECIDE_ROW`, `BY_DECIDE`, `AT_DECIDE`,
  `OVER_DECIDE` and `WITHIN_DECIDE`, which the lexer emits only inside a DECIDE clause, so the clause's words never
  collide with SQL's `CASE ... WHEN`, a column named `per`, `GROUP BY`, `AT TIME ZONE` or a window's `OVER`.
- **Grammar productions** — `decide_clause`, `decide_declaration`, `decide_body`,
  `decide_tail`, `decide_constraint_item`, `decide_objective_item`, `decide_scope`,
  `decide_by`.
- **Transformer rules** — parsed nodes into the `SelectNode`'s `ParsedDecide` and a
  scoped reducer's `DecideReducerExpression`.
- **A logical operator** — `LogicalDecide`, serialized by generated code.
- **An optimizer pass** — `DecideOptimizer`.
- **A physical operator** — `PhysicalDecide`.

The design goal is to keep core DuckDB changes small and DeciDB's own code
cohesive. Standard SQL is unaffected: the DECIDE-specific tokens are gated, every
grammar conflict DECIDE introduces is keyed on a DECIDE token, a decision's type is read
as a name rather than a keyword (DuckDB quotes every keyword it prints), and the DECIDE
members of a stored `SELECT` are written only when set, so a file DuckDB wrote loads.
DuckDB's own suite (`build/release/test/unittest "test/sql/*"`) is the check.

### Edits to existing DuckDB code

Direct solve (`../direct_solve/`) replaces a DECIDE node with ordinary DuckDB operators, so its plans are only as cheap
as DuckDB's own rules and operators make them. Ten edits to DuckDB make a plan the rules build run as DuckDB would run
the same answer written as SQL. The first eight name nothing of DECIDE; each helps any query that has the shape it
handles, and a standard query returns the same rows. The last two hook direct solve's own passes into unused-column
removal, and a standard query reaches neither.

- **`CaseSimplificationRule` (`optimizer/rule/case_simplification.cpp`).** It evaluates a constant `WHEN` with
  `ExpressionExecutor::TryEvaluateScalar`. When the evaluation fails (an overflow, a bad cast) the check stays in the
  `CASE` and raises at run time, on the rows that reach it, as `ConstantFoldingRule` leaves an expression it cannot
  evaluate. Reason: the throwing `EvaluateScalar` would raise while planning, even over no rows and for a row an earlier
  `WHEN` takes, and the rewriter runs on direct plans, whose checks are `CASE`s that must raise only where they are
  chosen. The edit changes when an error is raised, not whether.
- **`StatisticsPropagator::PropagateExpression` for a `CASE` (`optimizer/statistics/expression/propagate_case.cpp`).**
  It propagates the `WHEN` checks first, then calls `CaseSimplificationRule::Simplify`, the fold the rule applies. A
  check the statistics prove false or NULL is erased. A check they prove true becomes the `ELSE` and ends the checks.
  When no check is left the `CASE` is its `ELSE`, and the expression is propagated again as that `ELSE`. A check that
  fails to evaluate stays and raises at run time, as in the rule. Reason: DuckDB folds a constant in the statistics
  handler that proves it (conjunction, comparison) and never reruns the expression rewriter after statistics, so a
  `CASE` whose check is proved only by statistics, such as `x IS NULL` over a NOT NULL column, would keep the check
  and evaluate it per row. A direct plan builds such checks for every nullable input, and its columns are often NOT
  NULL. `Simplify` is shared with the rule so the two folds cannot differ.
- **`ArithmeticSimplificationRule` (`optimizer/rule/arithmetic_simplification.cpp`).** For a FLOAT or DOUBLE expression
  it removes `x * 1.0`, `1.0 * x`, `x / 1.0` and `x - 0.0`. It matches `/` and the floating types
  (`IntegerOrFloatingTypeMatcher`, `matcher/type_matcher.hpp`) as well as the integer ones. Reason: these are the
  identities that hold bit for bit under IEEE 754 for every `x`, the sign of zero, NaN, the infinities and NULL
  included. `x + 0.0` is not one (`-0.0 + 0.0` is `+0.0`), nor is `x * 0.0` (`x` may be NaN or infinite), nor `x - -0.0`
  (it is `x + 0.0`), so those stay. DuckDB's rule set otherwise matches integer types only, and a direct plan computes
  in DOUBLE.
- **`StatisticsPropagator::PropagateStatistics` for a comparison join
  (`optimizer/statistics/operator/propagate_join.cpp`).** It changes a condition written IS NOT DISTINCT FROM to `=`
  when the statistics of neither side can hold a NULL. Reason: two keys that cannot be NULL are not distinct exactly
  when they are equal, and the perfect hash join takes only `=`.
- **`PerfectHashJoinExecutor` (`execution/operator/join/perfect_hash_join_executor.cpp`).** It takes the LEFT and SINGLE
  joins, the joins that keep every probe row, as well as the inner join, on one integer `=` condition. The build table
  has one slot past the build range, NULL in every column. A probe row whose key is NULL, outside the range or absent
  from the build reads that slot, and every probe row stays. A build side with duplicate keys still falls back to the
  hash join, so a SINGLE join's more-than-one-row error is still raised there. Reason: the class join of a direct plan
  is a SINGLE join on the class key. At `sf=1` it costs 20.8 ms of CPU as a SINGLE join on IS NOT DISTINCT FROM, 15.2 ms
  as a hash join on `=`, and 2.1 ms as a perfect hash join. Any LEFT join on a unique integer key of small range takes
  the same path.
- **`StatisticsPropagator::PropagateExpression` folds what it makes constant (`optimizer/statistics_propagator.cpp`).**
  After an expression's own handler, an expression whose children are all constants and which `IsFoldable` admits is
  evaluated with `ExpressionExecutor::TryEvaluateScalar` and becomes its value. An evaluation that fails leaves the
  expression, which raises at run time on the rows that reach it, as in `CaseSimplificationRule`. Reason: the handlers
  turn a child into a constant (a comparison or a `CASE` the statistics decide, a constant column below), and DuckDB
  never reruns the expression rewriter after statistics, so the expression above the new constant kept computing it per
  row.
- **Constant columns (`optimizer/statistics/expression/propagate_columnref.cpp`,
  `optimizer/statistics/operator/propagate_projection.cpp`).** A projection column whose expression is a constant, or a
  reference to such a column, is recorded with its value. A reference to it inside a computation (an argument of a
  function, a comparison, a `CASE`, a cast) becomes the constant before the computation is propagated, while the
  column's statistics agree with the value on NULL. A reference that is itself an output, a join key or a group stays a
  column, since a hash join and a hash aggregate are built on columns. Reason: a direct plan carries a constant through
  its stages as a column (a seed, a flag, a bound the query writes as a number), and the computation above reads it per
  row; the expression rewriter does not look through a projection.
- **Materialized CTE column pruning (`optimizer/remove_unused_columns.cpp`).** `RemoveUnusedColumns` records which
  columns each reference to a materialized CTE reads. It narrows the definition to their union with a projection over
  the definition's root, whatever the root is, and gives every reference the narrowed layout, since a CTE scan reads the
  materialized columns by position. A CTE with a reference the pass does not reach keeps every column. Reason: a
  materialized CTE holds every column of its definition, and a direct plan defines one over its source, so a column no
  reference reads is held for nothing. It is projection pushdown across the CTE boundary, the column twin of
  `CTEFilterPusher`.
- **`LogicalExtensionOperator::PruneUnusedOutputs` (`planner/operator/logical_extension_operator.hpp`, called from
  `optimizer/remove_unused_columns.cpp`).** A virtual hook, empty by default. For an extension operator whose parents do
  not read everything, the pass hands it which of its outputs are referenced before it visits the operator's
  expressions, and an operator that keeps its output bindings may drop what it computes for an unreferenced one.
  `LogicalDirectResultAdapter` replaces the expression of each unread output that is safe to skip with a typed NULL, and
  its row id when no column a parent reads can be late-materialized. Reason: the pass otherwise visits every expression
  of an extension operator as read, so the plan below it would keep a column no parent reads.
- **The late-materialization call (`optimizer/optimizer.cpp`).** Inside the `UNUSED_COLUMNS` step, right after
  `RemoveUnusedColumns` has run, the optimizer calls `ApplyDirectLateMaterialization`, which reads a stored column the
  direct plan only forwards from a second scan of its table, joined on the row id, and prunes once more. Reason: only
  after that pass is it known which columns a parent reads. It runs inside the step and not beside DuckDB's
  `LATE_MATERIALIZATION` pass, because the passes between them add positional projection maps that unused-column removal
  does not maintain ([result_adapter.md](../direct_solve/architecture/result_adapter.md)).

Tests: `test/optimizer/statistics/statistics_case.test` (each fold, a nested `CASE`, a check that fails to evaluate),
`statistics_constant_folding.test` and `statistics_constant_columns.test` (the same directory),
`test/sql/optimizer/expression/test_case_simplification_error.test`, `test_nop_arithmetic_float.test` and
`test_not_distinct_from_to_equal.test`, `test/sql/join/left_outer/test_left_join_perfect_hash.test` (gaps, a NULL probe
key, a key out of range, duplicate build keys, an empty build), `test/common/test_decidb_perfect_hash_join.cpp` (which
join types the executor takes), `test/sql/optimizer/test_materialized_cte_column_pruning.test` (references that read
different columns, a definition whose root is a `UNION ALL`),
`test_unused_wide_output_is_pruned_without_losing_rank_or_bindings` and
`test_second_read_returns_the_solvers_answers_and_the_plan_reads_the_table_twice` in
`test/decide/suites/direct/test_user_facing.py`, and `test/common/test_decidb_direct_rule_driver.cpp` (the late
materialization of a stored table).

One edit fixes a defect in DuckDB itself. `StringUtil::CILessThan` (`common/string_util.cpp`), the order of every
case-insensitive catalog map, compares the common prefix and then puts the shorter string first. It used to read the
end of the shorter string as a NUL, so a name prefix was equal to every longer key that continues it with the NUL
separator dependency keys use, which is not a strict weak ordering. `CatalogSet::ScanWithPrefix` then began its scan at
whichever such key the tree put first and skipped the others, so `DROP TABLE` or `DROP INDEX` left an index's schema
dependency behind and `duckdb_dependencies()` raised an internal error. DuckDB's `main` orders the same way. Test:
`test/sql/catalog/dependencies/test_dependencies_after_index_drop.test`.

A second fixes a hang in DuckDB's `TaskExecutor::WorkOnTasks` (`parallel/task_executor.cpp`), which the thread that
schedules a batch of tasks calls to help run them and wait for the rest. It runs tasks from its producer's queue until
every task has finished, polling again after an empty poll. The vendored queue's dequeue returns false when the queue
only appeared empty: a consumer that loses a claim hides one queued item until it backs its count out. A waiter that
took one empty poll as the end of the queue spun on the completed count while the hidden task stayed queued and the
workers slept, so the batch never finished. DuckDB's `main` drains until the count is reached as well, through a
rewritten scheduler. No test forces the race; a stress run is clean before and after.

Three edits let an error point at the place in the query it is about, as DuckDB's `BinderException` does. Each helps
any query that raises through them, and a standard query returns the same rows:

- **`NotImplementedException` takes a position (`common/exception.hpp`, `common/exception.cpp`).** Constructors take the
  `ParsedExpression` or `Expression` the error is about, an `optional_idx` location, or the extra info itself, as
  `BinderException`'s do, so `ClientContext::ProcessError` prints the `LINE n:` block with a caret. Reason: a shape the
  language allows and DeciDB does not handle is a Not implemented Error that points at the shape.
- **`DIAGNOSE` records its location (`third_party/libpg_query/grammar/statements/variable_show.y`).** The production sets
  `PGVariableShowSelectStmt::location` to the position of the query after the keyword, so a refusal of `DIAGNOSE` points
  at the query.
- **`CorrelatedColumnInfo::query_location` (`planner/binder.hpp`).** The structure copies the `query_location` of the
  `BoundColumnRefExpression` it records, so the refusal of a correlated column that survives binding points at the
  column. Reason: the column is a core binder record, and DuckDB's own correlated-column handling reads none of the new
  field.



---

## 2. Query lifecycle

```mermaid
graph TD
    User[User SQL] --> P[01 Parser: grammar, DECIDE keyword tokens]
    P --> B[02 Binder: names, scopes, types, reducers]
    B --> L[03 Logical plan: PlanSubqueries + correlation provenance]
    L --> C[04 Canonicalizer: ONE shape decision, constraints AND objective; the shape check judges the algebra]
    C --> O[05 Optimizer: formulation choice; output re-canonicalized]
    O --> PH[Physical plan: verify canonical once more]
    PH --> S[08 Sink: materialize surviving rows]
    S --> F[08 Finalize: entity mappings, scope checks, extraction, coefficients]
    F --> M[06 Model formulation: VarIndexer, rows, Q matrix]
    M --> SV[07 Solver: Gurobi preferred / HiGHS fallback]
    SV --> R[08 GetData: project values back onto rows by scope]
    R --> Out[Result rows]
```

Each stage is a folder with `done.md` (how it works) and, when work is open, `todo.md`. A change belongs to the
stage that owns the behavior, not the one that calls it first. Two things to read off the diagram:

- **Canonicalization sits between planning and optimization, not inside either.** The optimizer assumes canonical
  input and returns canonical output; it never decides shape. Every row it emits re-enters through `AddClause` /
  `SetObjective`, which re-canonicalize and re-verify, and `VerifyCanonical` runs once more at physical-plan entry.
- **Stages 06 and 07 run inside stage 08's `Finalize`.** They are separate stages because they own separate
  contracts (a solver-neutral model, and a backend translation), not because they run at separate times.

---

## 3. Structural decisions

### The operator sits above the scan and the filter

`LogicalDecide` is inserted above the source scan and any `Filter`, so rows
eliminated by `WHERE` never become decision variables. For most queries this is
the single most impactful thing in the whole system — each surviving row is a
solver column.

A `Projection` sits above `LogicalDecide` and prunes auxiliary variable columns,
so the user's result contains only what they declared.

### Shape is decided exactly once

Which side of a comparison each term sits on, which way the relation points, and
where a factor on a reducer lives are decided by `DecideCanonicalizer`, on the
bound tree, before the optimizer runs. Every stage below consumes that shape and
none re-decides it; a verifier checks it at three points (in full in debug builds,
[`04_canonicalizer/done.md`](04_canonicalizer/done.md) §4).

That is stage 04's whole reason to exist as a stage;
[`04_canonicalizer/done.md`](04_canonicalizer/done.md) §1 explains why a pass that
may decline can never be a single home.

### A stage's promise is checked where it is read

Each stage leans on what an earlier one promises: the binder refuses a decision in a divisor, the shape check refuses
a degree above two, the canonicalizer writes each marker once. A reader that relies on such a promise checks it with
`throw InternalException("DECIDE: ...; <stage> promises ...")` (a precondition, in design-by-contract terms), so a
broken promise in a release build is an error that names the stage, not a wrong answer. `D_ASSERT`, compiled out of a
release build as in DuckDB, checks only what the same function established a few lines above. A query never reaches
these checks; each area's `done.md` names the ones it keeps.

### A message quotes the query by location

The parser keeps the DECIDE tail's text and one span per expression (`DecideSourceText`, Clang's SourceManager), and a
bound node names its span by its query location. A message cuts that text before it reprints anything. The location
rule follows Clang's TreeTransform: a replacement takes the location of exactly the node it equals in value
(`DecideReplaces`, one helper at each replacement site), and a node whose value differs from every node it replaces
takes none and prints its operator over quoted children. The invariant: an edit that changes a located node's value
must clear its location, or a message would quote text for a value the node no longer has. A macro expansion stands
where its call stood (Clang's expansion location). Per-stage detail is in
[`01_parser/done.md`](01_parser/done.md) §3 and [`03_logical_plan/done.md`](03_logical_plan/done.md) §6.

### Execution is stop-and-go

`PhysicalDecide` is a pipeline breaker. The optimal value of any one decision
depends on the entire dataset, so the operator must consume all of its input
before producing a row:

1. **Sink** — buffer every tuple into a `ColumnDataCollection`.
2. **Finalize** — the deck's one-pass algorithm: one descent scans the buffer once,
   filling the tree's containers, and the nodes are then evaluated bottom-up with no
   further scan ([`08_execution/done.md`](08_execution/done.md) §1a). Then
   build entity mappings, run the scope checks, evaluate every coefficient from that
   pass — over each clause's kept rows (`when`), its classes (`per`) and its reducers'
   groups (`by`) — build the solver-neutral model, solve.
3. **Source** — re-scan the buffer and append solution values.

Read consistency follows: the optimization runs on the snapshot the query saw, and
concurrent modifications cannot affect a running solve.

---

## 4. What runs where

| Concern | Owner | Not owner |
|---|---|---|
| Syntax and expression association | Stage 01 | Anything that moves comparison terms |
| Names, scopes, types | Stage 02 | Anything that picks a formulation |
| Where terms sit, the spelling of a product, the algebra's validity and degree | Stage 04 | Every other stage |
| Formulation (Big-M, McCormick, easy/hard) | Stage 05 | The binder, the physical operator |
| Numeric values | Stage 08 | The canonicalizer, which never evaluates |
| Backend translation | Stage 07 | Anything that inspects a SQL plan |

Solver integration stays backend-agnostic: Gurobi and HiGHS must both remain valid
implementations, and a Gurobi-only API is an accelerator with a Big-M fallback,
never a dependency.

---

## 5. Where the paper describes it differently

Sections 4 and 5 of the paper (`context/website/static/assets/DeciDB_Paper.pdf`) describe this pipeline at the level of its
ideas. The rows below are where the code does something else. The relief query's constraints and objective are Figure
9's, row for row, and `DIAGNOSE` suggests the edits of Figures 10 and 11.

| Paper | Code |
|---|---|
| §4.1, Figure 5: the parser builds each clause's tree, with an `AND` or `UNIQUE` root | The parser keeps the clauses. The physical planner builds the tree (`DecideTree`, `plan_decide.cpp`), with an E node for a root. The objective is checked to be one instance when it is evaluated; a `per` on it is a syntax error |
| §4.2: the binder expands expressions, collects like terms and records the degree | Stage 04 does it, after binding. It collects like terms and distributes known factors, and never multiplies out a product of sums or a power ([`04_canonicalizer/done.md`](04_canonicalizer/done.md) §1) |
| §4.4.1: `DECIDE` may move below a join | It stays above the join ([`05_optimizer/todo.md`](05_optimizer/todo.md) § OPT-1) |
| §4.4.3: three problem classes have a rewrite | Fourteen do ([`../direct_solve/README.md`](../direct_solve/README.md)), and the paper's three take more shapes than it lists, such as weights of any sign in a fractional knapsack |
| §4.4.3: data conditions are read from metadata, and a query that fails one keeps the solver | Metadata (`NOT NULL`, keys, statistics) removes checks. A condition on the values that it does not settle is a check inside the relational plan, on the rows it reads |
| §4.4.3: a separable decision is one projection, with no aggregation | The values are one projection. An aggregate over them first checks that every row has an answer, so no row leaves before an error could be raised |
| §4.5.2: instantiation introduces the auxiliary variable of an `abs` and records `y = abs(x)` | Stage 05 allocates the variable. Where the clause only pushes the value down, as in `3 * abs(x) + z <= 5`, two linear rows state it and there is no record; elsewhere the record is `SolverModel::general_constraints` |
| §4.5.2: a function goes to a solver that supports it natively | `abs` and `<>` do. A `MIN` or `MAX` is written as linear rows on Gurobi too where that is measured faster ([`07_solver/done.md`](07_solver/done.md) § Capabilities) |
| Figure 9: `ship` has no upper bound | The model also carries the bounds the constraints imply, here 800 |
| §5: an infeasible or unbounded query logs and raises an exception | It raises the exception and writes no log |
| Table 3: `kind` is `add offset` or `change literal` for an infeasible query | It can also be `remove rule`, with no `repair`, for a rule no bound loosens, such as an `IN` or a `<>` |
| Figure 10: `outcome` is blank on the final row, and the repair is in the query's own capitalization | `outcome` is `infeasible` on every row, and a rebuilt repair prints its keywords in capitals |
| §5: an infeasible repair changes a bound, in two stages | Where loosening bounds cannot restore feasibility, the fewest clauses are removed as well; then the paper's two stages. Among repairs of equal size the best objective wins ([`../diagnostics/infeasible/done.md`](../diagnostics/infeasible/done.md)) |
