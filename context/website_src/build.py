#!/usr/bin/env python3
"""Build the DeciDB website (context/website) from the sources in this folder.

    python3 context/website_src/build.py                      # from the repository root, after `make release`
    DECIDB_BIN=/path/to/decidb SITE_OUT=/tmp/site python3 context/website_src/build.py

The sources live outside context/website because that folder is published to GitHub Pages as it is.
Edit pages/*.html, home.py, examples.py and context/website/assets/css|js, never the generated *.html pages. The
other folders under assets/ are unchanged copies of the taste-skill kit (system.css, system.js, motion/, ui/,
layout/, backgrounds/, icons/, diagrams/, effects/, moments/), which every page is built on.

Pages are body fragments; the build adds the shared header and footer. Every SQL block marked with run= or check=
is executed on the DeciDB binary, and the build fails if one errors, so no query on the site is untested. A result
table under a query is that run's own output. The home page (home.py) runs its queries the same way.

Macros inside a fragment:
  <!--sql run="FIXTURE" dec="x,y" on="x"-->QUERY<!--/sql-->              a query the reader can edit and run (engine/):
                                                                         the build runs it here and records its result;
                                                                         the dec columns read "?" until the reader
                                                                         presses Run; rows where on= is set are marked
  <!--sql run="FIXTURE" dec="x" static-->QUERY<!--/sql-->                the same, its result shown as it is
  <!--sql check="FIXTURE"-->QUERY<!--/sql-->                              run here, show only the query
  <!--sql check="FIXTURE" frag-->CONSTRAINTS<!--/sql-->                   splice into the fixture's template
  <!--sql check="FIXTURE" expect="text" show-->QUERY<!--/sql-->          must fail with that text; show the error
                                                                         (status="..." says when it failed)
  direct="RULE" on any of them                                           EXPLAIN must name this direct-solve rule
  <!--explain check="FIXTURE"-->QUERY<!--/explain-->                     the query, then its EXPLAIN DECIDE node
  <!--plan check="FIXTURE"-->QUERY<!--/plan-->                           the query, then the operators of its plan
  <!--model check="FIXTURE" lines="row,ind"-->QUERY<!--/model-->          the query, then the model it builds (DECIDB_DUMP_MODEL)
  env="NAME=value" on check= and model runs the binary with that variable set (DECIDB_FORCE_SOLVER=highs); a model
  block with `dump-only` shows the dump without the query
  <!--sql-->QUERY<!--/sql-->                                              shown only (grammar sketches)
  <!--bash-->, <!--python-->, <!--text-->                                  other code blocks
Fixtures (named databases) are in fixtures.py; every example's setup is one too.
"""

import html
import json
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SITE = os.path.join(REPO, "context", "website")
sys.path.insert(0, HERE)

import examples as EX  # noqa: E402
import fixtures as FX  # noqa: E402
import home  # noqa: E402

BIN = os.environ.get("DECIDB_BIN", os.path.join(REPO, "build", "release", "decidb"))
OUT = os.environ.get("SITE_OUT", SITE)
if not os.path.exists(BIN):
    sys.exit(f"no DeciDB binary at {BIN}: run `make release` or set DECIDB_BIN")

GITHUB = "https://github.com/huda-lab/decidb"
# The published address. A link preview needs the full address of its image.
SITE_URL = "https://decidb.com"
YEAR = 2026
FAILURES = []
RUNS = 0
esc = html.escape

# ---------------------------------------------------------------- running SQL


def run_sql(sql, json_mode=True, env=None):
    """Run SQL on a fresh in-memory database, with extra environment variables if given. Returns (ok, stdout,
    stderr)."""
    global RUNS
    RUNS += 1
    args = [BIN, ":memory:"]
    if json_mode:
        args.append("-json")
    full_env = {**os.environ, **(env or {})}
    p = subprocess.run(args, input=sql, capture_output=True, text=True, timeout=300, env=full_env)
    err = p.stderr.strip()
    ok = p.returncode == 0 and not re.search(r"\b(Error|error):", err) and "Error:" not in p.stdout
    return ok, p.stdout, err


def parse_json_rows(out):
    """The CLI prints one JSON array per statement that returns rows; take the last one."""
    out = out.strip()
    if not out:
        return []
    arrays = re.findall(r"\[\{.*?\}\]", out, flags=re.S)
    if not arrays:
        return []
    return json.loads(arrays[-1])


def explain_fields(setup, query):
    """The direct-solve lines of a query's EXPLAIN, read from its JSON form so no value is cut by the plan box."""

    def find(n):
        ei = n.get("extra_info") or {}
        if isinstance(ei, dict) and any(k.startswith("Direct solve") for k in ei):
            return {
                k: " ".join(v) if isinstance(v, list) else str(v) for k, v in ei.items() if k.startswith("Direct solve")
            }
        for c in n.get("children", []):
            got = find(c)
            if got:
                return got
        return None

    for n in plan_json(setup, query.rstrip().rstrip(";")) or []:
        got = find(n)
        if got:
            return got
    return {}


def direct_rule(setup, query):
    rule = explain_fields(setup, query).get("Direct solve rule", "")
    m = re.search(r"([A-Z0-9_]{4,})", rule)
    return m.group(1) if m else None


def rows_of(page, setup, query):
    """Run a query that must succeed; the rows it returns."""
    ok, out, err = run_sql(setup + "\n" + query.rstrip().rstrip(";") + ";\n")
    if not ok:
        FAILURES.append(f"{page}: {query.strip().splitlines()[0][:90]}\n    {err[:400] or out[:400]}")
        return []
    return parse_json_rows(out)


# ---------------------------------------------------------------- highlighting (done here, so pages need no script)

SQL_KEYWORDS = set(
    """SELECT FROM WHERE AND OR NOT AS JOIN ON USING GROUP BY ORDER LIMIT INSERT INTO VALUES CREATE TABLE WITH IN IS
    NULL CASE WHEN THEN ELSE END EXPLAIN FORMAT DISTINCT LEFT RIGHT INNER OUTER CROSS UNION ALL HAVING SET PRAGMA
    BETWEEN ASC DESC OVER PARTITION TRUE FALSE CAST""".split()
)
# the words DeciDB adds to SQL: its clauses, and the scope words a clause may start with
SQL_DECIDE = {"DECIDE", "SUCH", "THAT", "MAXIMIZE", "MINIMIZE", "DIAGNOSE"}
SQL_SCOPE = {"per", "when", "by"}
SQL_TYPES = set("BOOL BOOLEAN INT INTEGER BIGINT REAL DOUBLE FLOAT DECIMAL VARCHAR DATE".split())
SQL_FUNCS = set("""SUM MIN MAX AVG COUNT ABS ROUND POWER NORM LEAST GREATEST COALESCE SQRT LN EXP FLOOR CEIL""".split())
SQL_TOKEN = re.compile(
    r"(--[^\n]*)|('(?:[^']|'')*')|(\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|([A-Za-z_][A-Za-z_0-9]*)(?=(\s*\()?)|([\s\S])"
)
DECLARED = re.compile(r"\b([A-Za-z_]\w*)\s*\(\s*(?:" + "|".join(sorted(SQL_TYPES)) + r")\s*\)")


