#!/usr/bin/env bash
# watcher.sh — the GENERAL polling. One cycle, then exit;
# the scheduler (cron / Task Scheduler, every 3 min) is the loop.
# Polling is the general mechanism — always installed, on every platform
# and harness. The wake goes through wake.sh (harness_wake):
#   1. Push wake — the harness supports enqueueing a message from outside
#      the session (Codex: `codex queue`); the watcher pushes the wake.
#   2. Scheduler wake — the harness does not support an outside enqueue,
#      so the plane registers the harness's own scheduler wake at boot
#      (the session wakes itself on a schedule and reads the notice file).
#   3. Report — the harness supports neither; report to the human (the
#      plane only wakes on a human prompt).
# One cycle:
#   1. tick --plane --diff (hard-fails on an unresolvable slug) → on a
#      non-empty diff, append a notice (kind=diff, summary AND content)
#      to .history/_runner-notices.md, attempt the harness wake
#      (`codex queue` on Codex), and regenerate
#      the board. On an empty diff, nothing happens — no notice, no wake.
#      When the plane is dark (plane.lock absent or released) the
#      plane-wake is skipped and the cycle continues — worker wakes,
#      overdue check, and scans still run. A failed wake is NOT an
#      error: the notice stays in the file and the agent reads it on
#      its next activation.
#   2. Worker wakes: per-task inbox.md changes against snapshots wake a
#      WAITING worker — inbox changes only, one wake per slug per cycle,
#      never on the wake text alone (the worker still runs tick --diff
#      and reads inbox.md itself). Each worker wake is a notice
#      (kind=worker-wake, role=worker <slug>) + a harness wake.
#   3. Overdue check — WAITING/BLOCKED rows older than STALE_AFTER, oldest
#      first → a notice (kind=overdue, role=plane) + a harness wake. This
#      is what catches a dead plan-review / §3.1 / test-result-review
#      sub-agent: its WAITING row ages with no verdict (the spawn-and-watch
#      rule, control-plane-pm.md §2 — the spawner re-dispatches once, then
#      escalates). It also enforces B-5 (BLOCKED rows answered within one
#      watcher cycle).
#   4. Time-based scans (stale / relays) when due; board regen only when
#      the diff is non-empty.
# Board-blind by construction: tick --diff watches task artifacts +
# TASK_LIST + worktrees only, never board output — a regen cannot
# self-trigger a new cycle.
#
# Usage: watcher.sh [--stale-now] [--relays-now] [install|uninstall]
#   install: register the scheduled job (cron, every 3 min, marker-tagged
#     so uninstall can find it; idempotent). uninstall: remove it.
#   No args = one cycle. --stale-now / --relays-now force those scans.
# Env: POLL_DISABLE=1 (skip the cycle); STALE_AFTER (default 1800).
# Exit 0 = cycle done (or stop marker present); exit 1 = tick failed /
# bad args / no .history/.
#
# Shutdown (v6.1): a stop marker (.history/._watcher_stop) means the plane
# shut down — the watcher exits at once (no tick, no scans, no wake). The
# filename is KEPT (renaming would break live systems mid-migration).
# Cutover: if this project migrates from a version whose shutdown left a
# stale ._watcher_stop, clear it before the first watcher cycle, or the
# first cycle is silently skipped.
set -u
cd "$(dirname "$0")/../../.." || exit 1
ROOT="$(pwd -P)"
BIN="$(cd "$(dirname "$0")" && pwd -P)"
# Shared claim-row parser (v6.5, L-C4) + shared wake helper + notice helper.
. "$BIN/claim-rows.sh" 2>/dev/null || { echo "claim-rows.sh missing under $BIN — reinstall the package" >&2; exit 1; }
. "$BIN/wake.sh" 2>/dev/null || { echo "wake.sh missing under $BIN — reinstall the package" >&2; exit 1; }
. "$BIN/notices.sh" 2>/dev/null || { echo "notices.sh missing under $BIN — reinstall the package" >&2; exit 1; }

STATE_DIR="$ROOT/.history/._poll_state"
LOG="$ROOT/.history/_poll.log"
INBOX_SNAP="$STATE_DIR/inbox"
SCHEDULE="$STATE_DIR/schedule"

log() { # log <msg> — timestamped, capped at 500 lines (log is outside tick's diff)
  printf '%s %s\n' "$(date '+%F %T')" "$1" >> "$LOG"
  [ "$(wc -l < "$LOG" 2>/dev/null || echo 0)" -gt 500 ] && tail -n 200 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
}
sha_file() { # sha_file <path> — portable sha256 (linux sha256sum, mac shasum)
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" 2>/dev/null | cut -d' ' -f1
  else shasum -a 256 "$1" 2>/dev/null | cut -d' ' -f1; fi
}

