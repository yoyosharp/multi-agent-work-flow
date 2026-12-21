# domain-guard-codex.ps1 - PreToolUse hook for the v7 workflow app (Codex, Windows).
#
# Contract: stdin is the hook JSON. Output follows the Codex PreToolUse
# schema (verified live, Codex 0.178.0): allow =
# {"hookSpecificOutput":{"hookEventName":"PreToolUse",
# "permissionDecision":"allow"}}; deny = same shape with
# "permissionDecision":"deny" + "permissionDecisionReason". The process
# ALWAYS exits 0. (Top-level "decision" only accepts "approve"/"block";
# "allow"/"deny" there is invalid - the hook fails, tools still run, and
# the guard does not enforce: fail-open.)
# The guard decision itself is made by `workflow-app guard-check`; an
# unavailable app denies fail-closed.
param()
$ErrorActionPreference = 'Continue'

function Get-PropertyValue {
  param($InputObject, [string]$PropertyName)
  if ($null -eq $InputObject) { return $null }
  $property = $InputObject.PSObject.Properties[$PropertyName]
  if ($null -eq $property) { return $null }
  return $property.Value
}

function Write-Decision {
  param([string]$Decision, [string]$Reason = '')
  if ($Decision -eq 'allow') {
    [Console]::Out.WriteLine('{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow"}}')
  } else {
    $body = [ordered]@{ hookSpecificOutput = [ordered]@{
      hookEventName = 'PreToolUse'
      permissionDecision = 'deny'
      permissionDecisionReason = $Reason
    } }
    [Console]::Out.WriteLine(($body | ConvertTo-Json -Compress -Depth 3))
  }
  exit 0
}

$raw = [Console]::In.ReadToEnd()
$payload = $null
if ($raw -and $raw.Trim()) {
  try { $payload = $raw | ConvertFrom-Json } catch { $payload = $null }
}
if ($null -eq $payload) {
  Write-Decision 'deny' 'domain-guard: invalid hook input - denying (fail closed)'
}

$tool = [string](Get-PropertyValue $payload 'tool_name')
$toolInput = Get-PropertyValue $payload 'tool_input'
if ($toolInput -is [string]) {
  try { $toolInput = $toolInput | ConvertFrom-Json } catch { $toolInput = $null }
}
$filePath = [string](Get-PropertyValue $toolInput 'file_path')
$shellCommand = [string](Get-PropertyValue $toolInput 'command')
$cwd = [string](Get-PropertyValue $payload 'cwd')
if (-not $cwd) { $cwd = (Get-Location).Path }

$projectRoot = $cwd
$probe = $cwd
while ($probe) {
  if (Test-Path -LiteralPath (Join-Path $probe '.git')) {
    $projectRoot = $probe
    break
  }
  $parent = Split-Path -Path $probe -Parent
  if (-not $parent -or $parent -eq $probe) { break }
  $probe = $parent
}

$appCommand = 'D:\Project\multi-agent-work-flow\app\workflow-app.cmd'
if (-not $appCommand -or -not (Test-Path -LiteralPath $appCommand -PathType Leaf)) {
  $found = Get-Command workflow-app -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($found) { $appCommand = $found.Source }
}
if (-not $appCommand -or -not (Test-Path -LiteralPath $appCommand -PathType Leaf)) {
  Write-Decision 'deny' 'domain-guard: workflow-app binary not found - denying (fail closed)'
}

$appArgs = @(
  'guard-check',
  '--start-pid', [string]$PID,
  '--tool', $tool,
  '--cwd', $cwd,
  '--project-root', $projectRoot
)
if ($filePath) { $appArgs += @('--path', $filePath) }
if ($shellCommand) { $appArgs += @('--command', $shellCommand) }
$output = & $appCommand @appArgs 2>$null
$exitCode = $LASTEXITCODE
if ($exitCode -eq 0) { Write-Decision 'allow' }

$reason = 'guard-check denied'
try {
  $verdict = (($output | Out-String).Trim() | ConvertFrom-Json)
  if ($verdict.reason) { $reason = [string]$verdict.reason }
} catch { }
Write-Decision 'deny' $reason
