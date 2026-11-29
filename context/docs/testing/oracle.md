# Test oracles

Pytest-based differential testing framework that validates DeciDB's DECIDE clause
by comparing its output against hand-written ILP models formulated in
**gurobipy** (no SQL parsing on the oracle side, no dependence on DeciDB's own
solver or optimizer).

Located at `test/decide/`.

---

## 1. How It Works

```
                       ┌──────────────┐
  DECIDE SQL ─────────►│   DeciDB CLI │──► rows (variable values)
                       └──────────────┘
                              │
                              ▼
                       ┌──────────────┐
  same data ─────────►│ gurobipy ILP │──► objective + variable vector
  (via duckdb_conn)    └──────────────┘
                              │
                              ▼
                   compare_solutions(...) — objective AND vector
```

Each correctness test:
1. Runs a DECIDE query through the native DeciDB CLI (`build/release/decidb`)
   via `decidb_cli.execute(sql)` and captures the output `(rows, cols)`.
2. Fetches the same underlying data via `duckdb_conn` (vanilla `duckdb`
   against a separately-generated TPC-H database, `_tpch_oracle.duckdb`).
3. Builds an equivalent ILP in gurobipy via the `oracle_solver` fixture.
4. Solves it.
5. Calls `compare_solutions` which checks (a) that DeciDB's objective
   (computed from its variable values) matches the oracle's `objective_value`
   within tolerance and (b) that the decision-variable vector matches row
   by row. The returned `ComparisonResult.status` is `"identical"` when both
   match and `"optimal"` when objectives agree but the vectors differ (an
   alternate optimum at the same objective value).

