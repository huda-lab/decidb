# Work queue: direct solve, close-off and the last classes

Scratchpad. Each line points to a task in a nested todo; details live there. Delete a line when its task ships; delete
this file when it is empty.

Read first: direct_solve/README.md, direct_solve/architecture/rules.md. Checks: direct_solve/framework/todo.md
§ How to work any task.

## 1. Close-off (parallel: ONE-PATH-UNPIVOT | DOC-SYNC)
- [ ] ONE-PATH-UNPIVOT Settle R1's one-decision shortcut — direct_solve/framework/todo.md § ONE-PATH-UNPIVOT
- [ ] DOC-SYNC Direct-solve docs that lag the code — direct_solve/framework/todo.md § DOC-SYNC

## 2. Classes (needs: 1) (parallel: O2-1, O2-2 | S4-1, S4-2 | A3-2, A3-3)
- [ ] O2-1 O2 plain rule, balanced sides — direct_solve/rules/o2_monge_transportation/todo.md § O2-1
- [ ] O2-2 O2 benchmark — direct_solve/rules/o2_monge_transportation/todo.md § O2-2 (needs: O2-1)
- [ ] S4-1 S4 plain rule, exactly k items — direct_solve/rules/s4_bottleneck_knapsack/todo.md § S4-1
- [ ] S4-2 S4 benchmark — direct_solve/rules/s4_bottleneck_knapsack/todo.md § S4-2 (needs: S4-1)
- [ ] A3-2 A3 plain rule, products over a box — direct_solve/rules/a3_multilinear_box/todo.md § A3-2
- [ ] A3-3 A3 benchmark — direct_solve/rules/a3_multilinear_box/todo.md § A3-3 (needs: A3-2)

## 3. D1 (needs: O2-1, S4-1)
- [ ] D1-2 Design the split of one DECIDE node into parts — direct_solve/rules/d1_block_decomposition/todo.md § D1-2
- [ ] D1-3 D1 plain rule, a split by decision column — direct_solve/rules/d1_block_decomposition/todo.md § D1-3 (needs: D1-2)
- [ ] D1-4 D1 benchmark — direct_solve/rules/d1_block_decomposition/todo.md § D1-4 (needs: D1-3)
