# Stage 04 — Canonicalizer

> One planning boundary decides the structural shape of every DECIDE constraint
> **and objective**. Downstream stages consume that shape and never re-decide it.

This document is the authoritative specification for that shape.

**Key source files**

- `src/planner/decide/decide_canonicalizer.cpp`
- `src/include/duckdb/planner/decide/decide_canonicalizer.hpp`
- `src/planner/decide/decide_product_form.cpp` and its header — the one spelling of a product of decisions (§3.3b)
- `src/planner/decide/decide_shape_check.cpp` and its header — the one place the algebra is judged (§3.11)

---

## 1. Ownership

The boundary is two operations:

1. **Canonicalize** a bound tree into the structural form in §3.
2. **Validate** that the result takes a supported shape — per-row, aggregate or value
   (§3.10).

Keeping transformation and user-facing validation as separate operations is fine.
The invariant is that both happen at one boundary, before optimization, and that
no later layer partitions a comparison again.

A third operation follows at the same place: the **shape check** (§3.11) judges the algebra of every clause on the
canonical spelling, once.

Every clause and objective takes the same in-place function (`CanonicalizeClause`, `CanonicalizeObjective`):

| Entry point | Covers |
|---|---|
| `Binder::PlanDecide`, after `PlanSubqueries` | Constraints **and the objective** as written by the user |
| `LogicalDecide::AddClause`, `RewriteBodies` | Constraints `DecideOptimizer` adds or rewrites |
| `LogicalDecide::SetObjective` | Objectives rewritten by `DecideOptimizer` |
| The tree construction (`decide_tree.cpp`) | Rows a helper definition owns (an ABS envelope, an L0 link, a body definition) |

Assigning `bound.clauses` or `bound.objective` directly bypasses both
canonicalization and verification. The shape check runs only at the first entry point, on what the user wrote.

### The contract

Every rule of the pass is an identity for every input. There are five:

- additive decomposition of each side;
- moving a term across the relation by whether it references a decision;
- distributing a factor known before the query runs over an additive spine (`2 * (x - 1)` is `2 * x - 2`);
- merging like terms under such factors, over products as over atoms (`x + x` is `2 * x`, `x*x + x*x` is
  `2 * POWER(x, 2)`);
- writing each product of decisions as a coefficient on the left times powers of its decision factors (§3.3b).

The pass never multiplies out a power or a product of sums, never folds constants, and never opens `ABS`, `MIN`/`MAX`
or a subquery. It is total (it never declines an input), writes one spelling per meaning, and is a fixed point. The shape check runs right after it.

### What a rule must be

One form per meaning is the purpose of the pass, as in a compiler's canonicalization pass (LLVM's InstCombine): each
later stage matches one shape, not every spelling of it. A rewrite belongs here only when all six hold:

1. It is an identity under DuckDB's evaluation for every input: the same value, type, NULL and error. On the
   objective, the same optima, with the inverse of any change to the reported value recorded.
2. It reads only what binding knows, never a fact of the plan or the catalog.
3. It is total and a fixed point at all three entry points.
4. Anything it erases that a user or a message needs survives as provenance (a source location, a written name), and
   only rendering and result reporting read it.
5. Its form serves every consumer. A form only one back end wants belongs in that back end.
6. It removes a variant that some consumer checks.

The limits keep the pass from becoming a second optimizer: a rewrite that needs a key or a NOT NULL holds only for
some tables, and a form one back end prefers is a formulation choice.

### Why it runs after binding

A decision variable is *exactly* a `BoundColumnRefExpression` on `decide_index` —
that identity does not exist on the parsed tree. The pass also needs the flattened
form `PlanSubqueries` produces. Both facts pin it to this point.

### Why it is total

The pass **never multiplies out a term**. It decomposes each side additively
and asks one question of each resulting term — "does it reference a decision
variable?" — then moves terms across the relation. A quadratic `POWER(x-t,2)`, a
`MAX(x*v)` and a filtered `sum(when c: x)` are all just decision-bearing
terms here, indistinguishable from `x`. Two looks inside a term are identities that hold for every body, so
neither can decline: a `MIN` or `MAX` handing its constant addends to the side (§3.3), and the respelling of a
product's factors (§3.3b), which opens none of them.

That restriction is the whole design. A pass that may decline can never be the
single home for anything: every consumer downstream then has to handle both "it
ran" and "it declined", and the declined branch is where duplicate
implementations come from.

---

## 2. Place in the pipeline

```text
bind names, types, scopes, reducers and subqueries
        |
        v
PlanSubqueries and retain query-wide/correlated provenance
        |
        v
canonicalize + validate constraints AND objective   <-- single shape boundary
        |
        v
DecideShapeCheck: the algebra, judged once on the canonical spelling
        |
        v
LogicalDecide  ---> VerifyCanonical
        |
        v
optimizer rewrites; generated rows return through AddClause / SetObjective
        |
        v
VerifyCanonical at physical-plan entry
        |
        v
physical extraction and runtime RHS/group evaluation
```

| Stage | Responsibility once canonicalization owns shape |
|---|---|
| Parser | Parse with the intended association and retain NORM/IN source structure. Does not move comparison terms. Refuses syntax only. |
| Binder | Resolve names, types, scopes, reducers, subquery correlation. Determines *whether* a comparison is a DECIDE constraint; does not flip or repartition it. Refuses binding errors and what only it can see; judges no algebra. |
| Canonicalizer | Put every accepted bound comparison into §3 and reject unsupported mixtures once. |
| Shape check | Judge the algebra of the canonical spelling: the vocabulary, exponents, divisors, `CASE` and degree (§3.11). Every refusal quotes the clause as written. |
| Logical plan | Store canonical constraints. New ones enter only through `AddClause`. |
| Optimizer | Assume canonical input; lower NORM/IN and select other formulations. Generated rows return through `AddClause`. |
| Physical extraction | Read model terms from the left and the bound from the right. May assert the invariant; must not repair it. |
| Runtime evaluation | Evaluate coefficients, `when` conditions, `per` classes, `by` groups, a reducer's own key, data reducers, row-varying bounds. Value operations, not shape decisions. |
| Model builder | Accumulate coefficients and build solver-neutral rows. No SQL-expression canonicalization. |
| Diagnostics / EXPLAIN | Source provenance for user-facing text; canonical/rewritten trees for internal views. |

---

## 3. The canonical contract

### 3.1 Input

A **bound** DECIDE tree after scalar subqueries have been planned. At that point
decision variables are `BoundColumnRefExpression`s on `decide_index`, variable
scope is known, correlation was observed before flattening, and every expression
carries DuckDB types and binder-inserted casts.

The pass rewrites the clause **in place** and reads everything else from the bound record (`BoundDecide`) where it is,
so a caller hands it no list that could be missing or stale. `Binder::PlanDecide`, which shows a plan's as-written and
canonical layers side by side, takes the written one before the call: `canonical_differs` compares the two trees.

### 3.2 Tree structure

