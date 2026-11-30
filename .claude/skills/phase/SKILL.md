---
name: phase
description: Run one phase of the work queue (context/docs/todo.md) in parallel - collect the owner's decisions up front, launch one agent per lane in its own git worktree, relay each agent's design questions to the owner, review and gate each lane, then combine the lanes onto the main branch one at a time with the owner's approval. Use when the user says /phase, "next phase", or wants several queue batches worked in parallel.
---

# /phase — parallel lanes, one combine

You are the orchestrator, in the main tree. Each lane of the phase is one agent working one queue batch (F1, F2, ...)
start to finish. A worktree exists only to keep lanes that run at the same time apart: a phase of two or more lanes
gives each its own worktree; a phase of one lane runs on the branch in the main tree, with no worktree, no lane
branch and no rebase. You collect decisions first, relay questions while lanes run, gate each
lane, and combine. `/orchestrate` is the one-lane form of this skill; its ground rules hold here except where this
skill says otherwise (worktrees, lane branches, commits at combine).

## Arguments

- *(empty)*: plan the next phase from the queue's lane line and show it to the owner.
- a list of batches (`F1 F2 F6 F7`): plan that phase.
- `status`: one line per running lane (working, waiting on the owner, ready for review, landed).
- `combine`: start step 6 for the lanes that are ready.

## 0. Plan the phase

Read `context/docs/todo.md` in full: the lane line at the top says which batches may run side by side, and each batch
line says what it needs. A phase is a set of batches whose needs are met and which the lane line allows together (for
example F4 never beside F2 or F5; F9 alone). Show the owner the phase: the batches, their tasks in order, and what is
left for later phases.

## 1. Decisions first

Every owner decision the phase's tasks need is asked before any lane starts: the queue's "Owner decisions" group
lists them per batch, and each task's own `todo.md` entry holds the options and the recommendation. Explain each in
plain language with your recommendation (owner rules: no option menus, mechanism first). Ask them all in one sitting.
Record each answer in the task's own doc as a dated **Ruling (owner, date).** line; drop it from the decisions group.

Tasks whose doc asks for an architect review get one now: run the read-only `decidb-architect` reviews in parallel,
bring any open choice to the owner, and write the reviewed design into the task.

## 2. Briefs

One brief per lane, in the `/orchestrate` shape (Outcome, Owner decisions already made, Stop and report, Constraints,
Exit gate, Records), covering the lane's tasks in queue order. Copy each task's text and ruling into the brief. Show
all the briefs together and wait for approval.

Add this block to every brief, verbatim:

```
Lane rules:
- You work in your own git worktree. It is created from origin's default branch (master), not from the phase's base,
  so before anything else: check that `git status` is clean and that your branch has no commits of its own, then run
  `git reset --hard <PHASE_BASE>`, then `bash .claude/skills/phase/setup_worktree.sh` from the worktree root. If the
  check fails, stop and report. Every path you edit is inside this worktree; never edit the main tree.
- Your job is this brief. Fix another problem only when it blocks your job or your job cannot be done well without
  it; say so under FIXED ALONG THE WAY. Any other problem you notice: do not fix it, list it under FILED (what, where,
  how to reproduce) and the orchestrator files it.
- Any design choice the brief does not settle: stop and report it under DECISIONS HIT with the options and your
  recommendation. The orchestrator asks the owner and resumes you.
- A test the lane adds follows context/docs/testing/recipes.md for what it adds.
- Build with `CMAKE_BUILD_PARALLEL_LEVEL=3 make release` (other lanes build at the same time). Run only the focused
  tests each task's **Done when** names, once per task before its commit, not after every edit; never widen the
  pattern. Settle evidence by reading the code first (no caller, the case that already reaches the branch); run a
  focused test for evidence only when reading cannot settle it. Never run `make decide-test`,
  `run_direct_matrix.sh` or any full suite, whatever another doc says: the orchestrator runs one full gate for the
  whole phase after combining.
- Do not edit docs (todo.md, done.md, bugs.md, ...). Do not edit context/docs/todo.md under any circumstances.
- Commit on your worktree branch when a task is done: subject prefixed `decide:`, no trailer, never push.

Final report, at most 30 lines, these headings:
FILES / BEHAVIOR / DECISIONS HIT / TESTS / FIXED ALONG THE WAY / FILED / SKIPPED / DOUBTS
```

