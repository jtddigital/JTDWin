<#
.SYNOPSIS
    Run the Teams popup detector hidden at every logon (Scheduled Task).
    Run discovery + analyze first so signature.json exists.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Install-Detector.ps1
    powershell -ExecutionPolicy Bypass -File .\Install-Detector.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [switch]$Uninstall,
    # Defaults to the PowerShell forwarder's config, so popups go to the same HA webhook.
    [string]$ForwarderConfig = (Join-Path (Split-Path $PSScriptRoot -Parent) 'windows\config.json')
)
$ErrorActionPreference = 'Stop'
$TaskName = 'JTDWin Teams Popup Detector'

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed '$TaskName'."
    return
}

if (-not (Test-Path (Join-Path $PSScriptRoot 'signature.json'))) {
    throw 'signature.json not found. Run discovery and analyze first (see README.md).'
}
$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw) { throw 'pythonw.exe not found on PATH. Install Python 3.11+ from python.org and tick "Add to PATH".' }

$arguments = "`"$PSScriptRoot\run.py`" detect"
if (Test-Path $ForwarderConfig) { $arguments += " --forwarder-config `"$ForwarderConfig`"" }
else { Write-Warning "No forwarder config at $ForwarderConfig; detections will only be logged." }

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Installed and started '$TaskName'. Logs: $PSScriptRoot\logs"
