# The DECIDE language

What a user can write, and what it means. This is the single source for syntax; the other files in this folder
explain how each part is built. Every claim here describes current behavior; where code and this file disagree, the
code wins and this file is fixed. Messages are in [errors.md](errors.md); shapes the language refuses or does not handle
are in [errors.md](errors.md#2-bind-time) and [roadmap.md](roadmap.md).

Section numbers are stable: code and tests cite them (`guide.md §6.4`).

## 1. The DECIDE clause

Two clause orders parse to the same plan:

```sql
-- Split order (the paper's): declaration between SELECT and FROM
SELECT ...
DECIDE [per key:] name(type) [, ...]
FROM ... [JOIN ...] [WHERE ...]
SUCH THAT [scope:] constraint [AND [scope:] constraint ...]
[MAXIMIZE | MINIMIZE [scope:] objective]

-- Single-block order: everything after WHERE
SELECT ... FROM ... [WHERE ...]
DECIDE [per key:] name(type) [, ...]
SUCH THAT ...
[MAXIMIZE | MINIMIZE ...]
```

A declaration sits in one position, never both. A `DECIDE` with no `SUCH THAT`, or a `SUCH THAT` with no `DECIDE`,
is a parse error. Omitting the objective makes a feasibility problem (both solvers).

### 1.1 Scopes: `per`, `when`, `by`

Three keywords, three separate jobs:

| Keyword | Position | Job |
|---|---|---|
| `per K` | in front of a declarator, a constraint, the objective or a reducer's argument | how many decisions, constraints or reducer inputs exist: one per class of `K` |
| `when c` | in front of a constraint, the objective or a reducer's argument | which rows are looked at: those where `c` is true |
| `by (Γ)` | after a reducer | which rows that one reducer reads: the kept rows sharing the current value of `Γ` |

`per` never selects the rows a reducer reads, and `by` never changes how many constraints exist (§5.4). They are
separate because one constraint often needs both: "one constraint per depot, comparing that depot's reserve with its
region's demand" generates per depot but reads per region (deck example 6, §6.5).

Terms:

- **Reducer**: `SUM`, `AVG`, `MIN`, `MAX` or `COUNT` over rows (`norm` takes a `by` too).
- **Tuple term**: any part of a clause outside a reducer — a column, a decision, arithmetic over them.
- **Key / class**: a key lists columns and relations (for `by`, also expressions); rows with equal key values form one
  class.
- **Kept rows**: the result rows (after joins and `WHERE`) that pass the enclosing `when`.
- **Variant**: the rows of a `K`-class that agree on everything the body reads once per class; a class is generated
  once per variant (§7.1).

```
decide_list ::= declarator (',' declarator)*
declarator  ::= ['per' key ':'] name '(' INT | BOOL | REAL ')'
constraint  ::= [scope ':'] comparison             -- AND separates constraints; a scope covers one
objective   ::= (MAXIMIZE | MINIMIZE) [scope ':'] expression     -- per must be '()' or absent
scope       ::= ['when' condition] ['per' key]                   -- at least one of the two
reducer     ::= agg '(' [scope ':'] expression ')' ['by' '(' [expression, ...] ')']
agg         ::= SUM | AVG | MIN | MAX | COUNT      -- norm(e, p) takes a by, no scope
key         ::= '(' ')'  |  '*'  |  'row'  |  elements  |  '(' elements ')'
elements    ::= element (',' element)*
element     ::= column | relation                  -- a relation stands for all its stored columns
```

| Omitted | Means |
|---|---|
| `per` on a declarator, a constraint, or inside a reducer | `per row` |
| `per` on the objective | `per ()` |
| `by` | `by ()`: all kept rows |
| `when` | every row |

`per *`, also written `per row`, is the default written out, and `per (a, b)` is `per a, b` (S1, S6). Tests:
`test/decidb/test_scope_parser.test`, `suites/language/declarations/test_keys.py`.

### 1.2 Words that are keywords inside the clause

Inside a DECIDE clause — the declaration list and everything from `SUCH THAT` to the end of the objective, subqueries
written there included — `when`, `per`, a `by` directly after `)` and a `row` directly after `per` are keywords. A
column with such a name is quoted there: `x <= "per"`. Outside the clause nothing changes, and `GROUP BY`,
`ORDER BY` and `PARTITION BY` in a subquery inside the clause are untouched. `scalar` is an ordinary name. A scope
inside an ordinary SQL subquery written in the clause is refused.

### 1.3 Names of the `SELECT` list

A clause reads the names the `SELECT` list gives its expressions, as `WHERE` does (D100):

```sql
SELECT id, abs(skill - required) AS gap, x
FROM   pairs
DECIDE x BOOL
SUCH THAT SUM(x) by (id) = 1
MINIMIZE SUM(x * gap)            -- SUM(x * abs(skill - required))
```

The name stands for its expression wherever the clause may hold that expression: one that reads a decision
(`x * price AS cost`) or a whole constraint too. A `per` or `within` key takes a name that stands for a column. A
decision, a column or a relation of the `FROM` clause with the same name comes first. Inside a subquery or a lambda
written in the clause the names of the list are not read; write the expression there. Tests:
`suites/language/sql_context/test_select_names.py`.

## 2. Decision variables

- Declared in the `DECIDE` list with a **mandatory** type: `x INT`, `x BOOL` or `x REAL`. The spelling of 1.0,
  `x(INT)`, declares the same decision (D94).
- Referenced by the **bare name** in `SUCH THAT`, the objective, the `SELECT` list and `ORDER BY`; `D.x` is refused. The deck allows a qualifier
  ([roadmap](roadmap.md#a-qualified-decision-name-p-7)).
- The declaration's **key** sets how many solver columns it yields:

  | Spelling | Scope | Columns |
  |---|---|---|
  | `x INT`, `per row: x INT` | per row (default) | one per result row (§2.1) |
  | `per K: x INT` | keyed | one per class of `K` among the result rows (§2.3) |
  | `per (): x INT` | query-wide | exactly one (§2.2) |

- **Domains.** `BOOL` is `{0, 1}`; `INT` is `{0, 1, 2, …}` and `REAL` is `[0, ∞)` by default.
- **Result types.** `INT` returns `BIGINT`, `BOOL` returns `INTEGER` (0/1), `REAL` returns `DOUBLE`. `INT` is 64-bit
  because nothing holds a decision to a narrower range: the bound that pins it may be a column or an aggregate row, so
  a 32-bit column could truncate a legitimate optimum. A whole-number answer beyond 2^53 is refused rather than
  rounded.
- **Signed variables.** 0 is a *default* lower bound for `INT` and `REAL`, not a floor. A variable becomes signed when
  the query gives it a lower bound below zero, read by value, a constant or data alike: `x >= -K` or `x >= lo` in any
  affine spelling (`x - 1 >= -3`, `2 * x >= lo`, `-x <= 2`), `x BETWEEN lo AND hi`, an easy `min(x) >= -K` (§5), or a
  negative value in an `IN` domain. The bound replaces the default on the rows it has a value on: under `when p:` (or a
  reducer's own filter) the rows `p` keeps take the written floor and the other rows keep 0, so
  `when g = 'A': x >= -5` lets `x` reach -5 on the rows of `A` alone, and a row whose `lo` is NULL has no bound and
  keeps 0. A keyed or query-wide decision is signed when any row it reads is. A coefficient read from data
  (`w * x >= -4`) picks the side by its sign on each row, so such a bound leaves the default. There is no free (−∞)
  domain to declare: a two-sided-unbounded variable is the case most likely to make a model unbounded, so a signed
  variable has a finite lower bound unless the query writes `-1e30` or below, which is no bound (D41).

```sql
DECIDE x BOOL, y INT, z REAL
DECIDE adj REAL   -- ... SUCH THAT adj BETWEEN -10 AND 10   -> adj in [-10, 10]
```

### 2.1 One decision per row (default)

A declarator without `per` makes one decision per **result row**. Over a join, each joined row gets its own decision.

**Reducers count result rows**, whatever the decision's key, as SQL does over a join. If a nurse appears in 5 rows
(one per shift), an unscoped `sum` reads her decision 5 times. To count each class once, give the reducer its own
`per` (§5.3):

```sql
SELECT n.name, s.shift_date, keepN
FROM nurses n JOIN shifts s ON n.id = s.nurse_id
DECIDE per n: keepN BOOL
SUCH THAT sum(keepN * s.hours) <= 100             -- one term per shift row
MAXIMIZE sum(per n: keepN * n.skill_score)        -- each nurse's score once
```

### 2.2 Query-wide — `per (): x TYPE`

One decision for the whole query, whatever the input size.

```sql
-- The paper's shared bound (§3.1): no region falls short of demand by more than max_shortfall.
SELECT r.routeID, r.regionID, ship, max_shortfall
FROM routes r
DECIDE ship INT, per (): max_shortfall INT
SUCH THAT ship <= r.capacity AND sum(ship) <= 40
      AND per r.regionID: r.demand - sum(ship) by (r.regionID) <= max_shortfall
MINIMIZE max_shortfall
```

- **Output**: the value repeats on every row.
- **In constraints**: compared against row data (`ship <= max_shortfall`) it makes one row per kept row, all
  referencing the same column. It is one instance under every key (§7.1), so it may stand beside a reducer or be its
  bound under any `per`, and it counts once.
- **Inside a reducer**: a body of query-wide decisions only (`sum(cap)`, `sum(cap1 + cap2)`) is refused wherever the
  reducer stands: a constraint side, beside another term, under a `by`, in the objective. There is one column and
  nothing to reduce, and the two plausible readings (coefficient 1 or `n`) are different problems, so neither is chosen
  silently; write `cap`. A `norm` and a range frame's reducer over such a body are refused too. A body mixing it with
  row data is ordinary scalar-times-vector: `sum(cost * cap)` is `(Σ cost) · cap`, and `sum(x + cap)` is `sum(x) + n ·
  cap`, where `n` is the number of values the reducer reads.
- **In the objective**: bare (`MINIMIZE max_shortfall`), as an additive term counted once
  (`MINIMIZE max_shortfall - sum(ship)`), or inside a reducer with row data (`sum(cost * cap)`).

Tests: `test/decide/suites/language/declarations/test_query_wide_decisions.py`.

### 2.3 Keyed — `per K: x TYPE`

```sql
DECIDE per D.depotID: reserve REAL              -- one per distinct depotID
DECIDE per D: open BOOL                         -- one per distinct tuple of D
DECIDE per D.region, S.shipmentID: alloc INT    -- one per distinct pair, across relations
DECIDE ship INT, per D: open BOOL, per (): cap INT   -- each declarator its own key
```

- **Key elements** are columns and relations of the `FROM` clause, spelled as anywhere in the query (`region`,
  `D.region`, `D`). A name that is both a column and a relation is the column, as in SQL; alias the relation to key
  on it. An unqualified `USING` column is the kept side's. A relation stands for all its stored columns;
  generated columns are left out, since they only repeat the columns they are computed from. Expressions, decisions,
  `rowid` and generated columns are not key elements; expressions belong in `by`.
- **A key is a set**: `per a, b` and `per b, a` are one key, and declarators with equal keys share one grouping.
- **Each declarator has its own key**: `per D: open BOOL, ship INT` leaves `ship` per row.
- **Count**: one decision per distinct key value among the result rows. A row whose written key column is NULL is in
  no class and has no decision (D5): it shows NULL, a reducer skips it, and an unreduced use skips that instance. A
  relation element compares NULL as a value: `per D` gives a NULL in D's columns a class.
- **Output**: every row shows its class's value; a row with no decision shows NULL.

Tests: `test/decide/suites/language/declarations/test_keys.py`.

## 3. Constraints

Constraints are joined by `AND`. A comma between them is a parse error, and `OR` between them is refused: every
constraint must hold, and a choice between alternatives is a `BOOL` decision. `OR` inside a `when` or a subquery is
data and unaffected.

- **Operators**: `=`, `<`, `<=`, `>`, `>=`, `<>`, `BETWEEN` (two constraints under one scope), `IN`.
- **Strict `<`, `>` and `<>` need a whole-numbered side.** `LHS < K` becomes `LHS <= ceil(K) - 1`, and `<>` becomes
  `LHS <= K - 1 OR LHS >= K + 1`; both are exact only on integers. The rule is checked on **declared types**, on the
  left side once the query is in canonical form (the bound is on the right): every decision is `INT`/`BOOL` and every
  column, literal and reducer has an integer type or `DECIMAL(p, 0)`. `DOUBLE` and `DECIMAL(p, s>0)` fail whatever
  values they hold, so inserting one fractional row can never make a working query illegal. Not refused: the bound
  itself (rounded; for `<>` a fractional bound excludes nothing and is dropped), a decision-free offset, `POWER(e, n)`
  with whole `n`, and an L0 count. A fractional multiplier (`SUM(0.5 * x) < 5`) is refused, and so is an offset under
  anything non-linear (`POWER(x + 0.25, 2) < 11`). The message names the fractional operand, a `norm` as written.
- **`<>`** works per row and on reducers. Its cost depends on where `K` falls in the left side's reachable range:
  interior costs one extra yes/no decision, and on HiGHS needs a finite bound on the left side, written or inferred; a
  range wholly on one side collapses to one plain inequality (`SUM(x) <> 0` over non-negative decisions is
  `SUM(x) >= 1`); an unreachable `K` drops the constraint. Only a variable's intrinsic domain licenses the collapse, so
  a bound you wrote stays loosenable under `DIAGNOSE`. Gurobi needs no such bound. `AVG(x) <> K` becomes
  `SUM(x) <> K·n`.
- **`IN`** on a column is a filter; on a decision it restricts the decision to the listed values. `IN` on a reducer is
  not supported.
- **`ABS`** over a decision: a clause that holds it down (`abs(x - 5) <= 2`, `MINIMIZE sum(abs(x - 5))`) needs nothing
  more. One that pushes it up or pins it (`abs(x - 5) >= 2`, `=`) needs, on HiGHS, a finite bound on the decisions
  inside, written or inferred; the message names the variable (*"'x' has no finite bound, which ABS needs"*). Gurobi
  needs none. The hard direction of `MIN` and `MAX` follows the same rule (§5).
- **Degree**: a term has at most two decision factors. Linear terms, products of two decisions (§4) and squares
  (`POWER(linear, 2)`, `linear ** 2`, `linear * linear`) are allowed, and every spelling of one polynomial answers
  alike: `2*x*x`, `x*2*x` and `2*POWER(x, 2)` are one term, and `(x+y)*(y+x)` is `POWER(x + y, 2)`. `POWER(e, n)` over a
  decision takes a whole `n` known before the query runs: `POWER(x, 1)` is `x`, `POWER(x, CAST(2 AS INTEGER))` is
  `POWER(x, 2)`, `POWER(x, 0)` is 1. A term of three or more decision factors, `POWER(x, 3)` included, is refused.
- **Data operands**: any operand that reads no decision is data, evaluated per row as SQL evaluates it: a comparison
  as 0/1 (`x <= 4 * CAST(cap > 2 AS INT)`), a lambda (`SUM(x * list_reduce([cap, b], (a, z) -> a + z))`), a prepared
  statement's `$1`, a table macro's parameter. A `CASE` that reads no decision is data as well, a per-row coefficient as
  `COALESCE` over data is (`SUM(x * CASE WHEN tier = 1 THEN 1 ELSE 2 END)`); a `CASE` over a decision is refused (§5).
  An operand that reads a decision is a number: `x <= (x > 1)` is refused, *"'x > 1' reads a decision and is not a
  number"*.
- **Subqueries**: scalar subqueries, uncorrelated or correlated, may be bounds or factors. A correlated one becomes a
  per-row value and follows the bound rule of §5. A subquery cannot reference the enclosing query's decisions.
- **Window functions**: a window function is refused wherever it stands in a DECIDE clause, as DuckDB refuses one in
  `WHERE`; in a `when`, a `by` or a frame's order key it is refused with that position named.
- **Nested DECIDE**: a scalar bound subquery may hold its own `DECIDE`; it solves first and its one-row result is the
  outer bound. A refusal of the inner query reaches the user as its own message.
- **Outer queries**: a DECIDE solves one problem, so it cannot read a column of an outer query (a `LATERAL` subquery,
  or a scalar subquery in another query's select list), in any clause or its `WHERE`. The message names the column
  as written (*"'o.k' refers to an outer query"*), inside a reducer or a `when`, `per` or `by` too, and points at it.
- **NULL**: a NULL data value is skipped where it is read, never read as a zero (deck pp. 50, 56). A reducer skips a
  row whose summand is NULL, as SQL does: `SUM(w * x)` leaves out the rows where `w` is NULL, `SUM(a*x + b*y)` drops
  the row's whole summand when `a` is NULL, and `AVG(w * x)` divides by the rows it kept. A NULL that reaches a
  constraint unreduced (a bound, a coefficient outside a reducer, a factor on an aggregate) skips that instance, so
  `SUM(x) <= cap` with a NULL `cap` has no constraint there. In the objective, a NULL term is dropped. `COALESCE`
  imputes a value instead: `SUM(x * COALESCE(w, 0))`. A NULL written in the query beside a decision
  (`SUM(x + NULL)`) is refused where it is written. NaN is an error, as is an infinite coefficient; an infinite bound
  is a value, as in SQL (`x <= 4 / 0` always holds). The error says the value is NaN or infinite and points at it where it stands
  (*"'v' is NaN or infinite on some rows"*, for a bound *"the bound 'v' is NaN on some rows"*); it names no row and
  suggests no edit. `COUNT(col)` also counts a NaN, as SQL does.
  In a `when`, NULL is false; in a written key column, NULL is no class (§7.2).

### 3.1 Quadratic constraints

```sql
SUCH THAT POWER(x - target, 2) <= 9                                     -- per row
SUCH THAT SUM(POWER(x - target, 2)) <= 1000                             -- total
SUCH THAT per department: SUM(POWER(x - target, 2)) by (department) <= 50
-- POWER(e, 2), e ** 2 and (e) * (e) are the same; -POWER(e, 2) and K * POWER(e, 2) work
-- a data weight works too: SUM(w * POWER(x, 2)) <= 1000
```

Gurobi only; HiGHS has no quadratic constraints, and the query is refused at plan time.

### 3.2 Numeric precision and casts

A DECIDE model carries **one numeric domain, `DOUBLE`** (about 15 significant digits): the solver interface and both
backends take doubles, so every value ends up there.

- **No casts on decisions.** `CAST`, `TRY_CAST` and `::` over an expression holding a decision are refused in
  `SUCH THAT` and the objective, whatever the target. Decisions already enter as `DOUBLE`, and any other target means
  rounding the solver cannot model. Cast the data instead.
- **Data casts keep DuckDB semantics.** `x <= CAST(1.6 AS INTEGER)` has bound 2. DuckDB evaluates the typed data
  expression first; only its result becomes `DOUBLE`.
- **Binder-inserted casts are transparent**; they never change the model. Ordinary SQL, and the `SELECT` list after
  the solve, are unaffected.
- **Beyond 2^53**, a DECIDE model and row-by-row SQL can disagree (SQL rounds each side, DeciDB folds the bound once).
  Pinned by
  `suites/pipeline/s04_canonicalizer/test_cast_policy.py::test_magnitudes_beyond_double_domain_are_a_documented_limit`.
- **Very large and very small numbers warn, then solve.** A solver accepts an integer value within 1e-6 of a whole
  number, a row within 1e-6 of its limit, and an objective that improves by less than 1e-6 as optimal; numbers at these
  sizes can carry that slack into a visible error. When the model sent to a solver holds a coefficient of 1e6 or more, a
  limit or bound of about 4.5e9 or more (a constant DeciDB adds counts too), or a nonzero objective coefficient of 1e-6
  or less (`AVG` over a million rows has one), stderr shows once per query: *DECIDE: a very large or very small number may
  make this answer inaccurate.* The query solves as usual. A query answered by direct solve (§10) uses no
  solver, so these sizes do not apply to it; it prints the same line where its own arithmetic loses precision.

## 4. Objective

`MAXIMIZE | MINIMIZE [when c] [per ()]: E`

```sql
MAXIMIZE sum(ship)                                         -- produced once: per () implied
MAXIMIZE when S.priority: sum(ship)                        -- over the priority rows
MINIMIZE sum(S.unit_cost * ship) + sum(per D: D.opening_cost * open)
MINIMIZE max(per D.depotID: sum(ship) by (D.depotID))      -- a nested reducer (§5.5)
```

- **Produced once.** No `per` means `per ()`; any other `per` is a parse error.
- **`when c`** filters the rows for the whole objective; a term that reads no row is dropped (D68).
- **Body**: reducers (`SUM`, `AVG`, `MIN`, `MAX`, `norm`), decisions outside them, data terms, and sums of those. The
  body must read a decision as a whole (*"'sum(v) + 1' reads no decision"*).
  - A **data term** is a decision-free addend (`MAXIMIZE sum(x) + sum(v)`, `+ (SELECT 100)`, `2 * (sum(x) - sum(v))`).
    One known before the query runs joins the objective's constant. Any other (a column, a data reducer, a subquery)
    is added once at its one value over the kept rows; a column that differs between kept rows stops the query
    (*"'w' takes more than one value over the kept rows (1, 4), so the objective would be produced more than once"*,
    §7.3). The objective `DIAGNOSE` reports includes it.
  - `ABS` and `POWER` of a reducer expression solve (`MINIMIZE abs(sum(x) - 2)`, `MINIMIZE power(sum(x) - 3, 2)`). Any
    other function (`sqrt(sum(x))`) or a division by a reducer over decisions (`sum(x) / sum(x)`) is refused.
  - A decision outside the reducers is legal when it has one instance over the kept rows, and counts once: any
    `per ()` decision, or a per-row or keyed one when the `when` keeps one row or class (`MAXIMIZE when id = 3: x`).
    Otherwise the objective would be produced more than once, an error (§7.3). Not beside a `MIN` or `MAX`.
  - A product or a square of query-wide decisions counts once (`s * u`, `(s - 3) * (s - 3)`), and the solver takes it as
    any quadratic objective. Any other product of decisions outside a reducer is refused unless one is `BOOL`.
  - A factor on a reducer must be one value over the kept rows (§5).
- **`by` on a top-level reducer** must be one group over the kept rows: `by ()`, or a `Γ` with one value there
  (`MAXIMIZE when g = 'A': sum(x) by (g)`).
- **Nested reducers** (§5.5) work in the objective as in a constraint. The two-level form `outer(per k: inner(e) by
  (k))` (D2) is one of them (D81): `inner` once per class of `k` (a row whose `k` is NULL is in none, D5), then
  `outer` over those values. Any kind at either level, a `when` inside either, another `by` key, more levels, other
  terms beside it and a factor on it all work. A `sum(per K: inner(e) by (G))` whose `K` lies in `G`, `inner` a `SUM`
  or `AVG`, is the objective's own sum over the groups of `G`, so a square inside it stays a quadratic objective
  (`MINIMIZE sum(per g: sum(power(x - t, 2)) by (g))` is a convex QP). So is a `sum(inner(e) by (G))` with no `per`,
  `e` not linear, summed in the other order: each row of `e` weighted by the rows of its `G` group the outer sum reads
  (divided by the group's own members for an `AVG`), so `MINIMIZE sum(sum(x * x) by (t.h))` is `sum(n_h * x * x)`
  over the groups' sizes `n_h`, a convex QP on both solvers.
- **Quadratic objectives**: `MINIMIZE SUM(POWER(linear, 2))` is convex QP on both solvers (HiGHS only when continuous
  and each square holds one decision, as in `POWER(x - a, 2)`; `POWER(x + y, 2)` needs Gurobi). `-POWER(...)` under
  `MAXIMIZE` is concave QP on both. `MAXIMIZE SUM(POWER(...))` is non-convex, Gurobi only. Integer variables with a
  quadratic objective (MIQP) need Gurobi. An objective may hold any number of squares
  (`SUM(POWER(x - a, 2)) + SUM(POWER(y - b, 2))`). A square with a data weight
  (`SUM(w * POWER(x, 2))`, `SUM(w * x * x)`) or a factor known only when the query runs
  (`(SELECT m) * SUM(POWER(x, 2))`) is Gurobi only, as `x * y` is, because its sign is not known before then; HiGHS
  refuses it at plan time. A constant factor works on both.
- **A square or product under `MIN`/`MAX`**, in the objective or a constraint (`MINIMIZE MAX(POWER(x - t, 2))`,
  `SUM(x) + MAX(POWER(x, 2)) <= 20`): Gurobi only ([problem_types.md](problem_types.md)).
- **Bilinear (`x * y`)**, in objectives and constraints: with one `BOOL` factor it is exact on both
  solvers, and the other factor needs a finite upper bound, written or inferred (§5). Otherwise it is non-convex,
  Gurobi only. Data coefficients work (`SUM(profit * b * x)`); products of three decisions are refused.

Tests: `test/decide/suites/language/objectives/test_produced_once.py`. Problem classes and solver support: [problem_types.md](problem_types.md).

## 5. Reducers

- **`SUM`** is the primary reducer. Data-only additive terms inside it (`SUM(x + cost)`, `SUM(q * (price + x))`) are
  evaluated over the same rows and moved to the bound.
- **`AVG(e)`** is `SUM(e)` divided by `n`, the number of values the reducer receives: its `by` group's kept rows that
  pass its own `when`, or the classes of its own `per`. In a constraint `AVG(e) op K` is `SUM(e) op K·n`.
- **`MIN` and `MAX`**. The *easy* direction (`MAX(e) <= K`, `MIN(e) >= K`) bounds each member directly; with no `when`
  and no filter, a member that is a lone decision is bounded in its column box, so `min(x) >= -5` makes `x` signed (§2).
  The *hard* direction is the opposite one, and `<>`: there the `MIN` or `MAX` is a helper decision (§6.4) held on the
  side the clause pushes it. `=` is both: its easy half bounds each member, its hard half reads the helper. In the
  objective, `MINIMIZE MAX` and `MAXIMIZE MIN` are the easy direction; `MAXIMIZE MAX` and `MINIMIZE MIN` are the hard
  one. On HiGHS a hard case needs every member bounded, written or inferred; the message names the variable and the
  construct that needs its bound (*"'x' has no finite bound, which MIN or MAX needs"*). Gurobi needs none.
- **A reducer's own filter**: `sum(when morning: x * hours) + sum(when evening: x * hours) <= 40` (§5.3).
- **A factor on a reducer** works for every reducer, on either side: `2 * SUM(x*p)`, `SUM(x*p) / 2`, `2 * MAX(x*v)`,
  `SUM(x) + 2 * MAX(x*v)`. A negative factor reverses the relation the reducer faces (`-2 * MAX(e) >= -8` is
  `MAX(e) <= 4`), and `-2 * max(e)` is `min(-2 * e)`.
  - In a **constraint** the factor may be any decision-free term: a literal, an uncorrelated subquery, a column or a
    correlated subquery. It is a tuple term: under `per`, each of its values in a class is a variant (§7.1), and a
    row-varying one gives the helper-decision shape (§6.4).
  - In the **objective** it must be one value over the kept rows; a row-varying one is refused (*"'weight' varies per row, which cannot scale a reducer in the objective"*).
  - A **`BOOL` decision** as the factor answers, in a constraint and in the objective: `b * sum(x) <= 4`,
    `MAXIMIZE b * sum(x)`. It also takes `-b` and data times `b` (`2 * b`); the reducer is a bare `SUM`, `AVG`, `MIN` or
    `MAX` (§6.4). An `INT` or `REAL` decision as the factor is refused, even a query-wide one (*"'s' is an INT decision, which cannot scale
    a reducer"*): `s * sum(x)` is written `sum(s * x)`, a bilinear term. In the objective `b` must be one instance over the kept rows, as a decision beside a
    reducer must.
  - A **data-only reducer** is a factor like any other data (`x * avg(cap) <= 8`, `sum(x) / sum(cap) <= 2`), on either
    side, with a `by`, under `<` and `<>`. In the objective one with no `by` is one value
    (`MAXIMIZE sum(x) * avg(v)`); one with a `by` varies per row, so it cannot scale a reducer there
    (*"'avg(v) by (g)' varies per row, which cannot scale a reducer in the objective"*).
- **`COUNT` counts rows, not chosen rows.** `count(e)` is the number of rows where `e` has a value, as in SQL, and
  `count(*)` the number of rows (D95). A decision has a value on every row, 0 included, so `count(pick)` counts the
  rows, chosen or not: over 10 rows `count(pick) <= 3` is infeasible. The number of chosen rows is `sum(pick)`. A row
  where `e` reads a NULL, or a keyed decision whose key is NULL there, is not counted.
- **Either side may carry the decision.** `5 >= x` and `x <= 5` are one constraint, and a reducer may sit on both
  sides (`SUM(x*v) <= SUM(y*v)`). A query-wide decision may be an additive term (`sum(ship) - max_shortfall <= cap`)
  or the bound; a per-row or keyed decision beside a reducer gives the helper-decision shape (§6.4).
- **The bound rule.** A side with no decision must give one value per generated constraint. With no `per`, a value
  that varies by row reduces to its tightest value within each `by` group of the kept rows (MIN for `<=`/`<`, MAX for
  `>=`/`>`) — a bare column as well as a subquery (`sum(ship) by (depotID) <= stock`, the paper's Figure 1). Under
  `per`, each value in a class is a variant of its own (§7.1), so a group bound by several takes the tightest the same
  way. `=` refuses a bound that genuinely varies, since two different numbers cannot both be *the* sum. `<>` keeps
  every value as its own exclusion.
- **`norm(e, p)`** is an L_p term with a user-supplied weight (`MINIMIZE SUM(cost*x) + 0.5 * norm(x - base, 1)`). It
  takes a `when`/`per` in front of its clause and a `by`, but no scope inside:

  | `p` | Means | Class |
  |---|---|---|
  | `1` | `SUM(ABS(e))` | LP |
  | `2` | `SUM(POWER(e, 2))` — squared L2 | convex QP |
  | `'inf'` | `MAX(ABS(e))` | LP |
  | `0[, M]` | exact count of rows where `|e| >= tolerance` | MILP |

  The L0 count is exact in every direction (cap, floor, `=`, `MAXIMIZE`). `M` is a bound on `|e|`, inferred from the
  bounds on `e` when omitted; `e` must have finite bounds. The tolerance is `1e-4`; a value forced strictly between 0
  and it is infeasible. A query with smaller numbers scales them: `norm(1000 * e, 0)`. Over data only, `norm(e, 0)` is
  a plain count of nonzero rows.
- **Other functions and operators over a decision** (`sqrt`, `exp`, `ln`, `floor`, `%`, `COALESCE`, …) are refused: the
  model has no reading for them. So are a division by a decision, a `POWER` whose exponent is not a whole number known
  before the query runs, and a `CASE` over a decision. Only `ABS` and `POWER` with a whole exponent wrap a decision, and
  a term of degree above 2 is refused (*"function 'sqrt' over a decision is not supported"*, *"a term of degree 3 is not
  supported"*). Each message points at the term. Any function,
  operator or `CASE` over data only is a per-row coefficient.

### 5.2 `by (Γ)` — which rows a reducer reads

```sql
sum(ship)                                                 -- by (): all kept rows
sum(ship) by (D.depotID)                                  -- rows of the current depot
sum(ship) by (D.depotID, S.dispatchDay + S.transitDays)   -- an expression in the key
```

- Applies to `SUM`, `AVG`, `MIN`, `MAX`, `COUNT` and `norm`, on either side, with or without a decision inside.
- `Γ` lists columns, relations and data expressions; never a decision. A key with one value everywhere (`by (1)`) is
  `by ()`.
- Reads every kept row whose `Γ` equals the current row's, including rows outside the current class (§6.1).
- A row whose `Γ` is NULL is in no group of it (D5): that reducer has no value there, and the NULL skips the instance;
  the clause's other reducers still read the row. A class whose rows read several `Γ` groups is one instance per group
  (§7.1).
- `by` belongs to the call right before it. A data-only reducer on the bound side reads its own groups:
  `count(*) by (g)` counts the current row's group.
- A factor holds the reducer's value: `-2 * max(e) by (g)` is `min(-2 * e) by (g)`.
- `max(x) by (g) > cap` is `>= cap + 1`; so a strict bound refuses a `MIN`/`MAX` whose value can be fractional.

Tests: `test/decide/suites/language/reducers/test_by.py`.

### 5.3 `when` and `per` inside a reducer — `agg([when c] [per K]: e)`

```sql
sum(when S.priority: ship)                          -- only priority rows
sum(per D: D.opening_cost * open)                   -- each D tuple once
sum(when S.priority per D: D.opening_cost * open)   -- filter, then each remaining tuple once
```

- **Order**: the rows `by` selects → the inner `when` → one value per variant of each class of the inner `per` (read
  at its first kept row) → the aggregate.
- **Inner `when`** filters this reducer only. A `when` in front of the clause applies first.
- **Inner `per K'`** hands the reducer one value per variant of each class (D71), so a tuple repeated by a join counts
  once while its body reads nothing that varies inside it. One that does is the **inner `per` trap**:
  `sum(per D: D.opening_cost + T.unit_cost * ship)` over a depot with two routes reads two values — the opening cost
  twice — because each route's `unit_cost` and per-row `ship` are a variant. `EXPLAIN ANALYZE` prints the count under
  the clause (§9): *"↳ sum(per D: ...): 3 values from 2 classes, one per distinct (T.unit_cost, ship) within a class"*.
- **Identity is the class, not the value**: two depots with equal cost are two terms (this is not `SUM(DISTINCT …)`).
- **`avg(per K': e)`** divides by the number of values the reducer reads. **`MIN`/`MAX`** are unaffected.
- **Several relations** (`sum(per D, T: e)`): the identity is the concatenation of their keys. Naming a relation
  removes its fan-out; an unnamed one keeps its fan-out. Naming every joined relation is a no-op. Order does not matter.
- **A reducer with no row in a group is NULL** (D68), so that group's constraint is skipped; the other reducers of
  the clause do not save it. Written in front, the condition leaves the same depots out:

```sql
per D.depotID: sum(when S.priority: ship) by (D.depotID) <= D.priorityCapacity    -- a depot with none: no constraint
when S.priority per D.depotID: sum(ship) by (D.depotID) <= D.priorityCapacity     -- the same depots get none
```

Tests: `test/decide/suites/language/reducers/test_inner_when_and_per.py`.

### 5.4 `per` and `by` are independent

| Written | Constraints | Each reducer reads |
|---|---|---|
| `ship <= 0.20 * sum(ship)` | one per row | all rows |
| `per (): sum(ship) <= networkCapacity` | one | all rows |
| `per D.depotID: reserve >= D.share * sum(S.demand)` | one per depot | all rows |
| `per D.depotID: sum(ship) by (D.depotID) <= D.capacity` | one per depot | that depot's rows |
| `ship <= D.maxShare * sum(ship) by (D.depotID)` | one per row | that row's depot |

### 5.5 Reducers inside reducers — the path rule

```sql
-- each depot's largest shipment, summed over the depots
sum(per D.depotID: max(ship) by (D.depotID)) <= 50
-- the running example (deck pp. 111-119): per depot, the regional sum of each customer's
-- largest shipment, plus 10% of the mode's demand
per t.id: sum(when t.p per t.cid: max(ship) by (t.cid)) by (t.rid) + 0.10 * sum(t.d) by (t.m) <= t.c
-- three levels
per t.g: sum(per t.h: max(per t.k: sum(x) by (t.g, t.h, t.k)) by (t.g, t.h)) by (t.g) <= t.cap
```

- **Any depth, any kind**: `SUM`, `AVG`, `MIN`, `MAX` and `COUNT` nest to any depth, with `when`, `per` and `by` at
  every level, on either side of a constraint and in the objective.
- **The path rule.** A nested reducer reads, at the row it stands for, the kept rows that every enclosing reducer's
  own `when` keeps and that agree with that row on every enclosing `by` key and on its own. In `sum(max(x) by (g)) by
  (h)` the inner maximum is one per `(h, g)` pair, not one per `g` across the `h` groups. Those keys together are the
  reducer's **path key**. A row whose path key holds a NULL is in no group (D5): the reducer has no value there.
- **Members.** An enclosing reducer receives one value per row it reads, or one per class and variant of its own
  `per` (§5.3, §7.1); `AVG` divides by the values it receives. A group of the path key that the inner `when` keeps no
  row of has no value, and the reducer around it skips that member (D68).
- **Over data alone** a nest is a value, computed innermost first on the bound side as any data reducer:
  `x <= avg(per t.h: max(t.v) by (t.g, t.h)) by (t.g)`. So is a reducer over data alone inside one over decisions,
  over its path: in `per t.g: sum(x - avg(t.v) by (t.h)) by (t.g) <= 0` each row reads the mean of its `(t.g, t.h)`
  group among the rows the path keeps; where that group has no value (a NULL key, a `when` that keeps none of its
  rows) the member is skipped, as any NULL a reducer reads. It is read as a coefficient, so what it reads must be
  finite (*"'t.v / 0.0' is NaN or infinite on some rows"*);
  on a bound, infinity is a value.
- **How it is solved.** Every reducer of a nest over decisions is a helper decision (§6.4) keyed by its path, one
  instance per path group, defined once per group, innermost first, and read by the reducers around it. A helper is
  pinned on the side its readers push it, through `SUM`, `AVG`, `MIN` and `MAX` levels -- a `MIN` or `MAX` does not
  decrease when a member grows, so it passes its push on --, and on both sides under `=`, `<>`, `abs`, a norm or a
  factor of unknown sign (D79). So the running example needs no bound on the shipments: each inner `MAX` is pushed
  down, and that alone holds it; and so does `MINIMIZE max(per t.rid: sum(per t.cid: max(ship) by (t.cid)) by (t.rid))`,
  an LP whatever bounds the shipments have. A bound written only at the root serves an inner `MIN`/`MAX` that needs
  one: in `per t.g: sum(max(x) by (t.g, t.h)) by (t.g) = 10`, with no other bound on `x`, the inner helper takes its
  bound from the outer one.
- **A square or product of decisions** inside a nest is defined first, where a constraint or a `MIN`/`MAX` of the
  objective reads it: a helper per row at least (or at most) its value, the way the clause pushes it, which needs a
  backend that states `MIN`/`MAX` natively when one reads it (Gurobi). Refused where a helper would have to hold it
  with no such definition (D80): a nest of sums in the objective neither read in place nor summed in the other order
  (§4) -- one under a `per` its inner `by` does not hold, an outer `AVG`, or a deeper nest.
- **Any function over a nested reducer** (deck p. 51): one read through anything but `+`, `-` and data factors --
  `abs`, a square, a product with a decision -- is its helper decision first, keyed by its path and pinned on both
  sides, so `per t.g: sum(abs(max(x) by (t.h) - 4)) by (t.g) <= 5` reads each `(t.g, t.h)` group's maximum; a square or
  product of decisions it then makes is a quadratic row (Gurobi).
- **Refused** (D80): `norm` inside a reducer and a reducer over decisions inside `norm`; a square in a nest the objective would have
  a helper hold (*"'q' squares or multiplies decisions inside nested reducers, which is not allowed"*).
- **A reducer over data alone scaling a decision** inside a reducer over decisions is a value of its path's group, a
  coefficient as any data is: `sum(avg(t.p) * x) <= 25` over p = 10, 30 is `20 (x1 + x2) <= 25`, and `x / max(t.v) by
  (t.h)` divides by each group's largest value. Outside every reducer over decisions it is a factor as §5 gives it. A
  factor on a reducer over decisions scales that reducer, not a reducer over data in its operand, which is a term of
  the operand's own scope: `2 * sum(x - avg(t.v) by (t.h)) by (t.g)` is linear, as `sum(2 * x - 2 * avg(t.v) by (t.h))
  by (t.g)` is.

Tests: `test/decide/suites/language/reducers/test_nested_reducers.py` (the fixtures, the deck's example 9 as written
among them, a grid of nests at depth 2 and 3, the bounds through a nest),
`suites/language/objectives/test_produced_once.py` (the objective).

### 5.6 Frame selectors — `at(...) over (...)`

A frame reads a value at another row of the anchor row's **timeline**: the rows that share its `within` key, ordered
by `S`.

```sql
at(F [else v]: e) over (S [asc | desc] [cyclic] [within K])
agg(from F1 to F2 [every d] [else v | all]: e) over (S [asc | desc] [cyclic] [within K])
F ::= first | last | [k] previous | [k] next
-- k and d are data read at the anchor row: 2, 1 + 1, t.lead_time

-- inventory carries over from the previous period of the same product
inventory = at(previous else 0: inventory) over (t.period within t.product) + produce - t.demand
-- deliveries from the contract's first day through two days ahead
sum(from first to 2 next: delivery) over (d.dayno within d.contract) <= 10
-- each part arrives its own lead time after it is ordered
arrived = at(t.lead_time previous else 0: ordered) over (t.period within t.part)
```

- **Defaults**: `asc`, not cyclic, `within ()` (one timeline over the rows), `k` = 1, `every 1`, no `else`. A message
  names a frame without them: `sum(from 1 previous to 1 next every 1: x) over (t.period asc within ())` is
  `sum(from previous to next: x) over (t.period)`.
- **Positions** count peers (rows with equal `S`), not distances: `first` and `last` are the timeline's ends,
  `k previous` / `k next` the k-th peer before or after the anchor's. A range takes every `d`-th position from `F1` to
  `F2`, inclusive. `cyclic` wraps a position around the timeline (D76).
- **`k` and `d`** are whole-numbered data of the anchor row (D77): a constant, a column, an expression over them, not
  a decision or a reducer. `0 previous` is the anchor's own position, and `-1 previous` is `next`. Where `k` or `d` is
  NULL the anchor names no position, so the frame has no value there and its `else` stands in for none. A `d` below 1
  is an error. A column named like a frame's words still reads as one (`at(next next: x)`).
- **The parts**: `agg` is `sum`, `avg`, `min`, `max` or `count`. `S` takes data and no reducer, and orders peers as `ORDER BY` does (D74); `K` lists columns and relations, as a
  `per` key does, and a row whose written `within` column is NULL is in no timeline (D5, D75). `e` is read at the
  selected row, `v` at the anchor row; `v` is a number (`else true`, `else 0.5`, `else c` all are), and keeps its own
  type.
- **A frame's payload is linear**: it and the fallback square or multiply no decision, and take no `abs` of one. A
  data factor on a frame over decisions is linear: `t.w * at(previous: x) over (t.period)`. A decision times a frame
  over decisions, or a frame over decisions squared, is a quadratic term (deck p. 51): the frame is the range of its
  one position first, a helper per position, so `y * at(previous: x) over (t.period) <= 4` is a bilinear row and
  `sum(power(x - at(previous else 0: x) over (t.period), 2))` a square of the objective (Gurobi).
- **A missing position** (before the first row, after the last): `else v` supplies `v` -- a range reads it once per
  missing position; `all` makes the whole range select nothing; otherwise a range keeps the positions that exist. A
  point frame that selects nothing, a NULL read at its selected row and a NULL fallback are no value (D84), and so is a
  range that reads nothing -- a reversed one (`from next to previous`), `all` meeting a missing position, or every
  position missing with no `else`, `count` too (deck p. 50) -- and a frame at a row in no timeline, whatever its `else`
  (D75): its comparison skips that instance, a reducer drops that member, and an objective term holding it is dropped. A
  frame over data is a NULL there, which a function may consume as SQL does: `x <= coalesce(at(previous: t.d) over
  (t.period), 1)` reads 1 at the first period (deck p. 56).
- **A range** reads one value per position it visits, as a point does (D73), and reduces them as SQL's aggregate does: a
  NULL among them is skipped, `count` counts the rest and reads 0 where every value is NULL, and a cyclic range keeps
  every repeated visit (D76; on three positions, `from 4 previous to 4 next` reads nine). Over data it is one value per
  anchor of the reducer's own type (`max` of a DATE is a DATE). Over decisions it is a helper decision per window (D78)
  -- the range several anchors share: one per timeline when neither end depends on the anchor, one per position
  otherwise -- defined once, so `x <= sum(from first to last: x) over (t.period)` over n rows is one definition of n
  terms. `count` over decisions is a value, as `count(x)` is (§5). The values a frame's
  ranges read are listed in memory, which DuckDB's `memory_limit` bounds (§11, D99)
- **One row per position** (D73): the rows of a position a frame reads -- a point's selected one, each one a range
  visits -- must hold one signature of the payload, as the deck's frame container holds one per position (p. 110):
  each column it reads by value, each decision by instance, whatever its coefficient. So `at(previous: t.a + t.b)`
  over rows (1, 2) and (2, 1) at one position is two, though both read 3, and so is `t.w * x` over two rows with `t.w
  = 0`; a NULL and a value are two, whichever row comes first. Else
  *"the frame finds 2 rows at t.product = 'A', t.period = 1"*, at the frame.
- **Under `per K`** (D75): each class of `K` lies in one timeline of every frame its body reads directly, else an
  error naming the class and the timelines. A frame is a field of the clause's signature by its keys (D82, deck p.
  99), as a reducer is by its `by` key: its timeline, the anchor's position there when it reads relative to the
  anchor, and its fallback where the anchor reaches it -- not the value it reads. So `per t.product: x <=
  at(previous: t.v) over (t.period within t.product)` is one instance per period of a product but its first, and
  `sum(per t.product: at(previous: y) over (...))` reads a product's one `y` once per period it is read from.
- **Inside a reducer over decisions** (D87) a frame that selects nothing drops its member, decisions and all: the
  reducer's NULL test of the frame keeps the member out (D84), so `sum(at(previous: x) over (t.period within
  t.product)) by (t.product)` reads each product's periods but its first, and an AVG divides by the members left. A
  reducer left with no member is NULL (D68): its comparison skips that instance, a reducer around it drops the member
  reading it -- as it does a nested reducer whose `when` keeps no row --, and an objective term holding it is dropped.
  A frame over decisions in a `MIN`/`MAX` of several terms (`max(at(first: x) over (...)) + sum(x) <= 20`) is read at
  its selected row too. A row a rewrite adds for a construct in a member -- an `abs`'s rows, an L0 count's
  rows -- defines a helper and is no instance of its clause: it stays where the clause's instance is skipped
  (D88), so `sum(abs(x - 3)) + at(previous: x) over (t.period) <= 4` keeps `abs(x1 - 3)` in the sum the other
  periods read. The helper has no value where what it reads has none, so `sum(abs(x - max(at(previous: x) over
  (t.period within t.product)) by (t.product)))` drops the member of a product with one period, whose inner `max`
  has no member.
- **On the bound of a clause over groups** a frame that reads more than one value in a group bounds the group's
  instance by its tightest one among the anchors where it has one (D85): `sum(x) by (t.g) <= at(previous: t.cap)
  over (t.period within t.g)` is the least previous cap of each group, `>=` the greatest, `=` its one value (two are
  an error, as for a column); a group none of whose anchors reads a value has no instance.
- **The objective** is produced once, `per ()` (D72, D75): a root frame whose kept rows span two timelines is the
  `per ()` error above (*"the objective (per ()) does not determine the timeline t.product: its rows span t.product = 'A', 'B'"*), whatever the timelines read; one read from more
  than one position or fallback of one timeline is an error saying the objective would be produced more than once.
- **Refused** (D80): a frame in a `when`, a `per`, a `by`, a `within` or an order key; a reducer or another frame
  inside a frame's payload or fallback. A frame over data is a coefficient read
  at another row: `x * at(previous: t.v) over (...)`, `x / at(previous else 1: t.w) over (...)`, and a data factor on
  a frame over decisions are linear.

**Status.** Points and ranges are formulated, over data or decisions, in constraints and the objective, inside a
reducer over decisions too, under `abs`, `norm` and a `MIN`/`MAX` of several terms: a point reads a decision at the
selected row's own column, with no helper decision; a range over decisions is its helper per window
([roadmap.md](roadmap.md)). A reducer over data whose argument reads a frame, on a bound or inside a reducer over
decisions, is computed once the frames are, over the rows its path keeps, each class of its own `per` once per
signature (the frame by its keys, D82): `sum(per t.product: at(first: t.v) over (t.period within t.product))` reads
each product's first value once. Not supported ([errors.md](errors.md#2-bind-time)): an `else` that reads
a decision while the payload reads none; an AVG range under `<>`, which is fractional (*"'<>' compares 'avg(from first to last:
x) over (t.period)', which can take fractional values"*).

Tests: `test/decidb/test_frame_parser.test` (answers, parse and bind errors, ordinary SQL windows unchanged),
`test/decide/suites/language/frames/test_frames.py` (`TestSyntax`; `TestPoint` and `TestRange`: every frame fixture of
`suites/language/cases.py`, every pair of ends under both steps, each policy, open and cyclic, judged by the oracle; the
deck's examples 1, 3, 4 and 5 and the clauses of pp. 50, 52 and 53 as written, 2 and 6 with a decision added to their
bound (the deck writes them over data alone, which a clause refuses), and the DeQL comparison with its declarations
adapted; shapes and errors), `test/decide/suites/language/frames/test_composition.py` (members dropped, under `abs` and
`norm`, the objective, a `MIN`/`MAX` beside a `SUM`, both solvers),
`test/decide/suites/diagnose/test_variants_nests_and_frames.py` (DIAGNOSE and EXPLAIN over variants, nests and frames),
`test/common/test_decidb_plan_serialization.cpp` (a placed point and range round-trip).

## 6. Scoped constraints — `[when c] [per K]: C`

```sql
SUCH THAT
    when S.priority: ship >= 1 AND
    per D.depotID: sum(ship) by (D.depotID) <= D.capacity AND
    per (): sum(when S.priority per D: D.opening_cost * open) <= 50
```

`when` comes before `per`, and the colon is required when either is present. The same form scopes the objective and a
reducer's argument. Tests: `suites/language/scopes/test_scoped_constraints.py`,
`suites/language/scopes/test_combinations.py`, `suites/language/scopes/test_bare_clauses.py`.

### 6.1 Evaluation

1. **Filter.** Keep the rows where `c` is true.
2. **Generate.** Split the kept rows into classes by `K`; the body is produced once per variant of each class: once
   per distinct value of its tuple terms, its decisions' instances and its reducers' `Γ` (§7.1).
3. **Aggregate.** A reducer `agg(...) by (Γ)` reads all kept rows whose `Γ` equals the variant's, not only the
   class's own rows.

```sql
--   shipment  depot  region  ship  capacity
--   S1        D1     North   x1    100
--   S2        D1     North   x2    100
--   S3        D2     North   x3     80
--   S4        D3     South   x4     50
per D.depotID: sum(ship) by (D.region) <= D.capacity
--   D1: x1 + x2 + x3 <= 100    D2: x1 + x2 + x3 <= 80    D3: x4 <= 50
```

### 6.2 `per K` — how many constraints

- `per K:` makes one constraint per class among the kept rows, and classes the clause reads alike share one; no `per`
  (or `per row:`) one per kept row, or one per distinct signature when the body reads no per-row decision; `per ():`
  exactly one (§7.1).
- **One scope, one constraint**: in `per g: A AND B` only `A` is scoped.
- Key elements are columns and relations, as in §2.3. Several columns are written without parentheses (`per a, b:`).
- **A NULL key is no class** (D5): a row whose written `per` column is NULL gets no constraint from the clause. A
  relation's columns compare NULL as a value. A row in no class of a `per` key is read by nothing below the `per`, a
  reducer, a frame or a helper included, so an error in its values raises nothing (D81).
- **A key groups under its collation** (D69), as `GROUP BY` does: over a `COLLATE NOCASE` column, 'a' and 'A' are one
  class, one `by` group and one keyed decision, and a message names the group by its least spelling ('A'). Plain text
  compares case-sensitively.
- **`per` does not group reducers** (D6): `per g: sum(x) <= 10` bounds the total over all kept rows, once per `g`
  (identical rows collapse to one). Write `per g: sum(x) by (g) <= 10` for each group's own total.
- **A class is one instance per variant** (§7.1). So `sum(x) <= cap` takes the tightest `cap` (the bound rule, §5),
  and under `per g:` the same clause bounds the total once per distinct `cap` of each class, which is the tightest
  again.

### 6.3 `when c` — which rows

- The condition is any boolean over data, ended by `per` or `:`; an `and` before that end belongs to it, so no
  parentheses are needed. It may not mention a decision, a reducer or a window function.
- NULL counts as false.
- **Filtering comes first**: classes form from kept rows only, and every reducer in the body reads kept rows only.
- **Nothing fails on a dropped row**: a NULL there is no error, and an expression that would fail there
  (`ln(0)`, a bad cast) raises no error — in the clause, its keys, bounds, checks, or rows a rewrite adds. The
  parts of an `and`/`or` are read left to right, each only on rows the earlier parts leave undecided, so
  `when s <> '' and CAST(s AS INT) > 3:` raises nothing on an empty text.
- Dropped rows keep their decisions; the clause just does not constrain them.
- **A `when` that keeps no row yields no constraint** (D68). An input with no rows at all gives an empty result.

### 6.4 How a clause becomes model rows

Tuple terms and reducers mix freely on either side. Each comparison takes one of three shapes:

- **Rows** — no reducer on the decision side: one model row per variant of each class, from its first kept row.
- **Grouped** — decision reducers sharing one `by` key, under whole-query factors, beside terms that are one value per
  group (query-wide, or keyed by the `by` key and held by it: a decision declared on the key, data that is one of the
  key's own columns): one model row per `by` group that a class reaches, under the group's tightest bound (`=`
  refuses differing bounds; `<>` excludes each). A term beside the reducers counts once in its group's row. A `MIN`
  or `MAX` in such a row, in the objective, or in any other shape is a helper decision (below); `SUM` and `AVG` stay in
  the row. Data the key does not hold may take several values in a class, each a variant (§7.1), so beside a reducer
  it takes the helper-decision shape.
- **Helper decision** — anything else: a term beside a reducer that varies within a group (`ship <= 0.20 * sum(ship)`,
  a decision keyed by another key), a row-varying factor, reducers with different `by`
  keys, a reducer inside another expression (`abs(sum(ship) by (g) - 40) <= 5`). Each reducer becomes a **helper
  decision** with one instance per `by` group, defined once (it holds its members' `SUM` or `AVG` on the side the
  clause pushes it, or their `MIN` or `MAX`), and the clause is one row per class.
  Example 1 costs N rows of two entries plus one definition row,
  not N rows of N entries. A `SUM` or `AVG` helper whose one reading row holds each instance once is written into
  that row and has no column (D89): a group's sum read by a clause `per` that group
  (`per D.depotID: sum(ship) by (D.depotID) <= D.capacity * open`), a sum the objective alone reads, and a range
  frame's window read by its anchor alone. Where one clause reads a sum in rows only the data can count, the data
  settles each group: a group one row reads is written into that row, and a group several rows read keeps its column.
  Example 5's depot sums keep their columns where a depot has several shipments, which read it a row apiece, and a
  depot of one shipment has none. The `SUM` and `AVG` reducers of a nest are written in
  whatever that costs, as the deck flattens them: each region's sum, whatever its size, into every row that reads it
  (deck pp. 115, 119).
  So is a nested reducer written into the one around it; a
  `MIN`/`MAX` group of one member is that member, written in group by group (deck p. 112); and a group with no member
  has no column. Clauses holding the same reducer over the same rows share one helper and one definition,
  which belongs to none of them: a `DIAGNOSE` that drops one leaves the definition the others read. The helper is whole-numbered when the reducer's value is, so `<`, `>`, `<>` follow §3. A
  product or square of decisions inside such a reducer is defined per row first, so `sum(power(x, 2)) + gcap * s <= 30`
  answers on Gurobi and is refused on HiGHS, which has no quadratic constraints (§3.1). A `BOOL` factor on a reducer
  (`b * sum(x)`) leaves the product `b * helper`, which stays exact as any `BOOL` product does (§4).

`EXPLAIN` names a helper by its reducer; `DIAGNOSE` names the clause and never a definition row. Tests:
`test/decide/suites/pipeline/s05_optimizer/test_value_rewrite.py`,
`test/decide/suites/pipeline/s06_formulation/test_helper_inlining.py` (a helper written in or kept, model sizes pinned)
and `test/common/test_decidb_helper_inlining.cpp`.

### 6.5 Deck examples 1–8

From the language proposal ([`context/reference/New_syntax.pdf`](../../reference/New_syntax.pdf), pp. 17–24). All run as written and fully
explicit, over `FROM Shipment S JOIN Depot D USING (depotID)` with `DECIDE ship INT, per D.depotID: reserve REAL`:

| # | As written | Constraints | Reducer reads | A variant per distinct |
|---|---|---|---|---|
| 1 | `ship <= 0.20 * sum(ship)` | one per shipment | all rows | — |
| 2 | `per (): sum(ship) <= networkCapacity` | one per value | all rows | `networkCapacity` |
| 3 | `per D.depotID: reserve >= D.networkReserveShare * sum(S.demand)` | one per depot | all rows | the share |
| 4 | `per D.depotID: sum(ship) by (D.depotID) <= D.capacity` | one per depot | the depot's rows | `D.capacity` |
| 5 | `ship <= D.maxShipmentShare * sum(ship) by (D.depotID)` | one per shipment | its depot's rows | — |
| 6 | `per D.depotID: reserve >= 0.10 * sum(S.demand) by (D.region) + 0.02 * sum(S.demand) by (D.country)` | one per depot | region; country | region, country |
| 7 | `per D.depotID: sum(when S.priority: ship) by (D.depotID) <= D.priorityCapacity` | one per depot | its priority rows | `D.priorityCapacity` |
| 8 | `per S.shipmentID: ship <= 0.25 * sum(ship) by (D.depotID, S.dispatchDay + S.transitDays)` | one per shipment | same depot and arrival day | the key |

Example 7 has no constraint for a depot with no priority shipment (§5.3). Example 9 (nested reducers) is in §5.5.
Tests: `test/decide/suites/language/scopes/test_deck_examples.py`.

## 7. Variants, NULL and empty sets

### 7.1 Variant signatures

A `per` key splits the kept rows into classes, and each class is generated once per **variant** (D70, deck pp.
34–40): once per distinct combination of what the body reads once per class — its **signature**:

- every **column** the data outside reducers reads, by value, the bound and any factor on a reducer included (D83, deck
  pp. 81, 110): `per g: x <= a + b` over rows with `(a, b)` = `(1, 2)` and `(2, 1)` is two variants, although both
  bounds are 3, and so are `x - a <= b` and `x <= a + sum(y) + b`. A literal or a query-wide value is no field;
- every **frame**, by its keys: its timeline, and the anchor's position there when it reads relative to it (D82,
  §5.6), and by the columns its offsets and its stride read (D77);
- every **decision** outside reducers, by instance: a per-row decision splits the class into its rows, a keyed one into
  its classes, and a `per ()` decision splits nothing;
- every reducer's **`by` key**, by value: each group a class reads is a variant.

Each variant is generated at its first kept row, which stands for the variant's rows: they agree on everything the
body reads. An inner `per` key hands its reducer one value per variant of each of its classes the same way (D71, §5.3).

- **Where the key fixes every one of them**, each class has one variant and the model is one constraint per class
  (deck p. 39). A value the key's own columns hold (one of them, or a function of them), a decision keyed on them and a
  `by` key inside the key never split a class.
- **`per row`**, or no `per`, whose body reads no per-row decision has one instance per distinct signature, as `per ()`
  has: a query-wide or keyed decision is one value on the rows of its instance. `sum(a*x) + sum(b*x) by (g) <=
  (SELECT 40)` is one model row per `g`, and `s + u <= t.c` over query-wide `s` and `u` one per distinct `c`. A body
  that reads a per-row decision keeps one row per kept row.
- **`per K`** makes one instance per class, and classes whose rows agree on everything the clause reads share it, so
  the model states each distinct constraint once: `per t.g: s + u <= t.b` over three classes with one `b` is one row.
  A clause that reads a field its key holds (`per t.g: s + u <= length(t.g)`) or a frame keeps one row per class.
- **A `per` inside a reducer** keeps one value per class: the values keep their multiplicity, and only a constraint
  merges.
- **NULL** is one value of a field. The variant that reads a NULL bound or coefficient skips its instance (§3).
- **The objective is produced once** (§4, D72): its one class must hold one variant, else the query stops (§7.3).

```sql
-- one constraint per depot: every depot has one region
per D.depotID: sum(ship) by (D.region) <= 500

-- a depot with shipments in two S.region values: one constraint per region it ships to
per D.depotID: sum(ship) by (S.region) <= 500

-- ship is per row: one constraint per row of the depot
per D.depotID: ship <= 10

-- one constraint per value of networkCapacity: the smallest binds
per (): sum(ship) <= networkCapacity
```

`EXPLAIN ANALYZE` prints, under a clause whose classes held more than one variant, how many instances they made (§9):
*"↳ per t.g: 2 constraints from 1 class, one per distinct (t.a) within a class"*. It prints no such line for a clause
with no `per` whose instances merged. A plain `EXPLAIN` reads no data, so it cannot count them. Tests:
`test/decide/suites/language/variants_null_empty/test_variant_signatures.py`,
`suites/language/variants_null_empty/test_variant_instances.py` (the deck's pp. 26, 27 and 34-36 as written among its
fixtures), `suites/language/variants_null_empty/test_variant_bounds_both_paths.py` and the scope grid
(`suites/language/scopes/test_combinations.py`).

### 7.2 NULL and empty sets

| Situation | Outcome |
|---|---|
| NULL in a declaration's, constraint's or `by` key column | no class or group of that key (D5); a relation's columns compare NULL as a value |
| a row in no class of a `per` key | read by nothing below the `per`: no reducer, frame or helper reads it, and an error in its values raises nothing (D81) |
| a keyed decision on a NULL-key row | no decision: the row shows NULL, a reducer skips it, an unreduced use skips the instance |
| NULL `when` condition | row dropped |
| NULL in a reducer's summand | the row is skipped, as in SQL; AVG divides by the rows kept (§3) |
| NULL bound, unreduced coefficient or factor on an aggregate | the instance is skipped (§3) |
| NULL, or a value that has none, inside `abs`, a square or a Boolean product (`abs(x - t.d)`) | the expression has no value there either (D88): unreduced, the instance is skipped; in a reducer, the member is dropped |
| NULL in an objective term | the term is dropped (§3) |
| NULL or NaN written in the query beside a decision; NaN in data; an infinite coefficient | error (§3) |
| a `when` keeps no row | no constraint (D68) |
| a key value has no kept row | no class, no constraint |
| a reducer reads no row of a group (its own `when`, NULL data, an absent decision) | the reducer is NULL: that group's instance is skipped (D68) |
| an objective reducer reads no row | the term is dropped (D68) |
| `count` over no rows | 0, as in SQL |
| the input has no rows | empty result |

### 7.3 Data checks

Run before solving, on every run, also under `DIAGNOSE`:

| Check | Message |
|---|---|
| The objective is produced once (§4, D72) | `'D.capacity' takes more than one value over the kept rows (20, 40), so the objective would be produced more than once` · for a decision: `the decision 'ship' (declared per row) has more than one instance over the kept rows, so the objective would be produced more than once` · for a `by` key: `'D.region' in by (D.region) takes more than one value over the kept rows ('East', 'West'), so the objective would be produced more than once` |

The message states the cause and stops; its caret is on the field, the key element, the declaration or the frame that
differs. The phrase `would be produced more than once` is fixed; names and values come from the query and the data, the least
and the greatest value as `ORDER BY` places them (NULL last), so the message does not depend on row order. A frame's two
positions read first and last in the frame's own order. Over a join a column is named with its relation.

### 7.4 What the data left of a clause

An instance with no value is skipped (§7.2), which can leave a clause constraining nothing, or the objective 0, with
no error. The query is still answered as written, and DeciDB says so (D90, D96):

- **Instances skipped for missing data** are counted in one line on stderr, whatever the number of clauses: *"DECIDE
  warning: 3 constraint instances are skipped because data they read is missing (NULL): 1 in 'x <= cap', 2 in 'w * x
  <= lo'."* A NULL that puts a row out of a constraint is often a gap in the data, and the row's decision is then
  free of the limit. Missing is a NULL the data holds: in a bound or a coefficient, in a key (`by`, `within`, `per`,
  or a keyed decision's own), in a frame's offset or stride, or in every term of a reducer. What the query itself
  leaves out is not counted: a position past the end of a timeline, a range in reverse order, a reducer whose `when`
  keeps no row. A group in which some row has a limit keeps the tightest, so a NULL beside it skips nothing. To keep a
  row's limit out on purpose without the line, write the condition (`when cap IS NOT NULL: x <= cap`).
- **A clause left with no instance** -- each it held has no value -- is one line on stderr: *"DECIDE warning: 'x <=
  at(5 previous: x) over (t.period within t.product)' constrains nothing: each of its 6 instances has no value, so
  each is skipped."* An instance is a kept row, or in the aggregate shape a group of the kept rows, whether or not a
  reducer reads a row of it. A clause whose `when` keeps no row, or whose `per` key is NULL on every row, holds no
  instance to skip, and says nothing.
- **An objective that is 0 whatever the decisions** -- each term has no value or a zero factor on every row -- is
  one line too: *"DECIDE warning: the objective is 0 whatever the decisions: each of its terms has no value or a zero
  factor on every row, so any feasible answer is optimal."*
- **EXPLAIN ANALYZE** counts, under a clause, the instances it skipped (`↳ 3 of 6 instances have no value and are
  skipped, 2 for missing data`), and under the objective the line above (`↳ is 0 whatever the decisions ...`).

A query answered by direct solve (§10) prints the first line, with the same count, and neither of the other two, nor
the large-number warning (§3).

## 8. `DIAGNOSE`

`DIAGNOSE` prefixes a `SELECT` that carries a `DECIDE` clause. It runs the query and reports on the run instead of
returning rows, as `EXPLAIN ANALYZE` does for an ordinary query. **It is the only thing that starts the diagnostics
engine**, so a query without it never pays for a diagnostic solve. Without the prefix a failed query states its outcome
and stops: *"the DECIDE query is infeasible"*. Where no solver on the installation can run the model (a quadratic limit
with no Gurobi licence), `DIAGNOSE` is refused as the plain query is (*"... is not supported on this installation"*).

```sql
DIAGNOSE SELECT id, x FROM t DECIDE x INT SUCH THAT x <= 5 AND x >= 8 MAXIMIZE SUM(x);
SELECT clause, repair FROM (DIAGNOSE SELECT ...) WHERE kind = 'change literal';
```

### 8.1 What it returns

A relation, one row per finding.

| column | type | holds |
|---|---|---|
| `outcome` | VARCHAR | `feasible`, `infeasible`, `unbounded`, or `infeasible or unbounded` when the solver could not tell which |
| `clause` | VARCHAR | the rule to change, as written (echo style, §9), or the declaration of a decision nothing bounds |
| `repair` | VARCHAR | the rule after the edit, or the rule to add; NULL for a rule to remove |
| `kind` | VARCHAR | what the edit is (below) |
| `applies_to` | VARCHAR | the instances the edit changes (below) |
| `objective` | DOUBLE | on the last row of an infeasible diagnosis: the objective once every edit applies |

An edit's number is in its repair: `x <= 5` repaired to `x <= 12` is a loosening by 7, and `x >= hi` repaired to
`x >= hi - 4` lowers every row's bound by 4.

| `kind` | the edit |
|---|---|
| `change literal` | retype a number the query writes: `x <= 5` becomes `x <= 15` |
| `add offset` | add an offset to a bound that is not a plain number, because it reads data or holds a decision: `x >= hi` becomes `x >= hi - 4`, `ship <= capacity * open` becomes `ship <= capacity * open + 25` |
| `remove rule` | delete the rule: a `<>`, an `IN` or a constraint holding `norm(e, 0)` can only be removed, so `repair` is NULL |
| `add bound` | bound a decision that grows (or falls) without limit: `repair` is `x <= <cap>` (`x >= <floor>`), and the value is yours to choose |

A range (`x BETWEEN lo AND hi`, or an `=` the repair spells as one) is one edit that moves one end or both. It is an
`add offset` when any end it moves is not a plain number, and a `change literal` when every end it moves is. A bound
no value can reach (`SUM(x) >= inf`) is a `change literal` whose repair leaves the number to you:
`SUM(x) >= <bound>`.

**`applies_to`.** By default a rule is edited as a whole, so `applies_to` is `all`. Under
`SET diagnose_detail = 'full'` a rule reports once per instance that needs the edit, each
with its own amount:

- a `per K:` rule once per class of `K`, named by its key value: `D1`; a composite key's values in parentheses,
  `(D1, R2)`; a NULL value as `NULL`;
- a reducer rule with no `per` key once per `by` group, named by the group's key value (`all` with no `by`);
- a row-wise rule once per kept row, counted from 1 as `row_number()` counts: `2`. A bound read from data is quoted as
  written with that row's offset (`x >= hi` becomes `x >= hi - 4` with `applies_to` `1`);
- a `per ()` rule once, `all`.

A variant (§7.1) is named by its class's value, then its own values (`(a, 2)`), then the row it reads where two
variants of a class differ only by that (`(a, -2, 1)`).

An unbounded decision's `applies_to` lists the instances that run away: `all` when every one does, else a keyed
decision's key values (`T1, T3`) or a decision per row's rows counted from 1 (`1, 2`).

A key value prints bare, as a CSV writer prints a field, unless its bare text would be misread: a value that is empty,
has surrounding spaces, holds a comma, a parenthesis or a quote, or reads as `all` or `NULL` prints as SQL writes it
(`'a, b', z`; `''`; `'NULL'`). A key that names a whole table (`per n:`) lists every column of each row, since only the
whole row names it; write the key column you mean (`per n.n_name:`) for a short list.

**The last row.** An infeasible diagnosis of a query with an objective ends with one row that holds only `outcome`
and `objective`: the optimum once every edit applies. It is `inf` (or `-inf`) when the edited query is unbounded. A
query with no objective, and a bound no value can reach, have no last row. An unbounded diagnosis has none.

**One row, `outcome` only.** A query that solves returns one row, `outcome = 'feasible'`, everything else NULL. So does
a failure `DIAGNOSE` cannot trace to a rule you wrote: a conflict no loosening of the written rules resolves, a repair
the solver cannot finish working out, and an unbounded query whose runaway sits inside a non-linear term (a square, a
product) or only in DeciDB's own helper decisions. That row carries the failure's outcome.

### 8.2 Restrictions

- The inner query must hold exactly one `DECIDE` in its bound plan; one relation must describe one solve.
- No options (`DIAGNOSE (VERBOSE)` does not exist).
- A query that fails before solving (syntax, binding, a model class the solver refuses, a data check) still raises.

### 8.3 A slow solve is not a diagnosis

Hitting the time limit or pressing Ctrl-C happens with or without the prefix. The query prints a checkpoint report,
then: at a terminal it offers to keep solving (Enter continues, `s` stops with the best so far); elsewhere it errors;
after Ctrl-C it returns the best solution found, marked not proven best.

Two settings (§11) decide how long a solve may take: `decide_time_limit`, and `decide_optimality_gap`, which accepts
an answer close to the best and can finish a hard integer model sooner.

### 8.4 A worked example

The paper's Figures 10 and 11. Depots open at a cost, routes ship from them, and each critical region needs its demand
met:

```sql
DIAGNOSE
SELECT routeID, depotID, regionID, open, ship
DECIDE per depotID: open BOOL, per routeID: ship INT
FROM (VALUES ('D1', 800, 12000), ('D2', 500, 8000)) Depots(depotID, stock, opening_cost)
JOIN (VALUES ('T1', 'D1', 'R1', 500, 4), ('T2', 'D1', 'R2', 250, 6), ('T3', 'D2', 'R2', 300, 3))
    Routes(routeID, depotID, regionID, capacity, unit_cost) USING (depotID)
JOIN (VALUES ('R1', 450, 'critical'), ('R2', 600, 'critical')) Regions(regionID, demand, priority) USING (regionID)
SUCH THAT ship BETWEEN 0 AND capacity * open
    AND per depotID: sum(ship) by (depotID) <= stock
    AND when priority = 'critical' per regionID: sum(ship) by (regionID) >= demand
MINIMIZE sum(unit_cost * ship) + sum(per depotID: opening_cost * open);
```

R2 needs 600, and its routes T2 and T3 carry at most 250 + 300. Raising each route's capacity by 25 is the least
change. The bound reads data and a decision, so the edit is an offset, and it applies to every route. The last row is
the cost once the edit applies:

```
┌────────────┬────────────────────────────────────┬─────────────────────────────────────────┬────────────┬────────────┬───────────┐
│  outcome   │               clause               │                  repair                 │    kind    │ applies_to │ objective │
├────────────┼────────────────────────────────────┼─────────────────────────────────────────┼────────────┼────────────┼───────────┤
│ infeasible │ ship BETWEEN 0 AND capacity * open │ ship BETWEEN 0 AND capacity * open + 25 │ add offset │ all        │ NULL      │
│ infeasible │ NULL                               │ NULL                                    │ NULL       │ NULL       │ 24425.0   │
└────────────┴────────────────────────────────────┴─────────────────────────────────────────┴────────────┴────────────┴───────────┘
```

Figure 11 drops every limit on `ship`, keeps the regions' demands and maximizes what is shipped:

```sql
DIAGNOSE
SELECT routeID, regionID, ship DECIDE per routeID: ship INT
FROM (VALUES ('T1', 'D1', 'R1', 500, 4), ('T2', 'D1', 'R2', 250, 6), ('T3', 'D2', 'R2', 300, 3))
    Routes(routeID, depotID, regionID, capacity, unit_cost)
JOIN (VALUES ('R1', 450, 'critical'), ('R2', 600, 'critical')) Regions(regionID, demand, priority) USING (regionID)
SUCH THAT when priority = 'critical' per regionID: sum(ship) by (regionID) >= demand
MAXIMIZE sum(ship);
```

Nothing caps `ship` on any route, so one row asks for a cap on all of them:

```
┌───────────┬────────────────────────┬────────────────────────────┬───────────┬────────────┬───────────┐
│  outcome  │         clause         │           repair           │    kind   │ applies_to │ objective │
├───────────┼────────────────────────┼────────────────────────────┼───────────┼────────────┼───────────┤
│ unbounded │ per routeID: ship INT  │ per routeID: ship <= <cap> │ add bound │ all        │ NULL      │
└───────────┴────────────────────────┴────────────────────────────┴───────────┴────────────┴───────────┘
```

With `AND when routeID = 'T2': ship <= 5` in the query, T2 has a cap and the row applies to `T1, T3`. Tests:
`suites/workloads/test_paper_queries.py`,
`suites/diagnose/test_written_clause.py::test_figure_10_keeps_its_repair`,
`suites/diagnose/test_unbounded_variables.py::TestUnboundedKeyedDecision`.

How the engine works: [diagnose.md](diagnose.md) and `../diagnostics/`.

## 9. `EXPLAIN`

`EXPLAIN`, `EXPLAIN ANALYZE` and `EXPLAIN (FORMAT JSON)` work on a DECIDE query. The DECIDE node lists the declared
variables, the objective and the constraints. Each clause leads with the SQL as written; indented lines follow only
when the model differs: `≡` for the canonical form, `↳` for what each rewrite made of it
(`abs(ship - 20) becomes a helper decision`, `sum(ship) by (D.region) becomes a helper decision per group`) and
the rows the solver receives. A helper prints as the expression it stands for, never an internal name; the bound
of a `norm(e, 0)` derived from data prints as `M`. `EXPLAIN` plans without solving; `EXPLAIN ANALYZE` solves and adds
actual rows and timing, and under a clause what the data made of it: a `↳` line counting the variants of its classes
(§7.1, D71), one counting the instances it skipped for having no value, and how many of them for missing data (§7.4), and one for a helper the data
settled: a `MIN` or `MAX` group of one member, or a `SUM` or `AVG` group one row reads, is written where it is read. A `SUM` or `AVG` written where it is read says so in
a plain `EXPLAIN` too (`↳ sum(t.w * x) by (t.product) is written where it is read, with no helper decision`; §6.4,
D89), in place of the line saying it becomes a helper decision.

**Echo.** EXPLAIN, DIAGNOSE and messages quote a clause as typed (case, spacing and comments as written), with the
`when c per K:` qualifier in front and the defaults `per row:` and `by ()` left out. Text DeciDB reprints itself (a
rewritten row, the decision structure of a plan's canonical layer) uses lower-case reducers and keywords and spells
every column as the query does.

Tests: `test/decide/suites/messages/test_explain.py`, `suites/diagnose/test_scoped_clauses.py`. Internals:
[explain.md](explain.md).

## 10. Direct solve

Some queries have a closed-form answer DuckDB computes with ordinary operators. DeciDB answers those directly instead
of calling a solver; a query it cannot prove takes the solver path unchanged. No syntax change is involved.

- **Choose rows by score** (`S1_UNIFORM_MATROID`): one per-row `BOOL` under count limits (`sum(x) <= k`, `<`, `>=`,
  `>`, `=`, constants or columns), over all rows or a `when`, a linear score, optional pins (`when id = 7: x = 1`).
- **Independent decisions in a range** (`A1_SEPARABLE_BOX`): per-row `BOOL`, `INT` or `REAL` decisions with per-row
  bounds and nothing linking rows; a linear objective or one square (`sum(power(x - target, 2))`).
- **Fill one budget by value per unit** (`R1_CONTINUOUS_KNAPSACK`): per-row `REAL` decisions with their own bounds and
  one budget `sum(w * x) <= B` (or `>=`, `=`, `BETWEEN`), with a linear objective.
- **Stay inside one sum of squares** (`N1_EUCLIDEAN_BALL`): one per-row `REAL` decision and one limit
  `sum(power(x, 2)) <= B`, where `B` is a constant, a column or an aggregate (`<= sum(budget) by (team)`). A constant
  factor (`sum(2 * power(x, 2)) <= 50`) and `norm(x, 2) <= 25` read the same way. The only bound beside it may be
  `x >= 0` or `x >= -1e30`; any other bound loses the rule even when it never binds. The objective is linear, or one
  square under `MINIMIZE` (`minimize sum(power(x - target, 2))`); a square under `MAXIMIZE` takes the solver. Answered
  with no solver, so no Gurobi license is needed.

  With scores 3 and 4, this query keeps the rule and answers 3 and 4:

  ```sql
  SELECT name, x FROM players
  DECIDE x REAL
  SUCH THAT sum(power(x, 2)) <= 25
  MAXIMIZE sum(score * x);
  ```

  Adding `x <= 50 AND` before the limit loses it, and the solver answers. A direct
  answer is exact, where the solver's carries its tolerance: values close to 3 and 4, not 3 and 4.

A count limit, budget or sum of squares may also have a `by` key or a `per K:` (`per K: sum(x) by (K) <= k` gives each
group its own limit). When several assignments are optimal you may get a different one than the solver; the objective is
the same. `EXPLAIN` shows `Direct solve` rows naming the rule.

`DIAGNOSE` always uses the solver, and so does a query whose `decide_solver` (§11) names one. A prepared statement keeps its choice until re-planned. Internals:
`../direct_solve/README.md`.

## 11. Settings

Each is set for a session with `SET name = value` and returns to its default with `RESET name`.

| setting | default | what it decides |
|---|---|---|
| `decide_solver` | `auto` | how a query is answered: `auto` answers it directly where DeciDB can (§10), and otherwise uses Gurobi if it is installed, else HiGHS; `gurobi` or `highs` always uses that solver. A solver that is not installed is refused |
| `decide_time_limit` | `300` | the seconds one solve may run; above 0. At the limit the query stops as §8.3 says |
| `decide_optimality_gap` | `0` | how far from the best an answer may be, as a fraction of it: `0` returns the best, `1e-4` accepts an answer within 0.01% of it; 0 or more |
| `diagnose_detail` | `summary` | what `DIAGNOSE` reports for a query with no solution: `summary` gives one repair per rule, applying to `all`; `full` gives one per `per` class, per `by` group of a rule with no `per`, or per kept row of a row-wise rule (§8.1) |

DuckDB's own settings apply too. `memory_limit` bounds the lists of a range frame (§5.6); a frame that does not fit is
refused with DuckDB's out-of-memory error before it is read. It does not count the model or the solver's own memory.

Tests: `test/decide/suites/messages/test_settings.py`.
