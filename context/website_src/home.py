"""The DeciDB home page, built to the taste-skill page plan for a software page.

Every query, result, error and EXPLAIN line on it is run on the DeciDB binary by build.py when the site is built:
render() takes the build module (b) and uses its helpers, so a query that stops working fails the build.
"""

import html
import json
import os
import re
import textwrap

esc = html.escape

KNAPSACK = """SELECT item, value, weight, x AS take
FROM Items
DECIDE x(BOOL)
SUCH THAT SUM(x * weight) <= 50
MAXIMIZE SUM(x * value);"""

DIAGNOSE = """DIAGNOSE
SELECT item, x FROM Items
DECIDE x(BOOL)
SUCH THAT SUM(x * weight) <= 40
  AND SUM(x) >= 4
MAXIMIZE SUM(x * value);"""


def num(v):
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def words(names):
    """Names as a sentence lists them: "D2", "D2 and D3", "D1, D2 and D3"."""
    return ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else "".join(names)


# the problems in the home window, each over the tables of the example it is named after: its name in the window's
# list, the file its bar shows, the problem in plain words (the comment the query opens with), the query as (code,
# note) lines (each note becomes a SQL comment, so the window shows what DeciDB ran), the result's columns, the column
# whose chosen rows are marked, and the line under the result, worked out from the rows DeciDB returned
WINDOW = [
    {
        "slug": "knapsack",
        "name": "Pack a bag",
        "file": "pack-a-bag.sql",
        "ask": "A photographer can carry 50 kg of gear. Which items should go in the bag to make it worth the most?",
        "lines": [
            ("SELECT item, value, weight, x AS take", ""),
            ("FROM Items", ""),
            ("DECIDE x(BOOL)", "take it or leave it"),
            ("SUCH THAT SUM(x * weight) <= 50", "at most 50 kg"),
            ("MAXIMIZE SUM(x * value);", "worth the most"),
        ],
        "cols": ["item", "value", "weight", "take"],
        "mark": "take",
        "status": lambda rows: (
            f"{sum(1 for r in rows if r['take'])} of {len(rows)} items · value "
            f"{sum(r['value'] for r in rows if r['take'])} · {sum(r['weight'] for r in rows if r['take'])} of 50 kg"
        ),
    },
    {
        "slug": "production",
        "name": "Plan production",
        "file": "plan-production.sql",
        "ask": "Four plants can make the same part, each at its own cost and up to its own capacity. 500 parts are "
        "due. How many should each plant make so the order costs the least?",
        "lines": [
            ("SELECT plant, capacity, unit_cost, units", ""),
            ("FROM Plants", ""),
            ("DECIDE units(INT)", "parts each plant makes"),
            ("SUCH THAT units <= capacity", "no plant over capacity"),
            ("  AND SUM(units) >= 500", "500 parts in all"),
            ("MINIMIZE SUM(units * unit_cost);", "at the lowest cost"),
        ],
        "cols": ["plant", "capacity", "unit_cost", "units"],
        "mark": "units",
        "status": lambda rows: (
            f"{sum(r['units'] for r in rows)} parts from {sum(1 for r in rows if r['units'])} of {len(rows)} plants "
            f"· cost {sum(r['units'] * r['unit_cost'] for r in rows):,.0f}"
        ),
    },
    {
        "slug": "facility-location",
        "name": "Open depots",
        "file": "open-depots.sql",
        "ask": "Three depots can supply four customers. Opening a depot has a fixed cost, and every route a cost per "
        "unit shipped. Which depots should open, and what should each one ship?",
        "lines": [
            ("SELECT depot, customer, ship FROM (", ""),
            ("  SELECT D.depotID AS depot, C.customerID AS customer, ship", ""),
            ("  FROM Routes R JOIN Depots D USING (depotID)", ""),
            ("  JOIN Customers C USING (customerID)", ""),
            ("  DECIDE per D: open(BOOL), ship(INT)", "open? ship how much?"),
            ("  SUCH THAT per C: SUM(ship) by (C) >= C.demand", "fill every order"),
            ("    AND per D: SUM(ship) by (D) <= D.capacity * open", "open depots only"),
            ("  MINIMIZE SUM(R.unit_cost * ship)", "shipping costs"),
            ("         + SUM(per D: D.opening_cost * open)", "plus opening costs"),
            (") WHERE ship > 0;", ""),
        ],
        "cols": ["depot", "customer", "ship"],
        "lead": "1fr",
        "mark": "ship",
        # a depot ships only when it is open, so the depots in the result are the open ones
        "status": lambda rows: (
            f"{words(sorted({r['depot'] for r in rows}))} open · {sum(r['ship'] for r in rows)} units shipped"
        ),
    },
    {
        "slug": "fair-allocation",
        "name": "Share a budget fairly",
        "file": "share-a-budget.sql",
        "ask": "Four programs need 110 in total, but there is only 100 to give. How should it be split so the program "
        "served worst gets as much of its need as possible?",
        "lines": [
            ("SELECT program, need, ROUND(alloc, 1) AS alloc", ""),
            ("FROM Programs", ""),
            ("DECIDE alloc(REAL)", "what each program gets"),
            ("SUCH THAT alloc <= max_alloc", "no more than it can use"),
            ("  AND SUM(alloc) <= 100", "100 to give"),
            ("MAXIMIZE MIN(alloc / need);", "lift the worst served"),
        ],
        "cols": ["program", "need", "alloc"],
        "mark": "alloc",
        "status": lambda rows: (
            ("Every program gets" if max(shares(rows)) - min(shares(rows)) < 0.01 else "The worst served gets")
            + f" {min(shares(rows)):.0%} of its need"
        ),
    },
    {
        "slug": "matching",
        "name": "Match drivers to pickups",
        "file": "match-drivers.sql",
        "ask": "Four drivers and four pickups wait along one road. Who should collect which pickup so the total "
        "distance driven is as short as possible?",
        "lines": [
            ("SELECT driver, pickup, km FROM (", ""),
            ("  SELECT d.driver, p.pickup, ABS(d.km - p.km) AS km, x", ""),
            ("  FROM Drivers d CROSS JOIN Pickups p", ""),
            ("  DECIDE x(BOOL)", "pair them or not"),
            ("  SUCH THAT per d: SUM(x) by (d) = 1", "one pickup per driver"),
            ("    AND per p: SUM(x) by (p) = 1", "one driver per pickup"),
            ("  MINIMIZE SUM(ABS(d.km - p.km) * x)", "the least driving"),
            (") WHERE x = 1;", ""),
        ],
        "cols": ["driver", "pickup", "km"],
        "lead": "1fr",
        "status": lambda rows: f"{len(rows)} pairs · {sum(r['km'] for r in rows):g} km driven in total",
    },
]


