# init.ps1 — project-level workflow init for v6, Windows mirror of init.sh.
# Same steps, same receipt, same exit codes. PowerShell 5+.
# Usage: powershell -File .history\_bin\windows\init.ps1 [-Harness codex|claude] [-Root <project-root>] [-CheckOnly]
#   Codex is the default harness. -CheckOnly runs the floor check (no writes).
# Modes: fresh (no .history\TASK_LIST.md) or existing (repair / upgrade-detect —
# nothing adapted is overwritten; adapted files are FLAGGED). api-config.env
# is NEVER overwritten. Symlinks on Windows need Developer Mode or admin;
# a failed symlink is FLAGGED with a manual step, not fatal.
# Windows-native init. The Claude hook smoke test runs only with -Harness
# claude and a working Bash runtime; Codex enforcement is the PowerShell
# guard (.agent/hooks/domain-guard.ps1 via .codex/hooks.json PreToolUse).
param([string]$Root = "", [switch]$CheckOnly,
  [ValidateSet("codex","claude")][string]$Harness = "codex")
Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"

if ($Root -eq "") { $Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path }
else { $Root = (Resolve-Path $Root).Path }
$created = @(); $kept = @(); $flagged = @(); $degraded = @()
function Add-Created([string]$m) { $script:created += "  created: $m" }
function Add-Kept([string]$m) { $script:kept += "  kept: $m" }
function Add-Flagged([string]$m) { $script:flagged += "  flagged: $m" }
function Add-Degraded([string]$m) { $script:degraded += "  degraded: $m" }

# --- floor check (before any write) ---------------------------------------
"== floor check (windows/$Harness) — $Root"
$hardFail = ""
if (Get-Command git -ErrorAction SilentlyContinue) { "  ok: git $((git --version).Split()[-1])" }
else { $hardFail = "git not found" }
if ($hardFail -eq "") {
  git -C $Root rev-parse --is-inside-work-tree 2>$null | Out-Null
  if ($LASTEXITCODE -eq 0) { "  ok: $Root is inside a git work tree" }
  else { $hardFail = "$Root is not inside a git work tree (workflow needs git worktrees/branches)" }
}
$pkgTemplates = Join-Path $PSScriptRoot "..\..\_templates"
$tplOk = ""
foreach ($td in @("$Root\.history\_templates", $pkgTemplates)) {
  if ((Test-Path "$td\TASK_LIST.template.md") -and (Test-Path "$td\api-index.template.md") -and (Test-Path "$td\intake.template.md") -and (Test-Path "$td\plan.template.md")) { $tplOk = $td; break }
}
if ($tplOk -ne "") { "  ok: package templates present" }
else { $hardFail = "package templates missing under $Root\.history\_templates (incomplete package copy)" }