| ID | Rule |
|---|---|
| **C0** | The clauses are a list of records (`BoundDecideClause`), each canonicalized by itself: its comparison is rebuilt, and its `when` is copied unchanged but for a norm of data, which is replaced by its definition. A body that is no comparison (a bound `IN`, a `TRUE` placeholder) is copied unchanged. |
| **C1** | Each DECIDE comparison has at least one decision-bearing term on its left, or a left side of 0 where every decision of the clause stood under a `COUNT` (§3.3d). |
| **C2** | The right side contains no decision-variable reference. |
| **C3** | Every top-level decision-bearing additive term is on the left; every top-level decision-free additive term is on the right. Data inside a reducer body stays inside that reducer. |
| **C4** | Both additive spines contain only `+`, binary `-`, unary `-`, and binder-generated casts over decision algebra. Data casts are atoms. A factor known before the query runs distributes over an additive child (`2 * (min(x) - 1)` is `2 * min(x) - 2 * 1`), as a negation does; a row-varying factor or a subquery over a sum stays one atom. Like decision terms under such factors merge into one, over products as over atoms (`x + x` is `2 * x`, `2 * min(x) + min(x)` is `3 * min(x)`, `x*x + x*x` is `2 * POWER(x, 2)`); a group whose factors cancel is left as written. A `MIN` or `MAX` term hands its constant addends to the side (§3.3); otherwise the pass never opens an atom or distributes a cast. |
| **C5** | Every comparison takes one shape of §3.10: per-row (no decision reducer), aggregate (decision reducers sharing one `by` key, beside query-wide terms only) or value (any other side with a decision reducer, which the value rewrite turns per-row). A shape §3.10 refuses is rejected here. |
| **C6** | A factor attached to a decision-bearing reducer has one canonical representation, outside the reducer. In the objective it is one value for the whole query; in a constraint it may vary by row, which makes the comparison VALUE. A decision is a factor only when it is one `BOOL` in a constraint (§3.7). |
| **C7** | A node's facts and source provenance survive rebuilding. The result is a fixed point: `Canon(Canon(c)) == Canon(c)`. |
| **C8** | Every product of decisions, in every reducer body and per-row side, is written in the one spelling of §3.3b: a coefficient on the left times decision-bearing factors raised to whole powers. |

This is a **structural** canonical form, not algebraic simplification. It never multiplies out a power or a product
of sums and never folds constants. It merges like terms (§3.7) and respells products (§3.3b), both identities.

### 3.3 Additive decomposition

```text
a + b       -> (+a, +b)
a - b       -> (+a, -b)
-a          -> (-a)
binder cast over decision algebra -> descend without preserving the wrapper
anything else -> one atomic term
```

Indivisible atoms include `x`, `price * x`, `POWER(x - target, 2)`,
`SUM(price * x)`, `MAX(value * x)`, `sum(when condition: x)`.