def decision_names(sql):
    """The decisions a query declares: each name(TYPE) between DECIDE and the clause after it."""
    names = set()
    for m in re.finditer(r"\bDECIDE\b(.*?)(?=\bSUCH\s+THAT\b|\bFROM\b|\bMAXIMIZE\b|\bMINIMIZE\b|;|$)", sql or "", re.S):
        names |= set(DECLARED.findall(m.group(1)))
    return names


def span(cls, text):
    return f'<span class="{cls}">{esc(text)}</span>'


def hl_sql(code, decisions=None):
    """SQL in the site's colors: SQL's keywords, DeciDB's own words (its clauses and scope words), types, functions,
    literals, comments, and the query's decisions wherever they appear (from its DECIDE, or from `decisions`)."""
    names = decision_names(code) if decisions is None else set(decisions)
    out = []
    for m in SQL_TOKEN.finditer(code):
        com, s, num, ident, paren, other = m.groups()
        if com:
            out.append(span("tk-c", com))
        elif s:
            out.append(span("tk-s", s))
        elif num:
            out.append(span("tk-n", num))
        elif ident:
            if ident in names:
                out.append(span("tk-v", ident))
            elif ident in SQL_SCOPE or ident in SQL_DECIDE:
                out.append(span("tk-d", ident))
            elif ident in SQL_TYPES:
                out.append(span("tk-t", ident))
            elif ident.isupper() and ident in SQL_KEYWORDS:
                out.append(span("tk-k", ident))
            elif paren and ident.upper() in SQL_FUNCS:
                out.append(span("tk-f", ident))
            else:
                out.append(esc(ident))
        else:
            out.append(esc(other))
    return "".join(out)


def hl_explain(text):
    """EXPLAIN's DECIDE node or rewrite lines: the labels quiet, the decisions named, each expression in SQL colors."""
    m = re.search(r"^\s*Variables:\s*(.*)$", text, re.M)
    names = {n.strip() for n in m.group(1).split(",")} if m else set()
    out = []
    for line in text.split("\n"):
        lead = line[: len(line) - len(line.lstrip())]
        body = line.strip()
        label = re.match(r"([A-Z][A-Za-z ]*:)\s*(.*)$", body)
        mark = re.match(r"([≡↳])\s*(.*)$", body)
        if body == "DECIDE":
            out.append(lead + span("tk-d", body))
        elif label and label.group(1) == "Variables:":
            vals = ", ".join(span("tk-v", n.strip()) for n in label.group(2).split(","))
            out.append(f"{lead}{span('tk-g', label.group(1))} {vals}")
        elif label and label.group(1) == "Direct solve rule:":
            out.append(f"{lead}{span('tk-g', label.group(1))} {span('tk-d', label.group(2))}")
        elif label:
            out.append(f"{lead}{span('tk-g', label.group(1))} {hl_sql(label.group(2), names)}")
        elif mark:
            out.append(f"{lead}{span('tk-g', mark.group(1))} {hl_sql(mark.group(2), names)}")
        else:
            out.append(lead + hl_sql(body, names))
    return "\n".join(out)


def hl_plan(text):
    """A plan tree: the branches quiet, each operator in the keyword color, DECIDE and a rewrite rule in DeciDB's."""
    out = []
    for line in text.split("\n"):
        m = re.match(r"^([│├└─\s]*)(\S+(?: x\d+)?)(?:\s{3}(.*))?$", line)
        if not m:
            out.append(esc(line))
            continue
        tree, op, note = m.group(1), m.group(2), m.group(3) or ""
        name = span("tk-d" if op == "DECIDE" else "tk-k", op)
        if note.startswith("decisions: "):
            note = span("tk-g", "decisions: ") + ", ".join(span("tk-v", n) for n in note[11:].split(", "))
        elif note.startswith("query rewriting, rule "):
            note = span("tk-g", "query rewriting, rule ") + span("tk-d", note[22:])
        else:
            note = esc(note)
        out.append(span("tk-g", tree) + name + ("   " + note if note else ""))
    return "\n".join(out)


def hl_model(text):
    """A model dump: each line's kind and number in the keyword color, the field names quiet."""
    out = []
    for line in text.split("\n"):
        if line.startswith("==="):
            out.append(span("tk-c", line))
            continue
        m = re.match(r"^(\s*)((?:col|row|ind|gen|q) ?[\d,]+:|[a-z_]+:)(.*)$", line)
        head, rest = (m.group(1) + span("tk-k", m.group(2)), m.group(3)) if m else ("", line)
        rest = re.sub(r"(\w+)=", lambda x: f'<span class="tk-g">{x.group(1)}=</span>', esc(rest))
        out.append(head + rest)
    return "\n".join(out)


SH_TOKEN = re.compile(r"((?<=\s)#[^\n]*|^#[^\n]*)|(\"[^\"\n]*\"|'[^'\n]*')|((?<=\s)--?[A-Za-z][\w-]*)|([\s\S])", re.M)
PY_KEYWORDS = {"import", "from", "as", "def", "return", "for", "in", "if", "else", "with", "None", "True", "False"}
PY_TOKEN = re.compile(
    r"(#[^\n]*)|(\"\"\"[\s\S]*?\"\"\"|\"[^\"\n]*\"|'[^'\n]*')|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z_0-9]*)(?=(\s*\()?)|([\s\S])"
)


def hl_shell(code):
    """A shell line: the command in the function color, its flags in the keyword color, strings, comments."""
    out = []
    for line in code.split("\n"):
        m = re.match(r"^(\s*)(\$ )?(\S+)(.*)$", line)
        if not m or m.group(3).startswith("#"):
            out.append(hl_shell_rest(line))
            continue
        prompt = span("tk-g", m.group(2)) if m.group(2) else ""
        out.append(m.group(1) + prompt + span("tk-f", m.group(3)) + hl_shell_rest(m.group(4)))
    return "\n".join(out)


