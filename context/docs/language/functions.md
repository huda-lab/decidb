# Declarations, constraints, objectives and functions

What each construct means beyond [guide.md](guide.md), why it works that way, and where the code is. The formulation
mechanics (Big-M constants, envelope rows, McCormick corners) belong to stages 05 and 06:
`../pipeline/05_optimizer/done.md` and `../pipeline/06_model_formulation/done.md`.

## Declarations

- **Two clause orders, one plan.** The grammar has two optional slots, `decide_declaration` before `from_clause` and
  `decide_body` after `where_clause`; `makeDecideClause()` (`third_party/libpg_query/grammar/grammar.cpp`) merges them
  into one `PGDecideClause`, so nothing after the parser knows which order was used. The `in_decide_clause` lexer flag
  is cleared when the declaration slot reduces and set again on `SUCH`, so `CASE WHEN` in a `JOIN … ON` or `WHERE`
  between the slots lexes as plain SQL. Tests: `suites/language/sql_context/test_clause_order.py`.
- **Types.** `variable_type: INT_P | REAL | BOOL_P` in `select.y`. The binder maps `REAL` to `DOUBLE`, `INT` to
  `BIGINT` and `BOOL` to `INTEGER`. `BOOL` stays `INTEGER` so it can appear in arithmetic (`x * weight`), which
  `BOOLEAN` cannot. The domain signal is separate: `is_boolean_var`, carried from the binder to `SolverInput`.
  `PhysicalDecide::Finalize` reports `BOOLEAN` to the solver for every variable with that flag, including optimizer
  auxiliaries, and the model builder gives it the `[0, 1]` box. Nothing is added to `SUCH THAT` for the domain.
- **A `BOOL` bound outside `[0, 1]`** is Boolean arithmetic: a bound that always holds (`x <= 5`) changes nothing; one
  no value meets (`x >= 2`) empties the box, so the query is infeasible and `DIAGNOSE` repairs it. Tests:
  `suites/language/declarations/test_bool_bound_outside_domain.py`.
- **Signed variables.** Singleton-row folding (`decide_singleton_row_folding.cpp`) starts each lower bound at −1e30
  so the `std::max` combiner keeps the tightest `>=` bound for negatives too, and records whether any lower bound was
  written; `Finalize` gives 0 to a variable with none. The model builder takes the resolved lower bound directly
  instead of clamping it to the type default. A bound of magnitude 1e20 or more is no bound (D66), and a literal
  `x >= -'inf'` frees `x` below the same way (D65). Implied-bound propagation
  does not run for a variable with a negative lower bound (skipping is sound), so a signed variable in a bilinear
  product needs a written upper bound. Tests: `suites/language/declarations/test_signed_variables.py`.
- **A bound on one decision admits what DuckDB admits** (D64). `DecideReadSingletonRow`
  (`decide_singleton_row_folding.cpp`) gives the interval a comparison like `0.1 * x <= c` admits as two DOUBLE
  expressions; on a whole-numbered decision each end is a whole number the written comparison, evaluated by DuckDB with
  that number cast to the decision's type, passes. The optimizer folds a literal interval, stage 08 evaluates a data one
  per row, and direct solve reads the same expressions. An infinite end keeps its SQL meaning (D65): an open end is no
  bound, and an end that admits nothing is answered infeasible before any backend (`SolverModel::ProvesInfeasible`).
  Tests: `suites/language/constraints/test_bound_on_one_decision.py`,
  `suites/language/constraints/test_infinite_bounds.py`.
- **Query-wide decisions** occupy their own block of `VarIndexer` (`[row | keyed | query-wide | auxiliary]`), below
  `global_block_start`, so "user decisions occupy `[0, global_block_start)`" holds for the model builder and the
  diagnostic labeller. `Get()` ignores the row for them. A query-wide coefficient counts **once per model row** when it
  stands beside a reducer, and over the counted rows when it is inside one: execution keeps the first on one row
  (`CountOnce`) and the model builder sums every row. A reducer whose body is row-invariant is refused at every position
  in `BindAggregate` via `IsRowInvariantExpression` (`decide_binder.cpp`). Under DIAGNOSE a query-wide decision has one
  instance, so an unbounded report carries no escape count. Tests:
  `suites/language/declarations/test_query_wide_decisions.py`,
  `suites/language/declarations/test_query_wide_beside_reducer.py`.
