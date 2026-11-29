# shutdown.ps1 — one-call, fire-and-forget control-plane shutdown (v6.6.2, Windows).
#
# Mirrors linux shutdown.sh (v6.3.1). The v6.1 procedure made the plane
# poll every task's workers.md about once a minute for up to 30 minutes
# to verify that every worker had released. That verification bought
# nothing: a worker that obeys the signal commits and writes its B3
# checkpoint whether or not the plane watches; a worker that does not
# obey cannot be stopped by the plane anyway (the hook blocks
# agent-side kills) — the human closes or kills it; a claim left
# unreleased is picked up by the next boot's STALE sweep, which already
# exists for exactly that case. So shutdown is now: signal everyone,
# deliver the wake, stop what the plane owns, release the lock, print
# who is still live, and exit. No wait loop, no end-state verification.
#
# Usage: powershell -File .history\_bin\windows\shutdown.ps1 [project-root] [reason]
#   1. Role check: refuses unless this session declared `plane`
#      (declare-role.ps1 -Discover finds the caller agent pid; the
#      registry entry for it must say role=plane) or holds plane.lock
#      (the lock holder pid is a live agent CLI process). Workers never
#      run it — they obey the signal.
#   2. Broadcast: writes .history/SHUTDOWN.md and one SHUTDOWN inbox row
#      in every task with a live claim (DECLARED / GRANTED / EXECUTING /
#      CHALLENGED), then nudges each such worker via the harness wake
#      (Send-HarnessWake — no tmux panes on Windows, so no direct pane
#      nudge; when no push wake exists the notice stays in the file and
#      the worker reads it on its next activation).
#   3. Stops managed servers via server.ps1 stop only (blessed path, live
#      verification) — an unverifiable server is reported, never raw-killed.
#   4. Uninstalls the runner + poll scheduled jobs, writes
#      .history/._watcher_stop (the runner/poll exit at once — the
#      filename is kept so live systems mid-migration are not broken),
#      removes the spent plane session record, appends the shutdown
#      record to SHUTDOWN.md, releases plane.lock.
#   5. Prints the still-live claims so the human knows which sessions to
#      close or kill. Unreleased claims are left for the next boot's
#      STALE handling — shutdown.ps1 never force-releases a claim.
# Exit: 0 = shutdown signalled and plane-side teardown done · 2 = refused.
param([string]$Root = "", [string]$Reason = "operator shutdown")
$ErrorActionPreference = 'Continue'
if (-not $Root) { $Root = (Join-Path $PSScriptRoot '..\..\..' | Resolve-Path).Path }
Set-Location $Root
if (-not (Test-Path .history)) { "SHUTDOWN-FAIL: no .history/ under $Root — run init.ps1 first"; exit 2 }
$Bin = $PSScriptRoot
# Shared claim-row parser (v6.5, L-C4) + harness wake helper — sourced
# before any parsing or waking.
. (Join-Path $Bin 'claim-rows.ps1')
. (Join-Path $Bin 'wake.ps1')

# 1. role check — caller first (declare-role.ps1 -Discover), lock holder second
$AgentPid = 0
$disc = & powershell -File (Join-Path $Bin 'declare-role.ps1') -Discover 2>$null | Out-String
if ($disc -match 'agent-pid=(\d+)') { $AgentPid = [int]$Matches[1] }
$role = ""
if ($AgentPid -gt 0) {
  $reg = Join-Path $Root ".history\_sessions\$AgentPid"
  if (Test-Path $reg) {
    $role = (Get-Content $reg -ErrorAction SilentlyContinue | Where-Object { $_ -match '^role=' } | Select-Object -First 1) -replace '^role=', ''
  }
}
if ($role -ne "") {
  if ($role -ne "plane") {
    Write-Error "SHUTDOWN-REFUSED: this session declared role=$role — only the control plane runs shutdown; run it in the plane session"
    exit 2
  }
} else {
  $holder = ""
  if (Test-Path .history\plane.lock) {
    $line = Get-Content .history\plane.lock -ErrorAction SilentlyContinue | Where-Object { $_ -match '^host:pid\s+' } | Select-Object -First 1
    if ($line) {
      $m = [regex]::Match($line, '[A-Za-z0-9_-]+:\d+')
      if ($m.Success) { $holder = $m.Value }
    }
  }
  $hpid = 0
  if ($holder -match ':(\d+)$') { $hpid = [int]$Matches[1] }
  $holderOk = $false
  if ($hpid -gt 0) {
    $hp = Get-Process -Id $hpid -ErrorAction SilentlyContinue
    if ($hp -and ($hp.ProcessName -match '^(claude|codex)$')) { $holderOk = $true }
  }
  if (-not $holderOk) {
    Write-Error "SHUTDOWN-REFUSED: no declared plane role and plane.lock's holder is not a live agent process — run it in the plane session"
    exit 2
  }
}
"== shutdown: $Reason"

