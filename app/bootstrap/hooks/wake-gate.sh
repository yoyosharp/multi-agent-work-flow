#!/usr/bin/env bash
# wake-gate.sh — UserPromptSubmit hook for the v7 workflow app (Claude).
#
# Contract: Claude Code runs this before a prompt reaches the model
# (wired in the project's .claude/settings.json by the board settings
# install). Input:
# UserPromptSubmit JSON on stdin (wakeupSource / source, session_id,
# prompt, cwd). Output: exit 0 = let the prompt through; exit 2 = block
# it (reason on stderr — the user sees it, not the model; keep it minimal).
#
# Purpose: turn the time-driven Claude scheduler into an event-driven
# wake. The hook asks the app (`workflow-app wake-check`) whether a
# judgment-requiring event is pending for this agent (a pending notice, a
# HELD inbox entry, an EXECUTING claim). If none, the scheduled wakeup is
# a noop tick and is blocked (0 tokens).
#
# Rules (v6 wake-gate.sh, with the DB replacing the notice file):
#   1. Only scheduled wakeups are gated (wakeupSource first, then source:
#      schedule_wakeup / loop_wakeup). A user prompt, a subagent report, or
#      a message from another session is never blocked.
#   2. wake-check answers from the DB for this session's role (the agent
#      pid walk, as in domain-guard.sh). A pending event lets the wakeup
#      through.
#   3. If the app / DB is unreachable, let the wakeup through (the agent
#      wakes and checks health / starts the watcher, instead of trusting a
#      stale answer). If the app binary or python3 is missing, let it
#      through too — blocking a wake the agent cannot judge would hide
#      the outage. The app binary path is recorded at install time
#      ({{APP_COMMAND}} substituted with the absolute path); PATH lookup
#      is only a fallback.
set -u

INPUT=$(cat)
command -v python3 >/dev/null 2>&1 || exit 0
APP_COMMAND="{{APP_COMMAND}}"
if [ ! -x "$APP_COMMAND" ]; then
  APP_COMMAND=$(command -v workflow-app || true)
fi
if [ -z "$APP_COMMAND" ] || [ ! -x "$APP_COMMAND" ]; then
  exit 0
fi

SOURCE=$(printf '%s' "$INPUT" | python3 -c '
import sys, json
d = json.load(sys.stdin)
print(d.get("wakeupSource") or d.get("source") or "")' 2>/dev/null)
case "$SOURCE" in
  schedule_wakeup|loop_wakeup) ;;
  *) exit 0 ;;
esac

CWD=$(printf '%s' "$INPUT" | python3 -c '
import sys, json
print(json.load(sys.stdin).get("cwd") or "")' 2>/dev/null)
[ -n "$CWD" ] || CWD="$PWD"

is_agent_cmd() {
  local cmd="$1" first rest arg1
  first="${cmd%% *}"; first="${first##*/}"
  case "$first" in claude|codex) return 0 ;; esac
  case "$first" in
    sh|bash|dash|zsh|node)
      rest="${cmd#* }"; [ "$rest" = "$cmd" ] && return 1
      arg1="${rest%% *}"; arg1="${arg1##*/}"
      case "$arg1" in claude|codex) return 0 ;; esac ;;
  esac
  return 1
}
proc_cmdline() {
  case "${1:-}" in ''|0) return 0 ;; esac
  if [ "$(uname -s)" = "Darwin" ]; then
    ps -o command= -p "$1" 2>/dev/null | head -1
  else
    [ -r "/proc/$1/cmdline" ] || return 0
    tr '\0' ' ' < "/proc/$1/cmdline" 2>/dev/null
  fi
}
find_agent_pid() {
  local p="$$" pp cmd
  while [ -n "$p" ] && [ "$p" != "0" ] && [ "$p" != "1" ]; do
    pp=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' ')
    [ -z "$pp" ] && return 0
    cmd=$(proc_cmdline "$pp")
    is_agent_cmd "$cmd" && { printf '%s' "$pp"; return 0; }
    p="$pp"
  done
  return 0
}
AGENT_PID="$(find_agent_pid)"
HARNESS=""
if [ -n "$AGENT_PID" ]; then
  HARNESS=$(proc_cmdline "$AGENT_PID" | tr ' ' '\n' | head -1 | xargs basename 2>/dev/null)
  case "$HARNESS" in claude|codex) ;; *) HARNESS="" ;; esac
fi

ARGS=()
[ -n "$AGENT_PID" ] && ARGS+=(--pid "$AGENT_PID")
[ -n "$HARNESS" ] && ARGS+=(--harness "$HARNESS")
exec "$APP_COMMAND" wake-check "${ARGS[@]}" --cwd "$CWD"
