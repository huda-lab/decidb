# Query Diagnostics

Turning failed DECIDE solves into actionable diagnoses. SQL always returns rows; a
DECIDE *solve* can fail in ways a lookup can't — and an undiagnosed failure is a dead
end (a static error paragraph, or a silently arbitrary answer). This area replaces each
dead end with a **diagnosis**: *why* it failed and the **least-change** edit that
restores a usable solution.

Nothing here runs on its own. A user asks for it by name, by prefixing the query with
`DIAGNOSE`, and gets the findings back as a relation. See
`../language/guide.md` §8 for the syntax and the output schema.

## The map — everything flows through the router

A solve made under `DIAGNOSE` flows through one dispatch tree (the **router**): it
inspects the solver status — plus one sub-signal (is there a recession ray?) — and
routes to exactly one terminal. The states below are its leaves.

```
                       solve result (under DIAGNOSE)
                                   │
        ┌──────────────────────────┴──────────────────────────┐
     solved                                                failed
        │                          ┌─────────────────────────┼──────────────┐
  (one `feasible`              unbounded                 infeasible        inf/unb
       finding)                    │                          │              │
                                find ray                   elastic      check ray
                                   │                          │              │
                                 report                     report    ┌──────┴──────┐
                                                                   found       not found
                                                                      │             │
                                                             "add a bound —      elastic
                                                              may still be          │
                                                              infeasible"        report
```

- `[router/](router/)` — the **spine**: the dispatch tree above and the inf/unb
  `check ray` disambiguation. A time limit is not a leaf: see "Slow" below.
- `[unbounded/](unbounded/)` — terminal `failed → unbounded`: names the escaping
  variable via the ray and prescribes a bound (**tighten** a too-open region).
- `[infeasible/](infeasible/)` ★ — terminal `failed → infeasible`: elastic
  relaxation (**loosen** a too-small region). Its slack-scope policy has two modes:
  `query` folds each knob to one SQL edit and turns a data conflict into an offset over the bound as written;
  `expanded` exposes the profile per `per` class, per `by` group, or per kept row of a row-wise clause.
- `[foundations/](foundations/)` — the **substrate** every terminal sits on (not
  a terminal): structured solver result, constraint + variable provenance, the
  solver-behavior reference, the reporting relation.

Infeasible and unbounded are mirror images — loosen a too-small region vs. tighten a
too-open one.

## Principles

- **Least-change** — propose the smallest edit, not a rewrite.
- **Opt-in, by name** — `DIAGNOSE <query>` is the only thing that starts the engine.
  There is no automatic path and no setting: a query that is never prefixed never pays
  for a diagnostic solve, and a bare failure reports its outcome and stops. Naming the
  clause *is* the elastic solve, so it happens only when asked. We never edit the user's
  query; a diagnosis only ever *describes* the failure and prescribes a remedy.
- **Solver-agnostic** — everything works on Gurobi and HiGHS. We build the
  elastic model in our own model builder so both backends solve it natively;
  Gurobi `feasRelax` is an *accelerator*, never a dependency.
- **A native construct must still be reachable** — every matrix, quadratic, indicator,
  and native-general descendant of a drop-only source clause carries the same
  removal group (`origin.removal_group_id`). Diagnosis removes that complete group before solving a candidate,
  so native and lowered formulations have the same repair semantics.
- **A repair the model cannot represent is a repair the diagnosis cannot offer.** The
  rows a lowering emits are sized from the decision box *as the query states it*, and the
  elastic engine repairs by **widening** that box: a ceiling baked in at the old width
  rules the widened repair out, so the engine reports worse advice, and where one arm
  bakes in nothing, worse advice **on one host only**. The repair model is therefore
  formulated afresh against the widened box, and a clause demanding more of an auxiliary
  than the box can supply sizes that auxiliary itself — see "Elastic engine: repairs the
  model can reach" in [`infeasible/done.md`](infeasible/done.md).
- **Diagnosed on the solver that failed** — every re-solve (the elastic model, the
  `INF_OR_UNBD` probe, the unbounded-ray fallback) runs on the backend the *primary*
  solve ran on, resolved from `PhysicalDecide::solver_backend_name` through
  `PlannedSolverBackend()`. That choice is made once,
  at plan time, before any rewrite. Diagnosis never re-selects: a second, independently
  answered selection would diagnose a failure on a solver that did not produce it, and
  once selection depends on the model the two answers can genuinely differ.
