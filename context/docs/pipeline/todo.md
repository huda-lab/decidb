# Pipeline — open architectural work

Changes that cross every stage. The rulings in force are in [`decisions.md`](decisions.md). How to work and the
checks: [`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any task in these todo
files.

## The pipeline review's findings (CLN)

A review of the eight stages listed what can go. R51 to R55 of [`decisions.md`](decisions.md) rule on it: all of it is
done before 1.1.0. Each task is one commit or a few, with its tests and docs. A task keeps the answers and the models
the same unless it says otherwise; a golden that changes is read before it is regenerated.

### CLN-1 — Two gaps in the binder's checks
- A volatile function in a frame's order key or `else` is accepted (`sum(from first to last: x) over (random())`). One
  `EnumerateExpressions` replaces the three loops that list the places.
- `norm(x * sum(v) by (g), 1)` is refused while `count(v)` runs (R54). `ContainsDecideAggregate`, a walk that lists four
  expression classes, goes.

### CLN-2 — No early refusal of a bound outside the domain (R53)
- `PhysicalDecide::CheckDecisionDomains`, `DecideModelEmitter::CheckDomain`, the tree's `domains`,
  `DecideRefuseDomain`, `DecideWrittenBox`, `member_singleton_row_bounds`, `lifted_floor_k`, and the direct rules'
  `DirectContradictsDomain` go. Such a query is infeasible, and `DIAGNOSE` repairs it.

### CLN-3 — Binder: one dispatch, one walk per rule
- One operand dispatch in `DecideBinder` in place of the constraints' and the objective's copies.
- One walk for "only data may stand here"; one set of decision names; a key resolves straight into `DecideKeyElement`; a
  range frame binds its reducer once.
- State nothing reads goes: `decide_sense`, `decide_index`, `DecideKey::written_as_by`,
  `KeyedScopeInfo::scoped_variable_indices`, the null guards of a context that is never null.

### CLN-4 — Grammar and transformer: each action once
- One helper for the three `decide_tail` actions, one word test, no `PGDecideClause::location`, and the DECIDE part of
  `transform_select_node.cpp` in a function of its own.

### CLN-5 — One way to canonicalize a clause
- One in-place function for a clause, read by the plan, `LogicalDecide` and the tree. The canonicalizer reads
  `BoundDecide` alone. `PlanDecide` collects through `EnumerateExpressions`. The shape has one enum.
- Helpers that copy another go (`ReferencesDecideVariable`, `HasDecision`, `StripCasts`), and parameters only passed on.

### CLN-6 — Execution: state and branches nothing reads
- `ReadAbsence`'s unreachable branches and the list of lists with one entry; `when_condition`; `DecideBody::kind` and
  `order`; the identity selection in `Store`; four hand-written program pushes; a full mask where nothing is absent;
  `CoefficientColumn`, a `vector<double>` in every use but one; the restatements in `DecideTree::Verify`.

### CLN-7 — An F node reads each row once
- A row reaches an F node as a root and again under each reader, so `sum(abs(x - 15)) by (g)` over 4 rows holds 8
  entries. The reader's edge becomes a dependency. Then per-row nodes store no signature, the signature's layout is
  worked out once, and the constructor of `DecideDescent` takes one walk. Measured on Q10.

### CLN-8 — Formulation: what aliases, carries nothing or predates its replacement
- `FormulationBox`; the column labels, `indicator_col` and the binary of a collapsed `<>` (a golden loses a column);
  `global_obj_coeffs` and `global_bounds_unbounded`; the ABS operand rows held twice; the third derivation pass that
  only refuses.
- `DemandedAuxReach`, if every DIAGNOSE test agrees on both backends without it.
- One expander for `<>`, row by row (goldens may change).

### CLN-9 — Solver and elastic engine: one of each
- `SolveModel` calls `SolveOnce` and the solution is not copied; Gurobi's readback takes one reader; `BuildElasticModel`
  walks one list of rows; `TierBudget::active` goes.

### CLN-10 — Docs and comments that state what the code does not
- The review's lists, checked one by one, after the code tasks.
