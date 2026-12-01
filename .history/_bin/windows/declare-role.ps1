# declare-role.ps1 - declare this session's workflow role to the hook registry.
# Windows mirror of declare-role.sh (same usage, same registry format).
# Usage: powershell -File .history\_bin\windows\declare-role.ps1 -Role <role> [-Slug <slug>] [-Label <label>]
#   role: plane|worker|scoper|helper; slug required for worker only.
#   label: worker display label (defaults to the task short); recorded
#     in the registry so the plane can write it into the claim row at
#     GRANT. A short slug resolves to its unique full slug at DECLARE
#     (exact .history\<slug> first, then .history\*-<slug>); zero
#     matches or ambiguous → refused.
#   -Discover: read-only (v6.6.2) — print `agent-pid=<pid>` for this
#     session's agent CLI process and exit 0, writing nothing. Used by
#     shutdown.ps1's role check so the Toolhelp parent-chain walk stays
#     in this one home. DECLARE_ROLE_PID overrides the walk-up here too
#     (selftest only).
#
# Writes .history\_sessions\<agent-pid> (`role=<role>` and, for worker,
# `slug=<slug>` and, when given, `label=<label>`, plus `harness=<harness>`,
# `pid=<agent-pid>` and, when known, `session=<session-id>`). The hook reads
# that file first - registry beats the WORKFLOW_ROLE env var and the cwd
# derivation - so no launch-time env var or cd is needed: run the command
# (/worker, /control-plane, /grill, /helper) from anywhere and it declares
# the role itself. The registry is per-session: <agent-pid> is the agent
# CLI process pid, found by walking up the parent chain until the process
# image name matches the agent binary. DECLARE_ROLE_PID (env var) overrides
# the walk-up (selftest only). This script writes ONLY its own pid's file -
# never another session's. A session's role is declared ONCE and cannot
# be changed (v6.6.1 §53/5): re-declaring the SAME role is idempotent
# (harmless, the file is rewritten with the same role), re-declaring a
# DIFFERENT role is refused — a session that needs a different role must
# be a new session. Stale entries (dead pid, or a pid whose process is
# no longer the agent CLI) are ignored by the hook, never deleted by it.
# Edge: a pid reused by a new agent session could inherit a stale
# registry file and be falsely refused — the registry is keyed by pid,
# so a stale entry for a dead pid is a pre-existing limitation, shared
# with the hook's registry read.
#
# Session-id fallback (v6.6.4, Codex/Windows only): inside a Codex sandbox
# the Toolhelp snapshot shows ~3 processes and the agent ancestor is
# invisible, so the pid walk returns 0 and the role could never be
# declared (bug report 2026-11-29). The session id IS visible there
# (CODEX_THREAD_ID / CODEX_SESSION_ID, equal in Codex 0.172) — when the
# pid walk fails, this script falls back to the registry key
# `session-<sanitized session id>` and writes the same two-line file
# under it. The declare-once / refuse-different-role rules apply to the
# session key exactly as to the pid key. The output message says which
# key was used (pid vs session). DECLARE_ROLE_SESSION (env var) forces
# the session path for selftest, parallel to DECLARE_ROLE_PID. The .sh
# path is unchanged (pid-only); the hook reads the pid file first, then
# the session file.
#
# Agent images are matched by EXACT name, never a substring: the Codex CLI
# spawns `codex-command-clock-*.exe` between the shell and itself, and a
# wrapper whose name merely contains `codex`/`claude` must not be
# registered (v6.3 live finding, 2026-11-19).
#   claude(.exe) - Claude Code
#   codex(.exe)  - Codex CLI
#
# Windows has no /proc, and Win32_Process (CIM/WMI) is denied under the
# Codex sandbox - CIM is denied ("Access denied"), so the parent walk
# read nothing and the role could never be declared. The parent chain is
# read from a Toolhelp32 snapshot (kernel32) instead: no WMI/CIM
# dependency. Out of the sandbox the walk finds the agent ancestor; in
# the sandbox the snapshot shows ~3 processes and the parent is
# invisible, so the walk returns 0 — the session-id fallback above
# covers that case instead of erroring out.
#
# The registry feeds the bash hook on linux/mac AND the Codex guard
# (.agent/hooks/domain-guard.ps1) on Windows, which reads it first
# (HOOK_AGENT_PID override, per-session carve-out). Shell-redirection
# writes are not intercepted by the hook - a session that deliberately
# writes a registry file by hand could forge another session's entry.
# The registry is a guardrail + audit signal, not a sandbox (same limit
# as the hook's other rules).
param([string]$Role = "", [string]$Slug = "", [string]$Label = "", [switch]$Discover)
$ErrorActionPreference = 'Stop'