$pythonVersion = ""
# Never trust Get-Command alone: a Store execution-alias stub resolves
# but throws when invoked non-interactively, so verify by running it
# and requiring a real `Python 3` version line (report C3).
foreach ($pythonCommand in "python3","python") {
  if (-not (Get-Command $pythonCommand -ErrorAction SilentlyContinue)) { continue }
  try {
    $pythonOutput = & $pythonCommand --version 2>$null | Select-Object -First 1
    if ($pythonOutput -and ($pythonOutput -match 'Python 3')) { $pythonVersion = [string]$pythonOutput; break }
  } catch { }
}
if ((-not $pythonVersion) -and (Get-Command py -ErrorAction SilentlyContinue)) {
  # `py` launcher (ships with python.org installs, not the Store stubs).
  foreach ($pyArg in @('-3','')) {
    try {
      if ($pyArg -eq '') { $pyOutput = & py --version 2>$null | Select-Object -First 1 }
      else { $pyOutput = & py $pyArg --version 2>$null | Select-Object -First 1 }
      if ($pyOutput -and ($pyOutput -match 'Python 3')) { $pythonVersion = [string]$pyOutput; break }
    } catch { }
  }
}
if (-not $pythonVersion) {
  # Off-PATH installs: the per-user PythonCore layout
  # %LOCALAPPDATA%\Python\pythoncore-<ver>-64\python.exe.
  foreach ($cand in (Get-ChildItem "$env:LOCALAPPDATA\Python\pythoncore-*\python.exe" -ErrorAction SilentlyContinue)) {
    try {
      $candOutput = & $cand.FullName --version 2>$null | Select-Object -First 1
      if ($candOutput -and ($candOutput -match 'Python 3')) { $pythonVersion = [string]$candOutput; break }
    } catch { }
  }
}
if (-not $pythonVersion) {
  # `where.exe` can surface a real python the Get-Command path missed;
  # skip WindowsApps entries (Store alias stubs, not a runtime).
  try {
    foreach ($w in (where.exe python 2>$null)) {
      if ($w -like '*WindowsApps*') { continue }
      $wOutput = & $w --version 2>$null | Select-Object -First 1
      if ($wOutput -and ($wOutput -match 'Python 3')) { $pythonVersion = [string]$wOutput; break }
    }
  } catch { }
}
if ($pythonVersion) { "  ok: $pythonVersion" }
else { Add-Degraded "Python runtime unavailable — Python-based optional tools and the Claude hook JSON parser are unavailable" }
if ($Harness -eq "claude") {
  if (Get-Command claude -ErrorAction SilentlyContinue) {
    $verText = (claude --version 2>$null | Select-String -Pattern "[0-9]+\.[0-9]+\.[0-9]+" | ForEach-Object { $_.Matches[0].Value } | Select-Object -First 1)
    "  ok: claude CLI present$(if ($verText) { " (version $verText)" })"
    if ($verText) {
      if ([version]$verText -ge [version]"2.1.150") { "  ok: claude >= 2.1.150 (PreToolUse verified on 2.1.150)" }
      else { Add-Degraded "claude $verText < 2.1.150 — PreToolUse hooks unverified on this version; live-probe before trusting the hook" }
    }
  } else { Add-Degraded "claude CLI not found — Claude hooks cannot fire" }
} elseif ((Test-Path "$Root\AGENTS.md") -and (Select-String -Path "$Root\AGENTS.md" -Pattern "workflow-pointer: v6 begin" -Quiet)) {
  "  ok: Codex AGENTS.md entrypoint present"
} else { Add-Degraded "AGENTS.md Codex entrypoint missing — Codex will not load this workflow automatically" }
if (Get-Command tmux -ErrorAction SilentlyContinue) { "  ok: tmux present (plane session host)" }
else { Add-Degraded "tmux missing — no tmux push wake; the polling (Task Scheduler, every 30 min) is the wake" }
Add-Degraded "no file-watcher tool on Windows — the polling (Task Scheduler, every 30 min) is the wake; register it before declaring boot complete"
if (Test-Path "$Root\.history\_bin\windows\server.ps1") { "  ok: server.ps1 present (server lifecycle available)" }
else { Add-Degraded "server.ps1 missing — server lifecycle (track F) unavailable" }
if ((Test-Path "$Root\.history\_bin\windows\declare-role.ps1") -or (Test-Path (Join-Path $PSScriptRoot "declare-role.ps1"))) { "  ok: declare-role.ps1 present (session-declared roles available)" }
else { $hardFail = "declare-role.ps1 missing under $Root\.history\_bin\windows\ and beside the init script (incomplete package copy)" }

