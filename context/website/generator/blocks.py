"""The parts of a page that hold code: code blocks, results, and the macros that run a query and show both.

  <!--sql run="DATABASE" dec="x,y" on="x"-->QUERY<!--/sql-->    a query the reader can edit and run (static/engine/): the
                                                               build runs it here and records its result; the dec
                                                               columns read "?" until the reader presses Run; rows
                                                               where on= is set are marked
  <!--sql run="DATABASE" dec="x" static-->QUERY<!--/sql-->      the same, its result shown as it is
  <!--sql check="DATABASE"-->QUERY<!--/sql-->                   run here, show only the query
  <!--sql check="DATABASE" frag-->CONSTRAINTS<!--/sql-->        splice into the database's template
  <!--sql check="DATABASE" expect="text" show-->...             must fail with that text; show the error
                                                               (status="..." says when it failed)
  <!--sql check="DATABASE" warn="text"-->...                    must run and print that warning; show it
  direct="RULE" on any of them                                 EXPLAIN must name this direct-solve rule
  <!--explain check="DATABASE"-->QUERY<!--/explain-->           the query, then its EXPLAIN DECIDE node, or with
                                                               `rewrite` the lines of its rewrite
  <!--plan check="DATABASE"-->QUERY<!--/plan-->                 the query, then the operators of its plan
  <!--model check="DATABASE" lines="row,ind"-->QUERY<!--/model--> the query, then the model it builds
                                                               (DECIDB_DUMP_MODEL); `dump-only` leaves the query out
  env="NAME=value" on check= and model                         run the binary with that variable set
  <!--sql-->QUERY<!--/sql-->                                    shown only (grammar sketches)
  <!--bash-->, <!--python-->, <!--text-->                       other code blocks

A DATABASE is databases/<name>.sql, or the setup of the example of that name; databases/<name>.template.sql is the query
whose {CLAUSES} a `frag` replaces. A macro whose query does not do what it says adds a line to FAILURES, and the build
fails."""

import json
import re

from .decidb import direct_rule, parse_json_rows, plan_json, plan_node, rewrite_fields, run_sql
from .highlight import WORDS, esc, highlight, hl_sql

DATABASES = {}  # name to its setup SQL (build.py fills both)
TEMPLATES = {}  # name to the query a fragment is spliced into
FAILURES = []


def code_block(code, lang="sql", title=None, status=None, context=None):
    """A code block with its title bar. `context` is the whole query a fragment belongs to, for its decisions."""
    code = code.strip("\n")
    label = title or {"sql": "SQL", "bash": "Shell", "python": "Python"}.get(lang, "Output")
    ok = '<span class="code__ok">Verified</span>' if status == "ok" else ""
    return (
        f'<div class="code" data-lang="{lang}"><div class="code__head"><span class="code__title">{esc(label)}</span>{ok}'
        f'<button class="code__copy" type="button" hidden>Copy</button></div>'
        f"<pre><code>{highlight(code, lang, context)}</code></pre></div>"
    )


def fmt_value(v):
    if v is None:
        return "NULL", "null"
    if isinstance(v, bool):
        return ("true" if v else "false"), ""
    if isinstance(v, (int, float)):
        if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
            return f"{v:.1f}", "num"
        return str(v), "num"
    return str(v), ""


def result_table(rows, dec=(), on=None, max_rows=40):
    if not rows:
        return '<div class="output"><div class="output__head"><span>Result</span><span>0 rows</span></div></div>'
    cols = list(rows[0].keys())

    def is_num(c):
        values = [r[c] for r in rows if r[c] is not None]
        return bool(values) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)

    head = "".join(
        f'<th scope="col" class="{" ".join(x for x in ["num" if is_num(c) else "", "dec" if c in dec else ""] if x)}">{esc(c)}</th>'
        for c in cols
    )
    trs = []
    for r in rows[:max_rows]:
        cls = ' class="on"' if on is not None and r.get(on) not in (None, 0, 0.0, False) else ""
        tds = []
        for c in cols:
            text, kind = fmt_value(r[c])
            classes = " ".join(
                dict.fromkeys(x for x in ["num" if is_num(c) else "", kind, "dec" if c in dec else ""] if x)
            )
            tds.append(f'<td class="{classes}">{esc(text)}</td>' if classes else f"<td>{esc(text)}</td>")
        trs.append(f"<tr{cls}>{''.join(tds)}</tr>")
    n = len(rows)
    right = f"{n} row{'s' if n != 1 else ''}"
    return (
        f'<div class="output"><div class="output__head"><span>Result</span><span>{right}</span></div>'
        f'<div class="output__scroll"><table><thead><tr>{head}</tr></thead><tbody>{"".join(trs)}</tbody></table></div></div>'
    )


