# Scope test suite

Covers the scoping language: `per` in front of a declaration (`per K: x(TYPE)`,
`per (): x(TYPE)`), `when` and `per` in front of a constraint or the objective,
`when` and `per` inside a reducer, and `by (G)` after one. Syntax:
[`../language/guide.md`](../language/guide.md) §1.1, §2 and §4–§7; semantics:
[`../language/scopes.md`](../language/scopes.md).

Tests live in:
- `test/decide/testkit/oracle/scoped.py` — the statements most suites below state their cases with, constructors over
  the language oracle, and `test/decide/testkit/cases/scoped.py` — the model that solves and judges them
- `test/decide/suites/language/scope_oracle.py` — a second evaluator of the same statements, which
  `test_language_oracle.py` compares with the language oracle
- `test/decide/suites/language/scope_cases.py` — the deck's data and shared helpers
- `test/decide/testkit/oracle/brute_force.py` — enumeration for shapes the scope statements cannot state
- `test/decide/testkit/oracle/language.py` — the reference evaluator for the full ANR language (variant signatures, nested reducers, frame selectors)
- `test/decide/suites/language/cases.py` — the ANR fixtures, each as SQL and as oracle expressions with its hand-computed answer
- `test/decide/suites/tooling/test_language_oracle.py` — the checks that the ANR evaluator is right
- the scope suites, one per part of the language, under `test/decide/suites/`:
  - `language/scopes/test_bare_clauses.py`, `test_combinations.py`, `test_deck_examples.py`,
    `test_scoped_constraints.py`
  - `language/declarations/test_keys.py`
  - `language/objectives/test_produced_once.py`
  - `language/reducers/test_by.py`, `test_inner_when_and_per.py`
  - `language/variants_null_empty/test_variant_signatures.py`, `test_variant_bounds_both_paths.py`
  - `messages/test_removed_spellings.py`
  - `diagnose/test_scoped_clauses.py`
  - `pipeline/s05_optimizer/test_value_rewrite.py`

- `test/decidb/test_scope_parser.test` — sqllogic: every spelling parses and binds (also inside a nested DECIDE; inside an ordinary subquery written in the clause it answers "is not supported"), quoted keywords as names, the exact parse errors, and the old spellings' syntax errors

The feature suites written in the same language are tracked in [coverage.md](coverage.md):
[`per`](coverage.md#per-constraints-and-two-level-objectives) (the `per` files of `suites/language/scopes/`,
`suites/language/variants_null_empty/test_per_class_null_key_bound.py` and
`suites/language/variants_null_empty/test_per_class_null_key_by_group.py`, and
`suites/language/objectives/test_two_level_form.py`), [`when`](coverage.md#when) (the `when` files of
`suites/language/scopes/`, `suites/language/objectives/test_when.py`, `suites/language/reducers/test_inner_when.py`),
[keyed decisions](coverage.md#keyed-decisions) and [query-wide decisions](coverage.md#query-wide-decisions).

## The reference pieces

### The scope statements and their model: `testkit/oracle/scoped.py`, `testkit/cases/scoped.py`

The oracle reads no SQL. A test states the query's result rows, its decisions with
their keys, and its clauses as plain Python data, with the statements of
`testkit/oracle/scoped.py`, and `testkit/cases/scoped.py` builds the model the language
defines from their language oracle statements through `RecordingSolver`. Because it never sees the SQL,
a test that keeps passing after its SQL is respelled shows the two spellings mean the
same thing.

- **`ScopeModel`** — keyed declarations. A `Decision` is one per row (`PER_ROW`), one
  per class of a key of row columns, or one for the whole query (`GLOBAL`, `per ()`);
  the model has one solver column per class. Clauses are `RowClause` (once per row) and
  `SumClause` (one sum over all rows); an `Objective` counts bare query-wide terms once.
- **`ScopedModel`** — the clause scopes. `Scoped` is `[when c] [per K]: lhs sense rhs`,
  each side a sum of parts: a tuple term (a function of the row), a `Reduce`
  (`factor * agg([when c] [per K]: body) by (key)`) or, in the objective, a `Nested`
  two-level form `outer(per k: inner(body) by (k))`. A `ScopedObjective` is generated
  once. The oracle follows the ANR definition step by step: keep the rows the `when`
  keeps (a NULL condition drops the row), split the kept rows into classes of the `per`
  key, generate the body once per class, and evaluate each reducer on the kept rows
  that share the class's `by` value, after its own `when` and one value per class of
  its own `per` (the first kept row stands for its class).
- **A NULL written key is no class.** A row whose written key column is NULL is in no class
  (`key_value`), in declarations, in `per` and in `by`; a keyed decision has no
  value there. `RelationColumns` stands for `per D`, whose columns compare NULL as a value.
- **An empty group has no clause.** A `when` that keeps no row generates nothing, and a group in which
  a reducer reads no row has no instance (the reducer is NULL); an objective part that reads no row is
  dropped. COUNT over no rows is 0.
- **Variants.** A class is generated once per distinct signature of its body (D70): the net value of
  its tuple terms (decisions by instance, data summed, NULL a value) and each reducer's factor and `by`
  value; a reducer's own `per` hands it one member per variant of each class (D71).
- **The run-time error.** `check` raises `ScopeError` before any model is built, carrying the phrase
  DeciDB's message carries: `objective_variants` ("would be produced more than once": the objective's
  one class holds two variants, D72).