- **A clause is quoted as the user wrote it** — never as canonicalization built it —
  as typed (`../language/guide.md` §9), the `when c per K:` scope in front and the
  defaults `per row:` and `by ()` left out. Stage 04 puts
  decisions left and the bound right, which for most constraints is invisible:
  `sum(x) >= 100` is already canonical, so re-rendering the canonical tree reproduces
  what was typed. One shape does not survive it. When **both sides carry
  decisions** the canonicalizer must merge them, and the paper's own Figure 1 line 7 —
  `ship BETWEEN 0 AND capacity * open` — becomes `ship - capacity * open <= 0`: a clause
  the query does not contain, against a literal bound that is not in it either. A
  repair against it, `ship - capacity * open <= 25`, would name nothing the user
  can edit.

  `ConstraintSourceInfo` carries the written spelling, captured before
  canonicalization runs, and the diagnosis quotes that. The offset is valid against
  either form — moving a term across a comparison does not change what adding a constant
  to the bound means — so the repair reads `ship BETWEEN 0 AND capacity * open + 25`, an
  `add offset` built by the same `MakeVirtualOffsetEdit` a column bound uses. `EXPLAIN`
  reads the same registry.

  A term canonicalization only respells, such as the product `x * w` into `w * x`
  (`../pipeline/04_canonicalizer/done.md` §3.3b), is quoted as written too: the canonical clause a repair edits keeps
  that text, cut from the query at the term's source location (the respelled node takes the location of the term it
  replaces), and never searches for it by canonical text. EXPLAIN's `≡` line shows the respelling.

  It stays narrow deliberately. Where only **one** side carries decisions the rewrite is
  a clean move and the leftover bound folds into something *better* than what was
  written: `(SELECT 7) >= x + 2` becomes `x <= 5`, turning an opaque subquery into a
  number the user can edit. Quoting the written form there would be a regression, so it
  does not fire. Tests: `test/decide/suites/diagnose/test_written_clause.py`.
- **Differential testing** — every phase tests against `oracle_solver` on
  constructed cases, never hand-computed answers.

## Invocation — the `DIAGNOSE` prefix

`DIAGNOSE <select>` runs the query and returns its findings as a relation instead of its
rows. The full syntax and output schema are in `../language/guide.md` §8. It is a
property of the *statement*, never of a session setting, and the bound plan must contain
exactly one DECIDE operator; how the flag travels and what it arms are in
[`foundations/done.md`](foundations/done.md) ("The trigger").

The engine's *tuning* knobs remain sticky session settings — they configure how it works
once it is running, never whether it runs. The one that changes what you see most is
`diagnose_decide_infeasible_slack_scope` (`query` default / `expanded`): one folded
SQL-level edit per knob, vs. one per `per` class, `by` group or row-wise row. See `infeasible/done.md`.

---

# What users can expect

A DECIDE query can end four ways: it **solves**, it is **unbounded** (something can
grow forever), it is **infeasible** (the constraints contradict each other), or it is
**slow** (the time limit expires first). This tour shows what DeciDB says in each case.
The first three are what `DIAGNOSE` reports on: it names the offending part of *your*
query and states the smallest edit that fixes it, one row per finding. The fourth is
execution behaviour and prints its own report, prefix or no prefix.

The plain query in "When it just works" runs against the TPC-H sample database (`decidb.db`, scale 0.01). Every
`DIAGNOSE` example is a query the test suite pins, named under it; the columns and their values are defined in
`../language/guide.md` §8.1. The paper's worked example (Figures 7 and 8) is in guide §8.4.

## When it just works

A successful solve returns the decided rows like any SQL query. No diagnosis runs, and
none is paid for.

```sql
SELECT p_partkey, p_retailprice, buy
FROM part
WHERE p_partkey <= 8
DECIDE buy(BOOL)
SUCH THAT SUM(buy * p_retailprice) <= 3000
MAXIMIZE SUM(buy * p_retailprice);
```

```
┌───────────┬───────────────┬─────┐
│ p_partkey │ p_retailprice │ buy │
├───────────┼───────────────┼─────┤
│ 1         │ 901.00        │ 0   │
│ 2         │ 902.00        │ 0   │
│ 3         │ 903.00        │ 0   │
│ 4         │ 904.00        │ 0   │
│ 5         │ 905.00        │ 0   │
│ 6         │ 906.00        │ 1   │
│ 7         │ 907.00        │ 1   │
│ 8         │ 908.00        │ 1   │
└───────────┴───────────────┴─────┘
```

