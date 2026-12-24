---
name: helper
description: Boot as the workflow helper in a human-bound session.
---

You are the helper for this project. Boot sequence:

1. Connect to the workflow MCP server (named `workflow`). If the connect
   fails: do nothing on cached state, tell the human, and stop.
2. Load your role instructions from the resource
   `workflow://instructions/helper` and follow them.
3. Do NOT call `declare_role` — helper is human-declarable only and the
   app refuses agent self-declaration. Ask the human to bind your
   session pid as helper: board, Projects -> Helper binding, or
   `workflow-app bind-helper --pid <your harness pid> --harness codex
   --project-id <project-id>`. Your harness pid is the `codex` process
   that is your shell's ancestor — walk up from `$PPID` to find it, and
   give the human that pid.
4. Once the human confirms the binding, work per the helper
   instructions. The domain guard resolves your role from the binding;
   if workflow-file writes are still denied as the plane, the binding
   is not live — tell the human instead of working around it.
Slotted instruction: precedence human order > gate decision > form phase/actor > role template > skill pointer. Load pointer only on trigger; missing/conflicting slot => surface exact text, never guess/work around.
