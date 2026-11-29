#!/usr/bin/env bash
# wake.sh — shared wake helper (v6.6.5). Dot-sourced by runner.sh,
# plane-poll.sh, and shutdown.sh.
#   harness_wake <role> <slug> <message> — the harness adapter (§§39–47):
#     the poll/runner calls this so the wake goes through the harness
#     that owns the session. Codex: `codex queue --thread <session-id>
#     --message <msg>` (the session ID from .history/._plane_session,
#     workers in .history/._worker_sessions/<slug>). There is no other
#     push wake: a Claude session (or an unknown harness / no session
#     ID) has no push wake — the notice stays in
#     .history/_runner-notices.md and the agent reads it on its next
#     activation. `codex resume` is NOT a wake — it is a reopen (new
#     process, full transcript reload); never use it here.
#     A wake that cannot be sent (no session ID, no CLI) is
#     NOT an error — the notice stays in .history/_runner-notices.md
#     and the agent reads it on its next activation.
# One wake per event; a missed wake is covered by the ladder poll,
# never by re-sending.
# The caller defines log() <msg>; harness_wake returns 0 when the wake
# was sent, 1 when refused/skipped.

harness_wake() { # harness_wake <role> <slug> <message> — wake via the owning harness
  # role: plane | worker; slug: "" for plane, <slug> for worker.
  # The session file (.history/._plane_session, or
  # .history/._worker_sessions/<slug>) carries `harness=` + `session=`
  # (recorded at boot; the agent records its own session ID). Codex
  # gets `codex queue` (a wake in the existing process, no restart, no
  # transcript reload). Any other harness has no push wake (v6.6.5: the
  # only push wake is `codex queue` — polling + the scheduler + the
  # wake-gate hook cover the wake path); the notice stays in
  # .history/_runner-notices.md and the agent reads it on activation.
  local role="$1" slug="$2" message="$3"
  local sfile harness session who
  if [ "$role" = "plane" ]; then sfile="$ROOT/.history/._plane_session"; who="plane"
  else sfile="$ROOT/.history/._worker_sessions/$slug"; who="worker $slug"; fi
  harness="$(sed -n 's/^harness=//p' "$sfile" 2>/dev/null | tail -1)"
  session="$(sed -n 's/^session=//p' "$sfile" 2>/dev/null | tail -1)"
  harness="${harness:-unknown}"
  if [ "$harness" = "codex" ] && [ -n "$session" ]; then
    if command -v codex >/dev/null 2>&1; then
      if codex queue --thread "$session" --message "$message" >/dev/null 2>&1; then
        log "woke $who via codex queue (thread $session)"
        return 0
      else
        log "codex queue failed for $who — notice stays in _runner-notices.md"
        return 1
      fi
    else
      log "codex CLI missing — cannot queue-wake $who — notice stays in _runner-notices.md"
      return 1
    fi
  fi
  log "no push wake for $who (harness=$harness) — notice stays in _runner-notices.md"
  return 1
}
