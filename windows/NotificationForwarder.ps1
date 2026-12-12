<#
.SYNOPSIS
    Forwards Windows toast notifications (Teams, Zoom, Outlook, ...) to a
    Home Assistant webhook, which can push them on to an iPhone.

.DESCRIPTION
    Uses the Windows UserNotificationListener API to read notifications that
    land in the Windows notification center (Win+N). New notifications are
    POSTed as JSON to  <HomeAssistantUrl>/api/webhook/<WebhookId>.

    Must run in Windows PowerShell 5.1 (powershell.exe), NOT PowerShell 7
    (pwsh.exe): PowerShell 7 can't load the WinRT types this script uses.

.PARAMETER ConfigPath
    Path to config.json. Defaults to config.json next to this script.

.PARAMETER Test
    Send one test notification to Home Assistant and exit.

.PARAMETER ListApps
    Print the notifications currently in the notification center, with
    the app name each one reports, and exit. Use it to write include/exclude filters.
#>
[CmdletBinding()]
param(
    [string]$ConfigPath = (Join-Path $PSScriptRoot 'config.json'),
    [switch]$Test,
    [switch]$ListApps
)

$ErrorActionPreference = 'Stop'

if ($PSVersionTable.PSEdition -eq 'Core') {
    throw 'Run this script with Windows PowerShell 5.1 (powershell.exe), not PowerShell 7 (pwsh.exe).'
}

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
if (-not (Test-Path $ConfigPath)) {
    throw "Config file not found: $ConfigPath  (copy config.example.json to config.json and edit it)"
}
$cfg = Get-Content -Raw -Path $ConfigPath | ConvertFrom-Json

function Get-Setting($name, $default) {
    if ($null -ne $cfg.PSObject.Properties[$name] -and $null -ne $cfg.$name) { return $cfg.$name }
    return $default
}

$HaUrl            = ([string](Get-Setting 'HomeAssistantUrl' '')).TrimEnd('/')
$WebhookId        = [string](Get-Setting 'WebhookId' '')
$PollSeconds      = [double](Get-Setting 'PollIntervalSeconds' 2)
$IncludeApps      = @(Get-Setting 'IncludeApps' @())
$ExcludeApps      = @(Get-Setting 'ExcludeApps' @())
$OnlyWhenIdleSecs = [int](Get-Setting 'OnlyWhenIdleSeconds' 0)
$LogPath          = [Environment]::ExpandEnvironmentVariables(
                        [string](Get-Setting 'LogPath' '%LOCALAPPDATA%\JTDWin\forwarder.log'))

if (-not $HaUrl -or -not $WebhookId) {
    throw 'HomeAssistantUrl and WebhookId must be set in config.json.'
}
$WebhookUrl = "$HaUrl/api/webhook/$WebhookId"

# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------
$logDir = Split-Path $LogPath -Parent
if ($logDir -and -not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }

function Write-Log([string]$msg) {
    $line = '{0:yyyy-MM-dd HH:mm:ss}  {1}' -f (Get-Date), $msg
    Write-Host $line
    try {
        if ((Test-Path $LogPath) -and (Get-Item $LogPath).Length -gt 1MB) {
            Move-Item -Force $LogPath "$LogPath.old"
        }
        Add-Content -Path $LogPath -Value $line -Encoding UTF8
    } catch { }
}

# --------------------------------------------------------------------------
# Idle time (seconds since last keyboard/mouse input)
# --------------------------------------------------------------------------
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class JtdIdle {
    [StructLayout(LayoutKind.Sequential)]
    struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);
    public static uint Seconds() {
        LASTINPUTINFO lii = new LASTINPUTINFO();
        lii.cbSize = (uint)Marshal.SizeOf(lii);
        if (!GetLastInputInfo(ref lii)) return 0;
        return ((uint)Environment.TickCount - lii.dwTime) / 1000;
    }
}
'@