- **Solving and judging share one generator.** `solve_scoped` returns the optimum of the
  model; `judge_scoped` checks DeciDB's answer, row-aligned with the oracle's rows, and
  returns the objective it reaches: every row of a decision's class shows one value, a
  whole-numbered decision is whole and within its bounds, and every generated clause
  holds. Both build their clauses with the same code, so they cannot drift apart.
- **Strict comparisons step onto whole numbers.** `< K` becomes `<= ceil(K) - 1`,
  `> K` becomes `>= floor(K) + 1`, and `<> K` an indicator pair over both. The judge
  checks the strict senses as strict. This is exact only when the decision side is
  whole-numbered, so an `AVG` under `<>` is judged by `testkit/oracle/brute_force.py`.
- `scope_solver` (in `suites/language/scope_cases.py`) is Gurobi, solving afresh each time so that a
  change to the oracle is never hidden behind a cached optimum; a test that needs it is
  skipped where gurobipy is missing.

### `suites/language/scope_oracle.py`

A second evaluator of the same statements, with its own `ScopeModel` and `ScopedModel`: it builds the
model above by code of its own. `suites/tooling/test_language_oracle.py` compares its reading with the
language oracle's on a sample of the grid and on the two-level objectives; no scope suite solves or
judges with it.

### `suites/language/scope_cases.py`

The deck's relations, small enough to check by hand: five shipments joined to three
depots in two regions and two countries, with a priority flag, a status and one network
capacity. `from_clause` renders them as VALUES (any rows can be swapped in) and
`joined` as the oracle's rows in shipmentID order. Also: `table` / `table_rows` for a
one-relation source, `answer`, `aligned` (asserts DeciDB's rows come in the oracle's
order), `dump_counts` (`num_vars` and `num_rows` from `DECIDB_DUMP_MODEL`) and
`error_of`.

### `testkit/oracle/brute_force.py`

For a model the scope statements cannot state — a product of decisions, `POWER`, an L0
count, `<>` over an `AVG` — a test names each solver column with a small whole-number
domain and writes the constraints and the objective as Python over one assignment.
`optimum` enumerates every assignment; `judge_rows` and `judge_assignment`
(`testkit/judge/answer.py`) check DeciDB's answer against the same statement, through the
one judge's enumerated reference.

### `testkit/oracle/language.py` — the full ANR language

The evaluator for variant signatures, reducers nested to any depth and frame selectors
(deck pp. 25–56, 79–119; rulings D5, D67, D68 and D70–D86 in
[`../language/decisions.md`](../language/decisions.md)). It covers the deck's features
ahead of the engine: a case runs through DeciDB once the engine builds its feature
(`Case.phase`). It reads no SQL.

