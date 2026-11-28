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

## R3-6 — Sum the group totals outside the window

- **Problem.** `r3`'s latency is four times the hand plan's at the same CPU, and the plan gains nothing from more
  threads (`done.md` § Performance). Its one window over the unpartitioned events takes the running intercept and
  slope and the group totals (the spend at price 0, the piece before the first event, the data limits) as
  `SUM(...) OVER ()`; the hand plan sums its totals in an aggregate apart. Over 1.6M events on a loaded machine (best
  of 5, 11 threads), two running sums took 0.73 to 1.29 s, the same with three `SUM(...) OVER ()` totals beside them
  never under 3.63 s, and the running sums with the totals from an aggregate 0.74 to 1.75 s. The runs without totals
  varied threefold, so the cause is likely, not proved: measure on a quiet machine first.
- **Change.** Take the totals out of the window: a hash aggregate on the group key (or an ungrouped one) over P5's rows,
  joined to the window's events on the key, as the hand plan joins `b`. Q then reads them from the join. Measure that
  the extra aggregate and join cost less than the parallelism they win, on `r3` and `r3_groups`, before keeping it
  (`../../framework/todo.md` § Small gains).
- **Done when.** `run.py --compare --sf 1 --queries r3 r3_groups` shows `r3`'s latency near the hand plan's and no
  CPU loss on `r3_groups`; `run_tests.sh -k "r3 or conformance"` passes.
