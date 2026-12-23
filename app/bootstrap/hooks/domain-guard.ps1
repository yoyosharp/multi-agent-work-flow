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
if ($output) { [Console]::Out.WriteLine((($output | Out-String).TrimEnd())) }
if ($stderr) { [Console]::Error.WriteLine($stderr) }
if ($exitCode -ne 0) { exit 2 }
exit 0
