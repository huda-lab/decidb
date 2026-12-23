# Operations — open work

Release 1.1.0, in three steps. How the workflows run is in [release_workflow.md](release_workflow.md). Pushing and
publishing are the owner's.

## 1. Finalise the website

- **Engine.** The one in `context/website/static/engine/` is version 1.0.1-dev1. `DECIDB_REF=HEAD DECIDB_VERSION=v1.1.0
  context/website/wasm/build.sh` builds the new one. Its first run downloads Emscripten, so ask the owner. A later
  change to the code means building it again.
- **Home page.** Azza presents it at CIDR (24 to 27 January 2027), so the owner and Azza agree on
  `context/website/pages/index.html`.
- **Done when.** `PRAGMA version` in the browser says 1.1.0; every runnable query succeeds there with the recorded
  objective; the repair of the `DIAGNOSE` example applies; links, 390 to 1920 pixels, the dark theme, the keyboard menu,
  Safari and Firefox are checked.

## 2. Run the release workflow

- **Before.** On the commit to release: the full gate and its modes, `build/release/test/unittest "[decidb]"` and
  `python3 scripts/check_portability.py`. The owner pushes that commit, because the workflow builds what is on GitHub.
- **Release notes.** `x BOOL` as the spelling to write, with `x(BOOL)` going in a later release; the other spellings of
  the paper; the five new problem classes; the `DIAGNOSE` columns and the settings by old and new name; the fixes since
  1.0.0.
- **Run.** The owner runs **DeciDB Release Build** with `v1.1.0`, which makes a draft, and **Python Wheels** with the
  target `testpypi`.
- **Done when.** Each of the three binaries solves a DECIDE query, and the wheel from TestPyPI runs Figure 1 of the
  paper as printed.

## 3. Publish

- **Order.** The owner publishes the draft, which sends the wheels to PyPI, and then runs **Deploy Website** with
  `v1.1.0`, which builds the site with that release.
- **Done when.** `pip install decidb` gives 1.1.0 and https://decidb.com/ shows the new pages.
