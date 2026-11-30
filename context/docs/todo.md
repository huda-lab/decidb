# Work queue: direct solve, close-off and the last classes

Scratchpad. Each line points to a task in a nested todo; details live there. Delete a line when its task ships; delete
this file when it is empty.

Read first: direct_solve/README.md, direct_solve/architecture/rules.md. Checks: direct_solve/framework/todo.md
§ How to work any task.

## 1. Owner decisions
- [ ] A3-1 Decide whether to build A3 — direct_solve/rules/a3_multilinear_box/todo.md § A3-1
- [ ] A4-1 Decide whether to build A4 — direct_solve/rules/a4_bounded_least_squares/todo.md § A4-1
- [ ] A6-1 Decide whether to build A6 — direct_solve/rules/a6_rank_one_least_squares/todo.md § A6-1
- [ ] D1-1 Decide whether to build D1 — direct_solve/rules/d1_block_decomposition/todo.md § D1-1

## 2. Close-off (parallel: ONE-PATH-UNPIVOT | DOC-SYNC)
- [ ] ONE-PATH-UNPIVOT Settle R1's one-decision shortcut — direct_solve/framework/todo.md § ONE-PATH-UNPIVOT
- [ ] DOC-SYNC Direct-solve docs that lag the code — direct_solve/framework/todo.md § DOC-SYNC

## 3. Classes (needs: 2) (parallel: O2-1, O2-2 | S4-1, S4-2)
- [ ] O2-1 O2 plain rule, balanced sides — direct_solve/rules/o2_monge_transportation/todo.md § O2-1
- [ ] O2-2 O2 benchmark — direct_solve/rules/o2_monge_transportation/todo.md § O2-2 (needs: O2-1)
- [ ] S4-1 S4 plain rule, exactly k items — direct_solve/rules/s4_bottleneck_knapsack/todo.md § S4-1
- [ ] S4-2 S4 benchmark — direct_solve/rules/s4_bottleneck_knapsack/todo.md § S4-2 (needs: S4-1)