Forbidden: analytical / hand-computed closed-form assertions like
`expected = {1: 10.0, 2: 20.0, 3: 30.0}`. Those only check the instance the
author thought through; an encoding bug that happens to coincide with the
expected answer passes silently. The oracle must be an independent
gurobipy formulation. It states each constraint as the query writes it
(`x + 3 <= 10` is the row `x <= 10 - 3`, a data column is that row's number),
never the constraint's worked-out solution as a variable bound, and a strict
comparison through the scope oracle, which reads it as the language does.

---

## 2. Directory Structure

```
test/decide/
├── run_tests.sh               # Virtualenv manager + gurobipy pre-flight + test runner
├── conftest.py                # Fixtures
├── pytest.ini                 # Marker registration, --strict-markers, pythonpath, the testkit plugins
├── requirements.txt           # duckdb, gurobipy, pytest
├── _tpch_oracle.duckdb        # Vanilla TPC-H DB for duckdb_conn (gitignored)
├── .gitignore
│
├── testkit/                   # The test kit: its layers, their import check, and plugins/ (the skip audit, §3.8,
│                              # and the oracle cache's session, §3.4); oracle/ holds the oracle and its cache
│                              # (cache.py), the suite's named tolerances (tolerance.py, §3.2) and a recorded
│                              # model read at an answer (evaluate.py, §3.2), and oracle/solvers/gurobi.py
│                              # replays a model in gurobipy; judge/ holds the one judge of an answer (answer.py,
│                              # with its alignments, alignment.py, and references, reference.py, §3.2) and the
│                              # mutants of its references (mutants.py); plugins/judge_mutants.py judges the suite's
│                              # answers against them when a run loads it with -p; plugins/twins.py builds the twin
│                              # modules and judge/strict.py their strict judgment (§3.2)
├── tools/                     # Scripts of the suite's redesign; migrate/ holds the codemods of Phases 1 and 4;
│                              # inventory.py and citations.py write inventory.md and citations.md
├── results/                   # oracle_cache.v2.json and run logs (gitignored)
└── suites/                    # The tests, one folder per kind of promise; test_<name>_strict.py beside a test
                               # module is its twin (§3.2)
    ├── language/              # What a query means: scope_cases.py, the deck's relations and the scope suites'
    │                          # helpers (§3.9), and cases.py, the ANR fixtures
    ├── pipeline/              # How each stage keeps its contract, one folder per stage
    ├── direct/                # Direct solve; its helpers oracle_common.py, differential.py and rule_fixtures.py
    ├── diagnose/              # DIAGNOSE; relation.py drives the DIAGNOSE relation
    ├── messages/ robustness/ workloads/
    └── tooling/               # The suite's own code: the test kit, the oracles, the CLI wrapper and the tools
```

---

## 3. Infrastructure Components

### 3.1 Solver Abstraction (`testkit/oracle/`)

The code lives in `test/decide/testkit/oracle/`.

**`model.py`** — Shared enums and result type:
- `VarType`: BINARY, INTEGER, CONTINUOUS
- `ObjSense`: MAXIMIZE, MINIMIZE
- `SolverStatus`: OPTIMAL, INFEASIBLE, UNBOUNDED, etc.
- `SolverResult`: status, objective_value, variable_values dict

**`recorder.py`** — `RecordingSolver`, the class tests build oracle models through:
```python
create_model(name)
add_variable(name, var_type, lb=0.0, ub=None)
add_constraint(coeffs, sense, rhs, name="")                    # linear, sense ∈ {"<=", ">=", "="}
set_objective(coeffs, sense)                                   # linear
set_quadratic_objective(linear, quadratic, sense, constant=0.0)
add_quadratic_constraint(linear, quadratic, sense, rhs, name="")
add_indicator_constraint(indicator_var, indicator_val,
                         coeffs, sense, rhs, name="")          # Gurobi-native, Big-M-free
solve(time_limit=60.0)                                         # Returns SolverResult
```

`quadratic` is a dict `{(var_i, var_j): coeff}`. Diagonal entries produce
`x²`; off-diagonal produce bilinear `x·y`. Symmetric entries are
merged by the recorder. When any quadratic term is present the
replay sets `NonConvex = 2`, which lets Gurobi
handle convex, concave, and non-convex QP/QCQP uniformly.

**`testkit/oracle/recorder.py`** — `RecordingSolver`: each build call checks its arguments
as the gurobipy wrapper did and records them in a `RecordedModel` (`testkit/oracle/model.py`); `solve()` answers from
the cache (§3.4) when it holds the model's key, else from its backend.

**`testkit/oracle/solvers/gurobi.py`** — `GurobiBackend` replays a recorded model in
`gurobipy.Model` (gurobipy 12.x). Linear
constraints are added with the `addConstr(tc)` form, since Gurobi 12 has no
expression/sense/rhs overload. Quadratic
objectives build a `QuadExpr`; quadratic constraints go through
`addQConstr`. Indicator constraints use `addGenConstrIndicator` — a
native implication that does not require a hand-picked Big-M.

**`get_solver()` (`recorder.py`)** returns a `RecordingSolver` over `GurobiBackend` with no cache, so each solve
replays its model. If gurobipy is not installed, it raises `ImportError` with a clear message; an expired
licence raises gurobipy's `GurobiError` when the first solve starts its environment. On a host with no licence
file, gurobipy starts on the size-limited licence its wheel bundles, and a model past that licence's limits
raises `GurobiError` at its solve. HiGHS is not a fallback
on the oracle side; the separate DeciDB CLI-side HiGHS backend documented
in `../pipeline/07_solver/done.md` is unrelated.

### 3.2 Comparison (`testkit/judge/answer.py`)

The code lives in `test/decide/testkit/judge/answer.py`.

**`compare_solutions(decidb_rows, decidb_cols, oracle_result, oracle_data, decide_var_names, coeff_fn=None, tolerance=1e-4, decidb_objective_fn=None) -> ComparisonResult`**

Checks both the objective value and the decision-variable vector; every new
correctness test uses it.

- For linear objectives, pass `coeff_fn(row) -> {var_name: coefficient}`. The
  DeciDB objective is computed as `Σ (row[var] × coeff_fn(row)[var])` over
  rows × variables.
- For non-linear objectives (QP/QCQP), pass
  `decidb_objective_fn(rows, cols) -> float` which evaluates the objective
  directly on DeciDB's variable values — e.g. for
  `MINIMIZE SUM(POWER(x - t, 2))` compute `Σ (x_i - t_i)²` from the rows.
  When the oracle uses `set_quadratic_objective` without a `constant`, the
  oracle's reported `objective_value` omits the `Σ t_i²` term; the
  `decidb_objective_fn` should subtract the same constant so both sides
  match.

Returns a `ComparisonResult` with:
- `status`: `"identical"` (objective + vector match) or `"optimal"`
  (objective matches but vector differs — alternate optimum).
- `decidb_objective`, `oracle_objective`, `decidb_vector`, `oracle_vector`.

Raises `AssertionError` if objectives differ beyond `tolerance`. Typical
tolerance is `1e-4` (`ORACLE_GAP`) for linear problems; QCQP with tight
`POWER(expr, 2) <= 0` (equality-via-quadratic) constraints may need `5e-2` (`SQUARE`):
the constraint holds only up to Gurobi's feasibility tolerance (~1e-6), which
propagates into the objective, while a real encoding bug differs by orders of
magnitude. `suites/language/functions/test_quadratic_constraints.py` is the in-place example.

**Named tolerances (`testkit/oracle/tolerance.py`).** Each name is a number, named by the source of error it allows
for, so checks with one reason read one number. A check keeps its form and takes its number by name: the name whose
value equals its number and whose reason fits its two sides. The names whose reason is the oracle
(`ORACLE_INTEGRALITY`, `ORACLE_GAP`, `SQUARE`, `WHOLE`, `BIG_M`) fit only a check with the oracle on one side. A check
that no name fits keeps its number.

| Name | Value | The error it allows for |
|---|---:|---|
| `ULP` | 1e-12 | a direct-path closed form against the same formula in Python |
| `FLOAT` | 1e-9 | the same numbers summed or evaluated in another order (SQL against Python, two plans); DeciDB's own allowance, `DECIDE_ROUNDED_BOX_RELATIVE_TOLERANCE` |
| `SOLVER` | 1e-6 | DeciDB's feasibility and integrality tolerances and HiGHS's `mip_abs_gap`: a DeciDB solve against a literal, brute force, or another of DeciDB's paths or backends |
| `ORACLE_INTEGRALITY` | 1e-5 | the oracle's integrality tolerance, Gurobi's default `IntFeasTol` |
| `ORACLE_GAP` | 1e-4 | the oracle's MIP gap, Gurobi's default `MIPGap` |
| `QUADRATIC` | 1e-3 | Gurobi's barrier stop on a quadratic constraint, where an exact 0 comes back as 0.001 |
| `SQUARE` | 5e-2 | a square held at zero, which holds to the square root of the feasibility tolerance per term |
| `WHOLE` | 0.5 | a whole-number objective against the oracle's, which can sit off a whole number by its integrality tolerance |
| `BIG_M` | 1.0 | the oracle's integrality tolerance times a big-M near 1e5, which TPC-H's money brings to MIN/MAX and bilinear rows |

Beside the nine names the module holds `L0`, the default of `decide_l0_tolerance` (`norm(e, 0)` counts a row when
`|e| >= L0`), which `suites/tooling/test_testkit_judge.py` checks against the binary; a register of constants measured
on one direct-solve rule's cases (`N1_BALL`, `N1_DIRECT_BALL`, `N1_OBJECTIVE`, `R4_OBJECTIVE`, `A2_SUBNORMAL`, and
`N1_SOLVER`, twice `QUADRATIC`), kept at their measured values; and `TWO_GAPS`, the room of an objective where DeciDB
and the oracle each stop within the oracle's gap of the optimum, `Rel(2 * ORACLE_GAP, QUADRATIC)`.

The forms: `Abs(t)` holds when `|actual − expected| <= t`; `Scaled(t)` when the difference is at most
`t · max(1, |expected|)`; `Rel(r, floor)` when it is at most `max(r · |expected|, floor)`, which is
`pytest.approx(expected, rel=r, abs=floor)`. `holds(difference, sense, room)` decides a row, `difference` being its left
side minus its right side: `<=`, `>=` and `=` hold within `room`; `<`, `>` and `<>` must clear 0 by more than `room`.
With `room` = `SOLVER` it is the language oracle's rule (`AnrModel.holds`, `testkit/oracle/language.py`).

**A recorded model at an answer (`testkit/oracle/evaluate.py`).** `evaluate(model, values, half_widths)` reads a
`RecordedModel` at the values of its variables, given by name, and returns a `ModelEvaluation`:

- A row whose variables all have a value becomes a `RowCheck`: its position, its label (else `row <i>`), its two sides,
  its sense, its scale `max(1, |rhs|, Σ|term|)` and its room. The room is `SOLVER` times the scale (`QUADRATIC` on a
  row with a quadratic term), plus the room rounding brings.
- A row that reads a variable without a value (a helper the answer does not show) is pending.
- An indicator row is checked only when its indicator is at its value within `SOLVER`; otherwise it is in neither
  list.
