# clock.ps1 — the SITUATIONAL push-wake cycle (Windows). One cycle, then exit;
# the scheduler (Task Scheduler, every 3 min) is the loop.
# The clock is a situational protocol, NOT the default: install it only
# when the situation supports a push wake (a working harness CLI —
# `codex queue` on Codex). The GENERAL mechanism is the watcher — it is
# always installed. The clock adds the push wake and prompt delivery on
# top of the watcher where a push is supported. No watcher on Windows: the cycle's output IS the signal —
# the plane session reads the notice file (.history/_runner-notices.md) on
# its next activation. One cycle:
#   1. tick.ps1 -Plane -Diff (hard-fails on an unresolvable slug) → on a
#      non-empty diff, append a notice (kind=diff, summary AND content)
#      to .history/_runner-notices.md, attempt the harness wake
#      (codex queue on Codex), and regenerate the board.
#   2. Overdue check — WAITING/BLOCKED rows older than STALE_AFTER, oldest
#      first → a notice (kind=overdue) + a harness wake. This is what
#      catches a dead plan-review / §3.1 / test-result-review sub-agent:
#      its WAITING row ages with no verdict (the spawn-and-watch rule,
#      control-plane-pm.md §2 — the spawner re-dispatches once, then
#      escalates). It also enforces B-5 (BLOCKED rows answered within one
#      watcher cycle).
#   3. Time-based scans (stale / relays) when due.
# The clock makes state VISIBLE consistently; it does not make state
# CORRECT. Boundary: visibility, not correctness.
# Usage: powershell -File .history\_bin\windows\clock.ps1 [-StaleNow] [-RelaysNow] [-Install] [-Uninstall]
#   -Install: register the Task Scheduler job (every 3 min, named
#     workflow-clock-<root-hash>, idempotent). -Uninstall: remove it.
#   No switches = one cycle. -StaleNow / -RelaysNow force those scans.
# Env: CLOCK_DISABLE=1 (skip the cycle); STALE_AFTER (default 1800). (RUNNER_DISABLE still honored, deprecated.)
# Exit 0 = cycle done (or stop marker present); exit 1 = tick failed /
# bad args / no .history/.
param([switch]$StaleNow, [switch]$RelaysNow, [switch]$Install, [switch]$Uninstall)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..\..\..')
$Root = (Get-Item '.').FullName
$StateDir = '.history\._runner_state'
$LogFile = '.history\_runner.log'
$ScheduleDir = Join-Path $StateDir 'schedule'
. (Join-Path $PSScriptRoot 'notices.ps1')
. (Join-Path $PSScriptRoot 'wake.ps1')

function Write-ClockLog([string]$msg) {
  $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg"
  Add-Content -Path $LogFile -Value $line -ErrorAction SilentlyContinue
  $line
}

function Get-TaskName {
  $bytes = [System.Text.Encoding]::UTF8.GetBytes($Root)
  $hash = [System.BitConverter]::ToString((New-Object System.Security.Cryptography.SHA256Managed).ComputeHash($bytes)).Replace('-','').Substring(0,12).ToLower()
  return "workflow-clock-$hash"
}

function Invoke-RegenBoard {
  # regen_board — keep the static board fresh (track G; v6.4: + task pages).
  # board.html and board/ are outside tick's diff, so this write cannot
  # self-trigger a new cycle. Never fails the cycle: log and continue.
  & (Join-Path $PSScriptRoot 'board.ps1') 2>&1 | Out-Null
  if ($?) { Write-ClockLog "board regenerated" }
  else { Write-ClockLog "board regen failed — static board.html is stale; serve mode still regenerates per GET" }
}

