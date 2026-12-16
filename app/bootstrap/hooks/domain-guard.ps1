# domain-guard.ps1 - PreToolUse hook for the v7 workflow app (Claude, Windows).
#
# Contract: stdin is the harness hook JSON. Exit 0 allows; exit 2 blocks and
# writes the reason to stderr. Process and project discovery is delegated to
# `workflow-app guard-check` so the matcher and Win32 process APIs live in one
# place; an unavailable app fails closed.
param()
$ErrorActionPreference = 'Continue'

function Get-PropertyValue {
  param($InputObject, [string]$PropertyName)
  if ($null -eq $InputObject) { return $null }
  $property = $InputObject.PSObject.Properties[$PropertyName]
  if ($null -eq $property) { return $null }
  return $property.Value
}

$raw = [Console]::In.ReadToEnd()
$payload = $null
if ($raw -and $raw.Trim()) {
  try { $payload = $raw | ConvertFrom-Json } catch { $payload = $null }
}
if ($null -eq $payload) {
  [Console]::Error.WriteLine('domain-guard: invalid hook input - denying (fail closed)')
  exit 2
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

$appCommand = {{PS_APP_COMMAND}}
if (-not $appCommand -or -not (Test-Path -LiteralPath $appCommand -PathType Leaf)) {
  $found = Get-Command workflow-app -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($found) { $appCommand = $found.Source }
}
if (-not $appCommand -or -not (Test-Path -LiteralPath $appCommand -PathType Leaf)) {
  [Console]::Error.WriteLine('domain-guard: workflow-app binary not found - denying (fail closed)')
  exit 2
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
& $appCommand @appArgs
$exitCode = $LASTEXITCODE
if ($null -eq $exitCode) { $exitCode = 2 }
if ($exitCode -ne 0) { exit 2 }
exit 0