- **Statements.** Clauses and the objective are expression trees: `Col` (data), `Var`
  (a decision, read through its class at the row), `Terms` (a row's linear form, the
  shape `testkit/oracle/scoped.py`'s statements use), arithmetic, `Abs`, and the scoped pieces `Scope`
  (`[when c] [per K]: body`), `Agg` (`kind(scope) by (key)`, built by `reduce`), `At` and
  `Range` (point and range frames over an `Over`). `clause` and `le`/`ge`/`eq`/`lt`/`gt`/
  `ne` build a constraint; `Objective` is produced once.
- **Generation follows the rulings literally.** A scope keeps its rows, splits them into
  classes, and produces one value per distinct signature in each class, at its first
  row. A signature is the body's fields: the net value of its reducer-free, frame-free
  terms (one field per additive context, constant factors distributed, so written
  associativity does not change it, D83), each reducer's factor and `by` value, each
  frame's `within` key, the anchor's order key for a relative selector (D82) and the
  fallback where the anchor reaches it. A reducer reads the enclosing scope's kept rows
  sharing the row's `by` value and combines its operand's values, multiplicity kept. A
  frame builds peers per partition (NULL order keys last, D74) and navigates by
  position.
- **No value is one marker** (`ABSENT`): a NULL data value (D67), a row a NULL key puts
  in no class, group or timeline (D5), a reducer left with no member (D68), a frame that
  selects nothing. It skips a comparison's instance, drops a reducer's member and drops an
  objective term; `count` over no member is 0.
- **Values are symbolic**: a linear form over decision instances (`Column`), extremum
  helpers (`Extremum`, one per distinct member set, a singleton collapsing to its member)
  and absolute values (`Absolute`). Signatures freeze forms by identity before any number
  is substituted, so two instances that solve to the same value never collapse.
- **One generator, four readings.** `instances` and `objective_form` generate;
  `solve` states extrema and absolute values exactly (pick and sign indicators) and steps
  strict senses onto whole numbers (D60); `judge_language` (`testkit/judge/answer.py`)
  checks DeciDB's answer through the one judge's language reference; `feasible`,
  `assignments` and `brute_force` read the same instances numerically.
- **Errors** are `ScopeError` kinds with the phrase DeciDB's message carries:
  `objective_variants`, `frame_partition`, `ambiguous_peer`. A construct the language
  refuses at bind or plan time raises `Unsupported` (a reducer inside a frame, a product
  of decisions, COUNT over a decision, a `k` or `every` that is not a positive whole
  number, a strict comparison over a fractional side, any of `<`, `>`, `<>` over a REAL
  decision; `<>` over AVG's 1/n coefficients is the SUM with the bound times n). A case
  must not state a shape DeciDB refuses for other reasons, and states a negative floor on
  a decision itself (`Decision.lb`, D41).
- `render` spells an instance with its first term positive (`x1 - x2 <= 0`), a per-row
  decision by its row from 1 (`x3`), a keyed one by its key (`open[D1]`); the cases pin
  generated instances in that spelling.

### `suites/language/cases.py`

The fixtures F1–F21, with their variants, and the edge cases beside them — an unused
fallback that would fail, a reached one that does, an objective term that selects
nothing, cyclic repeats, a reversed range, COUNT of nothing and of NULLs, a NULL bound, a
spanned timeline, an empty member inside a nested reducer, a `when` that keeps nothing, a
NULL at a selected row and inside a range, a NULL `within` key and a NULL inner `by` key.
A `Case` holds the SQL in the language, the oracle statement, and what is computed by
hand: the instances, the optimum, the error or the status, and small domains for
enumeration. `Case.phase` is the first build step of the engine that runs the SQL (1
variants, 2 nesting, 4 point frames and 5 range frames run today; 6 composition).
`fixing_clauses` writes an assignment as `when t.id = 3: x = 2` clauses, and
`decidb_feasible` reads DeciDB's verdict on the fixed query.

## The suites

"Oracle" below means the answer is judged by `judge_scoped` (or `ScopeModel.judge`)
and must reach the oracle's optimum. "Dump" means the model size or the whole model
read from `DECIDB_DUMP_MODEL`. "Brute force" means `testkit.judge.answer.judge_rows` enumerates
every assignment of small whole-number domains, for shapes the scope oracle cannot state
(a square, an `abs`, a product beside a reducer, an `AVG` under `<>`). Where the clauses
bind each group's own total and the objective adds the groups up, the enumeration runs
one group at a time. No test asserts an answer its docstring derives.

- **`suites/language/declarations/test_keys.py`** — `DECIDE per K: x(TYPE)`. A column key, a relation key
  (every stored column of the relation), a key across two relations; `per ()` is one
  decision and no `per` is one per row; a key column absent from SELECT, WHERE and the
  clause survives column pruning on a base table, on VALUES and through a serialization
  round trip; a key is a set (order and repetition do not matter); a NULL key value has
  no decision (D5);
  both clause orders; several declarators, each with its own key; qualified key names
  and the kept side of a `USING` column; result types; EXPLAIN; every key error; a
  keyed decision inside a reducer with its own relation key and beside a reducer. Oracle, dump and
  pinned messages.
- **`suites/language/scopes/test_scoped_constraints.py`** — `[when c] [per K]: C`. One constraint per class
  (`per ()` one; `per row` or none, one per kept row); an unused `per` builds the bare
  clause's model; a scope covers one constraint and both halves of a `BETWEEN`; a NULL
  key is no class; classes and reducers read kept rows only; a NULL condition drops the row; a
  compound condition needs no parentheses; a subquery in the condition; nothing is
  computed on a row the `when` drops, so a NULL or a failing function there is no
  error; a `when` that keeps no row generates nothing, as an input with no rows does;
  the scope errors; the EXPLAIN echo, including a key or condition ending in a
  colon; a serialization round trip. Oracle, brute force (the dropped-row cases) and
  dump.
- **`suites/language/reducers/test_by.py`** — `agg(e) by (G)`. No `by` is `by ()`; a reducer reads
  rows outside its class; a data-only reducer on the bound side reads its own group;
  a NULL key is no group; a constant key is one group and an all-NULL key none; a `by` key with a
  subquery; the tightest bound per group without `per`; MIN and MAX in both directions,
  under a factor, a strict bound and in a composed clause; AVG divides by the rows its
  `when` keeps; the refused shapes. Oracle, brute force (`test_avg_not_equal`,
  `test_a_square_in_a_grouped_reducer`) and dump.
- **`suites/language/reducers/test_inner_when_and_per.py`** — `agg([when c] [per K]: e)`. The inner `when`
  filters its own reducer only; an inner `per` counts each class once, from its first
  kept row; an inner `per` takes a `by`; inner `per ()`; AVG divides by the values it receives; MAX is unaffected by an
  inner `per`; an inner key reads one value per variant of its classes (D71), and an inner relation key
  reads a per-row decision once per row; a `when` in front leaves out the groups it keeps no row
  of. Oracle, dump and pinned messages.
- **`suites/language/objectives/test_produced_once.py`** — `MAXIMIZE|MINIMIZE [when c] [per ()]: E`. An omitted
  `per` is `per ()`; the `when` in front builds the same model as a `when` inside each
  reducer; a query-wide decision, or a keyed decision with one instance, beside a
  reducer counts once; tuple terms that are not one value are errors; the two-level
  form, also under a `when`, and the forms it once refused (a `when` inside either
  reducer, another `by` key, an outer AVG, a third level) answering as nested reducers
  (D81); each depot's largest shipment summed in a constraint; a keyed objective refused; an objective part that
  reads no row is dropped (D68). Oracle, dump and pinned messages.
- **`suites/language/variants_null_empty/test_variant_signatures.py`** — variant signatures (D70-D72). A class whose
  rows differ in a tuple term (a bound, a factor), a decision outside reducers, a `by` key, or an inner key's body is
  one instance per variant. Each case runs on data where the key fixes the value and on data where it does not, judged
  by the oracle. Only kept rows are compared; a NULL variant skips its instance; `per` and no `per` give the tightest
  bound alike; an objective that would be produced more than once is an error, under DIAGNOSE too, naming the field and
  its least and greatest value in the user's SQL. Oracle and pinned messages.
- **`suites/language/variants_null_empty/test_variant_bounds_both_paths.py`** — a `per K:` clause whose classes hold
  several bounds answers alike on the solver path and the direct path (S1): a relation's NULL column is a class, a
  column key's NULL row is in none, a collated key, a join and a table source.
- **`suites/language/variants_null_empty/test_variant_instances.py`** — the variant fixtures of
  `suites/language/cases.py` through DeciDB, judged by `testkit/oracle/language.py`: one instance per variant (D83:
  `a + b` is one field, written associativity does not change the rows), a row in no `by` group skipped, equal bodies of
  two classes kept as two rows, `=` with two values infeasible, `<>` keeping each value, EXPLAIN ANALYZE's variant count
  (silent without variants and under a plain EXPLAIN), and DIAGNOSE naming the variant it loosens (`a, 2`), by its row
  where two of a class share their values. Oracle, dump and pinned text.
- **`suites/language/frames/test_frames.py`** — frame selectors (guide §5.6). `TestSyntax`: a point and a
  range echo as written, every refusal of D80 names its construct, and an AVG range under
  `<>` is fractional. `TestPoint`:
  every point fixture
  on both solvers, judged by `testkit/oracle/language.py`, and F2's model pinned at its six columns and
  one row per instance (D78). `TestPointDeck`: the deck's examples 1, 4 and 5 and the
  DeQL comparison as written. `TestPointShapes` and `TestPointErrors`: a data factor, an
  affine payload, `<>`, data frames on the bound side, a data frame scaling a decision, every position missing, a frame
  that cannot miss inside a reducer, a `BETWEEN` half skipped, a NULL read through a frame
  dropping a member or skipping an instance (D84), a keyed decision with no class at the
  selected row, variants by position, timeline and fallback (D82), one payload per
  position (D73), the objective produced once (D72) and its term dropped where its frame
  selects nothing, a frame beside a MIN or MAX in the objective, and the refusals not yet lifted. `TestRange`: every range fixture, every
  pair of six ends under both steps, each policy, open and cyclic (432 cases), each reducer
  over data and over decisions in every push direction, a helper per window pinned in the
  model dump, composition with ABS, `<>`, a reducer around the range, a data factor and a
  point frame, the objective, a keyed payload and a decision `else`, variants under `per`,
  laziness, NULL skipped (D84) and `count`, SQL types of a range over data; `TestRangeDeck`:
  the deck's examples 2 and 6, their bound adapted to the test's data, under each policy; `TestRangeErrors` and
  `TestRangeReview`:
  the refusals with their remedies, `count` over decisions, `decide_frame_limit`,
  EXPLAIN's helper lines, DIAGNOSE, an infeasible model on both backends, fractional
  helpers; `TestAbsenceAndTies`: an anchor in no timeline with no value whatever its `else`
  (D75), a tied position a range reads once or refuses (D73), a missing position a
  `coalesce` reads as NULL (D84), a square over a frame refused on HiGHS by name;
  `TestFieldsByKeys`: two anchors reading one instance from two positions two members (D82). The parse
  errors, answers and the echo are `test/decidb/test_frame_parser.test`'s
  (sqllogic; ordinary SQL windows, `AT TIME ZONE` and `WITHIN GROUP` unchanged; a FROM-first
  query), and the round trips `test_decidb_plan_serialization.cpp`'s.
- **`suites/language/frames/test_composition.py`** — frames composed with reducers, `abs`, `norm` and
  `MIN`/`MAX` (guide §5.6, D87, D88), on both solvers where the shape has two formulations,
  judged by `testkit/oracle/language.py`: a member a frame drops from a reducer over decisions (deck
  example 3; every reducer and push direction, `<>`, its own `when` and `per`, two frames in
  one member, a range that reads nothing, a range over data), the model it builds (no
  helper), an absent nested reducer dropping the member reading it; a frame under `abs` and
  `norm` inside a reducer, the rows defining an auxiliary kept where an instance is skipped,
  an L0 norm counting the members left, a square beside a member frame, and a reducer under
  `abs` that a frame or its own `when` leaves with no member dropping the member reading it,
  and a NULL or a missing position under `abs` skipping the instance (D88); the objective's
  members, a reducer with none dropped;
  frames in a composed `MIN`/`MAX`, under `per` with a `by` reducer, with variants, over
  duplicate joined rows; the defects found composing them: two frames on one payload held
  one value, a nested reducer over no row read as 0, an exact `abs` whose `else` or repeated
  column was lost.
- **`suites/pipeline/s06_formulation/test_helper_inlining.py`** — helpers written where they are read (D89): a range's
  windows into their anchors' rows, with and without `else`, an AVG, an `else` constant, a
  window every row reads kept, a group's sum read by a clause `per` the group written in, the objective; group
  sums into the objective's MAX, a range into the reducer around it, F1's inner sums into its
  regions; a MIN/MAX of one member written in, and one closing on no bound; what keeps a
  column (`<>`, a bound on the helper alone, a MAX closing natively on a sum two members read,
  a MAX of several members); DIAGNOSE through an inlined helper, and the achievable objective
  counting its constants. Model sizes pinned, answers judged by `testkit/oracle/language.py`, both solvers
  where the formulation differs. The plan rule on hand-built plans is
  `test/common/test_decidb_helper_form.cpp`'s, the write-in on hand-built inputs
  `test/common/test_decidb_helper_inlining.cpp`'s.
- **`suites/diagnose/test_variants_nests_and_frames.py`** — DIAGNOSE and EXPLAIN over variants, nests and frames:
  F17's variant repaired, a definition never offered for repair, the groups a frame leaves
  named, the unbounded remedy naming `x` and a range as written, F1 with its limits
  lowered, one clause dropped with its helpers alone, EXPLAIN's account of an `abs` and a
  range, an objective with no member feasible.
- **`suites/language/reducers/test_nested_reducers.py`** — reducers nested to any depth (guide §5.5, D79-D81): the
  nesting fixtures of `suites/language/cases.py` on both solvers, judged by `testkit/oracle/language.py`, an empty group
  inside a nest skipped (D68); F1's model, the deck's (pp. 111-119); a grid of nests at depth 2 and 3,
  every level's kind and scope, cell by cell; a grid of reducers over data inside one over decisions, each a value of
  its path's group, with the member it has no value for dropped and its argument read as a coefficient; constant bounds through a nest, a root bound
  reaching a nested closing link, two helper levels, a nest no value can meet
  (infeasible, not an internal error), negative bounds over negative terms, a weighted sum
  of one helper; group averages in the objective, an inlined average kept apart from
  another; a square defined where a MAX reads it (Gurobi; HiGHS refuses by name); the
  refusals of D80 by name; and the defects the review found, answers worked by hand: an
  outer NULL dropping the outer member only, a group of no inner class with no value, a sum
  of group sums skipping a row in no group, two groups of one value two variants on the
  bound side, a reducer left with no member skipping its instance; a Boolean product with a
  factor of no value having none, and an objective average counting only the members with a
  value (D88); a bound reading each column as a field (D83). Oracle, dump and pinned messages.
- **`suites/pipeline/s05_optimizer/test_value_rewrite.py`** — a reducer whose decision side mixes it with
  something a grouped row cannot hold (a per-row or keyed decision beside it, a factor
  that varies by row, a second `by` key, a reducer inside `abs` or a square) is built
  from a helper decision per reducer and `by` group. Covers SUM, AVG, MIN and MAX
  helpers, strict and `<>` comparisons over whole-numbered helpers, a helper that can be
  fractional (no step), helpers under a `when` and over a reducer with its own `per`,
  NULL as a group of the helper key, the model growing linearly, the scope checks still
  guarding the rewritten clause, a product of decisions inside a rewritten reducer
  refused, DIAGNOSE naming the clause rather than the helper, the EXPLAIN echo, and the
  same answers on HiGHS. Oracle, brute force (the `abs`, square and product cases) and
  dump.
- **`suites/language/scopes/test_bare_clauses.py`** — a clause with no `when`, `per` or `by` means its
  explicit form (`per row:` in front, `by ()` on each reducer, the objective once).
  Strict bounds step onto whole numbers; a negative factor on a hard MAX; an objective
  term must be one value; a reducer inside a reducer is read at every row (`SUM(MAX(x))`),
  and one in a `when` or a `by` key is refused at bind time; an easy `min(x) >= K`
  or `max(x) <= K` is absorbed into the decision's box (D41), so a negative K makes `x`
  signed and the model is the one the column bound builds; a constant inside MIN/MAX
  under a strict step is refused; query-wide decisions beside reducers under `<>`,
  beside boolean products and squared reducers, and in products inside and outside a
  reducer; `<>` on an AVG of boolean products; `norm(x, 0) by (g)` and
  `count(*) by (g)` (D34, D35); a data-only reducer scaling a decision inside a reducer
  is refused as a coefficient. Each runs on both solvers (a refusal is asserted where
  one cannot load the model). Oracle and brute force.
- **`suites/language/scopes/test_combinations.py`** — the grid: a `when` in front or not × `per` omitted
  / `row` / `()` / a key × a body with a tuple term only, one reducer, a decision beside
  a reducer, or two reducers with different `by` keys × the reducer's own scope (none,
  `when`, `per`, both) × SUM / AVG / MIN / MAX, over a per-row decision and a keyed one
  — 784 cells. Each cell has two allowed outcomes: the oracle's optimum, or the error
  the language defines for the data with the same phrase. Never a not-supported refusal, a
  wrong answer or an internal error. Oracle. The grid is kept whole: no two cells reach
  the same set of branches (`make decide-coverage` over the whole DECIDE pipeline), and
  it exists to find bugs that only a combination shows.
- **`suites/language/scopes/test_deck_examples.py`** — deck examples 1–8, as written and in their fully
  explicit form, over `DECIDE ship(INT), per D.depotID: reserve(REAL)`. Both forms build
  the same model, the model has one row per generated class (plus one definition row per
  helper for examples 1, 5 and 8), the optimum is the oracle's, and the answer satisfies
  every generated clause. Example 1 is written bare. Example 7 also runs on data where a
  depot has no priority shipment: that depot's instance is skipped, in both spellings.
  Oracle and dump.
- **`suites/diagnose/test_scoped_clauses.py`** — what EXPLAIN and DIAGNOSE print. EXPLAIN shows
  a clause as written, its canonical reading when that differs, auxiliaries as the
  expression they stand for and one account line per rewrite, including the objective's
  rewrites and a nested objective's key as written, each of its reducers accounted a
  helper decision. The echo quotes each clause as typed, `when c per K:` in
  front, and no `per row:` or `by ()`. DIAGNOSE, in the expanded slack scope, reports a `by`-grouped
  clause once per class: per value of its `per` key, or per kept row when it has none
  (D28); covers easy and hard MIN/MAX, absorbed and keyed bounds, unreachable bounds,
  composed clauses, quadratic clauses, the unbounded remedy naming a key column, and a
  suggested change that pastes back and runs. Pinned output text; no oracle.
- **`suites/messages/test_removed_spellings.py`** — the one file that writes the old spellings
  (`../language/errors.md`). Each old declaration, constraint and objective spelling is a syntax error at the token the
  grammar cannot place; a declaration with no type is refused at its name. A removed form written after a clause that
  already has a scope in front is a plain syntax error. A relation-qualified reference to a decision is an unknown
  column, and in `when`, `per` and `by` the data-only message; a struct field or column named like a decision still
  binds. `scalar` is an ordinary name, and a relation before a colon in a reducer is a syntax error.

- **`suites/tooling/test_language_oracle.py`** — the ANR evaluator against five independent readings: the deck's and the
  rulings' hand computations (every case's instances, optimum, error and status; the shared extremum of deck p. 115 and
  the collapsed singleton of p. 112); exhaustive enumeration over small domains against the solved model;
  `suites.language.scope_oracle.ScopedModel` on the 784-cell grid of `suites/language/scopes/test_combinations.py`,
  whose variants, read off its own statements, are the ones this oracle's signatures give (D70, D83), cell by cell, and
  on all 32 two-level objectives read as nested reducers (D81); DeciDB on the cases the engine runs; and DeciDB's
  feasibility with every decision fixed, assignment by assignment, over a helper-decision clause and a keyed decision
  (the status grid). Oracle, hand-checked and brute force.