def hl_shell_rest(text):
    out = []
    for m in SH_TOKEN.finditer(text):
        com, s, flag, other = m.groups()
        if com:
            out.append(span("tk-c", com))
        elif s:
            out.append(span("tk-s", s))
        elif flag:
            out.append(span("tk-k", flag))
        else:
            out.append(esc(other))
    return "".join(out)


def hl_python(code):
    out = []
    for m in PY_TOKEN.finditer(code):
        com, s, num, ident, paren, other = m.groups()
        if com:
            out.append(span("tk-c", com))
        elif s:
            out.append(span("tk-s", s))
        elif num:
            out.append(span("tk-n", num))
        elif ident:
            if ident in PY_KEYWORDS:
                out.append(span("tk-k", ident))
            elif paren:
                out.append(span("tk-f", ident))
            else:
                out.append(esc(ident))
        else:
            out.append(esc(other))
    return "".join(out)


def highlight(code, lang, context=None):
    if lang == "sql":
        return hl_sql(code, decision_names(context) if context else None)
    return {"bash": hl_shell, "python": hl_python, "explain": hl_explain, "plan": hl_plan, "model": hl_model}.get(
        lang, esc
    )(code)


def highlight_inline(text):
    """Every short <code> in running text and tables in the same colors as the code blocks: not inside a code block, a
    source link, or the head; a file path or a C++ name stays as it is."""

    def one(m):
        raw = html.unescape(m.group(1))
        if "::" in raw or (re.fullmatch(r"[\w.\-/*]+", raw) and "/" in raw):
            return m.group(0)
        return f"<code>{hl_sql(raw)}</code>"

    parts = re.split(
        r'(<a class="src-link".*?</a>|<pre\b.*?</pre>|<head>.*?</head>|<script\b.*?</script>)', text, flags=re.S
    )
    return "".join(p if i % 2 else re.sub(r"<code>([^<]+)</code>", one, p) for i, p in enumerate(parts))


# ---------------------------------------------------------------- code blocks and results


def code_block(code, lang="sql", title=None, status=None, context=None):
    """A code block with its title bar. `context` is the whole query a fragment belongs to, for its decisions."""
    code = code.strip("\n")
    label = title or {"sql": "SQL", "bash": "Shell", "python": "Python"}.get(lang, "Output")
    ok = '<span class="code__ok">Runs as shown</span>' if status == "ok" else ""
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


def error_box(message, status="refused before solving"):
    return (
        f'<div class="output output--error"><div class="output__head"><span>Error</span><span>{esc(status)}</span></div>'
        f"<pre>{esc(message)}</pre></div>"
    )


def attr(attrs, name, default=None):
    m = re.search(name + r'="([^"]*)"', attrs)
    return m.group(1) if m else default


def has_flag(attrs, name):
    return re.search(r"(^|\s)" + name + r"(\s|$)", attrs) is not None


def where(page, code):
    return f"{page}: {code.strip().splitlines()[0][:90]}"


def expand_sql(attrs, code, page):
    code = code.strip("\n")
    title = attr(attrs, "title")
    run_fx = attr(attrs, "run")
    check_fx = attr(attrs, "check")
    expect = attr(attrs, "expect")
    fx_name = run_fx or check_fx
    if not fx_name:
        return code_block(code, "sql", title)
    fx = FX.FIXTURES[fx_name]
    setup = fx["setup"]
    query = fx["template"].replace("{CLAUSES}", code.strip()) if has_flag(attrs, "frag") else code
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


MACRO = re.compile(r'<!--(sql|bash|python|text|explain|plan|model)(\s(?:[^>"]|"[^"]*")*)?-->(.*?)<!--/\1-->', re.S)


def plan_json(setup, query):
    """The operator tree of EXPLAIN (FORMAT JSON) for a query, or None."""
    ok, out, err = run_sql(setup + "\nEXPLAIN (FORMAT JSON) " + query + ";", json_mode=False)
    if not ok:
        return None
    try:
        return json.loads(out[out.index("[") : out.rindex("]") + 1])
    except ValueError:
        return None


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


def env_of(attrs):
    """The environment a block asks for: env="A=1 B=2"."""
    return dict(pair.split("=", 1) for pair in (attr(attrs, "env", "") or "").split() if "=" in pair)


def expand_model(attrs, code, page):
    """Show a query, then the solver model DeciDB builds for it, as DECIDB_DUMP_MODEL prints it. lines= keeps only the
    lines that start with those words (an excerpt); dump-only leaves the query out."""
    fx = FX.FIXTURES[attr(attrs, "check")]
    query = code.strip().rstrip(";")
    env = {"DECIDB_DUMP_MODEL": "1", **env_of(attrs)}
    ok, out, err = run_sql(fx["setup"] + "\n" + query + ";", json_mode=False, env=env)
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
    fx = FX.FIXTURES[attr(attrs, "check")]
    query = code.strip().rstrip(";")
    nodes = plan_json(fx["setup"], query)
    if not nodes:
        FAILURES.append(f"{where(page, code)}\n    EXPLAIN gave no plan")
        return code_block(code, "sql", attr(attrs, "title"))
    return code_block(code, "sql", attr(attrs, "title"), "ok") + code_block(
        "\n".join(plan_lines(nodes)), "plan", attr(attrs, "label", "EXPLAIN: the operators")
    )


def expand_explain(attrs, code, page):
    """Show a query, then the DECIDE node of its EXPLAIN (FORMAT JSON), as EXPLAIN prints it. With `rewrite`, the query
    must be answered by query rewriting: show the lines EXPLAIN prints for the rewrite instead."""
    fx = FX.FIXTURES[attr(attrs, "check")]
    query = code.strip().rstrip(";")
    if has_flag(attrs, "rewrite"):
        fields = explain_fields(fx["setup"], query)
        if not fields.get("Direct solve rule"):
            FAILURES.append(f"{where(page, code)}\n    expected a rewritten query, EXPLAIN names no rule")
            return code_block(code, "sql", attr(attrs, "title"))
        lines = [f"{k}: {v}" for k, v in fields.items()]
        return code_block(code, "sql", attr(attrs, "title"), "ok") + code_block(
            "\n".join(lines), "explain", "EXPLAIN: the rewrite"
        )
    ok, out, err = run_sql(fx["setup"] + "\nEXPLAIN (FORMAT JSON) " + query + ";", json_mode=False)
    node = None
    if ok:
        try:
            start = out.index("[")
            data = json.loads(out[start : out.rindex("]") + 1])
        except ValueError:
            data = []

        def walk(n):
            nonlocal node
            if n.get("name") == "DECIDE" and node is None:
                node = n.get("extra_info")
            for c in n.get("children", []):
                walk(c)

        for n in data:
            walk(n)
    if not node:
        FAILURES.append(f"{where(page, code)}\n    EXPLAIN gave no DECIDE node: {err[:300] or out[:300]}")
        return code_block(code, "sql", attr(attrs, "title"))

    def flat(v):
        return v if isinstance(v, list) else [v]

    variables = node.get("Variables", "")
    lines = ["DECIDE", f"  Variables: {', '.join(flat(variables))}"]
    objective = flat(node.get("Objective") or [])
    if objective:
        lines.append(f"  Objective: {objective[0]}")
        lines += ["  " + o for o in objective[1:]]
    cons = node.get("Constraints", [])
    if isinstance(cons, str):
        cons = [cons]
    if cons:
        lines.append("  Constraints:")
        lines += ["    " + c for c in cons]
    return code_block(code, "sql", attr(attrs, "title"), "ok") + code_block(
        "\n".join(lines), "explain", "EXPLAIN: the DECIDE node"
    )