# UTF-8 BOM gate (v6.6.2): Windows PowerShell 5.1 decodes a BOM-less
# .ps1 as ANSI — an em dash becomes a quote delimiter and the file fails
# to parse (helper report 2026-11-29: api.ps1 6 errors, boot.ps1 18, 0
# with BOM). Every .ps1 in the package must start with EF BB BF. A
# BOM-less file is a broken package copy, not a degraded install.
$bomBad = @()
foreach ($ps in @(Get-ChildItem $PSScriptRoot -Filter *.ps1 -ErrorAction SilentlyContinue) + @(Get-Item "$Root\.agent\hooks\domain-guard.ps1" -ErrorAction SilentlyContinue) + @(Get-Item "$Root\run-server-matrix.ps1" -ErrorAction SilentlyContinue)) {
  if (-not $ps) { continue }
  $head = [System.IO.File]::ReadAllBytes($ps.FullName)
  if (($head.Count -lt 3) -or ($head[0] -ne 0xEF) -or ($head[1] -ne 0xBB) -or ($head[2] -ne 0xBF)) { $bomBad += $ps.FullName }
}
if ($bomBad.Count -gt 0) { $hardFail = "BOM-less .ps1 files (PowerShell 5.1 misreads them): $($bomBad -join ', ') — re-save as UTF-8 with BOM" }
else { "  ok: every package .ps1 carries a UTF-8 BOM" }

# agent-config dir: the package ships .agent/; a Claude install maps it
# to .claude/ (section 6 copies it). The smoke test reads whichever
# is present — .agent on a fresh package copy, .claude once installed.
$agentSrc = if (Test-Path "$Root\.agent") { "$Root\.agent" } else { "$Root\.claude" }
$hook = "$agentSrc\hooks\domain-guard.sh"
if ($Harness -eq "codex") {
  # Codex enforcement is the PowerShell guard via .codex/hooks.json
  # (PreToolUse → domain-guard.ps1, JSON deny + exit 0). The hook is
  # trust-gated: the human trusts it once in the TUI (/hooks).
  $codexGuard = "$Root\.agent\hooks\domain-guard.ps1"
  $codexHooks = "$Root\.codex\hooks.json"
  if ((Test-Path $codexGuard) -and (Test-Path $codexHooks) -and
      (Select-String -Path $codexGuard -Pattern 'permissionDecision' -Quiet) -and
      (Select-String -Path $codexHooks -Pattern 'domain-guard.ps1' -Quiet) -and
      (Select-String -Path $codexHooks -Pattern 'commandWindows' -Quiet)) {
    "  ok: Codex guard wired (domain-guard.ps1 + .codex/hooks.json PreToolUse)"
  } else {
    Add-Degraded "Codex guard not wired — .agent/hooks/domain-guard.ps1 + .codex/hooks.json PreToolUse missing (Codex runs without domain/process enforcement until the adoption scaffolds them)"
  }
} elseif ((Test-Path $hook) -and (Select-String -Path "$agentSrc\settings.json" -Pattern "PreToolUse" -Quiet)) {
  if (Get-Command bash -ErrorAction SilentlyContinue) {
    $wt = "$Root\.worktree\__init_probe__"
    # HOOK_AGENT_PID is a synthetic pid (no such process): it pins the hook to
    # the registry lookup for that pid (which finds nothing, so the hook uses
    # the WORKFLOW_ROLE/WORKFLOW_SLUG env vars below) instead of walking up
    # from init's own parent process, which is not an agent session.
    $env:HOOK_AGENT_PID = "4194304"; $env:WORKFLOW_ROOT = $Root; $env:WORKFLOW_ROLE = "worker"; $env:WORKFLOW_SLUG = "__init_probe__"
    '{"tool_name":"Edit","tool_input":{"file_path":"' + "$wt\src\X.java" + '"},"cwd":"' + $wt + '"}' | & bash $hook 2>$null; $rcIn = $LASTEXITCODE
    '{"tool_name":"Edit","tool_input":{"file_path":"' + "$Root\README.md" + '"},"cwd":"' + $Root + '"}' | & bash $hook 2>$null; $rcOut = $LASTEXITCODE
    Remove-Item Env:\HOOK_AGENT_PID, Env:\WORKFLOW_ROOT, Env:\WORKFLOW_ROLE, Env:\WORKFLOW_SLUG -ErrorAction SilentlyContinue
    if (($rcIn -eq 0) -and ($rcOut -eq 2)) { "  ok: hook smoke test passed (allows in-domain, blocks out-of-domain)" }
    else { Add-Degraded "hook smoke test failed (in=$rcIn out=$rcOut) — hooks inert until fixed" }
  } else { Add-Degraded "hook smoke test skipped — no bash on this machine; verify the hook on a bash host" }
} else { Add-Degraded "hook or settings.json wiring missing — hooks inert; workflow runs polling-only until wired" }

