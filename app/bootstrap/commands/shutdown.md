---
description: Pause this node cleanly — wind every agent down for update or machine shutdown
---

Pause this node cleanly. This is the graceful wind-down, not a kill:
every agent on the node finishes its current step, writes handoff
state, reports held, and starts no new work. The pause flag lives in
the DB and survives a daemon restart, so update-then-boot comes back
still paused until the human resumes.

Sequence:

1. Connect to the workflow MCP server (named `workflow`). If the
   connect fails: tell the human the app is unreachable — a pause
   cannot be recorded against a down DB — and stop. Do not act on
   cached state.
2. If you are not already declared as the plane for this project,
   load `workflow://instructions/plane` and `declare_role` as plane
   (harness pid, never pid 0, `cwd` set) — `node_pause` is plane-only.
   Keep the returned `agent_id`.
3. Call `node_pause` with `paused=true` and your `agent_id`. From
   that moment claim / transition / spawn on this node are refused by
   the tools; finishing-step writes stay open. That refusal is the
   mechanism working, not an error to work around.
4. Wind yourself down: finish the current atomic step only, write handoff
   state (worklog / inbox; plane also successor note), clear your wake
   cron, then `heartbeat(held=true, handoff=..., successor_note=...)` —
   app sets node pause flag and removes you from registry.
5. Report the clean state: call `node_pause` with no `paused` value
   and relay the per-agent working / held / stale list to the human.
   Clean means paused with nobody still working — safe to update or
   shut the machine down. If agents are still working, say who; they
   report held on their next wake. The human can also watch the
   board's Node pause section or run
   `workflow-app pause --status` / `pause --wait`.
6. Do NOT stop the daemon yourself. Stopping it is the human's next
   step (`workflow-app shutdown`) once the node is clean, and
   resuming is theirs too (board Resume, `workflow-app pause
   --resume`, or `node_pause` with `paused=false`).
Slotted instruction: precedence human order > gate decision > form phase/actor > role template > skill pointer. Load pointer only on trigger; missing/conflicting slot => surface exact text, never guess/work around.
