# Stage 02 — Binder

Resolves names, scopes and types; recognizes reducers; and refuses what only
binding can see (§2). The algebra of a clause is judged after canonicalization, by the
shape check of stage 04. It produces a bound representation and
nothing else — it does not move terms across a comparison, flip a relation, or
choose a solver formulation.

**Key source files**

- `src/planner/expression_binder/decide/decide_declarations_binder.cpp` —
  declarations, their scopes and types, the parsed-tree validators, then the two
  clause binders (`BindDeclarations`; the DECIDE section of `BindSelectNode` in
  `bind_select_node.cpp` only calls it)
- `src/planner/expression_binder/decide/decide_binder.cpp` — shared DECIDE expression
  rules: reducers, a reducer's own scope and `by`, key scopes, and where
  `when`, `per` and `by` may stand
- `src/planner/expression_binder/decide/decide_constraints_binder.cpp` — `SUCH THAT`
- `src/planner/expression_binder/decide/decide_objective_binder.cpp` — `MAXIMIZE` / `MINIMIZE`

---

## 1. Variable declarations

Each entry of `statement.decide->variables` is a `DecideDeclaration` (`parsed_decide.hpp`):
the name, the type (`DecideVariableType`), the `per` as a `DecideScope` (`DecidePer`:
`NONE`, `ROW`, `ALL` for `per ()`, `KEY` with its key) and the location.
`BindDeclarations` reads the fields. Every declaration's name is checked and collected before any key
resolves, so a key can be told from a decision declared before or after it. The checks:

| Check | Message |
|---|---|
| Name collides with a column of the FROM clause, a `USING` column included | `decision 'x' has the name of a column` |
| Name declared twice | `decision 'x' is declared twice` |

Each is a Binder Error at the declaration. The messages of every layer are in [`../../language/errors.md`](../../language/errors.md).

A decision is registered under its bare name, and only that name references it.
The decisions form one binding of type `BindingType::DECIDE` (`BindContext::AddDecideBinding`), which a
query never names as a table. Its name ends in a NUL byte, which no SQL text holds, so no written table name
equals it in any lookup, `table.*`, or `EXCLUDE` list: `decide_variables.x` names a relation the query must
have. The binder still qualifies a bare decision with that name, as DuckDB qualifies every bare column. When a
written table name is not found, DuckDB's list of candidate tables leaves the binding out, so the error offers
the query's own relations.
`ValidateData` (§4a) refuses `D.x`, where `D` is a relation of the FROM
clause with no column `x` and `x` is a decision, in a `when` condition, a `per` key, a
`by` key or a frame's order key and `within`: *"'D.x' is a decision, which when, per and by
cannot read"* (D43). Anywhere else `D.x` is no decision: it is an ordinary column name,
and the SQL binder reads it (a qualified name that binds to a column, a struct field or a
`USING` column is left to it).

WHERE is planned below the DECIDE operator, where a decision has no value yet, so it
refuses one. After WHERE binds, `RefuseDecisionInWhere` (`bind_select_node.cpp`) looks
for the DECIDE binding in the filter, directly or as a correlated column of a subquery:
*"'x' is a decision, which WHERE cannot read"*, at the decision. HAVING, QUALIFY, GROUP BY,
ORDER BY and the select list are planned above DECIDE and read its result, so a
decision is a column there.

### Scope

Three scopes, recorded per variable in `variable_scopes` as a `DecideVarScopeInfo` (`common/enums/decide.hpp`; the
enum `DecideVarScope` is `ROW`, `KEYED`, `GLOBAL`):

| Declaration | Scope | Meaning |
|---|---|---|
| `x TYPE`, `per row: x TYPE` | `Row()` | one decision per result row |
| `per K: x TYPE` | `Keyed(scope_idx, K as written)` | one decision per class of `K` |
| `per (): x TYPE` | `Global()` | one decision for the whole query |

`Keyed` is a `KEYED` scope that also records `declared_key`, so a message can name
the decision as declared.
`per ()` creates no key scope. The names of the query-wide decisions travel to the two
clause binders (`scalar_variables`), which treat such a decision as one value.