if ($hardFail -ne "") { "INIT-ABORTED: $hardFail" | Out-String; exit 1 }
if ($CheckOnly) {
  if ($degraded.Count -gt 0) { "floor: HARD floor met, soft gaps:"; $degraded } else { "floor: all checks pass" }
  # read-only preview of the gitignore/index changes init would make (no writes)
  if ((Test-Path "$Root\.gitignore") -and ((Get-Content "$Root\.gitignore" -ErrorAction SilentlyContinue) -contains ".history/")) {
    "would-migrate: root .gitignore blanket .history/ line → per-component shape (.history/* + !.history/_shared/)"
  }
  if (-not (Test-Path "$Root\.history\_shared\api-index.md")) {
    "would-create: .history\_shared\api-index.md (from template — never overwrites an existing index)"
  }
  $pointerCandidates = if ($Harness -eq "claude") { @("CLAUDE.md","AGENTS.md","GEMINI.md") } else { @("AGENTS.md","CLAUDE.md","GEMINI.md") }
  foreach ($cand in $pointerCandidates) {
    if ((Test-Path "$Root\$cand") -and (Select-String -Path "$Root\$cand" -Pattern "git carries code only" -Quiet)) {
      "would-rewrite: $cand pointer block gitignore sentence → per-component wording"; break
    }
  }
  exit 0
}

# --- template sync (v6.2): a package upgrade must deliver new templates
# (e.g. intake.template.md for /grill) to an existing install, never
# overwriting an adapted one. Source is the templates dir the floor check
# found; when it is the live _templates/ itself this is a no-op.
if (($tplOk -ne "") -and ($tplOk -ne "$Root\.history\_templates")) {
  New-Item -ItemType Directory -Force -Path "$Root\.history\_templates" | Out-Null
  foreach ($t in Get-ChildItem $tplOk -File -ErrorAction SilentlyContinue) {
    if (-not (Test-Path "$Root\.history\_templates\$($t.Name)")) {
      Copy-Item $t.FullName "$Root\.history\_templates\$($t.Name)"; Add-Created ".history\_templates\$($t.Name) (new template from package)"
    }
  }
}

# --- new-script sync (v6.5): same never-overwrite delivery for the
# scripts a package upgrade adds (claim-rows.ps1, runner.ps1, shutdown.ps1).
foreach ($s in @("claim-rows.ps1","runner.ps1","shutdown.ps1")) {
  if ((Test-Path (Join-Path $PSScriptRoot $s)) -and (-not (Test-Path "$Root\.history\_bin\windows\$s"))) {
    New-Item -ItemType Directory -Force -Path "$Root\.history\_bin\windows" | Out-Null
    Copy-Item (Join-Path $PSScriptRoot $s) "$Root\.history\_bin\windows\$s"; Add-Created ".history\_bin\windows\$s (from package)"
  }
}

# --- declare-role sync (v6.3): a package run against a separate live repo
# delivers a missing declare-role.ps1, never overwriting an existing one.
if ((Test-Path (Join-Path $PSScriptRoot "declare-role.ps1")) -and (-not (Test-Path "$Root\.history\_bin\windows\declare-role.ps1"))) {
  New-Item -ItemType Directory -Force -Path "$Root\.history\_bin\windows" | Out-Null
  Copy-Item (Join-Path $PSScriptRoot "declare-role.ps1") "$Root\.history\_bin\windows\declare-role.ps1"; Add-Created ".history\_bin\windows\declare-role.ps1 (from package)"
}

# --- mode ------------------------------------------------------------------
$mode = "fresh"
if (Test-Path "$Root\.history\TASK_LIST.md") { $mode = "existing" }
"== init ($mode) — $Root"

# --- 1. dirs ----------------------------------------------------------------
New-Item -ItemType Directory -Force -Path "$Root\.history","$Root\.worktree","$Root\.history\_bin","$Root\.history\_templates","$Root\.history\_pending","$Root\.history\_sessions" | Out-Null
Add-Kept ".history/ + .worktree/ dirs present"