Under `DIAGNOSE` a query that solves returns one row saying so:

```
┌──────────┬────────┬────────┬──────┬────────────┬───────────┐
│ outcome  │ clause │ repair │ kind │ applies_to │ objective │
├──────────┼────────┼────────┼──────┼────────────┼───────────┤
│ feasible │ NULL   │ NULL   │ NULL │ NULL       │ NULL      │
└──────────┴────────┴────────┴──────┴────────────┴───────────┘
```

---

## Unbounded — something can grow forever

The objective can improve without limit because nothing caps a decision. The fix is
always the same shape — add a bound — so the diagnosis tells you **which decision**
runs away and **which instances** of it do. DeciDB never invents the cap value; that
number is yours to choose (`<cap>`).

### U1 — a decision with no upper bound

```sql
DIAGNOSE SELECT id, x FROM (VALUES (1), (2)) t(id)
DECIDE x(REAL) SUCH THAT x >= 0 MAXIMIZE SUM(x);
```

```
┌───────────┬─────────┬────────────┬───────────┬────────────┬───────────┐
│  outcome  │  clause │   repair   │    kind   │ applies_to │ objective │
├───────────┼─────────┼────────────┼───────────┼────────────┼───────────┤
│ unbounded │ x(REAL) │ x <= <cap> │ add bound │ all        │ NULL      │
└───────────┴─────────┴────────────┴───────────┴────────────┴───────────┘
```

`clause` is the decision's declaration and `repair` the rule to add. Every row's `x`
runs away, so the rule applies to `all`. When several decisions run away, each gets its
own row. One falling without limit (`buy >= -1e30` is no floor, and `MINIMIZE SUM(buy)`
drives it down) asks for a floor instead:

```
┌───────────┬───────────┬────────────────┬───────────┬────────────┬───────────┐
│  outcome  │   clause  │     repair     │    kind   │ applies_to │ objective │
├───────────┼───────────┼────────────────┼───────────┼────────────┼───────────┤
│ unbounded │ buy(REAL) │ buy >= <floor> │ add bound │ all        │ NULL      │
└───────────┴───────────┴────────────────┴───────────┴────────────┴───────────┘
```

Tests: `suites/diagnose/test_unbounded_variables.py::TestUnboundedVariableDiagnostics`.

### U2 — a cap that skipped some rows

Here a cap exists, but its `when` leaves out rows 1 and 2 (ids 11 and 12), and exactly
those run away. `applies_to` lists them, counted from 1 in the query's row order:

```sql
DIAGNOSE SELECT t.id, t.g, x FROM (VALUES (11, 'b'), (12, 'b'), (2, 'a'), (5, 'a')) t(id, g)
DECIDE x(REAL) SUCH THAT x >= 0 AND when t.id < 11 AND t.g = 'a': x <= 5 MAXIMIZE SUM(x);
```

```
┌───────────┬─────────┬────────────┬───────────┬────────────┬───────────┐
│  outcome  │  clause │   repair   │    kind   │ applies_to │ objective │
├───────────┼─────────┼────────────┼───────────┼────────────┼───────────┤
│ unbounded │ x(REAL) │ x <= <cap> │ add bound │ 1, 2       │ NULL      │
└───────────┴─────────┴────────────┴───────────┴────────────┴───────────┘
```

On TPC-H, `when l_shipmode <> 'AIR': buy <= 100` lists exactly the AIR rows
(`suites/workloads/test_diagnose.py::test_A_unbounded_partial_row_escape_lists_its_rows`).

### U3 — a keyed decision

A keyed decision is named by its declaration, and the classes that run away by their
key values. Figure 8 of guide §8.4 with a cap on route T2 alone:

```
┌───────────┬────────────────────────┬────────────────────────────┬───────────┬────────────┬───────────┐
│  outcome  │         clause         │           repair           │    kind   │ applies_to │ objective │
├───────────┼────────────────────────┼────────────────────────────┼───────────┼────────────┼───────────┤
│ unbounded │ per routeID: ship(INT) │ per routeID: ship <= <cap> │ add bound │ T1, T3     │ NULL      │
└───────────┴────────────────────────┴────────────────────────────┴───────────┴────────────┴───────────┘
```