# ---------------------------------------------------------------- runnable queries (engine/run.js)

ENGINE = os.path.join(SITE, "engine", "decidb.wasm.gz")
if not os.path.exists(ENGINE):
    sys.exit(f"no browser engine at {ENGINE}: run context/website_src/wasm/build.sh")
SETUPS = {}  # the fixtures the runnable queries of the page being built read: name to setup SQL (run_data empties it)


def runnable(page, fixture, code, rows, dec, on=None, title=None):
    """A query the reader can edit and run in the browser, over its result as DeciDB returned it here. run.js turns
    every `dec` column into "?" until Run; a browser without the engine, or without script, shows the result as it is.
    """
    code = code.strip("\n")
    if not dec or not rows or not set(dec) <= set(rows[0]):
        have = list(rows[0]) if rows else "no rows"
        FAILURES.append(f"{where(page, code)}\n    dec= must name columns of the result: {dec} is not in {have}")
    SETUPS[fixture] = FX.FIXTURES[fixture]["setup"].strip()
    label = esc(title or "SQL")
    marked = f' data-on="{esc(on)}"' if on else ""
    return (
        f'<div class="live" data-setup="{esc(fixture)}" data-dec="{esc(",".join(dec))}"{marked}><div class="qr">'
        f'<div class="code live__code" data-lang="sql"><div class="code__head"><span class="code__title">{label}</span>'
        f'<span class="live__status" aria-live="polite"></span><button class="live__reset" type="button" hidden>Reset</button>'
        f'<button class="code__copy" type="button" hidden>Copy</button>'
        f'<button class="live__run" type="button" hidden>Run</button></div>'
        f'<div class="live__edit"><pre aria-hidden="true"><code>{hl_sql(code)}</code></pre>'
        f'<textarea spellcheck="false" autocapitalize="off" autocomplete="off" wrap="off" rows="{code.count(chr(10)) + 1}"'
        f' aria-label="{label}: the query, editable">{esc(code)}</textarea></div></div>'
        f'<div class="live__out">{result_table(rows, dec=dec, on=on)}</div></div></div>'
    )


def run_data(root):
    """What run.js reads, for the page just built: the tables its queries need and the words it colors. Nothing for a
    page with no runnable query."""
    if not SETUPS:
        return ""
    words = {
        "keywords": sorted(SQL_KEYWORDS),
        "decide": sorted(SQL_DECIDE),
        "scope": sorted(SQL_SCOPE),
        "types": sorted(SQL_TYPES),
        "funcs": sorted(SQL_FUNCS),
    }
    payload = json.dumps({"setups": SETUPS, "words": words}).replace("</", "<\\/")
    SETUPS.clear()
    return (
        f'<script type="application/json" id="run-data">{payload}</script>\n'
        f'<script type="module" src="{root}engine/run.js"></script>\n'
    )


def expand(fragment, page):
    def sub(m):
        kind, attrs, code = m.group(1), (m.group(2) or ""), m.group(3)
        if kind == "sql":
            return expand_sql(attrs, code, page)
        if kind == "explain":
            return expand_explain(attrs, code, page)
        if kind == "plan":
            return expand_plan(attrs, code, page)
        if kind == "model":
            return expand_model(attrs, code, page)
        return code_block(code, kind, attr(attrs, "title"))

    text = MACRO.sub(sub, fragment)
    text = re.sub(r"<th(?=[ >])(?![^>]*scope=)", '<th scope="col"', text)
    left = re.search(r"<!--/?(sql|bash|python|text|explain|plan|model)\b", text)
    if left:
        FAILURES.append(f"{page}: unexpanded macro near {text[left.start():left.start() + 120]!r}")
    return text.replace("{{GITHUB}}", GITHUB)


# ---------------------------------------------------------------- the shared frame (taste-skill system, dealt once)

# The deal (taste-skill): software page, palette white-link-blue, type geist, radius sharp, buttons pill, ground sage,
# nav-mega. The pages keep the kit's colors, type and drawn windows, and none of its painted or moving grounds.
TOKENS = """:root {
  --p-bg: #ffffff; --p-surface: #f4f4f4; --p-ink: #111111; --p-muted: #6b6b6b;
  --p-accent: #1a4be0; --p-accent-ink: #ffffff; --p-action: #1a4be0; --p-action-ink: #ffffff;
  --p-inv-bg: #111111; --p-inv-surface: #1e1e1e; --p-inv-ink: #ffffff; --p-inv-muted: #9a9a9a;
  --p-inv-accent: #ffffff; --p-inv-accent-ink: #111111; --p-inv-action: #ffffff; --p-inv-action-ink: #111111;
  --font-display: "Geist", system-ui, sans-serif;
  --font-text: "Geist", system-ui, sans-serif;
  --font-mono: "Geist Mono", ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace;
  --display-weight: 500;
  --display-tracking: -0.035em;
  --display-tracking-xl: -0.045em;
}
/* the evening grade (a tech page may take it): light is the default; the nav's switch sets data-theme to dark and the
   head script remembers it; the page tokens go dark, the lit ground (sage) and the panels' painted grounds stay light, as the
   kit keeps them */
:root[data-theme="dark"] {
  --p-bg: #0e0f10; --p-surface: #18191b; --p-ink: #f1f1ef; --p-muted: #a3a3a0;
  --p-accent: #7d9dff; --p-accent-ink: #0e0f10; --p-action: #3463f0; --p-action-ink: #ffffff;
  --p-inv-bg: #f4f4f2; --p-inv-surface: #e8e8e6; --p-inv-ink: #111111; --p-inv-muted: #5c5c5c;
  --p-inv-accent: #1a4be0; --p-inv-accent-ink: #ffffff; --p-inv-action: #111111; --p-inv-action-ink: #ffffff;
}"""

