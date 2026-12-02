# Unbounded

> Router terminal: **failed → unbounded** (`find ray` → report). See `../router/done.md`.
> Reached only under the `DIAGNOSE` prefix — nothing else starts the engine.

The objective improves without limit — the feasible region is too *open* in the
improving direction. The fix is forced (the user must add a bound or correct a
sign; you cannot relax your way out), but the diagnosis is rich: it **names the
exact variables escaping to infinity** and **prescribes the forced remedy** (add
an upper bound) without inventing the cap value.

Shared plumbing it builds on (the trigger, provenance, the reporting relation) is in
`../foundations/done.md`. A genuinely-unbounded solve reaches the engine as a clean
`UNBOUNDED`: the solve facade first settles an ambiguous "infeasible *or* unbounded" with a
zero-objective feasibility probe (`../foundations/done.md`, "Structured solver result").

## Ray extraction (portable box-LP)

To name escapers we need a recession ray — a direction the solver can travel forever
improving the objective. Rather than depend on solver-specific ray APIs, DeciDB
extracts one with a portable LP built over the prepared `SolverModel`
(`BuildUnboundedRayFallbackModel`, `probe_models.cpp`). For variables `d` over
the model's columns:

```
minimize    cᵀd                the model's own objective (every model is a minimization)
subject to  Aⱼ · d  {≤,=,≥} 0   for every linear row j, and the linear part of every quadratic row
                                 (its sense preserved, RHS homogenized to 0)
            dᵢ = 0               where column i appears in a non-linear part
            0 ≤ dᵢ ≤ 1          where the upper bound is open (uᵢ ≥ DECIDE_EFFECTIVE_INFINITY)
            −1 ≤ dᵢ ≤ 0         where the lower bound is open (lᵢ ≤ −DECIDE_EFFECTIVE_INFINITY)
            −1 ≤ dᵢ ≤ 1         where both are open
            dᵢ = 0               where both are finite (that column cannot escape)
            d continuous         (integrality relaxed)
```

The model is a minimization, so the box-LP reads its `c` as it is, and an improving direction
has a negative value `cᵀd`. Homogenizing every row to RHS `0` keeps only the recession cone of
the feasible region; the unit box on each open side (the recession cone of the column box) makes
it bounded so the LP terminates, and a column with both bounds finite is fixed to `0`. A column
falling toward −∞ is named as one rising toward +∞ is, and its remedy is a floor
(`buy >= <floor>`) where a rising one's is a cap.

A model with a non-linear part gets the same LP, with every column in one held still at `0`: a square
or product in the objective or a row, a general constraint a backend states natively (its result and
arguments), and an indicator constraint (its binary and its row). Along such a ray every non-linear
part keeps its value, so a feasible point moved along it stays feasible and the objective changes by
its linear part alone. The ray is a direction of the recession cone, never one a relaxation invents.
It can miss an escape that runs through a non-linear part: a runaway inside a square finds no ray.
When a model escapes both ways (`MAXIMIZE SUM(POWER(x, 2) + y)` with `x` and `y` open), the finding
names only the linear runaway (`y`); a bound on it leaves the other.

A recession ray exists iff this LP is `OPTIMAL` with an improvement `−cᵀd` > `DIAGNOSTIC_RAY_EPSILON`;
then `d` is the ray and its nonzero entries are exactly the escaping columns. The ray
is attached to `SolverResult::ray` only in that case. The builder, solver and engine share
both thresholds ("Shared diagnostic constants" in `../foundations/done.md`). Ray extraction
is gated (`SolveModelOptions::extract_unbounded_ray`) and armed only by the statement's
`DIAGNOSE` prefix, so an unprefixed failure pays nothing. A ray that names no user decision
reports the outcome alone (see "How the failure is surfaced" below).

**Suspect filtering is free:** because the box-LP fixes finite-UB columns to 0, a
non-zero ray entry *is already* the type/sign/bound-filtered set of suspects — no
extra filter needed.

## Naming the escaping variables

The ray gives non-zero entries per solver *column*. The `DiagnoseUnbounded` engine collects the columns with
`|ray[i]| > DIAGNOSTIC_RAY_EPSILON`, maps each back through the `ColumnProvenance` map (variable provenance,
`../foundations/done.md`), keeps the `USER` columns, and groups them by `decide_var_idx`. Each decision keeps the
direction of its first moved column and the set of its escaping **instances** (`ColumnProvenance.instance`: the row
for a decision per row, the class for a keyed decision). An auxiliary column is skipped: it has no declaration to
quote and is bounded by what it computes. A ray whose moved columns are all auxiliary names no decision, and the engine
returns an invalid diagnosis.

**Only user variables escape in practice (verified, both backends).** Auxiliary
variables are structurally bounded — ABS Big-M and bilinear McCormick require
finite bounds (they error before the solver), and MIN/MAX/`<>` indicators are
BOOLEAN `[0,1]`. So skipping them loses no runaway in practice.

## The output relation