# --- 2. gitignore: per-component sharing (v6 API-index track) ------------------
# A nested .gitignore cannot re-include a file whose parent dir is excluded
# (git never descends into an ignored dir), so the old blanket `.history/`
# line is gone. Root carries `.history/*` (every component local by
# default) + one negation per shared component dir; each component dir
# carries its own .gitignore. Only _shared/api-index.md is shared today —
# two layers of fail-closed.
$gi = "$Root\.gitignore"
if (-not (Test-Path $gi)) { New-Item -ItemType File -Path $gi | Out-Null }
$giLines = Get-Content $gi -ErrorAction SilentlyContinue
if ($giLines -contains ".history/") {
  # migration: remove exactly the blanket line init owns, never user lines
  ($giLines | Where-Object { $_ -ne ".history/" }) | Set-Content -Path $gi
  Add-Flagged ".gitignore blanket .history/ line migrated → per-component shape (.history/* + !.history/_shared/)"
  $giLines = Get-Content $gi -ErrorAction SilentlyContinue
}
foreach ($line in ".history/*","!.history/_shared/",".worktree/") {
  if ($giLines -contains $line) { Add-Kept ".gitignore already has $line" }
  else { Add-Content -Path $gi -Value $line; Add-Created ".gitignore += $line"; $giLines += $line }
}
# _shared/ component: its own .gitignore decides its contents — `*` plus
# the negation for the shared file. Only api-index.md is shared today.
New-Item -ItemType Directory -Force -Path "$Root\.history\_shared" | Out-Null
$sgi = "$Root\.history\_shared\.gitignore"
if (Test-Path $sgi) {
  if ((Get-Content $sgi -ErrorAction SilentlyContinue) -contains "!api-index.md") { Add-Kept ".history\_shared\.gitignore present (api-index.md shared)" }
  else { Add-Flagged ".history\_shared\.gitignore exists but does not share api-index.md — add '!api-index.md' by hand" }
} else {
  @("*", "!api-index.md") | Set-Content -Path $sgi
  Add-Created ".history\_shared\.gitignore (* + !api-index.md)"
}
# API index: seed from the template when missing (fresh or repair), never
# overwrite an existing index — it carries merged rows + provenance.
if (Test-Path "$Root\.history\_shared\api-index.md") { Add-Kept ".history\_shared\api-index.md (existing — never overwritten)" }
else {
  Copy-Item "$Root\.history\_templates\api-index.template.md" "$Root\.history\_shared\api-index.md"
  Add-Created ".history\_shared\api-index.md (from template — grows by append-on-touch)"
}

# --- 3. TASK_LIST.md ----------------------------------------------------------
if ($mode -eq "fresh") {
  Copy-Item "$Root\.history\_templates\TASK_LIST.template.md" "$Root\.history\TASK_LIST.md"
  Add-Created ".history\TASK_LIST.md (from template — fill entries at first charter)"
} else {
  Add-Kept ".history\TASK_LIST.md (existing — never overwritten)"
  # Tightened (v6.6): match only the literal `<...>` placeholder, not any
  # bare `<`. The template's entry shape legitimately carries `<slug>`,
  # `<STATUS>`, `<YYYY-MM-DD>` etc. (filled per-task at charter time, not
  # at adoption) — matching any `<` flagged every adopted install.
  if (Select-String -Path "$Root\.history\TASK_LIST.md" -Pattern "<\.\.\.>" -Quiet) { Add-Flagged "TASK_LIST.md still carries a literal <...> placeholder — finish adoption by hand" }
}