CHEV = (
    '<svg class="chev" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 4.5l3 3 3-3" fill="none" '
    'stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>'
)
ARROW = (
    '<svg class="m-arrow" viewBox="0 0 12 12" aria-hidden="true"><path class="m-arrow__stem" d="M1 6h8"/>'
    '<path class="m-arrow__head" d="M4.5 2.5 8 6l-3.5 3.5"/></svg>'
)
# the bar: the documentation, one page for each kind of reader, then the examples and the project
DOCS = [
    ("docs/sql-users.html", "For SQL users", "The language, the results, and what to do when there is no answer"),
    (
        "docs/developers.html",
        "For developers",
        "The architecture, how each rewrite works, the tests and the benchmarks",
    ),
]
DOC_PAGES = {name for name, _, _ in DOCS}
NAV_WORDS = [("docs/sql-users.html", "Documentation"), ("examples.html", "Examples"), ("about.html", "About")]


THEME = os.environ.get("DECIDB_SITE_THEME", "")  # light or dark pins every page to one theme (to check each)
SUN = (
    '<svg class="theme-toggle__sun" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/>'
    '<path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32l1.41 1.41M2 12h2m16 0h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>'
)
MOON = (
    '<svg class="theme-toggle__moon" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.985 12.486a9 9 0 1 1-9.473-9.472'
    'c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401"/></svg>'
)


def head(title, description, root):
    THEME_ATTR = f' data-theme="{THEME}"' if THEME in ("light", "dark") else ""
    return f"""<!doctype html>
<html lang="en" data-type="software" data-radius="sharp" data-ground="sage" data-buttons="pill" data-motion{THEME_ATTR}>
<head>
<meta charset="utf-8">
<script>(function(){{var r=document.documentElement,t;try{{t=localStorage.getItem('decidb-theme')}}catch(e){{}}if(!r.dataset.theme)r.dataset.theme=t==='dark'?'dark':'light'}})()</script>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<meta property="og:type" content="website">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:image" content="{SITE_URL}/assets/images/share.jpg">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="{root}assets/images/mark.svg" type="image/svg+xml">
<meta name="theme-color" content="#ffffff">
<meta name="site-kind" content="software">
<meta name="page-type" content="software">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500&amp;family=Geist+Mono:wght@400;500&amp;display=swap" rel="stylesheet">
<link rel="stylesheet" href="{root}assets/system.css">
<link rel="stylesheet" href="{root}assets/ui/cards.css">
<link rel="stylesheet" href="{root}assets/motion/motion.css">
<link rel="stylesheet" href="{root}assets/layout/layout.css">
<link rel="stylesheet" href="{root}assets/icons/icon.css">
<style>
{TOKENS}
</style>
<link rel="stylesheet" href="{root}assets/css/site.css">
</head>"""


def header(root, active):
    words = []
    for href, word in NAV_WORDS:
        docs = word == "Documentation"
        cur = ' aria-current="page"' if (active in DOC_PAGES if docs else active == href) else ""
        menu = ""
        if docs:
            links = "".join(f'<a href="{root}{h}">{esc(w)}<span>{esc(line)}</span></a>' for h, w, line in DOCS)
            menu = f'<div class="nav__menu"><div class="wrap"><div class="menu-col">{links}</div></div></div>'
        words.append(
            f'<div class="nav__item{" nav__item--docs" if docs else ""}"><a class="nav__link" href="{root}{href}"{cur}>'
            f'{word}{" " + CHEV if docs else ""}</a>{menu}</div>'
        )
    return f"""<header class="nav">
  <div class="wrap nav__bar">
    <a class="skip-link" href="#top">Skip to content</a>
    <a class="nav__logo" href="{root}index.html"><img class="logo logo--light" src="{root}assets/images/logo.svg" alt="DeciDB" width="140" height="42"><img class="logo logo--dark" src="{root}assets/images/logo-dark.svg" alt="DeciDB" width="140" height="42" loading="lazy"><img class="logo logo--mark" src="{root}assets/images/mark.svg" alt="DeciDB" width="40" height="32" loading="lazy"></a>
    <nav class="nav__links" aria-label="Main">
      {"".join(words)}
    </nav>
    <div class="nav__actions">
      <button class="btn btn--secondary theme-toggle" type="button" aria-pressed="false" data-theme-toggle hidden>{SUN}{MOON}<span class="theme-toggle__label">Dark theme</span></button>
      <a class="nav__link" href="{GITHUB}">GitHub</a>
      <a class="btn btn--primary" href="{root}getting-started.html#install"><span>Install DeciDB</span></a>
    </div>
    <button class="nav__toggle" type="button" aria-expanded="false" aria-label="Menu">
      <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M2 5h14M2 13h14" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>
    </button>
  </div>
</header>"""


def footer_links(root):
    def col(title, links):
        items = "".join(f'<li><a href="{href}">{esc(text)}</a></li>' for href, text in links)
        return f'<div class="span-2 footer__col"><h3>{esc(title)}</h3><ul>{items}</ul></div>'

    return f"""<div class="grid">
        <div class="span-4 stack-4">
          <a class="nav__logo" href="{root}index.html" aria-label="DeciDB"><img class="logo logo--light" src="{root}assets/images/logo.svg" alt="" width="140" height="42" loading="lazy" decoding="async"><img class="logo logo--dark" src="{root}assets/images/logo-dark.svg" alt="" width="140" height="42" loading="lazy" decoding="async"></a>
          <p class="footer__lede">Decision-making in your database.</p>
        </div>
        {col("Learn", [(f"{root}getting-started.html", "Install"), (f"{root}docs/sql-users.html", "Docs for SQL users"), (f"{root}docs/developers.html", "Docs for developers"), (f"{root}examples.html", "Examples")])}
        {col("Examples", [(f"{root}examples/knapsack.html", "Knapsack"), (f"{root}examples/facility-location.html", "Depots"), (f"{root}examples/fair-allocation.html", "Fair allocation"), (f"{root}examples/diagnose.html", "DIAGNOSE")])}
        {col("Project", [(f"{root}about.html", "About"), (f"{root}about.html#research", "Papers"), (GITHUB, "GitHub"), ("https://huda-lab.github.io/", "HUDA Lab")])}
        {col("Contact", [("mailto:support@decidb.com", "Email the team"), (f"{GITHUB}/issues", "Report an issue")])}
      </div>
      <div class="footer__legal">
        <span>&copy; {YEAR} HUDA Lab, NYU Abu Dhabi and UMass Amherst</span>
        <span>Product names and logos are trademarks of their owners.</span>
      </div>"""


