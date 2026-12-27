// The site's runnable queries. The build runs every query on the native binary and writes its result into the page;
// here the columns DeciDB decides read "?" until the reader presses Run, which runs the query, edited or not, in the
// browser (worker.js). The engine downloads on the first Run of a page. A browser that cannot start it shows the
// result the build recorded.

const data = JSON.parse(document.getElementById("run-data").textContent);
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const escH = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const fmtInt = (n) => Math.round(n).toLocaleString("en-US");
const fmtMs = (ms) => (ms < 10 ? ms.toFixed(1) : fmtInt(ms)) + " ms";

// ---------------------------------------------------------------- SQL colors (build.py's hl_sql, word for word)
const W = data.words;
const KEYWORDS = new Set(W.keywords), DECIDE = new Set(W.decide), SCOPE = new Set(W.scope);
const TYPES = new Set(W.types), FUNCS = new Set(W.funcs);
const TOKEN = /(--[^\n]*)|('(?:[^']|'')*')|(\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|([A-Za-z_][A-Za-z_0-9]*)(?=(\s*\()?)|([\s\S])/g;
const TYPE = `(?:${[...TYPES].sort().join("|")})`;
const DECLARED = new RegExp(String.raw`\b([A-Za-z_]\w*)(?:\s+${TYPE}\b|\s*\(\s*${TYPE}\s*\))`, "g");

function decisionNames(sql) {
  const names = new Set();
  for (const m of sql.matchAll(/\bDECIDE\b([\s\S]*?)(?=\bSUCH\s+THAT\b|\bFROM\b|\bMAXIMIZE\b|\bMINIMIZE\b|;|$)/g)) {
    for (const d of m[1].matchAll(DECLARED)) names.add(d[1]);
  }
  return names;
}

function hlSql(code) {
  const names = decisionNames(code);
  const span = (cls, t) => `<span class="${cls}">${escH(t)}</span>`;
  let out = "";
  for (const [, com, str, num, ident, paren, other] of code.matchAll(TOKEN)) {
    if (com) out += span("tk-c", com);
    else if (str) out += span("tk-s", str);
    else if (num) out += span("tk-n", num);
    else if (ident) {
      if (names.has(ident)) out += span("tk-v", ident);
      else if (SCOPE.has(ident) || DECIDE.has(ident)) out += span("tk-d", ident);
      else if (TYPES.has(ident)) out += span("tk-t", ident);
      else if (ident === ident.toUpperCase() && KEYWORDS.has(ident)) out += span("tk-k", ident);
      else if (paren && FUNCS.has(ident.toUpperCase())) out += span("tk-f", ident);
      else out += escH(ident);
    } else out += escH(other);
  }
  return out;
}

// ---------------------------------------------------------------- the engine
const engine = {
  worker: null,
  failed: false,
  ready: false,
  seq: 0,
  pending: new Map(), // the runs sent to the worker, by id: each one's answer and its progress line
  start() {
    this.ready = false;
    try {
      this.worker = new Worker(new URL("worker.js", import.meta.url), { type: "module" });
    } catch {
      return this.fail();
    }
    this.worker.onmessage = ({ data: m }) => {
      if (m.type === "failed") this.fail();
      else if (m.type === "ready") { this.ready = true; this.tell("Running…"); }
      else if (m.type === "progress") {
        const mb = (n) => (n / 1e6).toFixed(1);
        this.tell(m.total && m.loaded >= m.total ? "Starting DeciDB…"
          : `Downloading DeciDB, ${mb(m.loaded)}${m.total ? ` of ${mb(m.total)}` : ""} MB`);
      } else this.settle(m.id, m);
    };
    this.worker.onerror = () => this.fail();
  },
  tell(text) { for (const p of this.pending.values()) p.progress(text); },
  settle(id, r) {
    const p = this.pending.get(id);
    this.pending.delete(id);
    p?.done(r);
  },
  end(r) {
    this.worker?.terminate();
    this.worker = null;
    for (const id of [...this.pending.keys()]) this.settle(id, r);
  },
  fail() { this.failed = true; this.end({ failed: true }); },
  // a running query cannot be interrupted, so stopping ends the worker; the next run starts a new one
  stop() { this.end({ ok: false, stopped: true }); },
  run(setup, sql, progress) {
    if (this.failed) return Promise.resolve({ failed: true });
    return new Promise((done) => {
      const id = ++this.seq;
      this.pending.set(id, { done, progress });
      if (!this.worker) this.start();
      progress(this.ready ? "Running…" : "Downloading DeciDB…");
      this.worker?.postMessage({ id, setup, sql });
    });
  },
};

