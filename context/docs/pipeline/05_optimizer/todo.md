# Stage 05 — Optimizer: open work

Open work in the optimizer passes. Finished work is in [done.md](done.md). How to work and the checks:
[`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in these todo
files.

## REWRITE-EXACT-NAN — No NaN check on a bound of an exact type

- **Problem.** The bound-side rewrite (`decide_rewrite_rhs_bounds.cpp`, `NanCheck`) adds a row check
  `isnan(CAST(supply AS DOUBLE))` for a bound read from an `INTEGER` or `DECIMAL` column, which can hold no NaN. The
  check never fires, and each check costs a direct-solve rule a read of the source (the rule driver gates a read on
  every row check). Repro: plan `SUM(flow) by (s) = s.supply` with `supply INTEGER` and print `decide.value_checks`.
- **Change.** Add a NaN check only for a bound whose type can hold NaN (`FLOAT`, `DOUBLE`), read through casts.
- **Done when.** A test shows an `INTEGER` and a `DECIMAL` bound carry no NaN check and a `DOUBLE` one does; the NaN
  error texts are unchanged. `./test/decide/run_tests.sh -k "bound_side or nan"` and
  `build/release/test/unittest "[decidb]"` pass, and the golden diff, if any, is inspected before regeneration.
