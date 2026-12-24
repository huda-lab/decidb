# Operations — open work

Release 1.1.0, in three steps. How the workflows run is in [release_workflow.md](release_workflow.md). Pushing and
publishing are the owner's.

## 1. Finalise the website

- **Home page.** Azza presents it at CIDR (24 to 27 January 2027), so the owner and Azza agree on
  `context/website/pages/index.html`.
- **Engine.** `context/website/static/engine/` is 1.1.0, built from `b1be960067`. A later change to the code of DECIDE
  means building it again: `DECIDB_REF=HEAD DECIDB_VERSION=v1.1.0 context/website/wasm/build.sh`.

## 2. Run the release workflow

- **Before.** The owner pushes `master`, because the workflow builds what is on GitHub. The push starts the
  **Portability** workflow, whose Windows compile (25 minutes) has to pass first. A later change to the code means
  running the full gate and its modes, `build/release/test/unittest "[decidb]"` and
  `python3 scripts/check_portability.py` again.
- **Release notes.** `x BOOL` as the spelling to write, with `x(BOOL)` going in a later release; the other spellings of
  the paper; the five new problem classes; the `DIAGNOSE` columns and the settings by old and new name; the fixes since
  1.0.0.
- **Run.** The owner runs **DeciDB Release Build** with `v1.1.0`, which makes a draft, and **Python Wheels** with the
  target `testpypi`.
- **Done when.** Each of the three binaries solves a DECIDE query, and the wheel from TestPyPI runs Figure 1 of the
  paper as printed.

## 3. Publish

- **Order.** The owner publishes the draft, which sends the wheels to PyPI, then enables **Deploy Website** in the
  Actions tab, where it is switched off, and runs it with `v1.1.0`, which builds the site with that release.
- **Done when.** `pip install decidb` gives 1.1.0 and https://decidb.com/ shows the new pages.
