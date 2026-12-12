<#
.SYNOPSIS
    Sets the notification forwarder to start hidden whenever you log on,
    using a Windows Scheduled Task. Run with -Uninstall to remove it.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Install.ps1
    powershell -ExecutionPolicy Bypass -File .\Install.ps1 -Uninstall
#>
[CmdletBinding()]
param([switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$TaskName = 'JTDWin Notification Forwarder'

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed scheduled task '$TaskName'."
    return
}

$script = Join-Path $PSScriptRoot 'NotificationForwarder.ps1'
$config = Join-Path $PSScriptRoot 'config.json'
if (-not (Test-Path $config)) {
    throw "Create $config first (copy config.example.json and fill in your Home Assistant URL and webhook ID)."
}

# Files downloaded from the internet are blocked by default; unblock ours.
Get-ChildItem $PSScriptRoot -Filter *.ps1 | Unblock-File

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$action = New-ScheduledTaskAction `
    -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""

$trigger   = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Write-Host "Installed and started '$TaskName'. It will start automatically each time you log on."
Write-Host "Log file: $env:LOCALAPPDATA\JTDWin\forwarder.log"