if (-not $Discover) {
  if ($Role -notin 'plane','worker','scoper','helper') {
    Write-Error "declare-role: role must be plane|worker|scoper|helper (got: $Role)"
    exit 1
  }
  if (($Role -eq 'worker') -and ($Slug -eq "")) {
    Write-Error "declare-role: worker needs a slug: declare-role.ps1 -Role worker -Slug <slug>"
    exit 1
  }
}
$Root = if ($env:WORKFLOW_ROOT) { $env:WORKFLOW_ROOT } else { (Get-Item $PSScriptRoot).Parent.Parent.Parent.FullName }

# Slug resolution at DECLARE (v6.5 §8.2): an exact .history\<slug> wins;
# else a unique .history\*-<slug> (short slug minus the YYYY-MM-DD-
# prefix) resolves; zero matches or ambiguous → refuse.
if (($Role -eq 'worker') -and ($Slug -ne "")) {
  $taskDir = Join-Path (Join-Path $Root '.history') $Slug
  if (-not (Test-Path $taskDir -PathType Container)) {
    $cands = @(Get-ChildItem (Join-Path $Root '.history') -Directory | Where-Object { $_.Name -like "*-$Slug" } | ForEach-Object { $_.Name })
    if ($cands.Count -eq 1) {
      "declare-role: slug '$Slug' resolved to '$($cands[0])'"
      $Slug = $cands[0]
    } elseif ($cands.Count -eq 0) {
      Write-Error "declare-role: no such task: $Slug — check the slug (no .history\<slug> and no .history\*-<slug>)"
      exit 1
    } else {
      Write-Error "declare-role: ambiguous slug '$Slug' — matches: $($cands -join ', '); use the full slug"
      exit 1
    }
  }
}

# Toolhelp32 bindings - the CIM-free process table (see the header).
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WorkflowToolhelp {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  public struct PROCESSENTRY32 {
    public uint dwSize;
    public uint cntUsage;
    public uint th32ProcessID;
    public IntPtr th32DefaultHeapID;
    public uint th32ModuleID;
    public uint cntThreads;
    public uint th32ParentProcessID;
    public int pcPriClassBase;
    public uint dwFlags;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string szExeFile;
  }
  [DllImport("kernel32.dll", SetLastError = true)]
  public static extern IntPtr CreateToolhelp32Snapshot(uint dwFlags, uint th32ProcessID);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  public static extern bool Process32FirstW(IntPtr hSnapshot, ref PROCESSENTRY32 lppe);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  public static extern bool Process32NextW(IntPtr hSnapshot, ref PROCESSENTRY32 lppe);
  [DllImport("kernel32.dll", SetLastError = true)]
  public static extern bool CloseHandle(IntPtr hObject);
}
"@

$AgentImagePattern = '^(claude|codex)(\.exe)?$'

function Get-ProcessTable {
  # pid -> @{ ParentProcessId; ImageName }, from one snapshot.
  $snap = [WorkflowToolhelp]::CreateToolhelp32Snapshot(0x2, 0)
  if ($snap -eq [IntPtr]::Zero -or $snap.ToInt64() -eq -1) { return @{} }
  $table = @{}
  try {
    $entry = New-Object WorkflowToolhelp+PROCESSENTRY32
    $entry.dwSize = [Runtime.InteropServices.Marshal]::SizeOf($entry)
    if ([WorkflowToolhelp]::Process32FirstW($snap, [ref]$entry)) {
      do {
        $table[[int]$entry.th32ProcessID] = @{
          ParentProcessId = [int]$entry.th32ParentProcessID
          ImageName       = $entry.szExeFile
        }
      } while ([WorkflowToolhelp]::Process32NextW($snap, [ref]$entry))
    }
  } finally { [void][WorkflowToolhelp]::CloseHandle($snap) }
  return $table
}

function Find-AgentPid([int]$StartPid, $ProcessTable) {
  # Walk ancestors; a dead/reparented link ends the walk.
  $cur = $StartPid
  $hops = 0
  while ($cur -gt 1 -and $ProcessTable.ContainsKey($cur) -and $hops -lt 256) {
    $parent = $ProcessTable[$cur].ParentProcessId
    if ($parent -le 0 -or -not $ProcessTable.ContainsKey($parent)) { break }
    if ($ProcessTable[$parent].ImageName -match $AgentImagePattern) { return $parent }
    $cur = $parent
    $hops++
  }
  return 0
}

