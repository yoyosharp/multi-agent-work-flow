# Polling and async input rules

Shared by the [worker](worker-instructions.md) and [control plane](control-plane-instructions.md). The [core spec](control-plane-pm.md) defines Q&A/review gates; the [parallel spec](parallel-agents.md) defines claims and timing constants.

## 1. Wake on change (general polling + durable notice file; clock situational)

**How:** The polling (`watcher`, every 3 min) is the general mechanism — always installed, on every platform and harness. On a non-empty diff it appends a notice to `.history/_runner-notices.md` and attempts the harness wake (`codex queue`). The clock is situational — the same cycle, only where a push wake is supported.

| Role | Invocation |
|---|---|
| Plane | `watcher.sh` via cron / Task Scheduler, every 3 min |
| Worker | `.history/_bin/<platform>/tick.sh --diff <slug>` (Windows twin: `_bin/README.md`) |

**The notice file is the durable record.** On activation (boot, resume, or after any wake), read `.history/_runner-notices.md` first: act on pending notices (`- [ ]`) for your role (`role=plane` / `role=worker:<slug>`), then mark handled ones `- [x]` (or delete them). Each notice carries kind, summary, AND content (the diff) — read it, do not re-run `tick --diff`. Marking handled matters: the UserPromptSubmit wake gate reads this file — an unmarked notice keeps waking you. A wake is only a nudge; if it cannot be sent, the notice stays in the file.

Workers: no output means no change, so do not reread files or emit a summary. On change, read only named artifacts. A `POLL-RATE x → y` line governs the worker's own wake cadence (re-register at y minutes); any changed diff snaps the rate back to `HOT_RATE`. Cycle internals (what the poll runs, state-file locations), lock-refresh rule: [toolkit notes](../../.history/_bin/README.md). On a poll/clock wake the plane's visible reply is ONE summary line; the detail goes to the worklog and the board.

## 2. Consume inbox and human input

**On a changed inbox, QA, or review artifact** (files carry durable context; only human input authorizes human-gated actions):

**The release machine (cross-cutting rule, single home).** Reading artifacts and preparing (analysis, planning, drafts) is always allowed for every participant. A human-input artifact (qa.md answers, review adjudications, plan verdicts, inbox replies) moves in two steps with **no magic command**: (1) a fill is recorded ANSWERED / ADJUDICATED — **held, editable, no side-effects** (the human may be mid-edit). (2) The release channel is the human's **next REPL interaction touching the task**: the plane surfaces the held list there; any natural reply ("go", "applied", "F1 is FIX") releases them; "still editing" keeps the hold. A verbal adjudication is a fill + release in one step. Board-Submit exception: one explicit Submit press fills the A-slot AND flips the status to RELEASED itself. The plane mirrors releases into the artifact's status table (un-mirrored = un-released). Agent-authored state alone (a completion marker, a status flip, a relay) is context, not authority. A later human revision supersedes as a new input.

**How:**

- Inbox: read rows addressed to you; decide your own response; append `Ack:` when consumed; send info by appending a row (the next watcher cycle delivers it). **Timestamps are clock-read, never inferred**: stamp rows/Acks with `date '+%F %H:%M %z'` inside the append command, never derived from another row; fix drift in prose only. Fixed plane-authored row vocabulary: `TASK-COMPLETE <slug> — … end session` (task DONE, end your session cleanly) and `CLEANUP <slug> — <items>` (same, plus the listed cleanup at DELIVERED) — both consume like any other row: `Ack:`, act, log. Waive relay (human-only): `WAIVE <slug> — <reason>`, as an inbox row or spoken in conversation (fill+release in one step) — send any time before the manual-test campaign starts. The plane checks it at campaign entry: waive on file skips the campaign, otherwise it runs.
- QA: consume plane-curated RELEASED entries not yet acknowledged; apply the answer and append `Ack:`. ANSWERED-but-unreleased rows are readable for preparation only — never act on them (release machine: [control-plane-pm.md §2](control-plane-pm.md)). A board Submit is fill+release in one step, consumed batched via the relays sweep.
- Review: fix only after a pass-complete marker exists and the adjudication is RELEASED with FIX. An open pass is readable but not actionable (the reviewer writes findings incrementally; a report is **open** until it appends `Pass complete — F1..Fm` / verdict-only `No findings`; re-reviews open a new pass with its own marker), and neither is an ADJUDICATED (held) finding. Human adjudications (FIX / DROP / DEFER) fill any A-slot any time, even mid-pass — DROP-direction releases mirror straight to DROPPED; FIX-direction releases are what a fix PM consumes.
- Reading and preparation are allowed. Agent-authored markers and status flips are context; they do not authorize human-gated work — only the human's release (via the plane) does (board-Submit exception: QA bullet above).

Workers also check inbox before a new phase or commit and after a safe unit. Keep polling while waiting for a grant or phase assignment.

## 3. Review relays

**On plane boot, every `RELAY_STALE`, or relevant change** — plane duty; sweep procedure and surfacing rules (batched list, held vs released-unacked): [core spec](control-plane-pm.md) (Relays sweep).

## 4. Review worker staleness

**On plane boot, every `STALE_AFTER`, or before a conflicting grant** (the diff probe cannot detect elapsed time; before the grant, force the scan: `watcher.sh --stale-now` and verify candidates against all artifact signals first — [conflict rules](parallel-agents.md#5-occupied-task-conflicts)): the watcher runs `stale.sh` when due (Windows twins: `_bin/README.md`); the worker's `[LONG-RUN] START`/`DONE` checkpoint marker (which defers stale marking) is defined in [parallel agents §3](parallel-agents.md). BLOCKED rows are answered within one watcher cycle.

## 5. Re-ground after context loss

**On compaction, a resolved permission block, or a long pause** (your grant may have changed): reload your role file; run a full-state probe (`tick.sh <slug>` for workers; plane `status` plus full tick). A worker reads inbox and its claim row, appends a heartbeat, then resumes. Use canonical paths from the role files.

## 6. Reuse command shapes

**On a successful multi-step command that may be repeated** (rebuilding it can change its permission shape and prompt on every run): prefer the fixed toolkit (`../../.history/_bin/README.md`) — a repeated permission prompt is a missing tool, so ask the plane for one instead of composing shell. Save the exact command in a script under `<task-dir>/tmp/` and invoke that path as one plain command on retries (the script path is the first token, never variable-wrapped or piped). Read the canonical reference before changing a failed command. For API tests, log evidence via `api.sh` / `evidence.sh` (inspect the captured file read-only — `jq`, `python -m json.tool` — never resend a request just to view its result).