def error_box(message, status="refused before solving", kind="Error"):
    return (
        f'<div class="output output--error"><div class="output__head"><span>{kind}</span><span>{esc(status)}</span></div>'
        f"<pre>{esc(message)}</pre></div>"
    )


def attr(attrs, name, default=None):
    m = re.search(name + r'="([^"]*)"', attrs)
    return m.group(1) if m else default


def has_flag(attrs, name):
    return re.search(r"(^|\s)" + name + r"(\s|$)", attrs) is not None


def where(page, code):
    return f"{page}: {code.strip().splitlines()[0][:90]}"


def env_of(attrs):
    """The environment a block asks for: env="A=1 B=2"."""
    return dict(pair.split("=", 1) for pair in (attr(attrs, "env", "") or "").split() if "=" in pair)


def expand_sql(attrs, code, page):
    code = code.strip("\n")
    title = attr(attrs, "title")
    run_fx = attr(attrs, "run")
    check_fx = attr(attrs, "check")
    expect = attr(attrs, "expect")
    db = run_fx or check_fx
    if not db:
        return code_block(code, "sql", title)
    setup = DATABASES[db]
    query = TEMPLATES[db].replace("{CLAUSES}", code.strip()) if has_flag(attrs, "frag") else code
    ctx = query if has_flag(attrs, "frag") else None
    sql = setup + "\n" + query.rstrip().rstrip(";") + ";\n"
    ok, out, err = run_sql(sql, env=env_of(attrs))
    if expect is not None:
        msg = err + out
        if ok or expect not in msg:
            FAILURES.append(f"{where(page, code)}\n    expected an error with {expect!r}, got ok={ok}: {msg[:300]}")
            return code_block(code, "sql", title, None, ctx)
        if has_flag(attrs, "show"):
            first = msg.strip().splitlines()[0]
            box = error_box(first, attr(attrs, "status", "refused before solving"))
            return f'<div class="qr">{code_block(code, "sql", title, None, ctx)}{box}</div>'
        return code_block(code, "sql", title, None, ctx)
    if not ok:
        FAILURES.append(f"{where(page, code)}\n    {err[:400] or out[:400]}")
        return code_block(code, "sql", title, None, ctx)
    warn = attr(attrs, "warn")
    if warn:
        if warn not in err:
            FAILURES.append(f"{where(page, code)}\n    expected a warning with {warn!r}, got {err[:300]!r}")
        box = error_box(err, "the query is still answered", "Warning")
        return f'<div class="qr">{code_block(code, "sql", title, "ok", ctx)}{box}</div>'
    want_rule = attr(attrs, "direct")
    if want_rule:
        got = direct_rule(setup, query)
        if got != want_rule:
            FAILURES.append(f"{where(page, code)}\n    expected direct solve {want_rule}, got {got}")
    if run_fx:
        rows = parse_json_rows(out)
        dec = tuple(x for x in (attr(attrs, "dec", "") or "").split(",") if x)
        if has_flag(attrs, "static"):
            table = result_table(rows, dec=dec, on=attr(attrs, "on"))
            return f'<div class="qr">{code_block(code, "sql", title, "ok", ctx)}{table}</div>'
        if ctx or env_of(attrs):
            FAILURES.append(f"{where(page, code)}\n    the browser runs whole queries, with no environment: use static")
        return runnable(page, run_fx, code, rows, dec, attr(attrs, "on"), title)
    return code_block(code, "sql", title, "ok", ctx)