if ($Install) {
  try {
    $name = Get-TaskName
    $existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($existing) { "clock: already scheduled ($name)"; exit 0 }
    # Headless (v6.6.1 §53/3): -WindowStyle Hidden so no console window
    # pops up and disappears during the user's work.
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Root\.history\_bin\windows\clock.ps1`"" -WorkingDirectory $Root
    # Finite repetition: [TimeSpan]::MaxValue serializes to
    # P99999999DT23H59M59S, which Task Scheduler rejects on Windows 11
    # (the v6.6 migration found it live — hand-registered with 3650
    # days). 3650 days (~10 years) is effectively "forever" for a
    # scheduled task and is accepted. Same in watcher.ps1.
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 3) -RepetitionDuration (New-TimeSpan -Days 3650)
    # S4U principal (v6.6.2): the task runs in the background with no
    # window and no stored password — this is the console-flash fix.
    # -WindowStyle Hidden alone does NOT prevent the flash: the task
    # is registered with an InteractiveToken logon, so the console
    # window is created before the host starts and Hidden only applies
    # after (helper report 2026-11-29). S4U runs without an interactive
    # session, so no window exists at all. Hidden is kept as
    # belt-and-braces. Registering an S4U principal needs an elevated
    # shell at install time; the selftest gates the registration
    # statically — no live runtime proof is claimed here (no PowerShell
    # host on the build machine).
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Limited
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Description "Multi-agent workflow clock (v6.6.2) for $Root — one cycle every 3 min" | Out-Null
    "clock: scheduled every 3 min (Task Scheduler, $name)"
    exit 0
  } catch {
    Write-Error "clock: Task Scheduler install failed ($($_.Exception.Message)) — register the job by hand"
    exit 1
  }
}
if ($Uninstall) {
  try {
    $name = Get-TaskName
    $existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if (-not $existing) { "clock: no scheduled job ($name)"; exit 0 }
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    "clock: scheduled job removed ($name)"
    exit 0
  } catch {
    Write-Error "clock: Task Scheduler uninstall failed ($($_.Exception.Message))"
    exit 1
  }
}

# --- one cycle ---------------------------------------------------------------
# v6.1 shutdown: a stop marker means the plane shut down — do not start
# (checked before any state write, so a stillborn clock leaves no state).
# The filename is KEPT (renaming would break live systems mid-migration);
# it is now the clock stop marker.
if (Test-Path '.history\._watcher_stop') { Write-ClockLog "stop marker present — clock not starting"; exit 0 }
if ($env:CLOCK_DISABLE -eq '1' -or $env:RUNNER_DISABLE -eq '1') { Write-ClockLog "clock disabled (CLOCK_DISABLE/RUNNER_DISABLE=1) — cycle skipped"; exit 0 }
if (-not (Test-Path '.history')) { Write-Error "clock: no .history/ under $Root (run init first)"; exit 1 }

New-Item -ItemType Directory -Force -Path $StateDir,$ScheduleDir | Out-Null
$now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
$staleEvery = if ($env:STALE_SCAN_EVERY) { [int]$env:STALE_SCAN_EVERY } elseif ($env:STALE_AFTER) { [int]$env:STALE_AFTER } else { 1800 }
$relaysEvery = if ($env:RELAY_SCAN_EVERY) { [int]$env:RELAY_SCAN_EVERY } elseif ($env:RELAY_STALE) { [int]$env:RELAY_STALE } else { 1800 }

function Test-Due($name, $interval, $force) {
  if ($force) { return $true }
  $marker = Join-Path $ScheduleDir $name
  if (-not (Test-Path $marker)) { return $true }
  $previous = 0L
  $raw = Get-Content $marker -Raw
  if (-not [long]::TryParse($raw.Trim(), [ref]$previous)) { return $true }
  return (($now - $previous) -ge $interval)
}

# 1. diff probe — tick -Plane refreshes the lock only while a live plane
#    session holds it (pid-gated, v6.6.2); a scheduled cycle never refreshes
$tickOut = & (Join-Path $PSScriptRoot 'tick.ps1') -Plane -Diff 2>&1 | Out-String
if ($LASTEXITCODE -ne 0) {
  Write-ClockLog "tick -Plane -Diff failed (rc=$LASTEXITCODE): $tickOut"
  exit 1
}
$diffLines = ($tickOut -split "`n") | Where-Object { $_ -notmatch '^POLL-RATE' -and $_.Trim() -ne '' }
if ($diffLines.Count -eq 0) { Write-ClockLog "empty diff — no wake" }
else {
  Write-ClockLog "non-empty diff: $($diffLines[0])"
  Add-Notice 'plane' 'diff' 'plane-wake: .history changed' $tickOut
  Send-HarnessWake 'plane' '' 'plane-wake: .history changed' | Out-Null
  Invoke-RegenBoard
}

# 2. overdue check — WAITING/BLOCKED rows older than STALE_AFTER, oldest first
function Get-SinceAge([string]$hhmm) {
  $parts = $hhmm -split ':'
  $target = (Get-Date).Date.AddHours([int]$parts[0]).AddMinutes([int]$parts[1])
  if ($target -gt (Get-Date)) { $target = $target.AddDays(-1) }
  return [int]((Get-Date) - $target).TotalSeconds
}
$staleAfter = if ($env:STALE_AFTER) { [int]$env:STALE_AFTER } else { 1800 }
$overdueCount = 0; $oldestAge = -1; $oldestMsg = ""
foreach ($td in Get-ChildItem .history -Directory) {
  $wl = Join-Path $td.FullName 'worklog.md'
  if (-not (Test-Path $wl)) { continue }
  $states = Select-String -Path $wl -Pattern '^(- )?state: ' | Select-Object -Last 1
  if (-not $states) { continue }
  $last = $states.Line
  if ($last -notmatch '^(- )?state: (WAITING|BLOCKED)') { continue }
  $kind = if ($last -match 'kind:([^ ]+)') { $Matches[1] } else { '' }
  if ($last -notmatch 'since:([0-9]{2}:[0-9]{2})') { continue }
  $age = Get-SinceAge $Matches[1]
  if ($age -le $staleAfter) { continue }
  $overdueCount++
  if ($age -gt $oldestAge) {
    $oldestAge = $age
    $body = ($last -replace '^(- )?state: ', '') -replace ' since:.*$', ''
    $oldestMsg = "$($td.Name) $body (${age}s)"
  }
}
if ($overdueCount -eq 0) { Write-ClockLog "overdue check: none" }
else {
  Write-ClockLog "overdue check: $overdueCount overdue — oldest: $oldestMsg"
  Add-Notice 'plane' 'overdue' "clock-overdue: $oldestMsg ($overdueCount overdue)"
  Send-HarnessWake 'plane' '' "clock-overdue: $oldestMsg ($overdueCount overdue)" | Out-Null
}

# 3. time-based scans when due
if (Test-Due 'stale' $staleEvery $StaleNow) {
  & (Join-Path $PSScriptRoot 'stale.ps1')
  if (-not $?) { exit 1 }
  Set-Content -Path (Join-Path $ScheduleDir 'stale') -Value $now
}
if (Test-Due 'relays' $relaysEvery $RelaysNow) {
  & (Join-Path $PSScriptRoot 'relays.ps1')
  if (-not $?) { exit 1 }
  Set-Content -Path (Join-Path $ScheduleDir 'relays') -Value $now
}
exit 0