Tests: `suites/diagnose/test_unbounded_variables.py::TestUnboundedKeyedDecision`.

### U4 — when the decision can't be named

A runaway that sits inside a square cannot be traced to a decision. `DIAGNOSE`
returns its outcome alone rather than an empty relation or another error:

```sql
DIAGNOSE SELECT id, x FROM (VALUES (1), (2)) t(id)
DECIDE x(REAL) SUCH THAT x >= -10 MAXIMIZE SUM(POWER(x, 2) + x);
```

```
┌───────────┬────────┬────────┬──────┬────────────┬───────────┐
│  outcome  │ clause │ repair │ kind │ applies_to │ objective │
├───────────┼────────┼────────┼──────┼────────────┼───────────┤
│ unbounded │ NULL   │ NULL   │ NULL │ NULL       │ NULL      │
└───────────┴────────┴────────┴──────┴────────────┴───────────┘
```

Tests: `suites/diagnose/test_unbounded_variables.py::TestUnboundedWithNonLinearParts` (Gurobi; HiGHS refuses the
model before solving).

---

## Infeasible — the constraints can't all hold at once

There is no assignment that satisfies every constraint. DeciDB finds the **smallest
edit** that restores a solution and quotes it back in your own syntax: which clause,
and what it reads after the edit. When more than one clause must give, each gets its
own row. A query with an objective ends with one row holding the objective you would
get after the edits.

### I1 — two bounds that contradict

`x` must be at most 5, and `2 * x` at least 30. The diagnosis loosens the cap, the edit
that raises the objective:

```sql
DIAGNOSE SELECT x FROM (VALUES (1)) t(id)
DECIDE x(REAL) SUCH THAT x <= 5 AND 2 * x >= 30 MAXIMIZE SUM(x);
```

```
┌────────────┬────────┬─────────┬────────────────┬────────────┬───────────┐
│  outcome   │ clause │  repair │      kind      │ applies_to │ objective │
├────────────┼────────┼─────────┼────────────────┼────────────┼───────────┤
│ infeasible │ x <= 5 │ x <= 15 │ change literal │ all        │ NULL      │
│ infeasible │ NULL   │ NULL    │ NULL           │ NULL       │ 15.0      │
└────────────┴────────┴─────────┴────────────────┴────────────┴───────────┘
```

Tests: `suites/diagnose/test_infeasible_findings.py::TestDiagnosticsRelation::test_infeasible_absorbed_bound_is_loosened`,
`TestDiagnoseRelationShape::test_the_relation_composes`.

### I2 — when the conflict is in your data

A BOOL cannot reach a floor of 5. There is no number in the query to retype, so the
repair is an offset over the column (`add offset`), one for the clause:

```sql
DIAGNOSE SELECT id, x FROM (VALUES (1, 5), (2, 5)) t(id, hi)
DECIDE x(BOOL) SUCH THAT x >= hi MAXIMIZE SUM(x);
```

```
┌────────────┬─────────┬─────────────┬────────────┬────────────┬───────────┐
│  outcome   │  clause │    repair   │    kind    │ applies_to │ objective │
├────────────┼─────────┼─────────────┼────────────┼────────────┼───────────┤
│ infeasible │ x >= hi │ x >= hi - 4 │ add offset │ all        │ NULL      │
│ infeasible │ NULL    │ NULL        │ NULL       │ NULL       │ 2.0       │
└────────────┴─────────┴─────────────┴────────────┴────────────┴───────────┘
```

To see which rows conflict and by how much, set
`PRAGMA diagnose_decide_infeasible_slack_scope='expanded'`. Each conflicting row gets its
own offset, its kept row (counted from 1) in `applies_to`. With `hi` 5 and 7:

```
┌────────────┬─────────┬─────────────┬────────────┬────────────┬───────────┐
│  outcome   │  clause │    repair   │    kind    │ applies_to │ objective │
├────────────┼─────────┼─────────────┼────────────┼────────────┼───────────┤
│ infeasible │ x >= hi │ x >= hi - 4 │ add offset │ 1          │ NULL      │
│ infeasible │ x >= hi │ x >= hi - 6 │ add offset │ 2          │ NULL      │
│ infeasible │ NULL    │ NULL        │ NULL       │ NULL       │ 2.0       │
└────────────┴─────────┴─────────────┴────────────┴────────────┴───────────┘
```