def plan_lines(nodes):
    """The plan as an indented tree of operator names. A run of plain projections, one feeding the next, is one line
    ("PROJECTION x3"); a scan names its table, a DECIDE node its decisions, a rewritten query its rule."""

    def note(n):
        ei = n.get("extra_info") or {}
        if not isinstance(ei, dict):
            return ""
        if n["name"] == "DECIDE":
            return f"decisions: {ei.get('Variables', '')}"
        if ei.get("Direct solve rule"):
            return f"query rewriting, rule {ei['Direct solve rule']}"
        if "SCAN" in n["name"] and ei.get("Table"):
            return ei["Table"]
        return ""

    out = []

    def walk(n, lead, last, top):
        run = 1
        while n["name"] == "PROJECTION" and not note(n) and len(n.get("children", [])) == 1:
            c = n["children"][0]
            if c["name"] != "PROJECTION" or note(c):
                break
            n, run = c, run + 1
        name = n["name"].strip() + (f" x{run}" if run > 1 else "")
        extra = note(n)
        out.append(("" if top else lead + ("└─ " if last else "├─ ")) + name + (f"   {extra}" if extra else ""))
        kids = n.get("children", [])
        for i, c in enumerate(kids):
            walk(c, "" if top else lead + ("   " if last else "│  "), i == len(kids) - 1, False)

    for n in nodes:
        walk(n, "", True, True)
    return out


def expand_model(attrs, code, page):
    """Show a query, then the solver model DeciDB builds for it, as DECIDB_DUMP_MODEL prints it. lines= keeps only the
    lines that start with those words (an excerpt); dump-only leaves the query out."""
    setup = DATABASES[attr(attrs, "check")]
    query = code.strip().rstrip(";")
    env = {"DECIDB_DUMP_MODEL": "1", **env_of(attrs)}
    ok, out, err = run_sql(setup + "\n" + query + ";", json_mode=False, env=env)
    m = re.search(r"=== DECIDB MODEL DUMP ===\n(.*?)\n=== END MODEL DUMP ===", err, re.S)
    if not ok or not m:
        FAILURES.append(f"{where(page, code)}\n    no model dump: {err[:300]}")
        return code_block(code, "sql", attr(attrs, "title"))
    dump = m.group(0).splitlines()
    keep = [w for w in (attr(attrs, "lines", "") or "").split(",") if w]
    if keep:
        dump = [line for line in dump if any(line.lstrip().startswith(w) for w in keep)]
    env_words = " ".join(f"{k}={v}" for k, v in env.items())
    shown = code_block("\n".join(dump), "model", attr(attrs, "label", env_words + (", an excerpt" if keep else "")))
    if has_flag(attrs, "dump-only"):
        return shown
    return code_block(code, "sql", attr(attrs, "title"), "ok") + shown


def expand_plan(attrs, code, page):
    """Show a query, then the operators DuckDB runs for it, from its EXPLAIN."""
    nodes = plan_json(DATABASES[attr(attrs, "check")], code.strip())
    if not nodes:
        FAILURES.append(f"{where(page, code)}\n    EXPLAIN gave no plan")
        return code_block(code, "sql", attr(attrs, "title"))
    return code_block(code, "sql", attr(attrs, "title"), "ok") + code_block(
        "\n".join(plan_lines(nodes)), "plan", attr(attrs, "label", "EXPLAIN: the operators")
    )


def expand_explain(attrs, code, page):
    """Show a query, then the DECIDE node of its EXPLAIN (FORMAT JSON), as EXPLAIN prints it. With `rewrite`, the query
    must be answered by query rewriting: show the lines EXPLAIN prints for the rewrite instead."""
    setup = DATABASES[attr(attrs, "check")]
    title = attr(attrs, "title")
    if has_flag(attrs, "rewrite"):
        lines = [f"{k}: {v}" for k, v in rewrite_fields(setup, code).items()]
        label = "EXPLAIN: the rewrite"
    else:
        lines = decide_lines(plan_node(plan_json(setup, code.strip()), lambda name, _: name == "DECIDE"))
        label = "EXPLAIN: the DECIDE node"
    if not lines:
        FAILURES.append(f"{where(page, code)}\n    not in its EXPLAIN: {label}")
        return code_block(code, "sql", title)
    return code_block(code, "sql", title, "ok") + code_block("\n".join(lines), "explain", label)


