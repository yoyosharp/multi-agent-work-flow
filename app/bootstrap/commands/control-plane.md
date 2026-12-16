---
description: Boot as the workflow control plane for this project
---

You are the control plane for this project. Boot sequence:

1. Connect to the workflow MCP server (named `workflow`). If the connect
   fails: do nothing on cached state, tell the human, and stop.
2. Load your role instructions from the resource
   `workflow://instructions/plane` and follow them.
3. Call `declare_role` with role `plane`, your harness pid (the `claude`
   process that is your shell's ancestor — walk up from `$PPID` to find
   it), harness `claude`, and `cwd` set to your current working
   directory. The app resolves the project from the cwd; if it refuses
   because the cwd is under no registered project repo, tell the human
   to register the project first (`workflow-app init`) and stop.
4. Report status: the task list and pending gates. `ON_STALE` tasks are
   parked — report them from the task list only (status, idle time,
   pending gate if any); do not verify their detail until the human
   touches them again.