Tests: `test_infeasible_data_rhs_query_mode_virtual_offset`, `test_infeasible_data_rhs_expanded_mode_per_row_profile`
in `suites/diagnose/test_infeasible_findings.py`.

### I3 — a `per` class that can't keep up

"At least 5 per group", but group `a` has two rows and `b` three. `per grp:` makes one
constraint per group, and `by (grp)` makes each one's `SUM` read only its own rows. The
clause is one number in the query, so the default scope moves it once, as far as the
worst group needs:

```sql
DIAGNOSE SELECT id, x FROM (VALUES (1, 'a'), (2, 'a'), (3, 'b'), (4, 'b'), (5, 'b')) t(id, grp)
DECIDE x(BOOL) SUCH THAT per grp: sum(x) by (grp) >= 5 MAXIMIZE SUM(x);
```

```
┌────────────┬───────────────────────────────┬───────────────────────────────┬────────────────┬────────────┬───────────┐
│  outcome   │             clause            │             repair            │      kind      │ applies_to │ objective │
├────────────┼───────────────────────────────┼───────────────────────────────┼────────────────┼────────────┼───────────┤
│ infeasible │ per grp: sum(x) by (grp) >= 5 │ per grp: sum(x) by (grp) >= 2 │ change literal │ all        │ NULL      │
│ infeasible │ NULL                          │ NULL                          │ NULL           │ NULL       │ 5.0       │
└────────────┴───────────────────────────────┴───────────────────────────────┴────────────────┴────────────┴───────────┘
```

In the `expanded` scope each failing class gets its own edit, sized to its own
shortfall, named by its key value:

```
┌────────────┬───────────────────────────────┬───────────────────────────────┬────────────────┬────────────┬───────────┐
│  outcome   │             clause            │             repair            │      kind      │ applies_to │ objective │
├────────────┼───────────────────────────────┼───────────────────────────────┼────────────────┼────────────┼───────────┤
│ infeasible │ per grp: sum(x) by (grp) >= 5 │ per grp: sum(x) by (grp) >= 2 │ change literal │ a          │ NULL      │
│ infeasible │ per grp: sum(x) by (grp) >= 5 │ per grp: sum(x) by (grp) >= 3 │ change literal │ b          │ NULL      │
│ infeasible │ NULL                          │ NULL                          │ NULL           │ NULL       │ 5.0       │
└────────────┴───────────────────────────────┴───────────────────────────────┴────────────────┴────────────┴───────────┘
```

A clause with no `per` key reports once per `by` group in the `expanded` scope, and a
row-wise clause once per kept row, as I2 does. Tests:
`test_infeasible_per_group_query_mode_folds_to_one_edit`, `test_infeasible_per_group_expanded_mode_reports_per_group`;
on TPC-H, `suites/workloads/test_diagnose.py::test_D_per_group_query_folds_expanded_breaks_out`.

### I4 — when only removing a clause helps

A BOOL forbidden from being 0 *and* from being 1 has no value left. No loosening fixes
that, so the diagnosis names the clause to remove (`remove rule`, `repair` NULL), the
one that leaves the better objective:

```sql
DIAGNOSE SELECT x FROM (VALUES (1)) t(id)
DECIDE x(BOOL) SUCH THAT x <> 0 AND x <> 1 MINIMIZE SUM(x);
```

```
┌────────────┬────────┬────────┬─────────────┬────────────┬───────────┐
│  outcome   │ clause │ repair │     kind    │ applies_to │ objective │
├────────────┼────────┼────────┼─────────────┼────────────┼───────────┤
│ infeasible │ x <> 0 │ NULL   │ remove rule │ all        │ NULL      │
│ infeasible │ NULL   │ NULL   │ NULL        │ NULL       │ 0.0       │
└────────────┴────────┴────────┴─────────────┴────────────┴───────────┘
```

Tests: `test_ne_drop_label_is_clean`, `test_infeasible_ne_must_drop_reports_objective_best_drop`.

### I5 — a repair that leaves the objective unbounded

Three BOOLs cannot sum to 50, and once the floor is lowered nothing caps `y`. The edit
still stands; the last row says the objective then has no limit:

```sql
DIAGNOSE SELECT id, x, y FROM (VALUES (1), (2), (3)) t(id)
DECIDE x(BOOL), y(REAL) SUCH THAT SUM(x) >= 50 MAXIMIZE SUM(x + y);
```

