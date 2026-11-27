# R3 (continuous quadratic knapsack) — open work

R3 splits one shared budget among `REAL` decisions that each want to be near their own best value, a square penalty
per row. The class is in [definition.md](definition.md). How to work and the checks are in
`../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

Every task reads the canonical form. Oriented as a minimization, each row's objective is `K*x^2 + b*x` with one
constant `K > 0` and a row value `b`, and its budget weight is `a`. For a budget price `λ`, each row's answer is
`x(λ) = CLAMP(-(b + λ*a) / (2*K), lo, hi)`. The spend `S(λ) = SUM(a * x(λ))` is continuous and does not increase
with `λ`. It is affine between breakpoints, the prices at which a row reaches a finite end of its box. The plan
finds the `λ` where `S` meets the binding limit and clamps every row there.

## Rulings

- **D1 — numeric policy (owner, 2026-11-27).** R3 follows the framework's "warn and solve" policy. There is no
  certification pass, so the residual checks in `definition.md` § Prototype limitations are dropped. Because `S` is
  continuous, coincident breakpoints need no grouping and no tie key. A running sum over the sorted breakpoints gives
  the true `S` at each of them in any order, because each one changes the slope and the offset together. R3 warns
  with the framework's one number-range warning (`DirectWarnIf`, `DirectBelowNormalRange`) where it divides: by `2*K`,
  and by the slope of the piece that holds the limit.
- **D2 — budget weights of any sign, in R3-2 (owner, 2026-11-27).** `a*x(λ)` never increases with `λ`, whatever the
  sign of `a`: its slope is `-a^2 / (2*K)`. A negative or zero weight therefore changes values in the same pass, not
  the kind of problem (`rules.md` § Keep the layer lean). R3-2 reads the weight from data with any sign, as R1 does,
  and `definition.md` drops "strictly positive" for `a`.
- **D3 — every row keeps its square (owner, 2026-11-27).** A row without the square (the square under a `when`, or
  under the NULL guard of a nullable column) has `K = 0` there. It becomes an R1 item: `S` then jumps at that row's
  price, and the rows tied at the jump share what is left of the budget. R3 declines such a square at plan time, as N1
  does (N1 `done.md` § What it admits). Constants and NOT NULL columns (`DirectSourceFacts`) are admitted.
- **D4 — one curvature for every row (owner, 2026-11-27).** `k*(w*x + t)^2` with a row-valued `w` gives each row its
  own `K` and makes `K = 0` reachable from data. R3 folds `k` and `w` to constants (`DirectFoldConstantSum`), as N1
  does, and declines a row-valued `w`. `SUM(POWER(x - target, 2))`, the common form, has `w = 1`.

## R3-1 — Share R1's budget reader

- **Problem.** R1 reads its budget in its own file (`ProveConstraints`, `ProveBudget`, `ProveBudgetClause`,
  `ProveLimit`, `SameBudgetTerms` in `r1_continuous_knapsack_rule.cpp`). R3 needs the same reading, and a second user
  is the point at which `rules.md` moves a helper to the shared files.
- **Change.** Move the reading to `direct_bound_reader.cpp` as one reader, `DirectReadBudget`, which fills a
  `DirectBudget`: the linear weights, the written clause, the constant interval `[lower, upper]`, the data limits and
  the shared scope. It declines (returns false) exactly where R1 declines today. R1 calls it, and its `Condition`
  holds a `DirectBudget`. List the reader in `../../framework/done.md` and in `../../architecture/readers.md`.
  This is an Extract Function refactor: no behavior changes.
- **Done when.** R1's code holds no budget reading. `./test/decide/run_tests.sh -k "r1 or conformance"` and
  `build/release/test/unittest "[decidb]"` pass with no test edited.

## R3-2 — Plain rule: one square per row, one query-wide budget

- **Problem.** `MINIMIZE SUM(POWER(x - target, 2))` under `SUM(a*x) <= B` takes the solver path. A1 declines the
  budget and R1 declines the square.
- **Change.** Add rule R3 (`r3_quadratic_knapsack_rule.cpp`, `MakeR3QuadraticKnapsackRule()`). It applies to:
  - one row-scoped `REAL` decision with its per-row box from `DirectReadBounds`, ends of either sign or infinite;
  - one objective part from `DirectReadQuadraticPart`, with exactly one square, convex once the part's sign and factor
    are applied, any linear terms in `x`, and per-row constants, and no `when` on the objective or the part;
  - one budget from `DirectReadBudget` with constant limits in any spelling (`<=`, `>=`, `=`, `BETWEEN`, repeated
    clauses), no `when`, no `by` and no `per`.

  The plan:
  1. Each row reads `b`, `a`, `lo` and `hi`.
  2. One aggregate gives `S(0)` and the reachable spend `[S(+∞), S(−∞)]`. Its checks raise the solver's infeasible
     error when the limits cross or miss the reachable spend, and when a box is empty.
  3. If `S(0)` is inside the limits, then `λ = 0`. Otherwise the limit `S(0)` breaks is the target `T`.
  4. Each row with `a ≠ 0` emits its finite breakpoints with their changes of slope and offset. One sort by `λ` and
     one running sum (`DirectRunningSum`) give `S` at every breakpoint.
  5. The piece that holds `T` gives `λ` by one division.
  6. `λ` joins back as R1 joins its price, and each row's answer is the clamp.

  A row the budget does not read (a NULL weight, `a = 0`) takes `CLAMP(-b / (2*K), lo, hi)`. `K > 0` on every row, so
  no query is unbounded. NULL, NaN and infinite values raise or are skipped as on the solver, with the solver's
  messages. Correct `definition.md` to match what the code proves: under D1 the catalogue status is Exact, with no
  § Prototype limitations and no certification line under § Eligibility conditions; D2, D3 and D4 set the
  eligibility lines on `a`, on missing squares and on curvature.
- **Needs.** R3-1.
- **Done when.**
  - The three standard test sets of `rules.md` exist for R3:
    - a `RuleFixture` in `_direct_rule_fixtures.py`;
    - the oracle file `test_direct_r3_quadratic_knapsack.py`, whose check compares the amounts as well as the
      objective, since strict convexity makes them unique;
    - C++ decline cases for each `CheckCondition` branch, and R3's row in `EveryRuleWithItsShapes`.
  - Oracle cases cover:
    - a budget that does not bind;
    - each limit spelling binding;
    - an equality;
    - rows clamped at each end;
    - coincident breakpoints;
    - weights of mixed sign and zero (D2);
    - infinite box ends;
    - the infeasible cases.
  - The worked example returns 3 and 7 under `require`.
  - Every other rule declines R3's shapes.
  - `./test/decide/run_tests.sh -k "r3 or conformance"` and `build/release/test/unittest "[decidb]"` pass.

## R3-3 — Budget per group, a `when` on the budget, and data limits

- **Problem.** A `by` budget, a budget under a `when`, and a limit read from data take the solver path. R1 takes all
  three.
- **Change.** Each budget group finds its own `λ`. The breakpoint sort is partitioned by the group key, and `λ` joins
  back on the key, as R1's price does. A row outside every budget (a `when`, a NULL key) takes its own clamped minimum.
  Data limits come through `DirectBudget` as R1 reads them, so each group takes the MIN of its upper limit and the MAX
  of its lower one.
- **Needs.** R3-2.
- **Done when.**
  - Oracle cases cover:
    - two groups, one binding and one not;
    - a NULL key;
    - a `when` on the clause and inside the sum;
    - a data limit;
    - a group that cannot reach its limit.
  - The conformance fixture gains about 50 groups of `late_errors`.
  - `./test/decide/run_tests.sh -k "r3 or conformance"` and `build/release/test/unittest "[decidb]"` pass.

## R3-4 — Several decisions in one budget

- **Problem.** `DECIDE x(REAL), y(REAL)` with one square on each and one budget over both takes the solver path. R1
  takes several decisions in one budget.
- **Change.** Each (row, decision) is one item with its own `b`, `a` and box. It emits its own breakpoints into the
  same sort and answers in its own column. A decision the budget does not name takes its own clamped minimum. Each
  decision has its own `K`, a constant (D4).
- **Needs.** R3-3.
- **Done when.**
  - Oracle cases cover two decisions with different `K`, a decision outside the budget, and both under a `by` budget.
  - `./test/decide/run_tests.sh -k "r3 or conformance"` and `build/release/test/unittest "[decidb]"` pass.

## R3-5 — Benchmark

- **Problem.** R3's cost against a hand plan and against Gurobi is unmeasured.
- **Change.** Add `r3` and `r3_groups` to `benchmark/decide/direct_solve/queries/` and `hand/`, with the target and
  the weight read from columns. Measure R3's plan against the hand plan and in a Gurobi sweep, as N1's are measured.
  Also measure the planning time of a DECIDE query R3 declines, with direct solve on against off, which should be
  inside noise.
- **Needs.** R3-4.
- **Done when.** `benchmark/decide/direct_solve/run.py --queries r3 r3_groups` runs at the default sizes, and the
  figures are in R3's `done.md`.
