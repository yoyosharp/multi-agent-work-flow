#!/usr/bin/env bash
# domain-guard.sh — PreToolUse hook for the v7 workflow app (Claude).
#
# Contract: Claude Code runs this before every matched tool call
# (matcher: Edit|Write|Read|Bash, wired in the project's
# .claude/settings.json by the board settings install). Input: PreToolUse JSON on stdin (tool_name,
# tool_input.file_path / tool_input.command, cwd). Output: exit 0 = allow,
# exit 2 = block (reason on stderr — the agent sees it and must not retry).
#
# The hook does NOT enforce anything itself: it extracts the call, finds
# the agent pid (walk up to the agent CLI process), finds the project root
# (walk up from the cwd to a .git dir), and asks the app
# (`workflow-app guard-check`). If the app is down, guard-check denies
# (fail closed). The app binary path is recorded at install time
# ({{APP_COMMAND}} substituted with the absolute path) so the hook does
# not depend on PATH; PATH lookup is only a fallback. If the binary or
# python3 is missing, deny too.
#
# The is_agent_cmd matcher is kept identical in workflow_app/guard.py
# (find_agent_pid) and here; a test diffs the two.
set -u

INPUT=$(cat)
command -v python3 >/dev/null 2>&1 || { echo "domain-guard: python3 is required" >&2; exit 2; }
APP_COMMAND="{{APP_COMMAND}}"
if [ ! -x "$APP_COMMAND" ]; then
  APP_COMMAND=$(command -v workflow-app || true)
fi
if [ -z "$APP_COMMAND" ] || [ ! -x "$APP_COMMAND" ]; then
  echo "domain-guard: workflow-app binary not found (recorded path missing, not on PATH) — denying (fail closed)" >&2
  exit 2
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

# --- agent-cmd matcher (keep identical in guard.py; a test diffs them) ---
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

# --- project root: walk up from the cwd to a .git dir -------------------
ROOT="$CWD"
while [ "$ROOT" != "/" ] && [ ! -d "$ROOT/.git" ]; do ROOT=$(dirname "$ROOT"); done
[ -d "$ROOT/.git" ] || ROOT="$CWD"

# (Only pass --pid/--harness when known: an empty --pid "" is rejected by
# argparse's type=int, and an empty --harness would override the default.)
ARGS=()
[ -n "$AGENT_PID" ] && ARGS+=(--pid "$AGENT_PID")
[ -n "$HARNESS" ] && ARGS+=(--harness "$HARNESS")
exec "$APP_COMMAND" guard-check "${ARGS[@]}" \
  --tool "$TOOL" --path "$FPATH" --command "$CMD" --cwd "$CWD" --project-root "$ROOT"
