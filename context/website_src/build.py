#!/usr/bin/env python3
"""Build the DeciDB website (context/website) from the sources in this folder.

    python3 context/website_src/build.py                      # from the repository root, after `make release`
    DECIDB_BIN=/path/to/decidb SITE_OUT=/tmp/site python3 context/website_src/build.py

The sources live outside context/website because that folder is published to GitHub Pages as it is.
Edit pages/*.html, home.py, examples.py and context/website/assets/css|js, never the generated *.html pages. The
other folders under assets/ are unchanged copies of the taste-skill kit (system.css, system.js, motion/, ui/,
layout/, backgrounds/, icons/, diagrams/, effects/, moments/); the home page is built on it.

Pages are body fragments; the build adds the shared header and footer. Every SQL block marked with run= or check=
is executed on the DeciDB binary, and the build fails if one errors, so no query on the site is untested. A result
table under a query is that run's own output. The home page (home.py) runs its queries the same way.

Macros inside a fragment:
  <!--sql title="..." run="FIXTURE" dec="x,y" on="x"-->QUERY<!--/sql-->   run, show the result under it
  <!--sql check="FIXTURE"-->QUERY<!--/sql-->                              run, show only the query
  <!--sql check="FIXTURE" frag-->CONSTRAINTS<!--/sql-->                   splice into the fixture's template
  <!--sql check="FIXTURE" expect="text" show-->QUERY<!--/sql-->          must fail with that text; show the error
                                                                         (status="..." says when it failed)
  <!--sql run="FIXTURE" direct="RULE"-->QUERY<!--/sql-->                 EXPLAIN must name this direct-solve rule
  <!--explain check="FIXTURE"-->QUERY<!--/explain-->                     the query, then its EXPLAIN DECIDE node
  <!--plan check="FIXTURE"-->QUERY<!--/plan-->                           the query, then the operators of its plan
  <!--model check="FIXTURE" lines="row,ind"-->QUERY<!--/model-->          the query, then the model it builds (DECIDB_DUMP_MODEL)
  env="NAME=value" on sql and model runs the binary with that variable set (DECIDB_FORCE_SOLVER=highs); a model
  block with `dump-only` shows the dump without the query
  <!--sql-->QUERY<!--/sql-->                                              shown only (grammar sketches)
  <!--live id="ID" fixture="FIXTURE" dec="x"-->QUERY<!--/live-->           the live demo's editor: run here as a check
                                                                         (expect=, direct= as for sql); the page
                                                                         runs it again in the browser
  <!--idea for="ID" fixture="FIXTURE" label="..."-->QUERY<!--/idea-->        a button that puts QUERY in editor ID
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
import heroes  # noqa: E402
import home  # noqa: E402

BIN = os.environ.get("DECIDB_BIN", os.path.join(REPO, "build", "release", "decidb"))
OUT = os.environ.get("SITE_OUT", SITE)
if not os.path.exists(BIN):
    sys.exit(f"no DeciDB binary at {BIN}: run `make release` or set DECIDB_BIN")

GITHUB = "https://github.com/huda-lab/decidb"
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


def error_of(page, setup, query, expect):
    """Run a query that must fail with `expect` in its message; the message's first line."""
    ok, out, err = run_sql(setup + "\n" + query.rstrip().rstrip(";") + ";\n")
    msg = (err + out).strip()
    if ok or expect not in msg:
        FAILURES.append(f"{page}: expected an error with {expect!r}, got ok={ok}: {msg[:300]}")
        return ""
    return msg.splitlines()[0]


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


