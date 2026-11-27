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
  - *(agent, 2026-11-28)* `SkipNullData` tests every column a reducer reads, nullable or not, so before this R3 read
    every `SUM(POWER(x - t, 2))` with a column `t` as guarded. The clause reader now drops the test of a column a
    directly scanned table declares NOT NULL, which is how a NOT NULL column is admitted. A VALUES list, a CTE or a
    join declares nothing, so there the square is admitted only when it reads no column, as in
    `SUM(POWER(x, 2)) - SUM(2*t*x)`.
- **D4 — one curvature for every row (owner, 2026-11-27).** `k*(w*x + t)^2` with a row-valued `w` gives each row its
  own `K` and makes `K = 0` reachable from data. R3 folds `k` and `w` to constants (`DirectFoldConstantSum`), as N1
  does, and declines a row-valued `w`. `SUM(POWER(x - target, 2))`, the common form, has `w = 1`.

## R3-4 — Several decisions in one budget

- **Problem.** `DECIDE x(REAL), y(REAL)` with one square on each and one budget over both takes the solver path. R1
  takes several decisions in one budget.
- **Change.** Each (row, decision) is one item with its own `b`, `a` and box. It emits its own breakpoints into the
  same sort and answers in its own column. A decision the budget does not name takes its own clamped minimum. Each
  decision has its own `K`, a constant (D4).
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