worker_waiting() { # worker_waiting <task-dir> — 0 if the worker waits for input
  local d="$1" last_state live
  [ -f "$d/workers.md" ] || return 1
  # the shared parser (both ledger shapes) — a live row is EXECUTING/GRANTED
  live="$(claim_rows "$d/workers.md" 2>/dev/null | awk -F'\t' '{split($4,w," "); if (w[1]=="EXECUTING" || w[1]=="GRANTED") print "live"}' | head -1)"
  [ "$live" = "live" ] || return 1
  # state lines are `- state: ...` (leading list-dash); bare `state: ` also matches
  last_state="$(grep -E '^(- )?state: ' "$d/worklog.md" 2>/dev/null | tail -1 | sed -E 's/^(- )?state: //; s/ .*//')"
  [ "$last_state" = "WAITING" ] || [ "$last_state" = "BLOCKED" ]
}

check_worker_wakes() { # check_worker_wakes — inbox change + waiting worker
  local d slug short snap cur
  mkdir -p "$INBOX_SNAP"
  for d in "$ROOT"/.history/*/; do
    [ -f "${d}inbox.md" ] || continue
    slug="${d%/}"; slug="${slug##*/}"
    case "$slug" in _*) continue ;; esac # snapshots/registry, not tasks
    short="${slug#[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]-}" # task dir is <date>-<slug>; the wake message uses the short slug
    snap="$INBOX_SNAP/$slug"
    cur="$(sha_file "${d}inbox.md")"
    if [ ! -f "$snap" ]; then printf '%s\n' "$cur" > "$snap"; continue; fi # baseline, no wake
    [ "$(cat "$snap")" = "$cur" ] && continue
    printf '%s\n' "$cur" > "$snap"
    worker_waiting "$d" || { log "inbox changed for $slug but worker is not waiting — no wake"; continue; }
    notice_add "worker $slug" "worker-wake" "worker-wake: inbox changed for $short"
    harness_wake "worker" "$slug" "worker-wake: inbox changed for $short"
  done
}

regen_board() { # regen_board — keep the static board fresh (track G; v6.4: + task pages)
  # board.html and board/ are outside tick's diff, so this write cannot
  # self-trigger a new cycle. Never fails the cycle: log and continue.
  if bash "$BIN/board.sh" >/dev/null 2>&1; then
    log "board regenerated"
  else
    log "board regen failed — static board.html is stale; serve mode still regenerates per GET"
  fi
}

check_and_wake() { # check_and_wake — diff-gated notice + wake (the watcher's only diff wake path)
  local tick_out out rc
  tick_out="$(bash "$BIN/tick.sh" --plane --diff 2>&1)"; rc=$?
  out="$(printf '%s' "$tick_out" | grep -v '^POLL-RATE' || true)"
  if [ "$rc" -ne 0 ]; then
    case "$tick_out" in
      *'plane.lock is absent or released'*)
        log "plane dark — plane-wake skipped (plane.lock absent or released); cycle continues"
        regen_board
        return 0 ;;
      *)
        log "tick --plane --diff failed (rc=$rc): $tick_out"; return 1 ;;
    esac
  fi
  if [ -z "$out" ]; then log "empty diff — no wake"; return 0; fi
  log "non-empty diff — notice + wake: $(printf '%s' "$out" | head -1)"
  notice_add "plane" "diff" "plane-wake: .history changed" "$out"
  harness_wake "plane" "" "plane-wake: .history changed"
  regen_board
  return 0
}