def result_table(rows, dec=(), on=None, note=None, max_rows=40):
    if not rows:
        return '<div class="output"><div class="output__head"><span>Result</span><span>0 rows</span></div></div>'
    cols = list(rows[0].keys())

    def is_num(c):
        return isinstance(rows[0][c], (int, float)) and not isinstance(rows[0][c], bool)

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
            classes = " ".join(x for x in [kind, "dec" if c in dec else ""] if x)
            tds.append(f'<td class="{classes}">{esc(text)}</td>' if classes else f"<td>{esc(text)}</td>")
        trs.append(f"<tr{cls}>{''.join(tds)}</tr>")
    n = len(rows)
    right = f"{n} row{'s' if n != 1 else ''}" + (f" · {esc(note)}" if note else "")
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
        table = result_table(rows, dec=dec, on=attr(attrs, "on"), note=attr(attrs, "note"))
        return f'<div class="qr">{code_block(code, "sql", title, "ok", ctx)}{table}</div>'
    return code_block(code, "sql", title, "ok", ctx)


MACRO = re.compile(
    r'<!--(sql|bash|python|text|explain|plan|model|live|idea)(\s(?:[^>"]|"[^"]*")*)?-->(.*?)<!--/\1-->', re.S
)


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


# ---------------------------------------------------------------- the live demo (demo.html)

LIVE = {}  # each live editor's fixture and query, by id: the buttons and sliders beside it are checked against them
DEMO_FIXTURE = "demo-festival"  # the database the browser loads (its `big` is the speed step's table)
DEMO_BIG_N = 10000


def live_check(sql, fx_name):
    """Run SQL against a fixture, as a live editor would in the browser: (ok, rows, message)."""
    ok, out, err = run_sql(FX.FIXTURES[fx_name]["setup"] + "\n" + sql.rstrip().rstrip(";") + ";\n")
    return ok, (parse_json_rows(out) if ok else []), (err + out).strip()


def expand_live(attrs, code, page):
    """An editor the page runs in the browser. The build runs its query here first: it must succeed (or fail with
    expect=), and name its rule when direct= is given. That run's result waits in a <template>, shown only when a
    browser cannot start DeciDB."""
    code = code.strip("\n")
    lid, fx_name, title = attr(attrs, "id"), attr(attrs, "fixture"), attr(attrs, "title", "SQL")
    if not lid or fx_name not in FX.FIXTURES:
        FAILURES.append(f"{where(page, code)}\n    a live block needs id= and a known fixture=")
        return code_block(code, "sql", title)
    LIVE[lid] = (fx_name, code)
    dec = tuple(x for x in (attr(attrs, "dec", "") or "").split(",") if x)
    expect, want_rule = attr(attrs, "expect"), attr(attrs, "direct")
    ok, rows, msg = live_check(code, fx_name)
    if expect is not None:
        if ok or expect not in msg:
            FAILURES.append(f"{where(page, code)}\n    expected an error with {expect!r}, got ok={ok}: {msg[:300]}")
        recorded = error_box(msg.splitlines()[0] if msg else "", "no answer")
    elif not ok:
        FAILURES.append(f"{where(page, code)}\n    {msg[:400]}")
        recorded = ""
    else:
        got = direct_rule(FX.FIXTURES[fx_name]["setup"], code) if want_rule else None
        if want_rule and got != want_rule:
            FAILURES.append(f"{where(page, code)}\n    expected direct solve {want_rule}, got {got}")
        recorded = result_table(rows, dec=dec, on=dec[0] if dec else None)
    data = f' data-live="{esc(lid)}" data-dec="{esc(",".join(dec))}"'
    if attr(attrs, "target"):
        data += f' data-target="{esc(attr(attrs, "target"))}"'
    return (
        f'<div class="live"{data}><div class="qr"><div class="code live__code" data-lang="sql">'
        f'<div class="code__head"><span class="code__title">{esc(title)}</span>'
        f'<span class="live__status" aria-live="polite"></span>'
        f'<button class="live__reset" type="button" hidden>Reset</button>'
        f'<button class="live__run" type="button" disabled>Run</button></div>'
        f'<div class="live__edit"><pre aria-hidden="true"><code>{hl_sql(code)}</code></pre>'
        f'<textarea spellcheck="false" autocapitalize="off" autocomplete="off" wrap="off" rows="{code.count(chr(10)) + 1}"'
        f' aria-label="{esc(title)}: the query, editable">{esc(code)}</textarea></div></div>'
        f'<div class="live__out"></div></div><template class="live__recorded">{recorded}</template></div>'
    )