def shares(rows):
    return [r["alloc"] / r["need"] for r in rows]


def annotated(ask, lines):
    """A query that opens with the problem as a SQL comment, wrapped to the query's widest line, and carries its notes
    as SQL comments, lined up in one column after the code."""
    at = max(len(code) for code, note in lines if note) + 2
    body = [f"{code:<{at}}-- {note}" if note else code for code, note in lines]
    head = textwrap.wrap(ask, width=max(map(len, body)), initial_indent="-- ", subsequent_indent="-- ")
    return "\n".join(head + body)


def grid(cols, rows, mark=None, steps=False, cls="", lead="1.4fr", table=False):
    """A result as the window draws it: a header row and one row per tuple, aligned on a CSS grid (the first column
    takes `lead` to the others' 1fr). `table` gives it the table roles, for a result that screen readers read."""
    role = (lambda r: f' role="{r}"') if table else (lambda r: "")
    style = f' style="--tpl: minmax(0, {lead}) repeat({len(cols) - 1}, minmax(0, 1fr))"'
    head = "".join(
        f'<span class="{"r" if isinstance(rows[0][c], (int, float)) else ""}"{role("columnheader")}>{esc(c)}</span>'
        for c in cols
    )
    out = [f'<div class="sq__grid {cls}"{style}{role("table")}><div class="sq__tr sq__th"{role("row")}>{head}</div>']
    for r in rows:
        on = " is-on" if mark and r.get(mark) not in (None, 0, False) else ""
        step = " data-step" if steps else ""
        cells = "".join(
            f'<span class="{"r" if isinstance(r[c], (int, float)) else ""}"{role("cell")}>'
            f'{esc(num(r[c]) if r[c] is not None else "NULL")}</span>'
            for c in cols
        )
        out.append(f'<div class="sq__tr{on}"{step}{role("row")}>{cells}</div>')
    out.append("</div>")
    return "".join(out)


