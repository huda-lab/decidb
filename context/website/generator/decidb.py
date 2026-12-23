"""The DeciDB binary the site is built with: it runs every query on the pages, and what it prints is what they show."""

import json
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
BIN = os.environ.get("DECIDB_BIN", os.path.join(REPO, "build", "release", "decidb"))
if not os.path.exists(BIN):
    sys.exit(f"no DeciDB binary at {BIN}: run `make release` or set DECIDB_BIN")
RUNS = 0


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


def plan_json(setup, query):
    """The operator tree of EXPLAIN (FORMAT JSON) for a query, or an empty list."""
    ok, out, _ = run_sql(setup + "\nEXPLAIN (FORMAT JSON) " + query.rstrip().rstrip(";") + ";", json_mode=False)
    try:
        return json.loads(out[out.index("[") : out.rindex("]") + 1]) if ok else []
    except ValueError:
        return []


def plan_node(nodes, wanted):
    """The first operator of a plan whose (name, extra_info) is wanted: its extra_info, or an empty dict."""
    for n in nodes:
        info = n.get("extra_info") or {}
        if isinstance(info, dict) and wanted(n.get("name"), info):
            return info
        got = plan_node(n.get("children", []), wanted)
        if got:
            return got
    return {}


def rewrite_fields(setup, query):
    """The direct-solve lines of a query's EXPLAIN, read from its JSON form so no value is cut by the plan box."""

    def direct(key):
        return key.startswith("Direct solve")

    info = plan_node(plan_json(setup, query), lambda _, info: any(map(direct, info)))
    return {k: " ".join(v) if isinstance(v, list) else str(v) for k, v in info.items() if direct(k)}


def direct_rule(setup, query):
    m = re.search(r"([A-Z0-9_]{4,})", rewrite_fields(setup, query).get("Direct solve rule", ""))
    return m.group(1) if m else None