One atom gives up part of itself. A `MIN` or `MAX` term hands each constant addend of its
body to the side, under the reducer's factor: `2 * max(x + 0.75) > 7` is `2 * max(x) + 2 *
0.75 > 7`. Adding one number to every row does not change which row is extreme, so this is
exact; a column addend (`max(x + w)`) varies by row and stays. The constant then reaches the
bound and a strict bound steps on `max(x)`, whole whenever `x` is. `SplitExtremumBody` is the
split; the shape check's whole-number test runs after it, on what stays inside. A `MIN` or `MAX` that is not a term
of the side (under a power) is not split, and the test counts its whole body.

`ReadCanonicalAtoms` reads these atoms back from a canonical side, with each sign
and any reducer factor, by the same spine walk `Decompose` uses. Readers of
canonical trees (the solver path's lowered terms, direct solve's facts) use
it instead of walking `+` and `-` themselves.

### 3.3a One spelling per meaning: `norm`

The binder binds `norm(e, p)` as a reducer with no function whose `norm` field names the order
(`BoundDecideReducerExpression::norm`), a node no row can read as a value. This stage replaces orders 1, 2 and
'inf' with their definitions: `SUM(ABS(e))`, `SUM(POWER(e, 2))` and
`MAX(ABS(e))`, keeping the reducer's own filter and every other fact (`CopyFacts`). The new
reducer keeps the order in its `norm` field, which only rendering reads, so the
canonical text and diagnostics still show `NORM(e, p)`; `RewriteNorm` clears the field
before the optimizer formulates the clause. This swaps one atom for another and
opens nothing, so the pass stays total. L0 needs indicator variables, which are
formulation, so its marker stays for `RewriteNorm`. `VerifyCanonical` (debug builds)
fails if an L1, L2 or 'inf' marker survives.

### 3.3b One spelling per meaning: products of decisions

Every product of decisions is written as a coefficient on the left (a constant, data, or a product of data factors)
times decision-bearing factors, each a linear form or an opaque term raised to a whole number:

| Written | Canonical |
|---|---|
| `2*x*x`, `x*2*x` | `2 * POWER(x, 2)` |
| `w*x*x`, `x*w*x`, `POWER(x, 2)*w` | `w * POWER(x, 2)` |
| `(x-t)*(x-t)` | `POWER(x - t, 2)` |
| `(x+y)*(y+x)` | `POWER(x + y, 2)` |
| `(b*x)*(b*x)` | `(b * b) * POWER(x, 2)`, a data coefficient |
| `x * w` | `w * x` |
| `POWER(x, 1)` | `x` |
| `POWER(x, CAST(2 AS INTEGER))` | `POWER(x, 2)` |
| `w*POWER(x, 0)` | `w + 0 * x` |

`NormalizeProducts` (`decide_product_form.cpp`) is a bottom-up rewrite rule over every decision-bearing `*` and
whole-exponent `POWER` node, as DuckDB's `ArithmeticSimplificationRule` is over constant arithmetic. It runs after
`DesugarNorms`, at the head of `CanonicalizeClause` and `CanonicalizeObjective`, so the
additive pass below reads one spelling. The rule:

- flattens `*`, the binder's casts over decisions, unary minus and `POWER(b, k)` for a whole `k`;
- merges equal decision-bearing factors into powers, comparing trees with `Expression::Equals`, which holds a reducer's facts, and
  additive forms
  as multisets of signed terms, so `(x+y)*(y+x)` is `POWER(x + y, 2)`;
- composes data factors into the coefficient with `*` and never merges or folds them, so SQL's arithmetic over the
  data is the one written, overflow included;
- never multiplies out a power or distributes over a sum, so a square is never expanded;
- keeps a `POWER` whose base has degree 1 as one linear form: `POWER(b*x, 2)` has coefficient 1 and runs on HiGHS;
- writes a whole exponent as its number, so a folded exponent (`CAST(2 AS INTEGER)`) and a written `2` are one
  spelling;
- gives a rebuilt node its own name (a decision's column name), or the replaced node's name when it has none, and
  a rebuilt call the replaced call's `definition`, so the canonical layer of `EXPLAIN` prints `x` for `POWER(x, 1)`.

Like terms merge along a clause's additive spine (§3.7). Inside one reducer body they do not: `SUM(x + x)` stays two
terms, which stage 05's term reader adds into one coefficient, so the model is the same.

`POWER(e, 0)` over a decision is 1, as in SQL. The product keeps the decisions of `e` at coefficient 0 (`w + 0 * x`),
as `0 * x` and `x - x` keep theirs, so a reducer over it stays decision-bearing and `SUM(POWER(x, 0)) <= 5` answers as
`COUNT(*) <= 5`. Data keeps its `POWER(w, 0)`, which SQL makes NULL on a NULL. A product of `BOOL` decisions (`b * b`,
`(b+d)*(d+b)`) takes the spelling like any other; stage 05 linearizes it, and `POWER(b, k)` is not rewritten to `b`
here.

Every other node is a factor that is never opened: `EXP(x)`, `POWER(x, 0.5)`, `x / y`, `CASE`, `ABS`, a reducer, a
subquery. So the rule is total, and the shape check (§3.11) is where such a factor is refused. Each rebuilt node is
cast back to the type of the node it replaces and keeps its alias and source location. The tree is rebuilt from the
factor list in first-seen order, as a left-deep chain, so a second pass changes nothing (C7). A pass that builds a
product of decisions calls `BuildDecideProduct`, which writes it in this spelling.

`MergeLikeAtoms` keys on the product form, the decision-bearing factors with their powers in any order, and sums the
constant multiples (`x*x + x*x` is `2 * POWER(x, 2)`, `2 * x + x * 3` is `5 * x`). A coefficient that is data or a
subquery is not summable, so those atoms stay apart. No list of shapes decides this: any two atoms with the same
decision-bearing factors are like terms.

**Quoting.** A respelled node is the written term in another spelling, equal to it for every input, so it takes the
query location of the node it replaces (`DecideReplaces`, the location rule of `../architecture.md` §3). A message or
a `DIAGNOSE` repair cuts the text at that location, as Clang underlines a source range and does not reprint its syntax
tree, and never searches for canonical text. The parser records a span for every expression of the tail and for the
objective (`../01_parser/done.md` §3). EXPLAIN's `≡` layer quotes the located subtrees that read no decision and
reprints the decision structure, so a clause written `x * w` prints a second line, `w * x`, while a product of data
reads as written in both. The transformer gives each parsed expression its token's location; a call it rewrites into
another expression (`IF`, `IFNULL`) keeps the call's, so a refusal over a `COALESCE` or `IFNULL` points at it too.

### 3.3c One spelling per meaning: a function's aliases

DuckDB registers one function under several names (`pow`, `power` and `^` for `**`; `abs` for `@`; `add`, `subtract` and
`multiply` for `+`, `-` and `*`; `mean` for `avg`). The binder renames every such call in a DECIDE clause to its primary
before any check reads a name (`../02_binder/done.md` § One spelling per function), so this stage and every later one
match one name per function: the primary. A call keeps the name the user wrote in a display field
(`written_name`), which only rendering reads, as a desugared norm keeps its written form (§3.3a). A node this
stage builds for the user's call passes the written name to `BindOp`: a norm's definition prints `power` and `abs`.

### 3.3d One spelling per meaning: `COUNT` over decisions

`COUNT` reads one thing of its argument, whether it is NULL, and everything the model's vocabulary builds over a
decision is NULL exactly where one of its operands is. So `DefineCounts` replaces each decision under a `COUNT`, in a
reducer's argument or a range's payload and `else`, with its presence: `1`, or for a keyed decision `1` where the
written columns of its key are not NULL and NULL where one is. What is left is a `COUNT` over data, which every later
stage reads as it reads any. `count(per K: e)` counts one member per class of `K` and instance of each decision in `e`
(D70), which data cannot tell apart, so its key takes in the keys of those decisions; beside a per-row decision every
row of a class is a member, and the `per` goes (`KeepInstances`). It runs in `Binder::PlanDecide` before the clauses are canonicalized.

A clause may hold no other decision (`count(x) <= 3`). Its canonical form is `0 <= 3 - count(x)`: all its terms are
data, on the right, and the solver judges the row. This is why the shape check asks what the clause reads before
`DefineCounts` runs (§3.11).

### 3.4 Placement

```text
references a DECIDE variable -> LEFT
otherwise                    -> RIGHT
```

Crossing the comparison negates the atom, so

```sql
demand - SUM(ship) <= cap
```

becomes structurally equivalent to

```sql
-SUM(ship) - cap <= -demand
```

There is no third placement case for a data-only reducer. It carries no decision, and
the bound side evaluates reducers, so it goes right like any other data: decisions
left, data right, with nothing left floating on both sides.

### 3.5 Relation orientation

- Left already bears a decision → keep the operator, migrate atoms by flipping
  their signs.
- Every decision is on the right → swap the complete sides and flip the operator.

So `5 >= x` canonicalizes to `x <= 5`. The contract is **semantic fidelity**, not
preservation of the operator token; user-written orientation belongs to source
provenance.

### 3.6 Casts and DOUBLE ingress

A solver model has one numeric domain, `DOUBLE`. That does **not** license erasing
SQL casts and evaluating intermediates as DOUBLE. A data cast is a value
operation: `CAST(1.6 AS INTEGER)` is 2, and replacing it with 1.6 changes a bound
or a coefficient.

Three rules:

1. **User-authored casts over decision algebra are unsupported.** Before any DECIDE
   rewrite or DuckDB binding can obscure authorship,
   `ValidateDecideNoExplicitDecisionCasts` rejects `CAST`, `TRY_CAST` and `::`
   when the cast's child subtree contains a decision reference. Target type is
   irrelevant, so `CAST(x AS DOUBLE)` is rejected too. This covers `SUCH THAT` and
   the objective, not the post-solve `SELECT` projection.
2. **Data-only casts keep normal DuckDB semantics.** They survive canonicalization,
   coefficient extraction, objective normalization, bound absorption and plan-time
   inspection intact. The complete typed expression is evaluated first; only its
   result is converted once to DOUBLE at solver ingress.
3. **Binder-generated casts over decision algebra are transparent.** Once rule 1 has
   run, a bound cast wrapping a decision-bearing subtree is DuckDB
   type-reconciliation noise. `UnwrapDecideCasts(expr, decide_index)` looks through
   it and stops at a data-only cast.

**This is an authorship boundary, and that is why it cannot be reconstructed
later.** A source cast and a binder cast are both `BoundCastExpression`. Whether a
cast is widening does not answer whether the user wrote it, so no predicate on how
a cast resolves can stand in for rule 1. `BindOp` also adds fresh
reconciliation casts while rebuilding, so decision-aware cast descent is required
for the pass to remain a fixed point at all.

`GetBareDecideColumnRef(expr, decide_index)` sits on top of rule 3: it answers
"is this whole expression one bare decision variable?" for the walkers that need a
coefficient-free term (bilinear operand detection, linear-form factor
classification, the IN marker's target). None strips casts its own way; keeping the
question here keeps rule 3 the only place cast descent is decided.

`StripCastsForIdentity` is separate and may be used only where values are never
read — resolving the binding beneath a cast, for instance. Casts in ordinary SQL,
and casts of solved decisions in the `SELECT` list, are untouched.

### 3.7 Reducer scales

A factor outside a decision-bearing reducer is part of the atom:

```sql
2 * SUM(x)      SUM(x) * 2      SUM(x) / 2
```

The canonical representation keeps the factor **outside** the reducer, and every
consumer reads one of exactly two spellings: `factor * AGG` or `AGG / factor`.

**Why outside.** `MIN`/`MAX` are order statistics, not linear functionals: they
commute with a positive factor only — `MAX(-2x)` is `-2·MIN(x)`, not `-2·MAX(x)`.
Pushing a factor in therefore requires knowing its sign, and a scalar subquery's
sign is not known until the query runs. Leaving it outside makes the sign
irrelevant to *correctness*; it only selects which linearization is cheaper, so an
unknown sign costs performance instead of failing. Folding with a MIN/MAX swap for a
negative factor is exact, but makes the sign load-bearing, with nothing to fall back
on when the sign is unknown.

What may be a factor (`PeelScale`, the single place that judges it):

- literals and foldable expressions, uncorrelated scalar subqueries, and arithmetic
  made entirely of query-wide values — anywhere;
- a row-varying column, arithmetic over one (`0 * w` varies by row as `w` does, and is NULL where `w` is, as SQL
  reads it), or a correlated subquery — in a constraint, where it is a term
  of each row's constraint: the comparison takes the VALUE shape (§3.10), whose helper
  decision the row's factor multiplies. The objective is produced once, so there it is
  refused: *"'w' varies per row, which cannot scale a reducer in the objective"*, at the factor;
- a `BOOL` decision on a bare reducer (`IsBooleanFactor`: `b`, or data times `b`, such as `2 * b`), in a constraint and
  in the objective. A minus over a factor that reads a decision is the term's sign, not part of the factor:
  `-b * SUM(x)` is the term `-(b * SUM(x))` (`PeelScale` takes the minus off, `WithoutDecisionNegation`). A minus over
  data stays in the factor, since DuckDB evaluates it and can raise where moving the sign would not. The comparison
  takes the VALUE shape; the value rewrite holds the reducer in a helper decision and the product `b * helper` is
  linearized as every Boolean product is (stage 05). The objective's record takes the VALUE shape (`shape`) when a reducer sits
  under such a factor. A `BOOL` is never negative, so it keeps the push of the term it scales (`PlanTimeSignOf` reads it
  POSITIVE through `BooleanDecisions`);
- an expression that holds a reducer (`sum(x) + 1` in `(sum(x) + 1) * max(x)`) — nowhere: `TryMatchScaledAggregate`
  declines it (`ContainsReducer`), since a scale is read once per row and a reducer is not, so the term stays whole. A
  constraint reads it through the value rewrite; the objective refuses it as a product of decisions outside a reducer
  (`../05_optimizer/done.md`, §1a);
- any other decision — nowhere: *"'s' is an INT decision, which cannot scale a reducer"* (`a REAL`; `divide` for a
  divisor; `a BOOL` on a reducer inside another expression, *"which cannot scale a reducer inside another
  expression"*; a compound factor reads *"'b - c' reads a decision, which cannot scale a reducer"*), at the factor.
  An `INT` or `REAL` decision times a reducer is not convex, and a `BOOL`
  times anything but a bare reducer (`b * (sum(x) - 1)`) is not held by a helper.

The message names the decision's type (`INT`, `REAL`, `BOOL`), whether it divides or scales, and a compound factor by
what it reads.

Which decisions are `BOOL` is read from the record (`BoundDecide::is_boolean_var`), since the factor's type is not in
the bound tree.

**Peeling runs to exhaustion.** `2 * (3 * SUM(x))` and `(SUM(x) / 2) / 3` each
yield *one* factor: multipliers compose into `M`, divisors into `D`, and the
emitted factor is `M`, `D`, or `M / D`. Partial peeling would produce a term
nothing downstream can read, since every consumer matches a single level. Each
nesting level is judged separately, so an illegal inner factor names itself —
`2 * (w * SUM(x))` in the objective reports `w`, not `2`.

The pass does not pre-evaluate a query-wide subquery; composition builds an
expression, so `(SELECT a) * ((SELECT b) * SUM(x))` emits the factor
`(SELECT a) * (SELECT b)` and the values still arrive at execution.

**A factor known before the query runs distributes over an additive spine.**
`2 * (min(x) - 1) >= -6` is emitted as `2 * min(x) >= -6 + 2 * 1` and
`(min(x) + 1) / 2 >= -0.5` as `min(x) / 2 >= -0.5 - 1 / 2` (`Decompose` carries the
factor down and `ComposeScale` folds it into each atom's own factor), exactly as a
negation already distributes. Without it the product would be one atom holding a reducer
inside an expression, the VALUE shape, and a bound written that way would never reach the
MIN/MAX rewrite or bound absorption. A factor that varies by row, or a
subquery, is not distributed: the product stays one atom and takes the VALUE shape.

**Like terms merge.** After decomposition, decision atoms that are multiples of one
term, each by a factor known before the query runs (a reducer's peeled factor, none
counting as 1; a divisor divides, since multiplying by its reciprocal rounds; for any other term
the constant factors of its product form, §3.3b), become one atom scaled by the sum of their
signed factors (`MergeLikeAtoms`): `x + x >= -4` is emitted as `2 * x >= -4`,
`x - 3 * x <= 4` as `-2 * x <= 4`, `2 * min(x) + min(x) >= -6` as `3 * min(x) >= -6`,
`x*x + x*x <= 8` as `2 * POWER(x, 2) <= 8`. The
merge runs on each written side and again on the partitioned decision side, where a term
that crossed the relation meets its twin: `3 * x >= x - 4` is `2 * x >= -4`, and the
result is a fixed point (C7). The linear form merges
like terms at extraction anyway, so merging here changes no model row; what it buys is
that a bound written as a repeated term reaches the MIN/MAX rewrite and bound absorption
as the scaled single term it is. A group whose factors cancel (`x - x`) is
left as written rather than dropped, which could empty the side. A row-varying factor
or a subquery is not summable and its atom is not merged.

**Negation is a term's sign.** `-max(e) <= -cap` is emitted as written, a term of sign
`-`; `-(2 * max(e))` is the term `max(e)` with sign `-` and factor `2`; and a term written
with signs around it, `-(-max(e))`, is the bare term (`IsSignedSpine`). The MIN/MAX rewrite and the value rewrite read
a term's direction as the comparison's times the term's sign times its factor's sign (`MatchLoneSignedExtremum`,
`CollectReducerSites`, a visitor over `WalkPolarity`), so `-max(e)` and `-1 * max(e)` build one model. Whether a
factor's sign is known before the query runs is `ScaleSignAtPlanTime` (`decide_cast_policy`), which this stage and the
MIN/MAX rewrite share.

**Composition reassociates, and that is accepted.** `(SUM(x) / 2) / 3` emits
`SUM(x) / (2 * 3)`, which in double arithmetic is not bit-identical to dividing
twice. The model carries one numeric domain end to end (§3.6),
the discrepancy is last-ULP (~1e-16 relative, ~35% of random triples), and solver
tolerances are 1e-6 to 1e-9 — ten orders of magnitude coarser. The golden dump
formats with `%.10g`, so a composed scale is not even observable there. The
alternative, a per-factor "is folding safe here?" predicate, is exactly the
per-site pattern §3.6 exists to remove. The known limit is magnitude: composing
factors near the double range can overflow to `inf` or underflow to `0` where
sequential application would not. DeciDB does not special-case this.

### 3.8 Source provenance

Canonical and source form are different concerns. The canonical tree serves
execution; diagnostics must still know what the user wrote. Preserved:

- the original clause identity and spelling;
- whether a value came from an uncorrelated or correlated scalar subquery;
- whether a rebuilt RHS is wholly query-wide or contains row-varying data;
- a frame's index (`frame`) and the helper definition a kept call names (`definition`);
- `when`, `per` and `by` ownership, and a reducer's own key.

Provenance is **side-agnostic**: `x <= (SELECT 5)` and `(SELECT 5) >= x` are the
same shared cap after canonicalization and must produce the same actionable
diagnosis. Internal names such as `SUBQUERY` never appear in suggested SQL.

A reducer's facts are fields of its node and a clause's are fields of its record, so a rebuild copies them with the
node (`CopyFacts`) or the record; a frame's index and a call's definition are fields copied with their node. The
`alias` holds only a name. `GetName()` is DuckDB's (the alias, else `ToString()`), and a call's or a
reducer's `ToString()` prints the name it was written under (`written_name`, §3.3c). `UserFacingName` (this file)
names an expression the way the user wrote it for an error message when no source
text is at hand: it falls back to `GetName()`, and prints a norm's definition as
`NORM(e, p)`. This matters on a re-entry path: a constraint the optimizer rewrote returns through `AddClause` and is
re-canonicalized, so a shape-violation error raised on that second pass quotes what the user typed.

`BoundIsQueryWide` inspects the complete rebuilt bound each time a clause is canonicalized, and the clause's
`query_wide_bound` field is set only when every component is query-wide (`IsQueryWideConstant`): a foldable
expression, an entry of `BoundDecide::computed_values` marked `query_wide` or a recorded reducer with the whole-query
key (`IsDecideQueryWideValue`), or a function over those. A bound that reads a recorded reducer is never query-wide:
it is one value where its key is the whole query, so it may scale a reducer, and it is still data, which a repair
edits as data. The test is fail-safe: anything not listed is read as row-varying, so a
correlated subquery, which flattens onto a fresh table index while being per-row by construction, is never admitted.

### 3.9 The objective

An objective is structurally **one side** of a comparison. It has no relation to
orient and no bound to separate, so C2 and C3 have no analogue.
`CanonicalizeObjective` reuses the same `Decompose` / `PeelScale` /
`BuildAdditive` machinery rather than restating it — that sharing is the whole
reason objectives get a boundary instead of their own normalizer.

| ID | Rule | Shared with |
|---|---|---|
| **O0** | The objective's `when` is its record's `scope.when`, copied as a clause's is. | C0 |
| **O1** | The body reads a decision as a whole (the shape check refuses one that reads none, §3.11); a term of the spine may read none. | — |
| **O2** | A decision-free additive term whose value is known before the query runs is folded into `objective_constant_offset`. It shifts the objective without moving `argmax`/`argmin`. Any other (a column, a data reducer, a subquery) stays a term: it is one value over the kept rows, which the model adds once, and one that differs between kept rows is a second objective (D72), which execution refuses. | — |
| **O3** | The spine contains only `+`, binary `-`, unary `-`, and binder casts over decision algebra. Data casts are atoms. | C4, verbatim |
| **O4** | A factor on a decision-bearing reducer is one query-wide value, sits outside the reducer, and has one spelling (in a constraint it may vary by row, which makes the comparison VALUE, §3.10). | C6, same `PeelScale` |
| **O5** | A node's facts survive rebuilding. The result is a fixed point. | C7 |
| **O6** | The result is a minimization. A `MAXIMIZE` objective is canonicalized as written, then, as the last step, every term's sign and the constant offset are negated (CVXPY's `FlipObjective`): `MAXIMIZE f` is `MINIMIZE -f`, the sign carried by each term, never by a factor. | — |

**One sense.** Every stage after this one reads a minimization and the terms' signs.
`BoundDecide::sense` keeps the direction the user wrote, and only messages,
`EXPLAIN`, the solver gate's message and two shown values read it: the timeout's best
objective so far and DIAGNOSE's achievable objective, each the model value negated
(`0.0 - v`) for a `MAXIMIZE` query. `SetObjective` takes a minimization, so an objective an
optimizer rewrite hands back needs no flip and the pass stays a fixed point. FEASIBILITY
has no objective.

The flip is the last step so that like terms merge and a factor distributes in the written
direction. `EXPLAIN` renders the canonical layer in the written sense (`RenderWrittenSense`
reverses each term's sign and keeps its factor), so the flip alone adds no `≡` line, and
`MAXIMIZE SUM(x) + SUM(x)` shows `≡ 2 * sum(x)`. Merged after the flip, the same objective
would render as `-(-2 * sum(x))`.

Two consequences:

- **`objective_constant_offset` accumulates.** `SetObjective` adds rather than
  assigns, so the constant peeled from what the user wrote survives every later
  rewrite. `VerifyCanonicalObjective` asserts that re-canonicalizing a canonical
  objective peels *nothing*, which is what makes double-counting detectable.
- **A decision-free objective is left unchanged.** The shape check refuses it right after.

Because objectives are canonicalized, `TryMatchScaledAggregate` needs no
escape for `AGG * factor`: every consumer sees `factor * AGG` or `AGG / factor`.

### 3.10 How a comparison becomes model rows

`ClassifyClause` reads every canonical comparison's decision side and names its shape
(`CanonicalConstraintClass`: `PER_ROW`, `AGGREGATE`, `VALUE`), the rule of
../../language/guide.md §6.4:

| Decision side holds | Shape | Model rows |
|---|---|---|
| no reducer (a data-only reducer may sit on the bound side) | `PER_ROW` | one per kept row, or per class of an enclosing `per K:` |
| decision reducers sharing one `by` key, under whole-query factors, beside terms that are one value per group | `AGGREGATE` | one per `by` group of the kept rows |
| anything else: a term beside a reducer finer than the `by` key, a factor that varies by row or is a `BOOL` decision, a second `by` key, a reducer inside another expression, a reducer holding a reducer (guide §5.5), a product of decisions beside a reducer with a query-wide decision in the clause (`sum(x) + b * s`) | `VALUE` | the value rewrite (stage 05): each decision reducer becomes a helper decision per `by` group (a nested one per group of its path key), then one row per class |
| `AVG` under `<>` unless every term is a plain `AVG` | refused | *"AVG in a <> constraint beside another term, or with its own when or per, is not supported"* |

In the objective, `CanonicalizeObjective` sets `holds_reducer` on the outermost reducer
of each nest (`MarkNestedObjectiveReducers`, D81): the shape of a nest
is decided here, once, and the value rewrite reads the field. A nest is a reducer over decisions holding another reducer
over decisions (`ContainsDecisionReducer`). A reducer over data alone is one value per row, as in a constraint, so
`MINIMIZE SUM(POWER(x - avg(score) by (g), 2))` is the objective's own quadratic, which HiGHS solves too.

The refusal: an `AVG`'s exclusion under `<>` scales the bound by the group's row count,
exact only when every term is a plain `AVG` over all of them. Neither way around it pays
for itself: a helper per `AVG` is fractional, and `<>` over a fractional helper is
refused (`DecideValueIsWholeNumbered`); scaling each term by its own row count needs a
common multiple of the counts, which is data, and widens the Big-M of the `<>`
disjunction. A query-wide decision
beside a reducer whose body multiplies decisions (`s + sum(b * x)`, `sum(power(x, 2)) +
s`) stays AGGREGATE: the quadratic builder counts it once per grouped row, as the linear
one does (stage 06). A MIN or MAX beside another term, or under a factor whose sign is not known before the query
runs, does not change the shape: the clause is AGGREGATE or VALUE by the rows above, and the extremum becomes a helper
decision in either (stage 05). `PeelScale` lets a row-varying factor, or a `BOOL` decision, stay on a reducer as its
scale (the comparison is then VALUE); any other decision is refused (§3.7). Refusals quote the query's text
(`Quote`): every column as written, a reducer with its
scopes and `by`. `ClassifyClause` writes the shape on the clause (a body that is no comparison keeps
`INVALID`, no shape), so the linear form, direct solve and the bound-side rewrite all read one
classification; a VALUE comparison reaching the linear form
is an internal error (the rewrite did not run).

A term beside the reducers is one value per group when its scope, the join of its
factors' scopes on the key lattice (`JoinDecideKeys`: query-wide < a key < per row), is the
`by` key or query-wide. A decision brings its own key; data brings the enclosing `per`
key where that key holds it by construction (`KeyHolds`: one of its elements, or a
deterministic function of them), and per row otherwise, since a value the key does not
hold may take several values in a class, each a variant (D70). So `per D: sum(ship) by
(D) <= D.cap * open`, with `open` declared `per D:`, is AGGREGATE: one row per depot with
that depot's `open` column. Under `per D.depotID`, `D.cap` is not one of the key's
elements, so the same link takes a helper per group and one row per variant. Execution counts the term once in each group's row (`CountOnce`, stage
08). The shape is a function of the canonical body and the scope, and it has one writer (R29): `ClassifyClause`, which the
boundary calls each time it canonicalizes a clause, a function-owned row or the objective, and which stores the result
(`BoundDecideClause::shape`). A pass that replaces a clause's reducers by helpers (`RewriteScopedReducers`, stage 05)
sends the clause back through the boundary, which gives it the shape of what is left. No reader recomputes it: every
reader reads the field. The objective takes the VALUE shape (a reducer under a Boolean decision) or none.

An aggregate-shape clause stores the `by` key its decision reducers share (`BoundDecideClause::group_key`), the
one grouping carrier after this stage, since later rewrites rebuild the reducers. Its `per K:` stays, as on
every shape: one row per `by` group already stands
for every class and variant, whose constraints differ only in their bound, which the
group's tightest bound covers (`=` refuses two), so the `per` adds no row; it names the classes each group's row stands for, which the linear
form reads as the clause's class key and a diagnosis reports one by one (D28).

A row a function owns (an ABS envelope, an L0 link, a body definition) is canonicalized when the tree reads it
(`CanonicalizeClause`): no scope decides its shape and no value rewrite follows, so its shape is read off the
row, aggregate where a decision reducer stands on its decision side.

### 3.11 The shape check

`DecideShapeCheck` (`decide_shape_check.cpp`) is the one place the algebra of a clause is judged. It is the
semantic-analysis pass of a compiler front end: the parser has refused syntax and the binder has refused what only it
sees (`../02_binder/done.md` §2), and what remains is whether the model has a reading for each term. It runs in
`Binder::PlanDecide` right after canonicalization, once for the clauses and the objective, and before frame placement, the signatures and `VerifyCanonical`. It reads the one spelling of
§3.3b, so a shape has one reading whichever way the user wrote it, and it runs only on what the user wrote. A
comparison the canonicalizer rebuilds (a side swap, a moved term) keeps the location of the one it replaces, so a
refusal keeps its caret.

What canonicalization leaves no trace of is judged just before it (`CheckWritten`): refusal 1, and the vocabulary and
frames of a `COUNT`'s argument, of which only the NULLs are kept (§3.3d).

For each comparison, and for the objective's body under its `when`, it refuses:

1. A clause that reads no decision, as a whole: `'v <= 5' reads no decision`, `'sum(v) + 1 <= 500' reads no decision`,
   `'abs(v) <= 5' reads no decision`, and for the objective `'1 + 2' reads no decision`, `'sum(v) + 1' reads no
   decision` (a Binder Error quoting the comparison or the objective body).
2. Per side, a shape the model has no reading for:

| Refused | Message |
|---|---|
| A function over a decision outside the vocabulary (`+`, `-`, `*`, a division by data, a whole-exponent `POWER`, `ABS`, the reducers and DeciDB's markers, each under any name DuckDB registers for it, §3.3c) | `function 'sqrt' over a decision is not supported` |
| An operator over a decision outside it (`%`, `COALESCE`, `IS NULL`) | `operator '%' over a decision is not supported` |
| A `POWER` over a decision whose exponent is not a whole number known before the query runs | `the exponent '0.5' of POWER over a decision is not a constant whole number` |
| A division by a decision | `division by a decision is not supported` |
| A `CASE` over a decision (a `CASE` over data is a per-row coefficient, as `COALESCE` over data is) | `CASE over a decision is not supported`. The first word is the user's: `if(c, a, b)` binds as a CASE and is refused as `IF over a decision ...` (`WrittenConditional` reads it off the node's span) |
| A term of degree above 2 | `a term of degree 3 is not supported` |
| A square or product of decisions in a frame's payload or `else` (`x * x`, `power(x, 2)`, `x ** 2`): a Binder Error, D80 | `'x * x' squares or multiplies decisions inside a frame, which is not allowed` |
| An `ABS` over a decision in a frame's payload or `else`, which would lower into rows that stand at the anchor while the frame reads another row | `'abs(x - 3)' inside a frame is not linear in the decisions, which is not supported` |

3. The integer step of `<`, `>` and `<>` (below).

A refusal states what is unsupported and carries the source location of the node, so the caret underlines it. Each is
a Not implemented Error except the two Binder Errors named. The degree refusal underlines the smallest product of the
highest degree. A comparison is judged whole before the next, the vocabulary before the degree, the constraints before
the objective, and a binder refusal comes before all of them: when a query has two refusals, the one the pipeline
reaches first is reported.

Degree is read by `DecideDegreeOf` (`decide_product_form.cpp`), the one definition: a decision is 1, data is 0, a
reducer has the degree of what it reduces, `+`, `-` and `ABS` take the largest child, `*` the sum, a whole-exponent
`POWER` its base times the exponent, and a division by data its numerator. A node outside the vocabulary makes the
term not a polynomial. Degree is not an occurrence count: `(x + y) * z` has three occurrences and degree 2.

The check reads and never rewrites. Nothing downstream repeats it: the clauses an optimizer rewrite emits are not
checked, and term extraction (stage 05) raises an internal error for a decision-bearing term it cannot read.

**The integer step** (`CheckIntegerStep`). `<`, `>` and `<>` are encoded by stepping the bound one integer unit: `< K`
becomes `<= K-1`, and `<> K` becomes `<= K-1 OR >= K+1`. Both are exact only when the compared side lands on integers.
For `<` the step cuts feasible points (`SUM(x) = 4.7` satisfies `< 5` but not `<= 4`). For `<>` there is no encoding at
all: `{v : v != K}` over the reals is an open set, and every MILP feasible region is a finite union of closed
polyhedra. The canonical form puts the bound on the right (§3.5), so the compared side is the left one and the check
reads only it; the binder, which sees `5 > SUM(x)` as written, could not. The rule is stated on declared types, not on
values:

- every decision is `INT` or `BOOL`, and every column, literal and reducer has an integer type or `DECIMAL(p, 0)`.
  `DOUBLE` and `DECIMAL(p, s>0)` fail whatever the rows hold, because a rule that read values would make a query's
  validity change when someone inserts a fractional row. A `REAL` decision fails by its declaration.
- `norm(e, 0, M)` counts nonzeros and is whole whatever `e` is. Only order 0 qualifies: `norm(e, 1)`, `norm(e, 2)` and
  `norm(e, 'inf')` are as continuous as `e`.
- `AVG(e) <> K` is whole, since the denominator is hoisted to the right (`SUM(e) <> K*n`). The hoist is specific to
  `<>`: `AVG(e) < K` keeps its fractional `1/n` coefficients and is refused.

Three things are not refused. The bound `K` is the other side: a fractional `K` is no error, since `<` rounds it and
`<>` over it is a tautology (no whole number equals 2.5), so the clause is dropped. A decision-free addend moves the
bound and not the lattice (`x + 1000003.50 < K`), except where the side is not linear in it (under a power, in a product
of decisions, in a norm of order 1, 2 or `'inf'`, inside a `MIN` or `MAX`), where it counts toward the value (`POWER(x +
0.25, 2) < 11` is refused). A multiplier is never an addend, so every factor of a product is checked, and so is a
constant inside a data factor (`0.5 * x`, `x * (w + 0.5)`). `POWER(e, n)` with a whole `n` stays on the lattice when `e`
does. A frame is a value of its row: whole when the type its payload and `else` share is, and an `AVG` range never.

The message names the first fractional leaf in the order the side reads (`'<' compares 'v', which can take fractional
values`), a norm as written, and points at the comparison. The same test, with every addend counted, decides whether a
helper decision standing for a reducer is `INTEGER` (`DecideValueIsWholeNumbered`, stage 05), and stage 05 raises this
message for a helper that can be fractional (`RefuseFractionalStep`), since a data addend that stage 04 moved to the
bound lies inside the helper's value: `sum(x + 0.5) > 4` solves and `sum(x + 0.5) + x > 4` is refused.

**The data addend stays in the reducer's body.** Splitting `sum(e)` into `sum(e - e0) + sum(e0)`, where `e0` is the
body's data part, before the two routes divide would let the helper step too, but the split is not total. A body that
reads a frame skips the rows where its frame has no row, which `sum(e0)` would count, and a frame stands in one place
of a clause only; an L0 norm counts its body's nonzeros rather than summing it. Each needs an exception or new frame
machinery, and a body the split leaves whole answers wrongly once the helper's refusal is gone. The shape it would admit
(a strict bound on a reducer with a data addend, beside another term) is rare and refused with a clear message.

The split is not made: the value route refuses the shape (`RefuseFractionalStep`).

---

## 4. Classification and verification

A clause's `shape` is `PER_ROW`, `AGGREGATE` or `VALUE` (a comparison
the value rewrite turns into `PER_ROW`, §3.10), from `ClassifyClause`; `INVALID` is a body with no shape.
Aggregate rows admit only reducer-rooted decision terms and query-wide top-level terms:
a term one value per group may sit beside the reducers (§3.10), while one finer than the
`by` key makes the comparison VALUE. Physical extraction consumes this
classifier rather than re-deciding from the mere presence of an aggregate.
The tree construction throws an `InternalException` for a comparison that reaches it with no shape, which no
user query can cause.

A foldable bound that evaluates to NULL is refused here (`RefuseNullBound`: *"the bound 'NULL' is NULL"*), rebuilt and
reversed forms included.

`VerifyCanonical` / `VerifyCanonicalObjective` check the observable invariant
without mutating the clause. They perform explicit decision-side and
additive-placement checks, then canonicalize a copy and compare
with `Expression::Equals`, which holds a reducer's facts and the definition a kept call names. A clause that classifies as VALUE and
is not recorded in that shape fails too.

They throw `InternalException`: past this boundary a non-canonical clause is an
engine bug, not user input. Unsupported user syntax has already failed earlier,
through binder/planning validation, or fails in the shape check (§3.11), which runs before verification.
Non-comparison leaves stay legal so the optimizer's `TRUE` placeholders for the clauses it lifts out (an `IN`
clause) and for a helper's definition row satisfy C0.

Verification runs at three points: immediately after user canonicalization, on
each freshly canonicalized record entering `AddClause`, `CanonicalizeClause` or `SetObjective`, and
on every clause at `PhysicalPlanGenerator::CreatePlan(LogicalDecide &)` after
all optimizer rewriting.

`VerifyCanonical` / `VerifyCanonicalObjective` are **debug-only**, the same idiom
as `LogicalOperator::Verify`: the body — including the re-canonicalize-and-compare
fixed-point check — is wrapped in `#ifdef DEBUG`, so in release it does nothing. Call sites at all three points above call it unconditionally
regardless of build type. This exists because the check re-canonicalizes the
clause a second time purely to assert idempotency, which is too expensive to
pay on every DECIDE query once release is the target; `ValidateCanonicalComparison`'s
user-facing `BinderException`s (the shape refusal, a NULL bound) are a separate
function and are **not** gated — those stay in release. Build `debug` or
`relassert` to exercise the invariant check; `test/common/test_decidb_canonical_verifier.cpp`
pins both the debug-mode throwing behavior and the release-mode no-op via a
`REQUIRE_VERIFY_THROWS` macro that switches on `DEBUG`.