def scripts(root):
    return (
        f'<script type="module" src="{root}assets/system.js"></script>\n'
        f'<script type="module" src="{root}assets/motion/motion.js"></script>\n'
        f'<script type="module" src="{root}assets/layout/layout.js"></script>\n'
        f"{run_data(root)}"
        f'<script src="{root}assets/js/site.js" defer></script>'
    )


def closing(root):
    """The close of every page: the next step and the footer's links."""
    return f"""<footer class="footer" id="contact" aria-labelledby="close-h">
  <div class="wrap">
    <div class="close">
      <div><h2 id="close-h">Run your first DECIDE query</h2><p>Python wheels and command-line builds for macOS, Linux and Windows.</p></div>
      <a class="btn btn--primary" href="{root}getting-started.html#install">Install DeciDB{ARROW}</a>
    </div>
    {footer_links(root)}
  </div>
</footer>"""


def page(title, description, body, active, root=""):
    return f"""{head(title, description, root)}
<body class="doc-body">
{header(root, active)}
<main id="top">
{body}
</main>
{closing(root)}
{scripts(root)}
</body>
</html>
"""


def crumbs(root, *trail):
    """The breadcrumb of an example: Home, then each step. A (href, words) pair is a link; plain words name
    the page itself or its group."""
    steps = [f'<a href="{root}index.html">Home</a>']
    steps += [f'<a href="{root}{st[0]}">{esc(st[1])}</a>' if isinstance(st, tuple) else esc(st) for st in trail]
    return '<nav class="crumbs" aria-label="Breadcrumb">' + '<span aria-hidden="true">/</span>'.join(steps) + "</nav>"


def page_head(root, trail, title, lede, tags="", tabs=""):
    """The opening of every reading page: where it is, its name and one line, so the reading starts on the first
    screen."""
    tag_row = f'<div class="page-head__tags">{tags}</div>' if tags else ""
    where_ = crumbs(root, *trail) if trail else ""
    return f'<header class="page-head"><div class="wrap">{where_}<h1>{title}</h1><p>{lede}</p>{tag_row}{tabs}</div></header>'


def doc_tabs(name, root):
    """The two documentation pages as tabs on the foot of the page's head, or nothing on any other page."""
    if name not in DOC_PAGES:
        return ""
    links = "".join(
        f'<a href="{root}{href}"{' aria-current="page"' if href == name else ""}>{esc(words)}</a>'
        for href, words, _ in DOCS
    )
    return f'<nav class="doc-tabs" aria-label="Documentation">{links}</nav>'


# ---------------------------------------------------------------- examples


NO_SOLVER = '<span class="tag tag--direct">No solver needed</span>'


def example_page(ex, prev_ex, next_ex):
    setup = ex["setup"].strip()
    query = ex["query"].strip()
    ok, out, err = run_sql(setup + "\n" + query.rstrip().rstrip(";") + ";\n")
    if not ok:
        FAILURES.append(f"example {ex['slug']}\n    {err[:400] or out[:400]}")
        rows = []
    else:
        rows = parse_json_rows(out)
    rule = direct_rule(setup, ex.get("explain_query", query))
    if ex.get("direct") and rule != ex["direct"]:
        FAILURES.append(f"example {ex['slug']}: expected direct solve {ex['direct']}, got {rule}")
    if not ex.get("direct") and rule:
        FAILURES.append(f"example {ex['slug']}: unexpectedly answered by direct solve {rule}")

    tags = NO_SOLVER if rule else ""
    explain = "".join(f"<dt><code>{esc(c)}</code></dt><dd>{d}</dd>" for c, d in ex["explain"])
    shown = runnable("examples/" + ex["slug"], ex["slug"], query, rows, tuple(ex["dec"]), ex.get("on"), "DECIDE query")
    extra = expand(ex.get("after", ""), "examples/" + ex["slug"])
    nav = '<nav class="pager" aria-label="More examples">'
    nav += (
        f'<a href="{prev_ex["slug"]}.html"><small>Previous</small>{esc(prev_ex["title"])}</a>'
        if prev_ex
        else "<span></span>"
    )
    nav += (
        f'<a class="pager__next" href="{next_ex["slug"]}.html"><small>Next</small>{esc(next_ex["title"])}</a>'
        if next_ex
        else "<span></span>"
    )
    nav += "</nav>"
    solver_line = (
        'DeciDB answers this query <a href="../docs/sql-users.html#no-solver">without a solver</a>.'
        if rule
        else 'This query goes to <a href="../docs/sql-users.html#solvers">a solver</a>: Gurobi if it is installed, otherwise HiGHS, which is included.'
    )
    shows = "".join(f"<li>{esc(t)}</li>" for t in ex["features"])
    body = f"""
{page_head("../", [("examples.html", "Examples"), ex["group"]], esc(ex["title"]), ex["summary"], tags)}
<div class="container">
  <div class="doc-layout doc-layout--example">
    <article class="prose">
      <h2>The problem</h2>
      {ex["story"]}
      <h2>The data</h2>
      {code_block(setup, "sql", "Setup", "ok")}
      <h2>The query</h2>
      {shown}
      <p class="solver-line">{solver_line}</p>
      <h2>What each part does</h2>
      <dl class="reads">{explain}</dl>
      <h2>The answer</h2>
      {ex["answer"]}
      {extra}
      {nav}
    </article>
    <aside class="side">
      <h2 class="side__title">This example shows</h2>
      <ul class="side__list">{shows}</ul>
      <h2 class="side__title">Run it on your machine</h2>
      <p>Paste the setup, then the query, into the <code>decidb</code> shell.</p>
      <p><a class="link" href="../getting-started.html#install">Install DeciDB</a></p>
    </aside>
  </div>
</div>
"""
    return page(f"{ex['title']}: a DeciDB example", ex["summary_plain"], body, "examples.html", root="../")


