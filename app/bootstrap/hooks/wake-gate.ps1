# wake-gate.ps1 - UserPromptSubmit hook for the v7 workflow app (Claude, Windows).
#
# Only scheduled wakeups are gated. The app decides whether a judgment event
# is pending; an outage or missing binary lets the wake through so the agent
# can check health instead of hiding the outage.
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
if ($null -eq $payload) { exit 0 }

$source = [string](Get-PropertyValue $payload 'wakeupSource')
if (-not $source) { $source = [string](Get-PropertyValue $payload 'source') }
if ($source -notin @('schedule_wakeup', 'loop_wakeup')) { exit 0 }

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
  if ($found) { $appCommand = $found.Source } else { exit 0 }
}
if (-not $appCommand -or -not (Test-Path -LiteralPath $appCommand -PathType Leaf)) { exit 0 }

$appArgs = @(
  'wake-check',
  '--start-pid', [string]$PID,
  '--cwd', $cwd,
  '--project-root', $projectRoot
)
$output = & $appCommand @appArgs 2>$null
$exitCode = $LASTEXITCODE
if ($exitCode -eq 2) {
  $reason = 'wake-gate: no pending judgment event'
  try {
    $verdict = (($output | Out-String).Trim() | ConvertFrom-Json)
    if ($verdict.reasons) { $reason = 'wake-gate: ' + (@($verdict.reasons) -join '; ') }
  } catch { }
  [Console]::Error.WriteLine($reason)
  exit 2
}
exit 0