### Variant signatures

`BuildSignatures` reads the canonical clauses and objective, called once by `Binder::PlanDecide` (a
rewrite's clause entering through `AddClause` builds none). It records what each
scoped expression reads once per class (D70, [`../../language/guide.md`](../../language/guide.md)
§7.1): a `per K:` clause (its `scope.signature`), a relation-qualified
reducer over decisions (given a keyed scope of its own on the same key, its `per` retargeted
to it, `KeyedScopeInfo::signature`), and the objective. `CollectSignatureFields` walks the
expression: a reducer is its `by` key (`BY_KEY`) and its body a scoped expression of its
own; a decision is a field by instance (`DECISION`); data is a field per column it reads, by
value (`VALUE`, D83), and data that reads no column a field whole, so written associativity
never changes the count. Literals and query-wide values are no field. Neither is anything the key holds by construction
(`KeyHoldsField`): one of its elements as rows group on it (`DecideKeyElement::Grouping()`,
collation included, D69), a deterministic function of them and of constants
(`CAST(cap AS DOUBLE)`), a decision whose own key's elements it all holds, a query-wide
decision, a `by` key all of whose elements it holds. An expression with no field has no
signature: one instance per class, as the key alone gives. A data-only qualified reducer
needs no scope of its own: its side table groups on the body's signature fields too, a
nested reducer by its key and data by each column it reads (stage 05). A
qualified reducer nested in another is counted over the rows its path keeps
(`DecideReducerPath`, `decide_reducer_path.hpp`: the clause's `when` and every enclosing
reducer's own -- not the NULL tests `SkipNullData` adds to an enclosing reducer's filter,
which drop that reducer's own members only; `SignQualifiedReducers` signs the inner
reducers first, along the path).
A frame selector is a field by its keys (`FRAME`, D82, deck p. 99), which stage 08 reads
off its map; a `first` or `last` frame whose `within` the key holds reads one value per class
and is no field.

### Frame selectors

A frame's marker -- a `BoundDecideFrameExpression`, whose `frame` field names its entry of `frames` -- is a
tuple term read at another row, never a reducer (`ContainsReducer`,
`TryMatchScaledAggregate`): a frame over decisions sits left as any
decision term does, one over data right, and it decides no shape. `PlaceFrames`,
run right after the shape check, places each frame on the
`DecideFrameSpec` the binder recorded: its timelines read the rows its path keeps (`rows`,
the path rule, `../../language/guide.md` §5.5), split by its path's `by` keys and its
`within` (`timeline_key`, a key-table entry made when new). Under a `per K` -- the
objective's root is `per ()` (deck p. 62) -- whose key, with the path's, does not hold the
frame's `within`, the frame records the D75 check execution runs (`partition_key`,
`partition_subject`). Its message spells each key column one way, in the subject and the span
alike: the binder names a key column by the text the query wrote for it (`DecideWrittenSql` in
`AddKeyColumn`), so `t.cost` never prints as `t."cost"`. Whether a frame has a value at an
anchor is the data's to say: stage 08 reads it per instance (D84, D88). `SkipNullData`
tests a frame inside a reducer over decisions whole (`marker IS NOT NULL`), as it tests a
column: the frame reads another row, or nothing, so no column of the row itself says whether
it has a value (D84), and the member goes where it reads nothing (D87); stage 05 makes the
test a column. A marker names its frame by its `frame` field, which
`BoundDecideFrameExpression::Equals` compares, so `Expression::Equals` holds two markers the same only
when they name one frame: `at(previous: x)` and `at(next: x)` are two values. `SkipNullData` tests a
reducer over data alone inside one over decisions whole as well (`avg(t.v) by (t.h) IS NOT
NULL`): it has no value where its path group has none, and the member goes; stage 05 makes it,
and the test, a column (`RewriteRhsAggregates`). A nested reducer over decisions is not
looked into: its absence is its helper's.