def examples_index():
    groups = []
    for gname, gdesc in EX.GROUPS:
        rows = []
        for ex in EX.EXAMPLES:
            if ex["group"] != gname:
                continue
            how = NO_SOLVER if ex.get("direct") else ""
            rows.append(
                f'<li data-tags="{" ".join(ex["filters"])}"><div class="ex-row">'
                f'<a class="ex-row__title" href="examples/{ex["slug"]}.html">{esc(ex["title"])}</a><span class="ex-row__sum">{ex["summary"]}</span>'
                f'<code class="ex-row__code">{hl_sql(ex["snippet"])}</code><span class="ex-row__how">{how}</span></div></li>'
            )
        groups.append(
            f'<section class="ex-group" aria-labelledby="g-{len(groups)}"><h2 id="g-{len(groups)}">{esc(gname)}</h2>'
            f'<p>{gdesc}</p><ul class="ex-list">{"".join(rows)}</ul></section>'
        )
    filters = [("all", "All")] + EX.FILTERS
    bar = "".join(
        f'<button class="filter" type="button" data-filter="{k}" aria-pressed="{"true" if k == "all" else "false"}">{v}</button>'
        for k, v in filters
    )
    body = (
        page_head(
            "",
            ["Examples"],
            "Examples",
            f"{len(EX.EXAMPLES)} decision problems, each with sample data and a query you can edit and run in your browser.",
        )
        + f'<div class="container ex-index"><div class="filters" role="group" aria-label="Show examples that use" hidden>{bar}</div>'
        + "".join(groups)
        + "</div>"
    )
    return page(
        "Examples: DeciDB queries for 20 decision problems",
        "Example DeciDB queries: knapsack, assignment, facility location, fair allocation, matching  and more.",
        body,
        "examples.html",
    )


# ---------------------------------------------------------------- pages

# each page: its file, its title and description (for search and shared links), its h1 and its line
PAGES = [
    (
        "getting-started.html",
        "Install DeciDB",
        "Install DeciDB as a command-line shell or a Python package, or build it from source, then run a first DECIDE query.",
        "Install DeciDB",
        "DeciDB is available as a command-line shell and a Python package, or you can build it from " "source.",
    ),
    (
        "docs/sql-users.html",
        "Documentation for SQL users: DeciDB",
        "The DECIDE language: decisions, rules on rows and groups, objectives, results, and the problems DeciDB answers without a solver.",
        "Documentation",
        "DeciDB adds decisions, constraints and objectives to SQL. Queries with a Run button can be "
        "edited and run in your browser.",
    ),
    (
        "docs/developers.html",
        "Documentation for developers: how DeciDB is built",
        "How DeciDB extends DuckDB: the pipeline, the solvers, how each of the nine rewrite rules works, the DIAGNOSE engines, testing and benchmarks.",
        "Documentation",
        "How DeciDB extends DuckDB, turns a query into a model, and solves it or rewrites it.",
    ),
    (
        "about.html",
        "About DeciDB: in-database optimization research",
        "DeciDB is a research project of the HUDA Lab at NYU Abu Dhabi and UMass Amherst on in-database constrained optimization.",
        "About DeciDB",
        "DeciDB is a research project of the HUDA Lab at NYU Abu Dhabi and UMass Amherst that brings "
        "constrained optimization into the database.",
    ),
]

# the menu beside each page: groups of its sections, (group, [(section, words)]); a page of few sections has one group
MENUS = {
    "docs/sql-users.html": [
        (
            "The language",
            [
                ("overview", "Overview"),
                ("decide", "DECIDE"),
                ("such-that", "SUCH THAT"),
                ("when", "Some rows: when"),
                ("per", "Groups: per and by"),
                ("ordered", "Ordered data: at, over"),
                ("objective", "MAXIMIZE and MINIMIZE"),
            ],
        ),
        (
            "Running a query",
            [
                ("result", "The result"),
                ("diagnose", "No answer: DIAGNOSE"),
                ("solvers", "Solvers"),
                ("no-solver", "Problems that need no solver"),
                ("explain", "EXPLAIN"),
            ],
        ),
    ],
    "docs/developers.html": [
        (
            "Architecture",
            [
                ("duckdb", "A clause inside DuckDB"),
                ("pipeline", "The pipeline"),
                ("one-query", "One query, end to end"),
                ("formulation", "From clause to model"),
                ("solvers", "Solvers"),
            ],
        ),
        (
            "Query rewriting",
            [("rewriting", "How it works"), ("rules", "The nine rules"), ("policy", "Policy and differences")],
        ),
        (
            "Tools and tests",
            [
                ("diagnose", "Inside DIAGNOSE"),
                ("testing", "Testing"),
                ("benchmarks", "Benchmarks"),
                ("source", "Finding the code"),
            ],
        ),
    ],
    "getting-started.html": [
        (
            "On this page",
            [
                ("install", "Install"),
                ("first-query", "Your first query"),
                ("python", "From Python"),
                ("upgrading", "Upgrading from 0.2"),
                ("next", "Next steps"),
            ],
        )
    ],
    "about.html": [("On this page", [("research", "Research"), ("team", "Team"), ("how", "How it is built")])],
}


def menu(name, body):
    """The menu beside a page."""
    places = [body.find(f'id="{section}"') for _, sections in MENUS[name] for section, _ in sections]
    if -1 in places or places != sorted(places):
        FAILURES.append(f"{name}: the menu must name sections of the page, in the page's order")
    groups = []
    for title, sections in MENUS[name]:
        links = "".join(f'<li><a href="#{section}">{esc(words)}</a></li>' for section, words in sections)
        groups.append(f'<p class="toc__group">{esc(title)}</p><ul>{links}</ul>')
    return (
        f'<aside class="toc"><details class="toc__list" open><summary>On this page</summary>'
        f'<nav aria-label="On this page">{"".join(groups)}</nav></details></aside>'
    )


# addresses of pages that moved: (old address, new page, its title, {old section: new place}). An old section not listed
# opens the same section of the new page, unless the new address already names one.
MOVED = [
    (
        "guide.html",
        "docs/sql-users.html",
        "Documentation for SQL users",
        {
            "#no-answer": "docs/sql-users.html#diagnose",
            "#settings": "docs/sql-users.html#long-solve",
            "#migrating": "getting-started.html#upgrading",
        },
    ),
    ("documentation.html", "docs/sql-users.html", "Documentation for SQL users", {}),
    ("demo.html", "examples.html", "Examples", {"#impossible": "docs/sql-users.html#diagnose"}),
    (
        "features.html",
        "docs/sql-users.html#diagnose",
        "When there's no answer",
        dict.fromkeys(
            ("#rewriting", "#see-it", "#which", "#control", "#r1", "#a1", "#n1"), "docs/sql-users.html#no-solver"
        ),
    ),
    ("docs/index.html", "sql-users.html", "Documentation", {}),
    ("docs/life-of-a-query.html", "developers.html#one-query", "One query, end to end", {}),
    ("docs/front-end.html", "developers.html#pipeline", "The pipeline", {}),
    ("docs/canonical-form.html", "developers.html#formulation", "From clause to model", {}),
    ("docs/solving.html", "developers.html#solvers", "Solvers", {}),
    ("docs/rewriting.html", "developers.html#rewriting", "Query rewriting", {}),
    ("docs/rewrite-rules.html", "developers.html#rules", "The nine rules", {}),
    ("docs/diagnose.html", "developers.html#diagnose", "Inside DIAGNOSE", {}),
    ("docs/testing.html", "developers.html#testing", "Testing", {}),
    ("docs/performance.html", "developers.html#benchmarks", "Benchmarks", {}),
]