Every key the clauses write is an entry of one key table (`DecideKey`,
`logical_decide.hpp`; [../03_logical_plan/done.md §4](../03_logical_plan/done.md#4-what-logicaldecide-carries)):
the key as first written (`D.depotID, S.customerID`, `D`, `()`) and its elements, each
a bound expression with the name a message prints and a NULL mode (`VALUE` for a column
a relation element stands for, `NO_GROUP` for one written on its own).
`FindOrCreateDecideKey` finds the entry with the same elements as a set, or appends one.
A keyed decision points at an `KeyedScopeInfo`: the key. One scope exists per key, whichever spelling names it: a declaration's
`per K` and a reducer's own `per K` (§3) both go through `DecideBinder::BindKeyScope`.

### Keyed declarations

`DecideBinder::BindKeyScope` (`decide_binder.cpp`) builds the scope of `per K:` from the
declaration's key, each element read straight into a `DecideKeyElement` (`BindKey`, which a
clause's `per` and a frame's `within` call too). Each key element resolves against the query's own bind context —
never an outer query, whose column would be one constant per run of this one:

1. A declared decision, by its name: *"'x' is a decision, which when, per and by cannot
   read"*. A decision named like a column was already refused by the
   conflict check, so a name never means both.
2. A column, resolved as SQL resolves it (`BindContext::GetBinding(alias, column)`):
   `R.c`, `S.R.c`, `C.S.R.c`, or an unqualified `c` — the `USING` primary relation's
   for a `USING` column (a `FULL OUTER JOIN USING` column has none: *"'depotID' is merged
   by FULL OUTER JOIN USING"*), else the one relation that has it
   (DuckDB's ambiguity error otherwise).
3. A relation (`R`, `S.R`, `C.S.R`), standing for its stored columns.
4. A column of an outer query: the outer-query refusal (§ the outer-query refusal below).
5. Otherwise *"'depot' is not a column or a relation of the FROM clause"*.

`rowid` and a generated column are not stored columns: named, they are an error;
inside a relation, they are skipped. Columns are registered through
`TableBinding::GetColumnBinding` for a base table, so the scan keeps them.
`FindOrCreateDecideKey` de-duplicates them and puts them in one order (columns by
binding, then other expressions by their text), so equal keys share one entry and one
grouping however they were written.

### Types and domains

| Declaration | `var_types[i]` | `is_boolean_var[i]` |
|---|---|---|
| `x INT` | `LogicalType::BIGINT` | false |
| `x BOOL` | `LogicalType::INTEGER` | **true** |
| `x REAL` | `LogicalType::DOUBLE` | false |

`INT` is **`BIGINT`, not `INTEGER`**. This is the only layer that fixes the width
of a decision's result column, and it must choose one wide enough for any value
the solve can legitimately reach — which is not something a bound can tell it. A
decision's real limit may arrive as a column read at execution (`x <= cap`), or as
an aggregate row that bounds no single variable at all (`SUM(x) <= 5000000000`),
so there is nothing here to inspect and range-check. A 32-bit column would push
the failure to readback, where the excess is silently truncated and the type's
limit returned as the answer. `BIGINT` also matches what DuckDB
returns for generated integers (`range()`). `BOOL` stays `INTEGER`: its domain is
`0`/`1`, so it cannot overflow, and widening it would move a result column type
for no gain. Readback still range-checks both (stage 08, `Type-specific
projection`) — a double stops counting consecutively past `2^53`, which no
integer width fixes.

`BOOL` is a *domain*, not a storage type. **No `x >= 0` or `x <= 1` constraint is
ever synthesized.** `is_boolean_var` carries the `[0,1]` box from here through
`LogicalDecide` to `PhysicalDecide::Finalize`, which reports the variable's type
as `LogicalType::BOOLEAN` on `SolverInput`, and the model builder applies the box
and the `is_binary` flag from the type alone
(`SolverModel::Build`, `ilp_model_builder.cpp`). Auxiliary indicators that must stay
`INTEGER`-typed so they can appear in arithmetic like `M * z` (IN-domain and L0
indicators) use exactly the same signal.

Default bounds come from the type at model-build time: `[0, 1e30]` for INTEGER
and DOUBLE, `[0, 1]` for BOOLEAN. A user bound that widens a BOOLEAN past its
domain downgrades the column from binary to a bounded integer rather than sending
the backend a contradictory pair.

---

## 2. What the binder refuses, and where the algebra is judged

Four layers refuse a DECIDE query, each for what only it can see:

| Layer | Refuses |
|---|---|
| Parser (stage 01) | Syntax: the grammar's own errors (a missing type, a comma between constraints), a removed spelling among them. |
| Binder (this stage) | Binding: names, scopes, aggregation levels, function resolution. A shape the language allows and DeciDB does not handle is *"is not supported"* (Not implemented Error); a nesting the language keeps out is *"is not allowed"* (D80). What only this stage can see: cast authorship, a reducer's kind, argument count and body, a window function, a truth value read as a number. |
| Shape check (stage 04, `DecideShapeCheck`) | Algebra: a clause that reads no decision, the function and operator vocabulary over a decision, exponents, division by a decision, `CASE` over a decision, degree, a square or `ABS` of decisions in a frame, and the integer step of `<`, `>` and `<>` (`../04_canonicalizer/done.md` §3.11). |
| Solver gate (stage 05, `RequireDecideSolverSupport`) | What the chosen backend cannot take: quadratic rows on HiGHS, non-convexity, MIQP, a singular Q. |

**What this stage refuses.** Each of these needs the parsed tree, the declared types or the binding context:

- a name that collides, a decision used where only data may stand, `D.x` (§1, §4a);
- a volatile function, below;
- a user-written cast over a decision (`ValidateDecideNoExplicitDecisionCasts`): authorship is observable only on
  the parsed tree (`../04_canonicalizer/done.md` §3.6);
- a NULL beside a decision, a reducer with the wrong number of arguments, a reducer whose body is query-wide decisions
  only, a reducer inside a reducer, a window function in a clause, a non-scalar subquery or one that reads a decision
  (§3, §4a, §4);
- an operand over a decision that is no number (*"'x > 1' reads a decision and is not a number"*), and an `OR` between
  constraints (§4);
- the *"is not supported"* shapes of binding: an aggregate that is not a reducer, a constraint
  that is no comparison, `IN` on a reducer, a norm order, a scope inside a subquery (§3, §4, §4a).

**Why the algebra is not judged here.** The binder sees the tree as the user wrote it, and one polynomial has many
spellings: `2*x*x`, `x*2*x`, `w*x*x` and `(x-t)*(x-t)` are products with different trees. A judgement on that tree
needs a recognizer per spelling, a list of cases that keeps growing, and each gap in it refuses a legal query. That
holds for what a side is made of (a function, a data reducer used as a factor) as much as for degree. After
canonicalization every product has one spelling (`../04_canonicalizer/done.md` §3.3b), so the shape check reads each
shape one way and carries no list of cases. The check runs before any optimizer rewrite, so whether a query is legal
cannot depend on what a rewrite did. A refusal underlines the term: a respelled node keeps the source location of the
term it replaces.

The binder keeps no definition of degree. `DecideDegreeOf` (`decide_product_form.cpp`) is the one, and the shape check
the one place that refuses on it.

**Volatile functions are refused** (`RefuseVolatile`, `decide_declarations_binder.cpp`),
over every expression of the bound clause (`BoundDecide::EnumerateExpressions`: the constraints, the objective, the
keys and the frames): *"a volatile function is not allowed in a DECIDE clause"*, at the call. The check reads each function's own
stability, since `IsVolatile()` is also true for every expression above a volatile one.
Every later stage reads a clause more than once (the signatures, the rows, the
bound-side window, direct solve's plan), so one volatile value would select different
rows each time; refusing it here is what lets those stages evaluate a clause freely.
A value computed once per row in a subquery or CTE before DECIDE is data and stays
legal. Functions constant within one query (`now()`, `txid_current()`) are allowed.

### Bound nodes carry a source location

Every operand of a clause binds through `ExpressionBinder::Bind` (`DecideBinder::BindOperand`), which stamps the parsed
node's location on what it bound, and `BindRow` stamps a row's. The shape check needs this to point a caret at a term,
the integer step included.

The location is also the key of the node's text. The parser kept a span of the query for every expression of the
DECIDE tail (`../01_parser/done.md` §3), `DecideSourceText`, indexed by the parsed node's query location, so a bound
node that keeps the location can be quoted as the user wrote it. Every site that builds a node in place of another
takes the location of exactly the node it equals in value (`DecideReplaces`) and an edit that changes a located
node's value clears it (`../architecture.md` §3). Copies of a bound column reference keep theirs. A macro
expansion keeps the call's location on its root, clears the body's (they index the macro's definition, not this query)
and leaves the arguments' as written (`ExpressionBinder::UnfoldMacroExpression`). A parameter is quoted as written
(`$1`).

### Names of the SELECT list

A bare name in a clause that is no decision, column or relation of the `FROM` clause stands for the expression the
`SELECT` list gives it (guide §1.3, D100). `DecideSelectNames` (`decide_binder.cpp`) replaces it by a copy of the
expression at the start of `BindDeclarations`, before the keys of the declarations bind and before any check: DuckDB's
`WHERE` does the same as it binds (`ColumnAliasBinder`), but a clause is checked on its parsed tree first (casts over a
decision, data-only places, one spelling per function), so replacing there leaves every check one form to read. It reads
the list as written, before `*` expands, so a name `* RENAME` gives is not one of them.

- **What comes first is decided once, on the list**: an item whose name is a decision, a column or a relation is not
  recorded.
- **An item may name another.** The copy is replaced in turn; the names being read are kept open, so one that reads
  itself stays and DuckDB reports it as not found.
- **The copy takes the reference's location on its root**, as a macro's expansion takes its call's, so messages,
  `EXPLAIN` and `DIAGNOSE` quote the name as written. The nodes inside keep their places in the `SELECT` list, where a
  message's caret points.
- **A key takes columns** (`BindKey`): a name that stands for an expression is refused there as any other name that is
  neither a column nor a relation.

### One spelling per function

DuckDB registers one function under several names: `pow`, `power` and `^` for `**`; `abs` for `@`; `add`, `subtract`
and `multiply` for `+`, `-` and `*`; `mean` for `avg`. At the start of `BindDeclarations`, before any check reads a
name, `RespellDecideAliases` renames every call in the DECIDE clauses (both sides of each constraint, the objective,
reducer bodies, data, `when` conditions and `by` keys) whose name resolves in the catalog to an alias of a built-in
function, scalar or aggregate, to its primary. A subquery is left as written.

- **The relation is DuckDB's registration.** An alias is registered with its primary's implementation, and the
  `*_ALIAS` macros of the function lists record the primary (`StaticFunctionDefinition::primary`, kept as
  `FunctionEntry::primary_name`). DeciDB keeps no alias list, and the canonical names are DuckDB's primaries. The
  lookup resolves a name as the binder does, so a user's macro of the same name is the function called and is left
  as written.
- **An alias answers as its primary does.** Every check from here on matches one name per function: the objective's
  composition of a reducer (`+`, `-`, `*`, §5), the whole-number check of a strict comparison, `IsBoundAvgAggregate`,
  the shape check, and every rewrite and direct-solve rule. So `multiply(x, v)` answers as `x * v`,
  `MINIMIZE multiply(sum(x), 2)` as `MINIMIZE sum(x) * 2`, and `add(x, 0.5) < 3` as `x + 0.5 < 3`.
  A function DECIDE accepts over a decision is accepted under each of its names.
- **The written name is display only.** The call keeps the name the user wrote in a field, `written_name`: on
  `FunctionExpression` from the respelling, on `BoundFunctionExpression` beside `is_operator`, and on
  `BoundDecideReducerExpression`. It is copied and serialized and left out of `Equals` and `Hash`. `DecideWrittenName`
  and `BoundDecideReducerExpression::WrittenName` read it: the DECIDE renderer, `ToString` of a bound function or
  reducer, and messages print it. Two calls that differ only in it are equal, so `pow(v, 2)` and `power(v, 2)` in one
  product are a square, and `mean` and `avg` of one body share a helper.

The respelling runs here, not in the canonicalizer, because the binder's own checks read names (a reducer's kind, a
norm) before stage 04 runs. A plan reads the written name from the field, since cutting it from the source text fails
for an infix `^`.

---

## 3. Reducers

`IsDecideAggregateName` recognizes `SUM`, `AVG`, `MIN`, `MAX` as DECIDE reducers, and `DecideBinder::BindAggregate`
binds them in a constraint and in the objective as a `BoundDecideReducerExpression` (`../03_logical_plan/done.md`, The bound
expression classes): `FunctionBinder` picks the overload, the return type and the argument casts, and the node takes
them. The optimizer, not the binder, decides their formulation. Two rules hold at every
position, a constraint side, beside another term, under a `by` or in the objective:

- A reducer takes exactly one argument: `max(x, 2)` is DuckDB's top-n aggregate, which returns a list
  (*"'max(x, 2)' has 2 arguments"*).
- A reducer whose body is query-wide decisions only (`IsRowInvariantExpression`: every leaf a literal, a query-wide
  decision or a subquery that names no per-row decision, `ReadsRowDecision`) is refused: *"'cap' is a query-wide
  decision, so 'sum(cap)' has no rows to reduce"*. Once and once per row are different problems, and neither reading is
  chosen silently. `sum(x + cap)` and `sum(cost * cap)` are not refused. The same rule holds for a `norm` and for a
  range frame's reducer, with no exemption: once and once per row are different problems for
  them too. `norm(e, p)` binds as a reducer with no function whose `norm` field (`DecideNorm`) holds its order and,
  for `norm(e, 0, M)`, its bound; its body is a number.
  Stage 04 replaces the orders 1, 2 and 'inf', and an L0 norm of data, by their definitions, and stage 05 lowers an L0
  norm of a decision. The node takes the location of the `norm(...)` call, so an error at it points there. `COUNT`
  binds as any reducer, and stage 04 gives one over decisions its definition over data.

### A reducer's own `when` and `per`

A reducer written with a scope or a `by` is a `DecideReducerExpression` (`../01_parser/done.md` §3).
`DecideBinder::BindReducer` binds its call, then its scope. The condition binds as data, cast to `BOOLEAN`,
onto `BoundDecideReducerExpression::filter`, which physical extraction copies onto each
term the reducer produces. A `per K` sets the node's `per` to the exact
key scope of `K` (`BindKeyScope`; an empty key for `per ()`), whose classes the
reducer counts once. `per row` adds nothing. The `by` key binds last (§4a).

### Relation-qualified reducers

A reducer whose own key names a relation, `sum(per D: expr)` (../../language/guide.md §5.3), is a relation-qualified
reducer. The relation's stored columns form the key (`AddRelationColumns`), and `BindKeyScope` finds or creates
the key's scope, whose index the reducer's `per` field holds.
Nothing is checked against the body at bind time: a body that reads more than `D` holds -- a column of another
relation, a per-row decision -- is one value per variant of each tuple (D71), which the signature of stage 04 records.
Refused at bind time: a key element that is not a column or a relation of the FROM clause, and on the decision side a
body of query-wide decisions alone (`BindAggregate`, as for any reducer).

A key may name more than one relation, `sum(per D, T: expr)`. The key is every named
relation's stored columns, so a row is a duplicate only when it repeats on **every**
named relation's key at once. Concretely: naming a relation removes the fan-out it
would otherwise contribute; a relation left unnamed still contributes its fan-out,
uncollapsed.

One consequence: naming every relation a query joins is a no-op. With exactly two relations
in the query, `sum(per D, T: expr)`
and unqualified `sum(expr)` are the same reducer, because the composite key
already *is* the join-result row — there is no third, unnamed relation left to
contribute fan-out for the qualifier to collapse. The two forms only diverge
once a relation is left out of the list while still appearing in the join.

The key is a set of columns, sorted by binding, so `sum(per D, T: ...)` and `sum(per T, D: ...)`
share one scope and one `KeyedMapping`.

---

## 4. Constraints

One binder, `DecideBinder`, binds every clause: `BindRow` reads what a row is, a comparison or an `IN`, and
`BindExpression` binds every operand below it and the objective, by one dispatch. Neither moves anything.
`IsSupportedComparison` gates the operator set (`=`, `<`, `<=`, `>`, `>=`, `<>`; a `BETWEEN` is its two comparisons). It
classifies no side: whether a side reads a decision, what it is made of, and which side holds the decisions are judged
on the bound tree, after canonicalization, by the shape check (`../04_canonicalizer/done.md` §3.11). It does not flip
`5 >= x` into `x <= 5` — the canonicalizer does that on the bound tree.

A constraint that is no comparison is refused at its node: a bare decision or frame as *"'x' is not a comparison"*, any
other shape (`x IS NULL`, `x + 1`, `x IN (SELECT 1)`) as *"'x IS NULL' is not supported"* (Not implemented Error).

`BindConstraints` takes the constraints as a `vector<DecideClause>` and appends to `BoundDecide::clauses`
(`BoundDecideClause`, `decide_tree_terms.hpp`), one record per row: the bound clauses are a list, and no expression joins them. A record
holds the row's body (a comparison or a bound `IN`), its scope (`DecideClauseScope`: the bound `when`, the `per` and
its key), where the `per` stands in the query, and which half of a `BETWEEN` the row is (`DecideBetweenHalf`). One
written clause gives several records where its body holds several rows: `BindClause` reads the body's `AND`s
(`CollectWrittenRows`, the one place an `AND` is split), parenthesized with a scope (`when c: (a AND b)`) or
without one, and a `BETWEEN`'s two comparisons, and each row takes the clause's
whole scope. An `OR` in a constraint position (`x <= cap OR x <= 1`, also under a scope) is refused: no layer builds
the indicator it needs. A conjunction inside an operand is data or refused (Data operands, below), and an `OR` in a
`when` condition, a reducer's `when` or a subquery is data. The objective is one more record
(`DecideBinder::BindObjective`), its origin marked as the objective's. A reducer's body is bound as it stands and
judged for algebra by the shape check.

### What may be a bound

When one side reduces (`SUM`, `AVG`, `MIN`, `MAX`), the side that carries no decision is the bound. The binder keeps no
list of the shapes it may take: any operand that reads no decision is data (Data operands, below), so a bound is
constants, data columns, operators and functions over data, casts, scalar subqueries, parameters, and data-only
reducers with their own `when`, `per` and `by`. A data column is a bound like any other: a clause with no `per` is
generated once per kept row, so the tightest row's value binds; under `per K:` each of its values in a class is a
variant (D70, stage 04, "Variant signatures"), so the tightest binds again. Arithmetic composes freely, `-` included: a
bound is evaluated as an expression over the row, so subtraction is no different from addition, and `-5.0::DOUBLE` is a
negative bound like any other. A data-only reducer scales a decision as any data does (`x * avg(cap) <= 8`,
`sum(x) / sum(cap) <= 2`): the binder holds no rule on it, and the product reaches the canonicalizer as data times a
decision.

### Data operands

Below a clause's top, an operand that reads no decision is data, and DuckDB binds it by
its own rules. The shape does not matter: a comparison
read as 0/1 (`x <= 4 * CAST(cap > 2 AS INT)`), a lambda and its parameters
(`sum(x * list_reduce([cap, b], (a, z) -> a + z))`), a prepared statement's `$1`. A
function, a subquery and a window function keep their DECIDE handling: a function may be a reducer (one written with a
scope or a `by`, a `DecideReducerExpression`, too), a
subquery has the checks below, and a window function is refused wherever it stands in a clause (*"a window function is
not allowed in a DECIDE clause"*, as DuckDB's `WhereBinder` refuses one in `WHERE`; in a `when`, a `by` or a frame's
order key the message names that position, §4a). A CASE that reads no decision is data, as a `COALESCE` over data is:
DuckDB binds and evaluates it per row, and a clause reads its value as a coefficient. A CASE that reads a decision
binds like any other node and is refused by the shape check (stage 04, §3.11): *"CASE over a decision is not
supported"*.

An operand that reads a decision is a number, because the model computes with numbers. `DecideBinder::BindExpression`
judges the bound node's type, so the rule holds for every shape and at every depth: a comparison, `IN`, `IS NULL`,
`NOT`, a list. `x <= (x > 1)` has a meaning in SQL (DuckDB casts the boolean to 0/1), but modelling it needs an
indicator no layer builds, so it is refused at the innermost such operand, as written: *"'x > 1' reads a decision and is
not a number"*. The same rule serves a reducer's body and the objective. Written with an explicit cast, it meets the
cast rule first. A node DuckDB folds to a constant has lost the decisions it read: a value is data (`typeof(x)`), and a
NULL is refused (§4a).

A table macro's parameter reaches a clause because `ParsedExpressionIterator` visits a
DECIDE's expressions (`ParsedDecide::EnumerateExpressions`: the declarations' keys, and each clause's scope and
body), which macro substitution walks (`ReplaceMacroParameters`).
The CTE reference count and the prepared-statement verifier walk them too.

### Subqueries

Both uncorrelated and correlated **scalar** subqueries are supported, and are
delegated to DuckDB's standard `ExpressionBinder::BindExpression`. Non-scalar
subqueries are rejected, as is any subquery referencing a decision variable
(`ExpressionContainsDecideVariable`). The DECIDE walks over a subquery's body read it as
ordinary SQL and pass `decide_clauses = false` to `ParsedExpressionIterator`: a DECIDE
nested in it keeps its clauses to itself, and its own binder checks them, so its `per ():`
is not taken for a scope written inside a subquery.

A DECIDE inside a subquery reports its own refusal. When an expression fails to bind in a
subquery, DuckDB retries it in each outer query, in case it refers to one, and reports the
retry's error. That retry binds the clause in a binder that knows no DECIDE construct: an
inner *"OR between SUCH THAT constraints is not supported"* would reach the user as the outer *"Referenced
column "y" not found"*, and a reducer written with a scope or a `by` as an internal error
(`ExpressionBinder` reads no `DecideReducerExpression`). A clause reads no outer query (below), so the retry has
nothing to find:
`DecideBinder::BindOperand` throws an operand's own error, before it.

A DECIDE cannot read a column of an outer query, in any clause or in its `WHERE`: it solves
one problem, and re-solving it per outer row is not built. The refusal is raised at the
column, where it fails to resolve in the query's own bind context: `DecideBinder` overrides
`QualifyColumnName`, and the key resolver (`ResolveKeyElement`) calls the same helper,
`ThrowIfOuterColumn`. The helper asks each active binder only to qualify the name, as
DuckDB's retry does, and binds nothing there; if one resolves it, the column is refused as
written, at the column: *"'o.cap' refers to an outer query"*. A `CorrelatedColumnInfo` carries the column's
query location (`binder.hpp`), so the fallback that reports a correlated column left after the clause is bound points at
it too. So every construct (a scope's `when` or `per`, a reducer's `when`, `per` or `by`, the objective, a
declaration's `per`) gives that one message, and a reducer over an outer column names the
column, not the reducer. A name no binder resolves keeps DuckDB's *"Referenced column ...
not found"*. The `WHERE` is bound by DuckDB's own binder, so at the end of `BindSelectNode`
a DECIDE query whose binder still holds a correlated column is refused with the same
message, naming the column. A subquery inside a clause that is correlated to the DECIDE's
own rows resolves that column in the DECIDE's binder, so it is not refused.

Correlation is observed later, in
`Binder::PlanDecide`, at the only point where it is still visible — see
[`../03_logical_plan/done.md`](../03_logical_plan/done.md).

### `<`, `>` and `<>`

The integer step of a strict or `<>` comparison is judged in stage 04, on the canonical left side
(`../04_canonicalizer/done.md` §3.11). The binder does not read it: the rule needs every operand's declared type on the
bound tree and the bound on the right, whichever way the user wrote the comparison (`5 > SUM(x)`).

### A refusal states its kind and points at its node

Every binder message states the kind of error and where it is, and stops (R12, R19). The kind follows the cause:
Binder Error for a query wrong in the language, Not implemented Error for a shape DeciDB does not handle
(`../../language/errors.md`). A throw site passes the node to the exception, as DuckDB's own binder errors do, so the
caret stands on it. A constraint that is no comparison is `'q' is not a comparison` for a bare decision or frame and
`'q' is not supported` for any other shape. Every binder message that quotes a clause takes its text from
`DecideWrittenSql`, which cuts the expression's span from `DecideSourceText` by its query location. A parsed node with
no span (a statement built without the parser's text) is printed by its own `ToString()`.

`CorrelatedColumnInfo` carries an optional query location, so the refusal of a correlated column left after binding
points at the column (a core edit, `../architecture.md` § Edits to existing DuckDB code).

A frame's `else` whose text carries its own quotes keeps the doubled quote in `else ''a'' is not a number`.

Arms kept as guards (BLOAT-26): the null check after `GetBoundAggregate` in `BindReducer`
(a nullable pointer read on the next line), and the error check after the scope lambda binds a scoped constraint's
condition a second time (`BindClause`). No query reaches them; each guards a typed read.

---

## 4a. Scopes — `when`, `per`, `by`

Every clause follows the scope rules: a clause with no scope written is `per row:`, and
a reducer with no `by` is `by ()` (../../language/guide.md §1.1).
`DecideBinder::ValidateClause` (`decide_binder.cpp`) runs on the parsed constraints
(one `DecideClause` at a time) and on the objective, before either binds:

- a scope or `by` inside an ordinary SQL subquery written in the clause, a `when`
  condition or a key: *"'per' inside a subquery is not supported"* (or `per ()`,
  `per row`, `when`, `by`, whichever was written), at the scope's keyword;
- a scope inside a call other than `SUM`/`AVG`/`MIN`/`MAX`/`COUNT`: *"when or per inside
  'q', which is not a reducer"* (D15); a `by` after anything but those five or `norm`:
  *"by (...) does not follow a reducer"* (D34, D35). After a special form (`COALESCE`, `NULLIF`, `CAST`) or a parenthesized
  expression a `by` is a syntax error, as the grammar admits it only after a function
  call;
- a decision in a `when`, a key or a `by`: *"'x' is a decision, which when, per and by
  cannot read"*; a window function there: *"a window function is not allowed in when, per, by or a frame's order
  key"*; a reducer there (`when sum(cap) > 1:`, `by (max(cap))`): *"a reducer is not allowed in when, per, by or a
  frame's order key"*. Each reads rows the scope has not chosen yet, so
  `ValidateData` refuses them with a caret, in that order, before execution sees the
  query. A `per` key cannot hold one: the grammar takes only columns and relations there;
- a reducer nests in another to any depth (D79-D81, guide §5.5), and its body is bound by the rules of §3 as any
  reducer's. `ValidateScopePlacement` refuses what a nest may not hold (D80), a norm rewritten before the value rewrite
  reads the path, so the inner reducer would lose the enclosing `when` and `by`: *"norm inside a reducer is not
  allowed"* and *"a reducer inside norm is not allowed"*, for one over decisions; one over data is a number. An ABS, a square or a product with a decision around a nested
  reducer binds: the tree keeps the inner reducer as its own G node and the enclosing function reads that value. A
  reducer over data alone added inside one over decisions binds as data, a value of its path's group that stage 05
  computes (`RewriteRhsAggregates`), under a `*` or `/` that holds a decision too (`sum(avg(cap) * x)`), a coefficient;
  outside every reducer over decisions (`x * avg(cap) <= 3`) it is a factor on the decision as any data is, and the
  binder holds no rule on it.

| Written | Bound |
|---|---|
| `when c: C` | the record of C with `scope.when` = c |
| `per K: C` | the record of C with `scope.per` set and `scope.class_key` K's entry of the key table (`INVALID_INDEX` for `per ()`, which has no entry); `per_location` is the `per`'s, where the parser kept the key as written |
| `when c per K: C` | the record of C with both |
| `per row: C`, `agg(per row: e)`, `per row: x TYPE` | nothing: the default written out (`DecidePer::ROW`); a `per row:` clause binds to its body, which keeps its own query location |
| `agg(...) by (G)` | the reducer's `by` = i, naming `BoundSelectNode::decide.keys[i]`; `by ()` leaves it `INVALID_INDEX` |
| `agg(when c: e)` | the aggregate's `filter` (§3) |
| `agg(per K': e)` | the reducer's `per`: an exact key scope (§3) |
| `MAXIMIZE when c: E` | the objective's record with `scope.when` = c |
| `outer(per k: inner(e) by (k))` | a nested reducer like any other (D81): `outer` with its `per` k, `inner` with its `by` |

- `BindClause` binds the body, the condition as data, the key through
  `BindKey` (a declaration key's resolution into the key table; a column element keeps
  its written name for messages). A `BETWEEN` binds to two comparisons, each under the whole scope;
  the second binds the condition again from its parsed text, since a bound subquery
  cannot be copied.
- The key's text is not stored: the record takes the location of the scope (its `per`, `per_location`) and a message
  cuts the key from the query there. The key table keeps the key as it was first written for a row with no location,
  one a rewrite made.
- A reducer's `by` (`BindReducer`): a relation element stands for its stored columns (a column of that
  name wins); any other element binds as data. Equal key sets share one entry of the key
  table, with every other key of those elements: equal as bound expressions, or, for a key
  holding a subquery, written alike — a bound subquery equals nothing, not even itself.
- `BindReducer` binds the inner `per`/`when` (§3); the reducer may take a `by`.
- `BindObjective`: `per ()` adds nothing; a `when` goes to the record's scope. A nested reducer
  binds as in a constraint. A decision outside the objective's
  reducers binds: a query-wide one is one column, and any other must have one instance
  over the kept rows, a run-time check. The objective's
  expressions are located like a constraint's.
- An operand over a decision that binds to a NULL constant (`x + NULL`: DuckDB
  folds it) is refused in `DecideBinder::BindExpression`, where the SQL is still at hand:
    *"'x + NULL' is NULL whatever the decisions are"*, at the expression. The decision would be gone from the bound tree.
- A `SUM`, `AVG`, `MIN`, `MAX` or `norm` with no argument is refused: *"'sum()' has 0 arguments"*, *"'norm()' has 0 arguments"*.

---

## 4b. Frame selectors

`DecideBinder::ValidateClause` reads a frame before it binds (`ValidateFrame`, `decide_binder.cpp`; D80): its
offsets, stride, order key and `within` key take data only (*"'x' is a decision, which a frame's offset, order key and within cannot read"*),
no window, no reducer and no frame; its payload and fallback hold no reducer and no other frame. Whether they square,
multiply or take an `ABS` of decisions is judged after canonicalization (stage 04, `../04_canonicalizer/done.md`
§3.11): the payload is read at another row than the anchor, so a square there would be a product across rows and an
`abs` would lower into rows that stand at the anchor. A frame over decisions that a decision multiplies, or squared,
binds: stage 05 makes it the range of its one position, a helper per position (`RewriteFrameRanges`); a frame over data
is a coefficient read at another row, as a column is one read at the row. An `else` that reads a decision beside a
payload that reads none is refused here, which no layer below would see: the marker's children are the payload's
(*"else 's' reads a decision while the payload reads none, which is not supported"*). `ValidateData` refuses a
frame in a `when`, a key or a `by` (*"a frame selector is not allowed in when, per, by, within, an
offset or an order key"*).

`DecideBinder::BindDecideFrame` binds the frame as a `BoundDecideFrameExpression`: the entry's index and the payload it
reads at the selected rows. A range's reducer (`sum`, `avg`, `min`, `max` or `count`) is bound once, into the entry's
`reduce`, over the node's children by position; a point selects one row and binds none. It
records a `DecideFrameSpec` (`logical_decide.hpp`) on the clause's frame list, with the frame as written
(its defaults left out) as a source fragment of its own: the anchors, their
offsets and the stride (`BindFrameCount`: data of a whole-numbered type, cast to INTEGER so that a position plus or
less an offset fits the 64 bits positions are counted in, D77), `all`, the fallback (a number, *"else ''a'' is not a number"*, whose doubled quote is the text's own plus the sentence's; `else NULL` written, or one
that folds to NULL, is none, D86), the order key bound as
plain SQL, `desc`, `cyclic`, and the `within` key, resolved as a `per` key is into the one key table
(`within_key`), so a row whose written `within` column is NULL is in no timeline (D5, D75). A frame over data is data
on a bound's side; alone at a clause's top it is
refused as a bare decision is. A point's marker takes the common type of payload and fallback (`else 0.5` over a
whole payload), so a frame over data reads one value of that type, a DATE or a BOOLEAN as much as a number. No other
binder sees one: the parser builds a frame only inside a DECIDE clause, and an outer column in its order key, `within` or
payload is refused as in any clause (*"'o.id' refers to an outer query"*) before an outer query could bind the clause;
`ExpressionBinder` treats a frame as an internal error.

Planning (`Binder::PlanDecide`, `plan_decide.cpp`) plans the subqueries of every frame's offsets, stride, order key and fallback
with the clause's; the canonicalizer then places every frame after canonicalizing the tree (`PlaceFrames`),
and a frame no walk placed is an internal error.

A range's `else` is one of the values its reducer reads, so payload and `else` take one type, as a point's do, and the
reducer binds over it (`BindReducerOver`): `else 0.5` over a whole payload sums decimals, and the `else` takes the type
the bound reducer reads, which its overload may widen (`sum` of a FLOAT reads a DOUBLE). Two types with no common one
are refused: *"else '0' and the payload 't.s' have no common type"*. The range's reducer name is recorded
(`DecideFrameSpec::reducer`).

## 5. Objective

`DecideBinder::BindObjective` binds a `MAXIMIZE` / `MINIMIZE` body as one operand, by the rules of every other. The sense
the user wrote goes to `BoundDecide::sense`; stage 04 writes every objective as a minimization
(`../04_canonicalizer/done.md` §3.9). A scope in front is bound as §4a describes. It performs no algebraic
rewriting: the objective's shape — its additive spine, its reducer scales, its
constant offset — is decided once by `DecideCanonicalizer::CanonicalizeObjective` on
the bound tree, alongside constraints.

The binder does not judge an objective's algebra. The operand rules hold (§4, Data operands): over a decision the body is
a number, a window function is refused (*"a window function is not allowed in a DECIDE clause"*), and a reducer is bound
by the rules of §3. Whether the body reads a decision (*"'3' reads no decision"*), in what shape, and whether a decision-free term is a
constant or a value over the kept rows are judged on the canonical objective, by stage 04 (`../04_canonicalizer/done.md`
§3.9, §3.11). A decision-free operand below the top is data (§4, Data operands).

---

## 6. Auxiliary variables

The binder creates no auxiliary variables. `norm` and `IN` bind as markers
and are lowered by the optimizer, alongside ABS, MIN/MAX, `<>` and bilinear
(stage 05). No formulation runs on the parsed tree. Stage 05 appends each auxiliary
after the declared decisions and counts it in `LogicalDecide::num_auxiliary_vars`;
the select list is bound before any exists, so an auxiliary never appears in
`SELECT *` (`../03_logical_plan/done.md` §1).

---

## 7. What this stage does not do

- Move a term across a comparison or flip a relation — stage 04.
- Judge the algebra: whether a clause reads a decision, the function and operator vocabulary over a decision, exponents,
  division by a decision, `CASE` over a decision, degree, a square or `ABS` in a frame, the integer step of `<`, `>` and
  `<>` — the shape check, stage 04 (`../04_canonicalizer/done.md` §3.11).
- Pick a linearization (ABS envelope, MIN/MAX easy vs hard, McCormick) — stage 05.
- Evaluate anything against data — stage 08.

---

## 8. Source map

| Concern | Location |
|---|---|
| Declarations, scopes, types (`BindDeclarations`), the order the tail is checked and bound in, the respelling of aliases (`RespellDecideAliases`) | `src/planner/expression_binder/decide/decide_declarations_binder.cpp` |
| The names of the `SELECT` list a clause reads (`DecideSelectNames`) | `src/planner/expression_binder/decide/decide_binder.cpp` |
| An alias's primary: the `*_ALIAS` macros fill `StaticFunctionDefinition::primary`, registration copies it to `CreateFunctionInfo::primary_name` and `FunctionEntry::primary_name` | `src/function/function_list.cpp`, `extension/core_functions/function_list.cpp`, `src/function/register_function_list.cpp` |
| The operand dispatch (`BindExpression`), reducers, frames, keys and key scopes (`BindKey`, `BindKeyScope`), where scopes may stand (`ValidateClause`) and where only data may (`ValidateData`) | `src/planner/expression_binder/decide/decide_binder.cpp` |
| Degree, and the check that refuses on it (stage 04) | `src/planner/decide/decide_product_form.cpp`, `decide_shape_check.cpp` |
| What a constraint's row is, a clause's scope, and the objective's (`BindRow`, `BindClause`, `BindObjective`) | `src/planner/expression_binder/decide/decide_clause_binder.cpp` |
| Refusing a DECIDE that reads an outer query (`ThrowIfOuterColumn`; the `WHERE` backstop in `BindSelectNode`) | `src/planner/expression_binder/decide/decide_binder.cpp`, `src/planner/binder/query_node/bind_select_node.cpp` |
| Which parts of a query a walk visits (`decide_clauses`) | `src/parser/parsed_expression_iterator.cpp` |
| Key scope struct | `src/include/duckdb/planner/operator/decide/logical_decide.hpp` |
| Scope enum and helper name prefixes | `src/include/duckdb/common/enums/decide.hpp` |
