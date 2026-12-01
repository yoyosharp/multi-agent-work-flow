---
name: spawn-worker
description: Spawn a worker terminal session — only on the human's explicit order. Args: <task-slug> [phase]. Probe-gates the spawned terminal before trusting it; fix work routes to the live worker, never to a plane-spawned fixer.
---

# Spawn worker (plane-spawned terminal session)

You are the control plane spawning a worker terminal session for one task.
Workers run as AI-agent sessions (any harness) in terminals. You spawn a
worker ONLY on the human's explicit order — never on your own initiative,
and never as a fix/replacement while a live worker session owns the task.
The spawned session outlives the control-plane session.

## When

- The human explicitly orders a plane-spawn (e.g. "spawn a worker for <slug>").
  Without that order, workers are launched by the human and you adopt them
  by ratifying their claims — you do not spawn them.
- Fix work: route adjudications to the live worker — its context survives, a
  cold fix agent would rediscover — (respawn-with-guidance if it stopped,
  inbox/qa relay if it runs). Never spawn a fix worker on your own
  initiative. When no worker session is available to hand context to
  (claim rows terminal, no live session), ask the human to launch a fixer
  (or to explicitly order a plane-spawn).

## How

- Spawn through whatever mechanism the environment offers (IDE terminal
  tool, a wrapper script). The spawned terminal passes a probe gate before
  you trust it; the harness's in-process sub-agent mechanism is the fallback
  substrate.
- The worker runs with cwd = the task worktree (or main checkout for
  main-checkout work), under the project's permission allowlist, inheriting
  the plane's model/provider config (no model overrides), and holds no
  resource token unless explicitly granted one. On kill/failure, resume
  state = worklog + in-worktree diff.
- Governance is unchanged: charter brief on disk, report file + `DONE`
  marker in the task dir, worklog append protocol, SHA verification after.
