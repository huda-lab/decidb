# Work queue: bound-side NaN checks and the HiGHS square lift

Scratchpad. Each line points to a task in a nested todo; details live there. Delete a line when its task ships; delete
this file when it is empty.

Read first: pipeline/05_optimizer/done.md, pipeline/06_model_formulation/done.md. Checks:
direct_solve/framework/todo.md § How to work any task.

Lanes: F1 and F2 run side by side; they share no file.

## F1. Bound-side rewrite (one lane)
- [ ] REWRITE-EXACT-NAN no NaN check on an exact bound — pipeline/05_optimizer/todo.md § REWRITE-EXACT-NAN

## F2. HiGHS square lift (one lane)
- [ ] SQUARE-LIFT a square of shared decisions on HiGHS — pipeline/06_model_formulation/todo.md § SQUARE-LIFT
