# Stage 05 — Optimizer: open work

Open work in the optimizer passes. Finished work is in [done.md](done.md). How to work and the checks:
[`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in these todo
files.

## OPT-1 — Move DECIDE below a join that only attaches columns

- **Status.** Not in 1.1 (owner's ruling).
- **Problem.** When the declarations, rules and objective read one join input, and the join neither filters nor
  duplicates that input's rows, `DECIDE` could run on that input and the join could attach the other columns after it.
  `DECIDE` stays above the join, so it carries those columns through its plan.
- **Measured.** The same query written with `DECIDE` above the join and below it, 4M rows joined to 100K. On the fast
  path a top-k per group takes 245 ms above and 114 ms below when two text columns of the other table are selected,
  and 116 and 111 ms when one integer is; a fractional knapsack 431 and 351 ms, a separable query 37 and 32 ms. On
  the solver path, at 200K rows, there is no difference. The user can write the lower form as a subquery.
- **Change.** One transformation rule, proved from declared keys, never from statistics. An inner join needs a foreign
  key that is `NOT NULL`, onto an input nothing filters; a left join needs only a unique key on the other side.
- **Done when.** Plan tests cover the move and each condition that makes it decline.
