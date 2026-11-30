# Testing — open work

Open work on the test suites. How the suite is built is [design.md](design.md); coverage that exists is in
[coverage.md](coverage.md), [inventory.md](inventory.md) and [citations.md](citations.md). How to work and the checks:
[`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any task in these todo files.

## TK-1 — A mutant counts as killed only when an adapter rejects it

- **Problem.** `testkit/judge/mutants.py` counts a mutant as killed when `assess()` returns any finding, not when the
  adapter that judges that kind of reference would raise. M4 on an enumerated reference yields only a MEMBER finding,
  which `judge_rows` exempts, so a kill is counted that `judge_rows` would pass. No mutant plants a NaN, inf or NULL
  cell, a value at the tolerance edge, or a wrong row count, and `judge_language`'s one-value and NULL-on-a-row-in-no-
  class checks have no mutant.
- **Change.** Count a kill only when the adapter of the reference's kind raises; add mutants for the cases above.
- **Done when.** `./test/decide/run_tests.sh -k test_testkit_judge -p testkit.plugins.judge_mutants` passes, and
  removing the adapter check a mutant targets makes that mutant survive.

## TK-2 — The scope judge states an empty sum and a NULL bound as the language does

- **Problem.** `ScopeModel.judge` (`testkit/cases/scoped.py`) judges through the language oracle, which states no
  instance for a `SumClause` whose decision is on no row (`testkit/oracle/language.py`), so `SUM(x) >= 5` over no row
  accepts any answer where the guide makes it infeasible (`0 >= 5`). A `RowClause` with a NULL bound or coefficient is
  skipped. No suite reaches either today.
- **Change.** The language oracle states the empty sum's instance as `0 sense rhs`, and a NULL in a row clause as the
  guide's NULL rule states it.
- **Done when.** A tooling case of each passes in `suites/tooling/test_testkit_scoped.py`, and
  `./test/decide/run_tests.sh -k "scoped or language_oracle"` passes.

## TK-3 — A strict twin fails when its strict judgment is undecided

- **Problem.** A twin passes when its completion is undecided (`testkit/judge/answer.py`, step 4) or the pairing went
  unchecked (`Placement.unchecked_pairing`, `testkit/judge/alignment.py`); the only guard is that some strict judgment
  ran (`testkit/plugins/twins.py`). A twin's `DEFECTS` entry turns any `JudgeFailure` into an xfail, not only its named
  defect, and the skip audit does not count xfails.
- **Change.** An undecided completion or an unchecked pairing fails the twin; a `DEFECTS` xfail matches its defect's
  finding; the skip audit reports xfails beside skips.
- **Done when.** `./test/decide/run_tests.sh -k "twins or strict or skip_audit"` passes, with a tooling case for each
  path.

## TK-4 — Product hooks that would shorten the tests

- **Problem.** Tests infer from text what answered a query, read model dumps as text, and keep lists of backends, rules
  and settings that they check against the binary's strings and the source.
- **Change.** Three product changes, each its own task in the owning stage once taken up: a machine-readable line
  naming what answered a query (Gurobi, HiGHS or a direct rule), as `DECIDB_STATUS` does for the terminal status; a
  JSON model dump beside the text one; a SQL listing of backends, rules and settings.
- **Decision needed.** Whether any of the three is worth its product surface.
- **Recommendation.** The answering-path line first: it replaces string matching in the direct-solve and backend
  tests.
