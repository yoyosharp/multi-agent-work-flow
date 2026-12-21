#!/usr/bin/env bash
# domain-guard-codex.sh — PreToolUse hook for the v7 workflow app (Codex).
#
# Contract: Codex runs this before every matched tool call (wired in
# the project's .codex/hooks.json by the board settings install). Input: hook JSON on stdin
# (tool_name, tool_input.file_path / tool_input.command, cwd). Output
# follows the Codex PreToolUse schema (verified live, Codex 0.178.0):
# allow = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
# "permissionDecision": "allow"}}; deny = same shape with
# "permissionDecision": "deny" + "permissionDecisionReason". Always
# exit 0. (Top-level "decision" only accepts "approve"/"block";
# "allow"/"deny" there is invalid — the hook fails, tools still run,
# and the guard does not enforce: fail-open.)
#
# Like the Claude hook, this script enforces nothing itself: it asks the
# app (`workflow-app guard-check`). If the app is down, guard-check denies
# (fail closed) and this script prints the JSON deny. The app binary path
# is recorded at install time (D:\Project\multi-agent-work-flow\app\workflow-app.cmd substituted with the
# absolute path) so the hook does not depend on PATH; PATH lookup is only
# a fallback. If the binary or python3 is missing, deny too.
#
# Codex hook parity is deferred until verifiable (Layer 4 Q5): the hook
# mechanics here (the script + the guard-check CLI) are verifiable, but
# the end-to-end hook firing inside Codex is not verifiable on this VM
# (Codex cannot reach a model here).
set -u

INPUT=$(cat)
deny_json() { printf '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": %s}}\n' "$(printf '%s' "$1" | python3 -c 'import sys, json; print(json.dumps(sys.stdin.read()))' 2>/dev/null || printf '"denied"')"; exit 0; }
command -v python3 >/dev/null 2>&1 || deny_json "domain-guard: python3 is required"
APP_COMMAND="D:\Project\multi-agent-work-flow\app\workflow-app.cmd"
if [ ! -x "$APP_COMMAND" ]; then
  APP_COMMAND=$(command -v workflow-app || true)
fi
if [ -z "$APP_COMMAND" ] || [ ! -x "$APP_COMMAND" ]; then
  deny_json "domain-guard: workflow-app binary not found (recorded path missing, not on PATH) — denying (fail closed)"
fi

SEP=$(printf '\037')
RAW=$(printf '%s' "$INPUT" | python3 -c '
import sys, json
d = json.load(sys.stdin)
ti = d.get("tool_input", {}) or {}
print("\037".join([
  str(d.get("tool_name", "")),
  str(ti.get("file_path", "")),
  str(ti.get("command", "")),
  str(d.get("cwd", "")),
]))' 2>/dev/null) || RAW=""
TOOL=""; FPATH=""; CMD=""; CWD=""
if [ -n "$RAW" ]; then
  IFS="$SEP" read -r TOOL FPATH CMD CWD <<EOF
$RAW
EOF
fi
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

ROOT="$CWD"
while [ "$ROOT" != "/" ] && [ ! -d "$ROOT/.git" ]; do ROOT=$(dirname "$ROOT"); done
[ -d "$ROOT/.git" ] || ROOT="$CWD"

ARGS=()
[ -n "$AGENT_PID" ] && ARGS+=(--pid "$AGENT_PID")
[ -n "$HARNESS" ] && ARGS+=(--harness "$HARNESS")
OUT=$("$APP_COMMAND" guard-check "${ARGS[@]}" \
  --tool "$TOOL" --path "$FPATH" --command "$CMD" --cwd "$CWD" --project-root "$ROOT" 2>/dev/null)
RC=$?
if [ "$RC" -eq 0 ]; then
  printf '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}\n'
  exit 0
fi
REASON=$(printf '%s' "$OUT" | python3 -c 'import sys, json; d = json.load(sys.stdin); print(d.get("reason", "denied"))' 2>/dev/null || printf 'denied')
deny_json "$REASON"