def expand_idea(attrs, code, page):
    """A button that puts a query in a live editor and runs it; the build runs the query first."""
    code = code.strip("\n")
    fx_name, target = attr(attrs, "fixture"), attr(attrs, "for", "")
    if fx_name not in FX.FIXTURES:
        FAILURES.append(f"{where(page, code)}\n    an idea needs a known fixture=")
    else:
        ok, _, msg = live_check(code, fx_name)
        if not ok:
            FAILURES.append(f"{where(page, code)}\n    {msg[:400]}")
    label = attr(attrs, "label", "Try this")
    return f'<button class="pill" type="button" data-idea="{esc(target)}" data-code="{esc(code)}">{esc(label)}</button>'


def demo_finish(body, page):
    """The demo page's checks that span blocks, then its data and script. A button's data-sql runs before the query
    of the editor it serves; a slider's data-sub must find its number in that editor's query, at the slider's value."""
    for block in re.finditer(r'<div class="live__(actions|controls)" data-for="([^"]+)">(.*?)</div>', body, re.S):
        kind, lid, inner = block.groups()
        if lid not in LIVE:
            FAILURES.append(f"{page}: live__{kind} for {lid!r}, which is not a live editor")
            continue
        fx_name, query = LIVE[lid]
        for sql in re.findall(r'data-sql="([^"]*)"', inner):
            ok, _, msg = live_check(html.unescape(sql) + "\n" + query, fx_name)
            if not ok:
                FAILURES.append(f"{page}: the button {html.unescape(sql)[:60]!r} then {lid}: {msg[:300]}")
        for tag in re.findall(r"<input\b[^>]*>", inner):
            sub, value = attr(tag, "data-sub"), attr(tag, "value")
            m = re.search(html.unescape(sub), query) if sub else None
            if sub and (not m or m.group(2) != value):
                FAILURES.append(f"{page}: the slider {html.unescape(sub)!r} does not find {value} in {lid}'s query")
    engine = os.path.join(SITE, "demo", "decidb.wasm.gz")
    if not os.path.exists(engine):
        FAILURES.append(f"{page}: no {engine}: run context/website_src/wasm/build.sh")
    fx = FX.FIXTURES[DEMO_FIXTURE]
    ok, _, msg = live_check(fx["big"].replace("{N}", "1000"), DEMO_FIXTURE)
    if not ok:
        FAILURES.append(f"{page}: the Big table's SQL: {msg[:300]}")
    data = {
        "setup": fx["setup"],
        "big": fx["big"],
        "bigN": DEMO_BIG_N,
        "words": {
            "keywords": sorted(SQL_KEYWORDS),
            "decide": sorted(SQL_DECIDE),
            "scope": sorted(SQL_SCOPE),
            "types": sorted(SQL_TYPES),
            "funcs": sorted(SQL_FUNCS),
        },
    }
    payload = json.dumps(data).replace("</", "<\\/")
    body += f'\n<script type="application/json" id="demo-data">{payload}</script>'
    return body, '<script type="module" src="demo/demo.js"></script>\n'


def expand(fragment, page, root=""):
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
        if kind == "live":
            return expand_live(attrs, code, page)
        if kind == "idea":
            return expand_idea(attrs, code, page)
        return code_block(code, kind, attr(attrs, "title"))

    text = MACRO.sub(sub, fragment)
    text = re.sub(r"<th(?=[ >])(?![^>]*scope=)", '<th scope="col"', text)
    left = re.search(r"<!--/?(sql|bash|python|text|explain|plan|model|live|idea|meta)\b", text)
    if left:
        FAILURES.append(f"{page}: unexpanded macro near {text[left.start():left.start() + 120]!r}")
    return text.replace("{{GITHUB}}", GITHUB)


# ---------------------------------------------------------------- the shared frame (taste-skill system, dealt once)

