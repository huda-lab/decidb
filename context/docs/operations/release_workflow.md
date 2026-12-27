# GitHub Actions Release Workflow

`DeciDBRelease.yml` builds release CLI binaries for Linux, macOS, and Windows and creates a draft GitHub release. It is **manually triggered** (`workflow_dispatch`).

A separate workflow, `python-wheels.yml`, builds the Python wheels: it runs on `workflow_dispatch` (with a TestPyPI dry-run target) and auto-publishes to PyPI + attaches wheels to the release when the GitHub release is **published**. See `pip.md` for the package itself.

## Triggering

Actions tab → **DeciDB Release Build** → Run workflow:

| Input | Description | Default |
|-------|-------------|---------|
| `version` | Release version tag. Must be `vX.Y.Z` or `vX.Y.Z-N-gHASH` — `CMakeLists.txt` fails the build on anything else, including suffixes like `-beta` or `-rc1` | Required |
| `platforms` | Comma-separated: `linux`, `macos`, `windows` | `linux,macos,windows` |
| `create_release` | Whether to create a draft GitHub release | `true` |

## Job Structure

Three parallel platform builds (each gated on `platforms` containing its name) feed a final `create-release` job. A draft release is created only when all three platform jobs succeed, so its generated download table cannot advertise missing files. For a partial build, set `create_release=false`:

```
linux-x64 (ubuntu-latest)   macos-universal (macos-15)   windows-x64 (windows-2022)
            └───────────────────────┼───────────────────────┘
                                    ▼
                       create-release (ubuntu-latest)
```

Each platform job: checkout (full history) → setup Python 3.12 → build → verify (`decidb -c "PRAGMA platform;"`, `decidb --version`) → package → upload artifact (7-day retention).

**Only CLI executables are packaged** — library packages are intentionally skipped ("build from source if needed"):

| Platform | Artifacts |
|----------|-----------|
| Linux | `decidb_cli-linux-amd64.zip` |
| macOS | `decidb_cli-osx-universal.zip` |
| Windows | `decidb_cli-windows-amd64.zip` |

### Per-platform build notes

- **Linux** (`ubuntu-latest`): builds inside the `manylinux2014_x86_64` Docker image for glibc 2.17+ compatibility (CentOS 7+, Ubuntu 18.04+). Installs `perl-IPC-Cmd` for the OpenSSL build, then runs `make`.
- **macOS** (`macos-15`): installs Ninja, uses ccache, and builds a universal binary (`OSX_BUILD_UNIVERSAL=1`). The workflow verifies the result with `file build/release/decidb`.
- **Windows** (`windows-2022`): installs Ninja via choco, uses ccache, builds under MSVC vars (`vcvars64.bat`) with `cmake -G Ninja -B build/release -DCMAKE_BUILD_TYPE=Release -DDISABLE_UNITY=1` then `ninja -C build/release`. Output: `build/release/decidb.exe`.

### create-release job

Runs when `create_release` is set and all three platform jobs succeeded; downloads all artifacts, then creates the draft with the notes in `.github/release_notes/<version>.md`:

```bash
gh release create ${version} \
  --repo ... --target ${github.sha} \
  --title "DeciDB ${version}" --notes-file .github/release_notes/${version}.md \
  --draft artifacts/**/*.zip
```

- `--target ${{ github.sha }}` pins the tag to the **exact commit that was built**.
- The job explicitly grants `contents: write` to its `GITHUB_TOKEN` so draft
  creation does not depend on the repository's default workflow permissions.
- No `|| true`: if the tag/release already exists the job **fails loudly** rather than leaving a stale release in place.
- The release is a **draft** — review and publish manually. Publishing it triggers `python-wheels.yml` to push to PyPI and attach wheels.

## Before triggering a release

Write `.github/release_notes/<version>.md`, named exactly as the version typed into the workflow (`v1.1.0.md`), and push
it: the changes since the previous release and nothing else, since installing and learning DeciDB are on the website.
Without the file the last job fails.

Run `python3 scripts/check_portability.py`: Windows compiles only during a release
([portability.md](portability.md), which also covers the Windows resource file and its icon).

## The website

`context/website/` is the source of https://decidb.com; `build.py` there runs every query on its pages and writes the
site to `build/site`. **Deploy Website** (`deploy-website.yml`) does that on GitHub with the binary of a published
release and puts the result online. It is started by hand, with the release's version (`v1.1.0`), so a push never
changes the site and the site never describes a DeciDB no one can install.

The one built file in the source is the engine that runs queries in the browser, `static/engine/decidb.{mjs,wasm.gz}`.
`wasm/build.sh` compiles it, which takes Emscripten and far longer than the pages; rebuild and commit it for a release.

### Download links

`context/website/pages/getting-started.html` links straight at the binaries using
GitHub's floating-latest URL:

```
https://github.com/huda-lab/decidb/releases/latest/download/<asset-name>
```

GitHub serves these with `Content-Disposition: attachment`, so a click starts the
download without visiting the release page, and `latest/` resolves to the newest
**published** release — the links never need updating for a new version.

**The asset filenames are therefore a public contract.** Renaming
`decidb_cli-linux-amd64.zip` and friends in this workflow silently 404s the
website's download buttons. Change both together, or not at all. Draft releases
are not "latest", so the links keep serving the previous version until you
publish.

The site does not advertise the repository. These downloads and the `git clone` command under "Build from source" are
the only places that name it: no menu, footer, issue or source-file link does.

## Key Environment Variables

| Variable | Purpose |
|----------|---------|
| `OVERRIDE_GIT_DESCRIBE` | Sets the version string embedded in binaries (from the `version` input) |
| `GH_TOKEN` | GitHub token for creating releases |
| `OSX_BUILD_UNIVERSAL` | Enables universal binary build on macOS |
| `GEN=ninja` | Use Ninja instead of Make (Makefile option) |
| `CMAKE_BUILD_PARALLEL_LEVEL` | Number of parallel build jobs |

## How the Build System Works

The workflow's `make` runs the root Makefile's `release` target, equivalent to:

```bash
mkdir -p build/release && cd build/release
cmake -DCMAKE_BUILD_TYPE=Release ../..
cmake --build . --config Release
```

Build outputs:

| Platform | Executable | Libraries |
|----------|------------|-----------|
| Linux | `build/release/decidb` | `build/release/src/libduckdb.so`, `libduckdb_static.a` |
| macOS | `build/release/decidb` | `build/release/src/libduckdb.dylib` |
| Windows | `build/release/decidb.exe` | `build/release/src/duckdb.dll`, `duckdb.lib` |

**Note**: The executable is named `decidb`, but internal libraries retain `libduckdb` naming for DuckDB extension/API compatibility.

## Notes

- **Unsigned binaries**: releases are not code-signed (unlike upstream DuckDB); users see OS security warnings on first run.
- **System requirements**: Linux glibc 2.17+; macOS 11.0+; Windows 10+ with VC++ Redistributable 2019+.
