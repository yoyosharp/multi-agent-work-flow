# domain-guard-codex.ps1 - PreToolUse hook for the v7 workflow app (Codex, Windows).
#
# Contract: stdin is the hook JSON. Allow = no stdout, exit 0 (Codex
# rejects a bare permissionDecision "allow"; it is only valid with
# updatedInput). Deny = hookSpecificOutput with permissionDecision
# "deny" + permissionDecisionReason. The process ALWAYS exits 0.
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

function ConvertTo-ProcessArgument {
  param([AllowEmptyString()][string]$Value)
  if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') { return $Value }
  $builder = New-Object System.Text.StringBuilder
  [void]$builder.Append('"')
  $backslashes = 0
  foreach ($character in $Value.ToCharArray()) {
    if ($character -eq '\') {
      $backslashes++
      continue
    }
    if ($character -eq '"') {
      if ($backslashes -gt 0) { [void]$builder.Append('\', $backslashes * 2) }
      [void]$builder.Append('\"')
      $backslashes = 0
      continue
    }
    if ($backslashes -gt 0) {
      [void]$builder.Append('\', $backslashes)
      $backslashes = 0
    }
    [void]$builder.Append($character)
  }
  if ($backslashes -gt 0) { [void]$builder.Append('\', $backslashes * 2) }
  [void]$builder.Append('"')
  return $builder.ToString()
}

function Write-Decision {
  param([string]$Decision, [string]$Reason = '')
  if ($Decision -eq 'allow') {
    exit 0
  }
  $body = [ordered]@{ hookSpecificOutput = [ordered]@{
    hookEventName = 'PreToolUse'
    permissionDecision = 'deny'
    permissionDecisionReason = $Reason
  } }
  [Console]::Out.WriteLine(($body | ConvertTo-Json -Compress -Depth 3))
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

$appCommand = {{PS_APP_COMMAND}}
if (-not $appCommand -or -not (Test-Path -LiteralPath $appCommand -PathType Leaf)) {
  $found = Get-Command workflow-app -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($found) { $appCommand = $found.Source }
}
if (-not $appCommand -or -not (Test-Path -LiteralPath $appCommand -PathType Leaf)) {
  Write-Decision 'deny' 'domain-guard: workflow-app binary not found - denying (fail closed)'
}

$appArgs = @(
  'guard-check',
  '--stdin',
  '--start-pid', [string]$PID,
  '--tool', $tool
)
$inFile = [System.IO.Path]::GetTempFileName()
$outFile = [System.IO.Path]::GetTempFileName()
$errFile = [System.IO.Path]::GetTempFileName()
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$output = ''
$stderr = ''
$exitCode = 2
try {
  [System.IO.File]::WriteAllText($inFile, $raw, $utf8NoBom)
  $argLine = (@($appArgs | ForEach-Object { ConvertTo-ProcessArgument ([string]$_) }) -join ' ')
  $process = Start-Process -FilePath $appCommand -ArgumentList $argLine `
    -RedirectStandardInput $inFile -RedirectStandardOutput $outFile `
    -RedirectStandardError $errFile -NoNewWindow -Wait -PassThru -ErrorAction Stop
  $exitCode = $process.ExitCode
  if (Test-Path -LiteralPath $outFile) {
    $output = [System.IO.File]::ReadAllText($outFile, $utf8NoBom)
  }
  if (Test-Path -LiteralPath $errFile) {
    $stderr = [System.IO.File]::ReadAllText($errFile, $utf8NoBom)
  }
} catch {
  $stderr = [string]$_.Exception.Message
  $exitCode = 2
} finally {
  Remove-Item -LiteralPath $inFile, $outFile, $errFile -Force -ErrorAction SilentlyContinue
}
$stderr = $stderr.Trim()
if ($stderr) { [Console]::Error.WriteLine($stderr) }
if ($exitCode -eq 0) { Write-Decision 'allow' }

$reason = 'guard evaluation failed'
$verdict = $null
try {
  $verdict = (($output | Out-String).Trim() | ConvertFrom-Json)
} catch { }
if ($verdict -and $verdict.allowed -eq $false -and $verdict.rule) {
  $reason = [string]$verdict.reason
  if (-not $reason) { $reason = 'guard-check denied' }
} else {
  $detail = ''
  if ($verdict -and $verdict.reason) { $detail = [string]$verdict.reason }
  elseif ($stderr) { $detail = $stderr }
  if ($detail) { $reason = $reason + ': ' + ($detail -replace '\s+', ' ') }
}
Write-Decision 'deny' $reason