def decide_lines(node):
    """A DECIDE node as EXPLAIN prints it."""

    def values(name):
        v = node.get(name) or []
        return v if isinstance(v, list) else [v]

    if not node:
        return []
    lines = ["DECIDE", f"  Variables: {', '.join(values('Variables'))}"]
    objective, constraints = values("Objective"), values("Constraints")
    if objective:
        lines += [f"  Objective: {objective[0]}"] + ["  " + o for o in objective[1:]]
    if constraints:
        lines += ["  Constraints:"] + ["    " + c for c in constraints]
    return lines


# ---------------------------------------------------------------- runnable queries (static/engine/run.js)

SETUPS = {}  # the databases the runnable queries of the page being built read: name to setup SQL (run_data empties it)


def runnable(page, database, code, rows, dec, on=None, title=None):
    """A query the reader can edit and run in the browser, over its result as DeciDB returned it here. run.js turns
    every `dec` column into "?" until Run; a browser without the engine, or without script, shows the result as it is.
    """
    code = code.strip("\n")
    if not dec or not rows or not set(dec) <= set(rows[0]):
        have = list(rows[0]) if rows else "no rows"
        FAILURES.append(f"{where(page, code)}\n    dec= must name columns of the result: {dec} is not in {have}")
    SETUPS[database] = DATABASES[database]
    label = esc(title or "Editable SQL")
    marked = f' data-on="{esc(on)}"' if on else ""
    return (
        f'<div class="live" data-setup="{esc(database)}" data-dec="{esc(",".join(dec))}"{marked}><div class="qr">'
        f'<div class="code live__code" data-lang="sql"><div class="code__head"><span class="code__title">{label}</span>'
        f'<button class="live__reset" type="button" hidden>Reset</button>'
        f'<button class="code__copy" type="button" hidden>Copy</button>'
        f'<button class="live__run" type="button" hidden>Run</button></div>'
        f'<div class="live__edit"><pre aria-hidden="true"><code>{hl_sql(code)}</code></pre>'
        f'<textarea spellcheck="false" autocapitalize="off" autocomplete="off" wrap="soft" rows="{code.count(chr(10)) + 1}"'
        f' aria-label="{label}: the query, editable">{esc(code)}</textarea></div><span class="live__status" aria-live="polite"></span></div>'
        f'<div class="live__out">{result_table(rows, dec=dec, on=on)}</div></div></div>'
    )


def run_data(root):
    """What run.js reads, for the page just built: the tables its queries need and the words it colors. Nothing for a
    page with no runnable query."""
    if not SETUPS:
        return ""
    payload = json.dumps({"setups": SETUPS, "words": WORDS}).replace("</", "<\\/")
    SETUPS.clear()
    return (
        f'<script type="application/json" id="run-data">{payload}</script>\n'
        f'<script type="module" src="{root}engine/run.js"></script>\n'
    )


MACROS = {"sql": expand_sql, "explain": expand_explain, "plan": expand_plan, "model": expand_model}
KINDS = "sql|bash|python|text|explain|plan|model"
MACRO = re.compile(rf'<!--({KINDS})(\s(?:[^>"]|"[^"]*")*)?-->(.*?)<!--/\1-->', re.S)


def expand(fragment, page):
    """A page's text with every macro replaced by what it shows."""

    def sub(m):
        kind, attrs, code = m.group(1), (m.group(2) or ""), m.group(3)
        if kind in MACROS:
            return MACROS[kind](attrs, code, page)
        return code_block(code, kind, attr(attrs, "title"))

    text = MACRO.sub(sub, fragment)
    text = re.sub(r"<th(?=[ >])(?![^>]*scope=)", '<th scope="col"', text)
    left = re.search(rf"<!--/?({KINDS})\b", text)
    if left:
        FAILURES.append(f"{page}: unexpanded macro near {text[left.start():left.start() + 120]!r}")
    return text