def hero(b, ex_by_slug):
    """The first screen: the headline, and DeciDB's window with one tab per problem (the kit's tabs, system.js: a tab
    shows its panel and its file name in the bar). Each panel is its query, opening with the problem in plain words and
    with a note on each clause, all as SQL comments, and the rows DeciDB returned."""
    tabs, files, panels = [], [], []
    for i, p in enumerate(WINDOW):
        query = annotated(p["ask"], p["lines"])
        rows = b.rows_of("index.html hero", ex_by_slug[p["slug"]]["setup"], query)
        if not rows:
            continue
        key, reach, hide = ("true", "", "") if i == 0 else ("false", ' tabindex="-1"', " hidden")
        tabs.append(
            f'<button class="hw__row" type="button" role="tab" id="hw-tab-{i}" aria-controls="hw-panel-{i} hw-file-{i}" '
            f'aria-selected="{key}"{reach}>{esc(p["name"])}</button>'
        )
        files.append(f'<span id="hw-file-{i}"{hide}>{esc(p["file"])}</span>')
        result = grid(p["cols"], rows, mark=p.get("mark"), steps=True, lead=p.get("lead", "1.4fr"), table=True)
        panels.append(
            f"""
              <div class="hw__panel" role="tabpanel" id="hw-panel-{i}" aria-labelledby="hw-tab-{i}" style="--sql-ch: {max(map(len, query.splitlines()))}"{hide}>
                <pre class="hw__sql"><code>{b.hl_sql(query)}</code></pre>
                <div class="hw__out">{result}<div class="hw__status" data-step><i aria-hidden="true"></i>{esc(p["status"](rows))}</div><a class="hw__more" href="examples/{p["slug"]}.html">See the whole example{b.ARROW}</a></div>
              </div>"""
        )
    return f"""
  <section class="hero hero--centred" data-enter aria-labelledby="hero-h">
    <div class="wrap"><div class="hero-text">
      <div class="hero__c">
        <h1 id="hero-h">Decision-making in your database</h1>
        <p class="hero__lead">Describe a decision in SQL and get the best choice back as rows.</p>
        <div class="btn-row"><a class="btn btn--primary" href="getting-started.html#install">Install DeciDB</a><a class="btn btn--secondary" href="demo.html">Try it live</a><a class="btn btn--secondary" href="guide.html">Read the guide</a></div>
      </div>
      <div class="hero__window" data-fx="grain-gradient" data-fx-seed="7">
        <div class="ly-piece ui ui-hw hw hw--tabs" data-hw>
          <div class="hw__bar"><span class="hw__dots" aria-hidden="true"><i></i><i></i><i></i></span><span><b>decidb</b> · {"".join(files)}</span><span class="hw__sp"></span><span class="hw__meta">in-memory</span></div>
          <div class="hw__body">
            <div class="hw__list"><div class="hw__q" aria-hidden="true">Examples</div><div class="hw__tabs" role="tablist" aria-label="Example problems" aria-orientation="vertical">{"".join(tabs)}</div></div>
            <div class="hw__main">{"".join(panels)}
            </div>
          </div>
        </div>
      </div>
    </div></div>
  </section>"""


SAGE = '{"bg":"#cdd6c6","surface":"#dce3d6","ink":"#262d24","accent":"#6c8e63"}'
SKY = '{"bg":"#c6d3df","surface":"#d6e0e9","ink":"#25303a","accent":"#7f9fbd"}'
STILL = '{"drift":0,"speed":0}'

# the same bag, solved the usual way: read the rows out, model them in a solver library, write the answer back
# (checked by hand with PuLP 2.9 on the Items table: it takes the laptop, camera and lens, as the DECIDE query does)
WITHOUT = """import duckdb, pulp

rows = duckdb.sql("SELECT * FROM Items").fetchall()

bag = pulp.LpProblem("bag", pulp.LpMaximize)
take = {i: pulp.LpVariable(i, cat="Binary") for i, _, _ in rows}
bag += pulp.lpSum(v * take[i] for i, v, _ in rows)
bag += pulp.lpSum(w * take[i] for i, _, w in rows) <= 50
bag.solve()

answer = [(i, round(take[i].value())) for i, _, _ in rows]
duckdb.sql("CREATE TABLE Answer (item VARCHAR, take INT)")
duckdb.executemany("INSERT INTO Answer VALUES (?, ?)", answer)"""

