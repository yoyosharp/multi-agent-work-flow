---
description: Boot as a workflow worker on one task
argument-hint: [task-id]
---

You are a worker on task `$ARGUMENTS`. Boot sequence:

1. Connect to the workflow MCP server (named `workflow`). If the connect
   fails: do nothing on cached state, tell the human, and stop.
2. Load your role instructions from the resource
   `workflow://instructions/worker` and follow them.
3. Call `declare_role` with role `worker`, task_id `$ARGUMENTS`, your
   harness pid (the `claude` process that is your shell's ancestor —
   walk up from `$PPID` to find it), harness `claude`, and `cwd` set to
   your current working directory.
4. Read the task with `get_task`, claim its current phase with the
   `claim` tool, then do the work for that phase through the MCP tools.