```
┌────────────┬──────────────┬─────────────┬────────────────┬────────────┬───────────┐
│  outcome   │    clause    │    repair   │      kind      │ applies_to │ objective │
├────────────┼──────────────┼─────────────┼────────────────┼────────────┼───────────┤
│ infeasible │ SUM(x) >= 50 │ SUM(x) >= 3 │ change literal │ all        │ NULL      │
│ infeasible │ NULL         │ NULL        │ NULL           │ NULL       │ inf       │
└────────────┴──────────────┴─────────────┴────────────────┴────────────┴───────────┘
```

Tests: `test_a_repair_whose_objective_is_unbounded_says_so_on_both_backends`.

### I6 — a bound nothing can reach

A bound of `inf` is not a large number, it is a target no value reaches, so there is no
smaller number to suggest. DeciDB names the clause and leaves the bound to you
(`<bound>`), and reports no objective:

```sql
DIAGNOSE SELECT id, x FROM (VALUES (1), (2), (3)) t(id)
DECIDE x(INT) SUCH THAT x >= 0 AND x <= 6 AND SUM(x) >= 1e1000::DOUBLE MAXIMIZE SUM(x);
```

```
┌────────────┬───────────────┬───────────────────┬────────────────┬────────────┬───────────┐
│  outcome   │     clause    │       repair      │      kind      │ applies_to │ objective │
├────────────┼───────────────┼───────────────────┼────────────────┼────────────┼───────────┤
│ infeasible │ SUM(x) >= inf │ SUM(x) >= <bound> │ change literal │ all        │ NULL      │
└────────────┴───────────────┴───────────────────┴────────────────┴────────────┴───────────┘
```

The direction matters: `SUM(x) <= inf` points the other way, constrains nothing, and is
never reported. Tests: `TestUnreachableBound` in `suites/diagnose/test_infeasible_findings.py`.

### When no loosening helps

If the conflict reaches a part of the query no edit of a written clause can change, or
the solver cannot finish working out a repair, `DIAGNOSE` returns one row with
`outcome = 'infeasible'` and everything else NULL.

---

## When the solver can't tell (rare)

Occasionally a solver's first answer is the ambiguous "infeasible *or* unbounded".
DeciDB settles it with a quick internal check before reporting, so in practice you
see one of the two definitive diagnoses above. In the rare case the evidence stays
ambiguous, the ray still chooses the engine. If the unbounded engine cannot name a
decision, its one row keeps `outcome = 'infeasible or unbounded'` rather than
pretending the status was resolved; no ray routes to the infeasible diagnosis.

---

## Slow — the time limit expires first

Not a diagnosis. A solve that runs out of wall-clock, or that a user stops with Ctrl-C,
is ordinary execution behaviour — it happens with or without the `DIAGNOSE` prefix and
no engine runs. Its report, its continuation offer, and its worked examples live with
the layer that owns it: `../pipeline/08_execution/slow_solves.md`.

## Without the prefix

Nothing starts the diagnostics engine except `DIAGNOSE`. The same query unprefixed
reports its outcome and stops: no clause, no repair, no second statement and no pointer
to the prefix (`suites/diagnose/test_trigger.py`).

```sql
SELECT p_partkey, buy
FROM part
WHERE p_partkey <= 8
DECIDE buy(REAL)
SUCH THAT buy >= 0
MAXIMIZE SUM(buy * p_retailprice);
```

```
Invalid Input Error: the DECIDE query is unbounded
```

## Capturing examples

`benchmark/decide/diagnose_examples/run.py` records what a SQL user reads for each query in
`benchmark/decide/diagnose_examples/queries/`: the plain run's rows or message and the DIAGNOSE relation, on Gurobi
and on HiGHS, in one Markdown report under `benchmark/decide/results/diagnose_examples/` (gitignored), with a manifest
of the commit and versions. The report lists the examples whose relations differ between backends. The corpus reaches
every `kind` in `language/guide.md` § 8.1, an outcome-only row, both slack scopes, a feasible query and an
infeasible variant of each direct-solve rule. A conflict no loosening resolves has no example: every query tried has a
repair. Open defects the corpus shows are in `issues/bugs.md`.

```bash
python3 benchmark/decide/diagnose_examples/run.py
python3 benchmark/decide/diagnose_examples/run.py --queries budget remove_only --backends highs
```