# the problems on the home page: one of each kind, each linking to its example page, with lines from its query and
# the columns of its answer that show the decision (a column repeated across a key's rows is shown once per key)
PROBLEMS = [
    (
        "knapsack",
        "Budget constraints",
        "Pick rows under a weight or cost limit.",
        "DECIDE x(BOOL)\nSUCH THAT SUM(x * weight) <= 50\nMAXIMIZE SUM(x * value)",
        ["item", "take"],
    ),
    (
        "production",
        "Production plans",
        "How much each plant makes.",
        "DECIDE units(INT)\nSUCH THAT units <= capacity\n  AND SUM(units) >= 500\nMINIMIZE SUM(units * unit_cost)",
        ["plant", "units"],
    ),
    (
        "assignment",
        "Assignment decisions",
        "One person for every task.",
        "DECIDE assign(BOOL)\nSUCH THAT per task:\n  SUM(assign) by (task) = 1\nMAXIMIZE SUM(assign * score)",
        ["task", "worker"],
    ),
    (
        "facility-location",
        "Depot decisions",
        "Which depots open, and what ships.",
        "DECIDE per D: open(BOOL), ship(INT)\nSUCH THAT per D: SUM(ship)\n  by (D) <= D.capacity * open\nMINIMIZE SUM(R.unit_cost * ship)\n  + SUM(per D: D.opening_cost * open)",
        ["depotID", "open"],
    ),
]


def card(title, line, seed, palette, params, label, inner, fit=420):
    """An open card: its title and line on the page, and under them a painted panel holding a drawn pane whole."""
    return f"""
          <article class="card card--row card--open span-6 m-nolift">
            <h3>{title}</h3>
            <p>{line}</p>
            <div class="panel" data-fx="painterly-landscape" data-fx-seed="{seed}" data-fx-palette='{palette}' data-fx-params='{params}' style="background-color: {json.loads(palette)['bg']}">
              <div class="stage" role="img" aria-label="{esc(label)}"><div class="at-rise fit" style="--fit-max:{fit}px;--ax:max(24px, 50% - {fit // 2}px);--ay:32px;--ay-sm:20px">
                {inner}
              </div></div>
            </div>
          </article>"""


def cards(name, heading, items, link=""):
    """A section of cards under one heading: side by side on a laptop (the groups dissolve into the section's
    grid), and on a phone the heading with the first half, then the rest, one screen each."""
    half = (len(items) + 1) // 2
    end = f'\n        <p class="group__end">{link}</p>' if link else ""
    return f"""
  <section class="section g2m pair" id="{name}" aria-labelledby="{name}-h">
    <div class="wrap grid">
      <div class="group">
        <div class="section-head"><h2 id="{name}-h">{heading}</h2></div>{"".join(items[:half])}
      </div>
      <div class="group">{"".join(items[half:])}{end}
      </div>
    </div>
  </section>"""


def why(b, ex_by_slug):
    rows = b.rows_of("index.html why", ex_by_slug["knapsack"]["setup"], KNAPSACK)
    taken = [r["item"] for r in rows if r["take"]]
    without = card(
        "Without DeciDB",
        "Read the rows out, rebuild the problem in a solver library, solve it, and load the answer back in.",
        31,
        SKY,
        STILL,
        "Thirteen lines of Python: read the items from the database, build a PuLP model with one binary variable per item, "
        "solve it, and insert the answer into a new table.",
        f'<div class="ui ui-sq sq" aria-hidden="true"><pre class="sq__code"><code>{b.highlight(WITHOUT, "python")}</code></pre></div>',
        fit=520,
    )
    with_ = card(
        "With DeciDB",
        "One query over the table. The answer comes back as rows, ready to join with the rest of your data.",
        32,
        SAGE,
        STILL,
        f"One DECIDE query over the same table; it returns every item with take set to 1 for the {', '.join(taken)}.",
        f'<div class="ui ui-sq sq" aria-hidden="true"><pre class="sq__code"><code>{b.hl_sql(KNAPSACK)}</code></pre>'
        f'<div class="sq__out">{grid(["item", "value", "weight", "take"], rows, mark="take")}</div></div>',
        fit=520,
    )
    return cards("why", "Why decision-making belongs in the database", [without, with_])


