"""The DeciDB home page: what DeciDB is for, in five short parts, for someone who writes SQL.

It opens on one decision, who works which shift, and sends the reader to the examples and the documentation for the rest.
Its queries run on the DeciDB binary when the site is built (build.py), so one that stops working fails the build;
render() takes the build module as b.
"""

import html

esc = html.escape

ROSTER = """SELECT nurse, shift, cost, works
FROM Availability
DECIDE works BOOL
SUCH THAT
  per shift: SUM(works) by (shift) = 1
  AND per nurse: SUM(works) by (nurse) <= 1
MINIMIZE SUM(cost * works);"""

DIAGNOSE = """DIAGNOSE
SELECT nurse, shift, cost, works
FROM Availability
DECIDE works BOOL
SUCH THAT
  per shift: SUM(works) by (shift) = 2
  AND per nurse: SUM(works) by (nurse) <= 1
MINIMIZE SUM(cost * works);"""

# the kinds of decision DeciDB makes: its name, one case, the example that solves it
DECISIONS = [
    ("Choose", "Pick five stocks with the highest expected return, within a risk budget.", "diversification"),
    ("Assign", "Give every task to one person, so that the skills fit best.", "assignment"),
    ("Allocate", "Split a budget so that the worst-served program gets as much as possible.", "fair-allocation"),
    ("Plan", "Set how much each plant makes, to meet demand at the lowest cost.", "production"),
    ("Locate", "Open the depots that serve every customer at the lowest cost.", "facility-location"),
    ("Balance", "Spread jobs over two machines so that the busier one finishes as early as possible.", "makespan"),
]

# the three clauses of ROSTER: the clause, its job, one line on it
CLAUSES = [
    ("DECIDE works BOOL", "What to choose", "A yes or no for each row. It can also be a whole number or an amount."),
    (
        "SUCH THAT per shift: SUM(works) by (shift) = 1",
        "The rules",
        "Every shift gets one nurse. A second rule gives each nurse at most one shift.",
    ),
    (
        "MINIMIZE SUM(cost * works)",
        "The goal",
        "Of all the rosters that follow the rules, take the cheapest. MAXIMIZE asks for the most instead.",
    ),
]

# what a reader asks for, and what DeciDB runs to answer it
ANSWERS = [
    ("The best two films per genre", "a ranking"),
    ("As many tickets as fit the sprint", "a sort and a running total"),
    ("A fair split of a budget", "a few sums"),
    ("Anything else", "a solver: HiGHS, included, or Gurobi"),
]


def opening(b, setup):
    rows = b.rows_of("index.html opening", setup, ROSTER)
    query = b.runnable("index.html", "roster", ROSTER, rows, ("works",), "works", "Staff every shift")
    return f"""
  <section class="opening" aria-labelledby="hero-h">
    <div class="wrap opening__grid">
      <div>
        <h1 id="hero-h">Decision-making in your database</h1>
        <p class="opening__lead">Who works which shift? What should ship, and from where? DeciDB answers questions like
          these from the data in your tables. Write the choice, the rules and the goal in SQL, and get the best decision
          back as rows.</p>
        <div class="btn-row"><a class="btn btn--primary" href="examples.html">See examples</a><a class="btn btn--secondary" href="getting-started.html#install">Install</a></div>
      </div>
      {query}
    </div>
  </section>"""


def decisions(b):
    titles = {ex["slug"]: ex["title"] for ex in b.EX.EXAMPLES}
    cards = "".join(
        f'<a class="ref" href="examples/{slug}.html"><h3>{esc(kind)}</h3><p>{esc(case)}</p>'
        f'<span class="link">{esc(titles[slug])}</span></a>'
        for kind, case, slug in DECISIONS
    )
    return f"""
  <section class="band" id="decisions" aria-labelledby="decisions-h">
    <div class="wrap">
      <h2 id="decisions-h">Decisions you can make</h2>
      <p class="band__lead">A decision problem has choices to make, rules to follow, and a goal that says which answer is best.
        Each of these is one query.</p>
      <div class="refs refs--3">{cards}</div>
      <p class="band__end"><a class="link" href="examples.html">All {len(b.EX.EXAMPLES)} examples{b.ARROW}</a></p>
    </div>
  </section>"""


def clauses(b):
    cards = "".join(
        f'<li class="clause"><code>{b.hl_sql(code, {"works"})}</code><h3>{esc(title)}</h3><p>{esc(line)}</p></li>'
        for code, title, line in CLAUSES
    )
    return f"""
  <section class="band band--tint" id="clauses" aria-labelledby="clauses-h">
    <div class="wrap">
      <h2 id="clauses-h">DeciQL: SQL with three more clauses</h2>
      <p class="band__lead">DeciDB is built on DuckDB and runs its SQL. DeciQL adds three clauses to
        <code>SELECT</code>. In the query above, they find the cheapest roster that covers every shift.</p>
      <ul class="clauses">{cards}</ul>
      <p class="band__end"><a class="link" href="docs/sql-users.html">Learn the language{b.ARROW}</a></p>
    </div>
  </section>"""


def rewriting(b):
    rows = "".join(f'<tr><th scope="row">{esc(ask)}</th><td>{esc(how)}</td></tr>' for ask, how in ANSWERS)
    return f"""
  <section class="band" id="rewriting" aria-labelledby="rewriting-h">
    <div class="wrap pair">
      <div>
        <h2 id="rewriting-h">Some problems need no solver</h2>
        <p class="band__lead">Choosing the best rows under a set of limits usually takes an optimization solver. Fourteen kinds
          of problem have an exact answer that sorting, ranking and totals can compute, and DeciDB answers those
          without one.</p>
        <p class="band__end"><a class="link" href="docs/sql-users.html#no-solver">The fourteen problem classes{b.ARROW}</a>
          <a class="link" href="docs/developers.html#rules">How each one is rewritten{b.ARROW}</a></p>
      </div>
      <table class="answers">
        <thead><tr><th scope="col">You ask for</th><th scope="col">DeciDB runs</th></tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </div>
  </section>"""


def diagnose(b, setup):
    """DIAGNOSE on a query with no answer; run.js offers the repair it suggests as a button."""
    rows = b.rows_of("index.html diagnose", setup, DIAGNOSE)
    query = b.runnable(
        "index.html",
        "roster",
        DIAGNOSE,
        rows,
        ("repair", "objective"),
        None,
        "A query with no answer",
    )
    return f"""
  <section class="band band--tint" id="diagnose" aria-labelledby="diagnose-h">
    <div class="wrap">
      <h2 id="diagnose-h">When no answer fits</h2>
      <p class="band__lead">This query asks for two nurses on every shift, but each of the three nurses can work only one.
        <code>DIAGNOSE</code> finds the smallest change that gives an answer.</p>
      {query}
      <p class="band__end"><a class="link" href="docs/sql-users.html#diagnose">How to use DIAGNOSE{b.ARROW}</a></p>
    </div>
  </section>"""


def render(b):
    setup = b.FX.FIXTURES["roster"]["setup"]
    head = b.head(
        "DeciDB: decision-making in your database",
        "DeciDB is a database that makes decisions, such as who works which shift or what to ship. Write the choice, the "
        "rules and the goal in SQL, and get the best decision back as rows.",
        "",
    )
    main = opening(b, setup) + decisions(b) + clauses(b) + rewriting(b) + diagnose(b, setup)
    return f"""{head}
<body class="home">
{b.header("", "")}
<main id="top"><div class="bands">{main}
</div></main>
{b.closing("")}
{b.scripts("")}
</body>
</html>
"""
