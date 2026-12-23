# Test coverage by feature

Why each feature area is tested as it is: the shape a case needs so that a wrong formulation gives a wrong answer, and
whether its tests check optimality (oracle) or only feasibility. The tests of each area are in
the folders of `test/decide/suites/` (design.md § Where a test goes), and `test/decide/tools/citations.py` prints the
guide sections, decisions and stages they pin.
The quality levels and the rules for new tests are in [README.md](README.md); the scoping language's suite is in
[scope_suite.md](scope_suite.md); open gaps are in [todo.md](todo.md).

## Clause order

The `DECIDE` declaration has two accepted positions: the paper's split order (declaration between `SELECT` and `FROM`,
constraints and objective after the joins) and the single-block order (whole clause after `WHERE`). The feature itself
is described in `../language/functions.md` → "Two clause orders" and `../language/guide.md` §1.

- **The split order is judged by an oracle, not only parsed.** An oracle rules out the declaration reaching the binder
  detached from its constraints, a shape that still parses.
- **The two orders are compared on a problem with a unique optimum**, row for row, so a divergence shows as a different
  selection rather than an alternate optimum. Their normalized `EXPLAIN` output is compared too: the direct statement
  of "nothing downstream of the parser distinguishes them".
- **Every declaration scope stands in the split slot**: one decision per row, one query-wide decision shared across
  rows, and one decision per nation across the join's repeated rows, read by a relation-keyed reducer.
- **The `in_decide_clause` lexer flag is cleared between the slots.** This is the split order's hazard: the
  declaration arms the DECIDE lexer context, and the SQL between it and `SUCH THAT` must not see it, or `CASE WHEN` in
  an intervening `JOIN ... ON` or `WHERE` would lex as the clause's `when`.
- **Malformed splits are parser errors**: a declaration in both slots, a declaration with no `SUCH THAT`, a `SUCH THAT`
  with no declaration. `FROM ... DECIDE ... WHERE ...` is refused as well, because it is a plausible guess at a third
  slot once the split order exists. The duplicate declaration's message says to declare the variables in one slot.
- **The source shapes**: a subquery source keyed on the subquery (`per t:`), which exercises the binding path of a keyed
  decision over a subquery; a `WITH` CTE; and a three-table fan-out join, judged by an oracle, because the declaration
  slot closes before the first `JOIN` is parsed, so this is the widest gap the reassembly spans.
- **Names of the `SELECT` list** (`language/sql_context/test_select_names.py`): one in each place a clause holds an
  expression, what comes before it (a decision, a column, a relation), and the places it cannot stand.
- **`when`, `per` and the two-level objective in the split order** are each compared with the single-block spelling of
  the same query rather than asserted in isolation, since the claim under test is equivalence.

## Variable types

`BOOL`, `INT`, `REAL` and queries with several decisions, all judged by an oracle. `BOOL` runs throughout the suite,
under every constraint type and both objective senses. `INT` adds a column-derived upper bound (`x <= ps_availqty`).
`REAL` adds `MINIMIZE`, which takes the coefficient-sign path, and a forced non-integer optimum, which checks that the
value read back is the solver's and not a rounded one. Several decisions meet in one query, in one `SUM` term, under ABS
and under a `per` key, so the column layout of each type is read beside the others.

The type is mandatory: an omitted type and an unknown type are parser errors; a decision named as a column, a duplicate
decision and an unknown decision in a constraint are binder errors.