# The deal (taste-skill, recorded in the home page's opening comment): software page, palette white-link-blue, type
# geist, radius sharp, buttons pill, lit ground sage, nav-mega, footer-statement, close-word, rhythm space.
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
# five words: using DeciDB (the guide, the examples, the demo), then how it is built, then who makes it. Installing is
# the bar's button; the Novel features page is reached from the home page, the guide and the Examples menu.
NAV_WORDS = [
    ("guide.html", "Guide"),
    ("examples.html", "Examples"),
    ("demo.html", "Live demo"),
    ("docs/index.html", "How it works"),
    ("about.html", "About"),
]
# on a small laptop the bar can show a shorter word (the full word stays the link's name); none is needed at five words
NAV_SHORT = {}


def nav_word(word):
    short = NAV_SHORT.get(word)
    if not short:
        return word
    return f'<span class="nav__full">{word}</span><span class="nav__short" aria-hidden="true">{short}</span>'


MENU_COLS = [
    (
        "First problems",
        [
            ("knapsack", "Knapsack", "Pick items under a weight limit"),
            ("production", "Production", "Meet demand at lowest cost"),
            ("diet", "Diet", "Cheapest meals that meet targets"),
        ],
    ),
    (
        "Groups and keys",
        [
            ("shift-coverage", "Shift coverage", "Staff every shift"),
            ("facility-location", "Depots", "Open depots, then ship"),
            ("keyed-decisions", "Keyed decisions", "One decision per nurse"),
        ],
    ),
    (
        "Query rewriting",
        [
            ("fair-allocation", "Fair allocation", "Max-min shares of a budget"),
            ("matching", "Matching", "Drivers to pickups"),
            ("shortlist", "Shortlist", "The best two per genre"),
        ],
    ),
]


THEME = os.environ.get("DECIDB_SITE_THEME", "")  # light or dark pins every page to one theme (to check each)
SUN = (
    '<svg class="theme-toggle__sun" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/>'
    '<path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32l1.41 1.41M2 12h2m16 0h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>'
)
MOON = (
    '<svg class="theme-toggle__moon" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.985 12.486a9 9 0 1 1-9.473-9.472'
    'c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401"/></svg>'
)


def head(title, description, root, extra=""):
    THEME_ATTR = f' data-theme="{THEME}"' if THEME in ("light", "dark") else ""
    return f"""<!doctype html>
<html lang="en" data-type="software" data-radius="sharp" data-ground="sage" data-buttons="pill" data-motion{THEME_ATTR}>
<head>
<meta charset="utf-8">
<script>(function(){{var r=document.documentElement,t;try{{t=localStorage.getItem('decidb-theme')}}catch(e){{}}if(!r.dataset.theme)r.dataset.theme=t==='dark'?'dark':'light'}})()</script>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<script>document.documentElement.classList.add('m-enter');setTimeout(()=>document.documentElement.classList.add('m-enter-done'),700)</script>
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<meta property="og:type" content="website">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:image" content="{root}assets/images/share.jpg">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="{root}assets/images/mark.svg" type="image/svg+xml">
<meta name="theme-color" content="#ffffff">
<!-- <link rel="canonical" href="https://huda-lab.github.io/decidb/"> once the published address is confirmed -->
<meta name="site-kind" content="software">
<meta name="page-type" content="software">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500&amp;family=Geist+Mono:wght@400;500&amp;display=swap" rel="stylesheet">
<link rel="stylesheet" href="{root}assets/system.css">
<link rel="stylesheet" href="{root}assets/ui/cards.css">
<link rel="stylesheet" href="{root}assets/motion/motion.css">
<link rel="stylesheet" href="{root}assets/backgrounds/backgrounds.css">
<link rel="stylesheet" href="{root}assets/layout/layout.css">
<link rel="stylesheet" href="{root}assets/icons/icon.css">
<style>
{TOKENS}
</style>
<link rel="stylesheet" href="{root}assets/css/site.css">
{extra}</head>"""


