#!/usr/bin/env python3
"""Build the DeciDB website into build/site.

    python3 context/website/build.py                      # from the repository root, after `make release`
    DECIDB_BIN=/path/to/decidb SITE_OUT=/tmp/site python3 context/website/build.py

  pages/       the pages, at their addresses: TOML between +++ lines (title, description, ...), then the page's HTML
  databases/   the tables the pages' queries read
  templates/   what every page shares: the frame, the header, the footer
  static/      copied as it is: styles, scripts, images, the paper, and the engine that runs queries in the browser
  generator/   how code is run, colored and shown; blocks.py lists the macros a page can use
  wasm/        how the browser engine is compiled
  redirects.toml  the addresses of pages that moved

Every SQL block marked with run= or check= is executed on the DeciDB binary, and the build fails if one errors, so no
query on the site is untested. A result table under a query is that run's own output.
"""

import json
import os
import re
import shutil
import sys
import tomllib
from datetime import date
from glob import glob

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from generator import blocks, decidb  # noqa: E402
from generator.blocks import FAILURES, code_block, expand  # noqa: E402
from generator.highlight import esc, highlight_inline, hl_sql  # noqa: E402

OUT = os.environ.get("SITE_OUT", os.path.join(decidb.REPO, "build", "site"))
# The install page downloads the release binaries and clones the source from here; no other page names it.
GITHUB = "https://github.com/huda-lab/decidb"
NO_SOLVER = '<span class="tag tag--direct">No solver needed</span>'


def read(*path):
    with open(os.path.join(HERE, *path)) as f:
        return f.read()


def load(name):
    """A page's settings (the TOML between its +++ lines) and its HTML."""
    _, settings, body = read("pages", name).split("+++\n", 2)
    return tomllib.loads(settings), body


def render(text, **values):
    """Text with each {{name}} replaced; a name no one gives is an error."""
    return re.sub(r"\{\{([\w:]+)\}\}", lambda m: values[m.group(1)], text)


PAGE, HEADER, FOOTER = (read("templates", name) for name in ("page.html", "header.html", "footer.html"))
ARROW = read("templates", "arrow.svg").strip()
INDEX, _ = load("examples.html")
EXAMPLES = {name: load(f"examples/{name}.html") for group in INDEX["groups"] for name in group["examples"]}
VALUES = {"GITHUB": GITHUB, "arrow": ARROW, "example_count": str(len(EXAMPLES))}


def block(body, kind):
    """The attributes and the text of an example's setup or query."""
    m = re.search(rf"<!--{kind}(.*?)-->(.*?)<!--/{kind}-->", body, re.S)
    return m.group(1), m.group(2).strip()


def load_databases():
    for path in glob(os.path.join(HERE, "databases", "*.sql")):
        name = os.path.basename(path).removesuffix(".sql")
        if name.endswith(".template"):
            blocks.TEMPLATES[name.removesuffix(".template")] = read(path)
        else:
            blocks.DATABASES[name] = re.sub(r"\A(--.*\n)+", "", read(path)).strip()  # a note on the tables is not shown
    for name, (_, body) in EXAMPLES.items():
        blocks.DATABASES[name] = block(body, "setup")[1]


# ---------------------------------------------------------------- the frame


def page_head(title, lead, above="", below=""):
    """The opening of every reading page: where it is, its name and one line, so the reading starts on the first
    screen."""
    return f'<header class="page-head"><div class="wrap">{above}<h1>{title}</h1><p>{lead}</p>{below}</div></header>'


def write_page(name, title, description, main, body_class="doc-body"):
    """A page in the site's frame. Its short code in running text takes the code blocks' colors here, once for every
    page; no line ends in a space."""
    root = "../" * name.count("/")
    places = {"docs": name.startswith("docs/"), "examples": name == "examples.html", "about": name == "about.html"}
    if name.startswith("examples/"):
        places["examples"] = True
    values = {
        **VALUES,
        **{f"at:{place}": ' aria-current="page"' if here else "" for place, here in places.items()},
        "root": root,
        "year": str(date.today().year),
    }
    text = render(
        PAGE,
        title=esc(title),
        description=esc(description),
        root=root,
        body_class=body_class,
        header=render(HEADER, **values).strip(),
        main=main,
        footer=render(FOOTER, **values).strip(),
        run_data=blocks.run_data(root),
    )
    write(name, highlight_inline(text))


