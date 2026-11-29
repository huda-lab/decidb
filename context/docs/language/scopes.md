# How scopes are built

How `per`, `when` and `by` (see [guide.md §1.1, §5–§7](guide.md#11-scopes-per-when-by)) are carried from the parser
to the solver, and why each layer does what it does. Stage details are in `../README.md#pipeline-stages`.

## The design in one paragraph

A scope is data attached to a clause, not a rewrite of it. The binder records a clause's `when` and `per` on its
record and each reducer's own filter, key and `by` key on its node; the canonicalizer reads them once to choose the
clause's shape and to build the data checks; execution partitions rows by each key and reads only the rows a `when`
keeps. No layer turns a scoped clause into a different unscoped one, so EXPLAIN, DIAGNOSE and messages can always quote
the clause the user wrote.

## Parser

- The lexer filter `base_yylex` (`third_party/libpg_query/src_backend_parser_parser.cpp`) turns the words into
  DECIDE-only tokens inside a DECIDE clause: `WHEN_DECIDE`,
  `PER_DECIDE`, `PER_DECIDE_PAREN` before `(`, `PER_DECIDE_ROW` before `ROW`, and `BY_DECIDE` for a `BY` right after
  `)`. Ordinary SQL never sees these tokens, so `GROUP BY`, `CASE WHEN` and columns named `per` are unaffected. A
  `WHEN` inside `CASE … END` stays SQL's (`decide_case_depth`), so a `CASE` parses as SQL.
- The lexer state is pushed at every `DECIDE` and `SUCH` and popped when the clause reduces
  (`PGDecidePushLexState` / `PGDecidePopLexState`), so a nested DECIDE leaves the outer clause's keywords intact.
- Grammar (`third_party/libpg_query/grammar/statements/select.y`): `decide_when`, `decide_per`, `decide_scope`,
  `decide_by`. A scope is a `PGDecideScope`, which the transformer turns into a `DecideScope` (`when`, `per`, `key`,
  `location`; `src/include/duckdb/parser/decide/parsed_decide.hpp`) on a `DecideClause`, a `DecideDeclaration` or a
  `DecideReducerExpression`, which also holds a `by`. `%expect 4`, all from the optional declaration slot.
- The grammar has only the current spellings: an old one is an ordinary syntax error (R13).

## Binder

- `ValidateDecideScopeSpellings` (`decide_binder.cpp`) checks where a scope and a `by` may stand and that conditions
  and keys use data only. `RefuseQualifiedDecisionReferences` (`decide_declarations_binder.cpp`) refuses `D.x`.
- **Declarations.** `BindDeclarations` resolves a key through `FindOrCreateKeyScope`: each element against the query's
  own `FROM` (a declared decision is refused first, then a column, then a relation standing for its stored columns).
  `FindOrCreateDecideKey` de-duplicates the key and puts its elements in one order, so equal keys share one entry of
  the key table and one `KeyedScopeInfo`. `DecideVarScope` records `ROW`, `KEYED` or `GLOBAL` (query-wide); a keyed
  declaration's `DecideVarScopeInfo` also keeps the key as written (`declared_key`) for messages. It is one struct
  rather than parallel arrays so an auxiliary appended by the optimizer cannot desync a scope from its key.
- **Constraints.** `DecideConstraintsBinder::BindClause` binds the body into one record per row (`BoundDecideClause`)
  and the scope into each record's `DecideClauseScope`: `when` as `scope.when`, `per` as `scope.per` with its key's
  entry in `scope.class_key` (`INVALID_INDEX` for `per ()`). A scoped clause may hold a parenthesized `AND` of
  comparisons, each of which takes the scope. The
  record takes the location of the `per` (`per_location`), where the parser kept the key's text, so a message quotes the key as written.
- **Reducers.** `DecideBinder::BindReducer` puts the inner `when` on `BoundDecideReducerExpression::filter` and sets
  the node's `per` to the key scope of an inner `per`. It registers the `by` key in
  `LogicalDecide::keys` (one entry per key; keys compare as sets, a key holding a subquery by its text,
  `FindOrCreateDecideKey`) and sets the node's `by` to its index. Each fact is a field of its own, so the binder's
  `per` and its kind stand on one node without meeting.
- **Objective.** `DecideObjectiveBinder::BindObjective` wraps a front `when` the same way; `per ()` adds
  nothing. `outer(per k: inner(e) by (k))` binds as any nested reducer (D81): `outer` with its `per` `k`, `inner`
  with its `by` key.
- A `CASE WHEN` that reads no decision is data wherever it stands, a per-row coefficient as `COALESCE` over data is; a
  `when` condition, a key and a `by` key are SQL over the rows and accept one. A `CASE` over a decision is refused by
  the shape check after canonicalization (*"CASE over a decision is not supported"*,
  `../pipeline/04_canonicalizer/done.md` §3.11).

## Canonicalizer — shape and checks

`DecideCanonicalizer::ClassifyScoped` (`decide_canonicalizer.cpp`) reads a comparison's decision side once and picks
its shape ([guide.md §6.4](guide.md#64-how-a-clause-becomes-model-rows)):

| Shape | When | Model rows |
|---|---|---|
| ROWS | no decision-bearing reducer | one per class, from its first kept row |
| AGGREGATE | decision reducers sharing one `by` key, whole-query factors, terms beside that are one value per group (scope query-wide or the `by` key) | one per `by` group, under the group's tightest bound |
| VALUE | anything else (a term beside a reducer finer than the `by` key, row-varying factor, different `by` keys, a reducer inside an expression, a product of decisions beside a reducer, a `MIN`/`MAX` beside another term with a `by`, a non-constant bound or a query-wide decision) | each decision reducer becomes a helper decision, one instance per `by` group; then one row per class |
| UNSUPPORTED | `AVG` under `<>` with anything but plain `AVG`s | refused |

The shape is decided here, once, because a later layer that re-decided it would need its own copy of these rules; the
canonicalizer never opens a term, so a filtered or grouped reducer is one atom to it.

- **VALUE.** The clause's record holds the shape (`BoundDecideClause::shape`). `DecideOptimizer::RewriteScopedReducers`
  (`decide_rewrite_scoped.cpp`) replaces each decision reducer with a helper decision (`__value_<n>__`, reused for a
  repeated occurrence in the same clause) and records it in `LogicalDecide::helper_definitions` (kind `REDUCER_VALUE`). The helper is
  `INTEGER` when the reducer's value is whole (`DecideValueIsWholeNumbered`, the same test stage 04's integer step
  uses), query-wide for `by ()`, otherwise keyed on its own `by` groups among the clause's kept rows. A
  `MIN`/`MAX` helper gets the envelope side its rows push it toward, the closing side otherwise, both for `=`, `<>` or
  an unknown sign (`ExtremumPushOf`). Stage 06 (`linearization_reducer_value.cpp`) boxes each helper by its members'
  reach (`DeriveReducerValueBounds`, alternated with the ABS bound derivation to a fixed point) and emits its
  definition: an equality row per group for `SUM`/`AVG`, an extremum link per group for `MIN`/`MAX` through
  `EmitExtremumLink`.
- **Factors.** `PeelScale` moves a factor outward onto the reducer and keeps it there to the solver row, so `MIN`/`MAX`
  stay exact under a negative factor. It refuses a decision as the factor and a row-varying factor in the objective.
  Whether a column is query-wide is not a shape question — after flattening, a column, an uncorrelated and a
  correlated subquery all look alike — so `Binder::PlanDecide` hands the canonicalizer an allow-list of the table
  indexes uncorrelated subqueries flattened into. Anything not on it is row-varying. (The reverse test, "not the
  reduced relation's own column", would silently admit a correlated subquery.)
- **Easy `MIN`/`MAX` absorption.** An easy `max(m) <= K` / `min(m) >= K` with no `when` and no filter, whose member is
  affine in one decision with constant coefficients, is a bound on every member, absorbed into the decision's box
  (`DecideReadSingletonRow`, `decide_singleton_row_folding.cpp`, D41), in any affine spelling with a constant other
  side: `max(-x) <= 2` is `x >= -2`. With a `when` or a filter, an easy `min(m) >= K` is not absorbed; it replaces
  the default floor of 0 on the members it reads (D41). The reducer stays in the tree so EXPLAIN and DIAGNOSE quote
  the clause as written.
- **Variant signatures** (D70). `BuildConstraintSignatures` and `BuildObjectiveSignatures`
  (`decide_canonicalizer.cpp`) record, right after canonicalization, the signature of every scoped expression with a
  field (`LogicalDecide::signatures`): each `per K:` clause, in its record (`scope.signature`), each
  relation-qualified reducer over decisions, given a keyed scope of its own (`KeyedScopeInfo::signature`), and the
  objective (its record's `scope.signature`). A field is a data value (the data terms of one additive context summed into one,
  D83), a decision by instance, or a reducer's `by` key; one the key holds by construction (`KeyHoldsField`) is none.
  Execution numbers the rows by key and fields (a set E's instances in the descent), so a class splits only where the
  data differs.
  The bound-side rewrite adds value checks (`LogicalDecide::value_checks`) for the data values bounds read; an empty group is no check:
  execution skips its instance (D68, `DecideAbsence::SkipEmptyReducers`).

## Optimizer

- `RewriteScopedReducers` (VALUE shape, above), after `RewriteBilinear` and before the MIN/MAX passes. It also takes
  nested reducers (guide §5.5): the canonicalizer gives a clause that holds a nest the VALUE shape, and sets
  `holds_reducer` on the
  outermost reducer of each nest in the objective (`TagNestedObjectiveReducers`, D81). Every reducer of a nest becomes
  a helper decision keyed by its path key (`DecideReducerPath`, `FindOrCreateDecidePathKey`), innermost first, over
  the rows its path keeps; a member is pinned on the side its readers push it, through `MIN` and `MAX` as through
  `SUM` and `AVG` (D79). The objective's `sum(per K:
  inner(e) by (G))` with `K` in `G` stays as written and is read in place (`decide_rewrite::ReadNestInPlace`).
- `RewriteRhsAggregates` (`decide_rewrite_rhs_bounds.cpp`) turns every reducer on a bound into a side-table column of
  the source, grouped by its `by` key over the rows the clause keeps, and reduces a varying bound to its group's
  tightest value (keeping every value for `<>`). A reducer nested in a bound's reducer is recorded first, grouped by
  its path key over the rows its path keeps, and the reducer around it reads its column.
- Rows a rewrite adds for a clause (`IN`, `ABS`, `norm` L0) keep the clause's `when`.

## Execution

In `src/execution/operator/decide/` (the tree: `decide_descent.cpp`, `decide_tree_columns.cpp`,
`decide_model_emitter.cpp`):

- The descent reads each node's `when` first, on the rows that reach it (`DecideDescent::Gate`, the `and`/`or` order
  of guide §6.3), and passes on only the rows it keeps, so every other expression runs only on those rows.
- A key's dictionary (`DecideKeyMap`) partitions rows by the key, NULL a class; the nodes of one key share it, so
  every clause and check on the same key shares the numbering. An empty or constant key is one group.
  `DecideGroupClassSets` lists the classes a model row stands for (DIAGNOSE's `group` column).
- The model emitter's keyed mappings give every row its class's solver column, for keyed decisions and for helpers;
  the objective's signature must have one variant (D72).
- An inner `per` keeps one row per class in each group, among the rows the reducer reads: its operand
  holds one entry per class, and the reducer reads each one's first row (`FirstOfEachInstance`). AVG's denominator then
  counts classes without special code. A reducer whose body has a field keeps one row per variant of each class: its own
  keyed scope numbers the rows by key and signature (D71), so every row it keeps stands for rows that read the same
  value. The mask is per term, so `sum(per D: a * open) + sum(b * ship)` de-duplicates only the first.
- The tree's term records (`decide_tree_terms.hpp`) carry a clause's scope as one `DecideClauseScope` — `when`,
  `per` (`PerRole`: `NONE`, `ONE_ROW_PER_CLASS`, `NAMES_CLASSES`) and `class_key` — embedded in `DecideConstraint`
  (beside its `group_key`), and on `DecideObjective` as `when_condition`; an objective
  AVG read in place divides by the groups of its `avg_group_key`. Each key is an index into `LogicalDecide::keys`.

## Rendering

`CollectDecideClauseLayers` (`decide_source_provenance.cpp`) loops over the clause records, building the front
qualifier from each record's scope (`FrontQualifier`, `RenderDecidePerKey`), which read the cut text. `RenderReducer` prints a
reducer's own scope and `by`, at every level of a nest. See [explain.md](explain.md).

## Scale

A clause emits one row per class (ROWS, VALUE) or per `by` group (AGGREGATE), so a high-cardinality key multiplies
the model. The optimizer's work on large models is in `../pipeline/05_optimizer/done.md`.

## Tests

The scope suites, the statements they state their cases with (`testkit/oracle/scoped.py`, solved and judged by the
language oracle through `testkit/cases/scoped.py`) and `testkit/oracle/brute_force.py` are described in
`../testing/scope_suite.md`: the scope suites under `test/decide/suites/` and
`test/decidb/test_scope_parser.test`. `suites/language/scopes/test_combinations.py` runs 784 cells against the oracle.
`suites/messages/test_removed_spellings.py` writes the old spellings and checks each is a syntax error.
