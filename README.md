### Optimization, Native in SQL

DeciDB extends DuckDB with declarative constrained optimization.  
Assign optimal decisions over data with constraints and objectives — no external solver code required.

  
  



  


## Quick Example

```sql
SELECT item, value, weight, x AS selected
FROM Items
DECIDE x BOOL
SUCH THAT
    SUM(x * weight) <= 50
MAXIMIZE SUM(x * value);
```

Decisions are not only which rows to keep. `INT` and `REAL` variables assign a
quantity to every row — here, how much to produce at each plant:

```sql
SELECT plant, units
FROM Plants
DECIDE units INT
SUCH THAT units <= capacity
      AND SUM(units) >= 500
MINIMIZE SUM(units * unit_cost);
```

## Why DeciDB?

- **Native SQL** — Express optimization as a SQL extension. No context switching between your database and an external solver.
- **Zero Data Movement** — Solve directly on database buffers. No export/import overhead.
- **Declarative** — Define *what* to optimize, not *how*. The system chooses the solver formulation automatically, from linear through mixed-integer and quadratic.
- **Built on DuckDB** — Columnar storage, vectorized execution, and an embedded [HiGHS](https://highs.dev/) solver. Optional [Gurobi](https://www.gurobi.com/) support for commercial workloads.

## DECIDE Syntax

```sql
SELECT select_list
FROM table_expression
[WHERE ...]
DECIDE [per key:] variable_name TYPE [, ...]
SUCH THAT [scope:] constraint [AND [scope:] constraint ...]
[MAXIMIZE | MINIMIZE [when condition:] objective_expression]
```

The type is mandatory and follows the name. The declaration may also sit
between `SELECT` and `FROM`; both orders parse to the same plan. Omitting
`MAXIMIZE`/`MINIMIZE` asks only for a feasible assignment. A `scope` is
`[when condition] [per key]`: `when` picks the rows a constraint looks at, `per`
how many constraints it makes (one per distinct value of the key).


| Feature                  | Details                                                                          |
| ------------------------ | -------------------------------------------------------------------------------- |
| **Variable types**       | `BOOL` (0/1), `INT` (non-negative), `REAL` (continuous) |
| **Constraint operators** | `=`, `<`, `<=`, `>`, `>=`, `<>`, `BETWEEN`, `IN`                                 |
| **Variable scopes**      | `x T` one per result row, `per key: x T` one per distinct key value (a relation name keys on all its columns), `per (): x T` one for the whole query |
| **Aggregates**           | `SUM()`, `AVG()`, `MIN()`, `MAX()`, `COUNT()` — `COUNT(x)` counts rows, as in SQL; the number of chosen rows is `SUM(x)` |
| **Beyond linear**        | bilinear `x * y`, quadratic `POWER(expr, 2)` objectives (some forms Gurobi-only) |
| **Conditional**          | `when condition: constraint`, `MAXIMIZE when condition: objective`, `sum(when condition: expr)` inside one aggregate |
| **Grouping**             | `per column: sum(expr) by (column) op rhs` — `per` makes one constraint per distinct group, `by` makes the sum read only that group's rows |


For the full syntax specification, see [context/docs/language/guide.md](context/docs/language/guide.md).

## Building from Source

DeciDB requires [CMake](https://cmake.org), Python3 with the `venv` module, and a C++11 compliant compiler.
[Ninja](https://ninja-build.org) is optional and is used when present.

To set up a fresh clone in one step (build, test environment, and the TPC-H database from `config.txt`):

```bash
./setup.sh
```

To build only:

```bash
make release
```

Build output:

- **CLI**: `build/release/decidb`
- **Library**: `build/release/src/libduckdb.so`

## Running Tests

The tests compare DeciDB with a Gurobi oracle, so they need:

- a full [Gurobi](https://www.gurobi.com) install with a valid license. The `gurobipy` package's bundled trial license
  is limited in model size. Its major version must match your license; `make decide-setup` installs the latest allowed
  by `test/decide/requirements.txt`.
- DeciDB finds the Gurobi library through `GUROBI_HOME`, `LD_LIBRARY_PATH`, `~/gurobi*/linux64/lib` or
  `/opt/gurobi*/linux64/lib`.
- network access on the first run, to fetch Python packages and DuckDB's `tpch` extension.

```bash
make decide-test       # Run DECIDE differential tests
make decide-setup      # Setup test environment only
```

Tests are located in [test/decide/](test/decide/).

## Example Problem Domains

DeciDB can express a wide range of optimization problems directly in SQL:

- **Knapsack / Packing** — Maximize value within weight or budget limits
- **Diet / Nutrition** — Meet nutritional targets while minimizing cost
- **Portfolio Selection** — Maximize return under risk constraints
- **Resource Allocation** — Assign limited resources to maximize output
- **Production Planning** — Optimize production quantities with capacity constraints
- **Assignment** — Assign items to resources optimally
- **Scheduling** — Complex constraint satisfaction over time slots
- **Multi-period Optimization** — Time-indexed decision problems with carry-over constraints

## Documentation

Full documentation lives in [context/docs/](context/docs/). Start with the [README there](context/docs/README.md) for navigation and reading order.

Key areas:

- [language/](context/docs/language/guide.md) — The DECIDE language: syntax, scopes (`when`, `per`, `by`), functions, errors
- [pipeline/](context/docs/README.md#pipeline-stages) — The eight pipeline stages, one folder each
- [pipeline/04_canonicalizer/](context/docs/pipeline/04_canonicalizer/done.md) — The constraint/objective shape contract
- [pipeline/05_optimizer/](context/docs/pipeline/05_optimizer/done.md) — Optimizer rewrite strategies

## Research

DeciDB is developed by the [HUDA Lab](https://huda-lab.github.io/) (NYU Abu Dhabi), and UMass Amherst.

**The system:**

- *DeciDB: In-Database Processing of Decision Queries* (CIDR 2027)

**Foundation papers:**

- *Scalable Package Queries in Relational Database Systems* (VLDB 2016)
- *Scalable Computation of High-Order Optimization Queries* (ACM Communications, 2019)
- *Scaling Package Queries to a Billion Tuples* (VLDB 2024)

Contact: [support@decidb.com](mailto:support@decidb.com)

## License

DeciDB is released under the MIT License. See [LICENSE](LICENSE) for details.