def problems(b, ex_by_slug):
    items = []
    for slug, title, line, lines, cols in PROBLEMS:
        ex = ex_by_slug[slug]
        shown, seen = [], set()
        for r in b.rows_of("index.html problems", ex["setup"], ex["query"]):
            row = {c: r[c] for c in cols}
            if tuple(row.values()) not in seen:
                seen.add(tuple(row.values()))
                shown.append(row)
        mark = cols[-1] if isinstance(shown[0][cols[-1]], int) else None
        items.append(
            f'<a class="prob span-3" href="examples/{slug}.html"><h3>{esc(title)}</h3><p>{esc(line)}</p>'
            f'<div class="ui ui-sq sq" aria-hidden="true"><pre class="sq__code"><code>{b.hl_sql(lines)}</code></pre>'
            f'<div class="sq__out">{grid(cols, shown, mark=mark)}</div></div></a>'
        )
    items = "".join(items)
    return f"""
  <section class="section" id="problems" aria-labelledby="problems-h">
    <div class="wrap">
      <div class="section-head">
        <h2 id="problems-h">Problems DeciDB solves. <span class="muted">Choosing and allocating over rows.</span></h2>
      </div>
      <div class="grid probs fill">{items}</div>
      <p class="group__end"><a class="link" href="examples.html">See all {len(b.EX.EXAMPLES)} examples{b.ARROW}</a></p>
    </div>
  </section>"""


def diagnose(b, ex_by_slug):
    """What DeciDB does for a query with no answer: DIAGNOSE names the clause to change and by how much."""
    drows = b.rows_of("index.html diagnose", ex_by_slug["diagnose"]["setup"], DIAGNOSE)
    fix = [r for r in drows if r.get("clause")]
    first = fix[0] if fix else {"clause": "", "suggested_change": ""}
    target = [r for r in drows if r.get("edit_source") == "achievable_objective"]
    objective = num(target[0]["amount"]) if target else ""
    shown = [{"suggested_change": r["suggested_change"], "amount": r["amount"]} for r in fix]
    limit = re.search(r"(\d+(?:\.\d+)?)\s*$", first["suggested_change"] or "")
    return f"""
  <section class="section split m2" id="diagnose" aria-labelledby="diagnose-h">
    <div class="wrap grid grid--top">
      <div class="span-5 split-col">
        <h2 id="diagnose-h">When there is no answer</h2>
        <p class="t-lead">No four of the photographer's items weigh 40 kg or less, so this query has no answer. Put
          DIAGNOSE in front of it and DeciDB says what to change: a weight limit of {limit.group(1) if limit else "?"}.</p>
        <ul class="facts">
          <li>The clause that is too tight, and the smallest change that gives an answer</li>
          <li>The best value you would then reach: {objective} here</li>
          <li>A table like any other result, to filter or join</li>
        </ul>
        <p class="split-col__end"><a class="link" href="features.html#diagnose">Read about DIAGNOSE{b.ARROW}</a></p>
      </div>
      <div class="panel diag span-6 start-7" data-fx="painterly-landscape" data-fx-seed="42" data-fx-palette='{SAGE}' data-fx-params='{STILL}' style="background-color: {json.loads(SAGE)["bg"]}">
        <div class="stage" role="img" aria-label="{esc(f"DIAGNOSE suggests changing {first['clause']} to {first['suggested_change']}, which reaches a value of {objective}.")}"><div class="at-rise fit" style="--fit-max:420px;--ax:max(24px, 50% - 210px);--ay:calc(50% - 130px);--ay-sm:20px">
          <div class="ui ui-sq sq" aria-hidden="true"><pre class="sq__code"><code>{b.hl_sql(DIAGNOSE)}</code></pre>
          <div class="sq__out">{grid(["suggested_change", "amount"], shown, lead="3fr") if shown else ""}</div></div>
        </div></div>
      </div>
    </div>
  </section>"""


# what DeciDB is built on, reads, runs from and solves with, as one row of chips under the three clauses: (icon file,
# name)
RUNS = [
    ("duckdb.svg", "Built on DuckDB"),
    ("apacheparquet.svg", "Parquet and CSV"),
    ("python.svg", "Python"),
    ("ui-terminal.svg", "Command line"),
    ("ui-sigma.svg", "HiGHS"),
    ("gurobi.svg", "Gurobi"),
]