`BuildUnboundedDiagnostic` writes one row per escaping decision (columns in `../../language/guide.md` §8.1):

- `clause` is the decision's declaration, rebuilt by `PhysicalDecide::BuildVarDeclarations` in the echo style of a
  clause: `per routeID: ship(INT)` with the key as written after `per`, `per (): x(REAL)` for one decision for the
  query, `x(BOOL)` for one per row. The type prints `BOOL`, `REAL` or `INT`.
- `repair` is the bound to add, under the same `per`, without an invented value: `per routeID: ship <= <cap>` for a
  decision that rises, `buy >= <floor>` for one that falls.
- `kind` is `add bound`; `objective` is NULL; no final row follows.
- `applies_to` is `EscapingInstances` (`decide_diagnostic_engines.cpp`): `all` when the ray moves every instance that
  has a column, else each escaping instance in instance order, joined by `, `. A keyed decision's instance prints as
  its class's key values (`KeyValuesText`: `T1`, a composite key in parentheses, `'a, b'` where the bare text would be
  misread), read from
  `KeyedMapping::class_values`, which the model emitter fills under `DIAGNOSE` from the values the descent keeps
  for each class (`DecideDescent::DecisionKeyValues`, spelled by `Label`). A decision per row prints its rows counted
  from 1.

The bound applies to the instances that run away and no others. It is a scoped *addition* that names a decision,
never a claim that some clause's `when` is too narrow (see the load-bearing limit below).

## How the failure is surfaced (error messaging)

All failure text follows one rule (the **"user-facing output is for SQL users"**
principle): one line naming the state + the smallest fix, no solver/LP jargon, no
bullet-list lectures, no meta-commentary on how the diagnosis was derived. Detail
lives in the opt-in relation, not the error.

- **Without the prefix, the state and nothing more.** An unprefixed unbounded solve
  throws the static error (`ThrowDecideSolveError`, UNBOUNDED branch,
  `ilp_solver.cpp`): *"the DECIDE query is unbounded"*. No variable is named, because naming it means
  extracting and walking the ray — work the user did not ask for. The message states the
  outcome and stops: `DIAGNOSE` is the feature that proposes an edit.
- **Under the prefix, no error at all.** The findings are the statement's answer, so the
  query returns rows rather than raising.
- **No clause-blame caveat in the message.** The limit (a missing bound and a
  flipped-sign constraint share a recession direction) answers a question a SQL user has
  not asked and would spend the most prominent line on a limitation rather than the fix,
  so it lives in "Load-bearing limit" below, not in the user's error.
- **The outcome alone when diagnosis ran but named nothing.** A content-free unbounded solve (a runaway inside a
  non-linear part, no ray at all, or a ray that moves internal auxiliaries only) still needs a result. It must not
  come back empty, so `UnboundedTerminal` (`decide_diagnostic_terminals.cpp`) reports one row holding only the outcome
  (`BuildOutcomeDiagnostic`): `unbounded`, or `infeasible or unbounded` when the solve's status stayed ambiguous. The
  row carries no reason text: `DIAGNOSE` names edits, and a row that names none says only how the query ended.

## Load-bearing limit — names a variable, not a guilty clause

The ray identifies a *missing* bound. It can name the runaway variable but
**cannot** finger a single guilty clause: a flipped-sign constraint is
mathematically indistinguishable from an absent one. So any clause-level output
can only ever be *context* ("`x` appears in clauses 2, 5; none cap it"), never
blame. This limit is **not** surfaced in the user error (a SQL user needs the fix, not the caveat); it is recorded here because
it bounds any clause-aware enrichment of this engine.

## Tests

Differential vs `oracle_solver` / pinned scenarios:
`test/decide/suites/diagnose/test_unbounded_variables.py` (REAL var,
INTEGER/MILP via the HiGHS `INF_OR_UNBD` path, MINIMIZE improving direction, a falling decision's floor,
multi-var dedup, a partial escape of a decision per row listing its rows, the paper's Figure 8 and a keyed partial
escape listing its key values (`T1, T3`), each with the oracle confirming the status with and without the caps,
runaways inside and outside non-linear parts, and state-only unprefixed failures) ·
`test/decide/suites/workloads/test_diagnose.py` (TPC-H: the AIR rows of a partial escape, a total escape over 1000
rows) · `test/decide/suites/diagnose/test_infeasible_findings.py`
(the flat relation's schema and types, and that the diagnosis does not outlive its
statement) · `test/common/test_decidb_diagnostic_engines.cpp` (`DiagnoseUnbounded`: the escaping rows `1, 2` and
`all`, a falling decision's floor, a ray through an auxiliary only; plus the renderer and the statement-scoped
handoff) · `test/common/test_decidb_probe_models.cpp`
(ray fallback: full-support ray, finite-UB zeroing, row-sense
preservation, integrality relaxation, opt-in attachment) ·
`test/common/test_decidb_variable_provenance.cpp` (USER/AUX/GLOBAL_AUX resolution).
