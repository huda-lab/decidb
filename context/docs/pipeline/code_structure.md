# Codebase structure

Where DeciDB lives inside the DuckDB source tree, and which stage owns each file.
Stage numbers refer to the stage table in [`../README.md`](../README.md).

---

## 1. File organization

### Headers (`src/include/duckdb/`)

| Path | Stage | Contents |
|---|---|---|
| `common/enums/decide.hpp` | all | `DecideSense`, `DecideVarScope` (`ROW` / `KEYED` / `GLOBAL`) and `DecideVarScopeInfo`, `ConstraintKind`, `DecideHelperKind`, `DecideHelperRef` and the helper decisions' display-name prefixes |
| `common/decide_source_info.hpp` | 03 | `DecideSourceText` — the DECIDE tail's text and spans; `ConstraintSourceInfo` — the source display registry entry |
| `common/decide_solver_capabilities.hpp` | 07 answers, 03/05/06/08 read | `SolverConstructSupport`, `SolverModelClass`, `DecideModelShape` and `ClassifyDecideModel` (the one classifier of a model's shape), `IsNonconvexProductGroup` — the backend differences upstream stages branch on. In `common/` because stage 07 answers it but four stages above read it |
| `parser/decide/parsed_decide.hpp` | 01, 02 read | The parsed DECIDE part of a `SelectNode`: `DecideScope`, `DecideDeclaration`, `DecideClause`, `ParsedDecide` |
| `parser/expression/decide_reducer_expression.hpp` | 01, 02 read | `DecideReducerExpression` — a reducer written with a scope in front of its first argument, a `by` after it, or both |
| `parser/expression/decide_frame_expression.hpp` | 01 | `DecideFrameExpression` — a parsed frame selector, a point or a range (guide §5.6) |
| `planner/expression_binder/decide/decide_binder.hpp` | 02 | `DecideBinder` — keys, `SUCH THAT` and `MAXIMIZE` / `MINIMIZE`; `ValidateDecideNoExplicitDecisionCasts` |
| `planner/expression_binder/decide/decide_declarations_binder.hpp` | 02 | `DecideDeclarationsBinder` — the whole DECIDE clause: declarations, scopes, then `SUCH THAT` and the objective |
| `planner/operator/decide/logical_decide.hpp` | 03 | `LogicalDecide`, `KeyedScopeInfo`, every metadata field |
| `planner/operator/decide/logical_decide_diagnose.hpp` | 03 | `LogicalDecideDiagnose` — the `DIAGNOSE <select>` plan node and the shape of the relation it returns |
| `planner/decide/decide_canonicalizer.hpp` | 04 | The canonical contract, in code |
| `planner/decide/decide_product_form.hpp` | 04 | The one spelling of a product of decisions: `NormalizeProducts`, `ReadDecideProduct`, `BuildDecideProduct`, `DecideDegreeOf` — the one definition of polynomial degree |
| `planner/decide/decide_shape_check.hpp` | 04 | `DecideShapeCheck` — the one place the algebra of a clause is judged |
| `planner/decide/decide_term_split.hpp` | 04/05 | `DecideTermSplitter` — reads one atom's body in the one spelling as terms; never refuses |
| `planner/decide/decide_reducer_path.hpp` | 04 | `DecideReducerPath` — the path rule: the rows and key a nested reducer reads, shared by the canonicalizer, the bound-side rewrite and the value rewrite |
| `planner/decide/decide_source_provenance.hpp` | 03 | Source capture and rendering |
| `planner/decide/decide_cast_policy.hpp` | 04 | `UnwrapDecideCasts`, `StripCastsForIdentity`, `GetBareDecideColumnRef` |
| `planner/decide/decide_tree_terms.hpp` | 05/08 | The tree's term records — stage 05's lowered terms and `DecideProductGroup`s in the tree's nodes, stage 08's coefficients |
| `planner/expression/bound_decide_reducer_expression.hpp` | 02 to 05 | `BoundDecideReducerExpression` — a reducer, with its facts as fields; `DecideNorm` |
| `planner/expression/bound_decide_frame_expression.hpp` | 02 to 05 | `BoundDecideFrameExpression` — a frame: its index in the frames table and its payload |
| `planner/expression/bound_decide_null_test_expression.hpp` | 04 to 08 | `BoundDecideNullTestExpression` — an `IS NOT NULL` test a reducer's rows gain beside its written `when` |
| `planner/decide/decide_tree.hpp` | 05/08 | `DecideTree` — the executable graph of the one-pass algorithm: its nodes, and the builder that makes them |
| `planner/decide/decide_tree_nodes.hpp` | 03 to 05 | What reads a reducer's facts off any expression (`IsDecideNormMarker`), `DecideWrittenName`, and `DecideComputedValue` with its two lookups |
| `optimizer/decide/decide_optimizer.hpp` | 05 | The rewrite passes |
| `optimizer/decide/decide_linear_form.hpp` | 05 | `DecideTermLowering` — a canonical clause's atoms split into the term records of the tree, at physical planning |
| `optimizer/decide/decide_solver_gate.hpp` | 05 | Backend choice, the native-construct mask, and the plan-time model-class gate |
| `optimizer/decide/decide_expression_builder.hpp` | 05 | `ExpressionBuilder`: bound expressions as values, for the passes and the direct rules |
| `optimizer/decide/decide_value_checks.hpp` | 05 | The rows a `when` keeps and the check of a number the solver refuses, for value checks and direct plans |
| `optimizer/decide/decide_optimizer_internal.hpp` | 05 | Helpers shared by the `decide_rewrite_*.cpp` passes; internal to `src/optimizer/decide/` |
| `execution/operator/decide/physical_decide.hpp` | 08 | `PhysicalDecide`, `Term`, `DecideConstraint`, `Objective` |
| `execution/operator/decide/decide_descent.hpp` | 08 | `DecideDescent` — the top-down half: each row routed to the containers of the nodes it reaches |
| `execution/operator/decide/decide_tree_columns.hpp` | 08 | The bottom-up half: each node's programs computed over its entries |
| `execution/operator/decide/decide_model_emitter.hpp` | 08 | `DecideModelEmitter` — the computed containers as the input stage 06 reads |
| `execution/operator/decide/decide_absence.hpp` | 08 | The one "no value" rule of the bottom-up pass |
| `execution/operator/decide/decide_key_map.hpp` | 08 | A key's dictionary: its values to dense slots |
| `execution/operator/decide/decide_value_extraction.hpp` | 08 | A value computed over the input's rows, and the refusal of one the model cannot read |
| `execution/operator/decide/decide_global_sink_state.hpp` | 08 | What the sink collects and its evaluation leaves for the model |
| `execution/operator/decide/decide_debug.hpp` | 08 | `SET decide_debug`: the evaluator's dumps and test hooks |
| `execution/operator/decide/decide_frame_map.hpp` | 08 | `DecideFrameMap` — a frame's timelines, the row each anchor selects, a range's windows |
| `decidb/formulation/solver_input.hpp` | 06/08 | `SolverInput`, `ModelRows`, `ConstraintProvenance`, `EvaluatedConstraint`, `EvaluatedProductGroup`, `KeyedMapping` |
| `decidb/formulation/ilp_model.hpp` | 06 | `VarIndexer`, `SolverModel`, `SparseCoeffAccumulator` |
| `decidb/formulation/ilp_linearization.hpp` | 06 | `LowerDecideConstructs` and the Big-M derivations: a tagged constraint becomes solver rows |
| `decidb/formulation/ilp_linearization_internal.hpp` | 06 | Helpers shared by the `linearization_*.cpp` passes; internal to `src/decidb/formulation/` |
| `decidb/solver/ilp_solver.hpp` | 07 | `SolveModel` facade, `SolverBackend`, `SolveModelOptions` |
| `decidb/solver/solver_result.hpp` | 07 | `SolverStatus`, `SolverResult`, `ThrowDecideSolveError` |
| `decidb/solver/solver_session.hpp` | 07 | `SolverSession` — warm continuation |
| `decidb/decide_settings.hpp` | all | The settings a user has, and the time limits, primary and diagnostic |
| `decidb/solver/solver_registry.hpp` | 07 | `SolverBackend` handle, `SolverRegistry` — the one place a backend is named |
| `decidb/solver/probe_models.hpp` | 07 | Zero-objective and ray-fallback probe models for diagnostic re-solves |
| `decidb/gurobi/gurobi_solver.hpp`, `gurobi_loader.hpp` | 07 | Gurobi backend and dynamic loading |
| `decidb/naive/deterministic_naive.hpp` | 07 | HiGHS backend — vendored, statically linked, the capability floor |
| `decidb/diagnostics/decide_diagnostic.hpp`, `decide_diagnostic_engines.hpp`, `decide_diagnostic_render.hpp`, `decide_router.hpp`, `diagnostic_constants.hpp` | — | Query diagnostics; see `../diagnostics/` |

### Sources (`src/`)

| Path | Stage | Contents |
|---|---|---|
| `parser/decide/parsed_decide.cpp` | 01 | The parsed DECIDE part: its text, copy, equality and `EnumerateExpressions` |
| `parser/expression/decide_reducer_expression.cpp` | 01 | A scoped reducer's parsed form: equality, hash, copy and its text |
| `parser/expression/decide_frame_expression.cpp` | 01 | A frame selector's parsed form: equality, hash, copy and its text |
| `parser/transform/statement/transform_decide_clause.cpp` | 01 | The clause's parse nodes into `ParsedDecide`, and the assembly of its `DecideSourceText` |
| `parser/transform/expression/transform_decide_reducer.cpp`, `transform_decide_frame.cpp` | 01 | Scopes, constraint items and scoped reducers; frame selectors |
| `parser/transform/statement/transform_select_node.cpp`, `parser/transform/expression/transform_expression.cpp` | 01 | Their DECIDE parts: the clause attached to its `SelectNode`; each expression's span keyed by its query location |
| `planner/expression_binder/decide/decide_binder.cpp` | 02 | The operand dispatch, reducers, a reducer's own scope and `by`, frames, keys and key scopes, where `when` / `per` / `by` may stand |
| `planner/expression_binder/decide/decide_clause_binder.cpp` | 02 | The rows of `SUCH THAT`, the objective, and their scopes |
| `planner/expression_binder/decide/decide_declarations_binder.cpp` | 02 | DECIDE declarations and their scopes, and the order the tail is checked and bound in |
| `planner/binder/query_node/bind_select_node.cpp` | 02 | Generic SELECT binding. Its DECIDE branch is one `DecideDeclarationsBinder::BindDeclarations()` call |
| `planner/binder/query_node/plan_decide.cpp` | 03/04 | `Binder::PlanDecide`, which `CreatePlan(BoundSelectNode &)` calls after the `WHERE`: subquery flattening, correlation provenance, the user canonicalization call and the shape check |
| `planner/operator/decide/logical_decide.cpp` | 03 | `AddClause`, `CanonicalizeClause`, `SetObjective`, EXPLAIN strings |
| `planner/operator/decide/logical_decide_diagnose.cpp` | 03 | The DIAGNOSE node: EXPLAIN strings and serialization |
| `planner/decide/decide_canonicalizer.cpp` | 04 | The one shape boundary |
| `planner/decide/decide_product_form.cpp` | 04 | `NormalizeProducts` and the readers of the product spelling, `DecideDegreeOf` |
| `planner/decide/decide_shape_check.cpp` | 04 | `DecideShapeCheck`: reads-a-decision, vocabulary, exponents, divisors, `CASE`, degree, frames and the integer step, run once in `Binder::PlanDecide` |
| `planner/decide/decide_term_split.cpp` | 04/05 | `DecideTermSplitter` |
| `planner/decide/decide_tree.cpp`, `decide_tree_compile.cpp`, `decide_tree_nodes.cpp` | 05/08 | The tree's construction, its bodies compiled into programs, and the facts of a reducer read whole |
| `planner/decide/decide_reducer_path.cpp` | 04 | The path rule (`DecideReducerPath`, `FindOrCreateDecidePathKey`) |
| `planner/decide/decide_source_provenance.cpp` | 03 | Source display capture and rendering |
| `planner/decide/decide_cast_policy.cpp` | 04 | Cast unwrapping |
| `optimizer/decide/decide_optimizer.cpp` | 05 | The pass dispatcher and the helpers the passes share |
| `optimizer/decide/decide_rewrite_rhs_bounds.cpp` | 05 | `RewriteRhsAggregates`: a data-only reducer on a bound's right side becomes a placeholder column, recorded for the path to build as a side table (`direct_bound_tables.cpp`); runs before the other passes |
| `optimizer/decide/direct/` | 05 | Direct solve: the readers, the rules (S1, A1, R1, N1, A2), and the plan fragments that replace the DECIDE node; `../direct_solve/README.md` |
| `optimizer/decide/decide_rewrite_norm_in.cpp` | 05 | `norm` and DECIDE-variable `IN` |
| `optimizer/decide/decide_rewrite_notequal_avg.cpp` | 05 | `<>` indicators and AVG→SUM |
| `optimizer/decide/decide_rewrite_abs.cpp` | 05 | `RewriteAbs`: which ABS is exact, and the record stage 06 and the tree read |
| `optimizer/decide/decide_rewrite_minmax.cpp` | 05 | The easy identity of a MIN or MAX |
| `optimizer/decide/decide_rewrite_bilinear.cpp` | 05 | Bilinear McCormick |
| `optimizer/decide/decide_rewrite_square.cpp` | 05 | The square lift, for a backend that declares no singular quadratic |
| `optimizer/decide/decide_tree_definition.cpp` | 05 | `PrepareDefinitionFunctions`: helpers for non-linear bodies |
| `optimizer/decide/decide_rewrite_scoped.cpp` | 05 | The value rewrite (`RewriteScopedReducers`): each decision reducer of a VALUE-shape comparison, and every other MIN or MAX over decisions, becomes a helper decision per `by` group |
| `optimizer/decide/decide_rewrite_frames.cpp` | 05 | `RewriteFrameRanges`: a range frame over decisions becomes a helper decision per window, before any rewrite copies it |
| `optimizer/decide/decide_helper_form.cpp` | 05 | The form of each reducer helper (`ChooseHelperForms`): a column, or written into its readers |
| `optimizer/decide/decide_singleton_row_folding.cpp` | 05 | Literal bounds folded into column boxes |
| `optimizer/decide/decide_linear_form.cpp` | 05 | The term half of the lowering walk, which the tree's construction drives at physical planning, after every rewrite |
| `optimizer/decide/decide_answer_choice.cpp` | 05 | `ChooseDecideAnswer`: tries the direct-solve rules; when none applies, records the backend for the formulation passes (`ChooseDecideSolver`) |
| `optimizer/decide/decide_solver_gate.cpp` | 05 | `DeriveDecideModelClass`, `RequireDecideSolverSupport` |
| `execution/column_binding_resolver.cpp` | 03 | The `LOGICAL_DECIDE` case, with `ignored_bindings` |
| `optimizer/rule/case_simplification.cpp`, `optimizer/rule/arithmetic_simplification.cpp` | 05 | Edits to DuckDB's expression rewriter that direct plans rely on: a constant `WHEN` that fails to evaluate raises at run time, and the IEEE-exact float identities; `architecture.md` § 1 |
| `optimizer/statistics_propagator.cpp`, `optimizer/statistics/expression/propagate_columnref.cpp` | 05 | Statistics propagation folds an expression whose children it made constant, and reads a constant column of a projection as its value inside a computation; `architecture.md` § 1 |
| `optimizer/statistics/operator/propagate_join.cpp` | 05 | IS NOT DISTINCT FROM becomes `=` when neither side can hold a NULL; `architecture.md` § 1 |
| `optimizer/statistics/expression/propagate_case.cpp` | 05 | A `CASE` whose `WHEN` checks the statistics prove constant folds, by `CaseSimplificationRule::Simplify`, the fold the rewriter's rule makes; `architecture.md` § 1 |
| `execution/operator/join/perfect_hash_join_executor.cpp` | 08 | The perfect hash join takes the LEFT and SINGLE joins, with one NULL slot past the build range; `architecture.md` § 1 |
| `execution/physical_plan/plan_decide.cpp` | 03/08 | Logical → physical, entity key indices, verification |
| `execution/operator/decide/physical_decide.cpp` | 08 | Materialization, evaluation, emission, assembly, the switch over the solve's outcome, readback |
| `execution/operator/decide/physical_decide_frames.cpp` | 08 | The frame maps: each frame's timelines and the values it reads |
| `execution/operator/decide/decide_descent.cpp`, `decide_tree_columns.cpp`, `decide_model_emitter.cpp`, `decide_absence.cpp`, `decide_key_map.cpp`, `decide_value_extraction.cpp`, `decide_debug.cpp` | 08 | The bodies of the headers of the same names |
| `decidb/formulation/formulate_model.cpp` | 06 | `PrepareModel`: the rows that need no box and the settled column box, once per query. `FormulateModel`: the constants and rows against a box, a function of `SolverInput` alone |
| `decidb/formulation/ilp_model_builder.cpp` | 06 | `SolverModel::Build`: columns, objective, raw rows, clause rows |
| `decidb/formulation/ilp_linearization.cpp` | 06 | `LowerDecideConstructs`, global-auxiliary allocation |
| `decidb/formulation/linearization_bigm.cpp` | 06 | Big-M sizing and the per-row range walks |
| `decidb/formulation/linearization_minmax.cpp` | 06 | MIN/MAX: the extremum link of every helper |
| `decidb/formulation/linearization_not_equal.cpp` | 06 | `<>` collapse and Big-M disjunction |
| `decidb/formulation/linearization_bilinear_abs.cpp` | 06 | McCormick and ABS rows |
| `decidb/formulation/instance_floors.cpp` | 06 | The instances whose default floor of 0 a constant lower bound under a `when` replaces |
| `decidb/formulation/linearization_reducer_value.cpp` | 06 | The value rewrite's helpers that keep a column: their boxes and definitions |
| `decidb/solver/decide_solve.cpp` | 07 | `SolveDecide`: the solve options, the solve, and a time limit's prompt to continue or incumbent |
| `decidb/solver/ilp_solver.cpp` | 07 | Dispatch, INF_OR_UNBD probe, ray attachment |
| `decidb/solver/solver_registry.cpp` | 07 | `REGISTERED_BACKENDS` — the one table naming every backend |
| `decidb/solver/probe_models.cpp` | 07 | Probe models for the diagnostic re-solve and ray-extraction paths |
| `decidb/gurobi/gurobi_solver.cpp`, `gurobi_loader.cpp` | 07 | Gurobi backend |
| `decidb/naive/deterministic_naive.cpp` | 07 | HiGHS backend |
| `decidb/diagnostics/decide_diagnostic*.cpp`, `decide_router.cpp` | — | Diagnostics; `decide_diagnostic_terminals.cpp` runs an engine for a failing terminal from plain inputs |

### Grammar (`third_party/libpg_query/`)

| Path | Contents |
|---|---|
| `third_party/libpg_query/grammar/statements/select.y` | Every DECIDE production |
| `third_party/libpg_query/grammar/grammar.y` | The `%expect 4` conflict budget and its rationale; the DECIDE token declarations |
| `third_party/libpg_query/grammar/keywords/reserved_keywords.list` | `DECIDE`, `MAXIMIZE`, `MINIMIZE`, `SUCH` |
| `third_party/libpg_query/src_backend_parser_parser.cpp` | `base_yylex` — the DECIDE keyword tokens (`WHEN_DECIDE`, `PER_DECIDE`, `PER_DECIDE_PAREN`, `PER_DECIDE_ROW`, `BY_DECIDE`, `AT_DECIDE`, `OVER_DECIDE`, `WITHIN_DECIDE`) |

---

## 2. Class hierarchy

### Binders

```mermaid
classDiagram
    class ExpressionBinder {
        +BindExpression()
    }
    class DecideBinder {
        +BindExpression()
        +BindAggregate()
        +BindFunction()
        +BindReducer()
        +BindDecideFrame()
        +BindKey()
        +BindConstraints()
        +BindObjective()
    }

    ExpressionBinder <|-- DecideBinder
```

`ValidateDecideNoExplicitDecisionCasts()` is a free function declared in `decide_binder.hpp`, not a method.

### Operators and the model path

```mermaid
classDiagram
    class LogicalOperator
    class LogicalDecide {
        +bound.clauses
        +bound.objective
        +AddClause()
        +CanonicalizeClause()
        +SetObjective()
        +Serialize()
    }
    class DecideCanonicalizer {
        +CanonicalizeClause()
        +CanonicalizeObjective()
        +VerifyCanonical()
        +ClassifyClause()
    }
    class DecideOptimizer {
        +Optimize()
    }
    class PhysicalOperator
    class PhysicalDecide {
        +Sink()
        +Finalize()
        +GetData()
    }
    class SolverInput {
        +constraints
        +objective_coefficients
        +keyed_mappings
    }
    class SolverModel {
        +col_lower / col_upper
        +rows
        +Build(SolverInput, VarIndexer)$
    }
    class SolverSession {
        +Solve()
        +Continue()
    }

    LogicalOperator <|-- LogicalDecide
    PhysicalOperator <|-- PhysicalDecide
    LogicalDecide ..> DecideCanonicalizer : AddClause / SetObjective
    DecideOptimizer ..> LogicalDecide : rewrites
    LogicalDecide ..> PhysicalDecide : plan_decide.cpp
    PhysicalDecide ..> SolverInput : Finalize
    SolverInput ..> SolverModel : Build()
    SolverModel ..> SolverSession : Solve() / Continue()
```

---

## 3. Key entry points



### `src/planner/expression_binder/decide/decide_binder.cpp` — stage 02
- **`DecideBinder::BindAggregate()`** — a reducer's kind, argument count and query-wide body; it judges no algebra.
- **`DecideBinder::BindExpression()`** — the one operand dispatch; an operand over a decision is a number.
- **`DecideBinder::ValidateClause()`** — where `when`, `per` and `by` may stand.
- **`DecideBinder::BindKeyScope()`** — the one key scope per set of key columns.
- **`ValidateDecideNoExplicitDecisionCasts()`** — the cast authorship boundary.
- **`BindReducer()`** — a reducer's own `when`, `per` and `by`.

### `src/planner/decide/decide_canonicalizer.cpp` — stage 04
- **`CanonicalizeClause()` / `CanonicalizeObjective()`** — one clause record, canonicalized in place.
- **`Decompose()` / `PeelScale()` / `BuildAdditive()`** — shared by both clauses.
- **`ClassifyClause()`** — `PER_ROW` / `AGGREGATE` / `VALUE`, stored on the clause once.
- **`VerifyCanonical()` / `VerifyCanonicalObjective()`** — non-mutating, throwing.

### `src/planner/decide/decide_product_form.cpp` — stage 04
- **`NormalizeProducts()`** — the bottom-up rewrite rule that writes every product of decisions in the one spelling.
- **`ReadDecideProduct()` / `BuildDecideProduct()`** — the reader of the spelling and the builder every pass that
  multiplies uses.
- **`DecideDegreeOf()`** — polynomial degree, not occurrence count: the one definition.

### `src/planner/decide/decide_shape_check.cpp` — stage 04
- **`DecideShapeCheck::CheckConstraints()` / `CheckObjective()`** — the algebra of each comparison and of the
  objective's body, judged once on the canonical spelling by `CheckClause()`; every refusal carries the node's
  location.

### `src/include/duckdb/planner/decide/decide_tree_terms.hpp` — stages 02 to 05
- **`BoundDecideClause`** — one row of SUCH THAT, or the objective: its body, its scope (`DecideClauseScope`), its
  origin and the facts the canonicalizer and the rewrites record about it. The bound clauses are a
  `vector<BoundDecideClause>`, so every stage that reads them loops over the list and reads fields.

### `src/planner/operator/decide/logical_decide.cpp` — stage 03
- **`AddClause()` / `CanonicalizeClause()` / `SetObjective()`** — the only post-planning entry points.
- Serialization is not here: `LogicalDecide::Serialize()` / `Deserialize()` are generated
  into `src/storage/serialization/serialize_logical_operator.cpp` from
  `storage/serialization/logical_operator.json`.

### `src/planner/decide/decide_source_provenance.cpp` — stage 03
- **`DecideReplaces()`** — the location rule's one helper: a replacement takes the
  query location of the node it equals in value (architecture.md § 3).
- **`RenderDecideSource()`** — the one user-facing expression renderer, used by
  both EXPLAIN paths and by the diagnosis labels. It cuts a located node's span from
  `DecideSourceText` and reprints only a node with no location.
- **`CollectDecideClauseLayers()`** — the EXPLAIN printer of the clause records, shared by the
  logical and physical operators.
- **`InitializeConstraintSourceInfo()` / `FinalizeConstraintSourceInfo()`** — the
  per-clause display registry, indexed by `source_clause_id`.

### `src/optimizer/decide/decide_optimizer.cpp` — stage 05
- **`OptimizeDecide()`** — the pass sequence. Each pass body lives in a
  `decide_rewrite_*.cpp` sibling (or `decide_singleton_row_folding.cpp`); this file keeps
  the dispatcher and the helpers the passes share, declared in
  `decide_optimizer_internal.hpp`.

### `src/execution/operator/decide/physical_decide.cpp` — stage 08
- **`GetGlobalSinkState()`** — checks that what the descent reads is a function of the arriving
  row alone, then constructs the sink state.
- **`Sink()` / `Combine()`** — materialize into a `ColumnDataCollection`.
- **`Finalize()`** — the descent over the buffered rows, the evaluation, assembly, then `FormulateModel` and
  `SolveDecide`, and a switch over the outcome.
- **`GetData()`** — readback with type-specific projection.

### `src/decidb/formulation/ilp_model_builder.cpp` — stage 06
- **`SolverModel::Build(SolverInput &, const VarIndexer &)`** — four steps in order:
  the columns, the objective, the raw rows (a helper's rows ahead of the clause rows that read it), and the clause
  rows, linear and quadratic, then the two native lists (general and indicator
  constraints) carried across in flat columns. Takes
  `SolverInput` by non-const reference so raw global constraints can be moved.
- **`SolverModel::ModelClass()`** — what the built model demands of a solver; the
  fact stage 05's plan-time prediction is checked against.
- **`SparseCoeffAccumulator`** — reusable scratch, dense or sorted-pairs.

### `src/decidb/solver/ilp_solver.cpp` — stage 07
- **`SelectSolverBackend()` / `SolveModel()`**. `SolveModel` takes the backend chosen
  at plan time rather than resolving one, and asserts the built model is within that
  backend's declared capabilities before loading it.

### `src/decidb/solver/solver_registry.cpp` — stage 07
- **`REGISTERED_BACKENDS`** — the one table naming every backend: identifier, display
  name, availability probe, capabilities, session factory. Adding a backend is adding a
  row; nothing else in the tree branches on which one is in play.
- **`SolverBackend`** — the handle the pipeline passes around, and
  **`SolverRegistry::Find` / `Backends`**.

### `src/optimizer/decide/decide_solver_gate.cpp` — stage 05
- **`DeriveDecideModelClass()` / `RequireDecideSolverSupport()`** — the plan-time model-class gate
  (`ClassifyDecideModel`). Refuses, before a row is read, a query whose model class the chosen
  backend cannot take.

---

## 4. Keyed variables end to end

`per K: x TYPE` from the grammar to readback. A reducer's own `per K'` uses the same key scopes; only a declaration owns solver columns.

| Struct | Where | What |
|---|---|---|
| `DecideKey` | `logical_decide.hpp` | One entry of `LogicalDecide::keys`: `text` (the key as first written) and `elements` (`DecideKeyElement`: bound `expression`, `name`, `null_mode`) |
| `KeyedScopeInfo` | `logical_decide.hpp` | `key` (an index into `keys`), `signature` |
| `KeyedMapping` | `solver_input.hpp` | `num_classes`, `row_to_class`, `absent_class` — built at execution |
| `VarIndexer` | `ilp_model.hpp` | The four-block layout and `Get` / `InstanceColumn` / `NumInstances` |

The path:

1. **Grammar** — `decide_per ':' ColId decide_type` in `select.y`, which
   builds a `PGDecideDeclaration` with the `per` as its scope.
2. **Binder** — `DecideBinder::BindKeyScope` resolves each key element (a column, or a
   relation standing for its stored columns), finds or creates the key's entry of the
   key table and the one scope for that key, and `DecideVarScopeInfo::Keyed(idx, K)` records it (a `KEYED`
   scope with its key as written).
3. **Logical plan** — the key table's elements keep the key columns alive through
   column pruning (`LogicalDecide::EnumerateExpressions`).
4. **Plan creation** — binding resolution turns each key element into a chunk position,
   as it does every expression the operator owns.
5. **Optimizer** — a helper decision of the value rewrite over a `by` key (every MIN or MAX over decisions among them)
   is a `KEYED` decision too: its scope has no key columns (`DecideValueHelperOfScope` finds the helper from the
   scope), and its entities are the `by` groups among the rows the link's clause keeps
   (over `by ()` it is query-wide). The other rewrites' auxiliaries are row-scoped; the indicators of a
   MIN/MAX closing side are global auxiliaries stage 06 allocates.
6. **Execution PHASE 1.5** — composite NULL-safe key → class id → `row_to_class`;
   a NULL in a written key column is no class (the row maps to `absent_class`, fixed at 0), and a
   relation's columns compare NULL as a value.
7. **Model building** — one solver column per entity; coefficients from rows sharing
   an entity **accumulate** through `SparseCoeffAccumulator`.
8. **Readback** — `var_indexer.Get(var_idx, row)`, so every row of an entity gets the
   same value.
