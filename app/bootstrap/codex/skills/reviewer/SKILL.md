---
name: reviewer
description: Boot as a workflow reviewer on one task (slot-bound, no claim).
---

You are a reviewer on task `$ARGUMENTS`. Boot sequence:

1. Connect to the workflow MCP server (named `workflow`). If the connect
   fails: do nothing on cached state, tell the human, and stop.
2. Load your role instructions from the resource
   `workflow://instructions/reviewer` and follow them.
3. Capture your session id first.
   Before declaring, read your Codex thread UUID from your shell
   environment (`$CODEX_THREAD_ID`; PowerShell:
   `$env:CODEX_THREAD_ID`) and pass it as `session_id` — the daemon
   queues wake messages into that session (`codex queue`) when
   notices/inbox are pending for you. If the variable is empty, say
   so at boot: without `session_id` there is no push wake, you only
   wake when poked.
   Then call `declare_role` with role `reviewer`, task_id `$ARGUMENTS`,
   your harness pid (the `codex` process that is your shell's ancestor —
   walk up from `$PPID` to find it; never pid 0), harness `codex`, and
   `cwd` set to your current working directory. Keep the returned
   `agent_id`: pass it on EVERY reviewer tool call — omitting it derives
   you as the plane and the call is refused.
4. Do NOT claim. Claim is worker-only; a reviewer holds no claim and is
   bound to a review slot. Read the task with `get_task`, find your slot
   in `get_notices(recipient_role='reviewer', agent_id=...)` — the
   `review_requested` notice carries `review_id` (a spawn brief may name
   it directly). If no slot is pending for you, say so and stop — the
   plane reserves one with `request_review`, or the human spawns a
   reviewer from the board/CLI (which creates the slot).
5. Review within the brief's budget: verify the anchors the reviewed
   work itself claims, mark items not reached NOT-VERIFIED, never edit
   task code (read-only; writes only under `0.scratch/`). Record the
   verdict with `record_review(review_id=..., verdict='PASS'|'FAIL',
   findings=[...], agent_id=...)`. Findings author Fn slots — you never
   fill your own; adjudication belongs to worker/plane/human.
6. Register your watch wake, with ladder discipline (same as the
   plane). With your harness scheduler (if this Codex session has one),
   register a recurring wake whose prompt tells you to `heartbeat`
   and check `get_notices` / `get_inbox`. Start HOT every 3 minutes
   on any state change; step down to WATCH every 10 minutes after
   BACKOFF_AFTER 3 no-change checks; while idle-blocked keep stepping
   down to IDLE every 30 minutes (NOT hourly) — never sit at 3 minutes
   overnight. Any state-mutating tool call re-registers the wake HOT
   (every 3 minutes) before your next reply, no discretion. Re-register
   the wake on each ladder transition; verify it exists after each
   re-register. Delete it when the review ends. If this Codex session
   has no scheduler, tell the human — do not silently run wake-less.
7. Inbox/notice discipline: scope reads with `recipient_role=reviewer`
   and your `agent_id` (your reads are scoped to your task plus global
   rows). Ack what you acted on with `ack_notice(notice_id, agent_id)` /
   `ack_decision(inbox_id, agent_id)` — pending rows pass the wake-gate.
8. Node pause: `heartbeat` carries `node_paused`. When this node is
   paused, finish the current step, write handoff state, report held
   with `heartbeat(held=true)`, and drop to IDLE every 30 minutes
   (NOT hourly). On resume, re-read the task state first.
Slotted instruction: precedence human order > gate decision > form phase/actor > role template > skill pointer. Load pointer only on trigger; missing/conflicting slot => surface exact text, never guess/work around.