---

---

## 5. What this stage does not do

- multiply out a power or a product of sums;
- fold constants;
- rewrite AVG, ABS, MIN/MAX, `<>`, bilinear products, L0 `norm()` or `IN`;
- open `ABS`, `MIN`/`MAX` or a subquery, or look inside reducer bodies beyond respelling their products (§3.3b)
  and reading them, otherwise unchanged, for the signatures. Splitting a body into `coefficient * variable`
  terms lives beside this stage in `DecideTermSplitter` (`decide_term_split.cpp`), which reads the one spelling and
  never refuses;
- refuse a term for its algebra: that is the shape check (§3.11);
- evaluate data, reducers, `when` conditions, `per` classes or `by` groups;
- use a fact of the plan or the catalog (a key, a NOT NULL, a statistic): direct solve reads those from the scans of
  the optimized plan (`DirectSourceFacts`);
- choose a solver formulation.

Expression association is fixed by the stage-01 grammar; this stage never
reinterprets a parsed expression tree.

---

## 6. Constraints on future change

- The objective is one side of a comparison, not a second contract. If it seems to
  need a new rule, check first whether the constraint side already has it —
  O0/O3/O4/O5 are the same code as C0/C4/C6/C7, and keeping them shared is the
  point.
- Do not infer cast authorship from a bound cast, and do not add target-type
  exceptions. §3.6 is the settled contract.