def header(root, active):
    words = []
    for href, word in NAV_WORDS:
        cur = ' aria-current="page"' if href == active else ""
        if href != "examples.html":
            words.append(
                f'<div class="nav__item"><a class="nav__link" href="{root}{href}"{cur}>{nav_word(word)}</a></div>'
            )
            continue
        cols = "".join(
            f'<div class="menu-col span-3"><p class="t-label">{esc(g)}</p>'
            + "".join(
                f'<a href="{root}examples/{slug}.html">{esc(name)}<span>{esc(line)}</span></a>'
                for slug, name, line in items
            )
            + "</div>"
            for g, items in MENU_COLS
        )
        card = (
            f'<a class="menu-card span-3" href="{root}features.html">'
            '<div class="panel"><div class="stage stage--fade-br"><div class="at-corner">'
            '<div class="sq sq--menu" aria-hidden="true"><span class="sq__k">Direct solve rule:</span>'
            "<span>R4_MAX_MIN_FAIRNESS</span></div></div></div></div>"
            '<span class="t-card">Novel features</span><span class="t-small muted">Query rewriting and DIAGNOSE</span></a>'
        )
        words.append(
            f'<div class="nav__item"><a class="nav__link" href="{root}{href}"{cur}>{word} {CHEV}</a>'
            f'<div class="nav__menu"><div class="wrap grid">{cols}{card}</div></div></div>'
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
      <a class="btn btn--primary" href="{root}getting-started.html#install"><span>Install<span class="nav__more"> DeciDB</span></span></a>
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
          <a class="nav__logo" href="{root}index.html"><img src="{root}assets/images/logo.svg" alt="DeciDB" width="140" height="42" loading="lazy" decoding="async"></a>
          <p class="footer__lede">Decision-making in your database.</p>
        </div>
        {col("Learn", [(f"{root}getting-started.html", "Install"), (f"{root}guide.html", "Guide"), (f"{root}features.html", "Novel features"), (f"{root}examples.html", "Examples"), (f"{root}demo.html", "Live demo"), (f"{root}docs/index.html", "How it works")])}
        {col("Examples", [(f"{root}examples/knapsack.html", "Knapsack"), (f"{root}examples/facility-location.html", "Depots"), (f"{root}examples/fair-allocation.html", "Fair allocation"), (f"{root}examples/diagnose.html", "DIAGNOSE")])}
        {col("Project", [(f"{root}about.html", "About"), (f"{root}about.html#research", "Papers"), (GITHUB, "GitHub"), ("https://huda-lab.github.io/", "HUDA Lab")])}
        {col("Contact", [("mailto:support@decidb.com", "Email the team"), (f"{GITHUB}/issues", "Report an issue")])}
      </div>
      <div class="footer__legal">
        <span>&copy; {YEAR} HUDA Lab, NYU Abu Dhabi and UMass Amherst</span>
        <span>Product names and logos are trademarks of their owners.</span>
      </div>"""


def scripts(root, extra=""):
    return (
        f'<script type="module" src="{root}assets/system.js"></script>\n'
        f'<script type="module" src="{root}assets/motion/motion.js"></script>\n'
        f'<script type="module" src="{root}assets/layout/layout.js"></script>\n'
        f"{extra}"
        f'<script src="{root}assets/js/site.js" defer></script>'
    )


def closing(root):
    """The close of every page: the next step, DeciDB's name set large, and the footer's links."""
    return f"""<footer class="footer closing footer--statement g2m" id="contact" aria-labelledby="close-h">
  <div class="wrap">
    <div class="closing__cta close--word">
      <div class="section-head--split">
        <div><h2 id="close-h">Run your first DECIDE query</h2><p class="t-lead">Python wheels and command-line builds for macOS, Linux and Windows.</p></div>
        <a class="btn btn--primary" href="{root}getting-started.html#install">Install DeciDB{ARROW}</a>
      </div>
      <p class="close__word" aria-hidden="true">DeciDB</p>
    </div>
    <div class="closing__links">
      {footer_links(root)}
    </div>
  </div>
</footer>"""


def page(title, description, body, active, root="", extra=""):
    return f"""{head(title, description, root)}
<body class="doc-body">
{header(root, active)}
<main id="top">
{body}
</main>
{closing(root)}
{scripts(root, extra)}
</body>
</html>
"""


def crumbs(root, *trail):
    """The breadcrumb of every reading page: Home, then each step. A (href, words) pair is a link; plain words name
    the page itself or its group."""
    steps = [f'<a href="{root}index.html">Home</a>']
    steps += [f'<a href="{root}{st[0]}">{esc(st[1])}</a>' if isinstance(st, tuple) else esc(st) for st in trail]
    return '<nav class="crumbs" aria-label="Breadcrumb">' + '<span aria-hidden="true">/</span>'.join(steps) + "</nav>"


# ---------------------------------------------------------------- examples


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

    tags = f'<span class="tag">{esc(ex["class"])}</span>'
    if rule:
        tags = '<span class="tag tag--direct">Query rewriting</span>' + tags
    explain = "".join(f"<dt><code>{esc(c)}</code></dt><dd>{d}</dd>" for c, d in ex["explain"])
    result = result_table(rows, dec=tuple(ex.get("dec", ())), on=ex.get("on"), note=ex.get("result_note"))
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
        f'Answered by <a href="../features.html#rewriting">query rewriting</a>: DeciDB computes the '
        f"optimum with sorting and joins, and no solver is called. <code>EXPLAIN</code> names the rule, <code>{esc(rule)}</code>."
        if rule
        else f"Problem class: {esc(ex['class'])}, solved by Gurobi or HiGHS."
    )
    shows = "".join(f"<li>{esc(t)}</li>" for t in ex["features"])
    body = f"""
{heroes.example(sys.modules[__name__], ex, rows, tags)}
<div class="container">
  <div class="doc-layout doc-layout--example">
    <article class="prose">
      <h2>The problem</h2>
      {ex["story"]}
      <h2>The data</h2>
      {code_block(setup, "sql", "Setup", "ok")}
      <h2>The query</h2>
      <div class="qr">{code_block(query, "sql", ex.get("query_title", "DECIDE query"), "ok")}{result}</div>
      <p class="solver-line">{solver_line}</p>
      <h2>How it reads</h2>
      <dl class="reads">{explain}</dl>
      <h2>The answer</h2>
      {ex["answer"]}
      {extra}
      {nav}
    </article>
    <aside class="side">
      <h2 class="side__title">This example shows</h2>
      <ul class="side__list">{shows}</ul>
      <h2 class="side__title">Run it yourself</h2>
      <p>Paste the setup, then the query, into <code>decidb</code>. The table above is the output of this exact SQL.</p>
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
            how = (
                '<span class="tag tag--direct">Query rewriting</span>'
                if ex.get("direct")
                else f'<span class="tag">{esc(ex["class"])}</span>'
            )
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
        heroes.examples_index(sys.modules[__name__])
        + f'<div class="container ex-index"><div class="filters" role="group" aria-label="Show examples that use" hidden>{bar}</div>'
        + "".join(groups)
        + "</div>"
    )
    return page(
        "Examples: DeciDB queries for 20 decision problems",
        "Worked DeciDB examples: knapsack, assignment, facility location, fair allocation, matching and more, in DECIDE SQL.",
        body,
        "examples.html",
    )


