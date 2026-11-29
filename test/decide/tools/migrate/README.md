# Codemods of the test-suite redesign

The scripted edits of the test-suite redesign
([`context/docs/testing/redesign.md`](../../../../context/docs/testing/redesign.md) § Phases). Each edits the test
files from their syntax tree, checks every edited file before it writes anything, and leaves the other lines byte for
byte.

## Phase 1

- `strip_perf.py` removes the per-test timing: the `perf_tracker` parameters and arguments, the statements that call
  it, the stopwatch readings only those statements read, and the imports this leaves unused. A timing that a test
  asserts on stays.
- `strip_markers.py` removes the 37 feature labels that `test/decide/pytest.ini` registered at `42d142acb4`
  (`var_boolean`, `cons_aggregate`, ...), from decorators, `pytestmark` and `marks=`, and the imports this leaves
  unused. The list is frozen in the script. `large_scale` stays.

The scripts stay in the repository so that the step can run again on a newer `master` merged into the redesign's
branch: each then edits only the tests that still carry the timing or a label. The last task of the redesign deletes
this folder once the redesign is merged into `master`.

Run them from the repository root with the test environment's Python, which has Black, timing first:

```bash
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/strip_perf.py test/decide            # dry run
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/strip_perf.py test/decide --write
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/strip_markers.py test/decide         # dry run
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/strip_markers.py test/decide --write
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/strip_perf.py --self-test           # the probes
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/strip_markers.py --self-test
```

A dry run prints a unified diff of each file it would change, then a summary. `--write` runs only when git reports
no unstaged change and no untracked file under `test/decide` outside this folder (staged changes are fine), so
`git diff` afterwards shows exactly the run's edits.
Exit status: 0 when nothing is left to change or the changes were written; 1 when a dry run finds changes; 2 when a
file holds a shape the script cannot prove safe to edit, named by file and line, and then nothing is written.
`--self-test` runs the script on its probe inputs and exits 0 when every probe gives its expected result. The rules
are in each script's docstring.

## Phase 4

`codemod_kit.py` holds what the Phase 4 codemods share: the run over `ROOT/suites`, the self-check of each edited
file (it parses to the tree the rule plans, and a second plan of it changes nothing), Black on the files that were
Black-clean, confined to the lines the edits touched, the clean-tree check of `--write`, the command line and the
self-test. Each codemod is a rule over one file's bytes:

- `p4_mode_cli.py` gives a test the CLI its parametrization names through the fixture `mode_cli`: in a parametrize
  mark, written as a decorator or bound to a module name, whose names hold a parameter that the test fetches with
  `request.getfixturevalue`, that name becomes `mode_cli` with `indirect=["mode_cli"]`, each fetch becomes `mode_cli`,
  and `request` leaves the signature when nothing else reads it. A fetch of anything else stops the run, with its file
  and line.
- `p4_under.py` names the mode a `with_env` call sets with `Mode`: `.with_env({"DECIDB_NATIVE_CONSTRUCTS": "off"})`
  becomes `.under(Mode(native=Native.OFF))` where the dict is a literal of one item that sets a variable of a field of
  `Mode` to a member of its enum, and the module imports `Mode` and the enums from `testkit.harness.config`. Every
  other `with_env` call stays.

They take ROOT as the Phase 1 scripts do, with the same dry run, `--write`, exit status and `--self-test`; ROOT is the
folder that holds `suites/`:

```bash
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_mode_cli.py test/decide            # dry run
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_mode_cli.py test/decide --write
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_mode_cli.py --self-test            # the probes
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_under.py test/decide               # dry run
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_under.py test/decide --write
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_under.py --self-test               # the probes
```

The probes are in `probes/<codemod>/`, one folder per case: its inputs as `X.before`, the files a write must give as
`X.after`, and `expect.json` with the dry run's exit status and texts its output must hold.
- `p4_judges.py` points the tests at the one judge (`testkit/judge/answer.py`): each `.judge(` call on the language
  oracle's `AnrModel` becomes `judge_language(model, answer, clauses, objective)`, and the imports of `judge_rows` and
  `judge` from `testkit/oracle/brute_force.py` move to `testkit.judge.answer` (`judge` as `judge_assignment`). Which
  receiver each `.judge(` call has is read from a recording, `--sites FILE`, that a run writes with a plugin noting
  each call's position and receiver class; a call the recording does not list stops the run.

```bash
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_judges.py test/decide --sites SITES.json          # dry run
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_judges.py test/decide --sites SITES.json --write
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_judges.py --self-test
```

- `p4_twins.py` writes or refreshes the twin modules: a `test_<name>_strict.py` beside each test module whose tests
  reach `compare_solutions`, which runs them again inside `strictly()` (`testkit/plugins/twins.py`). A twin's
  `DEFECTS` and `UNJUDGED` are kept when it runs again, as it does after a merge of `master`.

```bash
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_twins.py test/decide            # dry run
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_twins.py test/decide --write
test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_twins.py --self-test
```

The dry run, `--write`, the exit status and `--self-test` follow the contract above. `suites/tooling/
test_tools_migrate_p4.py` runs the `--self-test` of each Phase 4 codemod.
