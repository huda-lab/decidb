# Direct solve

Direct solve answers some DECIDE problems without a solver. When a problem matches a class it can prove, the optimizer
replaces the DECIDE node with ordinary DuckDB operators (sort, rank, filter) that compute the optimal assignment. Any other
problem takes the existing solver path, unchanged. It is **on by default**; a user who names a solver
(`SET decide_solver = 'gurobi'` or `'highs'`) turns it off. The tests' switch `decide_direct_solve` has `auto`, `off`
(always the solver) and `require` (an error when no rule applies).

Fourteen problem classes work: **S1**, "choose K rows by score" (count bounds on one `BOOL` variable); **A1**, "each row
gets its best value in its own range" (per-row bounds on `BOOL`, `INT` or `REAL` decisions with a linear or one-square
objective); **R1**, "fill one budget by value per unit" (one budget over `REAL` decisions); **N1**, "stay inside one sum
of squares" (one `SUM(POWER(x, 2)) <= B` over a `REAL` decision, per group or over all rows); **A2**, "one shared value
closest to every row" (one query-wide or keyed `REAL` decision under a squared, absolute or maximum absolute loss);
**O1**, "match two tables one to one by position" (a `BOOL` per pair of a cross product, one pair per row of each side,
under a distance or product cost); **S3**, "as many rows as fit one budget" (one `SUM(w*x) <= B` over a `BOOL`
decision, maximizing the count, or the fewest rows that reach `SUM(w*x) >= B`, per group or over all rows); **S2**,
"the best rows under nested quotas" (upper count quotas on one `BOOL` variable whose groups nest, such as departments
inside divisions inside one overall cap); **R4**, "share one resource as fairly as possible" (a maximized `MIN` of
served fractions under one budget over a `REAL` decision); **R3**, "each row near its own target under one
budget" (one square per row and decision under one budget over `REAL` decisions); and **R2**, the same over whole
numbers (one square per row under one budget, per group or over every row, of an `INT` decision with a whole
coefficient); **O2**, "move mass between two tables by position" (a `REAL` flow per pair of a cross product, each
side's flows summed to a mass column of that side, under a distance cost); **S4**, "the best single row among exactly
k under a budget" (`SUM(x) = k` and one budget over a `BOOL` decision, maximizing `MAX(r*x)`, per group or over all
rows); and **A3**, "each row's best corner of a box" (two to four `REAL` decisions of a row, each in a finite box,
under an objective with products of two decisions). Each class's `done.md` gives its
speed against Gurobi. Every class is faster than Gurobi at every size measured; on R2's queries Gurobi, which must
prove a whole-number optimum, returns nothing within 300 s from 100,000 rows. N1 also answers without a Gurobi license, where the
solver path refuses a quadratic limit. The other three classes in the catalogue, D1, A4 and A6, are
deferred. A3 also answers on HiGHS, where the solver path refuses a product of decisions.

## Where to look

| I want to... | Go to |
|---|---|
| Understand how it works | [architecture/overview.md](architecture/overview.md), then the other files there |
| Look up a term, its standard name and the identifiers it covers | [../glossary.md](../glossary.md) |
| Add a new problem class | [architecture/rules.md](architecture/rules.md), then a new folder under `rules/` |
| See what a working class covers, where it differs from the solver, how it is tested and how fast it is | `rules/<id>_<slug>/done.md`: [S1](rules/s1_uniform_matroid/done.md), [A1](rules/a1_separable_box/done.md), [R1](rules/r1_continuous_knapsack/done.md), [N1](rules/n1_euclidean_ball/done.md), [A2](rules/a2_single_facility_location/done.md), [O1](rules/o1_monge_assignment/done.md), [S3](rules/s3_max_cardinality_knapsack/done.md), [S2](rules/s2_laminar_matroid/done.md), [R4](rules/r4_max_min_fairness/done.md), [R3](rules/r3_quadratic_knapsack/done.md), [R2](rules/r2_discrete_resource_allocation/done.md), [O2](rules/o2_monge_transportation/done.md), [S4](rules/s4_bottleneck_knapsack/done.md), [A3](rules/a3_multilinear_box/done.md) |
| See what is open for a working class | `rules/<id>_<slug>/todo.md`: [S1](rules/s1_uniform_matroid/todo.md), [A1](rules/a1_separable_box/todo.md), [R1](rules/r1_continuous_knapsack/todo.md), [N1](rules/n1_euclidean_ball/todo.md), [A2](rules/a2_single_facility_location/todo.md), [O1](rules/o1_monge_assignment/todo.md), [S3](rules/s3_max_cardinality_knapsack/todo.md), [S2](rules/s2_laminar_matroid/todo.md), [R4](rules/r4_max_min_fairness/todo.md), [R3](rules/r3_quadratic_knapsack/todo.md), [R2](rules/r2_discrete_resource_allocation/todo.md), [O2](rules/o2_monge_transportation/todo.md), [S4](rules/s4_bottleneck_knapsack/todo.md), [A3](rules/a3_multilinear_box/todo.md) |
| Work on the shared engine or error wording | [framework/](framework/) |
| See a class that is not built, and why | `rules/<id>_<slug>/todo.md`: deferred [D1](rules/d1_block_decomposition/todo.md), [A4](rules/a4_bounded_least_squares/todo.md), [A6](rules/a6_rank_one_least_squares/todo.md) |
| Time direct solve against Gurobi on TPC-H | [../performance/benchmarking/direct_solve.md](../performance/benchmarking/direct_solve.md) |
| Rerun an archived measurement a doc cites | [../performance/benchmarking/archive_profilers.md](../performance/benchmarking/archive_profilers.md) |
| Know why `auto` is the default, or what a user can notice | [architecture/policy.md](architecture/policy.md) |
| Read the definition and correctness argument of a class | `rules/<id>_<slug>/definition.md` |
| Check current DECIDE syntax | `../language/guide.md` |