# ---------------------------------------------------------------- pages

PAGES = [
    (
        "getting-started.html",
        "Install DeciDB",
        "Install DeciDB as a command-line shell or a Python package, or build it from source, then run a first DECIDE query.",
        "getting-started.html",
    ),
    (
        "demo.html",
        "Live demo: DeciDB in your browser",
        "Run DeciDB in your browser: book a festival lineup in seven steps, from a first DECIDE query to DIAGNOSE and query rewriting, with every query editable.",
        "demo.html",
    ),
    (
        "guide.html",
        "DECIDE language guide: DeciDB",
        "The DECIDE language guide: decisions, keyed and query-wide declarations, per/when/by scopes, reducers, objectives, NULL rules, EXPLAIN and DIAGNOSE.",
        "guide.html",
    ),
    (
        "features.html",
        "Novel features: query rewriting and DIAGNOSE in DeciDB",
        "Two DeciDB features a solver library does not have: query rewriting answers nine problem classes without a solver, and DIAGNOSE explains a query with no answer.",
        "features.html",
    ),
    (
        "about.html",
        "About DeciDB: in-database optimization research",
        "DeciDB is a research project of the HUDA Lab at NYU Abu Dhabi and UMass Amherst on in-database constrained optimization.",
        "about.html",
    ),
]