## Old spellings and the leak guard

- **Old spellings.** `suites/messages/test_removed_spellings.py` is the one file that writes an old spelling. A `when`
  or `per` after a clause, a `scalar` declaration, a qualified declaration and a postfix after a scope fail as any
  syntax error does (`../language/errors.md`, `decisions.md` R13), at the token the grammar cannot place; a declaration
  with no type is `decision 'x' has no type` at its name. A relation-qualified reference to a decision is an ordinary
  unknown column, and is refused with the data-only message inside `when`, `per` and `by`; a struct field or column
  named like a decision still binds. `scalar` is an ordinary name, and a relation before a colon in a reducer is a
  syntax error.
- **The leak guard.** The runner calls `testkit.harness.output.assert_no_internal_leak` on every query: an INTERNAL
  error or an internal `__tag__` in the output fails the test, unless the `__name__` is text the query itself contains.
  `suites/pipeline/s07_solver/test_time_limit.py` and `suites/pipeline/s08_execution/test_slow_solves.py` start the CLI
  with `subprocess` directly and bypass it.

## Coverage tiers

| Tier | Where |
|------|-------|
| Oracle (the language oracle through `testkit/cases/scoped.py`) | `test_keys.py`, `test_scoped_constraints.py`, `test_by.py`, `test_inner_when_and_per.py`, `test_produced_once.py`, `test_value_rewrite.py`, `test_bare_clauses.py`, `test_combinations.py`, `test_deck_examples.py` |
| Brute force (`testkit/oracle/brute_force.py`) | `test_bare_clauses.py`, `test_scoped_constraints.py`, `test_by.py`, `test_inner_when_and_per.py`, `test_value_rewrite.py` |
| ANR oracle (`testkit/oracle/language.py`) | `suites/tooling/test_language_oracle.py` and the suites that judge against it: `language/frames/`, `language/reducers/test_nested_reducers.py`, `language/variants_null_empty/test_variant_instances.py` and `test_distinct_constraints.py`, `pipeline/s06_formulation/test_helper_inlining.py`, `messages/test_skipped_instances.py`, `diagnose/test_variants_nests_and_frames.py`, `robustness/test_row_order.py` |
| Model dump | `test_keys.py`, `test_scoped_constraints.py`, `test_by.py`, `test_inner_when_and_per.py`, `test_produced_once.py`, `test_value_rewrite.py`, `test_deck_examples.py` |
| Error / message pins | `test_variant_signatures.py` (the objective), `test_removed_spellings.py`, and the error cases of every suite |
| Output text pins | `diagnose/test_scoped_clauses.py`, and the echo cases of `test_scoped_constraints.py` and `test_value_rewrite.py` |
| Guards | the warning rules and the leak guard (`testkit/harness/ledger.py`, `testkit/harness/output.py`) |
