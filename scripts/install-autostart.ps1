<#
.SYNOPSIS
  Start appart-lyon at Windows login (Task Scheduler), for the current user.

.DESCRIPTION
  Run it once from a normal PowerShell window, in the project folder:
      powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
  It installs the dependencies (uv sync) and the browser, then registers a task
  "appart-lyon" that runs `uv run appart-lyon` at login, hidden, restarted if it
  crashes. Logs: logs\app.log.

  Remove it with:  scripts\install-autostart.ps1 -Uninstall
#>
param([switch]$Uninstall)

$ErrorActionPreference = "Stop"
$TaskName = "appart-lyon"
$ProjectDir = Split-Path -Parent $PSScriptRoot

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Task '$TaskName' removed."
    exit 0
}

$uv = (Get-Command uv -ErrorAction Stop).Source
foreach ($file in @(".env", "config.yaml")) {
    if (-not (Test-Path (Join-Path $ProjectDir $file))) {
        throw "$file is missing in $ProjectDir (see docs/handoff.md)."
    }
}

Push-Location $ProjectDir
try {
    & $uv sync
    if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $HOME ".cache\ms-playwright"
    & $uv run python -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "Chromium install failed" }
} finally {
    Pop-Location
}

$action = New-ScheduledTaskAction -Execute $uv -Argument "run appart-lyon" -WorkingDirectory $ProjectDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
# Wait a minute after login so the network is up.
$trigger.Delay = "PT1M"
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force | Out-Null

Write-Host "Task '$TaskName' registered: starts at login, logs in logs\app.log."
Write-Host "Start it now with:  Start-ScheduledTask -TaskName $TaskName"