// ---------------------------------------------------------------- results
const NUMERIC = /INT|DOUBLE|FLOAT|DECIMAL|REAL|NUMERIC/;
const truthy = (v) => v !== null && v !== "false" && (Number.isNaN(Number(v)) || Number(v) !== 0);
const outputHead = (left, right) => `<div class="output__head"><span>${left}</span><span>${right}</span></div>`;

// what answered a DECIDE query: a rule (no solver) or the solver; nothing for any other statement
const pathWords = (rule) => (rule ? "no solver needed" : rule === "" ? "solved with HiGHS" : "");

function resultTable(r, dec, mark) {
  const cols = r.columns;
  const on = cols.indexOf(mark);
  const num = r.types.map((t) => NUMERIC.test(t));
  const shown = r.rows.slice(0, 40);
  const cls = (...names) => { const c = names.filter(Boolean).join(" "); return c ? ` class="${c}"` : ""; };
  const head = cols.map((c, i) => `<th scope="col"${cls(num[i] && "num", dec.has(c) && "dec")}>${escH(c)}</th>`).join("");
  const body = shown
    .map((row) => `<tr${cls(on >= 0 && truthy(row[on]) && "on")}>` + row
      .map((v, i) => `<td${cls(num[i] && "num", v === null && "null", dec.has(cols[i]) && "dec")}>${v === null ? "NULL" : escH(v)}</td>`)
      .join("") + "</tr>")
    .join("");
  const n = r.rows.length;
  const right = [
    n > shown.length ? `the first ${shown.length} of ${fmtInt(n)} rows` : `${n} row${n === 1 ? "" : "s"}`,
    fmtMs(r.ms),
    pathWords(r.rule),
  ].filter(Boolean).join(" · ");
  return `<div class="output">${outputHead("Result", right)}<div class="output__scroll"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div></div>`;
}

const errorBox = (message, status) => `<div class="output output--error">${outputHead("Error", status)}<pre>${escH(message)}</pre></div>`;

function errorStatus(message) {
  if (/infeasible/i.test(message)) return "no answer exists";
  if (/unbounded/i.test(message)) return "no best answer";
  if (/time limit/i.test(message)) return "out of time";
  return "refused";
}

// ---------------------------------------------------------------- DIAGNOSE
const diagnosed = (sql) => `DIAGNOSE\n${sql}`;