# ---------------------------------------------------------------- links to the source

# the release the site describes: every file or folder name it writes links to that tag on GitHub, so a link still opens
# the code the page is about after the file moves on master. DECIDB_BIN must be a build of the same release.
SOURCE_REF = "v1.0.0"
SOURCE_ROOTS = ("src/", "test/", "third_party/", "benchmark/", "context/", "scripts/", "tools/", "extension/")
_SOURCE_TREE = []


def source_tree():
    """The files and folders of SOURCE_REF, read once from git (the tag must be fetched)."""
    if not _SOURCE_TREE:
        p = subprocess.run(
            ["git", "-C", REPO, "ls-tree", "-r", "--name-only", SOURCE_REF], capture_output=True, text=True
        )
        if p.returncode != 0:
            FAILURES.append(
                f"source links: cannot list {SOURCE_REF} (git fetch origin tag {SOURCE_REF}): {p.stderr[:200]}"
            )
            _SOURCE_TREE.append((set(), set()))
        else:
            files = set(p.stdout.split())
            dirs = {f.rsplit("/", i)[0] for f in files for i in range(1, f.count("/") + 1)}
            _SOURCE_TREE.append((files, dirs))
    return _SOURCE_TREE[0]


def source_url(name):
    """The GitHub address of a file or folder name as the docs write it, or None. A full path is looked up as it is;
    a folder ends with / or names a folder; a short name links when exactly one file ends with it; a pattern (*)
    links to the one folder that holds every match."""
    files, dirs = source_tree()
    blob, tree = f"{GITHUB}/blob/{SOURCE_REF}/", f"{GITHUB}/tree/{SOURCE_REF}/"
    name = name.strip()
    if "*" in name:
        pat = re.compile("(^|.*/)" + re.escape(name).replace(r"\*", "[^/]*") + "$")
        homes = {f.rsplit("/", 1)[0] for f in files if pat.match(f)}
        return tree + homes.pop() if len(homes) == 1 else None
    bare = name.rstrip("/")
    if bare in files and not name.endswith("/"):
        return blob + bare
    if bare in dirs:
        return tree + bare
    ends = [f for f in (dirs if name.endswith("/") else files) if f.endswith("/" + bare)]
    if len(ends) == 1:
        return (tree if name.endswith("/") else blob) + ends[0]
    return None


def link_sources(text, page):
    """Every inline <code> that names a file or folder of the source links to it on GitHub (not inside a link or a
    code block). A full path under the source roots that names nothing fails the build."""
    looks = re.compile(r"[\w.\-/*]+")

    def one(m):
        name = m.group(1)
        if not looks.fullmatch(name) or not (
            "/" in name or re.search(r"\.(cpp|hpp|h|py|y|json|md|sh|test|list|sql)$", name)
        ):
            return m.group(0)
        url = source_url(name)
        if url:
            return f'<a class="src-link" href="{url}"><code>{name}</code></a>'
        if name.startswith(SOURCE_ROOTS):
            FAILURES.append(f"{page}: {name} is not in {SOURCE_REF}")
        return m.group(0)

    parts = re.split(r"(<a\b.*?</a>|<pre\b.*?</pre>)", text, flags=re.S)
    return "".join(p if i % 2 else re.sub(r"<code>([^<]+)</code>", one, p) for i, p in enumerate(parts))


def redirect(to, title, sections):
    """A moved page: the old address sends the reader on, an old section to the place that now holds it."""
    same = json.dumps(to) if "#" in to else f"{json.dumps(to)} + location.hash"
    jump = f"<script>location.replace(({json.dumps(sections)})[location.hash] || {same})</script>\n"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title>
<meta name="robots" content="noindex"><link rel="canonical" href="{to}">
{jump}<meta http-equiv="refresh" content="0; url={to}"></head>
<body><p>This page moved to <a href="{to}">{esc(title)}</a>.</p></body></html>
"""


def write_page(path, text):
    """Write a generated page with no trailing whitespace, so the repository's diff check stays clean. Its short code
    in running text takes the code blocks' colors here, once for every page."""
    text = highlight_inline(text)
    with open(path, "w") as f:
        f.write("\n".join(line.rstrip() for line in text.split("\n")))


def copy_assets():
    """The assets live in the site itself; copy them only when building somewhere else."""
    import shutil

    if os.path.realpath(OUT) == os.path.realpath(SITE):
        return
    for dirpath, _, files in [w for top in ("assets", "engine") for w in os.walk(os.path.join(SITE, top))]:
        rel = os.path.relpath(dirpath, SITE)
        os.makedirs(os.path.join(OUT, rel), exist_ok=True)
        for name in files:
            shutil.copyfile(os.path.join(dirpath, name), os.path.join(OUT, rel, name))


def main():
    os.makedirs(os.path.join(OUT, "examples"), exist_ok=True)
    os.makedirs(os.path.join(OUT, "docs"), exist_ok=True)
    copy_assets()
    write_page(os.path.join(OUT, "index.html"), home.render(sys.modules[__name__]))
    for name, title, desc, h1, lede in PAGES:
        root = "../" * name.count("/")
        body = expand(open(os.path.join(HERE, "pages", name)).read(), name)
        if name == "docs/developers.html":
            body = link_sources(body, name)
        body = (
            f'{page_head(root, (), h1, lede, tabs=doc_tabs(name, root))}<div class="container"><div class="doc-layout">{menu(name, body)}'
            f'<article class="prose">\n{body}</article></div></div>'
        )
        write_page(os.path.join(OUT, name), page(title, desc, body, name, root))
    for old, to, title, sections in MOVED:
        write_page(os.path.join(OUT, old), redirect(to, title, sections))
    write_page(os.path.join(OUT, "examples.html"), examples_index())
    exs = EX.EXAMPLES
    for i, ex in enumerate(exs):
        prev_ex = exs[i - 1] if i > 0 else None
        next_ex = exs[i + 1] if i + 1 < len(exs) else None
        write_page(os.path.join(OUT, "examples", ex["slug"] + ".html"), example_page(ex, prev_ex, next_ex))
    print(f"built {len(PAGES) + 2 + len(exs)} pages, ran {RUNS} queries on {BIN}")
    if FAILURES:
        print(f"\n{len(FAILURES)} FAILURES:")
        for f_ in FAILURES:
            print(" -", f_)
        sys.exit(1)


if __name__ == "__main__":
    main()