# --- 4. spec-pointer block -----------------------------------------------------
$pointerFile = ""
$pointerCandidates = if ($Harness -eq "claude") { @("CLAUDE.md","AGENTS.md","GEMINI.md") } else { @("AGENTS.md","CLAUDE.md","GEMINI.md") }
foreach ($cand in $pointerCandidates) {
  if (Test-Path "$Root\$cand") { $pointerFile = $cand; break }
}
if ($pointerFile -eq "") { $pointerFile = if ($Harness -eq "claude") { "CLAUDE.md" } else { "AGENTS.md" } }
$pointerPath = "$Root\$pointerFile"
$pointerAction = "append"  # append | rewrite | keep
if ((Test-Path $pointerPath) -and (Select-String -Path $pointerPath -Pattern "workflow-pointer: v6" -Quiet)) {
  if (Select-String -Path $pointerPath -Pattern "git carries code only" -Quiet) { $pointerAction = "rewrite" }  # old block carries the pre-per-component sentence
  else { $pointerAction = "keep" }
}
if ($pointerAction -eq "rewrite") {
  # migration: drop the old delimited block, append the new wording below
  try {
    $plines = Get-Content $pointerPath
    $keptLines = @(); $inBlock = $false
    foreach ($l in $plines) {
      if ($l -match 'workflow-pointer: v6 begin') { $inBlock = $true; continue }
      if ($l -match 'workflow-pointer: v6 end') { $inBlock = $false; continue }
      if (-not $inBlock) { $keptLines += $l }
    }
    $keptLines | Set-Content -Path $pointerPath
    Add-Flagged "$pointerFile pointer block rewritten (per-component gitignore wording)"
  } catch {
    Add-Flagged "$pointerFile pointer block rewrite failed ($($_.Exception.Message)) — rewrite the gitignore sentence by hand"
    $pointerAction = "keep"  # do not append a second block over a failed rewrite
  }
}
if ($pointerAction -ne "keep") {
  $block = @"

<!-- workflow-pointer: v6 begin — do not remove; the control plane boots from docs/workflow/ -->
This project uses the anchors-based control-plane workflow (v6).
Control plane: read docs/workflow/control-plane-instructions.md first
(anchors B1–B6 bind); workers: docs/workflow/worker-instructions.md.
The plane never edits task code; git carries code plus the shared API
index — .history/ is per-component gitignored (only
.history/_shared/api-index.md is shared), .worktree/ is gitignored
plane/worker state, local to this machine.
<!-- workflow-pointer: v6 end -->
"@
  Add-Content -Path $pointerPath -Value $block
  if ($pointerAction -eq "rewrite") { Add-Created "$pointerFile += workflow pointer block (rewritten)" }
  else { Add-Created "$pointerFile += workflow pointer block" }
} else {
  Add-Kept "$pointerFile already carries the workflow pointer block"
}

# --- 5. api-config.env (never overwrite) ---------------------------------------
if (Test-Path "$Root\.history\_bin\api-config.env") {
  Add-Kept ".history\_bin\api-config.env (existing — never overwritten)"
  if (-not (Select-String -Path "$Root\.history\_bin\api-config.env" -Pattern "^MT_BOOT_CMD=" -Quiet)) {
    Add-Flagged "api-config.env has no MT_BOOT_CMD/MT_SERVER_MATCH — add them (see api-config.template.env) by hand; server.ps1 start refuses without them"
  }
}
else {
  Copy-Item "$Root\.history\_templates\api-config.template.env" "$Root\.history\_bin\api-config.env"
  Add-Created ".history\_bin\api-config.env (from template — fill <...> values only if this project uses api.sh, then run api.sh login smoke test)"
}

