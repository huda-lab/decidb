// DeciDB in a Web Worker: downloads the engine (decidb.wasm.gz), unpacks it and runs the page's queries one at a
// time, so a long solve never blocks the page. Each run opens a new in-memory database and loads the query's tables,
// as the site's build does, so one query's changes and settings never reach another. Built by
// context/website_src/wasm/build.sh.
import createDecidb from "./decidb.mjs";

async function load() {
  const res = await fetch(new URL("decidb.wasm.gz", import.meta.url));
  if (!res.ok || !res.body) throw new Error(`could not download the engine (HTTP ${res.status})`);
  const total = Number(res.headers.get("content-length")) || 0;
  const reader = res.body.getReader();
  const parts = [];
  let loaded = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    loaded += value.length;
    postMessage({ type: "progress", loaded, total });
  }
  // the bytes are gzip unless the server already unpacked them (a host that sends Content-Encoding: gzip)
  let blob = new Blob(parts);
  const head = new Uint8Array(await blob.slice(0, 2).arrayBuffer());
  if (head[0] === 0x1f && head[1] === 0x8b) {
    blob = await new Response(blob.stream().pipeThrough(new DecompressionStream("gzip"))).blob();
  }
  const bytes = await blob.arrayBuffer();
  const mod = await createDecidb({
    instantiateWasm(imports, done) {
      WebAssembly.instantiate(bytes, imports).then((r) => done(r.instance, r.module));
      return {};
    },
    print: () => {},
    printErr: () => {},
  });
  const open = () => {
    const r = JSON.parse(mod.UTF8ToString(mod._decidb_open()));
    if (!r.ok) throw new Error(r.error);
  };
  const query = (sql) => JSON.parse(mod.UTF8ToString(mod.ccall("decidb_query", "number", ["string"], [sql])));
  return { open, query };
}

// The rule EXPLAIN names, "" when the solver runs, or null when the question does not apply: it is asked only of a
// single DECIDE statement.
function ruleOf(query, sql) {
  const q = sql.trim().replace(/;\s*$/, "");
  if (!/\bDECIDE\b/i.test(q) || /\b(DIAGNOSE|EXPLAIN)\b/i.test(q) || q.includes(";")) return null;
  const r = query("EXPLAIN " + q);
  if (!r.ok) return null;
  const text = r.rows.flat().join("\n").replace(/[│┌┐└┘─┬┴├┤]/g, " ").replace(/\s+/g, " ");
  const m = text.match(/Direct solve rule: ([A-Z][A-Z0-9_]+)/);
  return m ? m[1] : "";
}

const engine = load();
engine.then(
  () => postMessage({ type: "ready" }),
  (err) => postMessage({ type: "failed", error: String((err && err.message) || err) })
);

onmessage = async (e) => {
  const { id, setup, sql } = e.data;
  let r;
  try {
    const { open, query } = await engine;
    open();
    const loaded = query(setup);
    if (!loaded.ok) throw new Error(loaded.error);
    const t = performance.now();
    r = query(sql);
    r.ms = performance.now() - t;
    if (r.ok) r.rule = ruleOf(query, sql);
  } catch (err) {
    r = { ok: false, error: String((err && err.message) || err) };
  }
  postMessage({ type: "result", id, ...r });
};