- The objective is its value at the values, with its rounding room. It is `None` while it reads a variable without a
  value, and 0 when the model has no objective.
- A value printed to `k` places stands for the interval of half-width `h = 0.5·10^-k` around it (interval arithmetic).
  It moves a linear term `c·v` by up to `|c|·h` and a product `q·a·b` by up to `|q|·(|b|·hₐ + |a|·h_b + hₐ·h_b)`. Only
  the half-widths given get room, so a rounding that is not declared gets none.
- Where two variables share a name, the name's value goes to the newer one, as the replay reports values; the older
  has none.

`fixed_copy(model, values, half_widths, owned=, leave_out=, moved_out=True)` is the model solved to find values for
the helpers an answer does not show (a completion). Each owned variable is fixed: an INTEGER or BINARY one to
`round(v)`; a continuous one to `v`, or, when it has a half-width, to the box `[v − h, v + h] ∩ [lb, ub]`. Each helper
keeps its type and bounds, and the objective stays. Each row but those in `leave_out` is kept as recorded with
`moved_out=False`, and otherwise moves out by its room over the terms of owned variables, an equality becoming the two
rows of its range. `audit_fixed_copy` checks a copy by its properties: the model's variables in order with their types,
each owned variable held within its rounding of its value, each helper as recorded. Anything else raises
`RuntimeError`, since a copy that leaves an owned variable free lets the solver repair the answer.

`with_flipped_sense`, `without_row`, `with_bound` and `with_flipped_objective` each change a model in one stated way,
making a mutant of it (mutation testing). `suites/tooling/test_testkit_judge.py` tests both modules.

**The one judge (`testkit/judge/answer.py`).** `judge(answer, reference, align, origin=, objective_tolerance=,
restated_objective=, objective=, checks=)` judges DeciDB's answer against a reference in five steps, tells each
judgment listener (`add_judgment_listener`) of the `Judgment`, and raises a `JudgeFailure` (an `AssertionError`) with
the findings whose `Check` is in `checks`; with `checks=frozenset()` it raises nothing and returns the `Verdict`.
`assess` is the same five steps with no listener and no raise. An `Answer` is the answer's columns and rows, with the
columns a query prints rounded (`rounded={"x": 4}`), whose cells stand for the interval of half a unit of their last
place.