# --- 6. agent-config mapping: .agent/ (package) -> .claude/ (Claude) + worktree symlinks ---
# The package ships the harness-neutral .agent/ dir. Claude Code reads
# .claude/, so init copies .agent/ -> .claude/ when .claude/ is missing.
# On re-run over an adopted .claude/ (checklists filled), init never
# overwrites it — it only copies skill dirs and command files missing there,
# so a package upgrade still delivers new skills and commands. Codex needs no .claude/ mapping
# (AGENTS.md entrypoint).
if ($Harness -eq "claude") {
  if ((Test-Path "$Root\.agent") -and (-not (Test-Path "$Root\.claude"))) {
    Copy-Item -Recurse "$Root\.agent" "$Root\.claude"; Add-Created ".claude/ (copied from package .agent/)"
  } elseif ((Test-Path "$Root\.agent") -and (Test-Path "$Root\.claude")) {
    foreach ($s in Get-ChildItem "$Root\.agent\skills" -Directory -ErrorAction SilentlyContinue) {
      if (-not (Test-Path "$Root\.claude\skills\$($s.Name)")) {
        Copy-Item -Recurse $s.FullName "$Root\.claude\skills\$($s.Name)"; Add-Created ".claude\skills\$($s.Name)\ (new skill from package .agent\)"
      }
    }
    # v6.1: same never-overwrite policy for command files — a new command
    # (e.g. /shutdown) must reach an upgraded install, not just fresh ones.
    foreach ($c in Get-ChildItem "$Root\.agent\commands" -File -Filter *.md -ErrorAction SilentlyContinue) {
      if (-not (Test-Path "$Root\.claude\commands\$($c.Name)")) {
        if (-not (Test-Path "$Root\.claude\commands")) { New-Item -ItemType Directory -Path "$Root\.claude\commands" | Out-Null }
        Copy-Item $c.FullName "$Root\.claude\commands\$($c.Name)"; Add-Created ".claude\commands\$($c.Name) (new command from package .agent\)"
      }
    }
    Add-Kept ".claude/ present (adopted — never overwritten)"
  }
  if (Test-Path "$Root\.claude") {
    foreach ($d in Get-ChildItem "$Root\.worktree" -Directory -ErrorAction SilentlyContinue) {
      $link = Join-Path $d.FullName ".claude"
      if ((Get-Item $link -ErrorAction SilentlyContinue).LinkType -eq "SymbolicLink") { Add-Kept ".worktree\$($d.Name)\.claude symlink present" }
      elseif (Test-Path $link) { Add-Flagged ".worktree\$($d.Name)\.claude exists as a real dir — replace with a symlink to ..\..\.claude by hand" }
      else {
        try { New-Item -ItemType SymbolicLink -Path $link -Target "$Root\.claude" | Out-Null; Add-Created ".worktree\$($d.Name)\.claude -> ..\.claude" }
        catch { Add-Flagged ".worktree\$($d.Name)\.claude symlink failed ($($_.Exception.Message)) — needs Developer Mode or admin; create it by hand" }
      }
    }
  } else { Add-Flagged ".agent/ missing in project root — copy the package .agent/ here, then re-run init.ps1" }
} else {
  Add-Kept "Codex harness: no .claude/ mapping (AGENTS.md entrypoint)"
}

# --- 7. receipt ------------------------------------------------------------------
$receipt = "$Root\.history\_init_receipt.md"
$now = (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd HH:mm UTC")
$floorLine = "hard floor met" + $(if ($degraded.Count -gt 0) { "; soft gaps:`n" + ($degraded -join "`n") } else { "; no soft gaps" })
@(
"# init receipt — v6 ($mode)",
"",
"- date: $now · root: $Root · platform: windows",
"- floor: $floorLine",
"- mode: $mode",
"## created", $created,
"## kept", $kept,
"## flagged", $flagged,
"## next steps",
"- fill .history\_bin\api-config.env <...> values (only if this project uses api.sh — otherwise leave the template), then run api.sh login smoke test",
"- fill any <...> placeholders left in the installed specs (or migrate flagged adapted rules by hand)",
"- register the runner (Task Scheduler, every 3 min) and run selftest.ps1 — expect SELFTEST-PASS",
"- live-probe the hook once (headless out-of-domain edit must block) if this machine's CLI version was never probed"
) | Set-Content -Path $receipt

"== INIT-RECEIPT ($mode)"
"created:"; $created
"kept:"; $kept
if ($flagged.Count -gt 0) { "flagged:"; $flagged }
if ($degraded.Count -gt 0) { "degraded:"; $degraded }
"receipt: .history\_init_receipt.md"
"next: fill api-config.env (only if this project uses api.sh), fill <...> placeholders, register the runner, run selftest.ps1"
exit 0