- **Keyed decisions** resolve as in [scopes.md](scopes.md#binder); `KeyedScopeInfo` (`logical_decide.hpp`) holds the
  key as written, its bindings and types, the relations it reads (`source_table_indices`) and the decisions declared
  on it. Physical index resolution is in `plan_decide.cpp`.

## Constraints

- **Side does not matter.** `BindComparison` (`decide_constraints_binder.cpp`) classifies no side; the canonicalizer
  moves decision terms left and data right, and the shape check refuses a comparison that holds no decision. This
  happens before bounds fold into column boxes, so diagnostics still see the canonical bound.
- **A bound column is like a subquery.** Both read no decision, so both are data; `RewriteRhsAggregates` reduces either
  per group and does not care where the value came from.
- **Strict bounds and `<>`.** A `REAL` decision or any other fractional operand is refused by the shape check's
  integer step (`DecideShapeCheck::CheckIntegerStep`) on the canonical left side. A
  McCormick auxiliary for `BOOL × INT` is declared `INTEGER` (`decide_rewrite_bilinear.cpp`) so the product still
  counts as whole-numbered. The model builder keeps a value check for a coefficient that evaluates fractional
  (`IsEvalConstraintLhsIntegerValued`).
- **`<>` details.** Lowered, every contributing variable must be bounded, because no finite Big-M dominates an
  unbounded range and a too-small one would silently cut the feasible region. A fractional `K` is a tautology on a
  whole-numbered side and is dropped: per row for each row whose `K` is fractional, per group for `AVG(x) <> K` when
  `K·n_g` is fractional. When `K` varies inside a group, `LinearizeNotEqual` (`linearization_not_equal.cpp`)
  gives each distinct value its own binary and Big-M pair against the same left side. For `AVG(x) <> K` the left side
  stays an integer `SUM` and the right is scaled (`NotEqualClause::excluded`). The integer tolerance is `1e-9`.
- **`MIN`/`MAX` beside other terms.** An additive side may mix `MIN`/`MAX` terms with `SUM`/`AVG`
  (`sum(x * v) + max(x * v) <= 20`). The `SUM` and `AVG` stay in the clause's row. Each `MIN`/`MAX` is a helper decision
  whose definition holds on the side the clause pushes it (`ExtremumPushOf`): signs thread through subtraction, so a
  subtracted `MAX` under `<=` is pushed up and needs the closing side, and a `MIN`/`MAX` under `=`, `<>` or a factor of
  unknown sign needs both. The clause keeps its shape: with a `by`, a non-constant bound or a query-wide decision
  beside, the `SUM` and `AVG` become helpers too (the VALUE shape). The bound test is foldability, not a literal node,
  so `(0 - 3) + 0` still counts as constant. All links go through `EmitExtremumLink` (`linearization_minmax.cpp`).
- **Subqueries.** Correlated subqueries are decorrelated by DuckDB (`PlanSubqueries`) into per-row values.
  `DecideBinder::BindOperandNode` refuses a subquery that references a decision (`ExpressionContainsDecideVariable`).
- **NULL.** A reducer reads its argument as the same SQL aggregate does: it skips a row whose summand is NULL, so
  `AVG(cap)` and `AVG(w * x)` divide by the rows kept. `DecideCanonicalizer::SkipNullData` (`Binder::PlanDecide`, after
  canonicalization and before any rewrite copies a filter) ANDs an `e IS NOT NULL` under a
  `BoundDecideNullTestExpression` into a reducer's filter for
  each data factor of its summand, so the term masks and AVG's row count do the skipping. A factor that is NULL only
  where one of its columns is (`+`, `-`, `*`, casts and a division by a constant other than 0 over columns and
  constants, `DecideNullOnlyFromColumns`) has its columns tested; any other factor, such as `a / b`, NULL where `b` is
  0 under `integer_division` or without IEEE floating point, is tested whole. Where DuckDB's statistics
  prove the factor never NULL, `StatisticsPropagator` folds the test to TRUE (its LOGICAL_DECIDE case, as it folds a
  filter's `IS NOT NULL`); the node keeps the folded constant as its test, and stage 08 reads no filter for it. A
  reducer over data
  whose every value is NULL is NULL. A NULL that reaches a constraint unreduced (a bound, an unreduced coefficient, a factor
  on an aggregate) marks its row in `ExtractDoubleColumn`'s `null_rows`, and `DecideAbsence::SkipNullInstances` cuts the instance
  that row reaches: one row of a row constraint, the whole group of a grouped one. In the objective,
  `DropNullObjectiveTerms` (stage 05) reads a NULL
  coefficient as 0 before like terms merge, so `NULL*SUM(x) + SUM(x)` keeps the second term; objective extraction
  then treats a NULL as an internal error. The direct-solve rules read the same filter tests (`part.filter`), guard
  their coefficients with a CASE, and open a box or limit whose value is NULL. NaN in a bound or a coefficient is an
  error, unlike SQL, because no solver reads a NaN; an infinite coefficient is an error because a model cannot hold one,
  and an infinite bound keeps its SQL meaning (D65). Both paths raise `DecideInvalidValueMessage`, which names the value
  as written and points at it, and suggests no edit (`errors.md`). A `when` drops its rows before any frame is computed,
  so it moves every frame's timeline; the NULL skips that row's instance alone. Integer arithmetic is DuckDB's: a bound
  is computed in DuckDB's types before the model reads it as `DOUBLE`, so a `HUGEINT` overflow raises as in SQL and
  division by zero gives DuckDB's `inf`, `nan` or NULL. A `DOUBLE` bound that overflows in SQL (`x <= b + b` with `b` =
  1e308) is DuckDB's infinity and keeps that meaning: +inf is no bound, and -inf makes the query infeasible, which
  DIAGNOSE reports as the clause `x <= -inf` with "raise this bound". A number DeciDB itself computes past a `DOUBLE` is
  an error instead (`errors.md`). A bound's reducer stands in for the reducer as written and takes its location, so a
  render quotes it as written. `COALESCE`/`IFNULL` work inline when decision-free. Tests:
  `suites/language/variants_null_empty/test_null_values.py`,
  `suites/language/variants_null_empty/test_null_imputation.py`,
  `suites/pipeline/s05_optimizer/test_bound_side_reducers.py`, the R1/S1/A1 rule files.

## Objectives

- **Feasibility.** With no objective, `DecideSense::FEASIBILITY` sets every objective coefficient to zero.
- **`MIN`/`MAX` objectives** (`MAXIMIZE min(when tier: x * profit) + sum(x * revenue)`) take the same helper as a
  constraint's; the sense plays the comparison's role. A keyed reducer inside keeps its de-duplication
  (`DecideTerm::qualifier_scope_idx`); for `MIN`/`MAX` that is a no-op, applied anyway so there is one code path.
- **Quadratic inner in a nested objective**: `sum(per g: sum(power(x - t, 2)) by (g))` is read in place as the
  objective's own sum (D81), so it reaches the QP extractor intact. A `MIN`/`MAX` over a squared body reads a helper
  per row defined by its function F node; the model-class gate admits this on Gurobi only.
- **Linear objectives** become the `c` vector; a `when` in front zeroes other rows' coefficients, a reducer's own
  `when` zeroes only its term's. Additive constants accumulate on `LogicalDecide::objective_constant_offset`.
- Code: `decide_objective_binder.cpp` (`BindObjective`); `AnalyzeObjective` and
  `ExtractAtomTerms` (`decide_linear_form.cpp`).

## Reducers

- **Accepted reducers.** The binders accept `SUM`, `AVG`, `MIN`, `MAX`, `COUNT` (and `norm` with a `by`); others
  (`STDDEV`, `BIT_AND`) are refused in `BindAggregate`.
- **`COUNT` over a decision** is a `COUNT` over data (D95): `DecideCanonicalizer::DefineCounts` reads each decision in
  its argument as a constant that is NULL where the decision has no value, so no later stage sees one over decisions
  (`../pipeline/04_canonicalizer/done.md` §3.3d). Tests: `suites/language/reducers/test_count.py`.
- **Data terms inside `SUM`/`AVG`** are evaluated over the same rows as the decision terms (kept rows, `by` group, own
  `when`, own `per`, `AVG` scaling) and subtracted from the bound.
- **Reducers as a bound.** Any reducer may be a bound, evaluated to one value per group by its own evaluator, so
  `MIN` and `MAX` work there as well as `SUM`/`AVG`: `sum(x * price) <= min(price) * 4`,
  `sum(x) by (g) <= count(*) by (g)`. A bound reducer's own `when` narrows only itself. The single implementation is
  `RewriteRhsAggregates`: each bound reducer becomes a DuckDB window column partitioned by its `by` key over the kept
  rows (a keyed reducer counts the first row of each class via `ROW_NUMBER`). So the solver and direct solve
  read one number computed in DuckDB's own types, and nothing is computed on a dropped row. `AVG` on a bound keeps its
  fractional value. Tests: `suites/language/constraints/test_reducer_as_bound.py`.
- **`AVG`.** Binding keeps `AVG` (and its `DOUBLE` type, so a fractional bound survives coercion). The reducer stays an `AVG`
  (`DecideReducerKind::AVG`) to the linear form, which marks its terms `avg_scale`; execution scales linear coefficients and the weight of
  each product
  group (a square or a product of decisions) by `1/n`. In a nested objective read in place, `avg` inside scales each
  row by `1/n_g`. Flat `MAXIMIZE AVG(e)` has the same argmax as `SUM(e)`, but mixed terms keep their own scaling, so
  `AVG(a) + SUM(b)` is not `SUM(a) + SUM(b)`. Tests: `suites/language/reducers/test_avg.py`.
- **`MIN`/`MAX`.** The inner expression is any linear combination plus a constant (`max((cost + 1) * x)`,
  `max(cost * x + 5)`). Each link row is summed per solver column before emission (the model builder's
  `SparseCoeffAccumulator`, then one reused `MinMaxLinkRow` per link: `EmitExtremumLink` asks an
  `ExtremumMemberSource` for each member as it emits the row, so no member is staged), because a
  column can reach one row more than once (a distributed term, a keyed or query-wide variable) and both solvers reject
  a repeated column index. Constants fold into the row's bound. On Gurobi the hard cases take the Big-M lowering where
  one exists and a general constraint where none does; the choice is made once per site at execution
  (`NativeConstructPolicy`), and both paths reach the same optimum. Classification and scaffolding:
  `RewriteMinMaxConstraints` (`decide_rewrite_minmax.cpp`).
- **A reducer's own relation key.** `sum(per D: e)` binds onto an exact key scope on `D`'s stored columns, with one
  `KeyedMapping` and one de-duplication mask, and reads one value per variant of each tuple (D71). A key of several
  relations (`sum(per D, T: e)`) is every named relation's stored columns, sorted by binding, so order does not matter.
  A query-wide decision inside is allowed unless it is the whole body. Tests:
  `suites/language/reducers/test_inner_relation_key.py`.

## Scalar functions and operators

- **`ABS`** over a decision becomes an auxiliary `d` with the lower envelope `d >= e`, `d >= -e`. Each occurrence is
  classified by the sign it carries in `LHS - RHS` (through `+`, `-`, casts, reducer bodies and literal factors):
  - *Path A* — the comparison pushes `d` down (`ABS(e) <= K`, `SUM(ABS(e)) <= K`, `MINIMIZE SUM(ABS(e))`): the
    envelope alone is exact.
  - *Path B* — anything else (`ABS(e) >= K`, `=`, `<>`, `BETWEEN`, `IN`, a subtracted ABS, `MAXIMIZE SUM(ABS(e))`, a
    data weight of unknown sign, an ABS under a hard `MIN`/`MAX` or in a helper one reads, an ABS inside an ABS):
    `d = |e|` is pinned from above. On Gurobi that is a native absolute-value constraint, which needs no bound.
    Elsewhere it is a sign binary and two Big-M rows, so every decision in `e` needs a finite bound, written or
    inferred.
  - A factor of exactly zero reads as positive, like any other number. `ABS` over data is plain SQL.
  - Code: `FindExactAbs` and `RewriteAbs` (`decide_rewrite_abs.cpp`) record each ABS in
    `LogicalDecide::helper_definitions`; `EmitAbsConstraints` (`linearization_bilinear_abs.cpp`) emits Path B, objective
    and constraint alike. Tests: `suites/language/functions/test_abs.py`.
- **Other functions and operators over a decision** are refused by the shape check (`decide_shape_check.cpp`), once,
  after canonicalization and before any rewrite, in every position (per row, inside a reducer, inside `ABS`). It allows
  `+`, `-`, `*`, a division by data, `POWER` with a whole exponent known before the query runs, `ABS` and the reducers;
  any other function reads *"function 'sqrt' over a decision is not supported"*, any other operator (`%`, `COALESCE`)
  *"operator '%' over a decision is not supported"*, a `POWER` with another exponent reads *"the exponent '0.5' of POWER
  over a decision is not a constant whole number"*, and a `CASE` over a decision gets its own message. Each points at
  the term. Without the check, such a function would be dropped or reach execution unmodelled. `POWER(x, 1)` is `x` and
  `POWER(x, 0)` is 1. Tests: `suites/messages/test_semantic_errors.py`,
  `suites/pipeline/s04_canonicalizer/test_product_normal_form.py`, `suites/language/functions/test_case_expression.py`.
- **Every name DuckDB registers for a function** answers as that function: `pow`, `power`, `**` and `^`; `abs` and
  `@`; `add`, `subtract` and `multiply` beside `+`, `-` and `*`; `mean` beside `avg`. Plans and messages quote the
  name as written (`../pipeline/02_binder/done.md` § One spelling per function). The prefix `@` binds more loosely than
  `*`, as in PostgreSQL: `@(a - b) * x` is `@((a - b) * x)`, so a factor outside the absolute value needs parentheses,
  `(@(a - b)) * x`, or `ABS(a - b) * x`. Tests: `suites/language/functions/test_aliases.py`.
- **Functions and operators over data only** (`%`, bitwise, `mod()`, `floor()`, `POWER(qty, 3)`, `COALESCE`, `CASE`) are
  per-row coefficients: the term is an atom nothing opens, and DuckDB's `ExpressionExecutor` evaluates it. A data-only
  *aggregate* inside a reducer (`SUM(avg(col) * x)`) is refused, since it needs the whole row set; compute it as a
  scalar subquery. Tests: `suites/language/functions/test_operators_over_data.py`,
  `suites/language/functions/test_power_over_data.py`.
- **Division** by a constant or data column folds into the coefficient (`x / col` → `1/col[row]`), in per-row
  constraints, reducers and quadratic bases; division by a decision is refused (*"division by a decision is not supported"*). Code: `DecideTermSplitter::Split` (`decide_term_split.cpp`), `DecideShapeCheck`.
- **Per-row linear left sides** (`x + 3 <= 10`, `x - col <= 1`, `-x <= -2`, `x / 2 + 1 <= 3`): the term splitter
  separates decision terms from constants and data, and the model builder moves the latter to the per-row bound. A
  decision under anything else is an opaque term or a shape-check refusal, never read as a plain variable. Tests:
  `suites/language/constraints/test_per_row.py`.
- **`IN` on a decision** binds as a marker; `RewriteInDomain` (`decide_rewrite_norm_in.cpp`) lowers it to K binaries
  with `Σ z = 1` and `x = Σ v·z`. `x IN (0, 1)` on a `BOOL` is dropped; `x IN (v)` becomes `x = v`. A NULL
  value written in the list is refused as any written NULL bound is; a NULL read from data skips the row. Large K
  grows the model; a range is cheaper when it fits.
- **`norm`.** The binder keeps it as a marker (a reducer with no function); canonicalization replaces orders 1, 2 and
  `'inf'` with their
  definitions (keeping the order in the reducer's `norm` field so text reads `norm(...)`), and `RewriteNorm` lowers
  order 0. Desugaring after
  binding means types, scopes and casts are already resolved, and every later stage sees ordinary terms. A norm may
  sit under `+`, `*` or a cast at any depth; `VerifyNormMarkersLowered` fails the query rather than let a marker
  through, where it would read as the plain `SUM(e)` it is built on. A norm inside another aggregate is refused.
  - **L0** uses three links per row: forward `|e| <= M·z` and reverse `|e| >= tol·z`. The reverse link is what makes
    the count exact; without it `SUM(z)` would only bound the count from above, which is wrong for `>=`, `=` and
    `MAXIMIZE`. The tolerance must exceed the solver's feasibility tolerance (~1e-6); default `1e-4`, floor `1e-5`
    (`SET decide_l0_tolerance`; `L0ToleranceSetCallback`). Automatic `M` is filled after implied-bound propagation
    (`DecideTightPerRowBigM`).
  - The user supplies the weight; automatic weight selection is deliberately not built.
  - Tests: `suites/language/reducers/test_norm.py`.
- **Logical operators.** `AND` separates constraints at the top level and is a plain `and` inside a `when`. `OR` is
  data inside a `when` or subquery and refused between constraints. `IS NULL` works in `when` and `WHERE`, not over
  decisions.

## Summary

| Construct | In constraints | In the objective | In `when` / `WHERE` |
|---|---|---|---|
| `SUM`, `AVG` over decisions | yes | yes | — |
| `MIN`, `MAX` over decisions | yes | yes | — |
| `ABS` over decisions | yes | yes | — |
| `norm(e, p)` | yes | yes | — |
| `x * data`, `x / data` | yes | yes | — |
| `x * y` (bilinear) | yes | yes | — |
| `POWER(e, 2)` | yes (Gurobi) | yes | — |
| `=`, `<`, `<=`, `>`, `>=`, `BETWEEN`, `IN` | yes | — | yes |
| `<>` | yes | — | yes |
| `AND` / `OR` | `AND` separates; `OR` refused | — | yes |
| other scalar functions over a decision | refused | refused | yes, over data |