Then the `/orchestrate` working rules block (oracles, never loosen a test, zsh, ranged formatting), minus "Do not
commit".

## 3. Launch

Record the phase base: the main tree's `HEAD` commit, with every doc and ruling from steps 1–2 committed first. Put
it in each brief in place of `<PHASE_BASE>`.

**One lane:** one `Agent` call, `subagent_type: "general-purpose"`, `model: "sonnet"`, no `isolation`. It works and
commits on the branch in the main tree; drop the worktree line of the lane rules and the `<PHASE_BASE>` reset. In
step 6, skip the stacking and the worktree cleanup.

**Two or more lanes:** one `Agent` call per lane, in one message: `subagent_type: "general-purpose"`,
`model: "sonnet"`, `isolation: "worktree"`. The tool creates each worktree at `.claude/worktrees/agent-<id>` inside the repository, on a
branch `worktree-agent-<id>`, starting from origin's default branch; the lane resets it to the phase base itself
(lane rules). `.gitignore` ignores `.claude/worktrees/`. Then `git worktree list`: every lane
worktree must sit there. The owner forbids hand-made folders beside the repo; if a worktree landed
anywhere else, stop the lanes and ask. Never create a worktree or branch by hand. Tell the owner which lanes are
running, then end the turn.

Before the first phase on a machine: `ccache` must be installed (`brew install ccache` or `apt install ccache`); the setup script points it at
the shared base directory so lanes reuse each other's objects. A cold build per worktree is about 3.4 GB on disk.

## 4. While lanes run

- A lane that stops with DECISIONS HIT: explain the choice to the owner in plain language with the agent's
  recommendation and your own, ask, and send the answer back with SendMessage to that lane. Other lanes keep going.
- Batch questions that arrive close together into one message to the owner.
- Never answer a design question yourself.

## 5. Review each lane

When a lane reports done, review it as `/orchestrate` step 4 does, against its worktree: `git -C <wt> diff` from the
phase's base commit, the brief, the layer that owns the behavior. Do not run a full suite per lane: read its focused
test results, and rerun a focused test only where the diff gives a reason to doubt them. Fixes go back to the same
lane by SendMessage. A lane is ready when its report and diff are reviewed.

## 6. Combine

Full suites run once per phase, here, on all lanes together (the owner's rule: full runs only at critical points).

1. Stack the lanes in queue order: rebase the first lane branch onto the main branch, each next one onto the one
   before, so history stays linear and each task keeps its commit. Resolve conflicts yourself when they are
   mechanical; when they are not, ask the lane agent (it has the context) or the owner.
2. Check out the top of the stack detached in the main tree, build, and run the phase's one full gate: `make
   decide-test` plus every area suite `.claude/CLAUDE.md` names for what any lane touched (when that is most of them,
   `test/decide/run_direct_matrix.sh` runs all five in about 3 minutes). A failure names its test file, which names
   its lane; confirm with that lane's focused tests, not another full run, and bring an interaction between lanes to
   the owner before fixing. After a fix, rerun only the suites that failed.
3. Golden diffs go to the owner before any regeneration.
4. Per lane, in queue order: write its docs (done.md, task deletions, queue line deletions) as `/orchestrate` step 5
   does, as one docs commit on top of the stack; doc-only commits need no new test run.
5. File each lane's FILED items: each becomes a task in the owning nested `todo.md` with an id, and a queue line in
   the batch it belongs to (or a new batch). Only you edit the queue.
6. Ask the owner to approve each lane: its commits, its docs commit, its filed items. Land (fast-forward the main
   branch) only after a yes; a lane the owner turns down comes off the stack, and the gate reruns only if code is
   left that it did not cover.

After every lane has landed: remove the worktrees (`git worktree remove`) and their merged branches, report the phase
in plain language (what shipped, what was filed, what is next), and offer the next phase.
