# Direct-solve benchmark results

The results behind the paper's Figure 6 and §4.4.4 (CIDR 2027), and an earlier sweep on other thread counts.

| File | What it is |
|---|---|
| `direct_solve_20261111T053437Z.csv` | The paper's sweep: 5 queries × 12 sizes, both sides on 32 threads |
| `rewrite_benchmark.csv` | The figure's data: the medians and peak memory of that sweep, under the paper's query names, in seconds and GB (10^9 bytes) |
| `direct_solve_20261102T124429Z.csv`, `.json` | An earlier sweep of the same queries and sizes, with its manifest: direct solve on 160 threads, Gurobi on up to 32. The paper does not use it |

**Question:** how much faster is direct solve (the optimizer rewrites a DECIDE query into a relational plan, and no
solver runs) than building a model and solving it with Gurobi, on the same queries as the problem grows?

The script is `benchmark/decide/direct_solve/run.py`
([`context/docs/performance/benchmarking/direct_solve.md`](../../../../context/docs/performance/benchmarking/direct_solve.md)).

## The paper's numbers

At 204.8M rows, from `direct_solve_20261111T053437Z.csv`. Time is the median wall time, memory the largest peak.

| Paper | Query | Direct (s) | Gurobi (s) | Speedup | Gurobi runs | Direct (GiB) | Gurobi (GiB) | Memory ratio |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Q1A | `r1` | 27.5 | 2,465 | 90× | 1 | 39.8 | 138.5 | 3.5× |
| Q1B | `r1_global` | 41.5 | 823 | 20× | 3 | 53.4 | 139.0 | 2.6× |
| Q2A | `s1` | 9.0 | 3,094 | 342× | 1 | 12.1 | 236.6 | 19.6× |
| Q2B | `s1_global` | 31.6 | 608 | 19× | 3 | 36.8 | 85.8 | 2.3× |
| Q3 | `a1` | 0.9 | 264 | 296× | 3 | 0.4 | 96.2 | 217.8× |

The paper's "19–342× faster" is `s1_global` and `s1`; its "2.3–218× less peak memory" is `s1_global` and `a1`.

**Number of runs.** Every cell is the median of 3 runs on each side, except two: Gurobi on `r1` and on `s1` at 204.8M
rows ran once, because `run.py` does not repeat a run longer than its repeat budget (30 minutes). The 342× and the 90×
each compare one Gurobi run with the median of three direct runs. The figure's caption says medians of three runs.

## Data and queries

- Workload: TPC-H `partsupp`, one decision per row, so decisions = 800,000 × scale factor. Sizes double from 100K
  (sf 0.125) to 204.8M (sf 256).
- The queries are in `benchmark/decide/direct_solve/queries/`. The paper's Appendix A prints them with a `per` key on
  the shared limit, which states the same constraints.

| Paper | Query | Class | Decision | Constraint | Objective |
|---|---|---|---|---|---|
| Q1A | `r1` | Continuous knapsack, per group | `ship` REAL | `ship BETWEEN 0 AND ps_availqty AND SUM(ship) by (ps_partkey) <= 5000` | MAX `SUM(ps_supplycost * ship)` |
| Q1B | `r1_global` | Continuous knapsack, one budget | `ship` REAL | `ship BETWEEN 0 AND 1 AND SUM(ship * ps_supplycost) <= 0.1 * SUM(ps_supplycost)` | MAX `SUM(ps_availqty * ship)` |
| Q2A | `s1` | Uniform matroid, per group | `pick` BOOL | `SUM(pick) by (ps_suppkey) <= 2` | MAX `SUM(ps_availqty * pick)` |
| Q2B | `s1_global` | Uniform matroid, one bound | `pick` BOOL | `SUM(pick) <= 0.1 * COUNT(*)` | MAX `SUM(ps_availqty * pick)` |
| Q3 | `a1` | Separable box | `ship` REAL | `ship BETWEEN 0 AND ps_availqty` | MIN `SUM(POWER(ship - 5000, 2))` |

## Measurement

- Each run is a fresh `decidb` process that opens the stored database, under `/usr/bin/time`. Wall time covers the
  whole process, including startup, which matters at the smallest sizes.
- Each size's database is read once first, so no mode pays for the first disk read.
- The timed query returns `COUNT(*), SUM(decision), objective`, so times exclude transferring every row to the client.
- `direct` runs with `decide_direct_solve='require'`: the query fails rather than falling back to a solver. `gurobi`
  runs with `'off'` and `DECIDB_FORCE_SOLVER=gurobi`, with a MIP gap of 0, DeciDB's default.

## Columns of a sweep

- `query`, `sf`, `decisions`: identify the row.
- `objective`, `agree`: the objective reached. `agree = yes` means every run's objective matched direct's within 1e-6
  relative. It is yes on every row of both sweeps.
- `<mode> runs`, `median s`, `min s`, `max s`: the number of runs and their wall time in seconds.
- `<mode> peak MiB`: largest peak resident memory across the runs.
- `gurobi model s`, `gurobi solve s`: median model-build and solve time. They do not sum to wall time; the rest is the
  remainder of the query.
- `speedup vs gurobi`: Gurobi median / direct median, stored as text such as `342.4x`.

## Environment

The machine, as the paper states it and the earlier sweep's manifest records it: four Intel Xeon Gold 6230 (80 physical
cores, 160 logical), 403.7 GB (376 GiB) of RAM, Linux 6.8.0. The manifest of
the paper's sweep, which names its commit and the Gurobi version, is not in this folder; the 32 threads are the paper's statement and `run.py`'s setting since the day before
the sweep (`6d217b0c5c`).

Direct solve applies only to queries the optimizer proves belong to an implemented class. Every other query goes to the
solver, so these results do not describe DECIDE queries in general.

## The earlier sweep

`direct_solve_20261102T124429Z` gives 7 to 277× at 204.8M rows. Its manifest names commit `e05371fbde` with an
uncommitted diff; that commit was never pushed, and `f7549bdc33` holds the same script and queries, with no difference
under `src/` or `third_party/`. Its `direct_1t` mode is direct solve on one thread. Gurobi's `r1` and `s1` at
204.8M hold two runs added by hand, so their model and solve times are the first run's alone.
