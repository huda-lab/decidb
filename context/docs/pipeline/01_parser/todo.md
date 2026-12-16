# Stage 01 — Parser: open work

Open work in the DECIDE grammar and the text it keeps. Finished work is in [done.md](done.md). How to work and the
checks: [`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in these
todo files.

## SYN-1 — Remove the parenthesised type

- **Problem.** `x BOOL` is the language's spelling (owner). 1.1.0 also accepts `x(BOOL)` for queries written for 1.0, so
  the grammar has two forms of one thing.
- **Change.** Take the `x(TYPE)` alternative out of `third_party/libpg_query/grammar/statements/select.y`. The test
  suite (about 3,500 lines in 190 files) and the benchmark queries take the bare spelling by one script, in a commit
  of its own before the grammar changes, so a failure there is the script's.
- **Needs.** PAP-1 (`../../operations/todo.md`) and a published 1.1.0. It breaks 1.0 queries, so it ships in a release
  whose notes say so; the owner picks which.
- **Done when.** `x(BOOL)` is an ordinary syntax error, no file outside the release notes and the site's migration
  section writes it, and the goldens differ only where they quote a declaration:
  `./test/decide/run_tests.sh -n 2 -k "clause_order or declarations"`.