# --------------------------------------------------------------------------
# Send to Home Assistant
# --------------------------------------------------------------------------
function Send-ToHomeAssistant($payload) {
    # Build the body as UTF-8 bytes so emoji and accented characters survive.
    $json  = $payload | ConvertTo-Json -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Invoke-RestMethod -Method Post -Uri $WebhookUrl -Body $bytes `
                -ContentType 'application/json; charset=utf-8' -TimeoutSec 10 | Out-Null
            return $true
        } catch {
            Write-Log "POST failed (attempt $attempt): $($_.Exception.Message)"
            Start-Sleep -Seconds (2 * $attempt)
        }
    }
    return $false
}

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

if ($Test) {
    $ok = Send-ToHomeAssistant ([ordered]@{
        app          = 'JTDWin'
        title        = 'Test notification'
        body         = "Sent from $env:COMPUTERNAME at $(Get-Date -Format t)"
        computer     = $env:COMPUTERNAME
        idle_seconds = [int][JtdIdle]::Seconds()
        timestamp    = (Get-Date).ToString('o')
    })
    if ($ok) { Write-Host 'Test sent. Check your iPhone.' } else { Write-Host 'Test FAILED; see the messages above.'; exit 1 }
    exit 0
}

# --------------------------------------------------------------------------
# WinRT plumbing
# --------------------------------------------------------------------------
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.UI.Notifications.Management.UserNotificationListener, Windows.UI.Notifications, ContentType = WindowsRuntime]
$null = [Windows.UI.Notifications.UserNotification,                     Windows.UI.Notifications, ContentType = WindowsRuntime]
$null = [Windows.UI.Notifications.NotificationKinds,                    Windows.UI.Notifications, ContentType = WindowsRuntime]
$null = [Windows.UI.Notifications.KnownNotificationBindings,            Windows.UI.Notifications, ContentType = WindowsRuntime]

$asTaskGeneric = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1

function Wait-WinRt($op, [Type]$resultType) {
    $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
    $null = $task.Wait(-1)
    return $task.Result
}

$listener = [Windows.UI.Notifications.Management.UserNotificationListener]::Current

$status = $listener.GetAccessStatus()
if ($status -ne 'Allowed') {
    try {
        $status = Wait-WinRt ($listener.RequestAccessAsync()) ([Windows.UI.Notifications.Management.UserNotificationListenerAccessStatus])
    } catch {
        Write-Log "RequestAccessAsync failed: $($_.Exception.Message)"
    }
}
if ($status -ne 'Allowed') {
    Write-Log "Notification access is '$status'. Turn on: Settings > Privacy & security > Notifications > 'Let apps access your notifications' (and the desktop-apps switch, if your build shows one)."
    exit 2
}

$listType = [System.Collections.Generic.IReadOnlyList[Windows.UI.Notifications.UserNotification]]
$toastKind = [Windows.UI.Notifications.NotificationKinds]::Toast
$toastGeneric = [Windows.UI.Notifications.KnownNotificationBindings]::ToastGeneric

function Get-Toasts {
    return Wait-WinRt ($listener.GetNotificationsAsync($toastKind)) $listType
}

function Convert-Toast($n) {
    $app = $null
    try { $app = $n.AppInfo.DisplayInfo.DisplayName } catch { }
    if (-not $app) { try { $app = $n.AppInfo.AppUserModelId } catch { } }
    if (-not $app) { $app = 'Unknown app' }

    $texts = @()
    try {
        $binding = $n.Notification.Visual.GetBinding($toastGeneric)
        if ($binding) { $texts = @($binding.GetTextElements() | ForEach-Object { $_.Text } | Where-Object { $_ }) }
    } catch { }

    $title = if ($texts.Count -gt 0) { $texts[0] } else { '' }
    $body  = if ($texts.Count -gt 1) { ($texts[1..($texts.Count - 1)] -join "`n") } else { '' }

    return [ordered]@{
        app          = $app
        title        = $title
        body         = $body
        computer     = $env:COMPUTERNAME
        idle_seconds = [int][JtdIdle]::Seconds()
        timestamp    = $n.CreationTime.ToLocalTime().ToString('o')
        id           = [uint32]$n.Id
    }
}

function Test-AppAllowed([string]$app) {
    foreach ($pattern in $ExcludeApps) { if ($app -like $pattern) { return $false } }
    if ($IncludeApps.Count -eq 0) { return $true }
    foreach ($pattern in $IncludeApps) { if ($app -like $pattern) { return $true } }
    return $false
}

if ($ListApps) {
    $toasts = @(Get-Toasts)
    if ($toasts.Count -eq 0) { Write-Host 'The notification center is empty. Trigger a notification and run again.' }
    foreach ($t in $toasts) {
        $p = Convert-Toast $t
        Write-Host ("[{0}]  {1}  |  {2}" -f $p.app, $p.title, ($p.body -replace "`n", ' '))
    }
    exit 0
}

# --------------------------------------------------------------------------
# Main loop: poll and forward anything new.
# (Unpackaged apps can't subscribe to the NotificationChanged event, so we poll.)
# --------------------------------------------------------------------------
Write-Log "Forwarder started. Sending to $HaUrl (webhook id hidden). Poll every $PollSeconds s."

# Notifications already in the notification center at startup count as seen,
# so a restart doesn't resend old ones.
$seen = New-Object 'System.Collections.Generic.HashSet[uint32]'
foreach ($t in @(Get-Toasts)) { $null = $seen.Add([uint32]$t.Id) }

while ($true) {
    try {
        $toasts  = @(Get-Toasts)
        $current = New-Object 'System.Collections.Generic.HashSet[uint32]'

        foreach ($t in $toasts) {
            $id = [uint32]$t.Id
            $null = $current.Add($id)
            if ($seen.Contains($id)) { continue }

            $p = Convert-Toast $t
            if (-not (Test-AppAllowed $p.app)) { continue }
            if ($OnlyWhenIdleSecs -gt 0 -and $p.idle_seconds -lt $OnlyWhenIdleSecs) {
                Write-Log "Skipped (you're active): [$($p.app)] $($p.title)"
                continue
            }

            if (Send-ToHomeAssistant $p) { Write-Log "Forwarded: [$($p.app)] $($p.title)" }
        }

        # Keep only IDs still present, so the set doesn't grow forever.
        $seen = $current
    } catch {
        Write-Log "Loop error: $($_.Exception.Message)"
    }
    Start-Sleep -Milliseconds ([int]($PollSeconds * 1000))
}