def chip(b, icon, name):
    """An icon and its name. A glyph (ui-*) is drawn inline so it takes the text colour; a logo keeps its own."""
    if icon.startswith("ui-"):
        svg = open(os.path.join(b.SITE, "assets", "icons", icon)).read().strip()
        mark = svg.replace("<svg ", '<svg class="ic ic-svg" aria-hidden="true" focusable="false" ', 1)
    else:
        mark = f'<img class="ic" src="assets/icons/{icon}" alt="" width="18" height="18">'
    return f'<li class="ic-chip">{mark}{esc(name)}</li>'


def statement(b):
    parts = [
        ("DECIDE x(BOOL)", "The decisions: what DeciDB chooses, one per row, per key or per query."),
        ("SUCH THAT ...", "The constraints: the rules every answer follows, on each row or on totals."),
        ("MAXIMIZE ...", "The objective: what makes an answer best. Leave it out to ask for any answer that fits."),
    ]
    cols = "".join(f'<div class="span-4 part"><code>{b.hl_sql(c)}</code><p>{esc(t)}</p></div>' for c, t in parts)
    runs = "".join(chip(b, icon, name) for icon, name in RUNS)
    return f"""
  <section class="section bg-mist" id="statement" aria-labelledby="statement-h">
    <div class="wrap">
      <div data-moment="liquid-type" class="section-head statement">
        <h2 id="statement-h" class="mo-lt__type">The query is the model</h2>
        <p>Three clauses added to a SELECT. The rows never leave the database, from the scan to the answer.</p>
      </div>
      <div class="grid parts">{cols}</div>
      <ul class="runs ic-chip-row" aria-label="What DeciDB is built on, reads, runs from and solves with">{runs}</ul>
      <p class="group__end"><a class="link" href="guide.html">Read the guide, clause by clause{b.ARROW}</a></p>
    </div>
  </section>"""


PLAN = """<!-- type: software (a developer tool: SQL with a DECIDE clause)
     deal: hero centred, palette white-link-blue (a white sheet and a biro blue, the blue of DeciDB's own
     logo, for a tool whose answers are tables of numbers), type geist, radius sharp, nav mega (nav-cards
     dealt first; it needs two to four products and DeciDB is one), close word, footer statement, rhythm
     space, buttons pill, mark: DeciDB's own logo, lit ground sage, ground statement bg-mist,
     effect grain-gradient in the hero frame, card ground painterly-landscape
     moments: liquid-type in #statement (the one sentence that sums DeciDB up answers the pointer)
     motion: hero entrance (the name first, then what to do); the window's result rows arrive when a problem is
     chosen (a query returning its rows); hover on every link and button
     sections: hero (a window of five problems in plain words, each with its query and answer), why in the
     database, the three clauses (with what DeciDB runs on), problems, DIAGNOSE, get started. The home page speaks
     to what DeciDB is for; how it works (query rewriting, solvers, the plan) is on the How it works pages -->"""


def render(b):
    ex_by_slug = {ex["slug"]: ex for ex in b.EX.EXAMPLES}
    head = b.head(
        "DeciDB: decision-making in your database",
        "DeciDB adds a DECIDE clause to SQL: say what to choose, the rules it must follow and the goal, and get the "
        "best choice back as rows.",
        "",
        extra=(
            '<script src="assets/backgrounds/backgrounds.js"></script>\n'
            "<script>document.documentElement.classList.add('mo-js');"
            "setTimeout(()=>document.documentElement.classList.add('mo-safe'),2500)</script>\n"
            '<link rel="modulepreload" href="assets/moments/moments.js">\n'
            '<link rel="modulepreload" href="assets/moments/lib.js">\n'
            '<link rel="modulepreload" href="assets/moments/liquid-type/moment.js">\n'
        ),
    )
    main = hero(b, ex_by_slug) + why(b, ex_by_slug) + statement(b) + problems(b, ex_by_slug) + diagnose(b, ex_by_slug)
    return f"""{head}
<body class="home">
{PLAN}
{b.header("", "")}
<main id="top">{main}
</main>
{b.closing("")}
{b.scripts("", "")}
</body>
</html>
"""
