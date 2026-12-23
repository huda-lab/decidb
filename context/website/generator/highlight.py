"""The colors of code: every block and short code in a page is colored when the site is built, so a page needs no script
for them. static/engine/run.js colors the query a reader edits by the same rules, with the word lists of `WORDS`."""

import html
import re

esc = html.escape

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
WORDS = {
    "keywords": sorted(SQL_KEYWORDS),
    "decide": sorted(SQL_DECIDE),
    "scope": sorted(SQL_SCOPE),
    "types": sorted(SQL_TYPES),
    "funcs": sorted(SQL_FUNCS),
}
TYPE = "(?:" + "|".join(sorted(SQL_TYPES)) + ")"
DECLARED = re.compile(rf"\b([A-Za-z_]\w*)(?:\s+{TYPE}\b|\s*\(\s*{TYPE}\s*\))")


def decision_names(sql):
    """The decisions a query declares: each `name TYPE` (or `name(TYPE)`) between DECIDE and the clause after it."""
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
    script or the head; a file path or a C++ name stays as it is. data-names="x" names the decisions of a clause shown
    without its DECIDE."""

    def one(m):
        raw = html.unescape(m.group(2))
        if "::" in raw or (re.fullmatch(r"[\w.\-/*]+", raw) and "/" in raw):
            return m.group(0)
        return f"<code>{hl_sql(raw, m.group(1).split(',') if m.group(1) else None)}</code>"

    parts = re.split(r"(<pre\b.*?</pre>|<head>.*?</head>|<script\b.*?</script>)", text, flags=re.S)
    code = r'<code(?: data-names="([^"]*)")?>([^<]+)</code>'
    return "".join(p if i % 2 else re.sub(code, one, p) for i, p in enumerate(parts))
