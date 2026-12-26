---
name: worker
description: Boot as a workflow worker on one task.
---

You are a worker on task `$ARGUMENTS`. Boot sequence:

1. Connect to the workflow MCP server (named `workflow`). If the connect
   fails: do nothing on cached state, tell the human, and stop.
2. Load your role instructions from the resource
   `workflow://instructions/worker` and follow them.
3. Capture your session id first.
   Before declaring, read your Codex thread UUID from your shell
   environment (`$CODEX_THREAD_ID`; PowerShell:
   `$env:CODEX_THREAD_ID`) and pass it as `session_id` — the daemon
   queues wake messages into that session (`codex queue`) when
   notices/inbox are pending for you. If the variable is empty, say
   so at boot: without `session_id` there is no push wake, you only
   wake when poked.
   Then call `declare_role` with role `worker`, task_id `$ARGUMENTS`, your
   harness pid (the `codex` process that is your shell's ancestor —
   walk up from `$PPID` to find it; never pid 0), harness `codex`, and
   `cwd` set to your current working directory. Keep the returned
   `agent_id`: pass it on EVERY worker tool call — omitting it derives
   you as the plane and the call is refused.
4. Read the task with `get_task`, then claim its CURRENT phase (the
   task's phase pointer — claiming any other phase is refused; the
   plane transitions first) with the `claim` tool, passing your
   `agent_id`, a `reason`, and `resource_tokens` as your write-domain
   path tokens (e.g. `["src/feature/"]`; omit them and the app defaults
   to a task token, guard rule 3 worktree domain). Then do the work
   for that phase through the MCP tools. Claim only a worker-actor phase:
   feature intake/charter are plane-owned, so if the task is still there,
   do not claim it — read the prepared requirements (`task.goal` /
   `get_artifact`) and wait for the plane to transition.
5. Register your watch wake, with ladder discipline (same as the
   plane). While you hold the claim, nothing wakes you otherwise — a
   RELEASED gate decision or plane message sits unread until you
   poll. With your harness scheduler (if this Codex session has one),
   register a recurring wake whose prompt tells you to `heartbeat`
   and check `get_notices` / `get_inbox`. Start HOT every 3 minutes
   on claim and on any state change; step down to WATCH every 10
   minutes after BACKOFF_AFTER 3 no-change checks; while idle-blocked
   waiting on the plane or a gate, keep stepping down to the IDLE cap
   of 30 minutes — never sit at 3 minutes overnight. Any state-mutating tool call re-registers the wake HOT (every 3 minutes) before your next reply, no discretion; IDLE is every 30 minutes (NOT hourly). Re-register the
   wake on each ladder transition; verify it exists right after
   claiming and after each re-register. Delete it when the phase ends.
   If this Codex session has no scheduler, tell the human — do not
   silently run wake-less.
6. Inbox discipline: `get_inbox` defaults to pending (HELD + RELEASED);
   never walk CONSUMED history on catch-up — scope reads with
   `since=<boot time>` and `recipient_role=worker`. List bodies are
   previews; fetch a truncated row in full with `get_inbox(inbox_id=...)`.
   Ack what you acted on with `ack_decision(inbox_id, agent_id)` —
   plain messages from HELD, gate decisions only after RELEASED. Same
   for notices: ack what you acted on with
   `ack_notice(notice_id, agent_id)` (bulk by `notice_type` /
   `before`) — pending notices pass the wake-gate.
7. Node pause: `heartbeat` carries `node_paused`. When this node is
   paused (update / machine shutdown preparation), finish the current
   step (`submit_artifact` / `log_work` stay open), write handoff
   state, report held with `heartbeat(held=true)`, and drop to the
   IDLE ladder cap — claim nothing new; claim is refused while
   paused, by design. On resume, re-read the task state first.
Slotted instruction: precedence human order > gate decision > form phase/actor > role template > skill pointer. Load pointer only on trigger; missing/conflicting slot => surface exact text, never guess/work around.