- Keep transformation and validation at this boundary. Do not restore a binder,
  optimizer or physical fallback. A new refusal of the algebra belongs in `DecideShapeCheck`, not in the binder,
  the term splitter or the solver gate.
- A pass that builds a product of decisions uses `BuildDecideProduct`, so what it builds is already in the
  one spelling.
- Any new optimizer pass that mutates a constraint in place must go through
  `AddClause` rather than editing the tree. C2 is enforced by a throwing check
  at physical extraction, so a rewrite that breaks it fails loudly — but it does
  fail.

---

## 7. Verification

The focused files below, then `./test/decide/golden/check.sh` (diffs `baseline.gurobi.dump` and
`baseline.highs.dump`); the commands to run them are in `.claude/CLAUDE.md`. What each file pins:

| File | Contract |
|---|---|
| `suites/pipeline/s04_canonicalizer/test_cast_policy.py` | Mixed BIGINT/DECIMAL against direct DuckDB evaluation around `2^53`; every explicit decision-cast spelling rejected; data casts remain part of bounds and coefficients |
| `suites/pipeline/s04_canonicalizer/test_reducer_scales.py` | Composed query-wide multiplication and division around reducers are supported; a row-varying or correlated factor on a constraint's reducer is read per row; an `INT` decision factor is refused and a `BOOL` one answers |
| `suites/pipeline/s04_canonicalizer/test_term_sign.py` | A term that crosses the relation is classified by its sign: a negated ABS needs Big-M; a negated MIN/MAX reducer, a leading negative one and a subtracted objective reducer answer as the oracle's model |
| `suites/pipeline/s04_canonicalizer/test_placement.py` | Correlated bounds on both sides |
| `suites/language/scopes/test_decision_beside_reducer.py` | A query-wide decision beside a reducer (aggregate shape, under `per` too); a per-row or keyed decision, or a row-varying coefficient on a query-wide one, beside a reducer answered per row |
| `suites/pipeline/s04_canonicalizer/test_fixed_point.py` | Byte-identical emitted models for non-canonical and fixed-point spellings — side swaps, exact casts, scales, `when` and `per` scopes |
| `suites/diagnose/test_infeasible_findings.py` | Forward and reversed uncorrelated subquery bounds emit the same editable SQL suggestion |
| `suites/pipeline/s04_canonicalizer/test_product_normal_form.py` | Each spelling of a square answers as the oracle's model of the polynomial it denotes, on Gurobi and (for a constant coefficient) HiGHS; `POWER(x, 0)` and `POWER(x, 1)`; a product of `BOOL` decisions; each shape-check refusal quotes the clause and points at the term; a data weight on a square is refused on HiGHS by the gate |
| `suites/language/functions/test_bilinear.py` (`TestFactoredProductDegree`) | `SUM((x + y) * z)` is accepted in both clauses |

