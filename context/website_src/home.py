"""The DeciDB home page: what DeciDB is, in four short parts, for someone who writes SQL.

It says what DeciDB does and sends the reader to the documentation for how. Its queries run on the DeciDB binary when
the site is built (build.py), so one that stops working fails the build; render() takes the build module as b.
"""

import html

esc = html.escape

KNAPSACK = """SELECT item, value, weight, x AS take
FROM Items
DECIDE x(BOOL)
SUCH THAT SUM(x * weight) <= 50
MAXIMIZE SUM(x * value);"""

DIAGNOSE = """SELECT state, clause, suggested_change
FROM (DIAGNOSE
      SELECT item, x FROM Items
      DECIDE x(BOOL)
      SUCH THAT SUM(x * weight) <= 40
        AND SUM(x) >= 4
      MAXIMIZE SUM(x * value))
WHERE clause IS NOT NULL;"""

# the three clauses of KNAPSACK: the clause, its job, one line on it
CLAUSES = [
    ("DECIDE x(BOOL)", "What to choose", "A yes or no for each item. It can also be a whole number or an amount."),
    ("SUCH THAT SUM(x * weight) <= 50", "The rules", "The chosen items weigh 50 kg or less."),
    ("MAXIMIZE SUM(x * value)", "The goal", "Of all the choices that fit, take the most valuable."),
]

# what a reader asks for, and what DeciDB runs to answer it
ANSWERS = [
    ("The best two films per genre", "a ranking"),
    ("As many tickets as fit the sprint", "a sort and a running total"),
    ("A fair split of a budget", "a few sums"),
    ("Anything else", "a solver: HiGHS, included, or Gurobi"),
]


def opening(b, setup):
    rows = b.rows_of("index.html opening", setup, KNAPSACK)
    query = b.runnable("index.html", "knapsack", KNAPSACK, rows, ("take",), "take", "Pack a 50 kg bag")
    return f"""
  <section class="opening" aria-labelledby="hero-h">
    <div class="wrap opening__grid">
      <div>
        <h1 id="hero-h">Decision-making in your database</h1>
        <p class="opening__lead">DeciDB is DuckDB with three extra clauses. Describe a decision in SQL, and get the best
          choice back as rows.</p>
        <div class="btn-row"><a class="btn btn--primary" href="examples.html">See examples</a><a class="btn btn--secondary" href="getting-started.html#install">Install</a></div>
      </div>
      {query}
    </div>
  </section>"""


def clauses(b):
    cards = "".join(
        f'<li class="clause"><code>{b.hl_sql(code, {"x"})}</code><h3>{esc(title)}</h3><p>{esc(line)}</p></li>'
        for code, title, line in CLAUSES
    )
    return f"""
  <section class="band" id="clauses" aria-labelledby="clauses-h">
    <div class="wrap">
      <h2 id="clauses-h">Three clauses added to a SELECT</h2>
      <p class="band__lead">The query above picks the items to pack in a 50 kg bag so that their total value is as high as possible.</p>
      <ul class="clauses">{cards}</ul>
      <p class="band__end"><a class="link" href="docs/sql-users.html">Learn the language{b.ARROW}</a></p>
    </div>
  </section>"""


def rewriting(b):
    rows = "".join(f'<tr><th scope="row">{esc(ask)}</th><td>{esc(how)}</td></tr>' for ask, how in ANSWERS)
    return f"""
  <section class="band band--tint" id="rewriting" aria-labelledby="rewriting-h">
    <div class="wrap pair">
      <div>
        <h2 id="rewriting-h">Some problems need no solver</h2>
        <p class="band__lead">Choosing the best rows under a set of limits usually takes an optimization solver. Nine kinds
          of problem have an exact answer that sorting, ranking and totals can compute, and DeciDB answers those
          without one.</p>
        <p class="band__end"><a class="link" href="docs/sql-users.html#no-solver">The nine problem classes{b.ARROW}</a>
          <a class="link" href="docs/developers.html#rules">How each one is rewritten{b.ARROW}</a></p>
      </div>
      <table class="answers">
        <thead><tr><th scope="col">You ask for</th><th scope="col">DeciDB runs</th></tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </div>
  </section>"""


def diagnose(b, setup):
    """DIAGNOSE on a query with no answer; run.js offers the change it suggests as a button."""
    rows = b.rows_of("index.html diagnose", setup, DIAGNOSE)
    query = b.runnable(
        "index.html",
        "knapsack",
        DIAGNOSE,
        rows,
        ("clause", "suggested_change"),
        None,
        "A query with no answer",
    )
    return f"""
  <section class="band" id="diagnose" aria-labelledby="diagnose-h">
    <div class="wrap">
      <h2 id="diagnose-h">When no answer fits</h2>
      <p class="band__lead">This query asks for at least four items that weigh 40 kg or less together, and no four items are
        that light. <code>DIAGNOSE</code> finds the smallest change that gives an answer.</p>
      {query}
      <p class="band__end"><a class="link" href="docs/sql-users.html#diagnose">How to use DIAGNOSE{b.ARROW}</a></p>
    </div>
  </section>"""


def render(b):
    setup = b.FX.FIXTURES["knapsack"]["setup"]
    head = b.head(
        "DeciDB: decision-making in your database",
        "DeciDB is DuckDB with three extra clauses: say what to choose, the rules it must follow and the goal, and get "
        "the best choice back as rows.",
        "",
    )
    main = opening(b, setup) + clauses(b) + rewriting(b) + diagnose(b, setup)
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
