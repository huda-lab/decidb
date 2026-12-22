# Pipeline — open architectural work

Changes that cross every stage. The rulings in force are in [`decisions.md`](decisions.md). How to work and the
checks: [`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any task in these todo
files.

## EXE-5 — Review the pipeline for steps and code to remove

- **Decision needed.** Which findings to act on. The review changes no code.
- **Problem.** The owner wants the pipeline simple, elegant, fast and of good quality before he leaves, and no list
  says what stands in the way. Two leads:
  - [`architecture.md`](architecture.md) § Execution is stop-and-go says each thread's descent reads rows as they
    arrive; one descent reads the buffer in `Finalize` ([`08_execution/done.md`](08_execution/done.md) §1a).
  - `lizard` puts the most complex functions at `DecideTree::Verify` (75), `CheckDecisionDomains` (53),
    `BuildElasticModel` (53), the `DecideDescent` constructor (39) and `GurobiSession::RunAndReadback` (37).
- **Change.** Follow one query through the eight stages, with a `decidb-architect` review of each stage's code. Look for
  data copied or converted between stages, a fact computed twice, a second path for one shape, a branch no query
  reaches, and a comment or doc that does not match the code. Each finding states what goes, the lines and time it
  saves, and its risk. Correct the docs that are wrong as part of this task.
- **Recommendation.** The owner picks from the list. Each pick becomes a task in the todo of the stage that owns it, one
  sitting each, and joins the queue before the tests are pinned.
- **Needs.** EXE-2 to EXE-4 and EXE-7, which change the code it reads.
- **Done when.** The owner has ruled on each finding, the picks are tasks in the queue, and `architecture.md` matches
  the code.