To see a diagnosis, prefix the query with `DIAGNOSE` — it returns findings instead of
raising, so a single statement is enough and nothing has to survive an error.

---

## 7a. Arms no test reaches, kept (BLOAT-27)

Each is a precondition on an earlier stage's promise ([`../architecture.md`](../architecture.md) § 3), a typed read,
or debug-only:

- **The verifier.** `VerifyCanonical`, `VerifyCanonicalComparison` and `VerifyCanonicalObjective` check only in
  a debug build (`test_decidb_canonical_verifier.cpp` drives them there).
- **The binder.** The shape check admits only functions
  whose NULL handling is the default, so the special-NULL guard is a precondition.
- **Typed reads.** `ReadProduct`'s coefficient of a one-factor product and `SourceClauseOf` throw an
  `InternalException` naming the stage that broke its promise.
- **Source text.** A `BETWEEN` whose location a macro expansion replaced has no span, so `LinkBetweenHalves` reads its
  sides off its two halves (the macro `BETWEEN` test reaches it).
- **Provenance tripwires.** A row no clause claims, a clause no row mentions, and the upper half of a `BETWEEN` met
  before its lower are formulation failures: every rewrite stamps its rows (`decide_optimizer.cpp`), and EXPLAIN
  marks such a row "added by formulation" ([`../../language/explain.md`](../../language/explain.md)). A C++ test
  reaches each.