# Find the agent CLI pid: DECLARE_ROLE_PID overrides (selftest); else walk
# the parent chain from this PowerShell process until an image name matches.
# DECLARE_ROLE_SESSION (selftest only) forces the session path: the pid
# walk is skipped and the value is used as the session key.
$AgentPid = 0
$AgentImage = ''
if ($env:DECLARE_ROLE_PID) { $AgentPid = [int]$env:DECLARE_ROLE_PID }
elseif (-not $env:DECLARE_ROLE_SESSION) {
  $pt = Get-ProcessTable
  $AgentPid = Find-AgentPid -StartPid $PID -ProcessTable $pt
  if (($AgentPid -gt 0) -and $pt.ContainsKey($AgentPid)) { $AgentImage = $pt[$AgentPid].ImageName }
}
# Session-id fallback (v6.6.4): when the pid walk fails (Codex sandbox),
# use the session id as the registry key. Sanitize to [A-Za-z0-9._-];
# reject empty. Only error out when BOTH are unavailable.
$SessionKey = ''
if ($env:DECLARE_ROLE_SESSION) { $SessionKey = ($env:DECLARE_ROLE_SESSION -replace '[^A-Za-z0-9._-]', '') }
elseif ($AgentPid -le 0) {
  $rawSession = if ($env:CODEX_THREAD_ID) { $env:CODEX_THREAD_ID } elseif ($env:CODEX_SESSION_ID) { $env:CODEX_SESSION_ID } else { '' }
  $SessionKey = ($rawSession -replace '[^A-Za-z0-9._-]', '')
}
if ($AgentPid -le 0 -and -not $SessionKey) {
  Write-Error "declare-role: no agent CLI process found (no ancestor process is claude/codex) and no Codex session id (CODEX_THREAD_ID / CODEX_SESSION_ID) - are you running inside an agent session?"
  exit 1
}
$regName = if ($AgentPid -gt 0) { "$AgentPid" } else { "session-$SessionKey" }
$keyDesc = if ($AgentPid -gt 0) { "agent pid $AgentPid" } else { "session $SessionKey" }
if ($Discover) {
  if ($AgentPid -gt 0) { "agent-pid=$AgentPid" } else { "session=$SessionKey" }
  exit 0
}
$sessionsDir = Join-Path $Root '.history\_sessions'
New-Item -ItemType Directory -Force -Path $sessionsDir | Out-Null
# Role-change block (v6.6.1 §53/5): refuse re-declaring a DIFFERENT
# role once one is registered for this key (pid or session). Same-role
# re-declaration stays idempotent (the file is rewritten with the same role).
$regFile = Join-Path $sessionsDir $regName
if (Test-Path $regFile) {
  $existing = (Get-Content $regFile -ErrorAction SilentlyContinue | Where-Object { $_ -match '^role=' } | Select-Object -First 1) -replace '^role=', ''
  if ($existing -and ($existing -ne $Role)) {
    Write-Error "declare-role: role already declared as '$existing' for this session ($keyDesc) - roles cannot be changed; start a new session for a different role"
    exit 1
  }
}
# Harness contract: (pid, harness) is the composite session key. Codex is
# detected by its session env vars or a codex agent image; otherwise Claude.
# For Codex the 'pid' is the thread id (CODEX_THREAD_ID); for Claude it is
# the process id from the pid walk.
$SessionId = if ($env:CODEX_THREAD_ID) { $env:CODEX_THREAD_ID } elseif ($env:CODEX_SESSION_ID) { $env:CODEX_SESSION_ID } else { '' }
$Harness = if ($SessionId -or ($AgentImage -match '^codex(\.exe)?$')) { 'codex' } else { 'claude' }
$PidField = if ($AgentPid -gt 0) { "$AgentPid" } else { $SessionKey }
$content = "role=$Role"
if ($Role -eq 'worker') { $content += "`nslug=$Slug" }
if (($Role -eq 'worker') -and ($Label -ne "")) { $content += "`nlabel=$Label" }
$content += "`nharness=$Harness"
$content += "`npid=$PidField"
if ($SessionId) { $content += "`nsession=$SessionId" }
$tmp = Join-Path $sessionsDir ".tmp.$PID"
Set-Content -Path $tmp -Value $content -Encoding Ascii -NoNewline
Move-Item -Path $tmp -Destination $regFile -Force
"declare-role: role=$Role$(if ($Slug) { " slug=$Slug" })$(if ($Label) { " label=$Label" }) harness=$Harness ($keyDesc)"