// the query a statement diagnoses, on its own again: after a leading DIAGNOSE, or inside FROM (DIAGNOSE ...). null when
// the statement diagnoses nothing.
function diagnosedQuery(sql) {
  const m = sql.match(/^\s*(SELECT\b[^()]*\bFROM\s*\(\s*)?DIAGNOSE\b\s*([\s\S]*)$/i);
  if (!m) return null;
  if (!m[1]) return m[2];
  const [first, ...rest] = m[2].slice(0, m[2].lastIndexOf(")")).trimEnd().split("\n");
  const indent = Math.min(...rest.filter((l) => l.trim()).map((l) => l.search(/\S/)));
  return [first, ...rest.map((l) => l.slice(indent))].join("\n") + ";";
}

// ---------------------------------------------------------------- a runnable query
class Query {
  constructor(el) {
    this.el = el;
    this.setup = data.setups[el.dataset.setup];
    this.dec = el.dataset.dec.split(",");
    this.ta = $("textarea", el);
    this.code = $(".live__edit pre code", el);
    this.runBtn = $(".live__run", el);
    this.resetBtn = $(".live__reset", el);
    this.status = $(".live__status", el);
    this.out = $(".live__out", el);
    this.original = this.ta.value;
    this.recorded = this.out.innerHTML;
    this.ta.addEventListener("input", () => this.changed());
    this.ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); this.run(); }
    });
    this.runBtn.addEventListener("click", () => (this.running ? engine.stop() : this.run()));
    this.resetBtn.addEventListener("click", () => this.reset());
    this.runBtn.hidden = false;
    this.reset();
  }
  // the query as first written, over its rows with a "?" in every column DeciDB decides
  reset() {
    this.ta.value = this.original;
    this.out.innerHTML = this.recorded;
    const heads = $$("th", this.out).map((th) => this.dec.includes(th.textContent));
    for (const tr of $$("tbody tr", this.out)) {
      tr.classList.remove("on");
      [...tr.cells].forEach((td, i) => { if (heads[i]) { td.textContent = "?"; td.classList.remove("null"); td.classList.add("ask"); } });
    }
    $(".output__head > :last-child", this.out).textContent = "Run the query to see the solution";
    this.el.classList.add("is-set");
    this.shown = undefined;
    this.changed();
  }
  changed() {
    const code = this.ta.value;
    this.code.innerHTML = hlSql(code) + "\n";
    this.ta.rows = code.split("\n").length;
    this.resetBtn.hidden = code === this.original && this.shown === undefined;
    // a result under a query that has since changed fades until Run runs the new query
    const stale = code.trim() !== (this.shown ?? this.original.trim());
    this.el.classList.toggle("is-stale", stale);
    const summary = $(".live__summary", this.out);
    if (summary) summary.hidden = stale;
    if (!this.running) this.status.textContent = stale ? "Run again to update the result" : "";
  }
  async run() {
    const sql = this.ta.value.trim();
    if (this.running || !sql) return;
    this.running = true;
    this.el.classList.add("is-running");
    this.runBtn.disabled = true;
    const stoppable = setTimeout(() => { this.runBtn.disabled = false; this.runBtn.textContent = "Stop"; }, 1500);
    const r = await engine.run(this.setup, sql, (text) => { this.status.textContent = text; });
    clearTimeout(stoppable);
    this.running = false;
    this.el.classList.remove("is-running");
    this.runBtn.disabled = false;
    this.runBtn.textContent = "Run";
    this.show(r, sql);
    this.shown = sql;
    this.changed();
  }
  show(r, sql) {
    if (r.failed) {
      const edited = sql !== this.original.trim() ? " It is the result of the query as first written." : "";
      this.out.innerHTML = this.recorded
        + `<p class="live__note">This browser could not start DeciDB, so this is the result the site recorded when it was built.${edited}</p>`;
    } else if (r.stopped) {
      this.out.innerHTML = errorBox("You stopped the query.", "stopped");
    } else if (!r.ok) {
      const fix = /infeasible|unbounded/i.test(r.error) && !/\bDIAGNOSE\b/i.test(sql)
        ? `<div class="live__fix"><button class="pill" type="button" data-diagnose>Run it with DIAGNOSE</button></div>` : "";
      this.out.innerHTML = errorBox(r.error, errorStatus(r.error)) + fix;
      $("[data-diagnose]", this.out)?.addEventListener("click", () => this.put(diagnosed(sql)));
    } else if (r.columns[0] === "explain_key") {
      const plan = r.rows.map((row) => row[1]).join("\n");
      this.out.innerHTML = `<div class="output">${outputHead("Plan", fmtMs(r.ms))}<pre class="live__plan">${escH(plan)}</pre></div>`;
    } else {
      const dec = new Set([...decisionNames(sql), ...this.dec]);
      this.out.innerHTML = resultTable(r, dec, this.el.dataset.on) + this.suggestions(r, sql);
      // Edits can change the meaning of the roster columns.
      if (this.el.closest(".demo") && sql === this.original.trim()) {
        const cost = r.columns.indexOf("cost"), works = r.columns.indexOf("works");
        const chosen = r.rows.filter(row => truthy(row[works]));
        const total = chosen.reduce((sum, row) => sum + Number(row[cost]), 0);
        const summary = document.createElement("div");
        summary.className = "live__summary";
        summary.textContent = chosen.length + " shifts covered · Minimum total cost " + fmtInt(total);
        this.out.append(summary);
      }
      const apply = $("[data-fixed]", this.out);
      apply?.addEventListener("click", () => this.put(apply.dataset.fixed));
    }
  }
  put(sql) {
    this.ta.value = sql;
    this.changed();
    this.run();
  }
  // under a DIAGNOSE result, one button that makes every edit it lists and runs the query: the edits work together, so
  // there is no button unless each can be pasted in
  suggestions(r, sql) {
    const [clause, repair, applies] = ["clause", "repair", "applies_to"].map((c) => r.columns.indexOf(c));
    const query = diagnosedQuery(sql);
    if (clause < 0 || repair < 0 || applies < 0 || !query) return "";
    const edits = r.rows.filter((row) => row[clause]);
    const fixed = edits.reduce((text, row) => (text && row[applies] === "all" ? this.edit(text, row[clause], row[repair]) : null), query);
    if (!edits.length || !fixed) return "";
    const items = edits.map((row) => `<li><code>${hlSql(row[clause])}</code><span aria-hidden="true">→</span><code>${hlSql(row[repair])}</code></li>`);
    return `<div class="live__fix"><p>DIAGNOSE suggests</p><ul>${items.join("")}</ul>`
      + `<button class="pill" type="button" data-fixed="${escH(fixed)}">Apply and run</button></div>`;
  }
  // a query with one clause repaired, or null when the repair is not one to paste in: the rule has to go, the clause is
  // not in the text as DIAGNOSE quotes it, or the reader must still choose a number (<cap>)
  edit(text, from, to) {
    const loose = new RegExp(from.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s*"));
    return !to || /<\w+>/.test(to) || !loose.test(text) ? null : text.replace(loose, () => to);
  }
}

for (const el of $$(".live")) new Query(el);