| Step | Checks | Rule |
|---|---|---|
| 1 Align | `ALIGN` | The alignment places each cell of its decisions on a variable: a value on a name the reference has, a NULL on none, each owned name given. A recorded reference adds the prefix guard: a recorded name the alignment does not own, but that a decision or an answer column `c` names (`c`, `c_...`, `c` and digits), is a finding, not a helper. |
| 2 One value | `ONE_VALUE` | The cells on one variable agree. |
| 3 Domain | `WHOLE`, `BOUND`, `MEMBER` | Each value is whole for an INTEGER, 0 or 1 for a BINARY, within its bounds and in an enumerated domain. |
| 4 Constraints | `CONSTRAINT`, `COMPLETION` | Every constraint of the reference holds at the answer's values. |
| 5 Objective | `OPTIMUM`, `RESTATED`, `RESTATEMENT` | The objective reached against the optimum, within the call's tolerance and the rounding's room; a restated objective (the test's own) against the optimum at the call's tolerance, and against the one reached. |

Each step runs when the steps before it found nothing, so the first finding is the first thing wrong; a `BOUND` or
`MEMBER` finding, which leaves a value a value, lets steps 4-5 run.

The alignment (`testkit/judge/alignment.py`) is the test's statement of its row key: `by_template({"x": "x_{row}"})`
names a cell's variable from its row; `by_data(oracle_data, decisions)` pairs DeciDB's rows with the oracle's data by
rank, as `compare_solutions` does, and checks the count and each pair's data; `unaligned(reason)` places nothing;
`combine` and `mapped` join or hand-write alignments. A template owns the names that match it with each placeholder read
as `[^_]+`; every other recorded name is a helper.

The reference (`testkit/judge/reference.py`) is the oracle:

- `recorded(result, model, settings)`, the model a test solved. Rows over the answer's variables are evaluated
  directly (`evaluate`). When a row or the objective reads a helper, the helpers are completed: `fixed_copy` fixes or
  boxes every owned variable, the completion backend (the Gurobi replay, `set_completion_backend` for another) solves
  it with its rows as recorded, and again with each row moved out by its room only when that copy is infeasible (the
  completion optimizes the helpers, which would spend a moved-out row's room on the objective), memoized in the
  process and never in the oracle cache, and the completion's point is checked as a certificate:
  whole helpers rounded, each row that reads a helper held within its room plus `KAPPA` (ten times Gurobi's default
  `FeasibilityTol`) times its scale. A completion that is infeasible or ends another way is a `COMPLETION` finding, an
  unbounded one an `OPTIMUM` finding; with no backend the completion is undecided (`Verdict.undecided`), never a skip.
  Without its model the reference knows only the optimum.
- `language(model, clauses, objective)`, the language oracle's model: its own alignment reads the answer row-aligned
  with the model's rows, as `AnrModel` reads it, and step 4 holds every generated instance with `AnrModel.holds`.
- `enumerated(domains, feasible, objective)`, every assignment of small domains (`testkit/oracle/brute_force.py`): a
  per-row decision `x`'s cells are `x0`, `x1`, ..., a query-wide one is named bare; wholeness and the optimum are exact.

**The judge's mutants (`testkit/judge/mutants.py`).** A judge that passes DeciDB's answer against a reference changed
in one stated way proves nothing about the step the change reaches (mutation analysis; each mutant is a Decorator of
the reference it changes). `mutants(judgment)` gives each that applies to a judgment, by operator and path (`direct`
or `completion`), and `assess_mutant` judges the judgment's answer against one:

| Operator | Change | Fails at |
|---|---|---|
| M1 | one `<=` row turned `>=` (or the reverse) that holds with slack beyond 10 times its room: a row over the answer's variables (path `direct`) or a helper row at the completion's point, with `KAPPA` in its room (path `completion`); for the language reference a generated instance, for the enumerated one `feasible` negated | step 4 |
| M2 | a row binding at the answer's values dropped and the model solved again, kept when its optimum moves beyond the step-5 room | step 5 |
| M3 | the optimum moved by 10 times the step-5 room, at least 10 times `SOLVER` at its scale | step 5 |
| M4 | the upper bound of the first variable the answer gives set 10 times the step-3 room below its value; for the enumerated reference its value taken out of its domain | step 3 |
| M5 | the objective's sense flipped and the model solved again, kept as M2 is | step 5 |
| M6 | the answer's decision cells moved one row on, when two rows' cells differ | reported only: a symmetric answer survives honestly |

A mutant of a completed judgment is evaluated at the completion's point, with no solve; M2 and M5 solve through the
completion backend and come only with `full=True`. Every test of the judge's steps checks each operator at its step for
each reference. `testkit/plugins/judge_mutants.py`, loaded only by `-p testkit.plugins.judge_mutants` (never by
`pytest.ini`), is a judgment listener: for each judgment with no finding it judges every mutant of it, counts per
(origin, operator, path) the mutants applied, killed and survived (a mutant the judge refuses by raising counts as
killed, and under `raised`), and writes the counts at the end of the session to `judge_mutants.json`
(`judge_mutants_<worker>.json` in an xdist worker) in the suite log's directory, else in `results/`;
`--judge-mutants-full` adds M2 and M5.

**The adapters.** `compare_solutions`, `judge_rows`, `judge_assignment` and `judge_language` (all in
`testkit/judge/answer.py`) are Adapters over the one judge: each calls `judge(..., checks=frozenset())`, so the
judgment reaches the listeners and the judge raises nothing, then raises what the function raised before it had one
judge: the same class, the same text (empty for `judge_rows`' bare comparison of the objective with the optimum), the
same first failure, decided by the same comparison on the same numbers. `compare_solutions` judges the objective it
computed as a restated objective against `recorded(oracle_result)` at `Abs(tolerance)`, with
`unaligned("compare_solutions pairs its rows itself", decisions_printed=True)`, then pairs its rows by rank as before.
`judge_rows` and `judge_assignment` judge against `enumerated` and `assignment` (`testkit/oracle/brute_force.py`'s
statement: `x0`, `x1`, ... for a per-row `x`); `judge_language(model, answer, clauses, objective)` judges against
`language`, in the language oracle's order and words.

**Twins (`testkit/plugins/twins.py`, `testkit/judge/strict.py`).** The stricter check runs only in new tests, the
twins. A twin module, `test_<name>_strict.py` beside `test_<name>.py` (written and refreshed by
`tools/migrate/p4_twins.py`), holds its module's globals and a twin of each test that reaches `compare_solutions`
through the module's own functions and is not `large_scale`. A twin runs its test inside `strictly()`, where
`compare_solutions`, after its own checks, judges DeciDB's rows against the whole model the oracle solved, every check
enforced: `by_data(oracle_data, decide_var_names)`, `recorded` with the model of the observed solve that returned
`oracle_result` (`observe_solves()` in `testkit/oracle/recorder.py`, which changes no key and no cache entry), the
restated objective at the call's `Abs(tolerance)`, and each `ROUND(<column>, n)` of the test's DECIDE SQL as the
column's rounding. A twin passes when its test passes and the strict judgment finds nothing; a pass with no strict
judgment fails. A case table (§3.10) has twins: its `test_case` calls the engine's `run`, whose last call is
`compare_solutions`, so the twin rule counts that call as reaching it, and each case's twin is
`test_<name>_strict.py::test_case[<id>]`. Each twin module states two tables, which `p4_twins.py` keeps:

- `DEFECTS`: a node id that reproduces a DeciDB defect filed under `## Open` in `context/docs/issues/bugs.md`, with
  its modes. It is an xfail there, and a failure once the defect is gone.
- `UNJUDGED`: a function the twin leaves out, or a node id it runs as it is, with the reason. A test whose
  `oracle_data` or decision list does not line up its rows with the model's variables (`by_data` pairs by rank over
  the answer's other columns) is left out by name; a case whose oracle finds it infeasible, where the test checks
  DeciDB's error and never calls `compare_solutions`, runs as it is.

### 3.3 Fixtures (`conftest.py`)

| Fixture | Scope | Purpose |
|---------|-------|---------|
| `decidb_db_path` | session | Path to `decidb.db` (TPC-H SF-0.01); skip if missing |
| `decidb_exe_path` | session | Path to `build/release/decidb`; skip if missing |
| `decidb_cli` | session | `DeciDBCli` subprocess wrapper — `execute(sql) -> (rows, cols)`, `assert_error(sql, match=...)`, `assert_error_at(sql, kind=..., at=...)` (§3.6). `execute` reads the CLI's quote-mode output, so a NULL is `None` and a NaN is `float('nan')` (`suites/tooling/test_cli_result_values.py`). DeciDB picks its own backend (Gurobi when available). Every run fails its test on an internal error or an internal name in the output. A call whose CLI invalidates its database (after an INTERNAL or other fatal error) fails at once with the CLI's text rather than at its timeout (`suites/tooling/test_cli_session_invalidated.py`) |
| `decidb_cli_gurobi` | session | Same wrapper with `DECIDB_FORCE_SOLVER=gurobi`; skips up front if Gurobi is unavailable on the host |
| `decidb_cli_highs` | session | Same wrapper with `DECIDB_FORCE_SOLVER=highs`, for verifying HiGHS-specific error paths on a host where Gurobi is also linked |
| `mode_cli` | function | The CLI fixture a test's parametrization names, taken indirectly: `@pytest.mark.parametrize("mode_cli", ["decidb_cli_highs", "decidb_cli_gurobi"], indirect=["mode_cli"])` gives the test that fixture's wrapper, with its skip, and keeps the fixture's name as the id |
| `unforced_solver` | function | Removes `DECIDB_FORCE_SOLVER` until the test ends, so DeciDB picks its own backend whatever the run forces; a module declares it with `pytestmark = pytest.mark.usefixtures("unforced_solver")` |
| `_oracle_db_path` | session | Path to `_tpch_oracle.duckdb`; auto-generated on first run via `CALL dbgen(sf=0.01)` against a vanilla duckdb connection |
| `duckdb_conn` | function | Per-test read-only vanilla `duckdb` connection to `_tpch_oracle.duckdb` (no `decidb` Python package involved) |
| `oracle_solver` | function | A `RecordingSolver` over `GurobiBackend` and the process's oracle cache (§3.4); a fixture of the plugin `testkit/plugins/oracle_session.py` |

A test that runs on several backends names their CLI fixtures in a parametrize mark of `mode_cli`, written in the
decorator or bound to a module name such as `BOTH_SOLVERS`, and takes `mode_cli` as its parameter; no test fetches a
fixture by its name with `request.getfixturevalue`. A test that also reads the fixture's name, to choose an expected
value, takes it as a second parameter beside `mode_cli` with the same value and the name as its id:
`@pytest.mark.parametrize("cli_fixture, mode_cli", [(name, name) for name in names], ids=names,
indirect=["mode_cli"])`.

DeciDB and the oracle use two separate databases (`decidb.db` and
`_tpch_oracle.duckdb`) generated with the same deterministic `dbgen`
algorithm at the same scale factor, so the data is identical. The oracle
side never touches the `decidb` Python package.

### 3.4 Oracle Cache (`testkit/oracle/cache.py`)

The cache keeps the result of each model a test solved, keyed by the model itself, so a rerun solves only the models
that changed.

**File**: `test/decide/results/oracle_cache.v2.json` (gitignored; written at the end of the first run). One entry per
line, the keys sorted, so it diffs well:

```
{"schema":2,"entries":{
"<64 hex>":{"objective":12.5,"status":"OPTIMAL","values":[["x",1.0],["y",0.0]]},
"<64 hex>":{"objective":null,"status":"INFEASIBLE","values":[]}
}}
```

`values` keeps the order in which the variables were defined, so a hit returns them in the order a solve does. Only a
definitive status is stored (`OPTIMAL`, `INFEASIBLE`, `UNBOUNDED`, `INF_OR_UNBD`): a time limit depends on the
machine and an error is no answer, so both are solved again. A missing file, a file that does not parse and a file of
another schema read as an empty cache, and the summary line says which. The cache of older commits,
`results/oracle_cache.json`, keyed by node id, is neither read nor written.

**Keying**: `RecordingSolver` (`testkit/oracle/recorder.py`) records each build call in a `RecordedModel`
(`testkit/oracle/model.py`), each term naming its variable by position. At `solve()` the key is the sha256 of the
model's canonical bytes: the variables (name, type, bounds), the constraints in call order, the objective, the time
limit, the schema version, and the replay's name and digest, the sha256 of the text of
`testkit/oracle/solvers/gurobi.py`. The labels, the model's name and the constraints' names, are not in the key. So:
- tests that build the same model share its entry, and a renamed or moved test keeps its entries;
- a changed model, or any edit to the replay's file, is solved again;
- nothing about the test or the database is in the key: changed data changes the models a test builds from it;
- a model built in the order of a set would change its key with the hash seed, so `run_tests.sh` sets
  `PYTHONHASHSEED=0` unless the variable is set already.

**How it plugs in**: the `oracle_solver` fixture (`testkit/plugins/oracle_session.py`) is a `RecordingSolver` over
`GurobiBackend` and the process's cache. Each build call checks its arguments on a hit as on a miss, so a mistake in a
model fails at its call either way. A test that calls `create_model()` again builds another model, with its own key.
At `solve()`:
- **Hit** — the cached result, built anew; a hit needs neither gurobipy nor a licence;
- **Miss** — `GurobiBackend` replays the model in gurobipy, and the result is stored. Where gurobipy does not import,
  the test skips ("No ILP solver available and no oracle cache entry", a declared skip, §3.8).

Only `oracle_solver` uses the cache. The language oracles (§3.9) solve through `_raw_oracle_solver` and
`get_solver()`, which cache nothing: `AnrModel` orders its rows by iterating sets of strings, so its keys would follow
the hash seed.

**Who writes**: each process loads the file at its first `oracle_solver` and never writes it. At the end of the
session each xdist worker hands its report (the entries it stored, the keys it looked up, its hits and misses) to the
controller in `workeroutput`, and the controller, or a serial run, merges the reports into the file. The merge reads
the file again, keeps an entry already there over a different one and counts that as a conflict, and writes a
temporary file that it then renames, so the file is always whole. The details are in the docstrings of
`testkit/oracle/cache.py` and `testkit/plugins/oracle_session.py`.

**Pruning**: only with `--oracle-prune`, which only `make decide-test` passes. Such a run drops the entries the file
held when the run started that no test looked up, unless it finds a reason not to, in this order: `exit status N`
(read after the skip audit; a stop at `-x` or `--maxfail`, or an interrupt, exits nonzero), `a worker sent no report`,
`not the whole suite` (a file, a node id or another directory was given, or `--ignore`), `--lf given`,
`N tests deselected` (`-k`, `-m`, `--deselect`, stepwise) and `not every test ran` (`--collect-only`, or any run
that exits 0 before every collected test has run). `run_direct_matrix.sh` runs `make decide-test` in each mode, so
each mode prunes the models that only the other modes reach, and the next run that reaches one solves it again. A
test that skips before its solve looks nothing up, so a pruning run drops its entries unless another test builds
the same model.

**Summary**: every run ends with one line, `DECIDE oracle cache: N lookups, N hits, N misses, N stored, N pruned, N
conflicts (results/oracle_cache.v2.json); pruning done`, or `pruning off: ` and the reason; when the merge found a
conflict, a second line names up to five conflicting keys by their first 16 hex digits. Neither line holds `passed`,
`failed` or `error`, the words the suite's scripts read as pytest's tally.

**Options**: `--oracle-cache=PATH` names another file. `--oracle-provenance=DIR` appends a line per solve (the test,
the model's number in it, the key, hit or miss, the result) to `DIR/<worker>.jsonl`, and a line per conflict to
`DIR/conflicts.jsonl`. `--oracle-prune` asks for pruning.

**Manual reset**: delete `test/decide/results/oracle_cache.v2.json`, or run `make decide-clean-results ORACLE_CACHE=1`.
The next run solves every model again.

### 3.5 Shared oracle primitives (`testkit/oracle/encodings.py`)

Tests that encode common DECIDE constructs import helpers from
`testkit/oracle/encodings.py` rather than re-rolling the same Big-M or
indicator patterns in every file. Prefer these over hand-written Big-M
mirrors — see §3.7 on independent semantics. A clause with a `when`, a
`per` key or a `by` key is stated with the scope statements instead (§3.9).

| Helper | Purpose |
|---|---|
| `group_indices(data, key_fn)` | Group row indices by a key. Rows where `key_fn` returns `None` are in no group, as a NULL written key is (D5). |
| `add_ne_indicator(oracle, coeffs, rhs, name)` | Encode `sum(coeffs) != rhs` over integer-valued terms via a native Gurobi indicator constraint (no Big-M). |
| `add_in_domain(oracle, var_name, domain)` | Restrict `var_name` to a discrete set via SOS1-style indicator encoding (`SUM(z_k) = 1`, `var = SUM(v_k·z_k)`). |
| `add_bool_and(oracle, x, y, z)` | Link binary `z = x ∧ y` with `z ≤ x`, `z ≤ y`, `z ≥ x + y − 1`. Used for Bool × Bool products before summation. |
| `emit_inner_max` / `emit_inner_min` | Per-group auxiliary variable for the *easy* inner-MAX / inner-MIN case of the two-level objective `sum(per col: max(expr) by (col))` / `sum(per col: min(expr) by (col))`. |
| `emit_hard_inner_max` / `emit_hard_inner_min` | Same for the *hard* case — uses per-row Gurobi indicators to tightly pin the auxiliary to one row's value. |

### 3.6 Cross-verifying infeasibility

For infeasible / unbounded tests, the oracle independently formulates the
same ILP in gurobipy and asserts the solver's status matches:

```python
decidb_cli.assert_error(sql, match=r"(?i)(infeasible|unbounded)")

# Independent cross-check:
oracle_solver.create_model("infeas_case")
# ... build the same ILP ...
assert oracle_solver.solve().status in (
    SolverStatus.INFEASIBLE, SolverStatus.UNBOUNDED,
)
```

This guards against DeciDB falsely reporting infeasibility on a feasible
problem (or vice versa). See `suites/messages/test_infeasible_and_unbounded.py` for the
canonical pattern.

A test of an error asserts its kind and where it points, not its wording
(`context/docs/pipeline/decisions.md` R16); the wording lives in
`language/errors.md`. `assert_error_at(sql, kind=..., at=..., word=...)` reads
the kind as the DuckDB error class that opens the message (`Binder Error`, ...).
`at` is a piece of the query: the caret under the `LINE n:` line falls inside
it, or, with no caret, a quoted fragment of the message contains it. A message
that points somewhere needs `at`, and `at` needs a message that points.
`word` is one more word, for two errors of one kind at one place
(`suites/tooling/test_error_helper.py`).

### 3.7 Independent semantics, not Big-M mirrors

For discrete constructs that DeciDB rewrites into Big-M linear programs
(`<>`, IN, etc.), the oracle should encode the **semantics
natively using Gurobi features** — not mirror DeciDB's Big-M reformulation.
Mirroring only detects lockstep bugs (where both implementations agree on
an incorrect rewrite); independent encoding catches DeciDB encoding errors
too.

Concretely:

- **`<>`** — use `add_ne_indicator` (disjunctive branch indicator with native
  implications). Do not mirror DeciDB's `SUM + M·z <= rhs - 1 + M` / `SUM - M·z >= rhs + 1 - M`.
- **IN (…)** — use `add_in_domain` (SOS1 with indicators). This one happens
  to coincide with DeciDB's bind-time rewrite; it's still the right oracle
  shape because it's the canonical formulation, not a mirror.

### 3.8 Skip audit (`testkit/plugins/skip_audit.py`)

Every skip must be declared in advance, in `DECLARED_SKIPS`, with the reason it
is allowed to vary between runs. On session teardown the controller prints:

```
  DECIDE skip audit: <passed> passed + <skipped> skipped = <outcomes> outcomes
  (compare this total across runs, not the pass count)
```

and fails the run — exit code 1, in serial and under xdist alike — if any skip's
reason matches no declared pattern.

**Why the total, not the pass count.** A structural refactor verifies against the
suite tally, and a run that reports one fewer pass and one more skip looks, at a
glance, exactly like a run that lost a test. The audit prints the sum, which is
stable, and names each skip that made it move.

**What is declared, and what is not.** Environment skips are declared: no usable Gurobi, no `decidb.db`, no binary, no
solver and no oracle cache. One behavioral skip is declared — the quadratic constraint suite's `_expect_gurobi`
(`suites/language/functions/test_quadratic_constraints.py`), where Gurobi returns SUBOPTIMAL on a non-convex QCQP after
three retries. That is real solver nondeterminism and the audit reports it by name each time it fires.

A skip taken because *DeciDB* refused the query is not declarable. It is a
property of the run rather than of the host, and it makes a test report green
whether the shape is still accepted or was newly refused — an expressivity
regression hiding as a skip. A test whose shape needs a particular backend pins
that backend with `decidb_cli_gurobi` / `decidb_cli_highs` instead, so the skip
decision is made up front, from the environment.

### 3.9 The scope oracle and the brute-force reference

The `per` / `when` / `by` language (`../language/guide.md` §1.1, §2, §4–§7) is judged by the language
oracle, `testkit/oracle/language.py`, which reads no SQL. The scope suites state their cases with the
statements of `testkit/oracle/scoped.py` (`Reduce`, `Nested`, `Scoped`, `ScopedObjective`, `RowClause`,
`SumClause`, `Objective`), constructors that each give their language oracle statement through `expr()` or
`statement()`, and `testkit/cases/scoped.py` holds the model over them, `ScopeModel` and `ScopedModel`, which
solves through the solver it is handed and judges an answer with `judge_language`.
`testkit/oracle/brute_force.py` enumerates the tiny
models the scope statements cannot state (`judge_rows` and `judge_assignment` in
`testkit/judge/answer.py` judge an answer against them, as `judge_language` judges one against
`testkit/oracle/language.py`), and `suites/language/scope_cases.py` holds the deck's
relations. All three, and the suites that use them, are described in
[scope_suite.md](scope_suite.md).

### 3.10 Raw cases (`testkit/cases/case.py`, `testkit/cases/engine.py`)

A raw case states a hand-built oracle test as data. `RawCase` holds the test's id (its pytest id), DeciDB's query and
the query that reads the oracle's rows, both verbatim, the recorded model's name (`label`) and the function that fills
the model from the rows (`model(oracle_solver, data)`), one restatement of DeciDB's objective, and the decisions
`compare_solutions` compares (`("x",)` unless the case names others). The restatement is `coeff`, a function of the
answer's columns that returns the `coeff_fn` of each row, or `total`, the `decidb_objective_fn` of the whole answer.

`run(case, cli, conn, oracle)` in `testkit/cases/engine.py` takes a test's steps in the test's order: DeciDB's query,
the oracle's rows, `create_model(label)`, the model, `solve()`, the coefficients from DeciDB's columns, and last
`compare_solutions(rows, cols, result, data, list(decisions), coeff_fn=..., decidb_objective_fn=...)`, where the
restatement the case does not name is None, that keyword's default. The engine adds no check of its own: the CLI
wrapper's checks apply to its queries. A file's cases are its `CASES` table, run by one test:

```python
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
```

so a case's node id is `<file>::test_case[<id>]`. A mark a case carries is `pytest.param(case, marks=...)`; the tier
marks follow from the fixtures, as for any test. `test/decide/tools/migrate/to_cases.py` adds a file's table from its
tests of the engine's shape (`test/decide/tools/migrate/README.md` § Phase 6).

---

## 4. Running Tests

How to run the suite, select tests and run in parallel is in
[`test/decide/README.md`](../../../test/decide/README.md) § Running Tests.

`run_tests.sh` creates a `.venv/` virtualenv on first run, installs
`duckdb`, `gurobipy`, and `pytest` from `requirements.txt`, pre-flights
gurobipy by starting a Gurobi environment (catches an expired or
unreadable licence up front), and then invokes pytest. On a host with no
licence file, gurobipy starts on its own size-limited licence, so
`run_tests.sh` goes on, and a model past its limits fails at its solve
([`test/decide/README.md`](../../../test/decide/README.md) § The Oracle and Its Licence).
The `decidb` Python package is not a dependency — DECIDE queries run via the native CLI executable, not
an in-process binding.

---

## 5. Markers

Markers are registered in `test/decide/pytest.ini`, and an unregistered marker
is a collection error (`--strict-markers`). No marker names a feature: a test's
file says what it covers, and `-k` selects by file or test name (it also matches
the names of a test's marks: [`test/decide/README.md`](../../../test/decide/README.md)
§ Running Tests). `large_scale` marks the scale tests, the oracle-checked tests on a few hundred to several
thousand rows (`-m large_scale`, `-m "not large_scale"`). `timing` marks the tests that wait on a real clock, a solver
time limit or an interrupt: those of `suites/pipeline/s07_solver/test_time_limit.py`
and `suites/pipeline/s08_execution/test_slow_solves.py`, and
`test_an_interrupt_stops_the_bottom_up_evaluation` (`-m "not timing"` leaves them out).
`smoke` marks one case of each guide section, each direct-solve rule, each error phase
and each DIAGNOSE kind a test reaches (`make decide-smoke` runs them serially).
`workloads` and `ci` are set at collection by the rule of `testkit/plugins/tiers.py`:
`workloads` marks the tests that read the generated TPC-H copy (`_oracle_db_path`) or
live under `suites/workloads/`, and `ci` every other test that neither waits on a real
clock, carries `large_scale`, pins Gurobi, unsets the forced backend (`unforced_solver`) nor names it in its
code, so it runs with DeciDB on HiGHS. No marker leaves a test out of a
run that does not select by it.

---

## 6. Test Reference

The test files in `test/decide/suites/` are the source of truth; [inventory.md](inventory.md) lists them by folder, and
[coverage.md](coverage.md) says why each area is tested as it is.

---

## 7. Adding a New Test

### Step 1: Choose the test file

Pick the file that matches the primary feature being tested (§6).
Create a new file if none fits.

### Step 2: Write the test function

```python
from testkit.oracle.model import VarType, ObjSense
from testkit.judge.answer import compare_solutions


def test_my_new_query(decidb_cli, duckdb_conn, oracle_solver):
    # 1. Run DECIDE via the native CLI. decidb_cli.execute returns (rows, cols).
    sql = """
        SELECT col1, col2, x
        FROM my_table WHERE some_filter
        DECIDE x(BOOL)
        SUCH THAT SUM(x * col1) <= 100
        MAXIMIZE SUM(x * col2)
    """
    decidb_rows, decidb_cols = decidb_cli.execute(sql)

    # 2. Fetch the same data via vanilla duckdb (independent of DeciDB).
    data = duckdb_conn.execute("""
        SELECT CAST(col1 AS DOUBLE), CAST(col2 AS DOUBLE)
        FROM my_table WHERE some_filter
    """).fetchall()

    # 3. Formulate the equivalent ILP in gurobipy.
    oracle_solver.create_model("my_test")
    n = len(data)
    vnames = [f"x_{i}" for i in range(n)]
    for vn in vnames:
        oracle_solver.add_variable(vn, VarType.BINARY)

    oracle_solver.add_constraint(
        {vnames[i]: data[i][0] for i in range(n)},
        "<=", 100.0, name="capacity",
    )
    oracle_solver.set_objective(
        {vnames[i]: data[i][1] for i in range(n)},
        ObjSense.MAXIMIZE,
    )
    result = oracle_solver.solve()

    # 4. Compare objective + decision vector. For non-linear objectives,
    #    pass decidb_objective_fn=lambda rows, cols: ... instead of coeff_fn.
    compare_solutions(
        decidb_rows, decidb_cols, result, data, ["x"],
        coeff_fn=lambda row: {"x": float(row[decidb_cols.index("col2")])},
    )
```

In a file with a `CASES` table, add a `RawCase` there (§3.10) instead of a function of this shape.

For aggregate operators with non-trivial semantics (`per` / `by` groups, `<>`,
bilinear, MIN/MAX hard cases, the two-level objective), import helpers from
`testkit/oracle/encodings.py` rather than re-rolling the logic. See §3.5. A
clause with a `when`, a `per` key or a `by` key is easier to state to
`testkit.cases.scoped.ScopedModel` (§3.9).

For quadratic objectives / constraints, use
`oracle_solver.set_quadratic_objective(linear, quadratic, sense)` and
`oracle_solver.add_quadratic_constraint(linear, quadratic, sense, rhs)`.
Pass `decidb_objective_fn` to `compare_solutions` since DeciDB's objective
cannot be recovered via a linear `coeff_fn`.

### Step 3: Run

```bash
bash run_tests.sh -k "test_my_new_query" -v
```

---

## 8. Known Caveats

1. **Absolute tolerance on large objectives.** Comparison uses `|decidb - oracle| <= 1e-4`.
   For objectives in the millions, a relative tolerance might be more appropriate.
   No failures observed in practice.

2. **Session-scoped recorder.** The `oracle_solver` fixture is a new recorder per
   test, but `_raw_oracle_solver`, which `scope_solver` and `decidb_cli_gurobi`
   request, is one recorder for the session. Each model starts with
   `create_model()`, which drops what the previous model recorded, so a test that
   failed mid-model leaves nothing the next model reads.

3. **A crash stays in its query.** `decidb_cli` shells out to a fresh subprocess per
   call, so a DeciDB crash or internal error leaves no shared state behind.

4. **DECIDE subquery search path.** Subqueries inside SUCH THAT don't inherit
   the connection's `search_path`. Tables must be fully qualified
   (e.g. `tpch.customer`).

5. **TPC-H scale factor sensitivity.** Tests are tuned for SF-0.01
   (`decidb.db` and `_tpch_oracle.duckdb`). Changing the scale factor may
   make some queries infeasible or shift constraint boundaries. Example:
   q09 uses `s_nationkey <= 5` to ensure 20+ suppliers.

## 9. Golden model dumps

A characterization oracle over the model DeciDB *builds*, as opposed to the answer it
returns.

### Why it exists

Two different models routinely share an optimum. A refactor can change which rows are
emitted, how a Big-M is scaled, or how an auxiliary is boxed, and every test in the
pytest suite still passes — because every test asks what the answer was. The suite
cannot see the change at all.

This harness makes that visible. `DECIDB_DUMP_MODEL` writes the exact matrix handed to
the backend — columns with their boxes and integrality, rows with senses and
coefficients, general constraints, indicator constraints — for every query in
`corpus.sql`. Diffing that against a committed baseline turns "this refactor changes no
model" from a claim into a check.

### Layout

| File | What it is |
|---|---|
| `corpus.sql` | 112 queries under entries 01–110 (with 21b and 32b), each present for its constraint *shape*, not its answer |
| `capture.sh --solver <gurobi\|highs>` | Writes `baseline.<solver>.dump` and `.results` |
| `check.sh` | Diffs today's model against both baselines; the read-only half |
| `baseline.<solver>.dump` | The committed reference, one per backend |
| `baseline.<solver>.dump.results` | Query output, diffed separately |

The fixture is four rows on purpose: shapes carrying a Big-M encoding stay instant.

### One baseline per backend

The backend is part of the answer, not an ambient fact about the host. Gurobi states
ABS and `<>` natively, and MIN/MAX where no Big-M exists, while HiGHS lowers all three, so the two build
genuinely different models from identical SQL — 112 models against 109. Entries 86 and 87 (MIN/MAX
over a range open on one side) reach a model only where MIN/MAX is stated natively, and
entry 33 (a quadratic constraint) needs Gurobi; on HiGHS those three are the refusals
recorded in `baseline.highs.dump.results`.

A baseline with no backend in its name would record whatever backend the capturing
host has, and a diff could not tell drift from signal. `--solver` is required, and `capture.sh`
validates the name itself rather than trusting `DECIDB_FORCE_SOLVER` to complain — an
unrecognized name there falls through to auto-selection by design, which would record
the host default under a name promising otherwise.

### The configuration is pinned too, not just the backend

`DECIDB_NATIVE_CONSTRUCTS` is the A/B switch between stating a construct natively and
lowering it to Big-M. `capture.sh` pins it to `on`, the default, for the same reason it
pins `DECIDB_FORCE_SOLVER`: a baseline records the model DeciDB builds by default, never
one arm of a comparison.

Left ambient, `DECIDB_NATIVE_CONSTRUCTS=force make decide-test` would fail before pytest
runs: the check would capture the forced arm and diff it against the default baseline,
and every dump with a MIN or MAX would report `MODEL CHANGED` (`num_genconstrs` 0 to 1,
the Big-M rows and binaries gone). That is the switch working, not the model moving.
HiGHS declares no native MIN/MAX, so the switch is a no-op there.

Three corpus queries also give different *results* under the switch, and all are tied optima: `MAX(x) >= 3 ...
MINIMIZE SUM(x)` has four equally good answers and `max(per grp: sum(x) by (grp))` has two, so
the two encodings break the tie differently while the objective is unchanged. Pinning
the switch keeps those ties out of the baseline, where they would freeze an arbitrary choice.

### Running it

`make decide-test` runs `check.sh` first and **fails on any difference**, before pytest.
`make decide-golden` runs it alone.

A failure is not automatically a bug; it means the built model moved and the move has to
be read. When it is intended, regenerate and commit the baselines with the change that
caused them:

```bash
test/decide/golden/capture.sh --solver gurobi
test/decide/golden/capture.sh --solver highs
```

A backend missing from the host is skipped — which solvers are installed is a fact about
the machine. A baseline that was never captured is a failure, not a skip: passing
silently on a missing reference would let a baseline go stale unseen.

### What the corpus covers

Per-row and aggregate constraint shapes, canonicalization spellings (side-swapped,
leading-negative, scaled reducers), `when` and `per` in front of a constraint, a
reducer's own `when` and `per` (including a relation key, `sum(per i: keep)`), `by`
keys (including `count(*) by (grp)`, entry 62), keyed and query-wide decisions, the
two-level objective, subquery
right-hand sides, ABS, MIN/MAX in all four hard forms, `<>` including both range
collapses and a bound that varies within a `by` group (entry 94), and the value
rewrite (entries 95–101: deck examples 1, 5 and 8, two helpers with different `by`
keys, a MAX helper pinned on one or both sides, a keyed decision beside a reducer).
Entries 86–88 box auxiliaries over a range open on one side, on both the constraint
and the objective path; without them every MIN/MAX query in the corpus carries a
finite bound, so a model that discarded a derivable bound would diff clean.

## 10. A debug build

`make debug` builds `build/debug/decidb` with DuckDB's assertions, ASan and UBSan; it runs several times slower than
release. `make decide-test-debug` runs the Python suite against it (no goldens: they read the release build), with
`DECIDB_TEST_TIME_SCALE` set to `DECIDE_DEBUG_TIME_SCALE` (default 8). The wrapper multiplies every subprocess timeout by
the scale, and the timing tests multiply their time limits, interrupt delays and latency and CPU bounds by it through
`scaled()` (`test/decide/testkit/harness/config.py`). Unset, every budget is the one the test writes, so a release run
is unchanged. A debug build compiles the bundled HiGHS optimized and without its own NDEBUG-guarded checks, which
re-derive a bound on every domain change, sanitizers kept (`third_party/highs/CMakeLists.txt`). A debug build also
applies DuckDB's compressed materialization to every join and adds verification projections, so a plan test that walks
operators looks through single-child projections, and a test that reaches compression on release does so through a
`DISTINCT` source, which DuckDB compresses at any size.
