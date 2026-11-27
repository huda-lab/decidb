# Work queue: direct solve class R3, continuous quadratic knapsack

Scratchpad. Each line points to a task in a nested todo; details live there. Delete a line when its task ships; delete
this file when it is empty.

Read first: direct_solve/README.md, direct_solve/architecture/rules.md,
direct_solve/rules/r3_quadratic_knapsack/definition.md. Checks: direct_solve/framework/todo.md § How to work any task.

## 1. Shared budget reader (one lane)
- [ ] R3-1 Share R1's budget reader — direct_solve/rules/r3_quadratic_knapsack/todo.md § R3-1

## 2. Rule R3 (one lane, needs: 1)
- [ ] R3-2 Plain rule, one square per row — direct_solve/rules/r3_quadratic_knapsack/todo.md § R3-2 (needs: R3-1)
- [ ] R3-3 Group budgets, `when`, data limits — direct_solve/rules/r3_quadratic_knapsack/todo.md § R3-3
  (needs: R3-2)
- [ ] R3-4 Several decisions in one budget — direct_solve/rules/r3_quadratic_knapsack/todo.md § R3-4 (needs: R3-3)

## 3. Measurement (needs: 2)
- [ ] R3-5 Benchmark against hand plan and Gurobi — direct_solve/rules/r3_quadratic_knapsack/todo.md § R3-5
  (needs: R3-4)