# ---------------------------------------------------------------- the documentation (docs/)

# how DeciDB is built, for a reader who wants the mechanism: one page per part, in reading order. Each source is
# pages/docs/<page>, a <!--meta--> block (title, description, h1, lede), then its contents (nav.toc) and its article.
DOCS = [
    ("Start here", [("index.html", "Overview"), ("life-of-a-query.html", "Life of a query")]),
    (
        "The pipeline",
        [
            ("front-end.html", "Parser, binder and plan"),
            ("canonical-form.html", "Canonicalizer and optimizer"),
            ("solving.html", "Model, solvers and execution"),
        ],
    ),
    (
        "Novel features",
        [
            ("rewriting.html", "Query rewriting"),
            ("rewrite-rules.html", "The rewrite rules"),
            ("diagnose.html", "DIAGNOSE"),
        ],
    ),
    ("Quality", [("testing.html", "Testing"), ("performance.html", "Performance")]),
]
DOC_PAGES = [d for _, items in DOCS for d in items]


def doc_meta(src, name):
    """A docs page's <!--meta--> block as a dict, and the page without it."""
    m = re.match(r"\s*<!--meta\n(.*?)\n-->\n", src, re.S)
    if not m:
        FAILURES.append(f"docs/{name}: no <!--meta--> block at the top")
        return {}, src
    meta = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        if key.strip():
            meta[key.strip()] = value.strip()
    for key in ("title", "description", "h1", "lede"):
        if not meta.get(key):
            FAILURES.append(f"docs/{name}: the meta block has no {key}")
    return meta, src[m.end() :]


def docs_nav(current):
    """The documentation's pages, beside every docs page; the page being read is marked."""
    groups = []
    for group, items in DOCS:
        links = "".join(
            f'<li><a href="{slug}"{" aria-current=\"page\"" if slug == current else ""}>{esc(label)}</a></li>'
            for slug, label in items
        )
        groups.append(f'<p class="docnav__group">{esc(group)}</p><ul>{links}</ul>')
    return (
        '<nav class="docnav" aria-label="How it works pages"><div class="toc-title">How it works</div>'
        + "".join(groups)
        + "</nav>"
    )


def docs_pager(i):
    """The previous and next pages, at the foot of each docs page."""
    cells = []
    if i > 0:
        slug, label = DOC_PAGES[i - 1]
        cells.append(f'<a class="pager__prev" href="{slug}"><small>Previous</small>{esc(label)}</a>')
    if i + 1 < len(DOC_PAGES):
        slug, label = DOC_PAGES[i + 1]
        cells.append(f'<a class="pager__next" href="{slug}"><small>Next</small>{esc(label)}</a>')
    return f'<nav class="pager" aria-label="How it works pages">{"".join(cells)}</nav>'


# the branch the documentation describes: every file or folder name it writes links to that branch on GitHub
SOURCE_REF = "master"
SOURCE_ROOTS = ("src/", "test/", "third_party/", "benchmark/", "context/", "scripts/", "tools/", "extension/")
_SOURCE_TREE = []