# 2. broadcast + harness nudges
$ts = (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss UTC')
$byLine = if ($AgentPid -gt 0) { "$env:COMPUTERNAME:$AgentPid" } else { "lock-holder $holder" }
@(
"SHUTDOWN — $Reason"
"at $ts by plane $byLine"
"mode: fire-and-forget (v6.3.1) — no release verification; unreleased claims go to the next boot's STALE sweep"
) | Set-Content -Path .history\SHUTDOWN.md
$liveList = @()
foreach ($td in Get-ChildItem .history -Directory) {
  if ($td.Name -like '_*') { continue }
  $wm = Join-Path $td.FullName 'workers.md'
  if (-not (Test-Path $wm)) { continue }
  $slug = $td.Name
  $rows = @(Get-ClaimRows $wm | Where-Object { (($_.Status -split ' ')[0]) -match '^(DECLARED|GRANTED|EXECUTING|CHALLENGED)$' })
  if ($rows.Count -eq 0) { continue }
  $inbox = Join-Path $td.FullName 'inbox.md'
  Add-Content -Path $inbox -Value "`nSHUTDOWN — $Reason (at $ts)"
  $short = $slug -replace '^[0-9]{4}-[0-9]{2}-[0-9]{2}-', ''
  Send-HarnessWake 'worker' $slug "shutdown: SHUTDOWN signalled for $short — checkpoint, release your claim, stop" | Out-Null
  foreach ($row in $rows) {
    $liveList += "  still live: $slug #$($row.Num) $($row.Worker) | $($row.Phase) | $($row.Status)"
  }
}
"broadcast: SHUTDOWN.md + inbox rows written"

# 3. servers — blessed path only
foreach ($td in Get-ChildItem .history -Directory) {
  if ($td.Name -like '_*') { continue }
  $wm = Join-Path $td.FullName 'workers.md'
  if (-not (Test-Path $wm)) { continue }
  $slug = $td.Name
  $short = $slug -replace '^[0-9]{4}-[0-9]{2}-[0-9]{2}-', ''
  $st = & powershell -File (Join-Path $Bin 'server.ps1') $short status 2>&1 | Out-String
  if ($LASTEXITCODE -eq 0) {
    "server ${short}: running — stopping"
    $sout = & powershell -File (Join-Path $Bin 'server.ps1') $short stop 2>&1 | Out-String
    foreach ($l in ($sout -split "`n")) { if ($l.Trim() -ne '') { "  $l" } }
  } elseif ($LASTEXITCODE -eq 2) {
    "server ${short}: UNVERIFIED ($($st.Trim())) — left running, reported, never raw-killed"
  }
}

# 4. scheduled jobs stop, stop marker, session record, lock
$rout = & powershell -File (Join-Path $Bin 'runner.ps1') -Uninstall 2>&1 | Out-String
"runner: $($rout.Trim())"
if ($LASTEXITCODE -ne 0) { "runner: uninstall failed — remove the scheduled job by hand" }
$pout = & powershell -File (Join-Path $Bin 'plane-poll.ps1') -Uninstall 2>&1 | Out-String
"poll: $($pout.Trim())"
if ($LASTEXITCODE -ne 0) { "poll: uninstall failed — remove the scheduled job by hand" }
New-Item -ItemType File -Path .history\._watcher_stop -Force | Out-Null
if (Test-Path .history\._plane_session) { Remove-Item -Force .history\._plane_session }
@(
"record: $ts"
if ($liveList.Count -gt 0) { "claims still live at exit (human closes/kills these sessions):"; $liveList } else { "claims still live at exit: none" }
) | Add-Content -Path .history\SHUTDOWN.md
$lout = & powershell -File (Join-Path $Bin 'lock.ps1') release 2>&1 | Out-String
"lock: $($lout.Trim())"
"runner + poll: scheduled jobs removed, stop marker written (they exit on it); plane session record removed; plane.lock released"

# 5. report
if ($liveList.Count -gt 0) {
  "== still live — close or kill these sessions yourself:"
  $liveList
} else {
  "== no live claims"
}
"== shutdown done (fire-and-forget). The runner + poll jobs are removed by shutdown.ps1 itself; end this session."
exit 0