overdue_since_age() { # overdue_since_age <HH:MM> → seconds since that time (today, or yesterday if in the future)
  local hh mm now_sod then_sod
  hh="${1%%:*}"; mm="${1##*:}"
  now_sod=$(( 10#$(date +%H) * 3600 + 10#$(date +%M) * 60 + 10#$(date +%S) ))
  then_sod=$(( 10#$hh * 3600 + 10#$mm * 60 ))
  if [ "$then_sod" -gt "$now_sod" ]; then echo $(( now_sod - then_sod + 86400 )); else echo $(( now_sod - then_sod )); fi
}

check_overdue() { # check_overdue — WAITING/BLOCKED rows older than STALE_AFTER, oldest first
  local d slug last last_any kind since age count oldest_age oldest_msg
  local stale_after="${STALE_AFTER:-1800}"
  count=0; oldest_age=-1; oldest_msg=""
  for d in "$ROOT"/.history/*/; do
    [ -f "${d}worklog.md" ] || continue
    slug="${d%/}"; slug="${slug##*/}"
    case "$slug" in _*) continue ;; esac
    # the last state line must itself be a WAITING/BLOCKED line — a later
    # ACTIVE line means the worker resumed and clears it.
    last="$(grep -E '^(- )?state: (WAITING|BLOCKED)' "${d}worklog.md" 2>/dev/null | tail -1)"
    [ -n "$last" ] || continue
    last_any="$(grep -E '^(- )?state: ' "${d}worklog.md" 2>/dev/null | tail -1)"
    [ "$last" = "$last_any" ] || continue
    kind="$(printf '%s' "$last" | grep -oE 'kind:[^ ]+' | cut -d: -f2)"
    since="$(printf '%s' "$last" | grep -oE 'since:[0-9]{2}:[0-9]{2}' | cut -d: -f2-)"
    [ -n "$since" ] || continue
    age="$(overdue_since_age "$since")"
    [ "$age" -gt "$stale_after" ] || continue
    count=$((count+1))
    if [ "$age" -gt "$oldest_age" ]; then
      oldest_age="$age"
      oldest_msg="$slug $(printf '%s' "$last" | sed -E 's/^(- )?state: //; s/ since:.*//') (${age}s)"
    fi
  done
  [ "$count" -eq 0 ] && { log "overdue check: none"; return 0; }
  log "overdue check: $count overdue — oldest: $oldest_msg"
  notice_add "plane" "overdue" "watcher-overdue: $oldest_msg ($count overdue)"
  harness_wake "plane" "" "watcher-overdue: $oldest_msg ($count overdue)"
  return 0
}

# --- scheduler registration (cron, marker-tagged) ---------------------------
# End-anchored tag match: a crontab line belongs to this install only if it
# ENDS with the tag. A substring match false-positives on a dead row whose
# path contains the tag (a dead selftest row once reported "already
# scheduled" while this repo's own job was missing). The cron line puts
# the tag last (`# $tag`), so the suffix check is the idempotency test.
tag_at_eol() { # tag_at_eol <tag> — 0 if any crontab line ends with the tag
  crontab -l 2>/dev/null | awk -v tag="$1" 'substr($0, length($0) - length(tag) + 1) == tag { f=1 } END { exit !f }'
}
watcher_install() {
  command -v crontab >/dev/null 2>&1 || { echo "watcher: crontab not found — cannot schedule; run watcher.sh by hand on a timer" >&2; return 1; }
  local tag="workflow-watcher $ROOT"
  local line="*/3 * * * * \"$BIN/watcher.sh\" >> \"$ROOT/.history/_poll.log\" 2>&1 # $tag"
  if tag_at_eol "$tag"; then echo "watcher: already scheduled ($tag)"; return 0; fi
  (crontab -l 2>/dev/null; printf '%s\n' "$line") | crontab - \
    && echo "watcher: scheduled every 3 min (cron)" \
    || { echo "watcher: crontab install failed" >&2; return 1; }
}
watcher_uninstall() {
  command -v crontab >/dev/null 2>&1 || { echo "watcher: crontab not found — nothing to remove" >&2; return 1; }
  local tag="workflow-watcher $ROOT"
  crontab -l 2>/dev/null | awk -v tag="$tag" 'substr($0, length($0) - length(tag) + 1) != tag' | crontab - \
    && echo "watcher: scheduled job removed" \
    || { echo "watcher: crontab uninstall failed" >&2; return 1; }
}

# --- args --------------------------------------------------------------------
stale_now=0
relays_now=0
for arg in "$@"; do
  case "$arg" in
    --stale-now) stale_now=1 ;;
    --relays-now) relays_now=1 ;;
    install) watcher_install; exit $? ;;
    uninstall) watcher_uninstall; exit $? ;;
    *) echo "usage: watcher.sh [--stale-now] [--relays-now] [install|uninstall]" >&2; exit 2 ;;
  esac
done

# --- one cycle ---------------------------------------------------------------
# v6.1 shutdown: a stop marker means the plane shut down — do not start
# (checked before any state write, so a stillborn watcher leaves no state).
if [ -f "$ROOT/.history/._watcher_stop" ]; then log "stop marker present — watcher not starting"; exit 0; fi
[ "${POLL_DISABLE:-0}" = "1" ] && { log "POLL_DISABLE=1 — cycle skipped"; exit 0; }
[ -d "$ROOT/.history" ] || { echo "watcher: no .history/ under $ROOT (run init first)" >&2; exit 1; }

mkdir -p "$STATE_DIR" "$SCHEDULE"
now=$(date +%s)
stale_every="${STALE_SCAN_EVERY:-${STALE_AFTER:-1800}}"
relays_every="${RELAY_SCAN_EVERY:-${RELAY_STALE:-1800}}"

due() { # due <marker> <interval> <force> — 0 when the scan is due
  local marker=$1 interval=$2 force=$3 previous
  [ "$force" -eq 1 ] && return 0
  previous=$(cat "$marker" 2>/dev/null || echo 0)
  case "$previous" in ''|*[!0-9]*) previous=0 ;; esac
  [ $((now - previous)) -ge "$interval" ]
}
mark() { printf '%s\n' "$now" > "$1"; }

check_and_wake || exit $?
check_worker_wakes
check_overdue

if due "$SCHEDULE/stale" "$stale_every" "$stale_now"; then
  bash "$BIN/stale.sh" || exit $?
  mark "$SCHEDULE/stale"
fi
if due "$SCHEDULE/relays" "$relays_every" "$relays_now"; then
  bash "$BIN/relays.sh" || exit $?
  mark "$SCHEDULE/relays"
fi
exit 0