## 8. Source map

| Concern | Location |
|---|---|
| Canonical transformation (constraints and objective) | `src/planner/decide/decide_canonicalizer.cpp` |
| Product spelling, degree, `NormalizeProducts` | `src/planner/decide/decide_product_form.cpp` |
| The shape check | `src/planner/decide/decide_shape_check.cpp` |
| Term splitting of canonical atoms | `src/planner/decide/decide_term_split.cpp` |
| Contract, in code | `src/include/duckdb/planner/decide/decide_canonicalizer.hpp` |
| Cast policy and unwrapping | `src/planner/decide/decide_cast_policy.cpp` |
| Cast-policy interface | `src/include/duckdb/planner/decide/decide_cast_policy.hpp` |
| Parsed cast-authorship validator | `src/planner/expression_binder/decide/decide_binder.cpp` |
| User call site and subquery provenance | `src/planner/binder/query_node/plan_decide.cpp` |
| Source display capture and rendering | `src/planner/decide/decide_source_provenance.cpp` |
| Generated-constraint / rewritten-objective entry points | `src/planner/operator/decide/logical_decide.cpp` |
| Verification at physical-plan entry | `src/execution/physical_plan/plan_decide.cpp` |
| Canonical model corpus | `test/decide/golden/` |
| Behavior tests | `test/decide/suites/pipeline/s04_canonicalizer/` and `test/decide/suites/language/scopes/test_decision_beside_reducer.py` |