def source_tree():
    """The files and folders of SOURCE_REF, read once from git (origin/SOURCE_REF must be fetched)."""
    if not _SOURCE_TREE:
        p = subprocess.run(
            ["git", "-C", REPO, "ls-tree", "-r", "--name-only", f"origin/{SOURCE_REF}"], capture_output=True, text=True
        )
        if p.returncode != 0:
            FAILURES.append(
                f"source links: cannot list origin/{SOURCE_REF} (git fetch origin {SOURCE_REF}): {p.stderr[:200]}"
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
        if name.startswith(SOURCE_ROOTS[:3]):
            FAILURES.append(f"{page}: {name} is not in origin/{SOURCE_REF}")
        return m.group(0)

    parts = re.split(r"(<a\b.*?</a>|<pre\b.*?</pre>)", text, flags=re.S)
    return "".join(p if i % 2 else re.sub(r"<code>([^<]+)</code>", one, p) for i, p in enumerate(parts))


def docs_page(i):
    slug, label = DOC_PAGES[i]
    name = f"docs/{slug}"
    path = os.path.join(HERE, "pages", "docs", slug)
    if not os.path.exists(path):
        FAILURES.append(f"{name}: no source at pages/{name}")
        return None
    meta, body = doc_meta(open(path).read(), slug)
    body = link_sources(expand(body, name, "../"), name)
    if "</article>" not in body:
        FAILURES.append(f"{name}: no <article> in the page")
    body = body.replace("</article>", docs_pager(i) + "</article>")
    hero = heroes.docs(sys.modules[__name__], slug, label, meta)
    main = (
        f'{hero}\n<div class="container"><div class="doc-layout doc-layout--docs">'
        f"{docs_nav(slug)}\n{body}\n</div></div>"
    )
    return page(meta.get("title", label), meta.get("description", ""), main, "docs/index.html", root="../")


def redirect(to, title):
    """A moved page: the old address sends the reader on (the guide was documentation.html)."""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title>
<meta name="robots" content="noindex"><link rel="canonical" href="{to}">
<meta http-equiv="refresh" content="0; url={to}"></head>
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
    for dirpath, _, files in [w for top in ("assets", "demo") for w in os.walk(os.path.join(SITE, top))]:
        rel = os.path.relpath(dirpath, SITE)
        os.makedirs(os.path.join(OUT, rel), exist_ok=True)
        for name in files:
            shutil.copyfile(os.path.join(dirpath, name), os.path.join(OUT, rel, name))


def main():
    os.makedirs(os.path.join(OUT, "examples"), exist_ok=True)
    os.makedirs(os.path.join(OUT, "docs"), exist_ok=True)
    copy_assets()
    write_page(os.path.join(OUT, "index.html"), home.render(sys.modules[__name__]))
    for name, title, desc, active in PAGES:
        frag = (
            open(os.path.join(HERE, "pages", name))
            .read()
            .replace("<!--hero-->", heroes.PAGES[name](sys.modules[__name__]))
        )
        body, extra = expand(frag, name), ""
        if name == "demo.html":
            body, extra = demo_finish(body, name)
        write_page(os.path.join(OUT, name), page(title, desc, body, active, extra=extra))
    write_page(os.path.join(OUT, "documentation.html"), redirect("guide.html", "The DECIDE guide"))
    for i in range(len(DOC_PAGES)):
        text = docs_page(i)
        if text:
            write_page(os.path.join(OUT, "docs", DOC_PAGES[i][0]), text)
    write_page(os.path.join(OUT, "examples.html"), examples_index())
    exs = EX.EXAMPLES
    for i, ex in enumerate(exs):
        prev_ex = exs[i - 1] if i > 0 else None
        next_ex = exs[i + 1] if i + 1 < len(exs) else None
        write_page(os.path.join(OUT, "examples", ex["slug"] + ".html"), example_page(ex, prev_ex, next_ex))
    print(f"built {len(PAGES) + 2 + len(DOC_PAGES) + len(exs)} pages, ran {RUNS} queries on {BIN}")
    if FAILURES:
        print(f"\n{len(FAILURES)} FAILURES:")
        for f_ in FAILURES:
            print(" -", f_)
        sys.exit(1)


if __name__ == "__main__":
    main()