## Status by class

| Class | Name | Catalogue status | Direct solve |
|---|---|---|---|
| [A1](rules/a1_separable_box/) | Separable box-constrained problem | Exact | **Works**, on by default |
| [A2](rules/a2_single_facility_location/) | Single-facility location (1-D) | Exact | **Works**, on by default, including keyed decisions |
| [A3](rules/a3_multilinear_box/) | Multilinear optimization over a box | Exact | **Works**, on by default, pairwise products of two to four decisions |
| [A4](rules/a4_bounded_least_squares/) | Bounded-variable least squares | Prototype | Deferred |
| [A6](rules/a6_rank_one_least_squares/) | Rank-one bounded least squares | Exact | Deferred |
| [N1](rules/n1_euclidean_ball/) | Euclidean-ball projection and ellipsoid support function | Exact | **Works**, on by default, including per `by` group |
| [S1](rules/s1_uniform_matroid/) | Uniform-matroid optimization | Exact | **Works**, on by default, including per `by` group |
| [S2](rules/s2_laminar_matroid/) | Laminar-matroid optimization | Exact | **Works**, on by default, including per `by` group |
| [S3](rules/s3_max_cardinality_knapsack/) | Maximum-cardinality knapsack | Exact | **Works**, on by default, including per `by` group |
| [S4](rules/s4_bottleneck_knapsack/) | Cardinality-constrained bottleneck knapsack | Exact | **Works**, on by default, including per `by` group |
| [R1](rules/r1_continuous_knapsack/) | Continuous (fractional) knapsack | Exact | **Works**, on by default, including per `by` group |
| [R2](rules/r2_discrete_resource_allocation/) | Discrete separable convex resource allocation | Exact | **Works**, on by default, one decision with a whole coefficient |
| [R3](rules/r3_quadratic_knapsack/) | Continuous quadratic knapsack | Exact | **Works**, on by default, including per `by` group |
| [R4](rules/r4_max_min_fairness/) | Weighted max-min fair allocation | Exact | **Works**, on by default, including per `by` group |
| [O1](rules/o1_monge_assignment/) | Monge assignment | Exact | **Works**, on by default |
| [O2](rules/o2_monge_transportation/) | Monge transportation problem | Exact | **Works**, on by default, masses read by relation key |
| [D1](rules/d1_block_decomposition/) | Block-diagonal decomposition | Exact | Deferred |

The shared engine (readers, rule driver, plan fragments, runtime checks, bound reader, result adapter) is in [framework/](framework/).

## How these docs are kept

The general rules are in [../README.md](../README.md). In this area:

- Each folder under `rules/` has a `definition.md`: the class as the catalogue defines it (worked example, recognition,
  construction, correctness, eligibility). It is the only copy. Edit it when the code proves something different.
- Every class also has a `todo.md`: its rulings and open tasks. A class not built has the tasks that build it, or a
  ruling that defers it. Once something works, it also has a `done.md`.
- `framework/done.md` starts with one stamp: the date and result of the latest full run, the baseline for every rule.
  Re-run and update it when a change gets its full gate; `test/decide/run_direct_matrix.sh` renews it in one command
  (about 3 minutes). The rule `done.md` files carry no count.
- These docs are a map. For detail, read the code in `src/optimizer/decide/direct/`.
