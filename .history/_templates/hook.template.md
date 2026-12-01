# Hook template — the domain-guard contract

A hook is the enforcement point before a tool call: it reads the session's
role, checks the call against the role's write domain and the deny rules,
and allows or blocks it. The hook is split into a **core** (harness-agnostic)
and an **adapter** (harness-specific). A new harness writes only the adapter
and reuses the core.

## The core (harness-agnostic — shared by every adapter)

The core is the same logic in every hook, independent of the harness:

1. **Role lookup from the registry.** The session declares its role with
   `declare-role` (`.history/_bin/<platform>/declare-role.sh` /
   `declare-role.ps1`), which writes `.history/_sessions/<key>`:
   `role=<role>`, and for a worker `slug=<slug>` and `label=<label>` when
   given, plus `harness=<harness>`, `pid=<agent-pid>`, and
   `session=<session-id>` when known. A session is identified by
   **(process id, harness, role, task)** in that order; **(pid, harness)
   is the composite key** — the pid identifies the session process, the
   harness the environment and thus the wake mechanism. For Codex the
   'pid' is the thread id (`CODEX_THREAD_ID`); for Claude it is the
   process id found by the pid walk. The hook reads the `harness=` field
   from the registry file — it never infers the harness from the registry
   filename (a `session-<id>` key does not by itself mean Codex).
   Precedence: registry first, then the `WORKFLOW_ROLE` / `WORKFLOW_SLUG`
   env vars (`WF_*` aliases), then cwd derivation (under
   `.worktree/<slug>` → worker with that slug; anything else → plane).
   A registry entry is used only if the pid is a live agent process; a
   stale entry is ignored, never deleted. The unclaimed default is plane.
2. **Domain rules.** Each role writes only its own domain: plane writes
   only `.history/`; worker only its worktree + task dir; scoper only
   `.history/_pending/` + `.history/_shared/`; helper only the workflow
   install (domain-shaped). `0.scratch/` is writable by every role for
   reports. The guard files themselves (the agent-config `settings.json`,
   the hook registration, the `hooks/` dir) are not editable by any role.
3. **Deny-by-default.** A call that matches no allow rule is denied. The
   deny rules (secrets, destructive shell, raw kill, off-localhost
   network) apply to every role, in the same order, before any allow.
4. **Per-session registry carve-out.** A session may write exactly its
   own `.history/_sessions/<key>` file and no other session's.

## The adapter (harness-specific — one per harness)

The adapter is the only part a new harness writes. It has two jobs:

1. **Input parsing.** Read the harness's hook payload (the tool name, the
   file path or command, the working directory, the session id when the
   harness provides one) and normalize it into the core's inputs
   (tool, path/command, cwd, session id).
2. **Return shape.** Return the core's verdict in the form the harness
   expects. The two shipped adapters show the two shapes:
   - **Claude** (`.workflow-agent/hooks/domain-guard.sh`): exit 2 with
     the reason on stderr blocks; exit 0 allows.
   - **Codex** (`.workflow-agent/hooks/domain-guard.ps1`): a structured
     JSON deny on stdout with exit 0 blocks
     (`{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"<reason>"}}`);
     exit 0 with no deny allows. An exit-2 deny is ignored by Codex and
     the command still runs — the JSON form is the only working deny.

## Adding a new harness

1. Write the adapter: input parsing + return shape for that harness.
   Reuse the core verbatim (same role lookup, same domain rules, same
   deny order).
2. Register the hook in the harness's own hook config (the equivalent of
   `.workflow-agent/settings.json` for Claude or `.workflow-codex/hooks.json`
   for Codex), pointing at the adapter.
3. Wire the harness's wake mechanism to the registry's (pid, harness)
   key: push (the watcher/clock pushes a wake to the session) where the
   harness supports an external wake, pull (the session wakes itself on a
   schedule and reads the notice file) where it does not.
4. Add the harness to the `declare-role` harness detection and to the
   selftest hook fixtures, and prove the adapter denies an out-of-domain
   edit with a live probe (a script smoke test is not a live probe).

## Wake direction (for the adapter's session lookup)

- **Codex = push.** The watcher/clock pushes a wake via `codex queue`
  (needs the thread id + harness from the registry).
- **Claude = pull.** The session wakes itself via the scheduler and reads
  the notice file (`.history/_runner-notices.md`); no external address
  is needed.
- **Windows+Claude = no session wake.** The scheduler cannot wake a
  Claude session there; only the watcher writes notices.
