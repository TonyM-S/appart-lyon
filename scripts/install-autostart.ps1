<#
.SYNOPSIS
  Keep appart-lyon running on this PC (Task Scheduler), for the current user.

.DESCRIPTION
  Run it once, in the project folder:
      powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
  It installs the dependencies (uv sync) and the browser, then registers a task
  "appart-lyon" that runs the bot hidden (pythonw, no window):
    - at login (after a minute, so the network is up),
    - and every hour: if the bot has stopped, this starts it again
      (a running bot is never started twice),
    - restarted 5 minutes after a crash.
  Logs: logs\app.log.

  Python lives in ~\.uv-python (not in AppData, which sandboxed apps virtualise),
  so the task and any shell see the same environment.

  Remove it with:  scripts\install-autostart.ps1 -Uninstall
#>
param([switch]$Uninstall)

$ErrorActionPreference = "Stop"
$TaskName = "appart-lyon"
$ProjectDir = Split-Path -Parent $PSScriptRoot

if ($Uninstall) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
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

$env:UV_PYTHON_INSTALL_DIR = Join-Path $HOME ".uv-python"
$env:UV_PYTHON_PREFERENCE = "only-managed"
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $HOME ".cache\ms-playwright"
Push-Location $ProjectDir
try {
    & $uv sync
    if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
    & $uv run python -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "Chromium install failed" }
} finally {
    Pop-Location
}

$pythonw = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) { throw "$pythonw not found after uv sync." }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m appart_lyon.app" `
    -WorkingDirectory $ProjectDir
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$atLogon.Delay = "PT1M"
$hourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) `
    -RepetitionInterval (New-TimeSpan -Hours 1)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($atLogon, $hourly) `
    -Settings $settings -Principal $principal -Force | Out-Null

Write-Host "Task '$TaskName' registered: at login, checked hourly, logs in logs\app.log."
Write-Host "Start it now with:  Start-ScheduledTask -TaskName $TaskName"