def write(name, text):
    path = os.path.join(OUT, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("\n".join(line.rstrip() for line in text.split("\n")))


# ---------------------------------------------------------------- the kinds of page


def home_page():
    settings, body = load("index.html")
    main = f'<div class="bands">{render(expand(body, "index.html"), **VALUES)}</div>'
    write_page("index.html", settings["title"], settings["description"], main, "home")


def reading_page(name, tabs=""):
    """A page with a menu of its sections beside it."""
    settings, body = load(name)
    body = render(expand(body, name), **VALUES)
    main = (
        f'\n{page_head(settings["heading"], settings["lead"], below=tabs)}<div class="container"><div class="doc-layout">'
        f'{menu(name, settings["menu"], body)}<article class="prose">\n{body}</article></div></div>\n'
    )
    write_page(name, settings["title"], settings["description"], main)


def menu(name, groups, body):
    places = [body.find(f'id="{section}"') for sections in groups.values() for section in sections]
    if -1 in places or places != sorted(places):
        FAILURES.append(f"{name}: the menu must name sections of the page, in the page's order")
    lists = []
    for title, sections in groups.items():
        links = "".join(f'<li><a href="#{section}">{esc(words)}</a></li>' for section, words in sections.items())
        lists.append(f'<p class="toc__group">{esc(title)}</p><ul>{links}</ul>')
    return (
        f'<aside class="toc"><details class="toc__list" open><summary>On this page</summary>'
        f'<nav aria-label="On this page">{"".join(lists)}</nav></details></aside>'
    )


def documentation_pages():
    """The two documentation pages, each with both as tabs on the foot of its head."""
    names = {"docs/sql-users.html": "For SQL users", "docs/developers.html": "For developers"}
    for name in names:
        links = "".join(
            f'<a href="../{href}"{' aria-current="page"' if href == name else ""}>{words}</a>'
            for href, words in names.items()
        )
        reading_page(name, f'<nav class="doc-tabs" aria-label="Documentation">{links}</nav>')


def examples_page():
    """The list of examples: a row each, in groups, with buttons that filter it (static/assets/js/site.js)."""
    groups = []
    for i, group in enumerate(INDEX["groups"]):
        rows = []
        for name in group["examples"]:
            settings, body = EXAMPLES[name]
            how = NO_SOLVER if blocks.attr(block(body, "query")[0], "direct") else ""
            rows.append(
                f'<li data-tags="{" ".join(settings["filters"])}"><div class="ex-row">'
                f'<a class="ex-row__title" href="examples/{name}.html">{esc(settings["title"])}</a>'
                f'<span class="ex-row__sum">{settings["summary"]}</span>'
                f'<code class="ex-row__code">{hl_sql(settings["snippet"])}</code><span class="ex-row__how">{how}</span></div></li>'
            )
        groups.append(
            f'<section class="ex-group" aria-labelledby="g-{i}"><h2 id="g-{i}">{esc(group["title"])}</h2>'
            f'<p>{group["text"]}</p><ul class="ex-list">{"".join(rows)}</ul></section>'
        )
    buttons = "".join(
        f'<button class="filter" type="button" data-filter="{key}" aria-pressed="{str(key == "all").lower()}">{esc(words)}</button>'
        for key, words in {"all": "All", **INDEX["filters"]}.items()
    )
    main = (
        f'\n{page_head(INDEX["heading"], render(INDEX["lead"], **VALUES))}'
        f'<div class="container ex-index"><div class="filters" role="group" aria-label="Show examples that use" hidden>'
        f'{buttons}</div>{"".join(groups)}</div>\n'
    )
    write_page("examples.html", INDEX["title"], INDEX["description"], main)


def crumbs(root, *steps):
    """The breadcrumb of the examples: Home, then each step."""
    trail = [f'<a href="{root}index.html">Home</a>', *steps]
    return f'<nav class="crumbs" aria-label="Breadcrumb">{"<span aria-hidden=\"true\">/</span>".join(trail)}</nav>'


def example_pages():
    groups = {name: group["title"] for group in INDEX["groups"] for name in group["examples"]}
    names = list(EXAMPLES)
    for before, name, after in zip([None] + names, names, names[1:] + [None]):
        example_page(name, groups[name], before, after)


def example_page(name, group, before, after):
    """An example: its page's own text, its setup and query shown and run, and beside it what it shows."""
    settings, body = EXAMPLES[name]
    file = f"examples/{name}.html"
    attrs, query = block(body, "query")
    setup = blocks.DATABASES[name]
    rule = decidb.direct_rule(setup, query)
    if rule != blocks.attr(attrs, "direct"):
        FAILURES.append(f"{file}: expected direct solve {blocks.attr(attrs, 'direct')}, got {rule}")
    solver_line = (
        'DeciDB answers this query <a href="../docs/sql-users.html#no-solver">without a solver</a>.'
        if rule
        else 'This query goes to <a href="../docs/sql-users.html#solvers">a solver</a>: Gurobi if it is installed, '
        "otherwise HiGHS, which is included."
    )
    body = re.sub(r"<!--setup-->.*?<!--/setup-->", lambda _: code_block(setup, "sql", "Setup SQL", "ok"), body, flags=re.S)
    body = re.sub(
        r"<!--query.*?<!--/query-->",
        lambda _: f'<!--sql run="{name}" title="Editable SQL"{attrs}-->{query}<!--/sql-->'
        f'<p class="solver-line">{solver_line}</p>',
        body,
        flags=re.S,
    )
    above = crumbs("../", '<a href="../examples.html">Examples</a>', esc(group))
    tags = f'<div class="page-head__tags">{NO_SOLVER}</div>' if rule else ""
    pager = "".join(
        (
            f'<a{" class=\"pager__next\"" if words == "Next" else ""} href="{other}.html"><small>{words}</small>'
            f'{esc(EXAMPLES[other][0]["title"])}</a>'
            if other
            else "<span></span>"
        )
        for words, other in (("Previous", before), ("Next", after))
    )
    main = f"""
{page_head(esc(settings["title"]), settings["summary"], above, tags)}
<div class="container">
  <div class="doc-layout doc-layout--example">
    <article class="prose">
{expand(body, file)}
      <nav class="pager" aria-label="More examples">{pager}</nav>
    </article>
    <aside class="side">
      <h2 class="side__title">This example shows</h2>
      <ul class="side__list">{"".join(f"<li>{esc(t)}</li>" for t in settings["shows"])}</ul>
      <h2 class="side__title">Run it on your machine</h2>
      <p>Paste the setup, then the query, into the <code>decidb</code> shell.</p>
      <p><a class="link" href="../getting-started.html#install">Install DeciDB</a></p>
    </aside>
  </div>
</div>
"""
    write_page(file, f'{settings["title"]}: a DeciDB example', settings["description"], main)


def redirect_pages():
    """The old address of a page sends the reader on, an old section to the place that now holds it."""
    for old, page in tomllib.loads(read("redirects.toml")).items():
        to, title = page["to"], esc(page["title"])
        same = json.dumps(to) if "#" in to else f"{json.dumps(to)} + location.hash"
        jump = f"location.replace(({json.dumps(page.get('sections', {}))})[location.hash] || {same})"
        write(
            old,
            f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{title}</title>
<meta name="robots" content="noindex"><link rel="canonical" href="{to}">
<script>{jump}</script>
<meta http-equiv="refresh" content="0; url={to}"></head>
<body><p>This page moved to <a href="{to}">{title}</a>.</p></body></html>
""",
        )


def main():
    if "SITE_OUT" not in os.environ:
        shutil.rmtree(OUT, ignore_errors=True)  # its own folder: nothing of an earlier build stays
    shutil.copytree(os.path.join(HERE, "static"), OUT, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".DS_Store"))
    ok, output, error = decidb.run_sql("SELECT library_version FROM pragma_version();")
    if not ok:
        sys.exit(error)
    VALUES["version"] = esc(json.loads(output)[0]["library_version"])
    load_databases()
    home_page()
    reading_page("getting-started.html")
    documentation_pages()
    reading_page("about.html")
    examples_page()
    example_pages()
    redirect_pages()
    print(f"built {OUT}: ran {decidb.RUNS} queries on {decidb.BIN}")
    if FAILURES:
        sys.exit("\n - ".join([f"\n{len(FAILURES)} FAILURES:", *FAILURES]))


if __name__ == "__main__":
    main()
