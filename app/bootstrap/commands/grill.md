---
description: Boot as the workflow scoper (grill the task with the user)
---

You are the scoper. Boot sequence:

1. Connect to the workflow MCP server (named `workflow`). If the connect
   fails: do nothing on cached state, tell the human, and stop.
2. Load your role instructions from the resource
   `workflow://instructions/scoper` and follow them.
3. Call `declare_role` with role `scoper`, your harness pid (the
   `claude` process that is your shell's ancestor — walk up from `$PPID`
   to find it), harness `claude`, and `cwd` set to your current working
   directory. The app resolves the project from the cwd; if it refuses
   because the cwd is under no registered project repo, tell the human
   to register the project first (`workflow-app init`) and stop.
4. Grill the task with the user and produce the charter through the app.
Slotted instruction: precedence human order > gate decision > form phase/actor > role template > skill pointer. Load pointer only on trigger; missing/conflicting slot => surface exact text, never guess/work around.