Keyed decisions (`per K: x TYPE`) are in [Keyed decisions](#keyed-decisions) and [scope_suite.md](scope_suite.md);
query-wide decisions (`per (): x TYPE`) in [Query-wide decisions](#query-wide-decisions).

## Keyed decisions

`decide per n: keepN BOOL` over `customer JOIN nation` gives one decision per nation (`per n` keys on every column of
`n`), shared by every customer row of that nation. The declaration itself (keys of columns and relations, a NULL key,
pruning, errors) is covered with the scoping language ([scope_suite.md](scope_suite.md)); syntax:
`../language/guide.md` §2.3. Each case compares DeciDB's output with an independently formulated model.

- **Keyed and per-row decisions in one query** pin `VarIndexer`'s four-block layout
  `[row | keyed | query-wide | auxiliary]`, and two keyed decisions from different relations pin two keyed blocks.
- **The rewrites that add auxiliaries** (easy and hard MIN/MAX, hard MIN on a keyed `INT`, ABS feeding a keyed column,
  `<>` alone and per region through `add_ne_indicator`) put auxiliary columns beside the keyed block, where a misplaced
  boundary would surface.
- **`when` and `per`** compose with a keyed decision in front of a constraint and of the objective, on one- and
  multi-column keys.
- **NULL**: a NULL key value is in no class and has no decision; beside a `per` constraint over the same nullable
  column, NULL is no class in either, judged by the language oracle.
- **A source that is a subquery or a CTE over a base table** keeps one decision per row of `t`. These cases guard the
  child bindings being read before `CreatePlan` moves the projection expressions out (`plan_decide.cpp`).
- **A keyed, per-row, `when` and `per` query over 1500 customers** is the largest scale case of the suite and needs
  Gurobi; it skips where only HiGHS is.
- **Errors**: `per nonexistent:` is "not a column or a relation of the FROM clause", and a keyed decision in a `when`
  condition is "'keepN' is a decision, which when, per and by cannot read".

## Query-wide decisions

`DECIDE per (): x TYPE` is one decision for the whole query, beside one per row (`x TYPE`) and one per class of a key
(`per K: x TYPE`). Semantics: `../language/functions.md`; syntax: `../language/guide.md` §2.2.

- **A shared bound** is the paper's §3.1 shape: one cap constrains every row and is penalised in the objective, so the
  optimum trades a single cap value against the per-row gain it unlocks. A per-row cap would decouple the rows
  entirely, which is what makes the case discriminating.
- **The objective coefficient is applied once, not per row.** `MINIMIZE 2*cap - SUM(x)` is built so that the two
  readings drive `cap` to opposite ends of its domain; this is the case that would silently multiply a query-wide
  coefficient by the input's cardinality.
- **One column regardless of cardinality**, its value repeated on every output row; an empty selection returns an empty
  relation, exactly as for a per-row decision, with no special case.
- **A row-invariant reducer body is refused** (`SUM(cap)`, `AVG(cap)`, `SUM(cap1 + cap2)`, in the objective and in a
  constraint), while a query-wide decision mixed with row-varying data or with a per-row decision is legal and weighted
  once per counted row.
- **`scalar` is an ordinary name**: it is an unreserved keyword, so a column, alias, CTE or decision named `scalar`
  still resolves, including beside a query-wide decision.
- **The rewrites put the query-wide decision under them**: `ABS(x - cap) <= 2`, `POWER(x - cap, 2) <= 4` (Gurobi),
  `b * cap <= 4` (McCormick) and `cap <> 8` (Big-M, pinned to an exact value). Each rewrite appends auxiliaries to the
  global block, which sits immediately above the query-wide block in `VarIndexer`'s layout, so these are the cases where
  a misplaced block boundary would surface.
- **The coefficient survives both reducer desugarings.** `norm(e, 1)` becomes `SUM(ABS(e))` and a quadratic objective
  becomes `SUM(POWER(e, 2))`; both put the decision inside a reducer body mixed with row-varying data, and both must
  weight it per row as plain `SUM(data * cap)` does. For `norm(l_linenumber * cap - 3, 1) <= 85` the bound is chosen
  so that the three readings give three answers: per row and data-weighted (correct, `cap = 1`), one collapsed ABS over
  the totals (`cap = 2`), the data multiplier dropped (`cap = 6`); the case asserts that the fixture still separates
  them, so it fails loudly if the data shifts. For `MINIMIZE SUM(POWER(l_linenumber * cap - 4, 2))` `cap` is `REAL`, so
  the optimum is the continuous least-squares point `4*SUM(d)/SUM(d^2)` rather than an integer a misreading could hit
  by accident (dropping the data multiplier puts it at 4); `REAL` also keeps the model a plain QP that both backends
  solve.
- **A query-wide decision as the bound of a reduced constraint**, with and without a `per` key: canonicalization moves
  it to the decision side, and the same single column takes part in every class's row.
- **DIAGNOSE of an unbounded query-wide decision** gives one runaway finding with no amount or categorical slice: there
  is no subset of rows to characterize.

## A reducer's own relation key

`sum(per D: expr)` reduces over `D`'s tuple identities instead of over join-result rows: one value per variant of each
class of `D`'s columns (D71). A body that reads more than `D` holds reads one value per distinct value of what it reads.
The docs call it a qualified reducer and `D` its qualifier. Semantics: `../language/functions.md` and
`../language/scopes.md`; syntax: `../language/guide.md` §5.3. A relation before a colon with no `per` is a syntax
error.

The fixture is `customer JOIN nation`, where the join repeats each nation once per customer and nations have unequal
customer counts: that inequality is what makes the row-weighted and identity-weighted optima diverge.

- **Qualified and unqualified diverge**: the same query both ways, with two oracles. This is the case that fails if the
  qualifier is parsed and then dropped, the failure the feature is most exposed to.
- **A qualified AVG divides by the count of distinct identities, not of rows.** The denominator falls out of the
  de-duplication mask rather than being computed separately, so this pins the mask's placement.
- **A qualified MIN or MAX** is accepted and has no effect: dropping repeats of a value already present cannot move an
  extremum. In the hard directions (`MAXIMIZE MAX(per n: ...)`, `MIN(per n: ...) <= K`) the mask and the Big-M
  indicator rows meet, and the cases confirm that de-duplication cannot move an extremum there either.
- **Under a `per` key** de-duplication runs inside each `by` group; every class holds one nation, so its charge is that
  nation's cost, counted once.
- **Qualified and unqualified reducers in one objective** pin that the mask is per term, not per clause.
- **The objective's `when` and the qualifier** (`MAXIMIZE when c: sum(per n: ...)`) use nations 5 and 14, whose row
  counts invert the ranking (identity weights 5 and 14, row weights 45 and 28), so a dropped qualifier changes which
  nation is chosen, not merely the objective value; a second case flips the answer by the filter alone. Together they
  pin that both filters apply: the qualifier's keep mask and the `when` share one `TermFilterState` slot.
- **A reducer's own `when` with a relation key, in a constraint** (`sum(when n.n_nationkey > 5 per n: keepN) <= 1`):
  nation 5 sits outside the filter, so it never counts against the cap and is always kept; nations 14, 15 and 16 count,
  and only the value-maximizing one (16) fits, so nation 5's value tells a correctly scoped `when` from a dropped one.
- **Composed MIN/MAX keeps the qualifier**: adding `+ MAX(...)` to a clause holding `SUM(per D: ...)` must not change
  what the qualifier means. `ComposedMinMaxTerm::qualifier_scope_idx` carries it, and without it the clause falls back
  to row semantics. The objective and the constraint are separate code paths, hence a case for each, both on the
  inverting 5/14 fixture, so a dropped qualifier changes the chosen nation or empties the selection.
- **A composite qualifier weights differently from both alternatives**: over a customer/orders/lineitem chain,
  `sum(per c, o: ...)`, `sum(per c: ...)` and `sum(...)` weight the same decision by distinct order count, by 1 and by
  lineitem row count, each against its own oracle model. A two-relation fixture cannot tell these apart, which is why
  this one needs three. Naming every relation the query joins is a no-op: with no third relation left to fan out,
  `SUM(per D, T: expr)` and `SUM(expr)` agree row for row.
- **A query-wide decision inside a qualified reducer** (`SUM(per n: (n_nationkey + 1) * cap)`) is weighted by the sum
  over distinct nations, not over join-result rows; a qualified reducer as a bound de-duplicates the bound side too.
- **Refusals and variants**: an unknown relation, also inside a multi-relation list, and a query-wide decision standing
  alone inside the reducer are bind errors. The second pins the general row-invariance rule (a body with nothing to
  aggregate over), while a weighted query-wide decision, which is legal, has a positive case beside
  it. One value per variant (D71): a column of another relation reads each distinct balance of a nation, as
  `SUM(DISTINCT c_acctbal)` computes it, and a per-row decision reads every row, as the unqualified form does.

## Constraint operators

The operators `=`, `<`, `<=`, `>`, `>=`, `<>`, `BETWEEN` and `IN`, and the structural forms (per-row, aggregate, several
constraints, both together). All six comparisons run on per-row and aggregate constraints against an oracle.

- **`<>` is a Big-M disjunction**, so it is tried under a `when` in front and inside a reducer's own `when`, binding and
  not binding, and over a mixed-sign coefficient column, which needs both sides of the disjunction. A bound that varies
  within a `by` group keeps every exclusion, with a `per` key or without one. `<>` over a `REAL` left side is refused.
- **Strict `<` and `>`** are refused wherever the left side can take a fractional value (`REAL`, a non-integer
  coefficient, `BOOL` mixed with `REAL`, a square of a `REAL`, a `BOOL` × `REAL` product) and accepted where it is
  integer-valued (an `INT` sum, `BOOL` × `INT`, `INT` × `INT` on Gurobi, `SUM(ABS(integer_expr))`).
- **`BETWEEN`** over an aggregate desugars into two constraints, so it is checked standalone, over a column-derived
  bound beside other constraints, on fractional bounds of a `REAL` decision under `per`, on a keyed decision and over a
  reducer's own `when`. A non-scalar bound and a decision in a bound are refused.
- **`IN`** on a decision: a single value is rewritten to `x = v`, and `x IN (0, 1)` on `BOOL` changes nothing; both are
  judged against an oracle with the rest. `SUM(x) IN (...)` and a decision in the list are refused.
- **The structural forms** include an uncorrelated and a correlated subquery as the bound.
- **Edge values**: a bound of 0 forces every decision to zero, and negative coefficients come both as a signed column
  and as a negative constant multiplier, which reach the model by different paths.

## `when`

`when c:` stands in front of an aggregate constraint, of a per-row constraint and of the objective, and inside a reducer
(`agg(when c: e)`). The scoping language's own suites (kept rows, NULL conditions, empty sets, the grid) are in
[scope_suite.md](scope_suite.md). Syntax: `../language/guide.md` §4, §5.3, §6.3 and §7.2. Every case is judged by an
oracle.

- **In front of an aggregate constraint**: string and numeric conditions, `<>` in the condition, every row kept (the
  same as no `when`), a NULL in the condition column (the row is dropped) and an explicit `IS NOT NULL`, conditional and
  unconditional constraints together, a different `when` per constraint, and constraint order, which must not matter.
- **In front of a per-row constraint**: force to zero, force selection, a numeric filter, every row kept, and a `REAL`
  decision with no implicit [0, 1] cap.
- **On the objective**: both senses, beside an unconditional constraint, and with the same and different conditions on
  the constraint and the objective.
- **Compound conditions** (`AND`, `OR`, nested, string and numeric mixed) and the condition grammar: a condition runs to
  its colon, so no condition needs parentheses, and a bare comparison gives the same answer as its parenthesized
  spelling.
- **A reducer's own `when`** filters independently of every other reducer (one, three, overlapping filters, a filtered
  reducer beside an unfiltered one), and a `when` in front applies before it. It composes with AVG, `per`, easy MAX,
  hard MAX (whose Big-M indicators exist only on kept rows), bilinear terms, keyed decisions, `BETWEEN` and `<>`, under
  constant offsets and multipliers, and under a data column multiplying or dividing it (`col * sum(when w: x) <= 20`),
  which takes the value shape and is judged by the language oracle.

### Empty row sets

An empty group skips its constraint (D68): a `when` in front that keeps no row generates nothing, a group in which a
reducer reads no row has no instance, and an objective part that reads no row is dropped. Each shape is covered once,
judged by the language oracle: the aggregate and per-row shapes, a bound-side reducer, one empty reducer of two in a
`by` group, hard, easy and composed MIN/MAX, a flat and a composed MIN/MAX objective, a helper group with no member, and
the continuous budget shapes direct solve takes (also run under `require`). A `when` in front that leaves one `per`
class without a kept row generates nothing for that class.

### Error cases

A decision in a condition is refused with "'x' is a decision, which when, per and by cannot read", plain and compound,
in a reducer's `when` and in the objective's. The old spellings of a condition are syntax errors.

## `per` constraints and two-level objectives

`per K:` on a constraint, keys of several columns and of relation-qualified columns, and the two-level objective
`outer(per k: inner(e) by (k))`. The scoping language's own suites (generation, `by`, variants, the grid) are in
[scope_suite.md](scope_suite.md). Syntax: `../language/guide.md` §4, §5.2 and §6.2. Every case is judged by an oracle.

- **Keys and classes**: one, two and three key columns, `INT` decisions, a `per` constraint beside an objective `when`,
  a `when` in front of a multi-column `per` (on another column and on a key column), `<>` per class, two `per`
  constraints on different columns, and a `when` that leaves some classes without a kept row (those classes generate
  nothing).
- **NULL keys**: a NULL key value is no class, as `when grp is not null per grp:` has it; a keyed decision on a NULL-key
  row is NULL, and a relation key compares NULL as a value.
- **Bounds that vary within a group**: with no `per` key, `sum(x) by (grp) <> cap` is generated once per row, so every
  excluded value is kept; under `per grp:` each value of a bound that varies within a class is an exclusion of its own.
- **Qualified key columns** are checked against the unqualified spelling, with a table alias, in a `when` and in the
  two-level objective; an unknown qualifier is refused cleanly.
- **The rewrites that add auxiliaries, per class**: hard `max(e) >= K` and `min(e) <= K` (Big-M per group),
  `max(e) = K` (easy and hard together), `sum(abs(...))` (ABS auxiliaries per group), `BOOL` and `INT` decisions
  together, a `when` over several decisions and a QP objective beside a `per` constraint.
- **Degenerate shapes**: one-row classes, a class whose reducer has zero coefficients, a NULL key under a `when`, a
  `per` equality, a feasibility query with a `per` constraint, an uncorrelated scalar subquery as the bound, and
  `BETWEEN` per class on `REAL` decisions.
- **Two-level objectives** run outer ∈ {SUM, MIN, MAX} over inner ∈ {SUM, MIN, MAX, AVG}: `sum(per k: sum(e) by (k))`
  equals the flat `sum(e)`, every `sum(per k: max/min(...))` direction (easy and hard inner), `max/min(per k:
  sum(...))`, an inner `avg` over unequal and extremely unequal groups, the form under a `when` in front, under a unary
  minus, under a factor on either side and a divisor, a single class, and a hard inner MIN/MAX over `power(...)`
  (Gurobi). An outer `avg`, a `when` in either reducer and a third level answer as well.
- The old spellings of a grouped constraint and of a grouped objective are syntax errors.

## MIN and MAX

> **Composed MIN/MAX cases use a multi-table join.** On a single-table `VALUES` source a logical column index and a
> chunk position coincide, so a composed path that reads the wrong data column over a join would still pass. Keep a
> composed case on a join for the same reason.

MIN/MAX linearization is performed by `DecideOptimizer::RewriteMinMax`. It classifies each occurrence as **easy**
(naturally per-row, no Big-M) or **hard** (a global auxiliary variable and per-row binary indicators), and the cases
cover each class on its own and both in one query. Every case is judged by an oracle.

- **Easy**: `MAX(expr) <= K` and `MIN(expr) >= K` bound every member on its own row: with column coefficients, on `INT`,
  under a `when`, under `per g: ... by (g)` (the same per-row bounds), keyed, and with a reducer's own `when`. With no
  `when` and no filter, over one decision scaled or shifted by constants (`max(-x) <= 2`, `min(x + 1) >= -1`), the
  bound is absorbed into the decision's box (D41), so a negative K makes the decision signed; a member scaled by data
  folds per row into each column at the value DuckDB admits.
- **Hard (Big-M indicators)**: `MAX(expr) >= K`, `MIN(expr) <= K` and equality for both; several MIN/MAX constraints in
  one query; MIN/MAX in a constraint and the objective; keyed; Big-M per group under `per g:`, where `max(e) by (g) = K`
  combines easy and hard per group; with a reducer's own `when`; a reducer over data as the bound,
  `MAX(x) <= MAX(v)` (easy) and `MAX(x) >= MAX(v)` (hard). DIAGNOSE of a hard MAX and a hard MIN over a decision
  declared `per g:` has each suggested change pasted back and run on both backends.
- **Objectives**: easy `MINIMIZE MAX(expr)` and `MAXIMIZE MIN(expr)` (plain, on `INT`, under a `when` in front), and
  hard `MAXIMIZE MAX(expr)` and `MINIMIZE MIN(expr)`.
- **Row expressions that are not a single product term**: `MAX((qty + 1) * x)` distributes into two terms on one
  column, `MAX(qty * x + x)` is the same shape written out, and `MAX(qty * x + 5)` folds its constant into the bound.
  They run on the flat path in both directions, on the composed path, and on the two-level outer-MIN path with a keyed
  decision, where one column spans every row of a group so a single term is enough to repeat it. Each pins the
  objective against the oracle, so a linking row that is accepted but mis-linearized still fails.
- **Two-level objectives** with an inner or outer MIN/MAX are listed under `per` above; `max(per g: max(c * x) by (g))`
  takes mixed-sign coefficients.

### Composed MIN/MAX

An additive clause or objective with mixed aggregate terms is checked in the easy and the hard direction, with scalar
multipliers and with subtraction such as `MAX(...) - MIN(...) <= K`; under a `per` key
(`per g: sum(x * v) by (g) + max(when w: x * v) by (g) <= 12`), under a `when` in front and against a column or a
subquery bound it answers, judged by the language oracle. Expressivity: `../language/functions.md`.

`SUM(x*v) + MAX(x*v) = K` solves. An equality holds the composed sum from both sides, so every `z_k` in it carries the
envelope and the closing indicator rows, and the outer row goes to the backend as one native `=`; the MAX arm is checked
against an oracle model that spells that pinning out by hand, and the MIN arm on an instance where one selection is
forced. `BETWEEN` reaches the composed path as its two directional halves, so both are ordinary supported bounds. Equal
endpoints mean the same as `= K` and agree with it, but they are the more expensive spelling: two comparisons allocate
an auxiliary each, where `= K` allocates one and pins both its sides.

### Error cases

`MAX(x) <> K` is refused, and `<>` is the only outer comparison the composed path refuses; that case runs over a
whole-numbered column so that the generic fractional-`<>` refusal does not fire first. The old spellings of a grouped
MIN/MAX objective are syntax errors.

### Empty row sets

An empty set never leaves a MIN/MAX auxiliary free: a group whose MIN/MAX reads no row has no instance, so no auxiliary
is built for it, and a flat MIN/MAX objective over no row is no objective (D68). The hard, easy and composed constraints
and the flat and composed objectives are covered with the other empty shapes, and a `per` class the `when` in front
leaves empty under [Edge cases and data shapes](#edge-cases-and-data-shapes) → "Empty row sets".

## AVG

`AVG(x) op K`, a flat AVG objective (the `SUM` argmax), `when c: avg(...)` (which divides by the kept rows),
`per g: avg(...) by (g)` (a per-group average) and both together, on `BOOL` and `INT` decisions, inside a bilinear
constraint and inside a reducer's own `when`, all against an oracle. `AVG(x) <> K` takes Big-M with the denominator
hoisted to the bound at execution time, so the left side stays an integer-valued `SUM` (`NotEqualClause::excluded`).
In a two-level objective an inner AVG runs over unequal groups, including a 1:5 asymmetry, which separates an average of
averages from a pooled average. An AVG with no decision passes through to DuckDB and needs no oracle.

## ABS

The ABS linearization is performed by `DecideOptimizer::RewriteAbs`. For each `ABS(expr)` over a decision, an auxiliary
`REAL` variable `d` is introduced with the lower envelope `d >= expr` and `d >= -expr`. An occurrence that does not
naturally pin `d` to `|expr|` (a `MAXIMIZE` objective, or a constraint that does not bound `d` from above) also gets a
Big-M sign-indicator binary `y` and the upper envelope `d <= expr + 2M(1-y)` and `d <= -expr + 2M*y`. `FindExactAbs`,
which `RewriteAbs` calls first, marks the Path-B occurrences, per ABS occurrence and by the push its body's owner gives
it rather than by the side it is written on. See `../language/functions.md` for the full Path-A / Path-B
classification.

- **The sound directions** need no indicator: ABS in the objective (plain, under a `when`, beside a `per` constraint),
  per-row `ABS(expr) <= K`, aggregate `SUM(ABS(expr)) <= K`, several ABS terms in one expression, mixed `BOOL` and
  `REAL` decisions, and ABS in a reducer under `per` (auxiliaries per group). An ABS with no decision passes through.
- **The hard directions (Big-M)**: per-row `>=` and `=`, `SUM(ABS) >= K`, `MIN(ABS) >= K`, `MAX(ABS) >= K`, `BETWEEN`
  and ABS on both sides of a comparison.
- **A hard direction under `when` and `per`**: the sign-indicator envelope that pins each `d_i` is per-row and
  unconditional, while `when` and `per` act on the reducer that reads the auxiliaries. In
  `when l_linenumber <= 2: sum(abs(x - l_quantity)) >= K`, K sits above the kept rows' dispersion at `x = 0` but below
  the dispersion of all rows, so an implementation that summed every `d_i` would find the constraint already satisfied
  and leave every `x` at 0; the case asserts a non-zero objective for that reason. In
  `per grp: sum(abs(x - target)) by (grp) >= 50`, both groups bind on their own (dispersions 25 and 45 at `x = 0`)
  while the pooled 70 would not, so a global-scoping bug reports objective 0 instead of 90.

## Bilinear terms

Bilinear terms (`x * y`, two different decisions) split into two categories:

1. **Boolean × anything**: exact MILP via McCormick envelopes, on both solvers. `BOOL` × `BOOL` uses the simpler
   AND-linearization.
2. **General non-convex** (`REAL` × `REAL`, `INT` × `INT`, `INT` × `REAL`): Q matrix off-diagonal entries, Gurobi only
   (`NonConvex=2`).

Every case is judged by an oracle. The McCormick cases cover each factor type in the objective (with a data coefficient,
`profit * b * x`, and under `MINIMIZE`, in both linearization shapes) and in constraints, under a `when`, under `per`
(auxiliaries per group), both together, with a keyed `BOOL` × a per-row `REAL`, and inside a reducer's own `when`. The
non-convex cases need Gurobi and are refused on HiGHS; they take coefficients from both factor sides and check that
equal spellings answer equally: the split shape and the flat product, a grouped data factor `(a*b)*(x*y)` and
`a*b*x*y`, and the expansions `(x+1)*y` = `x*y+y` and `(x+y)*z` = `x*z+y*z`. A triple product, a degree-4 chain
`(b1*x)*(b2*y)` and a `BOOL` × non-`BOOL` product without an upper bound on the other factor are refused.

## Quadratic programs

`POWER(expr, 2)` builds a Q matrix. Convex forms run on both solvers; non-convex forms and MIQP need Gurobi. A square
has three spellings (`POWER(expr, 2)`, `expr ** 2`, the self-product `(expr) * (expr)`) and their negations;
canonicalization writes every spelling the same way, pinned under [Product spellings and the shape
check](#product-spellings-and-the-shape-check).

- **Objectives**: a convex `MINIMIZE SUM(POWER(x - target, 2))` (Q PSD) and a concave `MAXIMIZE SUM(-POWER(...))`
  (Q NSD), the three spellings, several decisions, TPC-H data, a keyed decision; linear terms in the same `SUM`, in a
  sibling `SUM` and beside a negated square; two squares under a shared limit; under a `when` and beside a `per`
  constraint; two-level `sum(per grp: sum(power(x - t, 2)) by (grp))` (binding per-group cap, unconstrained, no
  constant term) and an inner `avg` over unequal groups. A non-convex objective, an MIQP and a hard inner MIN/MAX over
  a square need Gurobi.
- **Constraints (QCQP)**: per-row `POWER(expr, 2) <= K` (Gurobi) and aggregate `SUM(POWER(expr, 2)) <= K`, a zero
  budget (an exact match), binding and non-binding, a multi-decision inner expression, negated and scaled squares,
  data-dependent coefficients; under a `when`, under `per` (one quadratic row per group) and both, where the `when`
  filters before the classes form; several quadratic constraints, a quadratic objective beside one, linear and
  quadratic constraints together, `REAL` and `INT` decisions, a bilinear term beside a self-product. A negative budget
  is infeasible, an error case with an exact message.
- **Refusals**: a variable, column or fractional exponent (*"the exponent '0.5' of POWER over a decision is not a
  constant whole number"*) and degrees 3 and 4; degree > 2 by a self-product of POWER, a product of two POWERs and a
  decision times a POWER, each in the objective and in a constraint.

### Backend coverage

Every quadratic case on the unforced fixture prefers Gurobi wherever it is linked, so on a developer machine it only
ever exercises the Gurobi path. The one quadratic class HiGHS accepts, a convex continuous QP, has its own cases forced
to HiGHS against the oracle (a target objective and a mixed linear and quadratic objective): it is the only place a
quadratic is solved on HiGHS, so a HiGHS-only defect, such as a wrong Hessian convention that returns wrong answers with
no error, shows up nowhere else.

A multi-decision `POWER` group is refused on HiGHS rather than solved, so the cross-term case on HiGHS is a refusal, and
it is paired with the same SQL on Gurobi, checked against the oracle: without that pair, a gate that is too broad
(refusing a class Gurobi also mishandles) would look identical from the HiGHS side alone. HiGHS refuses a non-convex
QP, an MIQP, a `POWER` group over two decisions and a quadratic constraint, each at plan time with no model built; the
capability table of `../pipeline/07_solver/done.md` § Capabilities lists the model classes each backend takes.

## Product spellings and the shape check

Canonicalization writes every product of decisions as a coefficient times powers of its decision factors
(`../pipeline/04_canonicalizer/done.md` §3.3b), and the shape check refuses what the model cannot read (§3.11).

- **Each spelling of a square answers as the oracle's model of its polynomial**, under `MINIMIZE` and under a limit, on
  Gurobi: `2*x*x`, `x*2*x`, `POWER(x, CAST(2 AS INTEGER))`, `POWER(x - w, 2)`, `(x+y)*(y+x)`, and a data weight as
  `w*POWER(x, 2)`, `w*x*x` and `POWER(x, 2)*w`. On forced HiGHS a constant coefficient (`3*x*x`) and `POWER(w*x, 2)`
  answer; a query-wide factor on a square answers on Gurobi.
- **`POWER(x, 1)` is `x` and `POWER(x, 0)` is 1**, in a constraint and in the objective; `SUM(POWER(x, 0))` counts rows,
  so the clause holds with five rows and is infeasible with six.
- **A product of `BOOL` decisions** (`b*b`, `(b+d)*(d+b)`) answers through the McCormick rewrite, against the oracle.
- **Each refusal quotes the clause and points at the term**: degree 3 (`x*x*y`, `POWER(x, 3)`), a fractional exponent,
  `EXP`, a division by a decision, `%`, and a `CASE` over a decision, each with a caret; the objective is quoted as
  typed, from the `OBJECTIVE` span (the objective) and each term's span (a clause).
- **A data weight on a square is refused on forced HiGHS by the gate**, before a row is read.
- **`CASE` over data answers** as a per-row coefficient (`SUCH THAT`, the objective, inside `AVG`, `MIN`/`MAX` and a
  `per` constraint, outside a reducer, and as a query-wide objective constant), against the oracle; a `CASE` over a
  decision is refused with no internal error.
- **A respelled clause prints its `≡` line in EXPLAIN**; a clause already in canonical order stays one line.

## Subqueries

Every case is judged by an oracle. An uncorrelated scalar subquery bounds a constraint (an aggregate subquery among
them) and the constraint of every `per` class with one value. A correlated subquery is a per-row bound (an AVG subquery
on a `REAL` decision among them), a boolean gate, an objective coefficient, a bound under a `when`, and a NULL-producing
subquery under `COALESCE`.

A correlated bound that varies across rows needs its own cases, because the rows the bound is read on are the clause's,
not the reducer's: with no `per` key every row bounds the reducer, so the tightest bound applies (and per class under
`per ps_suppkey:`, where every class has one row); a reducer's own `when` does not narrow the rows the bound is read on;
under a `per` key a bound that varies within a class is one instance per value. A correlated bound that takes two values
under `=`, a subquery bound that reads a decision and a scalar subquery returning several rows are refused.

### Caveats

Subqueries inside `SUCH THAT` do not inherit the connection's `search_path` ([oracle.md](oracle.md) §8).

## Errors

Each documented error has one case of its own, read from `../language/errors.md`, whose rules say what a case asserts:
the kind, the caret and one word of the message, never the whole text. The cases below are the feature areas' own.

### Parser errors

DECIDE without `SUCH THAT`, without a variable name, `MAXIMIZE`/`MINIMIZE` without an objective, an unknown type, and
comma-separated `SUCH THAT` constraints (a syntax error at the comma). The old spellings are syntax errors
(`../language/errors.md`). The scoping language's own parse errors (a `per` key or `per row` on the objective, a
parenthesized key, an expression in a key) are pinned in the sqllogictest files of `test/decidb/`; see
[scope_suite.md](scope_suite.md).

### Binder errors

- Name and scope conflicts: a decision named as a column, a duplicate decision, an unknown decision in a constraint.
- Syntax `SUCH THAT` does not take: `IS NULL`, `SUM(x) IN (...)`, a name that is no decision, a function in the
  objective other than a reducer.
- A reducer body with no decision, or with several decisions in a product. A function, operator, exponent or division
  the model cannot read (`sqrt`, `exp`, `log`, `floor`, `POWER(x, 0.5)`, `x / y`) is the shape check's refusal
  (*"function 'sqrt' over a decision is not supported"*).
- The bound's shape: a non-scalar `BETWEEN` or `SUM` bound, a decision in a `BETWEEN` bound, in an `IN` list or in a
  constraint's bound.
- The objective: a constant added to the objective is accepted; a bare data column is refused.
- A decision in a `when` condition, plain and compound, and in a reducer's own `when`.
- `OR` between constraints, in every scope spelling, and data-only aggregates as divisors.
- The scope errors (an objective produced more than once, key errors) are in the scope suites
  ([scope_suite.md](scope_suite.md)).

### Infeasibility detection

Contradictory per-row bounds (`x >= 10 AND x <= 5`), an impossible `SUM(x) >= 1000` over too few rows, a negative `SUM`
upper bound, a `when` that forces every row to zero beside `SUM(x) >= 1`, and `sum(x) by (grp) = cap` with two caps in
one group, whose `per grp:` form is one instance per cap and raises the same contradiction.

### Unboundedness detection

An unbounded `MAXIMIZE` over `INT` and over `REAL` (only a lower bound), and an unconstrained `INT` beside a bounded
`BOOL`. An ambiguous `INF_OR_UNBD` status is settled by DeciDB's zero-objective probe (`DisambiguateInfOrUnbd`), so
DeciDB reports the definitive status; the gurobipy oracle settles it independently with Gurobi's `DualReductions=0`
re-solve.

### Solver-specific error paths

HiGHS refuses a non-convex QP, an MIQP, a quadratic constraint and a non-convex bilinear term; each refusal is forced to
HiGHS and matched exactly, and the same SQL is checked against the oracle on Gurobi. A bilinear term without an upper
bound on its non-`BOOL` factor, a triple product, `POWER(x, 3)` and a variable exponent are refused on both backends.

## Edge cases and data shapes

### Boundary conditions

Judged by an oracle unless noted: an input with no rows (an empty result, not an error), a single row, a ten-column
linear combination in a constraint and the objective, six heterogeneous constraints in one query, large coefficients
(1e9 with a Big-M `<>`), a bound of 0 forcing every decision to zero, a trivially loose constraint, negative objective
coefficients, a feasibility problem (no objective), all-zero objective coefficients (`MAXIMIZE SUM(x * 0)`), and
per-row decisions on a 1-to-many fan-out join. NULL coefficients are an error that suggests `COALESCE`. An aggregate on
both sides (`SUM(x*v) <= SUM(y*v)`) is supported.

### Data shapes

A NULL in a `when` condition column (the row is dropped), a NULL in a `per` key (no class), a single `per` class, a
`when` keeping every row, a `when` that leaves a `per` class without rows (that class generates nothing), conditional
and unconditional constraints together, a different `when` on each constraint and several `per` constraints on
different columns, each judged by an oracle.

### Empty row sets

An empty group skips its constraint (D68; see also `../language/scopes.md`), judged by the language oracle (see "Empty
row sets" under `when` above). A `when` in front that leaves one `per` class without rows generates nothing for that
class, under a `per` AVG constraint and under a `per` MAX objective.

### JOIN sources

Two- and three-table joins, and joins under keyed decisions, are judged by an oracle.

### The paper's queries

`suites/workloads/test_paper_queries.py` runs every query the paper publishes, as printed: Figures 1, 2, 10 and 11 over
the paper's own rows, the rules quoted in §3, the five benchmark queries of Appendix A, and the 22 comparison queries
behind Table 1, read from `conciseness/`. The language oracle judges each answer; Figures 10 and 11 are held to the
printed relation, and their oracles are in `suites/diagnose/`. A file added to `conciseness/` without a case fails.

### Scale / performance

A 501-row knapsack and a 2204-row order selection, each judged by the oracle (see
`../performance/benchmarking/scale_tests.md`). The largest scale case is the 1500-customer keyed problem under
[Keyed decisions](#keyed-decisions), which needs Gurobi.

### Solver coverage

The oracle always uses Gurobi (gurobipy is required; the oracle fixtures skip where it is missing). A quadratic or
bilinear case that needs Gurobi accepts the refusal message on a host with only HiGHS. `decide_solver` pins
DeciDB's backend for one case through the `decidb_cli_highs` and `decidb_cli_gurobi` fixtures, and the suite runs once
with HiGHS forced throughout. The HiGHS refusals are under [Solver-specific error paths](#solver-specific-error-paths);
Gurobi and HiGHS agree on the objective of a linear IP, a cross-check.

### Infrastructure / meta-tests

The EXPLAIN output format has cases of its own beside the feature areas', and the suite's own code (the test kit, the
oracles, the generators of this folder) is tested under `suites/tooling/`.
