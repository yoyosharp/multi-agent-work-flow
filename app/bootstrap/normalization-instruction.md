# v7 history normalization instruction — v7.0.5

This instruction is shipped with the v7 workflow application (version
7.0.5) and is updated with the app version, so it always matches the
current importer's expected dialect. The `migrate` command serves it into
the project when the data is not normalized yet.

An agent executes this instruction — never a script. The best case is the
`/helper` (the user's hands on the machine); if the helper is not
available, the user finds another agent to do it.

## Task

Normalize a copy of the project's `.history/` into the v7 importer's
dialect, in a different folder. Read-only on the source — never modify
the source history or the live tree.

Source: {{SOURCE_HISTORY_DIR}}
Output: {{NORMALIZED_HISTORY_DIR}}

(The `migrate` command fills in the two paths above when it serves this
instruction. If you were given this instruction by hand, ask the user for
the source and output folders first.)

## The importer's input contract

The importer reads two dialects. The REAL dialect (the live history) is
primary; the OLD dialect (below) is still accepted. Normalize into the OLD
shapes — they are the canonical normalized form, and the importer still
reads them. Anything the importer cannot parse is skipped and listed in
the receipt (fail-closed); the operator resolves skipped items by hand.

Write exactly these shapes:

- TASK_LIST.md: headings `### <date>-<slug> — <STATUS>` (bare status,
  no annotation). Body: `Goal: <one line>` (required — take it from
  `- **Desc**:`, or `- **Scope**:` for recent entries).
  `Task type: fix` / `Parent task: <slug>` / `Finding: <Fn>` for bugfix
  tasks; `Review order: <quoted order>` for snippet-review tasks;
  `Gate: <gate> <verdict>` for human-decision gates already decided.
- Per-task worklog.md: `[<date> <time>] <agent>: <phase> — <entry>`,
  one per entry; phase from the workers-table Phase column or the
  entry's content. The last phase marker is the task's current phase.
  Fuzzy times (`~18:0x`, `17:1x`): use the closest readable time and
  note it in the report.
- Per-task workers.md: `DECLARED <phase> <worker-id> tokens: <t1>, <t2>`
  — one per claim row from the pipe-table ledger (Phase column, worker
  id, resource tokens).
- Per-task qa.md: `Q<n>: <question>` / `A<n>: <answer>` rows, in order.
  `Manual-test decision: CAMPAIGN` or `WAIVE` if the task has one.
- Per-task review.md: `PASS <phase>` / `FAIL <phase>` verdict lines,
  then `F<n>: <text> — <verdict>` finding lines. `### Pass complete`
  becomes `PASS <phase>` for the review phase.
- Per-task manual-testing.md: `Verdict: PASS|FAIL|WAIVED` (from the
  verdict table; if mixed, use the majority and note it).
- Per-task commits.md: DO NOT create it. Commits are not imported (user
  decision 2026-12-09) — commit lists are not state; they live in the
  backup and the prose, and the importer ignores a `commits.md` file.
  Leave the SHAs in the prose where they are.
- Top-level inbox.md: consolidate the per-task inbox.md files into
  one file, one line per entry:
  `<STATUS> <sender> <recipient> <type> <task-slug> | <body>`.
  Status: CONSUMED if read/acked, RELEASED if acted on, HELD only if
  it clearly awaits a human decision; if unsure, RELEASED. Keep
  SHUTDOWN markers as their own lines.
- Top-level _runner-notices.md: one line per notice head:
  `NOTICE <role> <type> <task-slug> | <body>`, with the head's
  continuation lines (`==` blocks, sha evidence, row echoes) folded
  into the body as plain text.
- Artifact files (brief-impl.md, plan.md, brief-review.md, etc.): copy
  them unchanged into the matching task dir.

Rules: copy content verbatim where possible — do not paraphrase. If a
form, phase, or verdict cannot be determined, leave that item out and
list it in the report (fail-closed, do not guess). Write a
`normalization-report.md` in the output folder listing what was
normalized, what was skipped/unresolved, and every judgment call you
made. When done, report the output path and the counts (tasks
normalized, tasks skipped, lines per file).

## Why two paths

The importer also reads the real dialect directly (the code fix), so the
normalized copy is a cross-check: the two imports can be compared against
each other — the normalized copy is a cross-check for the fixed importer,
and vice versa. Read the `normalization-report.md` before importing: the
agent's judgment calls are listed there, and they become the canonical
record for the normalized copy.

## Pre-v7 leftovers in the project repo — remove them

Migration is not done when the import lands. The project repo still
carries the v6 surface, and any agent that finds it can boot through
the legacy path (v6 docs, v6 boot scripts, v6 locks) and fight the v7
guard — this happened live on 2026-12-17. Removing the leftovers is
part of the migration, and it is your job as the migrating agent.

Order matters: **inventory first, remove after the import verifies,
before the first v7 boot.** Until the import verifies, the source tree
is read-only (normalization reads it). Report the inventory in your
normalization report; report the removal when done.

Remove (move to `.v6-attic/` in the repo root — out of the active
surface, recoverable until v7 is proven stable; permanent deletion is
the human's call):

- `.claude/skills/` — v6 workflow skills
- `.claude/commands/` extras beyond the v7 declare set
  (`control-plane.md`, `worker.md`, `grill.md`, `helper.md`, `shutdown.md`)
- `.codex/commands/` extras beyond the v7 declare set
  (`control-plane.md`, `worker.md`, `grill.md`, `helper.md`, `shutdown.md`)
- `.claude/plane.lock` and `.history/plane.lock`
- `.claude/` settings `.bak` files
- `docs/workflow/**` — v6 workflow docs
- `.history/_bin/{linux,mac,windows}/` — v6 scripts
- `.workflow/` when it is a nested v6 template clone (has its own
  `.git`); the v7 static files under `.workflow/` stay
- `.agents/skills/` v6 set (Codex surface: `shutdown`, `worker`,
  `helper`, `grill`, `requirements-grill`, `workflow-init`, …) —
  remove or rewrite each to point at the v7 boot instruction
- watcher crontab entries / Task Scheduler poll tasks from the v6 era

Flag for human edit, do not rewrite yourself: v6 pointer sections in
`CLAUDE.md` / `AGENTS.md` (they must point at
`.workflow/boot-instruction.md` and forbid legacy v6 scripts/docs).

Keep: `.history/` task dirs (the state record), `.worktree/`,
`0.scratch/`, project code, and every v7 static file the app installed.

`workflow-app init` and `migrate` print a warning naming the markers
they detect in the repo. A clean migration ends with no warning.
